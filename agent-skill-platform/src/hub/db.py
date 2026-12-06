"""Hub 持久化层：SQLite（WAL）+ 显式 DDL。

设计取舍：元数据量小、单写者，SQLite 足够；所有写操作在应用层串行
（``app.state.write_lock``），避免 ``database is locked``。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS skills (
  id          TEXT PRIMARY KEY,
  namespace   TEXT NOT NULL,
  name        TEXT NOT NULL,
  owner       TEXT,
  created_at  TEXT NOT NULL,
  UNIQUE (namespace, name)
);

CREATE TABLE IF NOT EXISTS artifacts (
  content_hash TEXT PRIMARY KEY,
  size_bytes   INTEGER NOT NULL,
  media_type   TEXT NOT NULL DEFAULT 'application/gzip',
  created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_versions (
  skill_id     TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
  semver       TEXT NOT NULL,
  content_hash TEXT NOT NULL REFERENCES artifacts(content_hash),
  state        TEXT NOT NULL CHECK (state IN ('validated','rejected','published','deprecated')),
  gate_report  TEXT NOT NULL,
  changelog    TEXT,
  created_by   TEXT,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (skill_id, semver)
);
CREATE INDEX IF NOT EXISTS idx_versions_hash ON skill_versions(content_hash);

CREATE TABLE IF NOT EXISTS channels (
  channel    TEXT NOT NULL,
  skill_id   TEXT NOT NULL,
  semver     TEXT NOT NULL,
  projects   TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (channel, skill_id),
  FOREIGN KEY (skill_id, semver) REFERENCES skill_versions(skill_id, semver)
);

CREATE TABLE IF NOT EXISTS channel_history (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  channel     TEXT NOT NULL,
  skill_id    TEXT NOT NULL,
  from_semver TEXT,
  to_semver   TEXT,
  projects    TEXT NOT NULL DEFAULT '[]',
  actor       TEXT,
  reason      TEXT,
  at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
  id           TEXT PRIMARY KEY,
  skill_id     TEXT NOT NULL,
  semver       TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  state        TEXT NOT NULL,
  gate_report  TEXT NOT NULL,
  actor        TEXT,
  created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  at     TEXT NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    """打开连接：行工厂 + 外键 + WAL。

    ``check_same_thread=False`` 因为 FastAPI 的同步端点跑在线程池，
    每个请求用独立连接（见 ``session()``），不共享连接对象。
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def session(db_path: Path | str):
    """一次操作的连接：成功提交，异常回滚，总是关闭。"""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str) -> None:
    with session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
