class BucketFileChangedError(Exception):
    """Raised when a bucket file changes while it is being read.

    A file opened with `sdk.buckets.open` is downloaded again when it is read from
    another position, as a retried upload does. If the file in the bucket was
    replaced in the meantime, the new download would return another version, so
    the read fails instead of mixing bytes of the two versions. Open the file
    again to read its current version.

    Only an ETag tells two versions of the same size apart. When the storage
    reports no ETag, a new download from the start of the file is checked by
    its length, and a new download from the middle of the file is refused: that
    read fails with this error too, with `verified` False.
    """

    def __init__(self, name: str, *, verified: bool = True) -> None:
        self.name = name
        self.verified = verified
        if verified:
            reason = "changed while it was being read"
        else:
            reason = (
                "can't be downloaded again from the middle while it is being read: "
                "the storage reports no version (ETag) for it, so a change could "
                "not be detected"
            )
        self.message = (
            f"The bucket file '{name}' {reason}. "
            "Open it again to read its current version."
        )
        super().__init__(self.message)
