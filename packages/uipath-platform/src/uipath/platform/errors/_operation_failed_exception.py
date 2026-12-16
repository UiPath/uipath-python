class OperationFailedException(RuntimeError):
    """Raised when attempting to get results from a failed operation.

    This exception is raised when attempting to retrieve results from operation
    that failed to complete successfully.

    It is a `RuntimeError` because the blocking documents methods, such as
    `extract`, raised a plain `RuntimeError` for a failed operation before they
    raised this exception: code that catches `RuntimeError` still catches it.
    """

    def __init__(
        self,
        operation_id: str,
        status: str,
        error: str,
        operation_name: str = "Operation",
    ):
        self.operation_id = operation_id
        self.status = status
        self.error = error
        self.message = f"{operation_name} '{operation_id}' failed with status: {status} error: {error}"
        super().__init__(self.message)
