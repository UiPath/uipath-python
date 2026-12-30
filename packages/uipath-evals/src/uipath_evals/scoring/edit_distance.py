"""Edit distance of two strings."""

from collections import Counter, defaultdict

# The other characters are rare enough to look up again for each row.
_PREPARED_CHARACTERS = 256


class _Positions:
    """Where each character is in a text, as an int with one bit per position."""

    def __init__(self, text: str) -> None:
        self._size = len(text) // 8 + 1
        self._indexes: defaultdict[str, list[int]] = defaultdict(list)
        for index, char in enumerate(text):
            self._indexes[char].append(index)
        common = Counter(text).most_common(_PREPARED_CHARACTERS)
        self._prepared = {char: self._build(char) for char, _ in common}

    def of(self, char: str) -> int:
        if char in self._prepared:
            return self._prepared[char]
        return self._build(char) if char in self._indexes else 0

    def _build(self, char: str) -> int:
        bits = bytearray(self._size)
        for index in self._indexes[char]:
            bits[index >> 3] |= 1 << (index & 7)
        return int.from_bytes(bits, "little")


def _differing_part(source: str, target: str) -> tuple[int, int, int]:
    """Where the texts start to differ, and where the differing part of each ends."""
    # Use indices, so that trimming does not copy whole strings or let the
    # prefix and suffix overlap.
    start = 0
    source_end, target_end = len(source), len(target)
    while start < min(source_end, target_end) and source[start] == target[start]:
        start += 1
    while (
        min(source_end, target_end) > start
        and source[source_end - 1] == target[target_end - 1]
    ):
        source_end -= 1
        target_end -= 1
    return start, source_end, target_end


def character_pairs(source: str, target: str) -> int:
    """How many pairs of characters the distance has to compare."""
    if source == target:
        return 0
    start, source_end, target_end = _differing_part(source, target)
    return (source_end - start) * (target_end - start)


def levenshtein_distance(source: str, target: str) -> int:
    """Return the exact edit distance using linear auxiliary memory."""
    if not source or not target:
        return len(source) + len(target)
    if source == target:
        return 0

    # Keep the DP rows as short as possible.
    if len(source) < len(target):
        source, target = target, source

    # Matching edges cannot affect the distance.
    start, source_end, target_end = _differing_part(source, target)
    target_len = target_end - start
    if not target_len:
        return source_end - start

    # Myers (1999), as extended to whole strings by Hyyro (2003), with one bit per
    # target character. increases/decreases: one more/less than the cell to the
    # left, row_up/row_down: one more/less than the cell above.
    positions = _Positions(target[start:target_end])
    mask = (1 << target_len) - 1
    last = target_len - 1
    distance = target_len
    increases, decreases = mask, 0
    for i in range(start, source_end):
        matches = positions.of(source[i])
        diagonal = (((matches & increases) + increases) ^ increases) | matches
        row_up = decreases | (mask & ~(diagonal | increases))
        row_down = increases & diagonal
        distance += (row_up >> last) - (row_down >> last)
        row_up = ((row_up << 1) | 1) & mask
        row_down = (row_down << 1) & mask
        vertical = matches | decreases
        increases = row_down | (mask & ~(vertical | row_up))
        decreases = row_up & vertical
    return distance
