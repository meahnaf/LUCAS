import logging
import os
import signal
from contextlib import closing
from pathlib import Path
from threading import Event
from uuid import uuid4

from azure.core.exceptions import AzureError, ResourceNotFoundError
from llama_parse import LlamaParse

from .ai import embedding_client
from .config import required
from .database import database_ready, open_pool
from .documents import claim_document, complete_document, fail_document
from .ingestion import UnindexableDocument, process_document
from .storage import open_storage

logger = logging.getLogger(__name__)


def clean_object(pool, storage) -> bool:
    # Commit the claim before calling Azure. A crash or transient failure leaves
    # the object due for another attempt without tying up a pool connection.
    claim = uuid4()
    with pool.connection() as conn:
        row = conn.execute(
            """
            UPDATE public.storage_cleanup
            SET run_at = now() + interval '5 minutes', claim_id = %s
            WHERE object_path = (
                SELECT object_path FROM public.storage_cleanup
                WHERE run_at <= now() ORDER BY run_at LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            RETURNING object_path
            """,
            (claim,),
        ).fetchone()
    if not row:
        return False

    path = row["object_path"]
    try:
        storage.get_file_client(path).delete_file()
    except AzureError as exc:
        if not isinstance(exc, ResourceNotFoundError) or exc.error_code not in (
            "PathNotFound",
            "BlobNotFound",
        ):
            logger.warning("Storage cleanup will retry (%s)", type(exc).__name__)
            return True

    with pool.connection() as conn:
        conn.execute(
            "DELETE FROM public.storage_cleanup WHERE object_path = %s AND claim_id = %s",
            (path, claim),
        )
    return True


def create_parser() -> LlamaParse:
    return LlamaParse(
        api_key=required("LLAMA_CLOUD_API_KEY"),
        result_type="markdown",
        max_timeout=180,
        # Otherwise LlamaParse swallows provider errors as empty documents,
        # which would bypass the queue's retry policy.
        ignore_errors=False,
        verbose=False,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("azure").setLevel(logging.WARNING)
    stop = Event()

    def shutdown(*_):
        stop.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    heartbeat = os.getenv("WORKER_HEALTH_FILE")
    parser = create_parser()
    deployment = required("AZURE_OPENAI_EMBEDDING_DEPLOYMENT")
    with closing(open_pool()) as pool, open_storage() as storage, embedding_client() as client:
        if not database_ready(pool):
            raise RuntimeError("Apply backend/schema.sql before starting the indexing worker")
        while not stop.is_set():
            try:
                cleaned = clean_object(pool, storage)
                if stop.is_set():
                    break
                job = claim_document(pool)
                if heartbeat:
                    try:
                        Path(heartbeat).touch()
                    except OSError:
                        # A failed probe must never strand an already claimed job.
                        logger.error("Unable to update the worker health file")
                if not job:
                    if not cleaned:
                        stop.wait(2)
                    continue
                if job["state"] == "failed":
                    logger.warning("Indexing lease expired after the final attempt")
                    continue
                try:
                    chunks, vectors = process_document(storage, parser, client, deployment, job)
                    if complete_document(pool, job, chunks, vectors):
                        logger.info(
                            "Indexed document for site %s with %d chunks", job["site_id"], len(chunks)
                        )
                except UnindexableDocument as exc:
                    logger.info("Document could not be indexed for site %s (%s)", job["site_id"], exc)
                    fail_document(pool, job, retry=False)
                except Exception as exc:
                    logger.warning(
                        "Indexing attempt %d failed for site %s (%s)",
                        job["attempts"],
                        job["site_id"],
                        type(exc).__name__,
                    )
                    fail_document(pool, job, retry=True)
            except Exception as exc:
                logger.error("Indexing loop will retry (%s)", type(exc).__name__)
                stop.wait(5)


if __name__ == "__main__":
    main()
