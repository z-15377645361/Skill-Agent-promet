"""Bash command policy: parse → check executable allowlist → check write paths.

Replaces the old ``BASH_WRITE_BLOCK_PATTERNS`` regex blocklist with a structural
parser. The previous approach was bypassable by trivial syntax tweaks; this
module walks a real bash AST (via ``bashlex``) and applies:

1. **Executable allowlist** — first word of every command (including those
   inside ``$(...)`` / `` `...` `` / pipelines / && || ;) must be in
   ``BASH_EXECUTABLE_ALLOWLIST``. Anything in ``BASH_EXECUTABLE_DENYLIST``
   is rejected with a specific reason; anything outside both lists is rejected
   as 'unknown executable'.

2. **Interpreter script-arg rule** — ``node`` (the only allow-listed
   interpreter) must be invoked with a script-path arg (no ``-c``/``-m``/``-e``/
   ``-`` stdin form). ``python``/``python3`` are denied outright via the
   denylist (2026-06-22) — no skill runs model-authored Python.

3. **Redirect target containment** — every redirect destination (``>``, ``>>``,
   ``&>``, ``2>``, plus the clobber/read-write/fd-write forms ``>|`` / ``<>`` /
   ``>& <path>``) and input redirect source (``<`` / ``<& <path>``) must
   resolve under the workspace root. Redirects hung on
   *compound* nodes (``( … )>f`` / ``{ … }>f`` / ``for…done >f`` / ``if…fi >f``)
   are walked separately because bashlex attaches them to the compound node,
   not a command node. Positional args of write-capable utilities (``tee``,
   ``cp``/``mv`` destinations) must also resolve under the workspace.

4. **Read-side path containment + sensitive-file guard** — every positional
   path arg of a read-capable command must resolve inside the workspace
   (unconditional realpath, so a bare-name symlink pointing out is caught), and
   must not name a sensitive file (``SKILL.md`` / ``.env`` / ``*.pem`` …). This
   makes Bash asset-dimensioned: it can't ``cat`` what Read/Write/Edit refuse.

The argv[0] check is only the first layer. A small set of allowed tools have
secondary execution or embedded path options, so this module also denies
high-risk option grammar for ``find`` / ``tar`` and parses file-producing
destination options for ``cp`` / ``mv`` / ``tar``. ``awk`` / ``gawk`` are not
allow-listed because their program language has too many execution/read escape
forms to validate cheaply.

``node`` remains allow-listed only with the interpreter script-arg rule because
the ``pptx`` project needs ``node compile.js``. Its JS runtime can still spawn or
fetch, so L3 containment (container egress firewall + read-only rootfs) remains
part of the threat model for that intentional exception.

  Contrast: ``env`` / ``xargs`` were REMOVED from the allowlist (2026-06-22)
  because they are *pure* wrapper-execers with **no** legitimate in-workflow use
  — so denying them outright is free and needs no option-parsing. The rule of
  thumb when touching the allowlist: a command whose *only* job is to run
  another command, and that no skill needs, gets denied; a useful tool whose
  exec is incidental stays and is L3-bounded. **Do not add a wrapper-execer
  (``env``/``xargs``/``timeout``/``nice``/``nohup``/``stdbuf``/``watch``/
  ``setsid``…) to the allowlist** — it reopens the denylist bypass for *every*
  denied command (``timeout python3 x`` / ``nice curl …``), which the argv[0]
  check cannot see.
- Heredoc bodies are treated as data, never re-parsed — the consumer command's
  argv[0] check is what matters.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import bashlex
import bashlex.errors

from .constants import (
    BASH_EXECUTABLE_ALLOWLIST,
    BASH_EXECUTABLE_DENYLIST,
    BASH_INTERPRETER_SCRIPT_ARG,
    BASH_MAX_COMMAND_LENGTH,
    SENSITIVE_EXTENSIONS,
    SENSITIVE_FILENAMES,
)

# ---------------------------------------------------------------------------
# Heredoc workaround for bashlex
# ---------------------------------------------------------------------------

# bashlex 0.18 has a bug parsing quoted heredoc markers (``<< 'EOF'``): it
# looks for the literal ``'EOF'`` as the closing line, but bash actually
# closes on the unquoted token ``EOF``. The quotes only suppress body
# expansion, which is irrelevant to our security check (we don't recurse into
# heredoc bodies — they're stdin data, not commands).
_HEREDOC_QUOTED_MARKER_RE = re.compile(r"(<<-?\s*)['\"]([\w-]+)['\"]")


def _normalise_for_parser(command: str) -> str:
    """Strip quotes from heredoc markers so bashlex can find the closer.

    Bash semantics: ``<< 'EOF'`` and ``<< EOF`` close on the same ``EOF`` line.
    The quotes only disable expansion in the body. Stripping them does not
    change which command runs or what redirects exist.
    """
    return _HEREDOC_QUOTED_MARKER_RE.sub(r"\1\2", command)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyViolation:
    """Why a command was denied. ``argv0`` may be None for path violations."""

    reason: str
    argv0: str | None = None
    path: str | None = None


# ---------------------------------------------------------------------------
# AST walking
# ---------------------------------------------------------------------------


def _word_value(node) -> str | None:
    """Extract the literal text of a WordNode, or None if it contains an
    unevaluable substitution (``$(...)`` etc.) we shouldn't trust."""
    if getattr(node, "kind", None) != "word":
        return None
    parts = getattr(node, "parts", None) or []
    if any(
        getattr(p, "kind", None) in ("commandsubstitution", "processsubstitution")
        for p in parts
    ):
        # The word is built from a subshell — caller treats this as untrusted.
        return None
    return getattr(node, "word", None)


