class SummarizationNotEnabledError(Exception):
    """Raised when Summarize is turned off for the tenant.

    The Documents API answers `capability-disabled-for-tenant` (retry
    `Never`): starting a run again does not help, since an administrator has
    to turn Summarize on for the tenant first.
    """

    def __init__(self, detail: str | None = None):
        self.message = "Summarize is turned off for this tenant. An administrator has to turn it on."
        if detail:
            self.message = f"{self.message} {detail}"
        super().__init__(self.message)
