from pathlib import Path

from skill_report_validators import pptx


def test_non_zip_bytes_reports_error():
    out = pptx.validate_deck_bytes(b"not a pptx")
    assert out["ok"] is False
    assert "error" in out


def test_constants_match_tool_identity():
    assert pptx.SERVER_NAME == "pptx"
    assert pptx.TOOL_NAME == "validate_deck"
    assert isinstance(pptx.TOOL_DESCRIPTION, str) and pptx.TOOL_DESCRIPTION
    assert pptx.PATH_INPUT_SCHEMA["type"] == "object"


def test_validate_deck_file_missing(tmp_path: Path):
    out = pptx.validate_deck_file(tmp_path / "nope.pptx")
    assert out["ok"] is False
