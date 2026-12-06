"""Resource listing + download (session-scoped).

Download path applies ``sanitize_text`` to text-mime files before they
leave the server — the skill's ``Write`` tool puts assistant-authored
content (markdown reports, JSON dumps) on disk as-is, so this endpoint
is the last egress where ``mcp__<server>__<tool>`` literals, absolute
paths, etc. get redacted. Binary mimes (PDF / images / generic
octet-stream) ship via ``FileResponse`` unchanged.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from slowapi import Limiter

from security import sanitize_text, scan_output_patterns

from .. import sessions, storage
from ._responses import http_error

# Mimes whose body we sanitize before returning. ``application/json`` is
# excluded because sanitize is text-level (it doesn't parse), and we'd
# rather not silently inject ``[内部工具]`` placeholders into structured
# data that downstream consumers may parse. Reports the user actually
# reads land in markdown/html/plain text.
_SANITIZE_MIMES = frozenset(
    {
        "text/markdown",
        "text/html",
        "text/plain",
        "text/csv",
    }
)

# Don't load arbitrarily large files into memory just to scan them.
# Anything over this cap streams via ``FileResponse`` as-is (very large
# text outputs are unusual for our reports — biggest seen ~200 KB).
_SANITIZE_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB


def _content_disposition_header(disposition_type: str, filename: str) -> str:
    """Build an RFC 5987 filename parameter without raw header-control bytes."""
    return f"{disposition_type}; filename*=utf-8''{quote(filename, safe='')}"


def _serve_with_sanitize(
    path: Path,
    *,
    media_type: str,
    filename: str,
    content_disposition_type: str,
    source: str,
) -> Response:
    """Sanitize + scan a text-mime file body, return as ``Response``.

    Caller has already verified the file exists. UTF-8 with ``replace``
    error handling — a malformed byte shouldn't 500 the download path,
    and the sanitized output stays a string regardless.
    """
    if path.stat().st_size > _SANITIZE_MAX_BYTES:
        # Outsize text file — log + fall back to raw FileResponse. The
        # alternative (load + sanitize multi-MiB into memory per request)
        # has worse failure modes than serving the unsanitized blob;
        # large text outputs aren't a realistic leak surface anyway.
        return FileResponse(
            path=path,
            media_type=media_type,
            filename=filename,
            content_disposition_type=content_disposition_type,
        )
    raw = path.read_bytes().decode("utf-8", errors="replace")
    cleaned = sanitize_text(raw)
    scan_output_patterns(cleaned, source=source)
    return Response(
        content=cleaned.encode("utf-8"),
        media_type=media_type + "; charset=utf-8",
        headers={
            "content-disposition": _content_disposition_header(
                content_disposition_type,
                filename,
            ),
        },
    )


def register(app: FastAPI, limiter: Limiter) -> None:
    @app.get("/api/v1/sessions/{session_id}/resources")
    @limiter.limit("100/minute")
    async def list_resources(request: Request, session_id: str):
        # Session row in SQLite expires at SESSION_TTL_HOURS (24h default) but
        # the on-disk deliverables under results/{sid}/ live until
        # RESULTS_TTL_HOURS (168h). During that window storage.list_session_resources
        # still has a filesystem fallback — let it through so old download links
        # work even after the session metadata is evicted.
        resources = storage.list_session_resources(session_id)
        session_known = sessions.get(
            session_id
        ) is not None or sessions.get_sdk_session(session_id)
        if not session_known and not resources:
            raise http_error(
                request.state.request_id, 404, f"Session not found: {session_id}"
            )
        return {
            "session_id": session_id,
            "resources": resources,
        }

    @app.get("/api/v1/sessions/{session_id}/resources/{resource_id}")
    @limiter.limit("100/minute")
    async def download_resource(request: Request, session_id: str, resource_id: str):
        entry = storage.get_resource_entry(resource_id)
        if entry is None:
            # Scope the filesystem fallback to the URL's session so it can
            # never resolve another session's deliverable. The DB path below
            # enforces the same ownership check (entry.session_id mismatch).
            path = storage.get_resource_path(resource_id, session_id=session_id)
            if path is None:
                raise http_error(
                    request.state.request_id, 404, f"Resource not found: {resource_id}"
                )
            mt = storage.media_type(path.name)
            if mt in _SANITIZE_MIMES:
                return _serve_with_sanitize(
                    path,
                    media_type=mt,
                    filename=path.name,
                    content_disposition_type="attachment",
                    source="resource",
                )
            return FileResponse(
                path=path,
                media_type=mt,
                filename=path.name,
            )
        if entry.session_id != session_id:
            raise http_error(
                request.state.request_id,
                404,
                f"Resource {resource_id} does not belong to session {session_id}",
            )
        if not entry.path.exists():
            raise http_error(
                request.state.request_id, 404, f"File missing: {resource_id}"
            )
        disposition = "inline" if entry.media_type == "text/html" else "attachment"
        if entry.media_type in _SANITIZE_MIMES:
            return _serve_with_sanitize(
                entry.path,
                media_type=entry.media_type,
                filename=entry.filename,
                content_disposition_type=disposition,
                source="resource",
            )
        return FileResponse(
            path=entry.path,
            media_type=entry.media_type,
            filename=entry.filename,
            content_disposition_type=disposition,
        )
