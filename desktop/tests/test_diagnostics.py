from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import io
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest import mock

from pretty_listener import diagnostics


class DiagnosticsTest(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.log_path = (
            Path(stack.enter_context(tempfile.TemporaryDirectory()))
            / "logs"
            / "pretty-listener.log"
        )
        self.logger = logging.getLogger(diagnostics.LOGGER_NAME)
        stack.enter_context(mock.patch.object(self.logger, "handlers", []))
        stack.callback(self.logger.setLevel, self.logger.level)
        stack.callback(setattr, self.logger, "propagate", self.logger.propagate)
        stack.callback(self._close_handlers)
        stack.enter_context(mock.patch.object(diagnostics, "_hooks_installed", False))
        stack.enter_context(mock.patch.object(diagnostics, "_install_exception_hooks"))
        stack.enter_context(
            mock.patch.object(diagnostics, "_running_under_tests", return_value=False)
        )
        stack.enter_context(
            mock.patch.object(diagnostics, "log_path", return_value=self.log_path)
        )

    def _close_handlers(self) -> None:
        for handler in self.logger.handlers[:]:
            self.logger.removeHandler(handler)
            handler.close()

    def test_log_directory_error_falls_back_to_stderr(self) -> None:
        with mock.patch.object(
            Path, "mkdir", side_effect=PermissionError("Access denied")
        ) as mkdir:
            self._assert_stderr_fallback()

        mkdir.assert_called_once()

    def test_log_file_error_falls_back_to_stderr(self) -> None:
        with mock.patch.object(
            diagnostics,
            "RotatingFileHandler",
            side_effect=PermissionError("Access denied"),
        ) as open_log:
            self._assert_stderr_fallback()

        open_log.assert_called_once()

    def test_log_directory_error_with_no_stderr_uses_null_handler(self) -> None:
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError) as mkdir:
            self._assert_null_fallback()

        mkdir.assert_called_once()

    def test_log_file_error_with_no_stderr_uses_null_handler(self) -> None:
        with mock.patch.object(
            diagnostics, "RotatingFileHandler", side_effect=PermissionError
        ) as open_log:
            self._assert_null_fallback()

        open_log.assert_called_once()

    def test_log_directory_error_with_closed_stderr_uses_null_handler(self) -> None:
        stderr = io.StringIO()
        stderr.close()
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError) as mkdir:
            self._assert_null_fallback(stderr)

        mkdir.assert_called_once()

    def test_log_file_error_with_closed_stderr_uses_null_handler(self) -> None:
        stderr = io.StringIO()
        stderr.close()
        with mock.patch.object(
            diagnostics, "RotatingFileHandler", side_effect=PermissionError
        ) as open_log:
            self._assert_null_fallback(stderr)

        open_log.assert_called_once()

    def test_concurrent_calls_install_one_stderr_handler(self) -> None:
        self.log_path.parent.touch()
        stderr = io.StringIO()
        thread_count = 8
        ready = Barrier(thread_count, timeout=5)

        def get_logger() -> logging.Logger:
            ready.wait()
            return diagnostics.get_logger()

        with (
            mock.patch.object(sys, "stderr", stderr),
            ThreadPoolExecutor(max_workers=thread_count) as executor,
        ):
            calls = [executor.submit(get_logger) for _ in range(thread_count)]
            loggers = [call.result() for call in calls]

        self.assertEqual([self.logger] * thread_count, loggers)
        self.assertEqual(1, len(self.logger.handlers))
        (warning,) = stderr.getvalue().splitlines()
        self.assertIn(" WARNING ", warning)

    def _assert_stderr_fallback(self) -> None:
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            first_logger = diagnostics.get_logger()
            second_logger = diagnostics.get_logger()
            second_logger.info("Diagnostics test message")

        self.assertIs(first_logger, second_logger)
        (handler,) = second_logger.handlers
        self.assertIsInstance(handler, logging.StreamHandler)
        self.assertIs(handler.stream, stderr)
        warning, message = stderr.getvalue().splitlines()
        self.assertIn("WARNING", warning)
        self.assertIn(str(self.log_path), warning)
        self.assertIn("Access denied", warning)
        self.assertTrue(message.endswith("Diagnostics test message"))

    def _assert_null_fallback(self, stderr: io.StringIO | None = None) -> None:
        with mock.patch.object(sys, "stderr", stderr):
            first_logger = diagnostics.get_logger()
            second_logger = diagnostics.get_logger()
            second_logger.info("Diagnostics test message")

        self.assertIs(first_logger, second_logger)
        (handler,) = second_logger.handlers
        self.assertIsInstance(handler, logging.NullHandler)

    def test_main_process_file_logging(self) -> None:
        self._assert_file_logging("MainProcess", self.log_path, 2_000_000, 3)

    def test_worker_process_file_logging(self) -> None:
        worker_path = self.log_path.with_name(f"pretty-listener.worker-{os.getpid()}.log")
        self._assert_file_logging("SpawnProcess-1", worker_path, 1_000_000, 1)

    def _assert_file_logging(
        self, process_name: str, expected_path: Path, max_bytes: int, backup_count: int
    ) -> None:
        with mock.patch.object(
            diagnostics.multiprocessing,
            "current_process",
            return_value=SimpleNamespace(name=process_name),
        ):
            logger = diagnostics.get_logger()
            logger.info("Diagnostics café")

        (handler,) = logger.handlers
        self.assertIsInstance(handler, RotatingFileHandler)
        self.assertEqual(expected_path.resolve(), Path(handler.baseFilename).resolve())
        self.assertEqual(max_bytes, handler.maxBytes)
        self.assertEqual(backup_count, handler.backupCount)
        self.assertEqual("utf-8", handler.encoding)
        contents = expected_path.read_text(encoding="utf-8")
        self.assertIn(f"INFO [{process_name}:", contents)
        self.assertIn("Diagnostics café", contents)
