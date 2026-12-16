import pytest

from uipath.platform.errors import OperationFailedException


def test_operation_failed_exception_is_caught_as_runtime_error() -> None:
    # The blocking documents methods raised a plain RuntimeError for a failed
    # operation before they raised OperationFailedException.
    with pytest.raises(RuntimeError) as exc_info:
        raise OperationFailedException(
            operation_id="op-1",
            status="Failed",
            error="Corrupt document",
            operation_name="Extraction",
        )

    assert isinstance(exc_info.value, OperationFailedException)
    assert exc_info.value.operation_id == "op-1"
    assert exc_info.value.status == "Failed"
    assert exc_info.value.error == "Corrupt document"
    assert str(exc_info.value) == (
        "Extraction 'op-1' failed with status: Failed error: Corrupt document"
    )
