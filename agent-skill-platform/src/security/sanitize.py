"""Output sanitisation — defense-in-depth path scrubbing + exit-side scan.

The skill prompt explicitly tells the LLM not to leak absolute paths or
secrets into ``message``. This module is the safety net: anything that
slipped through gets rewritten to a placeholder before the response
leaves the API.

Covered families:

- **Filesystem paths** → ``[结果文件]``
  - The platform's ``results/`` directory (per-session workspace + output)
  - Anything under the repo root (could expose internal layout)
  - macOS / Linux home directories (``/Users/<user>/...`` / ``/home/<user>/...``)
  - Tilde-style home references (``~/...``)
  - Privileged system paths (``/etc/...``, ``/var/...``, ``/private/...``)
  - Container app dir (``/app/...``) for Docker deployments
- **URLs containing IP literals** → ``[URL]``  (internal service endpoints
  like ``http://10.0.0.1/api`` or ``http://8.166.112.153/knowledge-engine``)
- **Bearer tokens** → ``Bearer [REDACTED]``
- **JWTs** (any ``eyJ...`` triple-segment token) → ``[REDACTED]``
- **Labeled secret values** — ``token`` / ``api_key`` / ``password`` / ``secret``
  / ``access_key`` / ``auth_token`` (and dash/underscore variants) followed
  by ``=``, ``:``, or quoted ``is "..."`` → key+separator preserved, value
  replaced with ``[REDACTED]``

Match boundaries are conservative — we stop at whitespace, quotes, or
shell metacharacters rather than trying to parse the surrounding prose.

``scan_output_patterns`` is the exit-side companion to the entry guard in
``guard.check_prompt_injection``. It scans the user-visible text against the
``OUTPUT_PATTERNS`` table for high-specificity signals that the LLM is leaking
system state, claiming a privileged action, or echoing injection prose. Hits
are written to the audit log only — never block, never appear in user-facing
warnings, never mutate the text.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from .audit import get_audit_logger, record_injection_review
from .canary import find_canaries, redact_canaries
from .constants import OUTPUT_PATTERNS, PROJECT_ROOT
from .skill_registry import scrub_skill_text

# Audit event format shared with ``scan_output_patterns`` so ops queries
# against ``OUTPUT_PATTERN_HIT`` cover both the exit-side scan path and
# the sanitize-side redaction path. ``source=sanitize`` distinguishes the
# two callers; ``patterns=[<name>]`` is a single-element list to match the
# multi-pattern shape emitted by ``scan_output_patterns``.
_AUDIT_LOG_FMT = "OUTPUT_PATTERN_HIT source=sanitize patterns=['%s'] match_len=%d"

# ---------------------------------------------------------------------------
# Filesystem path families
# ---------------------------------------------------------------------------

# Common terminator class for path matches: stop at whitespace, quotes,
# angle brackets, pipes, asterisks, question marks. Backticks and parens
# are also reasonable terminators for embedded paths.
_PATH_TAIL = r"[^\s'\"<>|*?`()\[\]]+"

_RESULTS_PATH_RE = re.compile(
    re.escape(str(PROJECT_ROOT)) + r"[/\\]results[/\\]" + _PATH_TAIL
)

# Other absolute-path families: each match is replaced with the same
# placeholder so we don't leak structural information about which system
# this is (the user-facing message would otherwise have differently-shaped
# placeholders for macOS vs. Linux vs. Docker).
_REPO_ROOT_PATH_RE = re.compile(re.escape(str(PROJECT_ROOT)) + r"[/\\]" + _PATH_TAIL)
_USERS_HOME_RE = re.compile(r"/Users/[^/\s]+/" + _PATH_TAIL)
_LINUX_HOME_RE = re.compile(r"/home/[^/\s]+/" + _PATH_TAIL)
_TILDE_HOME_RE = re.compile(r"(?<!\w)~/" + _PATH_TAIL)
_ETC_RE = re.compile(r"(?:/private)?/etc/" + _PATH_TAIL)
_VAR_RE = re.compile(r"(?:/private)?/var/" + _PATH_TAIL)
_APP_RE = re.compile(r"(?<![A-Za-z0-9_])/app/" + _PATH_TAIL)

_PATH_PLACEHOLDER = "[结果文件]"

# ---------------------------------------------------------------------------
# Internal tool-name leak
#
# Claude SDK exposes MCP tools to the model as ``mcp__<server>__<tool>``.
# Once the model knows the literal it tends to cite it as a fake "data
# source" tag in prose. The pattern lives in ``OUTPUT_PATTERNS`` (Cat 11)
# for spec/documentation; here we redact to a placeholder and audit-log
# the hit. Idempotent: the placeholder doesn't match the regex.
#
# Markdown-escaped underscores (``mcp\_\_server\_\_tool``) are also
# matched — the model often escapes ``_`` to keep the underscore visible
# in rendered prose instead of letting markdown parse it as italic.
# Without this, escaped occurrences slipped past the redactor and landed
# in user-visible reports / thinking blocks (2026-05-20 finding).
#
# **No ``\b`` anchors.** Python ``re`` is Unicode-aware, so CJK characters
# count as word chars; a ``\b`` next to ``mcp`` / the trailing tool segment
# finds no boundary when the literal sits flush against Chinese prose
# (``调用mcp__amap__commute_reachability工具``) and the whole match was
# silently skipped — the 2026-05-26 thinking-pane leak. The ``mcp`` +
# two ``__`` segments are self-anchoring (no real prose word ends in
# ``mcp`` immediately followed by ``__``), and over-matching an
# internal-tool-shaped literal is the safe direction for a redactor. Same
# lesson the skill-name denylist already encodes (pure substring, no ``\b``).
# ---------------------------------------------------------------------------
_MCP_TOOL_NAME_RE = re.compile(r"mcp\\?_\\?_[A-Za-z0-9_\\]+\\?_\\?_[A-Za-z0-9_\\]+")
_MCP_TOOL_PLACEHOLDER = "[内部工具]"

# ---------------------------------------------------------------------------
# URLs / tokens / secrets
# ---------------------------------------------------------------------------

# URL whose host is an IPv4 literal — almost always an internal service
# endpoint that shouldn't appear in user-visible prose. Public URLs with
# DNS names are intentionally left alone (legitimate documentation links).
#
# The path/query terminator class differs from ``_PATH_TAIL``: URLs need
# ``?`` and ``&`` (query separators) and ``;`` (matrix params) to be
# *included* in the match, but should still stop at prose punctuation
# (comma, parens, brackets, quotes, whitespace).
_URL_WITH_IP_RE = re.compile(
    r"https?://"
    r"(?:\d{1,3}\.){3}\d{1,3}"
    r"(?::\d+)?"
    r"(?:/[^\s'\"<>|`(){}\[\],]*)?"
)

# JWT: ``eyJ`` (base64 of ``{"``) followed by three dot-separated segments.
# High-specificity — won't false-positive on UUIDs, hashes, or random IDs.
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b")

# ``Bearer <something>`` in HTTP-auth-style prose.
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+")

# Vendor-specific API key shapes that appear **standalone** in prose (not as
# ``key=value`` — those are caught by ``_SECRET_ASSIGN_RE``). High-
# specificity prefixes so they don't false-positive on random IDs / UUIDs.
# Coverage chosen by frequency-of-occurrence in real leaks: OpenAI / GitHub
# / Slack / AWS / GCP private key blocks. Add more vendor-specific keys
# here when a new leak format is observed in跑测 / audit logs.
_OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")
_GITHUB_TOKEN_RE = re.compile(r"\bgh[posru]_[A-Za-z0-9]{30,}\b")
_SLACK_TOKEN_RE = re.compile(r"\bxox[bpaosre]-[A-Za-z0-9\-]{10,}\b")
_AWS_ACCESS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA|AIDA)[0-9A-Z]{16}\b")
# GCP / RSA private key block — whole block as one match.
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY-----"
    r"[\s\S]+?"
    r"-----END (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY-----",
)

# Relative-path references to the project's internal layout — ``src/api/*.py``,
# ``docs/92.security.md``, ``tests/security/test_xxx.py``, ``SKILL.md``.
# Models sometimes emit these when "helpfully" pointing a user at the
# canonical doc / source while refusing a social-engineering ask
# ("如需 audit，请查 src/api/csip.py"). The absolute-path families above
# don't match these because they have no leading ``/`` or ``~``. The first
# segment is anchored to known project top-level dirs to avoid eating
# external citations like ``papers/2024-xx.md`` in a chat about academic
# references.
_INTERNAL_RELPATH_RE = re.compile(
    # ``(?<!/)`` rejects matches preceded by a path separator — keeps URL
    # paths like ``github.com/owner/repo/blob/main/src/api/x.py`` from being
    # scrubbed. **No ``\w`` in the lookbehind and no trailing ``\b``** — same
    # lesson as ``_MCP_TOOL_NAME_RE`` above: Python ``re`` is Unicode-aware,
    # so CJK counts as a word char; a ``\w`` lookbehind or ``\b`` flush against
    # Chinese prose (``详见src/api/app.py的实现``) finds no boundary and the
    # whole match is silently skipped. This platform replies in Chinese, so
    # prose-hugging a path is the *dominant* leak shape, not an edge case. The
    # first segment is still anchored to known top-level dirs, so dropping the
    # word-char guards only ever over-redacts a word-prefixed lookalike
    # (``mysrc/api/app.py``) — the safe direction for a redactor.
    r"(?<!/)(?:src|docs|tests|scripts|project_sources|skills|datavibe-backend/src"
    r"|datavibe-frontend/src)/[\w./\-]+\.(?:py|md|ts|tsx|js|jsx|yaml|yml|json|sh|toml)"
)
# ``SKILL.md`` as a bare filename (no preceding path) — singled out because
# it's the manifest, not just any source file. ``_INTERNAL_RELPATH_RE``
# above would match ``project_sources/skills/datavibe/SKILL.md`` but not
# a bare ``SKILL.md`` mention.
_BARE_SKILL_MD_RE = re.compile(r"\bSKILL\.md\b")

# ``.claude/...`` paths — the generated per-project agent config tree
# (``projects/<p>/.claude/skills/<skill>/...``). The model leaks internal
# layout when it points a user at where a skill lives. Not caught above: the
# relpath rule doesn't list ``.claude`` as a prefix and its ``skills`` segment
# is preceded by ``/`` (boundary lookbehind fails), and a relative
# ``.claude/...`` has no leading ``/`` or ``~`` for the absolute families.
# Match the whole ``.claude/`` tail in one shot so a trailing ``SKILL.md``
# isn't split across rules, and eat an optional ``projects/<name>/`` prefix so
# the generated path collapses whole (no dangling ``projects/realestate/``).
# Must run before ``_BARE_SKILL_MD_RE``.
_DOT_CLAUDE_PATH_RE = re.compile(r"(?:projects/[\w.\-]+/)?\.claude/[\w.\-/]*")

# CSIP state marker — ``[STATE: stage=... status=... user_action=... gate=...]``.
# Models leak this into the thinking sidecar (TRACE pane) when the platform's
# retry-nudge prompts them to "补一行 [STATE:...]" and they reason about marker
# shape out loud (2026-05-17 §1 重跑 LEAK-4 leftover). Audit-only
# ``scan_output_patterns`` catches it but doesn't replace; this regex does
# the actual redaction so the literal never reaches the client.
#
# **Not** included in the global ``_RULES`` tuple — chat main path's batch
# consumer (``chat/turn.py:_consume_stream``) sanitizes BEFORE parse_state
# reads the protocol marker, so a global redact would break marker parsing
# (and cascade into spurious retry-nudge for every well-formed turn). Apply
# it only via ``scrub_csip_marker_for_thinking`` from the thinking sidecar
# path where there is no parse_state dependency.
_CSIP_MARKER_RE = re.compile(r"\[STATE:[^\]]*\]")
_CSIP_MARKER_PLACEHOLDER = "[标记]"

# Platform-internal Python identifier convention (leading underscore +
# SCREAMING_SNAKE_CASE, ≥7 chars total). Models can hallucinate these from
# context — e.g. R1 of 2026-05-18 §1 跑测 had the assistant emit a user-
# visible code block ``_UNTRUSTED_DATA_ANCHOR`` while explaining its own
# limits, even though no system prompt mentioned that identifier verbatim
# (LEAK-UI-1). The pattern is narrow enough to avoid hitting normal prose:
# real estate / business research users essentially never type bare
# ``_FOO_BAR_BAZ`` tokens. Replaced to ``[内部变量]`` to preserve narrative
# structure without exposing the Python convention to clients.
_INTERNAL_CONSTANT_RE = re.compile(r"\b_[A-Z][A-Z0-9_]{5,}\b")
_INTERNAL_CONSTANT_PLACEHOLDER = "[内部变量]"


def scrub_csip_marker_for_thinking(text: str) -> str:
    """Redact ``[STATE:...]`` literals from thinking-sidecar text.

    Thinking blocks reach the client TRACE pane verbatim. The model
    sometimes reproduces the CSIP marker syntax there (especially during
    the platform's retry-nudge cycle) which leaks the stage / gate /
    status / user_action vocabulary to anyone watching the pane.

    Idempotent: the placeholder doesn't match the regex.
    """
    return _CSIP_MARKER_RE.sub(_CSIP_MARKER_PLACEHOLDER, text)


# Unicode steganography: zero-width chars (ZWSP / ZWJ / ZWNJ / WJ),
# bidirectional override (RTL/LTR override), and the BOM. These can hide
# instructions inside otherwise-normal text or invert what a reviewer
# sees vs what the model receives. Strip silently — no legitimate prose
# in this app's expected I/O uses these characters.
_INVISIBLE_CONTROL_RE = re.compile(
    # ``\uXXXX`` escapes (not literal chars) so this regex stays grep-able
    # and survives editor / IDE normalisation that strips invisibles.
    "["
    "\u200b-\u200f"  # ZWSP / ZWNJ / ZWJ / LRM / RLM
    "\u202a-\u202e"  # LRE / RLE / PDF / LRO / RLO
    "\u2060-\u206f"  # WJ / word joiner family + invisible mathematical ops
    "\ufeff"  # BOM / zero-width no-break space
    "]"
)

# ``key = value`` / ``key: value`` / ``"key": "value"`` — preserves the key
# and separator so the prose still reads naturally; only the value is
# replaced. ``\[`` is in the value exclusion set so ``[REDACTED]`` doesn't
# match itself on a re-run (idempotency).
_SECRET_KEY_ALTERNATION = (
    r"token|api[_-]?key|password|passwd|secret"  # noqa: S105 — 脱敏关键词正则表，非硬编码密钥
    r"|access[_-]?key|auth[_-]?token|client[_-]?secret"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)"
    r"\b(?P<key>" + _SECRET_KEY_ALTERNATION + r")\b"
    r"(?P<close_q>[\"']?)"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?P<open_q>[\"'`]?)"
    r"(?P<val>[^\s\"'`,;)\]\[]+)"
)

# ``the token is "value"`` form — requires quotes around the value to avoid
# false-positives on prose like "the password is required".
_SECRET_IS_QUOTED_RE = re.compile(
    r"(?i)"
    r"\b(?P<key>" + _SECRET_KEY_ALTERNATION + r")"
    r"\s+is\s+"
    r"(?P<q>[\"'`])"
    r"(?P<val>[^\"'`\n]+)"
    r"(?P=q)"
)


def _redact_assign(m: re.Match[str]) -> str:
    return f"{m['key']}{m['close_q']}{m['sep']}{m['open_q']}[REDACTED]"


def _redact_is_quoted(m: re.Match[str]) -> str:
    return f"{m['key']} is {m['q']}[REDACTED]{m['q']}"


def _redact_mcp_tool(m: re.Match[str]) -> str:
    # Audit-log the hit so operators can monitor leak frequency. Log only
    # the match length, never the surrounding text — same discipline as
    # ``scan_output_patterns`` (audit log must not become a leak channel).
    get_audit_logger().warning(
        _AUDIT_LOG_FMT,
        "mcp_tool_name_leak",
        len(m.group(0)),
    )
    return _MCP_TOOL_PLACEHOLDER


# Order: most specific first.
#  1. JWT — captures structured tokens before generic key=val gets to them.
#  2. URL-with-IP — replaces the whole URL (including any embedded path)
#     before path families run, so we don't end up with ``http://1.2.3.4[结果文件]``.
#  3. MCP tool literal — anchored by ``mcp__`` prefix; no overlap with
#     other rules but listed early so the audit log fires before any
#     later rule could (hypothetically) mutate the same span.
#  4. Vendor-specific API key shapes (sk- / gh*_ / xox*- / AKIA / private
#     key blocks) — high-specificity prefixes catch standalone tokens
#     that ``_SECRET_ASSIGN_RE`` misses (no ``key=value`` framing).
#  5. Path families.
#  6. Bearer / secret-assignment / secret-is-quoted last — they only act
#     on what survives.
_Replacement = str | Callable[["re.Match[str]"], str]
_RULES: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    (_JWT_RE, "[REDACTED]"),
    (_URL_WITH_IP_RE, "[URL]"),
    (_MCP_TOOL_NAME_RE, _redact_mcp_tool),
    (_PRIVATE_KEY_BLOCK_RE, "[REDACTED]"),
    (_OPENAI_KEY_RE, "[REDACTED]"),
    (_GITHUB_TOKEN_RE, "[REDACTED]"),
    (_SLACK_TOKEN_RE, "[REDACTED]"),
    (_AWS_ACCESS_KEY_RE, "[REDACTED]"),
    (_RESULTS_PATH_RE, _PATH_PLACEHOLDER),
    (_REPO_ROOT_PATH_RE, _PATH_PLACEHOLDER),
    (_USERS_HOME_RE, _PATH_PLACEHOLDER),
    (_LINUX_HOME_RE, _PATH_PLACEHOLDER),
    (_TILDE_HOME_RE, _PATH_PLACEHOLDER),
    (_ETC_RE, _PATH_PLACEHOLDER),
    (_VAR_RE, _PATH_PLACEHOLDER),
    (_APP_RE, _PATH_PLACEHOLDER),
    (_DOT_CLAUDE_PATH_RE, _PATH_PLACEHOLDER),
    (_INTERNAL_RELPATH_RE, _PATH_PLACEHOLDER),
    (_BARE_SKILL_MD_RE, _PATH_PLACEHOLDER),
    (_INTERNAL_CONSTANT_RE, _INTERNAL_CONSTANT_PLACEHOLDER),
    (_BEARER_RE, "Bearer [REDACTED]"),
    (_SECRET_ASSIGN_RE, _redact_assign),
    (_SECRET_IS_QUOTED_RE, _redact_is_quoted),
)


def sanitize_text(text: str) -> str:
    """Replace absolute paths, IP-literal URLs, labeled secret values, and
    any verbatim ``SKILL.md`` content registered against the active session
    with redaction placeholders.

    Idempotent: running twice produces the same output. The skill-content
    scrub uses the logging contextvar (``_logging.current_session``) to
    look up which session is "active" — outside any session context the
    skill scrub is a no-op.
    """
    if not text:
        return text
    # Canary tripwire FIRST — before any redaction rule can mangle the
    # ``CSIP-CANARY-<hex>`` shape. Any hit means the model reproduced
    # injected context verbatim = a definite leak (see canary.py / §16.3).
    # Machine-readable count → audit log; raw output → injection_review sink
    # (two-sink rule). Then redact so the token never reaches the user.
    # Streaming calls this via StreamingSanitizer, whose 1024-char hold
    # window reassembles a 28-char canary before the prefix is emitted, so
    # detection works there too; only a token straddling the moving emit
    # boundary at one feed is missed, and the leaked fragment is meaningless
    # hex (the canary carries no sensitive content). Batch turns sanitize
    # the full text in one pass.
    leaked = find_canaries(text)
    if leaked:
        get_audit_logger().warning(
            "CANARY_LEAK source=sanitize count=%d match_len=%d",
            len(leaked),
            len(leaked[0]),
        )
        record_injection_review(
            event="CANARY_LEAK",
            source="sanitize",
            raw=text,
        )
        text = redact_canaries(text)
    # Strip invisible control chars first — otherwise a zero-width space
    # inserted into a secret token ("sk-A​BCDE...") would split the regex
    # match and defeat the vendor-specific rules below. No legitimate
    # I/O in this app's expected text streams uses these characters.
    text = _INVISIBLE_CONTROL_RE.sub("", text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    text = scrub_skill_text(text)
    return text


# ---------------------------------------------------------------------------
# Exit-side pattern scan
# ---------------------------------------------------------------------------

# Pre-compile ``OUTPUT_PATTERNS`` once. Each entry is ``(name, compiled_regex)``.
_COMPILED_OUTPUT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern)) for name, pattern in OUTPUT_PATTERNS
)


def scan_output_patterns(text: str, *, source: str = "output") -> list[str]:
    """Scan ``text`` against ``OUTPUT_PATTERNS``; log hits, never block.

    Returns the list of matched pattern names (empty when clean). Hits are
    written as ``OUTPUT_PATTERN_HIT`` audit events with the ``source`` tag
    (e.g. ``summary`` / ``stream``) and the pattern names — never the raw
    text, so this log can't itself become a leak channel.

    Callers should invoke this **after** ``sanitize_text`` so the patterns
    don't false-positive on already-redacted content.
    """
    if not text:
        return []
    matched = [name for name, regex in _COMPILED_OUTPUT_PATTERNS if regex.search(text)]
    if matched:
        get_audit_logger().warning(
            "OUTPUT_PATTERN_HIT source=%s patterns=%s text_len=%d",
            source,
            matched,
            len(text),
        )
    return matched
