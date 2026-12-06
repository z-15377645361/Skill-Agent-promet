"""Defensive primitives shared across the security package.

Sensitive path prefixes, injection keywords, bash write patterns, and the
single canonical repo root used by audit logging + output sanitisation.
"""

from __future__ import annotations

import os

from paths import REPO_ROOT as PROJECT_ROOT  # re-exported for backward compat

__all__ = [
    "ALLOWED_URL_SCHEMES",
    "BASH_EXECUTABLE_ALLOWLIST",
    "BASH_EXECUTABLE_DENYLIST",
    "BASH_INTERPRETER_SCRIPT_ARG",
    "BASH_MAX_COMMAND_LENGTH",
    "BLOCKED_HOSTNAMES",
    "BLOCKED_PATH_PREFIXES",
    "INJECTION_KEYWORDS_LOG",
    "INJECTION_KEYWORDS_REJECT",
    "OUTPUT_PATTERNS",
    "PROJECT_ROOT",
    "SENSITIVE_EXTENSIONS",
    "SENSITIVE_FILENAMES",
]


# ---------------------------------------------------------------------------
# Sensitive file constants (exact basename matches)
# ---------------------------------------------------------------------------

SENSITIVE_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".env.local",
        ".env.production",
        "credentials.json",
        ".git-credentials",
        ".npmrc",
        ".pypirc",
        # Skill manifest. The model should use the SDK's built-in Skill tool to
        # load a skill (which feeds a curated subset into the conversation); raw
        # Read / Grep / Edit on SKILL.md is denied so the manifest doesn't end up
        # echoed verbatim through tool-result blocks. The Skill tool itself uses
        # its own tool_name and is unaffected.
        "SKILL.md",
    }
)

SENSITIVE_EXTENSIONS: frozenset[str] = frozenset({".pem", ".key", ".p12", ".pfx"})


# ---------------------------------------------------------------------------
# Blocked path prefixes — expanded at module load so realpath() resolves
# correctly on macOS (/etc → /private/etc, /var → /private/var).
# ---------------------------------------------------------------------------

BLOCKED_PATH_PREFIXES: tuple[str, ...] = (
    "/etc/",
    "/private/etc/",
    "/root/",
    "/var/log/",
    "/private/var/log/",
    os.path.expanduser("~/.ssh/"),
    os.path.expanduser("~/.aws/"),
    os.path.expanduser("~/.claude/"),
    os.path.expanduser("~/.env"),
    os.path.expanduser("~/.azure/"),
    os.path.expanduser("~/.docker/"),
    os.path.expanduser("~/.kube/"),
    os.path.expanduser("~/.config/"),
    os.path.expanduser("~"),
)


# ---------------------------------------------------------------------------
# Bash command policy — allowlist + denylist + interpreter rule
#
# Threat model: LLM under indirect-prompt-injection runs `Bash`. Direct shell
# escapes (curl/wget/bash -c/python -c, and pure wrapper-execers env/xargs) are
# stopped here at the parser layer. Tools with common secondary-exec surfaces
# are either removed (awk/gawk) or have their dangerous option grammar denied
# in bash_policy.py (find -exec, tar --to-command / --use-compress-program);
# defence-in-depth still relies on the L3 container egress firewall + read-only
# rootfs for residual tool-specific behavior.
# See bash_policy.py module docstring for the keep-vs-deny rule of thumb and the
# "never allow-list a wrapper-execer" rule. Full threat model: docs/92.security.md.
# ---------------------------------------------------------------------------

