from typing import Annotated

from anyio import CancelScope, WouldBlock
from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.types import Send

from ..config import SITES


async def configured_site(site_id: str) -> str:
    if site_id not in SITES:
        raise HTTPException(404, "Unknown site")
    return site_id


SiteID = Annotated[str, Depends(configured_site)]


def capacity(slots: str, message: str):
    # A request dependency owns the slot until the last byte or disconnect.
    # Acquiring inside a streaming generator would send HTTP 200 before a refusal.
    async def acquire(request: Request):
        limiter = getattr(request.app.state, slots)
        try:
            limiter.acquire_nowait()
        except WouldBlock as exc:
            raise HTTPException(429, message, headers={"Retry-After": "2"}) from exc
        try:
            yield
        finally:
            limiter.release()

    return Depends(acquire, scope="request")


class ManagedStream(StreamingResponse):
    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # A disconnect during send leaves the generator suspended at yield.
            # Close its provider stream or temporary file before releasing capacity.
            with CancelScope(shield=True):
                await self.body_iterator.aclose()
