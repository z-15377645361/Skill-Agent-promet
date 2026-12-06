"""Runner-owned validators for declared output content."""

from __future__ import annotations

from pathlib import Path

from _logging import get_logger
from api.storage.scanner import ContentValidator

logger = get_logger(__name__)

# Size caps for the content gate. The validators read whole artifacts on the
# event-loop sync path (figures -> node SSR; pptx -> OOXML parse), so a
# pathologically large own-session artifact could stall its own request. Over
# the cap -> fail open (skip validation), same stance as any other "can't
# validate cleanly".
_FIGURES_MAX_BYTES = 8 * 1024 * 1024
_PPTX_MAX_BYTES = 64 * 1024 * 1024


def _is_text_media(media_type: str | None) -> bool:
    if not media_type:
        return False
    mt = media_type.split(";", 1)[0].strip().lower()
    return mt.startswith("text/") or mt in {
        "application/json",
        "application/xml",
        "application/yaml",
        "application/x-yaml",
        "application/javascript",
        "application/x-www-form-urlencoded",
        "image/svg+xml",
    }


def _over_size_cap(path: Path, cap: int) -> bool:
    try:
        too_big = path.stat().st_size > cap
    except OSError:
        return True
    if too_big:
        logger.warning(
            "[content-gate] %s over %d-byte cap - skipping validation",
            path.name,
            cap,
        )
    return too_big


def validate_known_output_content(
    path: Path,
    name: str,
    media_type: str | None,
) -> str | None:
    """Return a hard-gate issue id for known declared-output content defects."""
    from mcp_servers.figures import FIGURES_JSON_BASENAME, validate_figures_file

    if name == FIGURES_JSON_BASENAME and _is_text_media(media_type):
        if _over_size_cap(path, _FIGURES_MAX_BYTES):
            return None
        if validate_figures_file(path) is False:
            return "invalid_figures"
        return None

    if name.endswith(".pptx"):
        if _over_size_cap(path, _PPTX_MAX_BYTES):
            return None
        from mcp_servers.pptx import validate_deck_file

        verdict = validate_deck_file(path)
        if verdict.get("ok") is False:
            return "invalid_deck"
        return None

    return None


def default_content_validators() -> tuple[ContentValidator, ...]:
    return (validate_known_output_content,)
