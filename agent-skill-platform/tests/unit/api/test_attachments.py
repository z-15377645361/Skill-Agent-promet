"""Caller-supplied run attachments: model validation + workspace seeding.

The platform is content-agnostic — it lands arbitrary files under
``workspace/inputs/`` and emits a skill-neutral manifest. No CSIP / prompt
code is involved, so conversational skills are unaffected.
"""

import base64

import pytest
from pydantic import ValidationError

from api.models import AsyncStartRequest, Attachment, SkillRunRequest
from api.runner.attachments import INPUTS_DIRNAME, write_attachments

# ---------------------------------------------------------------------------
# Attachment model validation
# ---------------------------------------------------------------------------


def test_attachment_defaults_to_utf8_text():
    a = Attachment(name="figures.json", content="[]")
    assert a.encoding == "utf-8"
    assert a.description is None


@pytest.mark.parametrize("bad", ["../escape", "a/b.json", "a\\b.json", ".", "..", "  "])
def test_attachment_rejects_path_like_names(bad):
    with pytest.raises(ValidationError):
        Attachment(name=bad, content="x")


def test_attachment_strips_surrounding_whitespace_in_name():
    assert Attachment(name="  report.md  ", content="x").name == "report.md"


def test_request_attachments_optional_and_capped():
    assert SkillRunRequest(topic="t").attachments is None
    too_many = [{"name": f"f{i}.txt", "content": "x"} for i in range(9)]
    with pytest.raises(ValidationError):
        SkillRunRequest(topic="t", attachments=too_many)


def test_async_request_also_carries_attachments():
    req = AsyncStartRequest(
        topic="t", attachments=[{"name": "figures.json", "content": "[]"}]
    )
    assert req.attachments[0].name == "figures.json"


# ---------------------------------------------------------------------------
# write_attachments — workspace seeding + manifest
# ---------------------------------------------------------------------------


def test_write_attachments_lands_files_and_returns_manifest(tmp_path):
    note = write_attachments(
        tmp_path,
        [
            Attachment(name="figures.json", content='[{"id":1}]', description="图表数据"),
            Attachment(name="report.md", content="# R"),
        ],
    )
    inputs = tmp_path / INPUTS_DIRNAME
    assert (inputs / "figures.json").read_text() == '[{"id":1}]'
    assert (inputs / "report.md").read_text() == "# R"
    # Manifest names each file by its landed path + description (or a placeholder).
    assert f"{INPUTS_DIRNAME}/figures.json — 图表数据" in note
    assert f"{INPUTS_DIRNAME}/report.md — (无说明)" in note


def test_write_attachments_none_when_empty(tmp_path):
    assert write_attachments(tmp_path, None) is None
    assert write_attachments(tmp_path, []) is None


def test_write_attachments_decodes_base64(tmp_path):
    raw = b"\x89PNG\r\n binary"
    note = write_attachments(
        tmp_path,
        [
            Attachment(
                name="logo.png",
                content=base64.b64encode(raw).decode(),
                encoding="base64",
            )
        ],
    )
    assert (tmp_path / INPUTS_DIRNAME / "logo.png").read_bytes() == raw
    assert note is not None


def test_write_attachments_skips_bad_base64_without_failing(tmp_path):
    # One bad entry is skipped (logged), good entries still land.
    note = write_attachments(
        tmp_path,
        [
            Attachment(name="broken.bin", content="not-base64!!!", encoding="base64"),
            Attachment(name="ok.txt", content="hi"),
        ],
    )
    inputs = tmp_path / INPUTS_DIRNAME
    assert not (inputs / "broken.bin").exists()
    assert (inputs / "ok.txt").read_text() == "hi"
    assert "broken.bin" not in note
    assert "ok.txt" in note
