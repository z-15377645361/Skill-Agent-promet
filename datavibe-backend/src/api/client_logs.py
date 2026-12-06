"""POST /api/client-logs — ingest batched browser-side telemetry.

The frontend's ``clientLogShipper`` (see datavibe-frontend
``src/services/clientLogShipper.ts``) batches three observability streams
into one endpoint:

  * ``kind="log"``    — ``logger.warn`` / ``logger.error`` from the
                        frontend's ``src/services/logger.ts``
  * ``kind="error"``  — ``window.onerror`` + ``unhandledrejection``
                        captured by ``src/services/errorReporting.ts``
  * ``kind="metric"`` — web-vitals (LCP / INP / CLS / FCP / TTFB) +
                        per-turn timings from ``src/services/metrics.ts``

This route forwards each record into the backend's standard logging
pipeline tagged with the originating ``user_id`` / ``tenant_id`` so
log-level filters and indexed fields work the same as for server-side
events.

Schema is permissive on purpose — the frontend evolves on its own
release cadence and old/new fields must not crash this endpoint. The
Pydantic model uses ``extra='allow'`` and forwards everything as a flat
dict.

Auth: cookie-based via ``current_user`` — only logged-in browsers can
ingest. Anonymous failures (e.g. SPA bootstrap 401 → SSO redirect) are
intentionally lost; the redirect path resolves the underlying cause
anyway and an open endpoint would be DDoS-able.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from src.auth import current_user

router = APIRouter()

# Dedicated logger so operators can route client telemetry separately
# from server logs (e.g. a higher-volume index in Loki / Datadog).
log = logging.getLogger("datavibe.client")


class ClientLogRecord(BaseModel):
    """One record from the client.

    Permissive — only ``kind`` is required; anything else is forwarded
    as-is. The discriminator on ``kind`` decides which logger level we
    emit at; see the dispatch table in ``ingest_client_logs``.
    """

    model_config = {"extra": "allow"}
    kind: str = "log"


class ClientLogPayload(BaseModel):
    """Batch wrapper.

    The cap of 500 per request gives ~10x headroom over the frontend's
    per-batch cap (50 today) so a brief spike — e.g. an error storm —
    doesn't get rejected at the wire layer.
    """

    records: list[ClientLogRecord] = Field(default_factory=list, max_length=500)


# Map record kind / level → backend logger method. Centralised so the
# route handler stays small. ``warn`` is normalised to Python's
# ``warning`` to match the std-lib API.
_LEVEL_DISPATCH = {
    "debug": log.debug,
    "info": log.info,
    "warn": log.warning,
    "warning": log.warning,
    "error": log.error,
}


@router.post("/api/client-logs", status_code=status.HTTP_204_NO_CONTENT)
async def ingest_client_logs(
    payload: ClientLogPayload,
    user: OAuth2AccessToken = Depends(current_user),
) -> None:
    if not payload.records:
        return None

    for record in payload.records:
        # ``model_dump`` flattens the open-ended record into a dict.
        # ``exclude_none`` keeps the log line tight when callers omit
        # optional fields.
        data: dict[str, Any] = record.model_dump(exclude_none=True)
        # Stamp identity so log filters can correlate to the user even
        # when the client-side ``scope`` is missing.
        data["user_id"] = user.user_id
        data["tenant_id"] = user.tenant_id

        # ``extra={...}`` was a dead end: the text formatter
        # (``observability._TEXT_FORMAT``) only references ``%(message)s``,
        # and ``_JSONFormatter`` writes a fixed field set, so any custom
        # attribute gets silently dropped. Inline the payload into the
        # message instead — both formatters preserve it. ``default=str``
        # protects against future non-JSON-native fields (datetime, etc.)
        # that a permissive Pydantic schema might pass through.
        record_json = json.dumps(data, ensure_ascii=False, default=str)

        kind = (data.get("kind") or "log").lower()
        if kind == "error":
            log.error("client_error %s", record_json)
        elif kind == "metric":
            log.info("client_metric %s", record_json)
        else:
            level = (data.get("level") or "info").lower()
            method = _LEVEL_DISPATCH.get(level, log.info)
            method("client_log %s", record_json)

    return None
