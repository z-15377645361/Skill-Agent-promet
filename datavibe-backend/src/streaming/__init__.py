"""SSE streaming layer: platform → datavibe translator + producers.

Translates platform SSE events (``/start/stream`` for first turns,
``/chat/stream`` for continued turns) into the frontend-facing event
contract documented in ``STREAMING-CONTRACT.md``. A single producer per
session broadcasts to every active subscriber via ``src.pubsub``.

Submodules:

* :mod:`.state` — ``_TurnState`` accumulator + ``_inflight`` registry +
  ``thinking_topic`` helper
* :mod:`.translator` — ``translate_platform_frame`` (pure-ish per-frame
  translator with DB writes)
* :mod:`.thinking` — ``_consume_thinking`` (reasoning sidecar consumer)
* :mod:`.producers` — ``run_streamer`` / ``run_skill_streamer`` + spawn
  helpers + auto-continue
* :mod:`._idle` — idle-timeout iterator wrapper (internal)

**Test-patch contract**: ``start_stream`` / ``stream_chat`` /
``stream_thinking`` / ``StreamingDisabledError`` are re-imported here
from :mod:`src.agent` and exposed as attributes of this package. The
submodule call sites (``producers``, ``thinking``) access them via
``from src import streaming as _pkg`` + ``_pkg.start_stream(...)`` so
that ``patch.object(streaming, "start_stream", fake)`` in tests takes
effect at call time. Direct ``from src.agent import start_stream`` in a
submodule would bind a name in that submodule's namespace that the
package-level patch can't reach.
"""

from __future__ import annotations

# Re-imported here as a package attribute so tests can patch the
# globally-shared module via ``streaming.pubsub.broadcast = ...`` (the
# test fixture pattern that exists in test_credit_usage etc.). Setting
# ``pubsub.broadcast`` on the module object affects every importer in
# the codebase.
from src import pubsub

# Re-exported from agent so test patches on ``streaming.start_stream``
# (etc.) take effect at producer call time. MUST happen before producer
# submodule import below so the package attribute is populated before
# any indirect reference is resolved. (Submodule references resolve
# lazily — at function-call time — but having the attributes set early
# keeps the contract simple.)
from src.agent import (
    StreamingDisabledError,
    start_stream,
    stream_chat,
    stream_thinking,
)
from src.streaming.producers import (
    reconcile_orphaned_turns,
    run_skill_streamer,
    run_streamer,
    spawn_continued_turn,
    spawn_first_turn,
    spawn_recovery_turn,
)
from src.streaming.recovery import is_orphaned_inflight
from src.streaming.state import (
    _register_inflight,
    _TurnState,
    _unregister_inflight,
    get_inflight,
    thinking_topic,
)
from src.streaming.thinking import _THINKING_BUFFER_CHAR_CAP, _consume_thinking
from src.streaming.translator import translate_platform_frame

__all__ = [
    # State / registry
    "_THINKING_BUFFER_CHAR_CAP",
    # Re-exported agent stream functions (test-patchable)
    "StreamingDisabledError",
    "_TurnState",
    # Thinking sidecar
    "_consume_thinking",
    "_register_inflight",
    "_unregister_inflight",
    "get_inflight",
    "is_orphaned_inflight",
    "pubsub",
    "reconcile_orphaned_turns",
    # Producers + spawn helpers
    "run_skill_streamer",
    "run_streamer",
    "spawn_continued_turn",
    "spawn_first_turn",
    "spawn_recovery_turn",
    "start_stream",
    "stream_chat",
    "stream_thinking",
    "thinking_topic",
    # Translator
    "translate_platform_frame",
]
