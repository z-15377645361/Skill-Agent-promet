"""Resource registry: register, lookup, list, save_result orchestration."""

from dataclasses import dataclass
from pathlib import Path

from api.storage import registry


def _write(path: Path, content: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@dataclass
class _Spec:
    """Stand-in for ``OutputSpec`` used by ``save_result``'s manifest."""

    name: str
    media_type: str | None = None
    required: bool = True
    description: str | None = None


# ---------------------------------------------------------------------------
# register_file_resource — copies into results/{sid}/results/{name}
# ---------------------------------------------------------------------------


def test_register_writes_into_session_results_subdir(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "src.md", "# hello")
    rid = registry.register_file_resource("sess1", src, role="artifact")
    assert rid is not None
    entry = registry.get_resource_entry(rid)
    assert entry is not None
    assert entry.role == "artifact"
    assert entry.session_id == "sess1"
    assert entry.path.read_text() == "# hello"
    # New layout: results/{sid}/results/{name}, not flat at session root.
    assert (
        entry.path.parent == tmp_results_dir / "sess1" / registry.SESSION_RESULTS_SUBDIR
    )


def test_register_skips_missing_file(tmp_results_dir, tmp_path):
    assert registry.register_file_resource("sess1", tmp_path / "missing.md") is None


def test_register_blocks_sensitive_path(tmp_results_dir):
    assert registry.register_file_resource("sess1", Path("/etc/passwd")) is None


def test_register_rejects_header_unsafe_filenames(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "src.md", "# hello")

    for filename in [
        'evil"\r\nX-Injected: foo.html',
        "bad\x00name.md",
        "windows\\path.md",
    ]:
        assert (
            registry.register_file_resource(
                "sess1",
                src,
                filename_override=filename,
            )
            is None
        )


def test_register_assigns_correct_media_type(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "data.csv", "a,b,c")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None
    entry = registry.get_resource_entry(rid)
    assert entry is not None
    assert entry.media_type == "text/csv"


def test_register_honours_media_type_override(tmp_results_dir, tmp_path):
    """Manifest-declared media_type wins over the suffix-inferred one."""
    src = _write(tmp_path / "x.bin", "raw")
    rid = registry.register_file_resource(
        "sess1",
        src,
        media_type_override="application/x-custom",
    )
    assert rid is not None
    entry = registry.get_resource_entry(rid)
    assert entry is not None
    assert entry.media_type == "application/x-custom"


def test_resource_id_is_stable_across_calls(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "x.md")
    rid1 = registry.register_file_resource("sess1", src)
    registry._resources.clear()
    rid2 = registry.register_file_resource("sess1", src)
    assert rid1 == rid2


def test_resource_id_differs_across_sessions(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "x.md")
    rid_a = registry.register_file_resource("sessA", src)
    rid_b = registry.register_file_resource("sessB", src)
    assert rid_a != rid_b


# ---------------------------------------------------------------------------
# get_resource_path
# ---------------------------------------------------------------------------


def test_warm_lookup(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "warm.md")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None
    expected = tmp_results_dir / "sess1" / registry.SESSION_RESULTS_SUBDIR / "warm.md"
    assert registry.get_resource_path(rid) == expected


def test_filesystem_fallback_after_db_wipe(tmp_results_dir, tmp_path):
    """After DROPPING the resources table, file scan still finds and re-registers."""
    src = _write(tmp_path / "cold.md")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None

    from api import _db

    with _db.connect() as conn:
        conn.execute("DELETE FROM resources")

    found = registry.get_resource_path(rid)
    assert found is not None
    assert found.name == "cold.md"
    assert registry.get_resource_entry(rid) is not None


def test_get_resource_path_returns_none_for_unknown_id(tmp_results_dir):
    assert registry.get_resource_path("deadbeef" * 2) is None


def test_session_scoped_lookup_rejects_other_session_via_db(tmp_results_dir, tmp_path):
    """A victim's resource must not resolve when scoped to another session.

    DB-warm path: entry exists, but ``session_id`` mismatch → None.
    """
    src = _write(tmp_path / "secret.md")
    rid = registry.register_file_resource("victim", src)
    assert rid is not None
    assert registry.get_resource_path(rid, session_id="victim") is not None
    assert registry.get_resource_path(rid, session_id="attacker") is None


def test_session_scoped_fallback_rejects_other_session(tmp_results_dir, tmp_path):
    """Filesystem-fallback path: even after a DB wipe, scoping to the wrong
    session must not scan the victim's dir and re-register the file."""
    src = _write(tmp_path / "secret.md")
    rid = registry.register_file_resource("victim", src)
    assert rid is not None

    from api import _db

    with _db.connect() as conn:
        conn.execute("DELETE FROM resources")

    assert registry.get_resource_path(rid, session_id="attacker") is None
    # And the file was not silently re-registered under the attacker's id.
    assert registry.get_resource_entry(rid) is None
    # Scoped to the real owner it still resolves (and re-warms the DB).
    assert registry.get_resource_path(rid, session_id="victim") is not None


# ---------------------------------------------------------------------------
# Persistence — SQLite-backed
# ---------------------------------------------------------------------------


def test_registry_persists_to_sqlite(tmp_results_dir, tmp_path):
    from api import _db

    src = _write(tmp_path / "x.md", "hi")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None

    with _db.connect() as conn:
        cur = conn.execute(
            "SELECT session_id, filename, media_type FROM resources WHERE resource_id=?",
            (rid,),
        )
        row = cur.fetchone()
    assert row is not None
    assert row["session_id"] == "sess1"
    assert row["filename"] == "x.md"


def test_path_traversal_entries_blocked_on_read(tmp_results_dir):
    from api import _db

    bad_path = (tmp_results_dir / ".." / "outside.md").resolve()
    with _db.connect() as conn:
        conn.execute(
            "INSERT INTO resources (resource_id, session_id, role, filename, path, media_type, created_at) "
            "VALUES (?, 'sess1', 'attachment', 'outside.md', ?, 'text/markdown', '2026-01-01T00:00:00')",
            ("badbadbadbadbad1", str(bad_path)),
        )
    assert registry.get_resource_entry("badbadbadbadbad1") is None


def test_concurrent_registration_does_not_lose_entries(tmp_results_dir, tmp_path):
    src1 = _write(tmp_path / "alpha.md")
    src2 = _write(tmp_path / "beta.md")
    rid1 = registry.register_file_resource("sessA", src1)
    rid2 = registry.register_file_resource("sessB", src2)
    assert rid1 and rid2 and rid1 != rid2
    assert registry.get_resource_entry(rid1) is not None
    assert registry.get_resource_entry(rid2) is not None


# ---------------------------------------------------------------------------
# list_session_resources — DB first, filesystem fallback walks results/ subdir
# ---------------------------------------------------------------------------


def test_list_uses_registry_when_warm(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "a.md")
    registry.register_file_resource("sess1", src, role="artifact")
    listing = registry.list_session_resources("sess1")
    assert len(listing) == 1
    assert listing[0]["filename"] == "a.md"
    assert listing[0]["role"] == "artifact"


def test_list_falls_back_to_results_subdir(tmp_results_dir):
    """Filesystem fallback only looks under ``results/{sid}/results/``."""
    deliverables = tmp_results_dir / "sess2" / registry.SESSION_RESULTS_SUBDIR
    deliverables.mkdir(parents=True)
    (deliverables / "report.html").write_text("<html/>")
    (deliverables / "data.csv").write_text("a,b")
    # File at session root, NOT under results/, must be ignored:
    (tmp_results_dir / "sess2" / "stray.md").write_text("noise")

    listing = registry.list_session_resources("sess2")
    names = sorted(item["filename"] for item in listing)
    assert names == ["data.csv", "report.html"]


def test_list_empty_for_unknown_session(tmp_results_dir):
    assert registry.list_session_resources("nope") == []


# ---------------------------------------------------------------------------
# save_result — manifest-driven
# ---------------------------------------------------------------------------


def test_save_result_registers_declared_outputs(tmp_results_dir, tmp_path):
    workspace = tmp_path / "ws"
    out = workspace / "output"
    _write(out / "final_report.md", "# report")
    _write(out / "report.html", "<html/>")

    outputs = [
        _Spec(name="final_report.md", media_type="text/markdown"),
        _Spec(name="report.html", media_type="text/html"),
    ]
    text, summary = registry.save_result(
        "sess1",
        "ignored prose",
        workspace_dir=str(workspace),
        outputs=outputs,
    )
    # Text passes through unchanged (no more prose-path → resource:// rewrite).
    assert text == "ignored prose"
    assert len(summary.artifacts) == 2
    assert summary.missing_required == []


def test_save_result_registers_undeclared_whitelisted_as_intermediate(
    tmp_results_dir,
    tmp_path,
):
    """Undeclared .md/.html files in output/ are now surfaced as intermediate
    resources (display widened from manifest-only on 2026-05-25)."""
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "declared.md")
    _write(workspace / "output" / "stray.html")

    _, summary = registry.save_result(
        "sess1",
        "",
        workspace_dir=str(workspace),
        outputs=[_Spec(name="declared.md")],
    )
    assert len(summary.artifacts) == 2
    listing = {
        r["filename"]: r["role"] for r in registry.list_session_resources("sess1")
    }
    assert listing == {"declared.md": "final", "stray.html": "intermediate"}