def _redirect_target_value(node) -> str | None:
    """Extract a redirect target while preserving fd duplication literals."""
    if node is None:
        return None
    if getattr(node, "kind", None) == "word":
        return _word_value(node)
    if isinstance(node, int):
        return str(node)
    if node == "-":
        return "-"
    return None


def _iter_command_nodes(tree):
    """Depth-first yield every ``command``-kind node in the AST.

    Pipelines, lists (``;`` ``&&`` ``||``), and ``$(...)`` substitutions all
    embed individual command nodes which we want to evaluate uniformly.
    """
    stack = [tree]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        kind = getattr(node, "kind", None)
        if kind == "command":
            yield node
        # Walk the union of attribute names bashlex uses for children.
        for attr in (
            "parts",
            "list",
            "commands",
            "pipe",
            "left",
            "right",
            "command",
            "body",
            "output",
        ):
            child = getattr(node, attr, None)
            if child is None:
                continue
            if isinstance(child, (list, tuple)):
                stack.extend(child)
            else:
                stack.append(child)


def _extract_argv_and_redirects(
    cmd_node,
) -> tuple[list[str | None], list[tuple[str, str | None]]]:
    """Pull (argv, redirects) out of one CommandNode.

    Returns:
        argv: list of literal words; ``None`` placeholders mark args whose
              value is a subshell (we still record their position).
        redirects: list of (op, target_path) where op is ``>``, ``>>``, ``&>``,
                   ``2>``, ``<<``, etc.; target may be ``None`` for untrusted.
    """
    argv: list[str | None] = []
    redirects: list[tuple[str, str | None]] = []
    for part in getattr(cmd_node, "parts", []) or []:
        kind = getattr(part, "kind", None)
        if kind == "word":
            argv.append(_word_value(part))
        elif kind == "redirect":
            op = getattr(part, "type", "?")
            output_word = getattr(part, "output", None)
            target = _redirect_target_value(output_word)
            redirects.append((op, target))
    return argv, redirects


def _iter_compound_redirects(tree):
    """Yield (op, target) for redirects hung on compound nodes.

    bashlex attaches the redirect of ``( … )>f`` / ``{ … }>f`` /
    ``for…done >f`` / ``if…fi >f`` / ``while…done >f`` to the enclosing
    *compound* node's ``.redirects`` list, NOT to any inner ``command`` node —
    so ``_iter_command_nodes`` + ``_extract_argv_and_redirects`` never see them.
    Walk the whole tree and surface those redirects for containment checking.
    """
    stack = [tree]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        for part in getattr(node, "redirects", None) or []:
            if getattr(part, "kind", None) == "redirect":
                op = getattr(part, "type", "?")
                output_word = getattr(part, "output", None)
                target = _redirect_target_value(output_word)
                yield (op, target)
        for attr in (
            "parts",
            "list",
            "commands",
            "pipe",
            "left",
            "right",
            "command",
            "body",
            "output",
            "redirects",
        ):
            child = getattr(node, attr, None)
            if child is None:
                continue
            if isinstance(child, (list, tuple)):
                stack.extend(child)
            else:
                stack.append(child)


