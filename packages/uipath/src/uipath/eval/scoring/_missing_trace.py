"""An execution without a trace, for rows whose request says `spans: null`."""

from typing import Any, NoReturn

from pydantic import PrivateAttr, field_serializer

from ..models.models import WorkloadExecution
from ._models import ScoringError

TRACE_MISSING = ScoringError(
    code="TraceMissing",
    message=(
        "The evaluator reads the trace of the run, and there is no trace for this "
        "item. Evaluators that read only the input and the output can score it."
    ),
)


class TraceReads:
    """Remembers a read, because an evaluator can swallow the error it gets."""

    def __init__(self) -> None:
        """Start without a read."""
        self.seen = False

    def fail(self) -> NoReturn:
        """Record the read and refuse it."""
        self.seen = True
        raise RuntimeError(TRACE_MISSING.message)

    def __deepcopy__(self, memo: dict[int, Any]) -> "TraceReads":
        """A deep copy of the execution reports its reads here too."""
        return self


class ExecutionWithoutTrace(WorkloadExecution):
    """Raises when the trace is read, and reports it to `reads`."""

    _reads: TraceReads = PrivateAttr()

    def __getattribute__(self, name: str) -> Any:
        """Refuse the trace, also for `agent_trace`, which reads it from here."""
        if name == "workload_trace":
            self._reads.fail()
        return super().__getattribute__(name)

    @field_serializer("workload_trace")
    def _refuse_to_dump(self, _: Any) -> NoReturn:
        self._reads.fail()


def without_trace(execution: WorkloadExecution, reads: TraceReads) -> WorkloadExecution:
    """The same execution, with a trace that can't be read."""
    # None and not [], so code that gets around the check doesn't see an agent without calls.
    missing = ExecutionWithoutTrace.model_construct(
        **{**execution.__dict__, "workload_trace": None}
    )
    missing._reads = reads
    return missing
