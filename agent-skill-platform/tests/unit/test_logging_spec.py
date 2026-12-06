"""Mechanically pin the platform logging spec (docs/93.logging.md §2/§7).

Pre-commit runs the full test suite, so any future change that lands a
naked logger call, or that reaches around the ``_logging`` adapter via
``logging.getLogger``, surfaces here as a red test — not as drift that
quietly seeps into ``agent.log`` until someone audits it.

Two rules are locked:

1. **Every ``logger.<level>(...)`` first-argument string starts with a
   ``[event-name]`` tag.** Without the tag, ``grep '\\[my-event\\]'``
   can't sweep all lines of one logical event, which is the whole
   point of spec §2. F-strings count: ``f"[tag] {x}"`` is fine.
2. **``logging.getLogger(...)`` is forbidden outside the allowlist.**
   The platform-wide logger MUST go through ``_logging.get_logger`` so
   the ``[sid=... req=...]`` adapter prefix lands on every line. Two
   files legitimately bypass: ``_logging.py`` itself (it IS the
   adapter) and ``security/audit.py`` (audit logs are a deliberately
   separate handler tree writing to ``agent_audit.log``).

Failure messages list every offending ``file:line`` plus a one-line
"how to fix" so the test result is itself the patch instruction.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"

# Method names treated as logger level emitters. Restricting via the method
# name (rather than the receiver's identifier) lets us catch any local logger
# variable — ``logger`` / ``log`` / ``sdk_logger`` / future names — without
# maintaining a separate variable allowlist that drifts out of sync.
_LEVEL_METHODS = frozenset({
    "info", "warning", "error", "debug", "exception", "critical",
})

# Files allowed to call ``logging.getLogger`` directly. Both are inline-
# documented at their call sites — see the module docstrings.
_GETLOGGER_ALLOWLIST = frozenset({
    "src/_logging.py",
    "src/security/audit.py",
})

# Receivers whose ``.info/.warning/...`` calls write to the SEPARATE audit
# log sink, which has its own naming convention (UPPER_SNAKE event tokens
# like ``INJECTION_REJECTED`` / ``STAGE_EXECUTION_PATTERN`` documented in
# docs/92.security.md §3.6). docs/93.logging.md only governs ``agent.log``.
#
# Detection is by receiver shape rather than file path: any file that holds
# the audit logger in a local var named ``_audit`` or calls
# ``get_audit_logger().<level>(...)`` is auto-exempt — no per-file allowlist
# to maintain when a future module starts emitting audit events.
_AUDIT_RECEIVER_NAMES = frozenset({"_audit"})
_AUDIT_FACTORY_NAMES = frozenset({"get_audit_logger"})


def _is_audit_receiver(node: ast.expr) -> bool:
    """True when ``<receiver>.info(...)`` is targeting the audit sink."""
    # Form 1: bare name like ``_audit.info(...)``
    if isinstance(node, ast.Name) and node.id in _AUDIT_RECEIVER_NAMES:
        return True
    # Form 2: factory call chain like ``get_audit_logger().info(...)``
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id in _AUDIT_FACTORY_NAMES
    return bool(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _AUDIT_FACTORY_NAMES)


def _iter_py_files() -> Iterator[Path]:
    """All non-cache .py files under src/."""
    for p in _SRC.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        yield p


def _rel(path: Path) -> str:
    return str(path.relative_to(_SRC.parent))


def _first_arg_starts_with_bracket(arg: ast.expr) -> bool | None:
    """Whether a call's first argument's literal-string portion starts with
    ``[``. Returns ``None`` when the argument is dynamic (e.g. a variable
    reference) — those are allowed (rare in practice; the convention still
    holds, but a static check can't prove it)."""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value.startswith("[")
    if isinstance(arg, ast.JoinedStr) and arg.values:
        head = arg.values[0]
        if isinstance(head, ast.Constant) and isinstance(head.value, str):
            return head.value.startswith("[")
    return None


def _literal_preview(arg: ast.expr) -> str:
    """Best-effort first-60-chars preview of an arg's literal portion, for
    error messages. Used only when the rule has already failed."""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value[:60]
    if isinstance(arg, ast.JoinedStr) and arg.values:
        head = arg.values[0]
        if isinstance(head, ast.Constant) and isinstance(head.value, str):
            return head.value[:60] + " …"
    return "<dynamic>"


def test_logger_calls_carry_event_tag() -> None:
    """Spec §2: every ``logger.<level>(...)`` starts with ``[event-name]``."""
    violations: list[str] = []
    for path in _iter_py_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            # If the source doesn't parse, other tests will surface that;
            # logging-spec compliance isn't meaningful on broken code.
            continue
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _LEVEL_METHODS
                and node.args
            ):
                continue
            if _is_audit_receiver(node.func.value):
                continue  # audit sink uses its own UPPER_SNAKE convention
            verdict = _first_arg_starts_with_bracket(node.args[0])
            if verdict is False:
                violations.append(
                    f"  {_rel(path)}:{node.lineno}: "
                    f"{node.func.attr}({_literal_preview(node.args[0])!r}, …)"
                )

    assert not violations, (
        "Naked logger.* calls without a [event-name] tag "
        "(docs/93.logging.md §2):\n\n"
        + "\n".join(violations)
        + "\n\nFix: prefix the message string with [kebab-case-event-name],\n"
        "e.g. logger.info('[my-event] field=%s', value). One grep on the\n"
        "tag must retrieve every line of the logical event."
    )


def test_logging_getLogger_only_in_allowlist() -> None:
    """Spec §7: ``logging.getLogger(...)`` bypasses the adapter prefix.

    Allowed only in the adapter implementation (``_logging.py``) and the
    deliberately-separate audit sink (``security/audit.py``).
    """
    violations: list[str] = []
    for path in _iter_py_files():
        rel = _rel(path)
        if rel in _GETLOGGER_ALLOWLIST:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "getLogger"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "logging"
            ):
                continue
            violations.append(f"  {rel}:{node.lineno}: logging.getLogger(...)")

    assert not violations, (
        "logging.getLogger() outside the audit allowlist "
        "(docs/93.logging.md §7):\n\n"
        + "\n".join(violations)
        + "\n\nFix: use `from _logging import get_logger; "
        "logger = get_logger(__name__)`.\n"
        "The adapter auto-injects the [sid=... req=...] prefix that every\n"
        "production grep recipe depends on. If a brand-new sink legitimately\n"
        "needs a separate handler tree (like security/audit.py), add it to\n"
        "_GETLOGGER_ALLOWLIST in this file with the rationale inline."
    )
