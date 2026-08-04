from __future__ import annotations

import multiprocessing


def main() -> int:
    # This must run before importing modules that create spawned worker pools.
    multiprocessing.freeze_support()
    from pretty_listener.cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
