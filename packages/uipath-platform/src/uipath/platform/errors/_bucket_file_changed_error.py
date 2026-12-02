class BucketFileChangedError(Exception):
    """Raised when a bucket file changes while it is being read.

    A file opened with `sdk.buckets.open` is downloaded again when it is read from
    another position, as a retried upload does. If the file in the bucket was
    replaced in the meantime, the new download would return another version, so
    the read fails instead of mixing bytes of the two versions. Open the file
    again to read its current version.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.message = (
            f"The bucket file '{name}' changed while it was being read. "
            "Open it again to read its current version."
        )
        super().__init__(self.message)
