class SummarizationNotEnabledError(Exception):
    """Raised when Summarize is not turned on for the tenant.

    Starting a run again does not help: an administrator has to enable
    Summarize for the tenant first.
    """

    def __init__(self, detail: str | None = None):
        self.message = "Summarize is not turned on for this tenant. An administrator has to enable it."
        if detail:
            self.message = f"{self.message} {detail}"
        super().__init__(self.message)