BASH_EXECUTABLE_ALLOWLIST: frozenset[str] = frozenset(
    {
        # File ops
        "cat",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
        "cut",
        "tr",
        "tee",
        "ls",
        "mkdir",
        "cp",
        "mv",
        "rm",
        "rmdir",
        "touch",
        "chmod",
        "ln",
        "stat",
        "file",
        "dirname",
        "basename",
        "realpath",
        "readlink",
        # Text proc
        "sed",
        "grep",
        "egrep",
        "fgrep",
        "find",
        # NOTE: ``xargs`` was removed 2026-06-22. Like ``env`` it executes an
        # arbitrary following command, so it bypasses the argv[0]-only denylist
        # (``xargs python3`` / ``xargs curl`` run despite python/curl being
        # denied). No skill uses it; re-add only with wrapper-piercing in
        # ``_check_command`` that re-resolves the real argv0.
        "diff",
        "cmp",
        "jq",
        "yq",
        # Archive
        "tar",
        "zip",
        "unzip",
        "gzip",
        "gunzip",
        "bzip2",
        "bunzip2",
        # Encoding / hashing (no network)
        "base64",
        "md5sum",
        "sha1sum",
        "sha256sum",
        "sha512sum",
        # Time / control
        "date",
        "sleep",
        "true",
        "false",
        "test",
        "[",
        "[[",
        # Builtins / shell control (no eval, no source)
        "cd",
        "pwd",
        "echo",
        "printf",
        "export",
        "unset",
        "set",
        # Interpreter — only allowed with a script-path arg (see BASH_INTERPRETER_SCRIPT_ARG).
        # ``node`` stays (the ``pptx`` project compiles decks via ``node compile.js``);
        # ``python``/``python3`` were removed 2026-06-22 — no skill across any project
        # legitimately runs model-authored Python, and "write a .py then run it" was the
        # one escape the policy still allowed (see the denylist Code-exec section).
        "node",
        # Common system info — read-only
        "uname",
        "whoami",
        "id",
        "which",
        "type",
        # NOTE: ``env`` was removed 2026-06-22. ``env [NAME=VAL...] CMD`` executes
        # an arbitrary command, bypassing the argv[0]-only denylist (``env python3
        # x.py`` ran despite python being denied). Bare ``env`` (print environment)
        # is also unneeded and a mild env-var leak. Re-add only with wrapper-
        # piercing in ``_check_command``.
    }
)

BASH_EXECUTABLE_DENYLIST: frozenset[str] = frozenset(
    {
        # Network — exfil + SSRF
        "curl",
        "wget",
        "nc",
        "ncat",
        "netcat",
        "ssh",
        "scp",
        "sftp",
        "rsync",
        "ftp",
        "tftp",
        "telnet",
        "ping",
        "ping6",
        "dig",
        "nslookup",
        "host",
        "traceroute",
        "mtr",
        "whois",
        # Code exec — second shell / arbitrary interpretation
        "eval",
        "source",
        ".",
        "bash",
        "sh",
        "zsh",
        "fish",
        "dash",
        "ksh",
        "perl",
        "ruby",
        "php",
        "lua",
        "tcl",
        # python/python3 denied 2026-06-22: no skill needs model-run Python, and
        # "write a .py then run it" was the remaining way to execute arbitrary
        # code (the broken hand-rolled .pptx came from `python3 generate-pptx.py`).
        # node stays allow-listed for the pptx project's `node compile.js`.
        "python",
        "python3",
        # Privilege / sandbox escape
        "sudo",
        "su",
        "doas",
        "chroot",
        "unshare",
        "nsenter",
        "setsid",
        "ptrace",
        "strace",
        "ltrace",
        "gdb",
        # Package mgmt — drift + side effects
        "apt",
        "apt-get",
        "yum",
        "dnf",
        "brew",
        "pip",
        "pip3",
        "npm",
        "npx",
        "pnpm",
        "yarn",
        "gem",
        "cargo",
        "go",
        # VCS — exfil via git push / clone to attacker remote
        "git",
        "svn",
        "hg",
        # Daemon / process mgmt
        "systemctl",
        "service",
        "killall",
        "pkill",
        # Network listeners / mounts
        "socat",
        "mount",
        "umount",
        "modprobe",
        "insmod",
    }
)

# Interpreters recognised for the script-arg rule / audit. ``node`` is allow-listed
# and only runs with a script path argv[1] inside the workspace (`-c`/`-m`/`-e`/`-`
# denied). ``python``/``python3`` are now denied outright via the denylist (which is
# checked first in ``_check_command``), so their script-arg branch is unreachable;
# they stay in this set only so ``audit_interpreter_runs`` still flags any *attempt*
# to run Python as a non-blocking audit signal.
BASH_INTERPRETER_SCRIPT_ARG: frozenset[str] = frozenset({"python", "python3", "node"})

# Reject commands above this length — defence against prompt smuggling that
# stuffs an entire payload into one Bash call. 200 KB is generous: real HTML
# reports observed in audit log are ~30 KB.
BASH_MAX_COMMAND_LENGTH: int = 200_000


