from typing import Any

from fastapi import Response
from fastapi.responses import StreamingResponse


def byte_range(value: str | None, size: int) -> tuple[int, int] | None:
    """將單一 HTTP byte range 正規化為包含端點的範圍。"""
    if not value:
        return 0, size - 1
    unit, sep, spec = value.partition("=")
    first, dash, last = spec.partition("-")
    if (
        size <= 0 or not sep or unit.lower() != "bytes" or not dash
        or not (first or last)
        or any(part and (not part.isascii() or not part.isdecimal() or len(part) > 20)
               for part in (first, last))
    ):
        return None
    if not first:
        count = int(last)
        return (max(0, size - count), size - 1) if count > 0 else None
    start = int(first)
    stop = min(int(last), size - 1) if last else size - 1
    return (start, stop) if start <= stop else None


def stream_media(
    storage: Any,
    key: str,
    size: int,
    content_type: str,
    range_header: str | None,
    *,
    media_source: str | None = None,
) -> Response:
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
    if media_source:
        headers["X-GSL-Media-Source"] = media_source
    span = byte_range(range_header, size)
    if span is None:
        return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    start, stop = span
    headers["Content-Length"] = str(max(0, stop - start + 1))
    if range_header:
        headers["Content-Range"] = f"bytes {start}-{stop}/{size}"
    obj = storage.get_object_range(key, start, stop) if range_header else storage.get_object_range(key)
    body = obj["body"]

    def chunks():
        try:
            yield from body.iter_chunks(chunk_size=256 * 1024)
        finally:
            close = getattr(body, "close", None)
            if close is not None:
                close()

    return StreamingResponse(
        chunks(), status_code=206 if range_header else 200, media_type=content_type, headers=headers
    )