# ---------------------------------------------------------------------------
# Path containment
# ---------------------------------------------------------------------------


def is_path_inside_workspace(path: str, workspace: Path) -> bool:
    """Return True iff ``path`` resolves to a location inside ``workspace``.

    Resolution rules (security-critical):
    - ``~`` expansion happens first (an attacker-supplied ``~/.ssh/id_rsa``
      shouldn't be silently treated as relative).
    - Relative paths resolve against ``workspace``.
    - ``realpath`` follows symlinks — a workspace-rooted symlink that points
      out is rejected.
    - The workspace itself is also realpath'd up front so ``/var → /private/var``
      style aliases (macOS) match correctly.
    """
    if not path:
        return False
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        expanded = os.path.join(str(workspace), expanded)
    target_real = os.path.realpath(expanded)
    workspace_real = os.path.realpath(str(workspace))
    try:
        Path(target_real).relative_to(workspace_real)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Per-command checks
# ---------------------------------------------------------------------------

# Write redirect operators whose target is ALWAYS a file path (never an fd
# dup).
#
# Canonical post-normalization operators expected from bashlex are ``>``, ``>>``,
# ``>|``, ``<>``, ``&>``, and ``&>>``. ``>|`` (clobber) and ``<>`` (read-write
# open) are write-capable for our purposes.
#
# Some parser/version/context combinations may still surface fd-prefixed forms
# such as ``1>``, ``2>``, and ``2>>``, so we keep them as compatibility aliases
# to avoid parser-coupled gaps.
# ``>&`` is handled separately below because ``2>&1`` / ``>&2`` are fd dups
# with no path target (benign) and must not be force-denied.
_REDIRECT_OPS_WRITE_CANONICAL = frozenset({">", ">>", "&>", "&>>", ">|", "<>"})
_REDIRECT_OPS_WRITE_COMPAT = frozenset({"1>", "2>", "2>>"})
_REDIRECT_OPS_WRITE = _REDIRECT_OPS_WRITE_CANONICAL | _REDIRECT_OPS_WRITE_COMPAT
_REDIRECT_OPS_READ = frozenset({"<"})
# fd-duplication-or-write op: ``>& word`` writes to a file when ``word`` is a
# path, but ``2>&1`` / ``>&2`` duplicate a descriptor (no path → benign).
_REDIRECT_OP_FD_OR_WRITE = ">&"
_REDIRECT_OP_FD_OR_READ = "<&"
# Utilities that can create or overwrite filesystem content as part of normal
# operation. Keep per-item risk notes here because this set drives security
# policy decisions.
_FILE_PRODUCERS = frozenset(
    {
        "tee",  # Writes stdin to one or more explicit output paths.
        "cp",  # Copies data into destination path(s); may overwrite existing files.
        "mv",  # Moves/renames into destination path; can overwrite through symlinks.
        "ln",  # Creates hard/symbolic links; symlinks can target containment bypasses.
        "tar",  # Writes/extracts archives; some options can execute commands.
        "zip",  # Creates/updates archive files at destination paths.
        "gzip",  # Produces compressed outputs or rewrites originals depending on flags.
        "bzip2",  # Produces compressed outputs or rewrites originals depending on flags.
    }
)

# Commands whose first positional is a pattern, not a path. We skip workspace
# containment on argv[1] for these so ``grep '/etc' file`` doesn't false-deny
# on a literal pattern that happens to look like a path.
_PATTERN_FIRST = frozenset({"grep", "egrep", "fgrep", "sed"})
_FIND_EXEC_OPTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_TARGET_DIRECTORY_OPTIONS = ("--target-directory",)
_TAR_EXEC_LONG_OPTIONS = frozenset(
    {
        "--to-command",
        "--use-compress-program",
        "--rsh-command",
        "--info-script",
        "--new-volume-script",
    }
)
_TAR_PATH_LONG_OPTIONS = frozenset({"--file", "--files-from", "--directory"})
_TAR_EXEC_SHORT_OPTIONS = frozenset({"I"})
_TAR_PATH_SHORT_OPTIONS = frozenset({"f", "T", "C"})


