"""Hub 领域存储：所有 SQL 集中在这里，路由只做 HTTP 语义。"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$"
)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_semver(value: str) -> tuple[int, int, int, str | None]:
    match = SEMVER_RE.match(value or "")
    if not match:
        raise ValueError(f"invalid semver: {value!r}")
    major, minor, patch, pre = match.groups()
    return int(major), int(minor), int(patch), pre


def compare_semver(left: str, right: str) -> int:
    """-1 / 0 / 1；预发布版本小于同核心的正式版。"""
    l_major, l_minor, l_patch, l_pre = parse_semver(left)
    r_major, r_minor, r_patch, r_pre = parse_semver(right)
    l_core = (l_major, l_minor, l_patch)
    r_core = (r_major, r_minor, r_patch)
    if l_core != r_core:
        return -1 if l_core < r_core else 1
    if l_pre == r_pre:
        return 0
    if l_pre is None:
        return 1
    if r_pre is None:
        return -1
    l_parts = l_pre.split(".")
    r_parts = r_pre.split(".")
    for a, b in zip(l_parts, r_parts, strict=False):
        if a == b:
            continue
        a_num = a.isdigit()
        b_num = b.isdigit()
        if a_num and b_num:
            return -1 if int(a) < int(b) else 1
        if a_num != b_num:
            return -1 if a_num else 1
        return -1 if a < b else 1
    if len(l_parts) == len(r_parts):
        return 0
    return -1 if len(l_parts) < len(r_parts) else 1


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def upsert_skill(
    conn: sqlite3.Connection,
    skill_id: str,
    namespace: str,
    name: str,
    owner: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO skills (id, namespace, name, owner, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO NOTHING
        """,
        (skill_id, namespace, name, owner, now_iso()),
    )


def get_skill(conn: sqlite3.Connection, skill_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()


def list_skills(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM skills ORDER BY id"))


def get_version(
    conn: sqlite3.Connection, skill_id: str, semver: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM skill_versions WHERE skill_id = ? AND semver = ?",
        (skill_id, semver),
    ).fetchone()


def list_versions(conn: sqlite3.Connection, skill_id: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM skill_versions WHERE skill_id = ? ORDER BY created_at",
            (skill_id,),
        )
    )


def max_semver(conn: sqlite3.Connection, skill_id: str) -> str | None:
    rows = conn.execute(
        "SELECT semver FROM skill_versions WHERE skill_id = ?", (skill_id,)
    ).fetchall()
    best: str | None = None
    for row in rows:
        candidate = row["semver"]
        if best is None or compare_semver(candidate, best) > 0:
            best = candidate
    return best


def version_by_hash(
    conn: sqlite3.Connection, skill_id: str, content_hash: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM skill_versions WHERE skill_id = ? AND content_hash = ? "
        "ORDER BY created_at LIMIT 1",
        (skill_id, content_hash),
    ).fetchone()


def insert_version(
    conn: sqlite3.Connection,
    *,
    skill_id: str,
    semver: str,
    content_hash: str,
    state: str,
    gate_report: dict[str, object],
    changelog: str | None,
    created_by: str | None,
) -> None:
    conn.execute(
        """
        INSERT INTO skill_versions
          (skill_id, semver, content_hash, state, gate_report, changelog, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            skill_id,
            semver,
            content_hash,
            state,
            _json(gate_report),
            changelog,
            created_by,
            now_iso(),
        ),
    )


def set_version_state(
    conn: sqlite3.Connection, skill_id: str, semver: str, state: str
) -> None:
    conn.execute(
        "UPDATE skill_versions SET state = ? WHERE skill_id = ? AND semver = ?",
        (state, skill_id, semver),
    )


def insert_artifact(
    conn: sqlite3.Connection, content_hash: str, size_bytes: int
) -> None:
    conn.execute(
        """
        INSERT INTO artifacts (content_hash, size_bytes, media_type, created_at)
        VALUES (?, ?, 'application/gzip', ?)
        ON CONFLICT(content_hash) DO NOTHING
        """,
        (content_hash, size_bytes, now_iso()),
    )


def insert_submission(
    conn: sqlite3.Connection,
    *,
    skill_id: str,
    semver: str,
    content_hash: str,
    state: str,
    gate_report: dict[str, object],
    actor: str | None,
) -> str:
    submission_id = uuid.uuid4().hex
    conn.execute(
        """
        INSERT INTO submissions
          (id, skill_id, semver, content_hash, state, gate_report, actor, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            submission_id,
            skill_id,
            semver,
            content_hash,
            state,
            _json(gate_report),
            actor,
            now_iso(),
        ),
    )
    return submission_id


def channel_entry(
    conn: sqlite3.Connection, channel: str, skill_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM channels WHERE channel = ? AND skill_id = ?",
        (channel, skill_id),
    ).fetchone()


def channel_rows(conn: sqlite3.Connection, channel: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            """
            SELECT c.channel, c.skill_id, c.semver, c.projects, c.updated_at,
                   v.content_hash, v.state, a.size_bytes
            FROM channels AS c
            JOIN skill_versions AS v
              ON v.skill_id = c.skill_id AND v.semver = c.semver
            JOIN artifacts AS a ON a.content_hash = v.content_hash
            WHERE c.channel = ?
            ORDER BY c.skill_id
            """,
            (channel,),
        )
    )


