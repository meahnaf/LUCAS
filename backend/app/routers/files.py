import hashlib
import logging
import zipfile
from tempfile import TemporaryFile
from typing import Annotated
from uuid import uuid4

from azure.core.exceptions import AzureError, ResourceNotFoundError
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from ..config import MAX_DOWNLOAD_SIZE, MAX_FILE_SIZE, MAX_FILES, MAX_UPLOAD_SIZE
from ..documents import (
    delete_documents,
    download_paths,
    list_documents,
    publish_upload,
    reserve_upload,
)
from .common import ManagedStream, SiteID, capacity

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])
FileName = Annotated[str, Field(min_length=1, max_length=255)]
BLOCK_SIZE = 1024 * 1024
file_slot = capacity("file_slots", "File transfers are busy. Try again shortly.")


class FileSelection(BaseModel):
    selected_files: list[FileName] = Field(min_length=1, max_length=MAX_FILES)


def validate_name(name: str) -> str:
    if (
        not name
        or name in (".", "..")
        or len(name.encode()) > 255
        or "/" in name
        or "\\" in name
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
    ):
        raise HTTPException(400, "Invalid file name")
    return name


def selected_names(selection: FileSelection) -> list[str]:
    return list(dict.fromkeys(validate_name(name) for name in selection.selected_files))


@router.get("")
def get_files(
    site: SiteID,
    request: Request,
    after: Annotated[str, Query(max_length=255, pattern=r"^[^\x00]*$")] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    """Pass the last name as `after` for the next page."""
    state = request.app.state
    return list_documents(state.pool, site, after, limit)


def archive_files(storage, paths, output) -> int:
    total = 0
    try:
        with zipfile.ZipFile(output, mode="w") as archive:
            for name, path in paths:
                if path is None:
                    raise HTTPException(404, "A selected file was not found")
                client = storage.get_file_client(path)
                if total + client.get_file_properties().size > MAX_DOWNLOAD_SIZE:
                    raise HTTPException(413, "Selected files exceed the download limit")
                with archive.open(name, "w") as entry:
                    for chunk in client.download_file().chunks():
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_SIZE:
                            raise HTTPException(413, "Selected files exceed the download limit")
                        entry.write(chunk)
    except ResourceNotFoundError as exc:
        if exc.error_code not in ("PathNotFound", "BlobNotFound"):
            raise
        raise HTTPException(404, "A selected file was not found") from exc
    size = output.tell()
    output.seek(0)
    return size


def temporary_archive():
    # Also closes on disconnect before the first response chunk is requested.
    with TemporaryFile() as archive:
        yield archive


@router.post("/download", dependencies=[file_slot])
def download_files(
    site: SiteID,
    selection: FileSelection,
    request: Request,
    archive=Depends(temporary_archive, scope="request"),
):
    paths = download_paths(request.app.state.pool, site, selected_names(selection))
    size = archive_files(request.app.state.storage, paths, archive)

    async def stream_archive():
        while chunk := await run_in_threadpool(archive.read, BLOCK_SIZE):
            yield chunk

    return ManagedStream(
        stream_archive(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="files.zip"', "Content-Length": str(size)},
    )


def store_upload(pool, storage, site: str, uploaded: UploadFile) -> dict:
    digest = hashlib.sha256()
    while chunk := uploaded.file.read(BLOCK_SIZE):
        digest.update(chunk)
    content_hash = digest.hexdigest()
    object_path = uuid4().hex
    state = reserve_upload(pool, site, uploaded.filename, content_hash, object_path)
    if state is None:
        uploaded.file.seek(0)
        storage.get_file_client(object_path).upload_data(
            uploaded.file, length=uploaded.size, overwrite=False, chunk_size=4 * BLOCK_SIZE
        )
        state = publish_upload(pool, site, uploaded.filename, object_path, content_hash, uploaded.size)
    return {"filename": uploaded.filename, "status": "uploaded", "index_status": state}


@router.post("/upload", status_code=202, dependencies=[file_slot])
async def upload_files(site: SiteID, request: Request):
    async with request.form(max_files=MAX_FILES, max_fields=0) as form:
        uploaded_files = form.getlist("uploaded_files")
        if not uploaded_files or len(uploaded_files) != len(form.multi_items()):
            raise HTTPException(400, "Send files under uploaded_files")
        names = set()
        for uploaded in uploaded_files:
            if not isinstance(uploaded, UploadFile) or not uploaded.filename or not uploaded.size:
                raise HTTPException(400, "All uploaded files must have a name and content")
            validate_name(uploaded.filename)
            if uploaded.filename in names:
                raise HTTPException(400, "Each file in an upload must have a different name")
            names.add(uploaded.filename)
            if uploaded.size > MAX_FILE_SIZE:
                raise HTTPException(413, "Each file must be at most 32 MiB")
        if sum(uploaded.size for uploaded in uploaded_files) > MAX_UPLOAD_SIZE:
            raise HTTPException(413, "Total upload size must be at most 64 MiB")

        result = []
        for uploaded in uploaded_files:
            result.append(
                await run_in_threadpool(
                    store_upload, request.app.state.pool, request.app.state.storage, site, uploaded
                )
            )
        return {"message": f"{len(result)} files accepted for indexing.", "uploaded_files": result}


@router.post("/delete")
def delete_files(site: SiteID, selection: FileSelection, request: Request):
    delete_documents(request.app.state.pool, site, selected_names(selection))
    return {"status": "success", "message": "Files deleted successfully"}


async def storage_error(_request: Request, exc: AzureError):
    logger.warning("Document storage request failed (%s)", type(exc).__name__)
    return JSONResponse({"detail": "Document storage is temporarily unavailable"}, status_code=503)
