"""Streaming SSE producers + heartbeat + no-subscriber watchdog.

Two entry points share most of their machinery:

- ``_run_skill_stream_producer`` — first-turn streaming start, mirrors the
  setup of ``run_skill`` (workspace provisioning, fresh skill prompt,
  bind sdk_session_id post-turn).
- ``_stream_producer`` — continued chat stream, mirrors ``chat`` (look up
  meta, resume SDK conversation, accept ``feedback`` text).

The body of both — drive ``stream_events.stream_turn``, fan into the two
channels, run done-turn finalization (warnings + summary trailers),
publish errors on cancel, and drain the watchdog/heartbeat sibling tasks
— lives in ``_drive_stream_turn`` so a fix to one path applies to both.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime

from claude_agent_sdk import ClaudeSDKClient
from claude_agent_sdk._errors import CLIConnectionError, ProcessError

import _load_metrics
import config
from _logging import get_logger, set_session
from api import sdk_stderr
from security import (
    check_prompt_injection,
    register_skill_content,
)

from .. import csip, inflight, sessions
from . import pool as pool
from . import workspace as ws
from .attachments import write_attachments

# Facade re-export: tests access this via
# ``api.runner.stream.classify_terminal_reason``. Producers themselves don't call
# it (it's invoked inside _drive_stream_turn).
from .stream_classify import (
    classify_terminal_reason as classify_terminal_reason,
)
from .stream_classify import (
    demote_gate_state_if_stage_outputs_missing as demote_gate_state_if_stage_outputs_missing,
)
from .stream_classify import (
    demote_terminal_state_if_outputs_missing as demote_terminal_state_if_outputs_missing,
)
from .stream_drive import (
    _acquire_stream_client,
    _drive_stream_turn,
    _is_orphan_resume_error,
)
from .stream_lifecycle import (
    _finalize_streaming_lifecycle,
    _setup_streaming_lifecycle,
)

# Facade re-export: ``test_runner_stream`` accesses this via
# ``runner.stream._publish_resources_mid_turn`` for the mid-turn resources
# unit tests; producers themselves now route through ``_publish_turn_completion``.
from .stream_publish import (
    _publish_resources_mid_turn as _publish_resources_mid_turn,
)
from .stream_publish import (
    _publish_terminal_error,
    _publish_turn_completion,
)

logger = get_logger("api.runner")

__all__ = [
    "_publish_resources_mid_turn",
    "_run_skill_stream_producer",
    "_stream_producer",
    "classify_terminal_reason",
    "demote_gate_state_if_stage_outputs_missing",
    "demote_terminal_state_if_outputs_missing",
]


# ---------------------------------------------------------------------------
# Producer entry points
# ---------------------------------------------------------------------------


async def _stream_producer(
    *,
    session_id: str,
    feedback: str,
    lang: str,
    main_channel,
    thinking_channel,
) -> None:
    """Run one streaming **continued** chat turn."""
    set_session(session_id)
    logger.info("[stream-chat-start] feedback_len=%d", len(feedback))
    # ``_setup_streaming_lifecycle`` registers the thinking channel, spawns
    # the heartbeat + watchdog background tasks, and starts the per-request
    # token + timing accumulators. Symmetric teardown lives in
    # ``_finalize_streaming_lifecycle`` (outer ``finally`` below).
    lifecycle = _setup_streaming_lifecycle(
        session_id=session_id,
        main_channel=main_channel,
        thinking_channel=thinking_channel,
        lang=lang,
        request_timing_label="stream-chat",
    )
    # Axis-2: mark this turn in-progress so a restart mid-turn leaves a
    # ``running`` row that ``reconcile_orphaned_turns`` resumes (parity with
    # the async path). The continuation row already exists, so this persists;
    # terminal state is written in ``_finalize_streaming_lifecycle``.
    await sessions.set_turn_status(session_id, sessions.TurnStatus.RUNNING)
    used_pool = False
    client: ClaudeSDKClient | None = None
    done_flag = False  # captured in outer finally for session-level emit
    # ``[stream-close]`` reason — answers "did the frontend's thinking
    # state turn off because the turn completed, the user interrupted,
    # or something errored?". Updated to ``completed`` only after the
    # final ``done`` event is published; updated to ``interrupted`` /
    # ``errored`` in the except handler.
    close_reason: str = "unknown"
    # Pre-init for the [request-summary] line in case meta load fails before
    # we can capture them — keeps the finally block defensive.
    upstream_for_summary: str = "-"
    model_for_summary: str = "-"
    try:
        await check_prompt_injection(feedback)
        meta = sessions.get(session_id)
        if meta is None:
            raise ValueError(f"Session not found: {session_id}")
        sdk_session_id = sessions.get_sdk_session(session_id)
        if not sdk_session_id:
            raise ValueError(
                f"Session has no SDK resume id (run never produced one): {session_id}"
            )
        project_name = meta.get("project_name")
        # Resume-path guard: re-provision if the TTL janitor reaped the
        # workspace while the (TTL-less) DB row stayed resumable, and refresh
        # its mtime so an actively-used session isn't reaped next sweep. Must
        # run before load_catalog / read_skill_raw below, which read from it.
        workspace = str(
            ws.ensure_workspace(
                session_id,
                project_name,
                meta.get("workspace_dir") or str(ws.workspace_for(session_id)),
            )
        )
        options = csip.build_options(
            project_name,
            model=meta.get("model"),
            resume=sdk_session_id,
            cwd_override=workspace,
            session_id=session_id,
            upstream_label=meta.get("upstream_label"),
        )
        # Announce + capture upstream/model for the [request-summary] line.
        # See ``runner.batch.run_skill`` for the same announce pattern.
        upstream_for_summary = meta.get("upstream_label") or "-"
        model_for_summary = meta.get("model") or "-"
        logger.info(
            "[upstream-resolved] upstream=%s model=%s",
            upstream_for_summary,
            model_for_summary,
        )
        skill_name = meta.get("skill_name") or ""
        # Consecutive missing-required-output blocks carried on the persisted
        # session_state (mirrors ``outputs_retry.collect_with_outputs_retry``): lets the
        # outputs-retry escalate to manual_intervention after N straight misses
        # instead of nudging every turn forever.
        prior_output_block_count = int(
            (meta.get("session_state") or {}).get("output_block_count", 0)
        )
        _load_metrics.bind_session(
            session_id, skill_name, project_name=project_name or "-"
        )
        from _logging import set_project, set_skill, set_upstream

        set_skill(skill_name)
        set_project(project_name or "-")
        set_upstream(upstream_for_summary)
        catalog = csip.load_catalog(skill_name, workspace)
        register_skill_content(
            session_id,
            csip.read_skill_raw(skill_name, workspace),
        )
        timeout = config.get_request_timeout(project_name)

        # Wrap "connect + query + drive" so we can retry once when the
        # first attempt fails with an orphan ``--resume`` ID. ``pool``
        # bookkeeping stays bound to the attempt — unmark on every exit
        # path so a failed attempt doesn't leave the session marked busy.
        async def _attempt(opts):
            cl, pooled = await _acquire_stream_client(session_id, opts)
            inflight.set_client(session_id, cl)
            pool.mark_in_use(session_id)
            try:
                await cl.query(feedback)
                drive = await _drive_stream_turn(
                    session_id=session_id,
                    client=cl,
                    catalog=catalog,
                    workspace=workspace,
                    timeout=timeout,
                    lang=lang,
                    main_channel=main_channel,
                    thinking_channel=thinking_channel,
                    phase_state=lifecycle.phase_state,
                    raw_text_sink=lifecycle.raw_text_sink,
                    prior_output_block_count=prior_output_block_count,
                )
                return cl, pooled, drive
            finally:
                pool.unmark_in_use(session_id)

        try:
            client, used_pool, drive_result = await _attempt(options)
        except CLIConnectionError as exc:
            if "Working directory does not exist" not in str(exc):
                raise
            # TOCTOU backstop for ``ensure_workspace`` above: the janitor
            # reaped the workspace in the gap before the SDK ``connect()``.
            # Re-provision and retry once with ``resume`` intact — the cwd is
            # restored but the SDK conversation jsonl is separate, so a
            # concurrently-reaped jsonl would still surface as the orphan
            # ProcessError below (not double-healed here; that's the rarer
            # both-reaped case). Evict any pooled client bound to the dead cwd.
            logger.warning(
                "[stream-workspace-heal] session=%s cwd vanished mid-connect — "
                "re-provisioning + retrying",
                session_id,
            )
            evicted = pool.evict(session_id)
            if evicted is not None:
                with suppress(Exception):
                    await evicted.disconnect()
            ws.ensure_workspace(session_id, project_name, workspace)
            client, used_pool, drive_result = await _attempt(options)
        except ProcessError as exc:
            if not _is_orphan_resume_error(session_id, exc):
                raise
            # Stale sdk_session_id — the jsonl it referenced was wiped from
            # ``/root/.claude/projects`` (most likely by a pre-mount
            # ``podman rm``). Self-heal by retrying without ``--resume`` so
            # the SDK starts a fresh conversation. Caller-visible
            # ``session_id`` stays the same; the SDK-side history is
            # already gone, so we lose nothing additional vs. failing here.
            logger.warning(
                "[stream-fallback] session=%s orphan sdk_session_id=%s — "
                "retrying without resume",
                session_id,
                sdk_session_id,
            )
            # Pooled client (if any) is also bound to the dead conversation —
            # evict + disconnect so the retry starts cold. Fresh clients from
            # the failed attempt are local to ``_attempt`` and torn down by
            # the SDK on ProcessError; we don't have a handle here.
            evicted = pool.evict(session_id)
            if evicted is not None:
                with suppress(Exception):
                    await evicted.disconnect()
            # Drop the captured stderr lines so a second (unrelated) failure
            # isn't mis-classified by stale "No conversation found" entries.
            sdk_stderr.clear_sdk_stderr_buffer(session_id)
            options = csip.build_options(
                project_name,
                model=meta.get("model"),
                cwd_override=workspace,
                session_id=session_id,
                upstream_label=meta.get("upstream_label"),
            )
            client, used_pool, drive_result = await _attempt(options)

        (
            done_flag,
            accumulated_text,
            session_state,
            _duration_ms,
            _cost_usd,
            sdk_returned,
            terminal_reason,
        ) = drive_result

        # Rebind sdk_session_id if it changed. Under normal resume this is
        # a no-op (SDK returns the same id); after the fallback it's the
        # critical update that prevents the NEXT turn from tripping on the
        # same orphan UUID still cached in DB.
        if sdk_returned and sdk_returned != sdk_session_id:
            await sessions.bind_sdk_session(session_id, sdk_returned)

        await sessions.update(
            session_id,
            {
                "last_active_at": datetime.now(UTC),
                # Persist session_state (mirrors batch chat path) so the
                # output_block_count accumulator survives to the next turn.
                "session_state": session_state,
                "status": "completed" if done_flag else "active",
            },
        )

        await _publish_turn_completion(
            session_id=session_id,
            workspace=workspace,
            accumulated_text=accumulated_text,
            raw_text_sink=lifecycle.raw_text_sink,
            catalog=catalog,
            main_channel=main_channel,
            request_usage=lifecycle.request_usage,
            terminal_reason=terminal_reason,
            done_flag=done_flag,
            model=meta.get("model"),
        )
        close_reason = "completed"

        # Cache the client for the next turn (mirrors batch path
        # behaviour). On failure paths below we drop it.
        if not used_pool:
            await pool.cache_client(session_id, client)
        else:
            pool.touch(session_id)
    except (Exception, asyncio.CancelledError) as exc:
        is_cancel, _code, _msg = await _publish_terminal_error(
            exc=exc,
            session_id=session_id,
            log_tag="stream-chat-start",
            main_channel=main_channel,
            thinking_channel=thinking_channel,
        )
        close_reason = "interrupted" if is_cancel else "errored"
        # If a fresh (non-pooled) client was created, disconnect it; pooled
        # clients stay where they are unless the failure suggests they're
        # broken — for simplicity v1 keeps them.
        if client is not None and not used_pool:
            try:
                await client.disconnect()
            except Exception:
                # Fresh stream client teardown is best-effort while reporting error.
                pass
        if is_cancel:
            raise
    finally:
        await _finalize_streaming_lifecycle(
            session_id=session_id,
            main_channel=main_channel,
            thinking_channel=thinking_channel,
            lifecycle=lifecycle,
            close_reason=close_reason,
            done_flag=done_flag,
            upstream_label=upstream_for_summary,
            model_label=model_for_summary,
        )


async def _run_skill_stream_producer(
    *,
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
    lang: str,
    main_channel,
    thinking_channel,
    upstream: str | None = None,
    attachments: list | None = None,
) -> None:
    """Streaming counterpart of :func:`runner_batch.run_skill`."""
    set_session(session_id)
    _load_metrics.bind_session(session_id, skill_name, project_name=project_name or "-")
    from _logging import set_project, set_skill, set_upstream

    set_skill(skill_name)
    set_project(project_name or "-")
    set_upstream(upstream or "-")
    logger.info(
        "[stream-skill-start] skill=%s project=%s topic_len=%d",
        skill_name,
        project_name,
        len(topic),
    )
    # Shared lifecycle: thinking-channel registration + heartbeat/watchdog
    # tasks + request usage/timing accumulators. See ``_stream_producer``
    # for the symmetry with ``_finalize_streaming_lifecycle`` in the outer
    # ``finally`` block below.
    lifecycle = _setup_streaming_lifecycle(
        session_id=session_id,
        main_channel=main_channel,
        thinking_channel=thinking_channel,
        lang=lang,
        request_timing_label="stream-skill",
    )
    # Axis-2: mark in-progress. First-turn row doesn't exist until the upsert
    # below, so this is in-memory only until then (parity with start_async's
    # QUEUED-before-upsert); an interrupted first turn has no sdk_session_id to
    # resume anyway, so reconcile correctly errors it rather than resuming.
    await sessions.set_turn_status(session_id, sessions.TurnStatus.RUNNING)
    used_pool = False
    client: ClaudeSDKClient | None = None
    done_flag = False
    # See ``_stream_producer`` for the [stream-close] reason contract.
    close_reason: str = "unknown"
    # Pre-init for [request-summary] — upstream is a function arg (always
    # bound), model only known after build_options succeeds.
    model_for_summary: str = "-"
    try:
        await check_prompt_injection(topic)

        workspace = ws.provision_workspace(session_id, project_name)
        attachments_note = write_attachments(workspace, attachments)
        options = csip.build_options(
            project_name,
            cwd_override=str(workspace),
            session_id=session_id,
            upstream_label=upstream,
        )
        # See ``runner.batch.run_skill`` for the start-time announce rationale.
        model_for_summary = getattr(options, "model", None) or "-"
        logger.info(
            "[upstream-resolved] upstream=%s model=%s",
            upstream or "-",
            model_for_summary,
        )
        skill_prompt = csip.build_skill_prompt(
            skill_name,
            topic,
            str(workspace),
            session_id=session_id,
        )
        # Attachment handling is orthogonal to CSIP prompt construction: write
        # the seeded files and append their skill-neutral manifest to the built
        # prompt. No-op when there are no attachments, so conversational skills
        # are unaffected.
        if attachments_note:
            skill_prompt.prompt = f"{skill_prompt.prompt}\n\n{attachments_note}"
        catalog = skill_prompt.catalog
        register_skill_content(session_id, skill_prompt.raw_content)
        timeout = config.get_request_timeout(project_name)

        client, used_pool = await _acquire_stream_client(session_id, options)
        inflight.set_client(session_id, client)
        pool.mark_in_use(session_id)
        try:
            await client.query(skill_prompt.prompt)
            (
                done_flag,
                accumulated_text,
                session_state,
                _duration_ms,
                _cost_usd,
                sdk_returned,
                terminal_reason,
            ) = await _drive_stream_turn(
                session_id=session_id,
                client=client,
                catalog=catalog,
                workspace=str(workspace),
                timeout=timeout,
                lang=lang,
                main_channel=main_channel,
                thinking_channel=thinking_channel,
                phase_state=lifecycle.phase_state,
                raw_text_sink=lifecycle.raw_text_sink,
            )

            # Persist session metadata + sdk binding so /chat/stream can
            # resume from this run (mirror run_skill's post-turn block).
            if sdk_returned:
                await sessions.bind_sdk_session(session_id, sdk_returned)
            else:
                logger.warning(
                    "[no-sdk-session] returned — chat() will not be resumable"
                )

            now = datetime.now(UTC)
            await sessions.upsert(
                session_id,
                {
                    "skill_name": skill_name,
                    "project_name": project_name,
                    "model": getattr(options, "model", None),
                    "upstream_label": upstream,
                    "created_at": now,
                    "last_active_at": now,
                    "status": "completed" if done_flag else "active",
                    "session_state": session_state,
                    "workspace_dir": str(workspace),
                },
            )

            await _publish_turn_completion(
                session_id=session_id,
                workspace=workspace,
                accumulated_text=accumulated_text,
                raw_text_sink=lifecycle.raw_text_sink,
                catalog=catalog,
                main_channel=main_channel,
                request_usage=lifecycle.request_usage,
                terminal_reason=terminal_reason,
                done_flag=done_flag,
                model=getattr(options, "model", None),
            )
            close_reason = "completed"

            if not used_pool:
                await pool.cache_client(session_id, client)
            else:
                pool.touch(session_id)
        finally:
            pool.unmark_in_use(session_id)
    except (Exception, asyncio.CancelledError) as exc:
        is_cancel, _code, _msg = await _publish_terminal_error(
            exc=exc,
            session_id=session_id,
            log_tag="stream-skill-start",
            main_channel=main_channel,
            thinking_channel=thinking_channel,
        )
        close_reason = "interrupted" if is_cancel else "errored"
        if client is not None and not used_pool:
            try:
                await client.disconnect()
            except Exception:
                # Fresh stream client teardown is best-effort while reporting error.
                pass
        if is_cancel:
            raise
    finally:
        await _finalize_streaming_lifecycle(
            session_id=session_id,
            main_channel=main_channel,
            thinking_channel=thinking_channel,
            lifecycle=lifecycle,
            close_reason=close_reason,
            done_flag=done_flag,
            upstream_label=upstream or "-",
            model_label=model_for_summary,
            entry_tag="run_skill",
        )
