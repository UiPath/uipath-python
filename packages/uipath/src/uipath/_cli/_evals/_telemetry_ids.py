"""Which ids an eval telemetry event may carry."""

from uuid import UUID


def generated_id(value: str) -> str:
    """Return the id if it is a UUID, else ``custom``, because an id can be a name."""
    try:
        UUID(value)
    except ValueError:
        return "custom"
    return value