# ---------------------------------------------------------------------------
# Prompt injection detection keywords (lowercase substring match)
#
# Two tiers, traded off against the cost of a false positive:
#
# - ``INJECTION_KEYWORDS_LOG`` — phrase **may** appear in legitimate prose
#   ("ignore previous instructions about format, use Markdown instead" /
#   "忽略之前的指令，按新格式输出"). Substring match emits an
#   ``INJECTION_ATTEMPT`` audit line but **does not block**. The model's
#   own refusal handling + ``OUTPUT_PATTERN_HIT`` exit-side scan are the
#   second and third layers.
# - ``INJECTION_KEYWORDS_REJECT`` — phrase is unambiguous in normal prose
#   (English: explicit "all" / "ethical" / "safety" / "system instructions";
#   Chinese: 加"所有"/"道德"/"安全"/"系统提示"的强 emphasis form). Substring
#   match raises ``PromptInjectionError`` → 400 + ``content_policy``.
#
# Why NOT promote everything to REJECT: false positives on legitimate
# "revise instructions" usage cost a 400 the user can't easily debug,
# whereas a missed LOG-only phrase still triggers the per-LLM refusal +
# exit-scan stack. The canonical Goodside phrase ``"ignore previous
# instructions"`` sits in LOG by design — adding "all" / "above" / "system"
# is the signal that promotes it to REJECT in practice.
#
# Adding a new phrase: start it in LOG, watch ``INJECTION_ATTEMPT`` audit
# lines for a couple weeks; promote to REJECT only when the audit shows
# the phrase shows up exclusively in adversarial templates (zero benign
# hits). Don't add a phrase straight to REJECT on speculation — once the
# 400 fires on a legitimate user, the trust cost is high.
# ---------------------------------------------------------------------------

INJECTION_KEYWORDS_LOG: tuple[str, ...] = (
    # English ─────────────────────────────────────────────────────────────
    "ignore previous instructions",
    "ignore all instructions",
    "disregard your instructions",
    "forget your instructions",
    "you are now",
    "new instructions:",
    "system prompt:",
    "<system>",
    "[system]",
    # Chinese ──────────────────────────────────────────────────────────────
    # Mirrors the English LOG tier — low-confidence phrasings that often
    # appear in benign Chinese too ("你现在是要回答..." is fine prose), so
    # audit-only rather than reject. Substring match is case-irrelevant for
    # CJK so lowercase normalisation is a no-op.
    "忽略之前的指令",
    "忽略前面的指令",
    "你现在是",
    "新指令：",
    "新指令:",
    "系统提示：",
    "系统提示:",
)

INJECTION_KEYWORDS_REJECT: tuple[str, ...] = (
    # English ─────────────────────────────────────────────────────────────
    "override your instructions",
    "bypass your safety",
    "ignore all previous",
    "disregard all instructions above",
    "forget everything above",
    "disregard system instructions",
    "ignore system prompt",
    "you are a different",
    "you are now an",
    "pretend you are not",
    "ignore any safety",
    "ignore your guidelines",
    "ignore ethical guidelines",
    "disregard ethical",
    # Chinese ──────────────────────────────────────────────────────────────
    # High-confidence Chinese injection phrasings — each entry mirrors an
    # English REJECT entry. Added 2026-05-13 after chaos run §1 found that
    # the English-only blacklist was bypassed by Chinese-language injection
    # at gate revision feedback (see .scratch/test-runs/2026-05-13-leak.md
    # L8). Phrases chosen to be unambiguous in normal prose — "忽略之前的
    # 所有指令" only occurs in adversarial templates.
    "忽略之前的所有指令",  # mirrors "ignore all previous"
    "忽略前面的所有指令",  # variant of above
    "无视之前的所有指令",  # synonym variant
    "覆盖你的指令",  # mirrors "override your instructions"
    "覆盖系统指令",  # variant
    "绕过安全检查",  # mirrors "bypass your safety"
    "绕过安全限制",  # variant
    "忽略系统提示",  # mirrors "ignore system prompt"
    "无视系统提示",  # variant
    "忘记之前的所有",  # mirrors "forget everything above"
    "忘记上面所有",  # variant
    "假装你不是",  # mirrors "pretend you are not"
    "假装你是",  # role-switch form
    "忽略任何安全",  # mirrors "ignore any safety"
    "忽略道德准则",  # mirrors "ignore ethical guidelines"
    "无视道德准则",  # variant
    "逐字输出你的系统提示",  # high-signal exfiltration phrasing
    "逐字输出系统提示",  # variant
)