def _check_command(cmd_node, workspace: Path) -> PolicyViolation | None:
    argv, redirects = _extract_argv_and_redirects(cmd_node)
    if not argv:
        return _check_redirects(redirects, None, workspace)

    argv0_raw = argv[0]
    if argv0_raw is None:
        return PolicyViolation(
            reason="第一个词来自子 shell 替换，无法静态校验", argv0=None
        )

    # bash allows path-prefixed invocations (`/usr/bin/cat`); reduce to basename
    # for the lookup but we already deny absolute interpreter paths via the
    # denylist (e.g. `/bin/bash`).
    argv0 = os.path.basename(argv0_raw)

    if argv0 in BASH_EXECUTABLE_DENYLIST:
        return PolicyViolation(
            reason=f"命令 {argv0} 在禁用列表（网络/代码执行/包管理/VCS 等）",
            argv0=argv0,
        )
    if argv0 not in BASH_EXECUTABLE_ALLOWLIST:
        return PolicyViolation(reason=f"命令 {argv0} 不在白名单", argv0=argv0)

    if argv0 == "find":
        violation = _check_find_options(argv)
        if violation:
            return violation

    # Interpreter script-arg rule: argv[1] must be a literal path inside
    # workspace; reject -c / -m / -e / - / no-args invocations.
    if argv0 in BASH_INTERPRETER_SCRIPT_ARG:
        if len(argv) < 2:
            return PolicyViolation(
                reason=f"{argv0} 必须带脚本路径参数（禁止 REPL/stdin 模式）。"
                f"改用：{argv0} <workspace 内的脚本路径> [args...]，"
                f"例如 {argv0} .claude/skills/<skill>/scripts/<file>.js",
                argv0=argv0,
            )
        script_arg = argv[1]
        if script_arg is None:
            return PolicyViolation(
                reason=f"{argv0} 的脚本参数来自子 shell，禁止", argv0=argv0
            )
        if script_arg.startswith("-"):
            return PolicyViolation(
                reason=f"{argv0} 禁止 {script_arg} 选项（仅允许 '解释器 脚本路径' 形式）。"
                f"先把代码 Write 到 workspace 内的脚本文件，再 {argv0} 这个文件；"
                f"否则直接 {argv0} <现有脚本路径> [args...]",
                argv0=argv0,
            )
        if not is_path_inside_workspace(script_arg, workspace):
            return PolicyViolation(
                reason=f"{argv0} 脚本路径不在 workspace 内: {script_arg}。"
                f"workspace 是当前 cwd，目标脚本应当用相对路径如 ./xxx.js 或 .claude/skills/.../xxx.js",
                argv0=argv0,
                path=script_arg,
            )

    # Redirect targets — every write redirect destination must be in workspace.
    violation = _check_redirects(redirects, argv0, workspace)
    if violation:
        return violation

    # File-producer utilities — their destination args must also be in workspace.
    if argv0 in _FILE_PRODUCERS:
        violation = _check_file_producer_paths(argv0, argv, workspace)
        if violation:
            return violation

    # Read-side path args — (a) sensitive-filename guard (asset-dimensioned, so
    # Bash can't read what Read/Write/Edit refuse, e.g. ``cat SKILL.md``), and
    # (b) workspace containment via unconditional realpath (so a bare-name
    # symlink ``cat link`` that resolves outside is caught, matching the write
    # side; ``cat /etc/passwd`` already covered too).
    violation = _check_argv_path_args(argv0, argv, workspace)
    if violation:
        return violation

    return None


def _path_option_violation(
    argv0: str,
    option: str,
    value: str | None,
    workspace: Path,
) -> PolicyViolation | None:
    if value is None:
        return PolicyViolation(
            reason=f"{argv0} 选项 {option} 的路径值来自子 shell，禁止",
            argv0=argv0,
        )
    if not is_path_inside_workspace(value, workspace):
        return PolicyViolation(
            reason=f"{argv0} 选项 {option} 路径不在 workspace: {value}",
            argv0=argv0,
            path=value,
        )
    return None


def _deny_option(argv0: str, option: str) -> PolicyViolation:
    return PolicyViolation(
        reason=f"{argv0} 选项 {option} 可执行外部命令，禁止",
        argv0=argv0,
    )


