"""Manifest-driven output collection."""

import json
from dataclasses import dataclass
from pathlib import Path

from api.storage import scanner


def _write(path: Path, content: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@dataclass
class _Spec:
    """Stand-in for ``OutputSpec`` — duck-typed by ``collect_declared_outputs``.

    Using a local stand-in keeps the storage tests independent of the csip
    package import order.
    """

    name: str
    media_type: str | None = None
    required: bool = True
    description: str | None = None


# ---------------------------------------------------------------------------
# output_dir / collect_declared_outputs
# ---------------------------------------------------------------------------


def test_output_dir_returns_workspace_output_subdir(tmp_path):
    assert scanner.output_dir(tmp_path) == tmp_path / scanner.OUTPUT_SUBDIR


def test_collect_returns_existing_files_in_manifest_order(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "final_report.md", "# report")
    _write(out / "report.html", "<html/>")

    specs = [
        _Spec(name="final_report.md", media_type="text/markdown"),
        _Spec(name="report.html", media_type="text/html"),
    ]
    collected = scanner.collect_declared_outputs(workspace, specs)
    assert [c.name for c in collected] == ["final_report.md", "report.html"]
    assert all(c.exists for c in collected)
    assert all(c.source_path.is_file() for c in collected)


def test_collect_marks_missing_files_with_exists_false(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)

    specs = [_Spec(name="absent.md")]
    collected = scanner.collect_declared_outputs(workspace, specs)
    assert len(collected) == 1
    assert collected[0].exists is False
    # source_path is still populated so callers can include it in audit logs
    assert collected[0].source_path == workspace / "output" / "absent.md"


def test_collect_ignores_files_not_declared(tmp_path):
    """Files written into output/ that aren't declared in the manifest are
    silently ignored — manifest is the only registration channel."""
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "declared.md")
    _write(out / "stray.md")

    collected = scanner.collect_declared_outputs(workspace, [_Spec(name="declared.md")])
    assert [c.name for c in collected] == ["declared.md"]


def test_collect_rejects_symlinks(tmp_path):
    """Symlinks under output/ are not eligible — exists=False."""
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    real = _write(tmp_path / "real.md")
    (out / "linked.md").symlink_to(real)

    collected = scanner.collect_declared_outputs(workspace, [_Spec(name="linked.md")])
    assert collected[0].exists is False


def test_collect_returns_empty_for_empty_manifest(tmp_path):
    assert scanner.collect_declared_outputs(tmp_path, []) == []


def test_collect_skips_specs_without_name(tmp_path):
    @dataclass
    class _NoName:
        media_type: str = "text/plain"

    collected = scanner.collect_declared_outputs(tmp_path, [_NoName()])
    assert collected == []


# ---------------------------------------------------------------------------
# scan_output_files — output/-wide display scan (declared=final, else=intermediate)
# ---------------------------------------------------------------------------


def test_scan_classifies_declared_as_final_undeclared_as_intermediate(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "report.html", "<html/>")
    _write(out / "final_report.md", "# report")
    _write(out / "product_innovation.html", "<html/>")  # undeclared, whitelisted

    specs = [
        _Spec(name="final_report.md", media_type="text/markdown"),
        _Spec(name="report.html", media_type="text/html"),
    ]
    scanned = scanner.scan_output_files(workspace, specs)
    by_name = {s.name: s for s in scanned}
    assert by_name["final_report.md"].role == scanner.ROLE_FINAL
    assert by_name["report.html"].role == scanner.ROLE_FINAL
    assert by_name["product_innovation.html"].role == scanner.ROLE_INTERMEDIATE
    # declared carry their media_type; intermediate defer to registry inference
    assert by_name["report.html"].media_type == "text/html"
    assert by_name["product_innovation.html"].media_type is None


def test_scan_lists_finals_first_in_manifest_order(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "final_report.md")
    _write(out / "report.html")
    _write(out / "aaa_intermediate.md")  # sorts before finals alphabetically

    specs = [
        _Spec(name="final_report.md"),
        _Spec(name="report.html"),
    ]
    scanned = scanner.scan_output_files(workspace, specs)
    # finals first (manifest order), then intermediates (sorted) — not alpha overall
    assert [s.name for s in scanned] == [
        "final_report.md",
        "report.html",
        "aaa_intermediate.md",
    ]


def test_scan_skips_non_whitelisted_undeclared_files(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "report.html")
    _write(out / "data.json", "{}")  # undeclared, NOT whitelisted
    _write(out / "chart.png", "x")  # undeclared, NOT whitelisted

    scanned = scanner.scan_output_files(workspace, [_Spec(name="report.html")])
    assert [s.name for s in scanned] == ["report.html"]


