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


def _write_json_report(path: Path, value: str) -> None:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value + "\n", encoding="utf-8")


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
    parser.add_argument(
        "--install-community-diarization",
        action="store_true",
        help="install the pinned pyannote Community-1 model and isolated runtime",
    )
    parser.add_argument(
        "--verify-community-diarization",
        action="store_true",
        help="verify the local pyannote Community-1 installation and exit",
    )
    parser.add_argument(
        "--community-report",
        type=Path,
        help="write Community-1 install/verify JSON to this path",
    )
    parser.add_argument(
        "--install-parakeet",
        action="store_true",
        help="install the pinned Parakeet TDT v3 Q8 model and NeMo-Speech.cpp runtime",
    )
    parser.add_argument(
        "--verify-parakeet",
        action="store_true",
        help="verify the local Parakeet model and native runtime and exit",
    )
    parser.add_argument(
        "--parakeet-runtime-prefix",
        type=Path,
        help="adopt an exact pinned NeMo-Speech.cpp prefix during Parakeet installation",
    )
    parser.add_argument(
        "--parakeet-source-checkout",
        type=Path,
        help="build the pinned runtime using this NeMo-Speech.cpp Git checkout as origin",
    )
    parser.add_argument(
        "--parakeet-report",
        type=Path,
        help="write Parakeet install/verify JSON to this path",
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
    if args.install_parakeet or args.verify_parakeet:
        if args.install_parakeet and args.verify_parakeet:
            parser.error("--install-parakeet and --verify-parakeet are mutually exclusive")
        if args.verify_parakeet and (
            args.parakeet_runtime_prefix is not None
            or args.parakeet_source_checkout is not None
        ):
            parser.error(
                "Parakeet runtime/source options require --install-parakeet"
            )
        if (
            args.parakeet_runtime_prefix is not None
            and args.parakeet_source_checkout is not None
        ):
            parser.error(
                "--parakeet-runtime-prefix and --parakeet-source-checkout are "
                "mutually exclusive"
            )
        from .config import data_dir
        from .parakeet_install import (
            install_parakeet_runtime,
            verify_parakeet_install,
        )

        report_path = args.parakeet_report or (
            data_dir() / "parakeet-install-report.json"
        )
        try:
            if args.install_parakeet:
                install_parakeet_runtime(
                    runtime_prefix=args.parakeet_runtime_prefix,
                    source_checkout=args.parakeet_source_checkout,
                )
            report = verify_parakeet_install()
        except Exception as exc:
            serialized = json.dumps(
                {"ready": False, "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            _write_json_report(report_path, serialized)
            _write_stdout(serialized)
            return 1
        serialized = json.dumps(report, ensure_ascii=False, indent=2)
        _write_json_report(report_path, serialized)
        _write_stdout(serialized)
        return 0 if bool(report.get("ready")) else 1
    if args.install_community_diarization or args.verify_community_diarization:
        from .config import data_dir
        from .community_install import (
            install_community_runtime,
            verify_community_install,
        )

        report_path = args.community_report or (
            data_dir() / "community-diarization-report.json"
        )
        try:
            report = (
                install_community_runtime()
                if args.install_community_diarization
                else verify_community_install()
            )
        except Exception as exc:
            serialized = json.dumps(
                {"ready": False, "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            _write_json_report(report_path, serialized)
            _write_stdout(serialized)
            return 1
        serialized = json.dumps(report, ensure_ascii=False, indent=2)
        _write_json_report(report_path, serialized)
        _write_stdout(serialized)
        return 0 if bool(report.get("ready")) else 1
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
    if args.community_report is not None:
        parser.error(
            "--community-report requires --install-community-diarization or "
            "--verify-community-diarization"
        )
    if (
        args.parakeet_report is not None
        or args.parakeet_runtime_prefix is not None
        or args.parakeet_source_checkout is not None
    ):
        parser.error(
            "Parakeet report/runtime/source options require --install-parakeet or "
            "--verify-parakeet"
        )

    from .app import main as app_main

    return app_main()
