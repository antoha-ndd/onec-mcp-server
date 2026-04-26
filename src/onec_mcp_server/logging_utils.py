from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

LOGGER_NAME = "onec_mcp_server"


def _default_log_path() -> Path:
    appdata = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA")
    if appdata:
        return Path(appdata) / "onec-mcp-server" / "logs" / "onec-mcp-server.log"
    return Path.cwd() / ".cursor" / "logs" / "onec-mcp-server.log"


def setup_logging() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger

    raw_level = os.getenv("ONEC_MCP_LOG_LEVEL", "DEBUG").upper()
    level = getattr(logging, raw_level, logging.DEBUG)
    log_path = Path(os.getenv("ONEC_MCP_LOG_PATH", str(_default_log_path())))
    log_path.parent.mkdir(parents=True, exist_ok=True)

    handler = RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s %(levelname)s [pid=%(process)d tid=%(threadName)s] %(name)s: %(message)s"
        )
    )

    logger.setLevel(level)
    logger.addHandler(handler)
    logger.propagate = False

    def _excepthook(exc_type, exc_value, exc_traceback) -> None:
        logger.critical("Unhandled exception in MCP server", exc_info=(exc_type, exc_value, exc_traceback))
        sys.__excepthook__(exc_type, exc_value, exc_traceback)

    sys.excepthook = _excepthook
    logger.info("Logging initialized. level=%s path=%s", raw_level, log_path)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    root = logging.getLogger(LOGGER_NAME)
    if not root.handlers:
        root = setup_logging()
    if not name or name == LOGGER_NAME:
        return root
    return root.getChild(name)


def sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            if "password" in key.lower() or key.lower() == "pwd":
                sanitized[key] = "***"
            else:
                sanitized[key] = sanitize_value(item)
        return sanitized
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    return value


def truncate_text(value: str, limit: int = 400) -> str:
    compact = value.replace("\r", "\\r").replace("\n", "\\n")
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "...<truncated>"
