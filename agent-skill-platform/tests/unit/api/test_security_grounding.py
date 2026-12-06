"""find_missing_kb_files — end-of-stream grounding check."""

from __future__ import annotations

from pathlib import Path

from security.grounding import find_missing_kb_files


def test_returns_empty_when_text_is_blank(tmp_path: Path):
    assert find_missing_kb_files("", str(tmp_path)) == []


def test_returns_empty_when_workspace_is_blank():
    assert find_missing_kb_files("see /Users/x/y.md", "") == []


def test_flags_workspace_path_that_does_not_exist(tmp_path: Path):
    text = f"Saved to {tmp_path}/output/missing.md"
    assert find_missing_kb_files(text, str(tmp_path)) == ["output/missing.md"]


def test_skips_path_that_exists_on_disk(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    real = output / "real.md"
    real.write_text("hi")
    text = f"Saved to {real}"
    assert find_missing_kb_files(text, str(tmp_path)) == []


def test_mixes_existing_and_missing(tmp_path: Path):
    (tmp_path / "ok.md").write_text("hi")
    text = f"see {tmp_path}/ok.md and {tmp_path}/gone.md"
    assert find_missing_kb_files(text, str(tmp_path)) == ["gone.md"]


def test_skips_paths_outside_workspace(tmp_path: Path):
    """Out-of-workspace references aren't grounding's job — they're scrubbed
    by ``sanitize_text`` before reaching the wire."""
    text = "see /Users/alice/secret/foo.md"
    assert find_missing_kb_files(text, str(tmp_path)) == []


def test_dedupes_repeated_references(tmp_path: Path):
    text = (
        f"see {tmp_path}/a.md, again {tmp_path}/a.md, "
        f"and once more {tmp_path}/a.md"
    )
    assert find_missing_kb_files(text, str(tmp_path)) == ["a.md"]


def test_preserves_order_of_first_appearance(tmp_path: Path):
    text = f"first {tmp_path}/b.md then {tmp_path}/a.md"
    assert find_missing_kb_files(text, str(tmp_path)) == ["b.md", "a.md"]


def test_handles_paths_with_dots_in_directory(tmp_path: Path):
    text = f"see {tmp_path}/some.dir/file.md"
    assert find_missing_kb_files(text, str(tmp_path)) == ["some.dir/file.md"]


def test_handles_trailing_punctuation(tmp_path: Path):
    text = f"please open {tmp_path}/note.md."
    assert find_missing_kb_files(text, str(tmp_path)) == ["note.md"]


def test_skips_directory_only_references(tmp_path: Path):
    """Without a file extension, the regex doesn't fire — directories are
    not in scope for grounding."""
    text = f"the workspace is {tmp_path}/output and contains files"
    assert find_missing_kb_files(text, str(tmp_path)) == []


def test_path_traversal_is_normalized(tmp_path: Path):
    """``../`` resolves before the in-workspace check, so a path that
    escapes the workspace via traversal is correctly skipped."""
    sub = tmp_path / "sub"
    sub.mkdir()
    text = f"see {sub}/../../etc/passwd"
    assert find_missing_kb_files(text, str(sub)) == []
