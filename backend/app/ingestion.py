from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import tiktoken
from llama_parse import LlamaParse
from llama_parse.base import SUPPORTED_FILE_TYPES

from .ai import embedding_vectors


class UnindexableDocument(ValueError):
    pass


def read_pages(path: Path, parser: LlamaParse):
    # Plain text needs no external parsing job. Keep the provider fallback for
    # older non-UTF-8 text files.
    if path.suffix.lower() in {".txt", ".md"}:
        try:
            yield path.read_text(encoding="utf-8-sig")
            return
        except UnicodeDecodeError:
            pass
    if path.suffix.lower() not in SUPPORTED_FILE_TYPES:
        raise UnindexableDocument("Unsupported document type or encoding")
    # This SDK prints the file path and raw provider response even in quiet
    # mode. Keep errors in the worker's structured retry path instead.
    with redirect_stdout(None):
        pages = parser.load_data(str(path))
    for page in pages:
        yield page.text


def process_document(storage, parser: LlamaParse, embedding_client, deployment: str, job: dict):
    with TemporaryDirectory(prefix="lucas-") as directory:
        file_path = Path(directory, Path(job["name"]).name)
        with file_path.open("wb") as output:
            storage.get_file_client(job["object_path"]).download_file().readinto(output)

        chunks = split_pages(read_pages(file_path, parser))

    vectors = []
    for start in range(0, len(chunks), 64):
        batch = chunks[start : start + 64]
        response = embedding_client.embeddings.create(model=deployment, input=batch)
        vectors.extend(embedding_vectors(response, len(batch)))
    return chunks, vectors


def split_pages(pages) -> list[str]:
    encoding = tiktoken.get_encoding("cl100k_base")
    chunks = []
    for text in pages:
        if len(text) > 1_000_000:
            raise UnindexableDocument("Parsed page exceeds the character limit")
        tokens = encoding.encode_ordinary(text.replace("\x00", ""))
        for start in range(0, len(tokens), 512 - 72):
            chunk = encoding.decode(tokens[start : start + 512]).strip()
            if chunk:
                chunks.append(chunk)
                if len(chunks) > 500:
                    raise UnindexableDocument("Parsed document exceeds the indexing limit")
            if start + 512 >= len(tokens):
                break

    if not chunks:
        raise UnindexableDocument("Document contains no indexable text")

    return chunks
