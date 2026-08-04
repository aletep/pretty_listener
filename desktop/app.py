from __future__ import annotations


def main() -> int:
    from .diagnostics import configure_logging
    from .ui import run

    configure_logging()
    return run()
