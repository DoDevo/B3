"""B3 memory store surface (split 3/5).

Adapted from Hermes ``tools/memory_tool_store.py``, renamed for B3;
MIT licensed, see NOTICE.md. The canonical implementation lives in
``b3_agent.memory`` (test_lane6 imports it there); this module is the
Hermes-named store surface and adds reload/prune entry points without
forking the store logic.
"""
from .memory import MemoryStore, normalize_target, scan_memory_text

__all__ = [
    "MemoryStore",
    "normalize_target",
    "scan_memory_text",
    "prune_sessions",
]


def _memory_reload(self):
    """Reload entries from disk and refresh the prompt snapshot."""
    self.load_error = ""
    self.entries = self._load()
    self.refresh_snapshot()
    return self.entries


def prune_sessions(*args, **kw):
    """Prune old sessions (see b3_agent.session.prune_sessions)."""
    from .session import prune_sessions as _prune
    return _prune(*args, **kw)


MemoryStore.reload = _memory_reload
MemoryStore.prune_sessions = staticmethod(prune_sessions)
