import contextlib
import io
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from anyio import WouldBlock
from fastapi.testclient import TestClient
from llama_parse import LlamaParse

from app.ai import embedding_vectors
from app.config import SITES
from app.ingestion import UnindexableDocument, read_pages, split_pages
from app.main import app
from app.routers.common import ManagedStream
from app.worker import create_parser


class IngestionTests(unittest.TestCase):
    @patch.dict(os.environ, LLAMA_CLOUD_API_KEY="test")
    def test_parser_service_failure_reaches_retry_handler(self):
        parser = create_parser()
        with (
            patch.object(LlamaParse, "_create_job", side_effect=TimeoutError),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(TimeoutError),
        ):
            list(read_pages(Path("example.pdf"), parser))

    def test_empty_text_and_unsupported_files_are_permanent_failures(self):
        with self.assertRaises(UnindexableDocument):
            split_pages(["   ", "\x00"])
        with self.assertRaises(UnindexableDocument):
            list(read_pages(Path("example.invalid"), Mock()))

    def test_embedding_batches_must_have_one_vector_per_input(self):
        first = SimpleNamespace(index=0, embedding=[0.5] * 1536)
        second = SimpleNamespace(index=1, embedding=[0.1] * 1536)
        self.assertEqual(
            embedding_vectors(SimpleNamespace(data=[second, first]), 2),
            [first.embedding, second.embedding],
        )
        for data in [[first], [first, first], [second, second]]:
            with self.assertRaises(ValueError):
                embedding_vectors(SimpleNamespace(data=data), 2)


class RequestTests(unittest.TestCase):
    def setUp(self):
        # These checks must run before accessing the database or external providers.
        self.enterContext(patch.dict(SITES, {"site": "Test site"}, clear=True))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_only_configured_sites_are_accessible(self):
        self.assertEqual(self.client.get("/api/sites").json(), [{"id": "site", "name": "Test site"}])
        self.assertEqual(self.client.get("/api/sites/unknown/files").status_code, 404)
        self.assertEqual(self.client.get("/api/sites/site/chat").status_code, 405)

    def test_oversized_json_with_and_without_content_length(self):
        oversized = b" " * (256 * 1024 + 1)
        for body in (oversized, iter([oversized[:1024], oversized[1024:]])):
            result = self.client.post(
                "/api/sites/site/chat", headers={"Content-Type": "application/json"}, content=body
            )
            self.assertEqual(result.status_code, 413, result.text)

    def test_busy_chat_returns_http_error_before_streaming(self):
        limiter = Mock()
        limiter.acquire_nowait.side_effect = WouldBlock
        with patch.object(app.state, "chat_slots", limiter, create=True):
            result = self.client.post("/api/sites/site/chat", json={"message": "test"})
        self.assertEqual(result.status_code, 429)
        self.assertIn("retry-after", result.headers)
        limiter.release.assert_not_called()

    def test_duplicate_file_names_rejected_before_storage(self):
        limiter = Mock()
        with patch.object(app.state, "file_slots", limiter, create=True):
            result = self.client.post(
                "/api/sites/site/files/upload",
                files=[("uploaded_files", ("one.txt", b"1")), ("uploaded_files", ("one.txt", b"2"))],
            )
        self.assertEqual(result.status_code, 400)
        limiter.release.assert_called_once()


class DisconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_during_send_closes_generator_immediately(self):
        closed = False

        async def chunks():
            nonlocal closed
            try:
                yield "fragment"
            finally:
                closed = True

        async def send(message):
            if message["type"] == "http.response.body":
                raise BrokenPipeError

        response = ManagedStream(chunks())
        with self.assertRaises(BrokenPipeError):
            await response.stream_response(send)
        self.assertTrue(closed)
