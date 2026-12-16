class SummarizationTimeoutError(TimeoutError):
    """Raised when a Summarize, judge or checklist drafting run outlasts its wait.

    The run keeps going on the server. Wait for it again by its `run_id`
    (`wait`, `wait_judgement` or `wait_checklist_draft`); starting it again
    would start a second run.
    """

    def __init__(
        self, run_id: str, status: str, timeout: float, run_name: str = "Summarize run"
    ):
        self.run_id = run_id
        self.status = status
        self.timeout = timeout
        self.message = (
            f"{run_name} '{run_id}' is still {status} after {timeout:g} seconds. "
            "It keeps running on the server: read it later by its run id "
            "instead of starting it again."
        )
        super().__init__(self.message)