def skills_pointing_at(
    conn: sqlite3.Connection, skill_id: str, semver: str
) -> list[str]:
    rows = conn.execute(
        "SELECT channel FROM channels WHERE skill_id = ? AND semver = ?",
        (skill_id, semver),
    ).fetchall()
    return [row["channel"] for row in rows]


def upsert_channel(
    conn: sqlite3.Connection,
    *,
    channel: str,
    skill_id: str,
    semver: str,
    projects: list[str],
    actor: str | None,
    reason: str | None,
) -> str | None:
    """返回变更前的 semver（首次发布为 None），并追加一条历史。"""
    previous = channel_entry(conn, channel, skill_id)
    from_semver = previous["semver"] if previous else None
    conn.execute(
        """
        INSERT INTO channels (channel, skill_id, semver, projects, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(channel, skill_id) DO UPDATE SET
          semver = excluded.semver,
          projects = excluded.projects,
          updated_at = excluded.updated_at
        """,
        (channel, skill_id, semver, _json(projects), now_iso()),
    )
    conn.execute(
        """
        INSERT INTO channel_history
          (channel, skill_id, from_semver, to_semver, projects, actor, reason, at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            channel,
            skill_id,
            from_semver,
            semver,
            _json(projects),
            actor,
            reason,
            now_iso(),
        ),
    )
    return from_semver


def delete_channel(
    conn: sqlite3.Connection,
    *,
    channel: str,
    skill_id: str,
    actor: str | None,
    reason: str | None,
) -> bool:
    previous = channel_entry(conn, channel, skill_id)
    if previous is None:
        return False
    conn.execute(
        "DELETE FROM channels WHERE channel = ? AND skill_id = ?",
        (channel, skill_id),
    )
    conn.execute(
        """
        INSERT INTO channel_history
          (channel, skill_id, from_semver, to_semver, projects, actor, reason, at)
        VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
        """,
        (
            channel,
            skill_id,
            previous["semver"],
            previous["projects"],
            actor,
            reason,
            now_iso(),
        ),
    )
    return True


def history(
    conn: sqlite3.Connection, channel: str, limit: int = 100
) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM channel_history WHERE channel = ? "
            "ORDER BY id DESC LIMIT ?",
            (channel, limit),
        )
    )


def audit(
    conn: sqlite3.Connection,
    *,
    action: str,
    target: str | None,
    actor: str | None,
    detail: object | None = None,
) -> None:
    conn.execute(
        "INSERT INTO audit_events (at, actor, action, target, detail) VALUES (?, ?, ?, ?, ?)",
        (now_iso(), actor, action, target, _json(detail) if detail is not None else None),
    )


def parse_projects(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []
