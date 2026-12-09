class SummarizationTimeoutError(TimeoutError):
    """Raised when a Summarize run is still running after the wait ran out.

    The run keeps going on the server. Read it later by its `run_id`, with
    `wait` or `retrieve_result`; starting it again would start a second run.
    """

    def __init__(self, run_id: str, status: str, timeout: float):
        self.run_id = run_id
        self.status = status
        self.timeout = timeout
        self.message = (
            f"Summarize run '{run_id}' is still {status} after {timeout:g} seconds. "
            "It keeps running on the server: read it later by its run id "
            "instead of starting it again."
        )
        super().__init__(self.message)