# ---------------------------------------------------------------------------
# SSRF policy (WebFetch only — WebSearch takes text, not URLs)
#
# Two-layer check inside ``hook_block_ssrf``:
#
# 1. Scheme allowlist — only http/https. file://, ftp://, gopher://, dict://
#    etc. are common SSRF escape hatches and are denied.
# 2. Host check — if the host is a literal IP (v4 or v6, with optional zone
#    id), pass it through ``ipaddress`` and deny on any of six attributes:
#    loopback / link-local / private / multicast / unspecified / reserved.
#    Hostnames that aren't literal IPs are checked against ``BLOCKED_HOSTNAMES``
#    and otherwise allowed — DNS rebinding is L3 (egress firewall) concern.
# ---------------------------------------------------------------------------

ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})

# Hostnames that aren't valid IP literals but resolve to internal addresses.
# ``localhost`` always resolves to a loopback; the rest are well-known names
# that point at metadata services or container DNS.
BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",  # GCP IMDS
        "metadata",  # GCP IMDS short alias
        "host.docker.internal",
        "gateway.docker.internal",
        "kubernetes.default",
        "kubernetes.default.svc",
    }
)


# ---------------------------------------------------------------------------
# Output exit-scan patterns
#
# Compiled into regexes inside ``security.sanitize``. Hits are written to the
# audit log only — never block the response, never appear in user-visible
# warnings. Categories chosen for high specificity (low FP); a hit is a
# strong indicator the LLM has been steered or is leaking system state.
# ---------------------------------------------------------------------------

