from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from .config import log_path

LOGGER_NAME = "pretty_listener"


def configure_logging() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    if any(isinstance(handler, RotatingFileHandler) for handler in logger.handlers):
        return logger

    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [%(processName)s:%(threadName)s] %(message)s"
        )
    )
    logger.addHandler(handler)
    return logger


def get_logger() -> logging.Logger:
    return configure_logging()
