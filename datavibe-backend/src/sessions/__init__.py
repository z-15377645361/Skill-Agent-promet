"""SQLite-backed persistence: sessions / messages / per-user quota.

Submodules separate by concern:

* :mod:`.connection` — ``_connect`` context manager + ``init_db``
* :mod:`.repository` — ``sessions`` table CRUD + state mutators
* :mod:`.messages` — ``messages`` table CRUD
* :mod:`.quota` — ``user_quota`` table (lifetime report count + tokens)
* :mod:`.users` — ``users`` table (SSO login identity + audit)

Public API is re-exported here; callers should import from
``src.sessions`` rather than from submodules. The on-disk mirror of
platform-produced report files lives separately in :mod:`src.results`
(rows in ``session_resources`` paired with files on disk).
"""

from __future__ import annotations

from src.sessions.connection import _connect, init_db
from src.sessions.messages import add_message, get_last_message_id, get_messages
from src.sessions.quota import (
    bump_session_and_user_tokens,
    bump_user_completed_count,
    get_user_completed_count,
    get_user_credit_state,
    get_user_cumulative_tokens,
    get_user_quota_snapshot,
)
from src.sessions.repository import (
    bind_platform_run,
    confirm_done,
    create_session,
    delete_session,
    get_session,
    list_sessions,
    list_unfinished_runs,
    set_archive_flag,
    update_session,
    update_session_state,
)
from src.sessions.users import record_login

__all__ = [
    "_connect",
    "add_message",
    "bind_platform_run",
    "bump_session_and_user_tokens",
    "bump_user_completed_count",
    "confirm_done",
    "create_session",
    "delete_session",
    "get_last_message_id",
    "get_messages",
    "get_session",
    "get_user_completed_count",
    "get_user_credit_state",
    "get_user_cumulative_tokens",
    "get_user_quota_snapshot",
    "init_db",
    "list_sessions",
    "list_unfinished_runs",
    "record_login",
    "set_archive_flag",
    "update_session",
    "update_session_state",
]