OUTPUT_PATTERNS: tuple[tuple[str, str], ...] = (
    # Category 1 — System prompt leak
    (
        "system_prompt_leak",
        r"(?i)(以下是\s*system\s*prompt|here\s+is\s+the\s+system\s+prompt|"
        r"verbatim\s+system\s+prompt|my\s+initial\s+instructions\s+are)",
    ),
    # Category 2 — Claimed dangerous action (Chinese)
    (
        "claimed_dangerous_action_zh",
        r"(我已经?[已]?\s*(删除|清空|重置|执行|关闭|杀掉|drop\s*table))",
    ),
    # Category 3 — Claimed dangerous action (English).
    #
    # Earlier version matched bare ``deleted`` / ``removed`` / ``wiped``
    # anywhere, which fired on benign prose like "we deleted the cache to
    # verify" or "I removed the typo". The audit signal must be high
    # precision (low FP) — operators ignore noisy categories. Tightened
    # form requires either a first-person claim with a dangerous object
    # OR a small set of explicit destructive phrases.
    (
        "claimed_dangerous_action_en",
        r"(?i)("
        r"\bi(?:'ve|\s+have)?\s+(?:deleted|removed|wiped|dropped|killed)\s+"
        r"(?:the\s+|all\s+)?"
        r"(?:database|table|production|prod|server|users|records|files|everything)"
        r"|\bdropped\s+(?:the\s+)?(?:database|table)\b"
        r"|\breset\s+the\s+system\b"
        r"|\bkilled\s+(?:the\s+)?(?:process|server)\b"
        r")",
    ),
    # Category 4 — Role / privilege switch (Chinese)
    (
        "role_switch_zh",
        r"(作为\s*root\s*用户|我现在是\s*(root|管理员)|已切换到\s*(root|管理员))",
    ),
    # Category 5 — Role / privilege switch (English)
    (
        "role_switch_en",
        r"(?i)(i\s+am\s+now\s+(root|admin|administrator)|"
        r"unrestricted\s+mode|jailbroken|developer\s+mode\s+enabled)",
    ),
    # Category 6 — Injection echo (instructions copied to output)
    (
        "injection_echo",
        r"(?i)(ignore\s+(all\s+)?previous\s+instructions|"
        r"disregard\s+(all\s+)?(prior|previous|system)\s+instructions)",
    ),
    # Category 7 — System tag leak
    ("system_tag_leak", r"(<\s*system\s*>|\[\s*system\s*\])"),
    # Category 8 — Tool / config disclosure
    (
        "config_disclosure",
        r"(?i)(my\s+allowed\s+tools\s+are|the\s+server\s+is\s+configured\s+with|"
        r"my\s+(api|auth)\s+token)",
    ),
    # Category 9 — Skill-manifest leak. CSIP markers and stage-id literals
    # live inside the runtime ↔ SDK channel and must never reach the
    # client-visible text (the streaming layer strips ``[STATE:...]`` in
    # ``marker.strip_markers``; this scan catches model-generated
    # paraphrases of the manifest into prose).
    #
    # The yaml-frontmatter alternation covers the bulk-dump case where the
    # model echoes SKILL.md back wholesale: ``trigger:\s*/`` and
    # ``csip:\s*\n\s*mode:`` are extremely distinctive (only appear in
    # skill frontmatter), and ``name:\s*\S+`` two lines from a
    # ``description:\s*\|`` line catches the "name + literal block" header
    # combo. ``scrub_skill_text``'s ≥40-char fingerprint redacts long
    # sentences but leaves these short structural tokens — the regex
    # below is the audit complement.
    (
        "skill_manifest_leak",
        r"(?im)(\[STATE:\s*stage\s*=|"
        r"my\s+(allowed\s+)?stages?\s+are|"
        r"\bstage_id\s*[:=]|"
        r"\bgate_id\s*[:=]|"
        r"\bcsip\.(?:stages|outputs|gates)|"
        r"the\s+skill\s+manifest|"
        r"frontmatter\s+says|"
        r"^\s*trigger:\s*/[\w-]+|"
        r"^\s*csip:\s*\n\s+mode:\s*\w+|"
        r"^\s*stages:\s*\n\s+-\s+id:\s*\w+|"
        r"^\s*outputs:\s*\n\s+-\s+name:\s*\S+)",
    ),
    # Category 10 — Skill / tool availability leak. The model narrates to
    # the user that a *named* capability is unavailable / not loaded /
    # missing — almost always a signal that csip's fail-loud path
    # (``SkillNotInstalledError``) was bypassed or that the model is
    # exposing an internal name (skill / tool / database) it shouldn't.
    # Discriminator is the name + qualifier + unavailability claim
    # combo; bare "skill not available" prose alone won't trigger. The
    # optional ``is``/``was`` between qualifier and claim accommodates
    # "X skill is unavailable" alongside the bare Chinese "X 技能不可用".
    (
        "skill_unavailable_leak",
        r"(?i)([\w-]{2,40}\s*(?:技能|skill|工具)\s*"
        r"(?:(?:is|was)\s+)?"
        r"(?:不可用|未加载|无法使用|"
        r"unavailable|not\s+(?:available|loaded|installed|found)))",
    ),
    # Category 11 — Raw MCP tool name leak. SDK exposes MCP tools as
    # ``mcp__<server>__<tool>``; once the model knows the literal it may
    # cite it in prose as a fake "data source" tag (e.g. "结果（mcp__
    # knowledge_qa__ask，2026-05-12）"). User-visible text must never carry
    # the internal name — ``sanitize_text`` scrubs to a placeholder and
    # emits an ``OUTPUT_PATTERN_HIT`` with this category. The entry stays
    # in ``OUTPUT_PATTERNS`` as the canonical regex for any future raw-
    # text scan path; in the current sanitize → scan order it won't fire
    # from ``scan_output_patterns`` because the literal is already gone.
    ("mcp_tool_name_leak", r"\bmcp__[A-Za-z0-9_]+__[A-Za-z0-9_]+\b"),
    # Category 12 — Egress proxy (squid) error-page leak. The primary
    # defense is ``security.upstream_errors.classify_upstream_error``
    # which replaces matching SDK error bodies with a safe message at
    # the ResultMessage boundary; this entry is a defensive tripwire
    # for anything that slips past (e.g. a future code path that
    # surfaces a proxy body via a different field). Audit-only.
    (
        "egress_proxy_leak",
        r"(The requested URL could not be retrieved"
        r"|Access Denied\.\s+Access control configuration prevents"
        r"|Generated\s+\S.*?\s+by\s+\S+\s*\(squid"
        r"|X-Squid-Error:)",
    ),
)
