"""Edit distance shared by the JSON similarity evaluators."""


def levenshtein_distance(source: str, target: str) -> int:
    """Return the exact edit distance using linear auxiliary memory."""
    if not source or not target:
        return len(source) + len(target)
    if source == target:
        return 0

    # Keep the DP rows as short as possible.
    if len(source) < len(target):
        source, target = target, source

    # Matching edges cannot affect the distance. Use indices so trimming
    # does not copy whole strings or let the prefix and suffix overlap.
    start = 0
    source_end, target_end = len(source), len(target)
    while start < target_end and source[start] == target[start]:
        start += 1
    while target_end > start and source[source_end - 1] == target[target_end - 1]:
        source_end -= 1
        target_end -= 1

    target_len = target_end - start
    if not target_len:
        return source_end - start

    target_middle = target[start:target_end]
    previous = list(range(target_len + 1))
    current = [0] * (target_len + 1)
    for i in range(start, source_end):
        current[0] = i - start + 1
        source_char = source[i]
        for j, target_char in enumerate(target_middle, start=1):
            current[j] = min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (source_char != target_char),
            )
        previous, current = current, previous
    return previous[-1]
