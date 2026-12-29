class BucketFileReadError(Exception):
    """Raised when downloading a bucket file from storage fails while it is read.

    A file opened with `sdk.buckets.open` is downloaded as it is read. If the
    connection to the storage fails, or the storage ends a download before the
    end of the file, the read raises this error, with the network error, if
    any, as its cause.

    Reading the file again starts a new download. The platform retry treats
    this error as transient: a request that was sending the file, such as a
    `sdk.documents` upload, failed before it was sent in full, so it is sent
    again, with the whole file.
    """

    def __init__(
        self, name: str, reason: str = "the connection to the storage failed"
    ) -> None:
        self.name = name
        self.message = f"Downloading the bucket file '{name}' failed: {reason}."
        super().__init__(self.message)
