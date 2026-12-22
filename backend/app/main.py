import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager, closing

import httpx
from anyio import CapacityLimiter
from azure.core.exceptions import AzureError
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from openai import AsyncOpenAI
from psycopg import OperationalError
from starlette.types import ASGIApp, Receive, Scope, Send

from .ai import embedding_client
from .config import MAX_UPLOAD_SIZE, SITES, positive_int, required
from .database import database_ready, open_pool
from .routers import chat, files
from .storage import open_storage

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("azure").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.embedding_deployment = required("AZURE_OPENAI_EMBEDDING_DEPLOYMENT")
    app.state.chat_model = os.getenv("OPENAI_CHAT_MODEL", "gpt-4o-mini")
    app.state.cohere_key = os.getenv("COHERE_API_KEY")
    app.state.chat_slots = CapacityLimiter(positive_int("CHAT_CONCURRENCY", 16))
    app.state.file_slots = CapacityLimiter(positive_int("FILE_CONCURRENCY", 4))
    async with AsyncExitStack() as stack:
        app.state.pool = stack.enter_context(closing(open_pool()))
        app.state.storage = stack.enter_context(open_storage())
        app.state.embeddings = await stack.enter_async_context(embedding_client(asynchronous=True))
        app.state.chat = await stack.enter_async_context(
            AsyncOpenAI(api_key=required("OPENAI_API_KEY"), timeout=30, max_retries=1)
        )
        app.state.http = await stack.enter_async_context(httpx.AsyncClient(timeout=8))
        yield


class RequestSizeLimit:
    """Bound input before JSON decoding or multipart spooling, even without Nginx."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)

        # Allow 1 MiB for multipart headers in addition to the file payload.
        limit = MAX_UPLOAD_SIZE + 1024 * 1024 if scope["path"].endswith("/upload") else 256 * 1024
        length = Request(scope).headers.get("content-length")
        if length and (not length.isdecimal() or len(length) > 16 or int(length) > limit):
            response = JSONResponse({"detail": "Request body too large"}, status_code=413)
            return await response(scope, receive, send)

        async def limited_receive():
            nonlocal limit
            message = await receive()
            limit -= len(message.get("body", b""))
            if limit < 0:
                raise HTTPException(413, "Request body too large")
            return message

        await self.app(scope, limited_receive, send)


app = FastAPI(
    title="LUCAS",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
app.add_middleware(RequestSizeLimit)
app.include_router(chat.router, prefix="/api/sites/{site_id}")
app.include_router(files.router, prefix="/api/sites/{site_id}")
app.add_exception_handler(AzureError, files.storage_error)


@app.exception_handler(OperationalError)
async def database_error(_request: Request, exc: OperationalError):
    logger.warning("Database request failed (%s)", type(exc).__name__)
    return JSONResponse({"detail": "Database is temporarily unavailable"}, status_code=503)


@app.get("/api/sites")
async def list_sites():
    return [{"id": site_id, "name": name} for site_id, name in SITES.items()]


@app.get("/api/health/live", include_in_schema=False)
async def live():
    return {"status": "ok"}


@app.get("/api/health/ready", include_in_schema=False)
async def ready(request: Request):
    if not await run_in_threadpool(database_ready, request.app.state.pool):
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}