def test_scan_includes_declared_output_with_non_whitelisted_suffix(tmp_path):
    """Declared outputs bypass the whitelist — author opted in by declaring.

    Mirrors the audit skill's ``SKILL.md.patched`` deliverable.
    """
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "SKILL.md.patched", "patched")

    scanned = scanner.scan_output_files(
        workspace,
        [_Spec(name="SKILL.md.patched", media_type="text/markdown")],
    )
    assert [s.name for s in scanned] == ["SKILL.md.patched"]
    assert scanned[0].role == scanner.ROLE_FINAL


def test_scan_skips_missing_declared_outputs(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "report.html")

    scanned = scanner.scan_output_files(
        workspace,
        [_Spec(name="report.html"), _Spec(name="final_report.md")],  # md absent
    )
    assert [s.name for s in scanned] == ["report.html"]


def test_scan_rejects_symlinks(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    real = _write(tmp_path / "real.md")
    (out / "linked.md").symlink_to(real)

    scanned = scanner.scan_output_files(workspace, [])
    assert scanned == []


def test_scan_empty_when_no_output_dir(tmp_path):
    assert scanner.scan_output_files(tmp_path / "ws", [_Spec(name="x.md")]) == []


def test_scan_intermediate_only_when_no_declared_match(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "notes.md")
    _write(out / "draft.html")

    scanned = scanner.scan_output_files(workspace, [_Spec(name="report.html")])
    # report.html declared-but-absent → skipped; both real files are intermediate
    assert {s.name: s.role for s in scanned} == {
        "draft.html": scanner.ROLE_INTERMEDIATE,
        "notes.md": scanner.ROLE_INTERMEDIATE,
    }


def test_scan_includes_whitelisted_files_in_output_subdirectories(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "steps" / "step1.md")
    _write(out / "steps" / "step2.html")
    _write(out / "steps" / "raw.json", "{}")

    scanned = scanner.scan_output_files(workspace, [])

    assert [s.name for s in scanned] == ["steps/step1.md", "steps/step2.html"]
    assert all(s.role == scanner.ROLE_INTERMEDIATE for s in scanned)
    assert scanned[0].source_path == out / "steps" / "step1.md"


# ---------------------------------------------------------------------------
# missing_required
# ---------------------------------------------------------------------------


def test_missing_required_returns_only_required_misses(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "exists.md")

    specs = [
        _Spec(name="exists.md", required=True),
        _Spec(name="absent_required.md", required=True),
        _Spec(name="absent_optional.md", required=False),
    ]
    collected = scanner.collect_declared_outputs(workspace, specs)
    assert scanner.missing_required(collected) == ["absent_required.md"]


# ---------------------------------------------------------------------------
# Format checks — empty / invalid_utf8 for text-typed outputs
# ---------------------------------------------------------------------------


def test_collect_flags_empty_file_with_format_issue(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    (out / "empty.md").write_text("", encoding="utf-8")  # 0 bytes

    [c] = scanner.collect_declared_outputs(workspace, [_Spec(name="empty.md")])
    assert c.exists is True
    assert c.format_issue == "empty"
    assert c.is_valid is False


def test_collect_flags_invalid_utf8_for_text_media(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    (out / "broken.md").write_bytes(b"\xff\xfe\x00bad bytes")  # not UTF-8

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="broken.md", media_type="text/markdown")],
    )
    assert c.exists is True
    assert c.format_issue == "invalid_utf8"


def test_collect_accepts_utf8_split_at_format_check_boundary(tmp_path):
    """The cheap UTF-8 check must not reject a valid file only because the
    read window ends in the middle of a multi-byte character."""
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    prefix = b"a" * (scanner._FORMAT_CHECK_HEAD_BYTES - 1)
    (out / "report.html").write_bytes(prefix + "中".encode())

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="report.html", media_type="text/html")],
    )

    assert c.exists is True
    assert c.format_issue is None
    assert c.is_valid is True


def test_collect_does_not_check_utf8_for_binary_media(tmp_path):
    """Binary media types skip the UTF-8 check (PNG headers aren't UTF-8)."""
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    (out / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 200)

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="chart.png", media_type="image/png")],
    )
    assert c.exists is True
    assert c.format_issue is None
    assert c.is_valid is True


