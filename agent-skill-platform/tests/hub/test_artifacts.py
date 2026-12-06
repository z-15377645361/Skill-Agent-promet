"""artifact 打包/存储的结构与确定性测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from hub.artifacts import (
    ArchiveLimits,
    ArtifactError,
    ArtifactStore,
    build_artifact,
    inspect_archive,
    safe_extract,
    sha256_bytes,
)

from .conftest import make_skill_tree, raw_tar, raw_tar_with_symlink


def test_build_artifact_is_deterministic(tmp_path: Path) -> None:
    tree = make_skill_tree(tmp_path / "tree")
    first = build_artifact(tree)
    second = build_artifact(tree)
    assert first == second
    assert sha256_bytes(first) == sha256_bytes(second)


def test_build_artifact_ignores_mtime(tmp_path: Path) -> None:
    tree = make_skill_tree(tmp_path / "tree")
    first = build_artifact(tree)
    for path in tree.rglob("*"):
        if path.is_file():
            path.touch()
    second = build_artifact(tree)
    assert first == second


def test_build_artifact_excludes_caches_and_markers(tmp_path: Path) -> None:
    tree = make_skill_tree(tmp_path / "tree")
    (tree / "__pycache__").mkdir()
    (tree / "__pycache__" / "x.pyc").write_bytes(b"junk")
    (tree / ".content_hash").write_text("deadbeef")
    data = build_artifact(tree)
    names = inspect_archive(data, ArchiveLimits())
    assert "SKILL.md" in names
    assert not any("__pycache__" in name for name in names)
    assert ".content_hash" not in names


def test_archive_rejects_traversal() -> None:
    data = raw_tar({"../evil.txt": b"pwn"})
    with pytest.raises(ArtifactError) as exc:
        inspect_archive(data, ArchiveLimits())
    assert exc.value.code == "archive.path"


def test_archive_rejects_absolute_path() -> None:
    data = raw_tar({"/etc/passwd": b"pwn"})
    with pytest.raises(ArtifactError):
        inspect_archive(data, ArchiveLimits())


def test_archive_rejects_symlink() -> None:
    data = raw_tar_with_symlink("link", "/etc/passwd")
    with pytest.raises(ArtifactError) as exc:
        inspect_archive(data, ArchiveLimits())
    assert exc.value.code == "archive.type"


def test_archive_rejects_oversized_member_set(tmp_path: Path) -> None:
    tree = make_skill_tree(tmp_path / "tree")
    data = build_artifact(tree)
    with pytest.raises(ArtifactError) as exc:
        inspect_archive(data, ArchiveLimits(max_entries=1))
    assert exc.value.code == "archive.too_many_entries"


def test_archive_rejects_compressed_oversize(tmp_path: Path) -> None:
    tree = make_skill_tree(tmp_path / "tree")
    data = build_artifact(tree)
    with pytest.raises(ArtifactError):
        inspect_archive(data, ArchiveLimits(max_artifact_bytes=10))


def test_safe_extract_roundtrip(tmp_path: Path) -> None:
    tree = make_skill_tree(tmp_path / "tree")
    data = build_artifact(tree)
    dest = tmp_path / "extracted"
    safe_extract(data, dest, ArchiveLimits())
    assert (dest / "SKILL.md").is_file()
    assert (dest / "references" / "notes.md").is_file()


def test_store_put_get_and_gc(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts")
    data = b"payload"
    content_hash = store.put(data)
    assert store.exists(content_hash)
    assert store.get(content_hash) == data
    assert store.gc(keep=set()) == 1
    assert not store.exists(content_hash)


def test_store_rejects_malformed_hash(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts")
    with pytest.raises(ArtifactError):
        store.get("../../etc/passwd")
