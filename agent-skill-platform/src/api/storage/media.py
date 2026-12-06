"""Filename → MIME type lookup.

Pure data — no side effects, easy to extend by adding entries.
"""

from __future__ import annotations

from pathlib import Path

_MEDIA_TYPE_MAP: dict[str, str] = {
    ".md": "text/markdown",
    ".html": "text/html",
    ".json": "application/json",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

DEFAULT_MEDIA_TYPE = "application/octet-stream"


def media_type(filename: str) -> str:
    """Return the MIME type for a filename (extension match, lowercased)."""
    return _MEDIA_TYPE_MAP.get(Path(filename).suffix.lower(), DEFAULT_MEDIA_TYPE)
