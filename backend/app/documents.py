from uuid import uuid4

MAX_ATTEMPTS = 3


def vector_value(values: list[float]) -> str:
    return "[" + ",".join(map(str, values)) + "]"


def list_documents(pool, site_id: str, after: str, limit: int) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """
            SELECT name, size, state AS index_status,
                to_char(uploaded_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') AS last_modified
            FROM public.documents
            WHERE site_id = %s AND (lower(name), name) > (lower(%s), %s)
            ORDER BY lower(name), name LIMIT %s
            """,
            (site_id, after, after, limit),
        ).fetchall()


def download_paths(pool, site_id: str, names: list[str]) -> list[tuple[str, str | None]]:
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT name, object_path FROM public.documents WHERE site_id = %s AND name = ANY(%s)",
            (site_id, names),
        ).fetchall()
    paths = {row["name"]: row["object_path"] for row in rows}
    return [(name, paths.get(name)) for name in names]


def reserve_upload(pool, site_id: str, name: str, digest: str, object_path: str) -> str | None:
    with pool.connection() as conn:
        existing = conn.execute(
            """
            SELECT state FROM public.documents
            WHERE site_id = %s AND name = %s AND content_hash = %s
                AND state IN ('pending', 'processing', 'indexed')
            """,
            (site_id, name, digest),
        ).fetchone()
        if existing:
            return existing["state"]

        # A crash before publication leaves a tracked object for the worker to remove.
        schedule_cleanup(conn, object_path, hours=2)
        return None


def schedule_cleanup(conn, object_path: str, hours: int = 1) -> None:
    conn.execute(
        """
        INSERT INTO public.storage_cleanup (object_path, run_at)
        VALUES (%s, now() + %s * interval '1 hour')
        ON CONFLICT (object_path) DO NOTHING
        """,
        (object_path, hours),
    )


def publish_upload(pool, site_id: str, name: str, object_path: str, digest: str, size: int) -> str:
    with pool.connection() as conn:
        # Concurrent uploads can finish together even when no document row
        # exists yet. Serialize just the final publication for this site/name.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))", (f"{site_id}/{name}",))
        current = conn.execute(
            """
            SELECT object_path, content_hash, state FROM public.documents
            WHERE site_id = %s AND name = %s FOR UPDATE
            """,
            (site_id, name),
        ).fetchone()
        if current and current["content_hash"] == digest and current["state"] != "failed":
            conn.execute(
                "UPDATE public.storage_cleanup SET run_at = now() WHERE object_path = %s",
                (object_path,),
            )
            return current["state"]

        reserved = conn.execute(
            """
            DELETE FROM public.storage_cleanup
            WHERE object_path = %s AND claim_id IS NULL RETURNING object_path
            """,
            (object_path,),
        ).fetchone()
        if not reserved:
            raise RuntimeError("Upload reservation expired")

        if current:
            # Deleting the previous row also invalidates the old worker claim
            # and cascades to its chunks. Other sessions see the replacement at commit.
            conn.execute("DELETE FROM public.documents WHERE site_id = %s AND name = %s", (site_id, name))
            schedule_cleanup(conn, current["object_path"])
        conn.execute(
            """
            INSERT INTO public.documents (site_id, name, object_path, content_hash, size)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (site_id, name, object_path, digest, size),
        )
        return "pending"


def delete_documents(pool, site_id: str, names: list[str]) -> None:
    with pool.connection() as conn:
        # A common lock order prevents deadlocks between overlapping selections.
        for name in sorted(names):
            removed = conn.execute(
                "DELETE FROM public.documents WHERE site_id = %s AND name = %s RETURNING object_path",
                (site_id, name),
            ).fetchone()
            if removed:
                schedule_cleanup(conn, removed["object_path"])


def claim_document(pool) -> dict | None:
    with pool.connection() as conn:
        return conn.execute(
            """
            WITH next_document AS (
                SELECT site_id, name FROM public.documents
                WHERE state IN ('pending', 'processing') AND run_at <= now()
                ORDER BY run_at, site_id, name LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE public.documents AS d SET
                state = CASE WHEN attempts >= %(max)s THEN 'failed' ELSE 'processing' END,
                attempts = LEAST(attempts + 1, %(max)s),
                claim_id = CASE WHEN attempts < %(max)s THEN %(claim)s::uuid END,
                run_at = now() + interval '15 minutes'
            FROM next_document AS n
            WHERE d.site_id = n.site_id AND d.name = n.name
            RETURNING d.*
            """,
            {"max": MAX_ATTEMPTS, "claim": uuid4()},
        ).fetchone()


def fail_document(pool, job: dict, *, retry: bool) -> None:
    state = "pending" if retry and job["attempts"] < MAX_ATTEMPTS else "failed"
    delay = 15 * 2 ** (job["attempts"] - 1)
    with pool.connection() as conn:
        conn.execute(
            """
            UPDATE public.documents SET state = %s, claim_id = NULL,
                run_at = now() + %s * interval '1 second'
            WHERE site_id = %s AND name = %s AND claim_id = %s
                AND state = 'processing' AND run_at > now()
            """,
            (state, delay, job["site_id"], job["name"], job["claim_id"]),
        )


def complete_document(pool, job: dict, chunks: list[str], embeddings: list[list[float]]) -> bool:
    site_id, name = job["site_id"], job["name"]
    with pool.connection() as conn:
        claimed = conn.execute(
            """
            UPDATE public.documents SET state = 'indexed', claim_id = NULL
            WHERE site_id = %s AND name = %s AND claim_id = %s
                AND state = 'processing' AND run_at > now()
            RETURNING name
            """,
            (site_id, name, job["claim_id"]),
        ).fetchone()
        if not claimed:
            return False

        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO public.document_chunks (site_id, name, position, content, embedding)
                VALUES (%s, %s, %s, %s, %s::vector)
                """,
                (
                    (site_id, name, position, chunk, vector_value(vector))
                    for position, (chunk, vector) in enumerate(zip(chunks, embeddings, strict=True))
                ),
            )
        return True


def search_documents(pool, site_id: str, embedding: list[float], limit: int = 15) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """
            SELECT name AS file_name, content AS document
            FROM public.document_chunks WHERE site_id = %s
            ORDER BY embedding <=> %s::vector LIMIT %s
            """,
            (site_id, vector_value(embedding), limit),
        ).fetchall()