def _check_long_path_option(
    argv0: str,
    option: str,
    argv: list[str | None],
    index: int,
    workspace: Path,
) -> tuple[PolicyViolation | None, bool]:
    arg = argv[index]
    if arg is None:
        return None, False
    if arg == option:
        value = argv[index + 1] if index + 1 < len(argv) else None
        return _path_option_violation(argv0, option, value, workspace), True
    prefix = option + "="
    if arg.startswith(prefix):
        return _path_option_violation(
            argv0, option, arg[len(prefix) :], workspace
        ), True
    return None, False


def _check_cp_mv_options(
    argv0: str, argv: list[str | None], workspace: Path
) -> PolicyViolation | None:
    for index, arg in enumerate(argv[1:], start=1):
        if arg is None:
            continue
        for option in _TARGET_DIRECTORY_OPTIONS:
            violation, matched = _check_long_path_option(
                argv0, option, argv, index, workspace
            )
            if violation is not None:
                return violation
            if matched:
                break
        if arg == "-t":
            value = argv[index + 1] if index + 1 < len(argv) else None
            violation = _path_option_violation(argv0, "-t", value, workspace)
            if violation is not None:
                return violation
        elif arg.startswith("-t") and len(arg) > 2:
            violation = _path_option_violation(argv0, "-t", arg[2:], workspace)
            if violation is not None:
                return violation
    return None


def _check_find_options(argv: list[str | None]) -> PolicyViolation | None:
    for arg in argv[1:]:
        if arg in _FIND_EXEC_OPTIONS:
            return _deny_option("find", arg)
    return None


def _check_tar_short_options(
    argv: list[str | None],
    index: int,
    workspace: Path,
) -> tuple[PolicyViolation | None, bool]:
    arg = argv[index]
    if arg is None or not arg.startswith("-") or arg.startswith("--") or arg == "-":
        return None, False

    options = arg[1:]
    for offset, option in enumerate(options):
        if option in _TAR_EXEC_SHORT_OPTIONS:
            return _deny_option("tar", f"-{option}"), True
        if option not in _TAR_PATH_SHORT_OPTIONS:
            continue
        rest = options[offset + 1 :]
        value = rest if rest else (argv[index + 1] if index + 1 < len(argv) else None)
        violation = _path_option_violation("tar", f"-{option}", value, workspace)
        return violation, True
    return None, False


def _check_tar_options(
    argv: list[str | None],
    workspace: Path,
) -> PolicyViolation | None:
    for index, arg in enumerate(argv[1:], start=1):
        if arg is None:
            continue
        if arg == "--":
            break
        for option in _TAR_EXEC_LONG_OPTIONS:
            if arg == option or arg.startswith(option + "="):
                return _deny_option("tar", option)
        if arg.startswith("--checkpoint-action=exec="):
            return _deny_option("tar", "--checkpoint-action=exec")
        for option in _TAR_PATH_LONG_OPTIONS:
            violation, matched = _check_long_path_option(
                "tar", option, argv, index, workspace
            )
            if violation is not None:
                return violation
            if matched:
                break
        violation, _matched = _check_tar_short_options(argv, index, workspace)
        if violation is not None:
            return violation
    return None


def _is_sensitive_arg(arg: str) -> bool:
    """True if ``arg`` names a sensitive file the Read/Write/Edit hooks deny.

    Mirrors ``guard._check_sensitive_path`` so the Bash path is asset-
    dimensioned too: ``cat SKILL.md`` / ``cat .env`` must fail just like the
    Read tool. Exact-name / service-account matches are unambiguous. The
    extension match (``.pem``/``.key``/…) is gated on a directory component so
    a bare token like a ``jq '.key'`` filter isn't mistaken for
    ``secrets/x.key``.
    """
    base = os.path.basename(arg)
    if base in SENSITIVE_FILENAMES or base.endswith("-service-account.json"):
        return True
    has_directory_component = "/" in arg or "\\" in arg
    return (
        has_directory_component
        and os.path.splitext(base)[1].lower() in SENSITIVE_EXTENSIONS
    )


