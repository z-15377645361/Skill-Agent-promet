"""artifact 格式：确定性 tar.gz 打包、成员自检、内容寻址存储。

契约要点（与 ``src/skill_hub_pull.py`` 对齐）：
- 归档为 tar.gz，内容摊平在根（``SKILL.md`` 在根，无外层目录）；
- ``content_hash = sha256(归档字节)``，runtime 对 HTTP body 复算同一个值；
- 确定性打包：条目排序、mtime/uid/gid 归零、mode 归一、gzip 头不带文件名与时间。
同内容必得同 hash，runtime 的 ``.content_hash`` 增量判定才成立。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import re
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

_EXCLUDED_DIRS = {"__pycache__", ".git", ".hg", ".svn", ".mypy_cache", ".ruff_cache"}
_EXCLUDED_NAMES = {".content_hash", ".DS_Store", "Thumbs.db"}
_EXCLUDED_PREFIXES = (".old-", ".tmp-skill-")


class ArtifactError(Exception):
    """artifact 结构不合法（映射 422）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ArchiveLimits:
    max_artifact_bytes: int = 2 * 1024 * 1024
    max_unpacked_bytes: int = 32 * 1024 * 1024
    max_entries: int = 500


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_hash(value: str) -> bool:
    return bool(_HASH_RE.match(value))


def _excluded(rel_posix: str) -> bool:
    parts = PurePosixPath(rel_posix).parts
    if any(p in _EXCLUDED_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    if name in _EXCLUDED_NAMES:
        return True
    return any(name.startswith(prefix) for prefix in _EXCLUDED_PREFIXES)


def build_artifact(root: Path) -> bytes:
    """把目录打成确定性 tar.gz（排除 VCS/缓存/旧版本目录）。"""
    root = Path(root)
    if not root.is_dir():
        raise ArtifactError("archive.source_missing", f"not a directory: {root}")

    entries: list[tuple[str, Path]] = []
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if _excluded(rel):
            continue
        if path.is_symlink():
            raise ArtifactError("archive.symlink", f"symlink not allowed: {rel}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ArtifactError("archive.type", f"unsupported entry: {rel}")
        entries.append((rel, path))
    entries.sort(key=lambda item: item[0])

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for rel, path in entries:
            data = path.read_bytes()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o755 if path.suffix == ".sh" else 0o644
            tar.addfile(info, io.BytesIO(data))

    gz = io.BytesIO()
    with gzip.GzipFile(fileobj=gz, mode="wb", mtime=0, filename="") as handle:
        handle.write(raw.getvalue())
    return gz.getvalue()


def _validate_member_name(name: str) -> None:
    if not name or name.startswith("/") or name.startswith("\\"):
        raise ArtifactError("archive.path", "absolute path in archive")
    pure = PurePosixPath(name)
    if any(part == ".." for part in pure.parts):
        raise ArtifactError("archive.path", "path traversal in archive")
    if pure.is_absolute():
        raise ArtifactError("archive.path", "absolute path in archive")


def inspect_archive(data: bytes, limits: ArchiveLimits) -> list[str]:
    """打开归档并做结构自检；返回成员名（相对路径）。"""
    if len(data) > limits.max_artifact_bytes:
        raise ArtifactError(
            "archive.too_large",
            f"artifact exceeds {limits.max_artifact_bytes} bytes",
        )
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            members = tar.getmembers()
            if len(members) > limits.max_entries:
                raise ArtifactError(
                    "archive.too_many_entries",
                    f"archive has more than {limits.max_entries} entries",
                )
            total = 0
            names: list[str] = []
            for member in members:
                _validate_member_name(member.name)
                if not (member.isfile() or member.isdir()):
                    raise ArtifactError(
                        "archive.type", "only regular files and directories are allowed"
                    )
                total += member.size
                if total > limits.max_unpacked_bytes:
                    raise ArtifactError(
                        "archive.too_large",
                        f"unpacked size exceeds {limits.max_unpacked_bytes} bytes",
                    )
                names.append(member.name)
            return names
    except tarfile.TarError as exc:
        raise ArtifactError("archive.corrupt", "artifact is not a valid tar.gz") from exc


def safe_extract(data: bytes, dest: Path, limits: ArchiveLimits) -> list[str]:
    """自检后解包到 ``dest``（``filter="data"`` 兜底防穿越与链接）。"""
    names = inspect_archive(data, limits)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        tar.extractall(path=dest, filter="data")
    return names


class ArtifactStore:
    """内容寻址存储：``<root>/<sha256>.tar.gz``，只写不改。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, content_hash: str) -> Path:
        if not is_hash(content_hash):
            raise ArtifactError("artifact.bad_hash", "malformed content hash")
        return self.root / f"{content_hash}.tar.gz"

    def exists(self, content_hash: str) -> bool:
        return self.path_for(content_hash).is_file()

    def put(self, data: bytes) -> str:
        content_hash = sha256_bytes(data)
        target = self.path_for(content_hash)
        if target.is_file() and target.stat().st_size == len(data):
            return content_hash
        fd, tmp_name = tempfile.mkstemp(dir=self.root, prefix=".tmp-", suffix=".tar.gz")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return content_hash

    def get(self, content_hash: str) -> bytes:
        path = self.path_for(content_hash)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactError("artifact.not_found", "artifact not found") from exc

    def gc(self, keep: set[str]) -> int:
        """删除未被任何版本引用的归档，返回删除数量。"""
        removed = 0
        for path in self.root.glob("*.tar.gz"):
            if path.stem not in keep:
                path.unlink(missing_ok=True)
                removed += 1
        return removed
