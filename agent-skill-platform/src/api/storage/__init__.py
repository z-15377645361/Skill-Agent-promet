"""Resource storage: registry + scanner + media types.

Public surface used by ``api.routes`` and ``api.runner``. Submodules can be
imported directly for unit-level tests.
"""

from .media import DEFAULT_MEDIA_TYPE, media_type
from .registry import (
    ResourceEntry,
    get_resource_entry,
    get_resource_path,
    list_session_resources,
    register_file_resource,
    save_result,
)

__all__ = [
    "DEFAULT_MEDIA_TYPE",
    "ResourceEntry",
    "get_resource_entry",
    "get_resource_path",
    "list_session_resources",
    "media_type",
    "register_file_resource",
    "save_result",
]