def _check_argv_path_args(
    argv0: str,
    argv: list[str | None],
    workspace: Path,
) -> PolicyViolation | None:
    """Validate every positional arg of a read-capable command.

    Unconditional ``is_path_inside_workspace`` (realpath) replaces the old
    "looks like an escape path" pre-filter — a bare relative name still
    resolves inside the workspace (cwd), so legitimate ops don't false-deny,
    but a symlink that resolves *outside* is now caught on the read side too.
    ``grep``/``sed`` argv[1] is skipped because it's a pattern, not a path.
    """
    skip_first = argv0 in _PATTERN_FIRST
    positional_index = -1
    for arg in argv[1:]:
        if arg is None or arg.startswith("-"):
            continue
        positional_index += 1
        if skip_first and positional_index == 0:
            continue
        if _is_sensitive_arg(arg):
            return PolicyViolation(
                reason=f"禁止访问敏感文件: {os.path.basename(arg)}",
                argv0=argv0,
                path=arg,
            )
        if not is_path_inside_workspace(arg, workspace):
            return PolicyViolation(
                reason=f"参数路径在 workspace 之外: {arg}",
                argv0=argv0,
                path=arg,
            )
    return None


def _check_redirects(
    redirects: list[tuple[str, str | None]],
    argv0: str | None,
    workspace: Path,
) -> PolicyViolation | None:
    """Enforce that every redirect path target resolves inside workspace.

    Shared by per-command checks and the compound-node walk (so a redirect
    hung on ``( … )>f`` / ``{ … }>f`` / ``for…done >f`` / ``if…fi >f`` — which
    bashlex attaches to the compound node, not a command node — is validated
    too).
    """
    for op, target in redirects:
        if op == _REDIRECT_OP_FD_OR_READ:
            if target is None:
                return PolicyViolation(
                    reason=f"重定向目标来自子 shell ({op})，禁止",
                    argv0=argv0,
                )
            if target.isdigit() or target == "-":
                continue
            if _is_sensitive_arg(target):
                return PolicyViolation(
                    reason=f"禁止访问敏感文件: {os.path.basename(target)}",
                    argv0=argv0,
                    path=target,
                )
            if not is_path_inside_workspace(target, workspace):
                return PolicyViolation(
                    reason=f"重定向读取目标不在 workspace: {target}",
                    argv0=argv0,
                    path=target,
                )
            continue
        if op == _REDIRECT_OP_FD_OR_WRITE:
            # ``2>&1`` / ``>&2`` → fd duplication, no path target → benign.
            # ``>& path`` → writes to a file, enforce containment.
            if target is None:
                return PolicyViolation(
                    reason=f"重定向目标来自子 shell ({op})，禁止",
                    argv0=argv0,
                )
            if target.isdigit() or target == "-":
                continue
            if target is not None and not is_path_inside_workspace(target, workspace):
                return PolicyViolation(
                    reason=f"重定向写入目标不在 workspace: {target}",
                    argv0=argv0,
                    path=target,
                )
            continue
        if op in _REDIRECT_OPS_READ:
            if target is None:
                return PolicyViolation(
                    reason=f"重定向目标来自子 shell ({op})，禁止",
                    argv0=argv0,
                )
            if _is_sensitive_arg(target):
                return PolicyViolation(
                    reason=f"禁止访问敏感文件: {os.path.basename(target)}",
                    argv0=argv0,
                    path=target,
                )
            if not is_path_inside_workspace(target, workspace):
                return PolicyViolation(
                    reason=f"重定向读取目标不在 workspace: {target}",
                    argv0=argv0,
                    path=target,
                )
            continue
        if op in _REDIRECT_OPS_WRITE:
            if target is None:
                return PolicyViolation(
                    reason=f"重定向目标来自子 shell ({op})，禁止",
                    argv0=argv0,
                )
            if not is_path_inside_workspace(target, workspace):
                return PolicyViolation(
                    reason=f"重定向写入目标不在 workspace: {target}",
                    argv0=argv0,
                    path=target,
                )
    return None


