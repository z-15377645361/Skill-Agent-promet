"""Per-session skill content registry — for output scrubbing.

At skill load (start-of-session and continued chat), distinctive substrings
of ``SKILL.md`` are extracted and bound to the ``session_id``. Output
sanitisation then calls ``scrub_skill_text(text)`` which looks up the
active session via the logging contextvar and replaces any matching
substring with ``[REDACTED:skill]``.

The goal is to catch *verbatim* echo of skill content into user-facing
prose or thinking. Semantic extraction — paraphrase, translation,
selective summarisation — is **not** in scope; that's a model-side
concern that this layer can't defend against.

Lifecycle: registration is idempotent; cleanup happens on
``runner.evict_idle_clients`` to bound memory across long-running
deployments. ``unregister_skill_content`` is also called explicitly
when the producer ends abnormally so stale fingerprints don't survive.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable

from _logging import current_session

# Distinctive-substring threshold. Below this, the false-positive rate of
# matching unrelated prose is too high. 40 chars is roughly a short
# sentence — long enough to be unlikely to collide with random output.
_MIN_FINGERPRINT_LEN = 40

# Cap fingerprint count per session. Skills with hundreds of long
# sentences are rare; this bounds the per-chunk scrub cost.
_MAX_FINGERPRINTS = 200

REDACTION_PLACEHOLDER = "[REDACTED:skill]"

# Placeholder for redacted internal skill names. Reuses the same surface as
# the MCP-tool redaction in ``sanitize.py`` — a skill is an internal capability
# the user should never see named.
SKILL_NAME_PLACEHOLDER = "[内部工具]"

# session_id → list[fingerprint substrings] sorted by length desc.
_registry: dict[str, list[str]] = {}
_lock = threading.Lock()

# Global (session-independent) skill-name denylist. Exact skill-name tokens —
# the dir basenames registered in ``metadata.toml`` — are redacted from output
# and thinking, because a skill name is an internal identifier regardless of
# which session emits it (unlike the per-session fingerprints above, which
# guard *verbatim SKILL.md content* echo). Populated once at app startup
# (``app.lifespan`` scans ``project_sources/skills``). This is the "B" policy:
# every registered name is redacted, including bare brand-like words such as
# ``datavibe`` — matching is plain case-insensitive substring (no ``\b``, which
# is unreliable against adjacent CJK), so collateral redaction of a legitimate
# brand mention is accepted in exchange for never leaking an internal name.
_known_skill_names: set[str] = set()
_name_pattern: re.Pattern[str] | None = None

# An adjacent "skill" / "技能" word is swallowed together with the name so a
# leak like "<name> skill" / "<name> 技能" collapses to a single ``[内部工具]``
# rather than the dangling "[内部工具] skill" that still reads as a tool
# mention. English uses ``\b`` (so "skillet" isn't eaten); CJK 技能 needs none.
_SKILL_WORD = r"(?:skills?\b|技能)"

# Reference-file denylist — basenames under each skill's ``references/`` dir
# (e.g. ``workflow.md`` / ``report-skeleton.md``). Redacted to ``[内部文件]`` so
# the model can't surface internal skill file structure ("see
# references/workflow.md") to the user. Populated at startup alongside the name
# denylist. Distinct placeholder from ``[结果文件]`` (a deliverable path) — these
# are skill internals, not results.
REFERENCE_FILE_PLACEHOLDER = "[内部文件]"
_known_reference_files: set[str] = set()
_ref_pattern: re.Pattern[str] | None = None

# MCP tool-name denylist — full ``mcp__<server>__<tool>`` names registered at
# startup from ``mcp_servers.ALL_MCP_TOOL_NAMES``. Belt-and-suspenders for the
# shape regex in ``sanitize.py``: the regex catches *any* ``mcp__*__*`` (incl.
# unknown future names) but has repeatedly needed edge-case patches (markdown
# escapes 2026-05-20, CJK word-boundary 2026-05-26). Plain case-insensitive
# substring matching of the *known* names — no ``\b`` — is immune to that whole
# class of regex bug by construction, so a registered name can never leak even
# if the regex misses a framing. Same placeholder as skill names: both are
# internal capability identifiers the user must never see.
_known_mcp_tool_names: set[str] = set()
_mcp_pattern: re.Pattern[str] | None = None

# Sentence-ish boundaries: line breaks, Chinese full stops, ASCII
# end-of-sentence punctuation. Errs toward over-splitting (more, shorter
# fingerprints) which is fine — the length filter drops the noise.
_SENTENCE_SPLIT = re.compile(r"[\n。！？.!?]+")


def register_skill_content(session_id: str, content: str) -> None:
    """Bind ``content``'s distinctive substrings to ``session_id``.

    Idempotent: re-registering replaces the previous set (skills can be
    re-loaded on the same session_id and we want the freshest fingerprint).
    """
    if not session_id or session_id == "-":
        return
    fingerprints = _extract_fingerprints(content)
    with _lock:
        _registry[session_id] = fingerprints


def unregister_skill_content(session_id: str) -> None:
    """Drop the fingerprint set for ``session_id``.

    Called from the periodic pool eviction sweep so registry size tracks
    the active-session set, and from producer error / interrupt paths
    so stale fingerprints don't outlive a failed turn.
    """
    with _lock:
        _registry.pop(session_id, None)


def has_session(session_id: str) -> bool:
    """Whether the registry has any fingerprint for ``session_id``."""
    with _lock:
        return session_id in _registry


def register_skill_names(names: Iterable[str]) -> None:
    """Add skill-name tokens to the global output-redaction denylist.

    Additive and idempotent. Names under 2 chars are ignored. The compiled
    alternation is sorted longest-first so a name that is a substring of
    another (``datavibe`` ⊂ ``datavibe-research-orchestrator``) redacts the
    longer match first and isn't mangled into a partial placeholder.

    Also registers the **space form** (hyphens → spaces) for names with ≥3
    segments, so a model that "translates" the dir name into prose
    (``datavibe-research-orchestrator`` → ``Datavibe Research Orchestrator``)
    is still caught. Matching is case-insensitive, so title-case needs no
    separate variant. The ≥3-segment floor is deliberate: a 2-segment space
    form (``conversation-style`` → ``conversation style``) collides with
    ordinary prose, whereas a brand-prefixed 3+ word phrase does not.
    """
    global _name_pattern
    with _lock:
        before = len(_known_skill_names)
        for raw in names:
            token = (raw or "").strip()
            if len(token) >= 2:
                _known_skill_names.add(token)
                segments = token.split("-")
                if len(segments) >= 3:
                    _known_skill_names.add(" ".join(segments))
        if len(_known_skill_names) == before and _name_pattern is not None:
            return
        ordered = sorted(_known_skill_names, key=len, reverse=True)
        if ordered:
            alt = "|".join(re.escape(n) for n in ordered)
            _name_pattern = re.compile(
                rf"(?:{_SKILL_WORD}[ \t]*)?(?:{alt})(?:[ \t]*{_SKILL_WORD})?",
                re.IGNORECASE,
            )
        else:
            _name_pattern = None


def _scrub_known_skill_names(text: str) -> str:
    """Redact registered skill-name tokens (global, session-independent)."""
    pattern = _name_pattern
    if pattern is None:
        return text
    return pattern.sub(SKILL_NAME_PLACEHOLDER, text)


def register_reference_files(names: Iterable[str]) -> None:
    """Add ``references/`` basenames to the global redaction denylist.

    Additive/idempotent. The compiled pattern also consumes an optional
    ``references/`` prefix, so both ``references/workflow.md`` and a bare
    ``workflow.md`` collapse to ``[内部文件]``. Sorted longest-first.
    """
    global _ref_pattern
    with _lock:
        before = len(_known_reference_files)
        for raw in names:
            token = (raw or "").strip()
            if len(token) >= 3:
                _known_reference_files.add(token)
        if len(_known_reference_files) == before and _ref_pattern is not None:
            return
        ordered = sorted(_known_reference_files, key=len, reverse=True)
        if ordered:
            alt = "|".join(re.escape(n) for n in ordered)
            _ref_pattern = re.compile(rf"(?:references/)?(?:{alt})", re.IGNORECASE)
        else:
            _ref_pattern = None


def _scrub_known_reference_files(text: str) -> str:
    """Redact registered ``references/`` basenames (global, session-independent)."""
    pattern = _ref_pattern
    if pattern is None:
        return text
    return pattern.sub(REFERENCE_FILE_PLACEHOLDER, text)


def register_mcp_tool_names(names: Iterable[str]) -> None:
    """Add full MCP tool names to the global output-redaction denylist.

    Additive/idempotent. Each ``mcp__<server>__<tool>`` is registered in its
    bare form **and** its markdown-escaped form (``mcp\\_\\_server\\_\\_tool``,
    which the model emits to stop markdown from italicising the inner
    ``__server__``), so neither slips past the substring scrub. Names not
    starting with ``mcp__`` are ignored. Sorted longest-first so a name that
    is a substring of another redacts the longer match first.
    """
    global _mcp_pattern
    with _lock:
        before = len(_known_mcp_tool_names)
        for raw in names:
            token = (raw or "").strip()
            if not token.startswith("mcp__"):
                continue
            _known_mcp_tool_names.add(token)
            _known_mcp_tool_names.add(token.replace("_", r"\_"))
        if len(_known_mcp_tool_names) == before and _mcp_pattern is not None:
            return
        ordered = sorted(_known_mcp_tool_names, key=len, reverse=True)
        if ordered:
            alt = "|".join(re.escape(n) for n in ordered)
            _mcp_pattern = re.compile(alt, re.IGNORECASE)
        else:
            _mcp_pattern = None


def _scrub_known_mcp_tools(text: str) -> str:
    """Redact registered MCP tool names (global, session-independent)."""
    pattern = _mcp_pattern
    if pattern is None:
        return text
    return pattern.sub(SKILL_NAME_PLACEHOLDER, text)


def _reset_known_skill_names() -> None:
    """Internal — test isolation for all global denylists (skill names,
    reference files, MCP tool names)."""
    global _name_pattern, _ref_pattern, _mcp_pattern
    with _lock:
        _known_skill_names.clear()
        _name_pattern = None
        _known_reference_files.clear()
        _ref_pattern = None
        _known_mcp_tool_names.clear()
        _mcp_pattern = None


def scrub_skill_text(text: str, *, session_id: str | None = None) -> str:
    """Redact internal skill identifiers from ``text``:

    1. **Global skill-name denylist** — exact skill-name tokens registered via
       ``register_skill_names`` become ``[内部工具]``. Session-independent.
    2. **Global reference-file + MCP tool-name denylists** —
       ``register_reference_files`` basenames become ``[内部文件]`` and
       ``register_mcp_tool_names`` full names become ``[内部工具]``. Both
       session-independent.
    3. **Per-session verbatim fingerprints** — substrings of the active
       session's ``SKILL.md`` become ``[REDACTED:skill]``.

    ``session_id`` defaults to the value bound in the logging contextvar
    (``_logging.current_session``). The name denylist runs regardless of
    session; the fingerprint pass is skipped when no session is bound or no
    fingerprints are registered, so this is safe to call from sanitisation
    paths that may run outside any session context (tests, ad-hoc utilities).
    """
    if not text:
        return text
    text = _scrub_known_skill_names(text)
    text = _scrub_known_reference_files(text)
    text = _scrub_known_mcp_tools(text)
    sid = session_id or current_session()
    if sid in (None, "-", ""):
        return text
    with _lock:
        fingerprints = _registry.get(sid)
    if not fingerprints:
        return text
    # Fingerprints are sorted by length desc so we replace the most
    # specific match first; a shorter fingerprint that's a substring of
    # a longer one would otherwise break the longer match if applied first.
    for fp in fingerprints:
        if fp in text:
            text = text.replace(fp, REDACTION_PLACEHOLDER)
    return text


def _extract_fingerprints(content: str) -> list[str]:
    """Split SKILL.md into sentence-ish pieces; keep the distinctive ones."""
    if not content:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in _SENTENCE_SPLIT.split(content):
        s = raw.strip()
        if len(s) < _MIN_FINGERPRINT_LEN:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= _MAX_FINGERPRINTS:
            break
    out.sort(key=len, reverse=True)
    return out


def _registry_size() -> int:
    """Internal — used by tests / metrics to verify cleanup."""
    with _lock:
        return len(_registry)
