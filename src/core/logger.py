"""Structured logging utilities supporting console, file, and JSONL logs."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

LOGGER_ROOT_NAME = "kakao_comick_analyzer"


class JsonLineFormatter(logging.Formatter):
    """Formats log records as compact JSON lines for machine diagnostics."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra_data = getattr(record, "structured", None)
        if isinstance(extra_data, dict):
            payload["data"] = extra_data
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class ReadableFormatter(logging.Formatter):
    """Readable timestamped text log format preserving UTF-8 Korean characters."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        base = f"[{ts}] [{record.levelname:<7}] [{record.name}] {record.getMessage()}"
        extra_data = getattr(record, "structured", None)
        if isinstance(extra_data, dict) and extra_data:
            base += " | " + json.dumps(extra_data, ensure_ascii=False)
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def setup_logging(
    level: str = "INFO",
    log_dir: Optional[Path] = None,
    execution_log_file: Optional[Path] = None,
    console: bool = True,
) -> logging.Logger:
    """Configure root project logger with clean UTF-8 file and console handlers."""
    logger = logging.getLogger(LOGGER_ROOT_NAME)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    # Close and clear previous handlers cleanly so repeated runs (e.g. Colab cells) do not duplicate logs.
    for handler in list(logger.handlers):
        try:
            handler.flush()
            handler.close()
        except Exception:
            pass
        logger.removeHandler(handler)

    text_fmt = ReadableFormatter()
    json_fmt = JsonLineFormatter()

    if console:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setLevel(numeric_level)
        stream_handler.setFormatter(text_fmt)
        logger.addHandler(stream_handler)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        jsonl_path = log_dir / "analyzer_structured.jsonl"
        jsonl_handler = logging.FileHandler(jsonl_path, encoding="utf-8")
        jsonl_handler.setLevel(numeric_level)
        jsonl_handler.setFormatter(json_fmt)
        logger.addHandler(jsonl_handler)

    if execution_log_file is not None:
        execution_log_file.parent.mkdir(parents=True, exist_ok=True)
        exec_handler = logging.FileHandler(execution_log_file, encoding="utf-8")
        exec_handler.setLevel(numeric_level)
        exec_handler.setFormatter(text_fmt)
        logger.addHandler(exec_handler)

    # Reduce noisy third-party library logging unless debugging
    for noisy in ("httpx", "httpcore", "aiosqlite", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    return logger


def get_logger(name: str) -> logging.Logger:
    if name.startswith(LOGGER_ROOT_NAME):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_ROOT_NAME}.{name}")


def attach_execution_log(execution_log_file: Path, level: str = "INFO") -> logging.FileHandler:
    """Attach an additional per-execution log file handler and return it."""
    execution_log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_ROOT_NAME)
    handler = logging.FileHandler(execution_log_file, encoding="utf-8")
    handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler.setFormatter(ReadableFormatter())
    logger.addHandler(handler)
    return handler


def detach_handler(handler: logging.Handler) -> None:
    logger = logging.getLogger(LOGGER_ROOT_NAME)
    try:
        handler.flush()
        handler.close()
    finally:
        if handler in logger.handlers:
            logger.removeHandler(handler)
