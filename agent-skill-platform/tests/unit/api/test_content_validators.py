from __future__ import annotations

import json
from pathlib import Path

from api.runner import content_validators as validators


def _write(path: Path, content: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_figures_validator_reports_invalid_figures(tmp_path, monkeypatch):
    import mcp_servers.figures as figmod

    path = _write(tmp_path / "figures.json", json.dumps([{"id": "bad"}]))
    monkeypatch.setattr(figmod, "validate_figures_file", lambda _p: False)

    issue = validators.validate_known_output_content(
        path, "figures.json", "application/json"
    )

    assert issue == "invalid_figures"


def test_figures_validator_ignores_non_text_media(tmp_path, monkeypatch):
    import mcp_servers.figures as figmod

    path = _write(tmp_path / "figures.json", json.dumps([{"id": "bad"}]))

    def _boom(_p):
        raise AssertionError("figures validator must not run for binary media")

    monkeypatch.setattr(figmod, "validate_figures_file", _boom)

    assert validators.validate_known_output_content(path, "figures.json", None) is None


def test_pptx_validator_reports_invalid_deck(tmp_path, monkeypatch):
    import mcp_servers.pptx as pptxmod

    path = _write(tmp_path / "presentation.pptx", "PKfake")
    monkeypatch.setattr(pptxmod, "validate_deck_file", lambda _p: {"ok": False})

    issue = validators.validate_known_output_content(
        path,
        "presentation.pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )

    assert issue == "invalid_deck"


def test_content_validator_skips_oversized_artifacts(tmp_path, monkeypatch):
    import mcp_servers.pptx as pptxmod

    path = _write(tmp_path / "presentation.pptx", "PKfake-bytes")
    monkeypatch.setattr(validators, "_PPTX_MAX_BYTES", 4)

    def _boom(_p):
        raise AssertionError("deck validator must not run for oversized artifact")

    monkeypatch.setattr(pptxmod, "validate_deck_file", _boom)

    assert validators.validate_known_output_content(path, "presentation.pptx", None) is None


def test_default_content_validators_contains_known_validator():
    assert validators.default_content_validators() == (
        validators.validate_known_output_content,
    )
