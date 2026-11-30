"""Minimal correlated events. No request bodies, headers or exception messages."""

import json
import logging
from contextvars import ContextVar
from uuid import UUID

correlation_context = ContextVar("aquabloom_correlation", default=None)
security_logger = logging.getLogger("aquabloom.security")


def event(code, **fields):
    allowed = {
        "correlation_id",
        "method",
        "route",
        "status",
        "duration_ms",
        "error_type",
        "job_id",
    }
    payload = {"event": code, "correlation_id": correlation_context.get()}
    payload.update({key: value for key, value in fields.items() if key in allowed})
    security_logger.info(json.dumps(payload, ensure_ascii=False, allow_nan=False))


class SafeOperationalLog(logging.Filter):
    def filter(self, record):
        if record.levelno < logging.WARNING:
            return True

        # Legacy logging.exception calls keep their static diagnostic text but
        # never serialize exception messages, tracebacks or arbitrary arguments.
        def safe(value):
            try:
                return str(UUID(str(value)))
            except (ValueError, TypeError, AttributeError):
                return "[dato omitido]"

        if isinstance(record.args, tuple):
            record.args = tuple(safe(value) for value in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: safe(value) for key, value in record.args.items()}
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        correlation_id = correlation_context.get()
        if correlation_id:
            record.msg = str(record.msg) + " [correlation_id=" + correlation_id + "]"
        return True


def install_safe_logs():
    security_logger.setLevel(logging.INFO)
    if not logging.getLogger().handlers and not security_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        security_logger.addHandler(handler)
    for name in list(logging.Logger.manager.loggerDict):
        if name.startswith(("app.", "infrastructure.", "application.")):
            logger = logging.getLogger(name)
            if not any(isinstance(item, SafeOperationalLog) for item in logger.filters):
                logger.addFilter(SafeOperationalLog())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True
