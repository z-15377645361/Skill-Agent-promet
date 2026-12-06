"""P2.2 #1: every async ``hook_*`` in ``src/security/`` is wrapped with the
fail-closed / fail-soft decorator.

Why: hooks decide whether tool calls run. A bug inside an undecorated
hook (KeyError on unexpected input shape, regex catastrophic backtrack,
etc.) used to surface as "no decision" → SDK runs the tool anyway —
fail-open by accident. The :func:`_safe_blocking` / :func:`_safe_observation`
wrappers (see ``src/security/guard.py``) convert any unhandled exception
into a deterministic deny (for blocking hooks) or a soft audit-only
return (for observation hooks). Forgetting them on a new hook is the
exact pattern this test catches at CI time.

Scope: walks ``src/security/*.py``, matches every ``async def hook_<name>``
(top-level OR nested inside a factory like ``make_hook_*``). Each must
carry one of the two decorators by name. The check is purely structural
(decorator name match); semantic correctness of the wrapper body lives
in ``test_security_guard.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_SECURITY = _REPO_ROOT / "src" / "security"

_ALLOWED_WRAPPERS = ("_safe_blocking", "_safe_observation")


def _decorator_names(func: ast.AsyncFunctionDef) -> list[str]:
    """Pull the leftmost name from each decorator expression.

    Handles ``@bare``, ``@deco(arg)``, ``@module.deco``, ``@module.deco(arg)``.
    """
    names: list[str] = []
    for d in func.decorator_list:
        node = d.func if isinstance(d, ast.Call) else d
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
    return names


def _hook_funcs(tree: ast.AST) -> list[ast.AsyncFunctionDef]:
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name.startswith("hook_")
    ]


def test_all_security_hooks_use_safe_wrapper() -> None:
    offenders: list[str] = []
    saw_any = False
    for py in sorted(_SECURITY.rglob("*.py")):
        if py.name.startswith("_") and py.name != "__init__.py":
            # ``_logging.py``-style private helpers in this dir, if any —
            # not hooks.
            pass
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for fn in _hook_funcs(tree):
            saw_any = True
            decos = _decorator_names(fn)
            if any(name in _ALLOWED_WRAPPERS for name in decos):
                continue
            rel_str = str(py.relative_to(_REPO_ROOT))
            offenders.append(
                f"{rel_str}:{fn.lineno}  async def {fn.name}  "
                f"(decorators: {decos or '<none>'})"
            )
    assert saw_any, (
        f"No async hook_* function found under {_SECURITY.relative_to(_REPO_ROOT)} — "
        "did the security tree move? Update _SECURITY or rename this test."
    )
    if offenders:
        raise AssertionError(
            f"Found {len(offenders)} async hook(s) without the fail-closed/fail-soft "
            f"wrapper. Without @_safe_blocking or @_safe_observation, an unhandled "
            f"exception inside the hook lets the SDK run the tool anyway "
            f"(fail-open by accident). Decorate each with the appropriate wrapper:\n  "
            + "\n  ".join(offenders)
        )
