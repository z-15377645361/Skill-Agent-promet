"""Phase-keyed word pools used by streaming heartbeat events.

Server-side rotation centralises UX across multiple frontends and makes
i18n straightforward. Override the built-in pools by setting
``STREAM_LABELS_OVERRIDE_FILE`` to a JSON file with the same shape.
"""

from __future__ import annotations

import json
import os
import random
from typing import Final

KNOWN_PHASES: Final = ("thinking", "tool_use", "text", "finalizing")

_BUILTIN_LABELS: dict[str, dict[str, list[str]]] = {
    "zh": {
        "thinking": [
            "正在沉思",
            "梳理思路",
            "推理中",
            "组织答案",
            "权衡选项",
            "查阅记忆",
        ],
        "tool_use": ["调用工具", "查询知识", "执行操作", "整理资料"],
        "text": ["撰写回复", "组织语言", "润色措辞"],
        "finalizing": ["收尾中", "整理输出", "校验产出"],
    },
    "en": {
        "thinking": [
            "Pondering",
            "Cogitating",
            "Reasoning",
            "Mulling it over",
            "Weighing options",
        ],
        "tool_use": ["Invoking tools", "Querying knowledge", "Running commands"],
        "text": ["Composing", "Drafting", "Phrasing"],
        "finalizing": ["Wrapping up", "Validating outputs"],
    },
}


def _load_labels() -> dict[str, dict[str, list[str]]]:
    override = os.environ.get("STREAM_LABELS_OVERRIDE_FILE", "").strip()
    if not override:
        return _BUILTIN_LABELS
    try:
        with open(override, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return _BUILTIN_LABELS


_LABELS = _load_labels()


def pick_label(*, phase: str, lang: str = "zh") -> str:
    """Return one randomly-selected label for ``phase`` in ``lang``.

    Unknown phase falls back to ``thinking``; unknown lang falls back to
    ``zh``. Never raises — heartbeat must never fail a turn.
    """
    lang_pool = _LABELS.get(lang) or _LABELS["zh"]
    phase_pool = lang_pool.get(phase) or lang_pool.get("thinking") or ["…"]
    return random.choice(phase_pool)  # noqa: S311 — 非加密用途（随机选展示文案）
