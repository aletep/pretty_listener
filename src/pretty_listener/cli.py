from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Sequence

from . import __version__


def _write_stdout(value: str) -> None:
    stream = getattr(sys, "stdout", None)
    if stream is None:
        return
    stream.write(value + "\n")
    stream.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pretty-listener")
    parser.add_argument(
        "--version",
        action="store_true",
        help="show the installed Pretty Listener version and exit",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run packaged runtime diagnostics without downloading models",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="override the user data directory for this process",
    )
    parser.add_argument(
        "--self-test-report",
        type=Path,
        help="write the --self-test JSON report to this path",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.data_dir is not None:
        os.environ["PRETTY_LISTENER_DATA_DIR"] = str(args.data_dir.expanduser().resolve())
    if args.version:
        _write_stdout(__version__)
        return 0
    if args.self_test:
        from .self_test import run_self_test

        report = run_self_test()
        serialized = json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
        if args.self_test_report is not None:
            report_path = args.self_test_report.expanduser().resolve()
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(serialized + "\n", encoding="utf-8")
        _write_stdout(serialized)
        return 0 if report.success else 1
    if args.self_test_report is not None:
        parser.error("--self-test-report requires --self-test")

    from .app import main as app_main

    return app_main()
