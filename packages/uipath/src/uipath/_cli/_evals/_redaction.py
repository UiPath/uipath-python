"""Removal of secrets from the text of an error."""

import re

_REDACTED = "[redacted]"

# A link can hold a password before its host, and a signature or token after its path.
_LINK_PASSWORD = re.compile(r"""(://)[^\s/?#"]*@""")
# An apostrophe ends the link only where the quoted text ends, as in 'https://…', or 'https://…').
_LINK_CHAR = r"""[^\s"'%s]|'(?![\])},:;.]*(?:[\s"]|$))"""
_LINK_QUERY = re.compile(rf"(://(?:{_LINK_CHAR % '?#'})+)[?#](?:{_LINK_CHAR % ''})*")
# HTTP libraries also print a link without its host, as in "url: /a.pdf?sig=…".
_QUERY = re.compile(rf"\?(?=[\w$%.~\[\]-]{{1,64}}=)(?:{_LINK_CHAR % ''})*")

# Shorter words after "Bearer" are prose, as in "bearer token is missing".
_BEARER = re.compile(r"\b(Bearer\s+)[\w\-.~+/]{20,}=*", re.IGNORECASE)
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+")
# Keys that are known by their format, also where the text does not name them.
_KNOWN_KEY = re.compile(
    r"\b(?:sk[-_]|gh[pousr]_|github_pat_|xox[abeprs]-|A[KS]IA|AIza)[\w-]{16,}"
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)

# Headers whose value is the whole line.
_HEADER = r"""authorization(?:\\*["']\s*,)?|cookie"""
_SECRET_NAMES = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "signature",
    *(
        f"{kind}[ _-]?key"
        for kind in ("api", "access", "account", "private", "secret", "subscription")
    ),
)
# The comma of a header pair, as in ('x-api-key', '…'), and not of a list of names: 'password', 'username' fields.
_PAIR_COMMA = r"""\\*["']\s*,(?=\s*b?\\*["'][^"']+["']\s*[)\]])"""
# The name of a secret up to its value.
_NAME = re.compile(
    rf"""(?:({_HEADER})|{"|".join(_SECRET_NAMES)})(?:(?<=,)|\\*["']?\s*[:=]|{_PAIR_COMMA})\s*""",
    re.IGNORECASE,
)
# What an error says after a name, as in "token: unexpected end" or "secret: not found".
_PROSE = re.compile(
    r"(?:expected|unexpected|invalid|missing|found|end|eof|not|no|is|must|field|value|please|"
    r"required|expired|none|null)(?=[\s,.]|$)",
    re.IGNORECASE,
)
# Quotes have backslashes in JSON that is inside a string.
_OPENING_QUOTE = re.compile(r"""b?(\\*)(["'])""")
_QUOTE_OR_LINE_END = re.compile(r"""(?<!\\)(\\*)(["'])|[\r\n]""")
_QUOTE_OR_BRACKET = re.compile(r"""(?<!\\)(\\*)(["'])|[\[({\])}]""")
# Limits the time for text with many brackets that never close.
_MAX_BRACKETS_LENGTH = 1000
_LINE = re.compile(r"[^\r\n]*")
# These schemes have one word after them. Others differ, so there the whole line goes.
_HEADER_VALUE = re.compile(
    r"""(?:Basic|Bearer|ApiKey|Key)\s+[^\s"',;]+|[^\r\n]*""", re.IGNORECASE
)
# In a connection string a value can have spaces.
_UP_TO_SEMICOLON = re.compile(r"""[^;"'\r\n]{1,128}(?=;)""")
# There, braces hold a value that has semicolons.
_BRACED = re.compile(r"""\{(?:[^}"'\r\n]|\}\})*\}""")
_WORD = re.compile(r"""[^\s"';]*""")
_NEXT_PAIR = re.compile(r"[&,][\w-]+=")


def _quoted_end(text: str, opening: re.Match[str]) -> int:
    """Return where the value of a quote ends: at its closing quote, or else with its line."""
    depth = len(opening[1])
    for match in _QUOTE_OR_LINE_END.finditer(text, opening.end()):
        if match[2] is None:
            return match.start()
        backslashes = len(match[1])
        closes = backslashes == depth if depth else backslashes % 2 == 0
        if match[2] == opening[2] and closes:
            return match.end() - depth - 1
    return len(text)


def _brackets_end(text: str, start: int) -> int:
    """Return where a list or object ends, with what follows it without a space.

    One that does not close ends with its line.
    """
    position = start
    depth = 0
    while match := _QUOTE_OR_BRACKET.search(
        text, position, start + _MAX_BRACKETS_LENGTH
    ):
        position = match.end()
        if match[2] is not None:
            # An item without a closing quote ends with its line.
            position = min(
                _quoted_end(text, match) + len(match[1]) + 1,
                _line_end(text, position),
            )
            continue
        depth += 1 if match[0] in "[({" else -1
        if depth == 0:
            return _word_end(text, position)
    return _line_end(text, start)


def _line_end(text: str, start: int) -> int:
    match = _LINE.match(text, start)
    return match.end() if match else start


def _word_end(text: str, start: int) -> int:
    word = _WORD.match(text, start)
    end = word.end() if word else start
    if pair := _NEXT_PAIR.search(text, start, end):
        end = pair.start()
    return start + len(text[start:end].rstrip("&,}\\"))


def _value_span(text: str, start: int, is_header: bool) -> tuple[int, int]:
    """Return where the value that begins at ``start`` starts and ends, without its quotes."""
    if quote := _OPENING_QUOTE.match(text, start):
        return quote.end(), _quoted_end(text, quote)
    if not is_header:
        if braced := _BRACED.match(text, start):
            return start, _word_end(text, braced.end())
        if semicolon := _UP_TO_SEMICOLON.match(text, start):
            return start, semicolon.end()
    if text[start : start + 1] in ("[", "(", "{"):
        return start, _brackets_end(text, start)
    if is_header and (value := _HEADER_VALUE.match(text, start)):
        return start, value.end()
    return start, _word_end(text, start)


def _mask_named_values(text: str) -> str:
    parts: list[str] = []
    position = 0
    while name := _NAME.search(text, position):
        start, end = _value_span(text, name.end(), name[1] is not None)
        is_prose = name[1] is None and ":" in name[0] and _PROSE.match(text, name.end())
        if start == end or is_prose:
            start = end = name.end()
        parts.append(text[position:start])
        if start < end:
            parts.append(_REDACTED)
        position = end
    return "".join(parts) + text[position:]


def remove_secrets(text: str) -> str:
    """Remove credentials from an error's text: in links, headers, JSON and connection strings."""
    text = _PRIVATE_KEY.sub(_REDACTED, text)
    text = _KNOWN_KEY.sub(_REDACTED, text)
    text = _LINK_PASSWORD.sub(r"\1", text)
    text = _LINK_QUERY.sub(r"\1", text)
    text = _QUERY.sub("", text)
    text = _BEARER.sub(rf"\1{_REDACTED}", text)
    return _JWT.sub(_REDACTED, _mask_named_values(text))
