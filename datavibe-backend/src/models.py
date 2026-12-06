from datetime import UTC, datetime, timedelta, timezone

from pydantic import BaseModel, Field


def _utcnow() -> datetime:
    """Timezone-aware UTC ``now``. ``datetime.utcnow`` is deprecated in 3.12+."""
    return datetime.now(UTC)


def _cstnow() -> datetime:
    """Timezone-aware CST (UTC+8) ``now`` — used for all DB timestamps."""
    return datetime.now(timezone(timedelta(hours=8)))


# ---------------------------------------------------------------------------
# Session state (mirrors agent-skill-platform CSIP session_state)
# ---------------------------------------------------------------------------


class SessionState(BaseModel):
    stage_id: str | None = None
    stage_label: str | None = None
    gate_id: str | None = None
    gate_label: str | None = None
    status: str = "in_progress"
    user_action_required: str = "none"
    blocking_reason: str | None = None
    summary: str | None = None
    is_final: bool = False


# ---------------------------------------------------------------------------
# Datavibe conversation message
# ---------------------------------------------------------------------------


class Message(BaseModel):
    # Server-assigned uuid (messages.id). Optional so in-memory
    # constructions without a row still validate; populated on every
    # read/write path so the client can use it as an optimistic-concurrency
    # token (see SendMessageRequest.expected_last_message_id).
    id: str | None = None
    role: str  # "user" | "assistant"
    content: str
    timestamp: datetime = Field(default_factory=_utcnow)


# ---------------------------------------------------------------------------
# Datavibe session (stored in SQLite)
# ---------------------------------------------------------------------------


class ConversationSession(BaseModel):
    id: str  # our own session_id (UUID)
    user_id: int  # SSO user_id; sessions are scoped per user
    title: str
    topic: str
    project_name: str = "datavibe"
    skill_name: str = "datavibe"
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)
    # ``done`` is derived from ``session_state.is_final`` at row→model time
    # (see ``sessions._row_to_session``). The DB column was dropped in
    # migration v2 because storing the same fact twice (column ``done``
    # AND JSON field ``is_final``) made drift possible — every writer had
    # to remember to update both, and one bug made the UI stuck. Single
    # source of truth now: the platform's ``is_final`` inside the
    # serialized SessionState.
    done: bool = False
    # User confirmed the workflow result — set true only when the user
    # explicitly clicks "确认完成" in the UI. Until then, even if
    # ``is_final=True`` (platform reached end), the session remains
    # open for further questions/revisions.
    user_confirmed_done: bool = False
    # User-toggleable bin flag. ``True`` means the session lives in the
    # sidebar's Library section instead of the active list. Persisted via
    # PATCH /api/sessions/{id}; frontend previously stored this in
    # localStorage only — lost on cache clear / cross-device.
    is_archived: bool = False

    # agent-skill-platform state.
    # platform_session_id is the platform's id for this conversation
    # (1:1 with our session.id). Was historically named ``run_id`` — that
    # alias was confusing because the platform never uses the word "run".
    platform_session_id: str | None = None
    session_state: SessionState | None = None

    # Cumulative tokens consumed by this session — sum of platform's
    # ``[request-usage]`` grand_totals across every /chat round-trip.
    # Bumped via ``bump_session_and_user_tokens`` on each SSE
    # ``request_end`` frame; defaults 0 for legacy rows (migration v6).
    #
    # ``exclude=True`` keeps the field internal: still populated from DB so
    # backend code can inspect it, but ``model_dump()`` and FastAPI's
    # response serialiser drop it. The frontend only ever sees the derived
    # credit percentage (see ``src.credit``), never raw tokens.
    cumulative_tokens: int = Field(default=0, exclude=True)

    # Messages (not stored in DB row, assembled from messages table)
    messages: list[Message] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# API request/response models
# ---------------------------------------------------------------------------


class CreateSessionRequest(BaseModel):
    """Public create-session payload.

    Intentionally omits platform-specific fields (project / skill names) —
    those are backend implementation details mapped from the optional
    ``business`` id via ``config.resolve_business()``. Callers that don't
    pass a ``business`` get the default mapping (currently the only one).
    """

    topic: str = Field(..., max_length=1000)
    business: str | None = Field(default=None)


class CreateSessionResponse(BaseModel):
    session_id: str
    title: str


class SendMessageRequest(BaseModel):
    content: str = Field(..., max_length=4000)
    # Optimistic-concurrency token (If-Match semantics): the id of the last
    # message the client currently has in its transcript. When set and it no
    # longer matches the session's tail message, the send is rejected with
    # 409 ``stale_messages`` — the client missed a reply (typically a dropped
    # SSE ``message`` event) and must review it before its message is
    # processed. ``None`` = first message / client opts out → no check.
    expected_last_message_id: str | None = None


class SendMessageResponse(BaseModel):
    session_id: str
    status: str = "queued"  # always queued for async
    # Id of the just-persisted user message. The client stamps this onto its
    # optimistically-appended message so its own messages carry an id — which
    # is what it later sends back as ``expected_last_message_id`` (the missed-
    # reply case leaves the prior user message as the transcript tail).
    message_id: str | None = None


class ResourceInfo(BaseModel):
    resource_id: str
    role: str
    filename: str
    media_type: str
    download_url: str | None = None


class SessionStatusResponse(BaseModel):
    """Public session shape. Intentionally drops platform-specific fields
    (project_name / skill_name / run_id) — those are backend internals.
    Frontend only ever knows the business-level identifiers it needs to
    render the conversation: id, title, topic, created/updated, done flag,
    workflow state, messages, resources."""

    session_id: str
    title: str
    topic: str
    created_at: datetime
    updated_at: datetime
    done: bool
    user_confirmed_done: bool = False
    is_archived: bool = False
    session_state: SessionState | None = None
    messages: list[Message] = Field(default_factory=list)
    resources: list[ResourceInfo] = Field(default_factory=list)


class UpdateSessionRequest(BaseModel):
    """Public PATCH payload for ``PATCH /api/sessions/{session_id}``.

    All fields optional — only the ones present in the JSON body are
    applied. Currently the only mutable field is ``is_archived`` (Library
    bin toggle). Adding more here requires a corresponding handler in
    ``sessions.update_session``.
    """

    is_archived: bool | None = None


class SessionListResponse(BaseModel):
    """Cursor-paginated wrapper for ``GET /api/sessions``.

    ``next_cursor`` is the ``updated_at`` ISO string of the LAST entry
    in this page; clients pass it back as ``?before=`` to fetch the
    next page. ``null`` means "no more rows" — clients should stop
    paginating and hide any 加载更多 affordance.
    """

    sessions: list[SessionStatusResponse]
    next_cursor: str | None = None


# ---------------------------------------------------------------------------
# SSE event types
# ---------------------------------------------------------------------------


class SSESessionState(BaseModel):
    event: str = "session_state"
    data: dict


class SSEMessage(BaseModel):
    event: str = "message"
    data: dict


class SSEError(BaseModel):
    event: str = "error"
    data: dict
