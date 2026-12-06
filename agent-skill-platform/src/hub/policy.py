"""channel 白名单——写指针与 resolve 共用同一套允许集合。"""

from __future__ import annotations

from hub.config import HubSettings
from hub.errors import not_found


def assert_channel_allowed(settings: HubSettings, channel: str) -> None:
    if channel not in settings.allowed_channels:
        raise not_found(
            "unknown_channel",
            f"channel '{channel}' is not in HUB_ALLOWED_CHANNELS "
            f"({', '.join(settings.allowed_channels)})",
        )
