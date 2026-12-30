"""Counts the spans a job has sent, so a reader of its trace can tell when one is missing."""

import threading

SPAN_COUNT_ATTRIBUTE = "uipath.spanCount"


class SpanCounter:
    """The different spans of each job and trace, across all exporters of the process."""

    def __init__(self) -> None:
        """Start without any spans."""
        self._lock = threading.Lock()
        self._span_ids: dict[tuple[str, str], set[str]] = {}

    def add(self, trace_id: str, job_key: str, span_id: str) -> int:
        """Count a span once and return how many the job has so far."""
        with self._lock:
            span_ids = self._span_ids.setdefault((trace_id, job_key), set())
            span_ids.add(span_id)
            return len(span_ids)

    def clear(self) -> None:
        """Forget all spans, for a process that runs one job after another."""
        with self._lock:
            self._span_ids.clear()


span_counter = SpanCounter()