def test_required_issues_distinguishes_reasons(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    (out / "good.md").write_text("# real content", encoding="utf-8")
    (out / "empty.md").write_text("", encoding="utf-8")
    (out / "broken.md").write_bytes(b"\xff\xfe binary garbage")

    specs = [
        _Spec(name="good.md", media_type="text/markdown"),
        _Spec(name="missing.md"),  # absent
        _Spec(name="empty.md", media_type="text/markdown"),
        _Spec(name="broken.md", media_type="text/markdown"),
        _Spec(name="optional_missing.md", required=False),  # ignored
    ]
    issues = scanner.required_issues(scanner.collect_declared_outputs(workspace, specs))
    issue_map = dict(issues)
    assert issue_map == {
        "missing.md": "missing",
        "empty.md": "empty",
        "broken.md": "invalid_utf8",
    }


# ---------------------------------------------------------------------------
# Content gate — figures.json SSR validation (the per-gate hard gate)
# ---------------------------------------------------------------------------


def _write_figures(out: Path, figures) -> None:
    _write(out / "figures.json", json.dumps(figures))


def _content_issue(issue: str | None):
    def _validator(_path: Path, _name: str, _media_type: str | None) -> str | None:
        return issue

    return _validator


def test_collect_flags_injected_content_issue(tmp_path):
    """A caller-provided content validator can mark an output invalid."""
    workspace = tmp_path / "ws"
    _write_figures(
        workspace / "output", [{"id": "fig-x", "type": "sankey", "nodes": ["a", "b"]}]
    )

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="figures.json", media_type="application/json")],
        content_validators=[_content_issue("invalid_figures")],
    )
    assert c.exists is True
    assert c.format_issue == "invalid_figures"
    assert c.is_valid is False


def test_collect_passes_when_injected_content_validator_has_no_issue(tmp_path):
    workspace = tmp_path / "ws"
    _write_figures(workspace / "output", [{"id": "a", "type": "pie"}])

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="figures.json", media_type="application/json")],
        content_validators=[_content_issue(None)],
    )
    assert c.format_issue is None
    assert c.is_valid is True


def test_collect_fails_open_when_injected_content_validator_raises(tmp_path):
    """Storage catches validator bugs and leaves policy to the runner."""
    workspace = tmp_path / "ws"
    _write_figures(workspace / "output", [{"id": "a", "type": "pie"}])

    def _boom(_path: Path, _name: str, _media_type: str | None) -> str | None:
        raise RuntimeError("validator bug")

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="figures.json", media_type="application/json")],
        content_validators=[_boom],
    )
    assert c.format_issue is None
    assert c.is_valid is True


def test_collect_does_not_run_content_validator_after_format_issue(tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "empty.md", "")

    def _boom(_path: Path, _name: str, _media_type: str | None) -> str | None:
        raise AssertionError("validator must not run after cheap format issue")

    [collected] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="empty.md", media_type="text/markdown")],
        content_validators=[_boom],
    )
    assert collected.format_issue == "empty"


def test_required_issues_reports_content_validator_issue(tmp_path):
    """The new content issue flows through required_issues → demotion machinery."""
    workspace = tmp_path / "ws"
    _write_figures(workspace / "output", [{"id": "x", "type": "sankey", "nodes": ["a"]}])

    issues = scanner.required_issues(
        scanner.collect_declared_outputs(
            workspace,
            [_Spec(name="figures.json", media_type="application/json")],
            content_validators=[_content_issue("invalid_figures")],
        )
    )
    assert issues == [("figures.json", "invalid_figures")]


# ---------------------------------------------------------------------------
# Content gate — presentation.pptx OOXML validation (the per-deck hard gate)
# ---------------------------------------------------------------------------

_PPTX_MEDIA = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def test_collect_flags_invalid_pptx_from_injected_validator(tmp_path):
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "presentation.pptx", "PKfake")  # non-empty

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="presentation.pptx", media_type=_PPTX_MEDIA)],
        content_validators=[_content_issue("invalid_deck")],
    )
    assert c.exists is True
    assert c.format_issue == "invalid_deck"
    assert c.is_valid is False


def test_collect_passes_valid_pptx_from_injected_validator(tmp_path):
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "presentation.pptx", "PKfake")

    [c] = scanner.collect_declared_outputs(
        workspace,
        [_Spec(name="presentation.pptx", media_type=_PPTX_MEDIA)],
        content_validators=[_content_issue(None)],
    )
    assert c.format_issue is None
    assert c.is_valid is True


def test_collect_without_content_validators_does_not_deep_validate(tmp_path):
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "presentation.pptx", "PKfake")

    [c] = scanner.collect_declared_outputs(
        workspace, [_Spec(name="presentation.pptx", media_type=_PPTX_MEDIA)]
    )
    assert c.is_valid is True


def test_missing_required_includes_format_issues(tmp_path):
    """``missing_required`` rolls all required failures (missing OR format)
    into a single name list — for the runner's quick check."""
    workspace = tmp_path / "ws"
    out = workspace / "output"
    out.mkdir(parents=True)
    (out / "empty.md").write_text("", encoding="utf-8")

    specs = [
        _Spec(name="absent.md"),
        _Spec(name="empty.md", media_type="text/markdown"),
    ]
    names = scanner.missing_required(scanner.collect_declared_outputs(workspace, specs))
    assert sorted(names) == ["absent.md", "empty.md"]