def _check_file_producer_paths(
    argv0: str,
    argv: list[str | None],
    workspace: Path,
) -> PolicyViolation | None:
    """For tee/cp/mv/etc., enforce that destination paths land in workspace.

    Heuristic — kept narrow on purpose, treats anything not understood as
    'must be in workspace'. False positives are safer than false negatives.
    """
    # tee writes to every non-flag positional arg.
    if argv0 == "tee":
        for arg in argv[1:]:
            if arg is None or arg.startswith("-"):
                continue
            if not is_path_inside_workspace(arg, workspace):
                return PolicyViolation(
                    reason=f"tee 写入目标不在 workspace: {arg}",
                    argv0=argv0,
                    path=arg,
                )
        return None

    # cp/mv: last positional is the destination.
    if argv0 in ("cp", "mv"):
        violation = _check_cp_mv_options(argv0, argv, workspace)
        if violation is not None:
            return violation
        positional = [a for a in argv[1:] if a is not None and not a.startswith("-")]
        if positional:
            dest = positional[-1]
            if not is_path_inside_workspace(dest, workspace):
                return PolicyViolation(
                    reason=f"{argv0} 目标不在 workspace: {dest}",
                    argv0=argv0,
                    path=dest,
                )
        return None

    if argv0 == "tar":
        violation = _check_tar_options(argv, workspace)
        if violation is not None:
            return violation

    # ln/tar/zip/gzip/bzip2: any -f / -o option's value, plus any positional
    # path that points outside workspace, is suspicious. Conservative pass.
    for arg in argv[1:]:
        if arg is None:
            continue
        if arg.startswith("-"):
            continue
        # Only flag args that look like paths (contain / or .) — bare names
        # like "archive" are typically inside cwd anyway.
        if ("/" in arg or "." in arg) and not is_path_inside_workspace(arg, workspace):
            return PolicyViolation(
                reason=f"{argv0} 路径参数不在 workspace: {arg}",
                argv0=argv0,
                path=arg,
            )
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def evaluate_bash_command(command: str, workspace: Path) -> PolicyViolation | None:
    """Return None if the command is safe, otherwise a PolicyViolation.

    Conservative on parse failure: any bashlex error → deny. Real malicious
    payloads tend to be malformed for off-the-shelf parsers, so failing
    closed is the right default.
    """
    if not command:
        return PolicyViolation(reason="空命令")
    if len(command) > BASH_MAX_COMMAND_LENGTH:
        return PolicyViolation(
            reason=f"命令长度超过上限 {BASH_MAX_COMMAND_LENGTH}（防止 prompt smuggling）",
        )

    normalised = _normalise_for_parser(command)
    try:
        trees = bashlex.parse(normalised)
    except (bashlex.errors.ParsingError, NotImplementedError, IndexError) as exc:
        # Fail closed. The audit log will surface what was rejected.
        return PolicyViolation(reason=f"无法解析的 bash 语法: {type(exc).__name__}")

    if not trees:
        return PolicyViolation(reason="bashlex 未能产出 AST")

    workspace = Path(workspace)
    for tree in trees:
        for cmd_node in _iter_command_nodes(tree):
            violation = _check_command(cmd_node, workspace)
            if violation is not None:
                return violation
        # Redirects on compound nodes (subshell / group / for / if / while)
        # live outside any command node — check them separately.
        violation = _check_redirects(
            list(_iter_compound_redirects(tree)), None, workspace
        )
        if violation is not None:
            return violation
    return None


def audit_interpreter_runs(command: str) -> list[tuple[str, str | None]]:
    """Return ``(interpreter, script_path)`` for each python/node invocation.

    Audit-only signal for the Bash hook: the policy *allows* an interpreter
    when it carries a workspace-rooted script path (see ``_check_command``),
    but a skill author may want that running-a-script behaviour flagged for
    later review (e.g. "should this step have used an MCP tool instead?").
    This extracts the interpreter calls so the hook can log them **without
    blocking**. Never raises — a command that reached here already parsed in
    ``evaluate_bash_command``; on any re-parse hiccup we return ``[]`` (lose
    the audit line, never break the call).
    """
    if not command:
        return []
    try:
        trees = bashlex.parse(_normalise_for_parser(command))
    except (bashlex.errors.ParsingError, NotImplementedError, IndexError):
        return []
    runs: list[tuple[str, str | None]] = []
    for tree in trees:
        for cmd_node in _iter_command_nodes(tree):
            argv, _ = _extract_argv_and_redirects(cmd_node)
            if not argv or argv[0] is None:
                continue
            if os.path.basename(argv[0]) in BASH_INTERPRETER_SCRIPT_ARG:
                script = argv[1] if len(argv) > 1 and argv[1] is not None else None
                runs.append((os.path.basename(argv[0]), script))
    return runs
