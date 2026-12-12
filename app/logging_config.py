import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from traceback import extract_tb

request_id_context: ContextVar[str | None] = ContextVar("request_id", default=None)

class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        result = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
            "logger": record.name,
        }
        request_id = request_id_context.get()
        if request_id:
            result["request_id"] = request_id
        for name in ("method", "status", "route", "duration_ms", "model", "upstream_status", "job_id", "platform", "attempt", "error_code"):
            if hasattr(record, name):
                result[name] = getattr(record, name)
        if record.exc_info:
            error_type, _, trace = record.exc_info
            result["exception_type"] = error_type.__name__ if error_type else None
            result["stack"] = [f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in extract_tb(trace)]
        return json.dumps(result, default=str)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
