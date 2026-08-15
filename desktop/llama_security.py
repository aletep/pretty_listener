from __future__ import annotations

import importlib.util
import sys
import threading
from types import ModuleType

_GUARD_MARKER = "__pretty_listener_disk_cache_disabled__"
_GUARD_LOCK = threading.Lock()


def _diskcache_distribution_available() -> bool:
    try:
        return importlib.util.find_spec("diskcache") is not None
    except (ImportError, ValueError):
        return False


_ORIGINAL_DISKCACHE_AVAILABLE = _diskcache_distribution_available()


class DisabledLlamaDiskCache:
    """Fail closed if third-party code tries to enable pickle-backed caching."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError(
            "Persistent llama.cpp disk caching is disabled because its "
            "serialization format is unsafe for application data"
        )


def install_llama_diskcache_guard() -> ModuleType:
    """Replace ``diskcache`` with the only API llama.cpp imports, fail-closed.

    llama-cpp-python imports ``diskcache`` eagerly even when the application uses
    no persistent prompt cache.  Pretty Listener supports only llama.cpp's
    in-memory/default execution path.  Native release bundles therefore exclude
    the vulnerable dependency and install this small compatibility module before
    every llama.cpp import.
    """

    with _GUARD_LOCK:
        existing = sys.modules.get("diskcache")
        if isinstance(existing, ModuleType) and bool(
            getattr(existing, _GUARD_MARKER, False)
        ):
            return existing

        # Remove already-imported implementation modules as a defensive measure.
        # Application code calls this guard before its first llama.cpp import;
        # replacing a preloaded module keeps that invariant fail-closed in tests
        # and embedded launchers as well.
        for module_name in tuple(sys.modules):
            if module_name == "diskcache" or module_name.startswith("diskcache."):
                sys.modules.pop(module_name, None)

        guarded = ModuleType("diskcache")
        guarded.__doc__ = (
            "Pretty Listener compatibility guard; persistent disk cache disabled."
        )
        guarded.Cache = DisabledLlamaDiskCache  # type: ignore[attr-defined]
        setattr(guarded, _GUARD_MARKER, True)
        sys.modules["diskcache"] = guarded

        # If an embedding host imported llama_cache unusually early, overwrite
        # its retained module reference too.  Normal application startup never
        # needs this branch, but leaving the real object reachable would weaken
        # the guard.
        llama_cache = sys.modules.get("llama_cpp.llama_cache")
        if llama_cache is not None:
            setattr(llama_cache, "diskcache", guarded)
        return guarded


def llama_diskcache_guard_active() -> bool:
    module = sys.modules.get("diskcache")
    return isinstance(module, ModuleType) and bool(
        getattr(module, _GUARD_MARKER, False)
    )


def llama_diskcache_distribution_available() -> bool:
    """Report whether a real implementation was importable before guarding."""

    return _ORIGINAL_DISKCACHE_AVAILABLE


__all__ = [
    "DisabledLlamaDiskCache",
    "install_llama_diskcache_guard",
    "llama_diskcache_distribution_available",
    "llama_diskcache_guard_active",
]
