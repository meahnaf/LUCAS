import contextlib
import io
import json
import os
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from azure.core.exceptions import AzureError, ResourceNotFoundError
from fastapi.testclient import TestClient

from app.config import SITES
from app.database import open_pool
from app.documents import (
    claim_document,
    complete_document,
    fail_document,
    publish_upload,
    reserve_upload,
    search_documents,
)
from app.ingestion import process_document
from app.main import app
from app.worker import clean_object

VECTOR = [1.0] + [0.0] * 1535


class MemoryStorage:
    def __init__(self):
        self.objects = {}

    def get_file_client(self, path):
        return SimpleNamespace(
            upload_data=lambda data, **_: self.objects.__setitem__(path, data.read()),
            get_file_properties=lambda: SimpleNamespace(size=len(self.objects[path])),
            download_file=lambda: SimpleNamespace(
                chunks=lambda: iter([self.objects[path]]),
                readinto=lambda handle: handle.write(self.objects[path]),
            ),
        )


@unittest.skipUnless(os.getenv("LUCAS_TEST_DATABASE_URL"), "requires a disposable pgvector database")
class DocumentFlowTests(unittest.TestCase):
    def setUp(self):
        self.site = uuid4().hex
        self.other_site = uuid4().hex
        self.storage = MemoryStorage()
        self.enterContext(patch.dict(SITES, {self.site: "Main", self.other_site: "Other"}))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "DATABASE_URL": os.environ["LUCAS_TEST_DATABASE_URL"],
                    "AZURE_OPENAI_ENDPOINT": "https://test.example",
                    "AZURE_OPENAI_API_KEY": "test",
                    "AZURE_OPENAI_EMBEDDING_DEPLOYMENT": "test",
                    "OPENAI_API_KEY": "test",
                },
            )
        )
        self.pool = self.enterContext(contextlib.closing(open_pool()))
        self.addCleanup(self.remove_test_rows)
        self.enterContext(patch("app.main.open_storage", lambda: contextlib.nullcontext(self.storage)))
        self.client = self.enterContext(TestClient(app))

    def remove_test_rows(self):
        with self.pool.connection() as conn:
            conn.execute(
                "DELETE FROM public.documents WHERE site_id = ANY(%s)", ([self.site, self.other_site],)
            )
            conn.execute(
                "DELETE FROM public.storage_cleanup WHERE object_path = ANY(%s)",
                (list(self.storage.objects),),
            )

    def upload(self, content: bytes, site=None) -> str:
        response = self.client.post(
            f"/api/sites/{site or self.site}/files/upload",
            files={"uploaded_files": ("report.txt", content, "text/plain")},
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["uploaded_files"][0]["index_status"]

    def test_upload_download_index_replace_and_delete(self):
        self.assertEqual(self.upload(b"first edition"), "pending")
        with ThreadPoolExecutor(2) as threads:
            claims = list(threads.map(lambda _: claim_document(self.pool), range(2)))
        (first,) = [claim for claim in claims if claim]
        parser = Mock()
        embeddings = SimpleNamespace(
            embeddings=SimpleNamespace(
                create=lambda **kwargs: SimpleNamespace(
                    data=[SimpleNamespace(embedding=VECTOR, index=i) for i, _ in enumerate(kwargs["input"])]
                )
            )
        )
        chunks, vectors = process_document(self.storage, parser, embeddings, "test", first)
        parser.load_data.assert_not_called()
        self.assertTrue(complete_document(self.pool, first, chunks, vectors))
        self.assertEqual(self.upload(b"first edition"), "indexed")
        self.assertEqual(len(self.storage.objects), 1)
        self.assertEqual(search_documents(self.pool, self.site, VECTOR)[0]["document"], "first edition")
        self.assertEqual(search_documents(self.pool, self.other_site, VECTOR), [])

        result = self.client.post(
            f"/api/sites/{self.site}/files/download", json={"selected_files": ["report.txt"]}
        )
        self.assertEqual(result.status_code, 200, result.text)
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            self.assertEqual(archive.read("report.txt"), b"first edition")

        self.assertEqual(self.upload(b"second edition"), "pending")
        second = claim_document(self.pool)
        self.assertEqual(search_documents(self.pool, self.site, VECTOR), [])
        self.assertEqual(self.upload(b"third edition"), "pending")
        self.assertFalse(complete_document(self.pool, second, ["stale edition"], [VECTOR]))
        third = claim_document(self.pool)
        result = self.client.post(
            f"/api/sites/{self.site}/files/delete",
            json={"selected_files": ["report.txt"]},
        )
        self.assertEqual(result.status_code, 200)
        self.assertFalse(complete_document(self.pool, third, ["deleted edition"], [VECTOR]))
        self.assertEqual(self.client.get(f"/api/sites/{self.site}/files").json(), [])
        self.assertEqual(search_documents(self.pool, self.site, VECTOR), [])
        result = self.client.post(
            f"/api/sites/{self.site}/files/download", json={"selected_files": ["report.txt"]}
        )
        self.assertEqual(result.status_code, 404)

    def test_retry_reclaims_an_expired_lease_and_reupload_resets_failure(self):
        self.upload(b"edition")
        job = claim_document(self.pool)
        with self.pool.connection() as conn:
            conn.execute("UPDATE public.documents SET run_at = now() WHERE site_id = %s", (self.site,))
        self.assertFalse(complete_document(self.pool, job, ["expired"], [VECTOR]))
        fail_document(self.pool, job, retry=False)
        retry = claim_document(self.pool)
        self.assertEqual(retry["attempts"], 2)
        self.assertFalse(complete_document(self.pool, job, ["expired"], [VECTOR]))
        fail_document(self.pool, retry, retry=False)
        rows = self.client.get(f"/api/sites/{self.site}/files").json()
        self.assertEqual(rows[0]["index_status"], "failed")
        self.assertEqual(self.upload(b"edition"), "pending")
        self.assertEqual(claim_document(self.pool)["attempts"], 1)

    def test_last_expired_claim_has_no_fourth_attempt(self):
        self.upload(b"edition")
        for attempt in range(1, 4):
            job = claim_document(self.pool)
            self.assertEqual(job["attempts"], attempt)
            with self.pool.connection() as conn:
                conn.execute("UPDATE public.documents SET run_at = now() WHERE site_id = %s", (self.site,))
        failed = claim_document(self.pool)
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["attempts"], 3)
        self.assertIsNone(failed["claim_id"])
        self.assertIsNone(claim_document(self.pool))
        self.assertFalse(complete_document(self.pool, job, ["expired"], [VECTOR]))

    def test_cleanup_claim_survives_failure_and_prevents_late_publication(self):
        path = uuid4().hex
        self.storage.objects[path] = b"orphan"
        reserve_upload(self.pool, self.site, "report.txt", "hash", path)

        def due():
            with self.pool.connection() as conn:
                conn.execute(
                    "UPDATE public.storage_cleanup SET run_at = now() WHERE object_path = %s", (path,)
                )

        def fail_delete():
            # A competing writer must see a committed cleanup claim during the
            # remote request, without blocking on a pending database transaction.
            with self.assertRaisesRegex(RuntimeError, "reservation expired"):
                publish_upload(self.pool, self.site, "report.txt", path, "hash", 6)
            raise AzureError("temporary")

        storage = Mock()
        storage.get_file_client.return_value.delete_file.side_effect = fail_delete
        due()
        self.assertTrue(clean_object(self.pool, storage))
        self.assertFalse(clean_object(self.pool, storage))
        due()
        missing = ResourceNotFoundError("gone")
        missing.error_code = "PathNotFound"
        storage.get_file_client.return_value.delete_file.side_effect = missing
        self.assertTrue(clean_object(self.pool, storage))
        with self.pool.connection() as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM public.storage_cleanup WHERE object_path = %s", (path,)
                ).fetchone()
            )

    def test_directory_pages_are_stable_and_bulk_actions_are_site_scoped(self):
        base = f"/api/sites/{self.site}/files"
        names = ["Alpha.txt", "alpha.txt", "café & tea.txt", "report.txt"]
        result = self.client.post(
            base + "/upload", files=[("uploaded_files", (name, name.encode())) for name in names]
        )
        self.assertEqual(result.status_code, 202, result.text)
        first = self.client.get(base, params={"limit": 2}).json()
        second = self.client.get(base, params={"after": first[-1]["name"], "limit": 2}).json()
        self.assertEqual({r["name"] for r in first}, set(names[:2]))
        self.assertEqual([r["name"] for r in second], names[2:])
        self.assertEqual(self.client.get(base, params={"limit": 101}).status_code, 422)
        selection = {"selected_files": names[2:]}
        result = self.client.post(base + "/download", json=selection)
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            self.assertEqual(archive.namelist(), names[2:])
            self.assertEqual(archive.read(names[2]), names[2].encode())
        for _ in range(2):
            self.assertEqual(self.client.post(base + "/delete", json=selection).status_code, 200)
        self.assertEqual(self.client.get(base).json(), first)
        with self.pool.connection() as conn:
            row = conn.execute("SELECT count(*) AS n FROM public.storage_cleanup").fetchone()
            self.assertEqual(row["n"], 2)

    def test_deletion_cascades_to_chunks_in_only_one_site(self):
        for site in (self.site, self.other_site):
            self.upload(site.encode(), site)
            self.assertTrue(complete_document(self.pool, claim_document(self.pool), [site], [VECTOR]))
        self.assertEqual(search_documents(self.pool, self.site, VECTOR)[0]["document"], self.site)
        response = self.client.post(
            f"/api/sites/{self.site}/files/delete", json={"selected_files": ["report.txt"]}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(search_documents(self.pool, self.site, VECTOR), [])
        self.assertEqual(search_documents(self.pool, self.other_site, VECTOR)[0]["document"], self.other_site)

    def test_untracked_files_cannot_be_accessed_by_guessing_storage_paths(self):
        self.storage.objects["secret.txt"] = b"untracked"
        url = f"/api/sites/{self.site}/files"
        selection = {"selected_files": ["secret.txt"]}
        self.assertEqual(self.client.get(url).json(), [])
        self.assertEqual(self.client.post(url + "/download", json=selection).status_code, 404)
        self.assertEqual(self.client.post(url + "/delete", json=selection).status_code, 200)
        with self.pool.connection() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM public.storage_cleanup").fetchone())

    def test_path_validation_precedes_mutation(self):
        response = self.client.post(
            f"/api/sites/{self.site}/files/upload",
            files=[
                ("uploaded_files", ("report.txt", b"valid", "text/plain")),
                ("uploaded_files", ("../report.txt", b"invalid", "text/plain")),
            ],
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.storage.objects, {})
        self.assertEqual(self.client.get("/api/health/ready").status_code, 200)

    def test_chat_post_preserves_line_breaks_in_streamed_markdown(self):
        async def embed(**_):
            return SimpleNamespace(data=[SimpleNamespace(embedding=VECTOR, index=0)])

        class Stream:
            def __init__(self):
                self.closed = False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                self.closed = True

            async def __aiter__(self):
                for text in ["one\n\ntwo", " with accents: é"]:
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])

        stream = Stream()

        async def complete(**_):
            return stream

        with (
            patch.object(app.state, "embeddings", SimpleNamespace(embeddings=SimpleNamespace(create=embed))),
            patch.object(
                app.state,
                "chat",
                SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))),
            ),
        ):
            response = self.client.post(f"/api/sites/{self.site}/chat", json={"message": "question"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["x-accel-buffering"], "no")
        events = [line.removeprefix("data: ") for line in response.text.splitlines() if line]
        self.assertEqual(
            [json.loads(event)["message"] for event in events[:-1]], ["one\n\ntwo", " with accents: é"]
        )
        self.assertEqual(events[-1], "[DONE]")
        self.assertTrue(stream.closed)
