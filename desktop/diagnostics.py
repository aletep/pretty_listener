from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
import sys
import threading
from types import TracebackType

from .config import log_path

LOGGER_NAME = "pretty_listener"
_configuration_lock = threading.Lock()
_hooks_installed = False


def configure_logging() -> logging.Logger:
    global _hooks_installed
    logger = logging.getLogger(LOGGER_NAME)
    file_error = None
    with _configuration_lock:
        logger.setLevel(logging.INFO)
        logger.propagate = False
        if logger.handlers:
            return logger

        if _running_under_tests():
            logger.addHandler(logging.NullHandler())
            return logger

        path = log_path()
        is_main_process = multiprocessing.current_process().name == "MainProcess"
        if not is_main_process:
            path = path.with_name(f"{path.stem}.worker-{os.getpid()}{path.suffix}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler: logging.Handler = RotatingFileHandler(
                path,
                maxBytes=2_000_000 if is_main_process else 1_000_000,
                backupCount=3 if is_main_process else 1,
                encoding="utf-8",
            )
        except OSError as exc:
            stderr = sys.stderr
            if stderr is None or getattr(stderr, "closed", False):
                handler = logging.NullHandler()
            else:
                handler = logging.StreamHandler(stderr)
                file_error = exc

        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(processName)s:%(threadName)s] %(message)s"
            )
        )
        logger.addHandler(handler)
        if not _hooks_installed:
            _install_exception_hooks(logger)
            _hooks_installed = True

    if file_error is not None:
        logger.warning(
            "Could not set up file logging at %s (%s). Logging to stderr.",
            path,
            file_error,
        )
    return logger


def get_logger() -> logging.Logger:
    return configure_logging()


def _running_under_tests() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or "unittest" in sys.modules


def _install_exception_hooks(logger: logging.Logger) -> None:
    previous_sys_hook = sys.excepthook

    def log_uncaught_exception(
        exc_type: type[BaseException],
        exc_value: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        logger.critical(
            "Uncaught application exception",
            exc_info=(exc_type, exc_value, traceback),
        )
        previous_sys_hook(exc_type, exc_value, traceback)

    sys.excepthook = log_uncaught_exception
    if hasattr(threading, "excepthook"):
        previous_thread_hook = threading.excepthook

        def log_thread_exception(args: threading.ExceptHookArgs) -> None:
            logger.critical(
                "Uncaught thread exception in %s",
                args.thread.name if args.thread is not None else "unknown",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
            previous_thread_hook(args)

        threading.excepthook = log_thread_exception
