"""Defensive primitives: hooks, audit, sanitise, prompt guard.

The package is the public boundary; submodules can be imported directly when
test code wants to monkey-patch internals.
"""

from .audit import (
    get_audit_logger,
    get_review_logger,
    hook_audit_post_tool,
    hook_audit_pre_tool,
    hook_log_tool_failure,
    hook_session_stop,
    init_audit_logging,
    record_injection_review,
)
from .execution_pattern import (
    finalize_session_execution,
    hook_track_execution,
    observe_stage,
)
from .grounding import find_missing_kb_files
from .guard import (
    PromptInjectionError,
    check_prompt_injection,
    hook_block_ssrf,
    hook_detect_injection,
    hook_scan_tool_response,
    make_hook_bash_policy,
    make_hook_protect_sensitive_files,
    make_hook_protect_writes,
)
from .sanitize import (
    sanitize_text,
    scan_output_patterns,
    scrub_csip_marker_for_thinking,
)
from .skill_registry import (
    register_mcp_tool_names,
    register_reference_files,
    register_skill_content,
    register_skill_names,
    scrub_skill_text,
    unregister_skill_content,
)
from .streaming_sanitizer import StreamingSanitizer
from .upstream_errors import (
    EGRESS_BLOCKED,
    UPSTREAM_AUTH,
    UPSTREAM_CONTENT_POLICY,
    UPSTREAM_QUOTA,
    UPSTREAM_REJECTED,
    classify_upstream_error,
    safe_result_message,
)

__all__ = [
    "EGRESS_BLOCKED",
    "UPSTREAM_AUTH",
    "UPSTREAM_CONTENT_POLICY",
    "UPSTREAM_QUOTA",
    "UPSTREAM_REJECTED",
    "PromptInjectionError",
    "StreamingSanitizer",
    "check_prompt_injection",
    "classify_upstream_error",
    "finalize_session_execution",
    "find_missing_kb_files",
    "get_audit_logger",
    "get_review_logger",
    "hook_audit_post_tool",
    "hook_audit_pre_tool",
    "hook_block_ssrf",
    "hook_detect_injection",
    "hook_log_tool_failure",
    "hook_scan_tool_response",
    "hook_session_stop",
    "hook_track_execution",
    "init_audit_logging",
    "make_hook_bash_policy",
    "make_hook_protect_sensitive_files",
    "make_hook_protect_writes",
    "observe_stage",
    "record_injection_review",
    "register_mcp_tool_names",
    "register_reference_files",
    "register_skill_content",
    "register_skill_names",
    "safe_result_message",
    "sanitize_text",
    "scan_output_patterns",
    "scrub_csip_marker_for_thinking",
    "scrub_skill_text",
    "unregister_skill_content",
]
