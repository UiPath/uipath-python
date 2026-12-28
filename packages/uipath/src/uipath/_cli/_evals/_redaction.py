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

_HEADER = "authorization"
_SECRET_NAMES = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "signature",
    *(
        f"{kind}[_-]?key"
        for kind in ("api", "access", "account", "private", "secret", "subscription")
    ),
)
# The name of a secret up to its value. Header pairs have a comma in between, as in ('Authorization', '…').
_NAME = re.compile(
    rf"""(?:({_HEADER})(?:\\*["']\s*,)?|{"|".join(_SECRET_NAMES)})(?:(?<=,)|\\*["']?\s*[:=])\s*""",
    re.IGNORECASE,
)
# What a parser says after "token:".
_PARSER_WORDS = re.compile(
    r"(?:expected|unexpected|invalid|missing|found|end|eof)\b", re.IGNORECASE
)
# Quotes have backslashes in JSON that is inside a string.
_OPENING_QUOTE = re.compile(r"""b?(\\*)(["'])""")
_QUOTE_OR_LINE_END = re.compile(r"""(?<!\\)(\\*)(["'])|[\r\n]""")
_LIST_ITEM_OR_END = re.compile(r"""(?<!\\)(\\*)(["'])|[\])\r\n]""")
_LINE = re.compile(r"[^\r\n]*")
# In a connection string a value can have spaces.
_UP_TO_SEMICOLON = re.compile(r"""[^;"'\r\n]{1,128}(?=;)""")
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


def _list_end(text: str, start: int) -> int:
    """Return where a list ends, with what follows its bracket without a space."""
    position = start + 1
    while match := _LIST_ITEM_OR_END.search(text, position):
        if match[2] is not None:
            # An item without a closing quote ends the line, which the next search finds.
            position = min(
                _quoted_end(text, match) + len(match[1]) + 1,
                _LINE.match(text, match.end()).end(),  # type: ignore[union-attr]
            )
        elif match[0] in "])":
            return _word_end(text, match.end())
        else:
            return match.start()
    return len(text)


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
    if text[start : start + 1] in ("[", "("):
        semicolon = None if is_header else _UP_TO_SEMICOLON.match(text, start)
        return start, semicolon.end() if semicolon else _list_end(text, start)
    # Header schemes differ in how many words they have, so the whole line goes.
    pattern = _LINE if is_header else _UP_TO_SEMICOLON
    match = pattern.match(text, start)
    return start, match.end() if match else _word_end(text, start)


def _mask_named_values(text: str) -> str:
    parts: list[str] = []
    position = 0
    while name := _NAME.search(text, position):
        start, end = _value_span(text, name.end(), name[1] is not None)
        is_prose = name[0].lower().startswith("token") and _PARSER_WORDS.match(
            text, start
        )
        if start == end or is_prose:
            start = end = name.end()
        parts.append(text[position:start])
        if start < end:
            parts.append(_REDACTED)
        position = end
    return "".join(parts) + text[position:]


def remove_secrets(text: str) -> str:
    """Remove credentials from an error's text: in links, headers, JSON and connection strings."""
    text = _LINK_PASSWORD.sub(r"\1", text)
    text = _LINK_QUERY.sub(r"\1", text)
    text = _QUERY.sub("", text)
    text = _BEARER.sub(rf"\1{_REDACTED}", text)
    return _JWT.sub(_REDACTED, _mask_named_values(text))
