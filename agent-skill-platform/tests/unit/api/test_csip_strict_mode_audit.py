"""Pin the P1.2 strict-mode invariant: production runtime can only reach
SKILL.md frontmatter through ``_load_skill`` (which runs YAML + pydantic
validation and raises on failure). The lenient helpers exist for tests.

Why the guard:

``api.csip`` re-exports three lenient helpers that parse / validate frontmatter
*without* the hard-gate semantics:

- ``validate_skill_frontmatter`` — returns ``None`` on YAML / schema fail
  instead of raising.
- ``parse_skill_stages`` — pulls stages from an already-parsed dict; no
  schema validation, returns ``[]`` on missing keys.
- ``parse_skill_outputs`` — same shape as ``parse_skill_stages`` for
  outputs.

These are correct for test fixtures (one test wants to assert a frontmatter
returns ``None`` for malformed input, not crash). But if any *runtime*
module under ``src/`` imports them, it likely just bypassed the strict
gate that ``_load_skill`` exists to enforce — a session would silently
degrade to unstructured instead of failing loud at start.

The audit walks every ``.py`` under ``src/`` (excluding the CSIP owner modules)
and asserts none of them import the three lenient names. A new entry point must go through ``_load_skill``
(or ``build_skill_prompt`` / ``load_catalog``, both of which already do).
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_SRC = _REPO_ROOT / "src"
_CSIP_OWNER_FILES = frozenset({
    _SRC / "api" / "csip.py",
    _SRC / "api" / "csip_frontmatter.py",
})

_BYPASS_NAMES = frozenset({
    "validate_skill_frontmatter",
    "parse_skill_stages",
    "parse_skill_outputs",
})


def _csip_imports(tree: ast.AST) -> list[tuple[int, str]]:
    """Return ``(lineno, name)`` for every ``from <...>.csip import <name>``
    where ``<name>`` is one of the lenient helpers.

    Matches both relative (``from ..csip import``, ``from .csip import``)
    and absolute (``from api.csip import``) forms because both appear in
    the codebase.
    """
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        mod = (node.module or "")
        if not (mod == "csip" or mod.endswith(".csip") or mod.endswith(".csip_frontmatter")):
            continue
        for alias in node.names:
            if alias.name in _BYPASS_NAMES:
                hits.append((node.lineno, alias.name))
    return hits


def test_no_runtime_module_imports_lenient_frontmatter_helpers() -> None:
    offenders: list[str] = []
    saw_any_file = False
    for py in sorted(_SRC.rglob("*.py")):
        if py in _CSIP_OWNER_FILES:
            continue
        if "__pycache__" in py.parts:
            continue
        saw_any_file = True
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for lineno, name in _csip_imports(tree):
            rel = py.relative_to(_REPO_ROOT)
            offenders.append(f"{rel}:{lineno}  imports `{name}`")
    assert saw_any_file, (
        f"Walked zero .py under {_SRC.relative_to(_REPO_ROOT)} — did the "
        "source tree move? Update _SRC or rename this test."
    )
    if offenders:
        raise AssertionError(
            f"Found {len(offenders)} runtime import(s) of a lenient frontmatter "
            f"helper. These functions return ``None`` / ``[]`` on invalid input "
            f"instead of raising; the strict gate at session start "
            f"(_load_skill → _parse_frontmatter_strict + SkillFrontmatter.model_validate) "
            f"is the only path that produces a loud failure. A runtime caller "
            f"of these helpers silently degrades the session.\n"
            f"Either:\n"
            f"  (a) Route the call through ``_load_skill`` / ``build_skill_prompt`` / "
            f"``load_catalog`` so the strict gate fires, OR\n"
            f"  (b) If the new path genuinely needs to read frontmatter without "
            f"validating, add it to the audit allow-list **with a written "
            f"justification in the PR description** — the burden of proof is "
            f"on the caller.\n"
            f"Offenders:\n  "
            + "\n  ".join(offenders)
        )
