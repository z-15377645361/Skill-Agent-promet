"""Pydantic models for the Agent Skill Platform API.

Contract aligned with docs/02.csip-protocol.md and docs/06.api-integration-guide.md.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


def _reject_blank(v: str) -> str:
    """Reject empty or whitespace-only strings.

    ``min_length=1`` alone passes ``"   "`` (3 chars). We need a separate
    strip-then-check so the runner doesn't waste an LLM call on an empty
    prompt (LEAK-API-2, 2026-05-17 §5 跑测). Returns the original (un-
    stripped) value so downstream code sees what the user actually typed.
    """
    if not v.strip():
        raise ValueError("不能为空或仅包含空白字符")
    return v


# ``topic`` ABSOLUTE framework backstop. The *effective* per-project limit is
# enforced at the route boundary via ``config.get_topic_max_chars`` (default
# 4000; a project like pptx opts into more so callers can pass a full markdown
# outline). This cap only bounds the worst case before the route check runs —
# the real outer bound is ``API_MAX_BODY_BYTES`` (1 MiB).
_TOPIC_MAX_CHARS_ABS = 50_000

# Attachment caps. These are framework backstops only — the real outer bound on
# the aggregate payload is ``API_MAX_BODY_BYTES`` (1 MiB, middleware). The
# per-file char cap is generous enough for a full report markdown or a figures
# JSON while still rejecting an obviously-runaway single field with a clean 422
# instead of a blunt 413. ``base64`` content inflates ~33% but stays bounded by
# the same body limit.
_ATTACH_MAX_COUNT = 8
_ATTACH_NAME_MAX = 128
_ATTACH_CONTENT_MAX_CHARS = 500_000


class Attachment(BaseModel):
    """A reference file a caller seeds into the run's working directory.

    Deliberately content-agnostic: the platform makes **no** assumption about
    the file's name, type, or purpose — it only lands the bytes and tells the
    model where they are (see ``runner.attachments``). All business semantics
    (which files, what they mean) live in the caller's ``topic`` and the
    optional per-file ``description``.
    """

    name: str = Field(
        ...,
        min_length=1,
        max_length=_ATTACH_NAME_MAX,
        description="附件文件名(仅 basename);平台落盘到运行目录,不接受路径分隔符",
    )
    content: str = Field(
        ...,
        max_length=_ATTACH_CONTENT_MAX_CHARS,
        description="文件内容;encoding=base64 时为 base64 字符串,否则按 UTF-8 文本写入",
    )
    encoding: Literal["utf-8", "base64"] = Field(
        default="utf-8",
        description="content 的编码:文本用 utf-8(默认),二进制用 base64",
    )
    description: str | None = Field(
        default=None,
        max_length=200,
        description="可选:附件用途说明,平台据此在 prompt 中告知模型这是什么文件",
    )

    @field_validator("name")
    @classmethod
    def _safe_name(cls, v: str) -> str:
        # Reject anything that isn't a bare filename: a caller-supplied name is
        # written to disk, so path separators / traversal / NUL must never get
        # through. The runner double-guards at write time, but failing fast here
        # gives a clean 422 at the API boundary.
        name = v.strip()
        if name in ("", ".", ".."):
            raise ValueError("附件文件名非法")
        if "/" in name or "\\" in name or "\x00" in name:
            raise ValueError("附件文件名不能包含路径分隔符")
        return name


class SkillRunRequest(BaseModel):
    topic: str = Field(
        ...,
        min_length=1,
        max_length=_TOPIC_MAX_CHARS_ABS,
        description="用户输入的任务描述",
    )
    upstream: str | None = Field(
        default=None,
        max_length=64,
        description="可选:本请求使用的上游 label(须在项目 upstream_options 内);省略=项目默认",
    )
    attachments: list[Attachment] | None = Field(
        default=None,
        max_length=_ATTACH_MAX_COUNT,
        description=(
            "可选:随本次任务附带的参考文件。平台落盘到运行目录并在 prompt 中告知"
            "模型其路径;与具体业务/文件类型无关,模型按需读取参考"
        ),
    )

    _validate_topic = field_validator("topic")(_reject_blank)


class ChatRequest(BaseModel):
    feedback: str = Field(
        ..., min_length=1, max_length=4000, description="用户反馈或后续指令"
    )

    _validate_feedback = field_validator("feedback")(_reject_blank)


class AsyncStartRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=_TOPIC_MAX_CHARS_ABS)
    upstream: str | None = Field(
        default=None,
        max_length=64,
        description="可选:本请求使用的上游 label(须在项目 upstream_options 内);省略=项目默认",
    )
    attachments: list[Attachment] | None = Field(
        default=None,
        max_length=_ATTACH_MAX_COUNT,
        description=(
            "可选:随本次任务附带的参考文件。平台落盘到运行目录并在 prompt 中告知"
            "模型其路径;与具体业务/文件类型无关,模型按需读取参考"
        ),
    )

    _validate_topic = field_validator("topic")(_reject_blank)


class AsyncContinueRequest(BaseModel):
    feedback: str = Field(..., min_length=1, max_length=4000)

    _validate_feedback = field_validator("feedback")(_reject_blank)


# ---------------------------------------------------------------------------
# Response components
# ---------------------------------------------------------------------------


class SessionState(BaseModel):
    """Workflow state derived from CSIP marker + frontmatter label catalog.

    Stable contract: stage_id / status / user_action_required / gate_id / is_final.
    Non-load-bearing: stage_label / gate_label / blocking_reason / summary
    (clients should fallback to *_id when labels are null).
    """

    stage_id: str | None = None
    stage_label: str | None = None
    gate_id: str | None = None
    gate_label: str | None = None
    status: str = "unstructured"
    user_action_required: str = "none"
    blocking_reason: str | None = None
    summary: str | None = None
    is_final: bool = False


class ResourceInfo(BaseModel):
    resource_id: str = Field(..., description="资源 ID (16 位 hex hash)")
    role: str = Field(
        ...,
        description=(
            "final (declared deliverable, pin first) / intermediate "
            "(undeclared output/ file) / artifact / attachment"
        ),
    )
    filename: str
    media_type: str
    # Size + content hash let consumers (e.g. datavibe-backend's capture
    # loop) skip re-downloading unchanged deliverables when a continued
    # turn re-emits the same logical artifact. ``content_hash`` is
    # ``None`` for pre-migration rows; ``byte_size`` defaults to 0.
    byte_size: int = 0
    content_hash: str | None = None


class ArtifactInfo(BaseModel):
    """Reserved for skill-reported structured artifacts.

    Currently unused (CSIP marker channel doesn't carry them); kept so the
    response schema is forward-compatible.
    """

    type: str
    artifact_id: str | None = None
    title: str | None = None
    payload: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Response bodies
# ---------------------------------------------------------------------------


class RequestUsageInfo(BaseModel):
    """Per-request token totals returned to integrators.

    ``total`` is the grand sum across all LLM/tool sources; the breakdown
    fields let callers attribute spend per source (LLM turns vs. online
    search vs. knowledge_qa vs. summary). Mirrors ``_request_usage.RequestUsage``.
    """

    total: int = Field(..., description="所有来源 token 总和")
    llm_tokens: int = 0
    llm_turns: int = 0
    online_search_tokens: int = 0
    online_search_calls: int = 0
    knowledge_qa_tokens: int = 0
    knowledge_qa_calls: int = 0
    summary_tokens: int = 0


class SkillRunResponse(BaseModel):
    session_id: str = Field(..., description="平台 session_id；外部用此续话与下载资源")
    message: str = Field(default="", description="干净摘要，不含路径")
    skill_loaded: bool = Field(default=False)
    done: bool = Field(
        default=False, description="等价于 session_state.status == 'completed'"
    )
    session_state: SessionState = Field(default_factory=SessionState)
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    resources: list[ResourceInfo] = Field(default_factory=list)
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Soft warnings surfaced by the runtime. Currently only "
            "'missing_required_output:<name>' for declared outputs that "
            "the skill failed to produce after one retry; clients may "
            "render a notice but should not treat the turn as failed."
        ),
    )
    duration_ms: int | None = None
    total_tokens: RequestUsageInfo | None = None


class ChatResponse(BaseModel):
    session_id: str
    message: str = ""
    done: bool = False
    session_state: SessionState = Field(default_factory=SessionState)
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    resources: list[ResourceInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    duration_ms: int | None = None
    total_tokens: RequestUsageInfo | None = None


class SessionInfo(BaseModel):
    session_id: str
    skill_name: str | None = None
    project_name: str | None = None
    model: str | None = None
    created_at: datetime
    last_active_at: datetime
    status: str = "active"
    session_state: SessionState | None = None


# ---------------------------------------------------------------------------
# Async API
# ---------------------------------------------------------------------------


class AsyncStartResponse(BaseModel):
    session_id: str = Field(..., description="平台 session_id")
    status: str = Field(default="queued")


class AsyncContinueResponse(BaseModel):
    session_id: str
    status: str = Field(default="queued")


class SkillMetaResponse(BaseModel):
    """Skill-upgrade metadata for a project's skill (read from SKILL.md frontmatter).

    All fields optional — a skill that never declared upgrade metadata returns
    nulls, and the caller simply never raises an upgrade banner. ``upgrade_note``
    and ``handoff_prompt`` are user-facing curated strings; ``version`` is a
    monotonic integer bumped only on a substantive methodology change.
    """

    version: int | None = Field(default=None, description="单调递增的方法论版本号")
    upgrade_note: str | None = Field(default=None, description="面向用户的升级说明")
    handoff_prompt: str | None = Field(
        default=None, description="生成交接摘要的预写提示词"
    )


class InterruptResponse(BaseModel):
    """Result of POST /sessions/{id}/interrupt.

    Two flags so callers can distinguish between "graceful SDK-level stop took
    effect" vs "we had to fall back to task cancellation". In normal flow both
    are ``true`` for an actually-running turn, both ``false`` for an idle
    session — neither outcome is an error, just an observation.
    """

    session_id: str
    client_interrupted: bool = Field(
        default=False,
        description="True when the pooled SDK client received the graceful interrupt signal.",
    )
    task_cancelled: bool = Field(
        default=False,
        description="True when an inflight asyncio task was cancelled.",
    )


class AsyncStatusResponse(BaseModel):
    session_id: str
    skill_name: str | None = None
    project_name: str | None = None
    created_at: datetime | None = None
    last_active_at: datetime | None = None
    status: str = "active"
    # Monotonic per-session turn counter — the idempotency key. Bumped once per
    # completed turn; a restart-interrupted turn never commits one, so the
    # resumed re-run yields exactly one new seq (consumers dedupe on this to
    # avoid double-display/record). See docs/06 §1.1 幂等契约.
    turn_seq: int = 0
    # Latest completed turn's clean message, persisted on the session row so a
    # poll after restart / in-memory eviction still returns it (was in-memory
    # only via ``turn_result.message`` before).
    message: str | None = None
    total_tokens: RequestUsageInfo | None = None
    # Last committed CSIP workflow state (stage/gate/status/is_final). Exposed
    # so a consumer recovering a turn after a platform restart can decide
    # whether the workflow should auto-continue (mid-auto-stage) vs pause at a
    # gate — the streaming ``state`` event isn't available on the poll path.
    session_state: dict[str, Any] | None = None
    # Axis-2 turn lifecycle (canonical). Written by all three call modes
    # (sync / streaming / async) — not async-specific despite the legacy
    # ``async_*`` alias fields below. See docs/05 §"状态模型".
    turn_status: str | None = Field(
        default=None, description="queued | running | done | error | cancelled"
    )
    turn_result: dict[str, Any] | None = None
    turn_error: str | None = None
    # DEPRECATED aliases — same values as ``turn_*`` above, kept so existing
    # clients (datavibe-backend) don't break on the rename. New integrations
    # MUST read ``turn_*``; these will be removed once consumers have migrated.
    turn_error_code: int | None = Field(
        default=None, description="HTTP status code, if classification is available."
    )
    async_status: str | None = Field(
        default=None, description="DEPRECATED alias of turn_status"
    )
    async_result: dict[str, Any] | None = None
    async_error: str | None = None
    async_error_code: int | None = Field(
        default=None, description="DEPRECATED alias of turn_error_code"
    )
