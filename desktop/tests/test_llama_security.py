from __future__ import annotations

import subprocess
import sys
import textwrap


def test_llama_cpp_import_uses_fail_closed_disk_cache_guard() -> None:
    source = textwrap.dedent(
        """
        from pretty_listener.llama_security import (
            install_llama_diskcache_guard,
            llama_diskcache_guard_active,
        )

        first = install_llama_diskcache_guard()
        second = install_llama_diskcache_guard()
        assert first is second
        assert llama_diskcache_guard_active()

        import diskcache
        import llama_cpp
        from llama_cpp.llama_cache import LlamaDiskCache

        assert diskcache is first
        assert llama_cpp.Llama is not None
        try:
            LlamaDiskCache('/tmp/pretty-listener-must-not-create-cache')
        except RuntimeError as error:
            assert 'disk caching is disabled' in str(error)
        else:
            raise AssertionError('pickle-backed LlamaDiskCache was enabled')
        """
    )

    completed = subprocess.run(
        [sys.executable, "-c", source],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
