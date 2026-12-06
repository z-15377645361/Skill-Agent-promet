"""``users`` table — SSO login identity + audit.

One row per SSO ``user_id``, upserted on every successful login (the SDK's
``on_login`` hook calls :func:`record_login`). Stores what the introspected
token carries (tenant_id, scopes) plus a small login audit (first/last
login, count, last ip/ua).

First-login detection needs no separate flag: the UPSERT's ``RETURNING
login_count`` is ``1`` exactly on the initial INSERT, so
``record_login`` returns ``is_first_login = (login_count == 1)`` race-free.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from src.sessions.connection import _connect


async def record_login(
    *,
    user_id: int,
    tenant_id: int | None,
    scopes: list[str],
    ip: str | None = None,
    user_agent: str | None = None,
) -> tuple[bool, int]:
    """Upsert the user's login row. Returns ``(is_first_login, login_count)``.

    ``login_count`` is bumped atomically; identity (tenant_id, scopes) and
    last ip/ua are refreshed to the latest login. ``first_login_at`` is set
    once on insert and never overwritten.
    """
    now = datetime.now(UTC).isoformat()
    scopes_json = json.dumps(scopes)
    async with _connect() as db:
        async with db.execute(
            """
            INSERT INTO users (
                user_id, tenant_id, scopes,
                first_login_at, last_login_at, login_count,
                last_ip, last_user_agent
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                tenant_id       = excluded.tenant_id,
                scopes          = excluded.scopes,
                last_login_at   = excluded.last_login_at,
                login_count     = login_count + 1,
                last_ip         = excluded.last_ip,
                last_user_agent = excluded.last_user_agent
            RETURNING login_count
            """,
            (user_id, tenant_id, scopes_json, now, now, ip, user_agent),
        ) as cur:
            row = await cur.fetchone()
        await db.commit()
    login_count = int(row[0]) if row else 1
    return (login_count == 1, login_count)
