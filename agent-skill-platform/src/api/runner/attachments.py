"""Seed caller-supplied attachments into a run's working directory.

A start request may carry ``attachments`` (see ``api.models.Attachment``):
arbitrary reference files the caller wants the skill to be able to read. The
platform is content-agnostic — it lands the bytes under ``workspace/inputs/``
and returns a short, skill-neutral manifest naming the files + their paths so
the prompt builder can tell the model where they are. *What* the files are and
*how* to use them is the caller's business, conveyed via ``topic`` and each
attachment's ``description`` — never hard-coded here.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
from typing import TYPE_CHECKING

from _logging import get_logger

if TYPE_CHECKING:
    from ..models import Attachment

logger = get_logger(__name__)

# Sole owner of the in-workspace location. Callers reference attachments by
# name (never by path); only this constant maps a name to where it lands, so
# the path convention can change here without touching any caller or skill.
INPUTS_DIRNAME = "inputs"


def write_attachments(
    workspace: Path, attachments: list[Attachment] | None
) -> str | None:
    """Write ``attachments`` under ``workspace/inputs/`` and return a manifest.

    Returns ``None`` when there is nothing usable to write (no attachments, or
    every entry was rejected), so callers can skip prompt injection entirely.
    A single bad entry (undecodable base64, name that escapes the inputs dir)
    is logged and skipped rather than failing the whole run.
    """
    if not attachments:
        return None

    inputs_dir = workspace / INPUTS_DIRNAME
    inputs_dir.mkdir(parents=True, exist_ok=True)
    base = inputs_dir.resolve()

    lines: list[str] = []
    for att in attachments:
        target = (inputs_dir / att.name).resolve()
        # Defense-in-depth: the model validator already rejects path
        # separators, but re-assert the resolved path stays directly inside
        # the inputs dir before writing.
        if target.parent != base:
            logger.warning(
                "[attachment-skip] name=%r reason=escapes_inputs_dir", att.name
            )
            continue
        try:
            if att.encoding == "base64":
                target.write_bytes(base64.b64decode(att.content, validate=True))
            else:
                target.write_text(att.content, encoding="utf-8")
        except (binascii.Error, ValueError) as exc:
            logger.warning(
                "[attachment-skip] name=%r reason=decode_failed err=%s", att.name, exc
            )
            continue
        except OSError as exc:
            logger.warning(
                "[attachment-skip] name=%r reason=write_failed err=%s", att.name, exc
            )
            continue
        desc = att.description or "(无说明)"
        lines.append(f"- {INPUTS_DIRNAME}/{att.name} — {desc}")
        logger.info(
            "[attachment-written] name=%r encoding=%s bytes=%d",
            att.name,
            att.encoding,
            target.stat().st_size,
        )

    if not lines:
        return None

    return (
        "## 参考附件\n"
        f"本次任务随附以下参考文件,已放在工作目录的 {INPUTS_DIRNAME}/ 下,可按需读取:\n"
        + "\n".join(lines)
    )