def test_save_result_registers_subdirectory_outputs_without_flattening(
    tmp_results_dir,
    tmp_path,
):
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "root.md", "root")
    _write(workspace / "output" / "steps" / "root.md", "step")

    _, summary = registry.save_result(
        "sess1",
        "",
        workspace_dir=str(workspace),
        outputs=[_Spec(name="root.md")],
    )

    assert len(summary.artifacts) == 2
    listing = registry.list_session_resources("sess1")
    by_name = {r["filename"]: r for r in listing}
    assert sorted(by_name) == ["root.md", "steps/root.md"]
    assert by_name["root.md"]["role"] == "final"
    assert by_name["steps/root.md"]["role"] == "intermediate"
    assert by_name["root.md"]["resource_id"] != by_name["steps/root.md"]["resource_id"]

    step_entry = registry.get_resource_entry(by_name["steps/root.md"]["resource_id"])
    assert step_entry is not None
    assert step_entry.path == (
        tmp_results_dir
        / "sess1"
        / registry.SESSION_RESULTS_SUBDIR
        / "steps"
        / "root.md"
    )
    assert step_entry.path.read_text(encoding="utf-8") == "step"


def test_save_result_skips_undeclared_non_whitelisted_files(tmp_results_dir, tmp_path):
    """Undeclared files outside the display whitelist (.json/.png/...) are not
    registered — they're written but kept off the client."""
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "declared.md")
    _write(workspace / "output" / "scratch.json", "{}")

    _, summary = registry.save_result(
        "sess1",
        "",
        workspace_dir=str(workspace),
        outputs=[_Spec(name="declared.md")],
    )
    assert len(summary.artifacts) == 1
    listing = registry.list_session_resources("sess1")
    assert [r["filename"] for r in listing] == ["declared.md"]


def test_save_result_records_missing_required(tmp_results_dir, tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)

    outputs = [
        _Spec(name="absent.md", required=True),
        _Spec(name="optional_absent.md", required=False),
    ]
    _, summary = registry.save_result(
        "sess1",
        "",
        workspace_dir=str(workspace),
        outputs=outputs,
    )
    assert summary.missing_required == ["absent.md"]
    assert summary.artifacts == []


def test_save_result_no_op_when_manifest_empty(tmp_results_dir, tmp_path):
    """Tool skills with no deliverables → save_result is a no-op."""
    workspace = tmp_path / "ws"
    _write(workspace / "output" / "stray.md")  # exists but no manifest

    _, summary = registry.save_result(
        "sess1",
        "",
        workspace_dir=str(workspace),
        outputs=[],
    )
    assert summary.artifacts == []
    assert summary.missing_required == []


def test_save_result_creates_session_dir_even_without_artifacts(tmp_results_dir):
    registry.save_result("sess-empty", "no manifest", outputs=None)
    assert (tmp_results_dir / "sess-empty").exists()
