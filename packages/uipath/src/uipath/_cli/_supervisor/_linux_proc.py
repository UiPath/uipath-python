"""Reading a process's stat line in `/proc` (Linux)."""

ENDED_STATES = "ZX"

_START_TICKS_FIELD = 22
_FIELDS_BEFORE_STATE = 2


def stat_fields(content: str) -> list[str]:
    """The fields of a `/proc/<pid>/stat` line from the state (field 3) on.

    Args:
        content: The file's content.

    Returns:
        The fields after the command name, the state letter first.
    """
    # The command name may contain spaces and parentheses, so count from the last one.
    return content[content.rindex(")") + 2 :].split()


def parse_start_ticks(content: str) -> int:
    """Read the start time of a process from the content of its `/proc/<pid>/stat`.

    Args:
        content: The file's content.

    Returns:
        Field 22, the start time in clock ticks since boot.
    """
    return int(stat_fields(content)[_START_TICKS_FIELD - _FIELDS_BEFORE_STATE - 1])


def read_state_and_start(pid: int) -> tuple[str, int] | None:
    """The state letter and the start ticks of a process, or None when they cannot be read.

    Args:
        pid: The process id.

    Returns:
        The state letter and the start time in clock ticks, or None when the process
        is gone or its stat line cannot be parsed.
    """
    try:
        with open(f"/proc/{pid}/stat") as stat:
            content = stat.read()
        return stat_fields(content)[0], parse_start_ticks(content)
    except (OSError, ValueError, IndexError):
        return None
