from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from uipath.core.tracing import UiPathTraceManager
    from uipath.eval._execution_context import ExecutionSpanCollector


class IgnoreSpecificUrl(logging.Filter):
    def __init__(self, url_to_ignore):
        super().__init__()
        self.url_to_ignore = url_to_ignore

    def filter(self, record):
        try:
            if record.msg == 'HTTP Request: %s %s "%s %d %s"':
                # Ignore the log if the URL matches the one we want to ignore
                method = record.args[0]
                url = record.args[1]

                if method == "POST" and url.path.endswith(self.url_to_ignore):
                    # Check if the URL contains the specific path we want to ignore
                    return True
                return False

        except Exception:
            return False


def create_trace_manager():
    from uipath.core.tracing import UiPathTraceManager
    from uipath.platform.common import ReferenceHierarchySpanProcessor

    tm = UiPathTraceManager()
    tm.add_span_processor(ReferenceHierarchySpanProcessor())
    return tm


def collect_spans(trace_manager: UiPathTraceManager) -> ExecutionSpanCollector:
    """Collect the run's spans, so simulated tools are told what was called before."""
    from uipath.eval._execution_context import (
        ExecutionSpanCollector,
        SpanCollectorProcessor,
    )

    collector = ExecutionSpanCollector()
    trace_manager.add_span_processor(SpanCollectorProcessor(collector))
    return collector


def setup_tracer_httpx_logging(url: str):
    # Create a custom logger for httpx
    # Add the custom filter to the root logger
    logging.getLogger("httpx").addFilter(IgnoreSpecificUrl(url))


def simple_serialize_defaults(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True, mode="json")
    if hasattr(obj, "dict"):
        return obj.dict()
    if hasattr(obj, "to_dict"):
        return obj.to_dict()

    if isinstance(obj, (set, tuple)):
        if hasattr(obj, "_asdict") and callable(obj._asdict):
            return obj._asdict()
        return list(obj)

    if isinstance(obj, datetime.datetime):
        return obj.isoformat()

    if isinstance(obj, (datetime.timezone, ZoneInfo)):
        return obj.tzname(None)

    return str(obj)
