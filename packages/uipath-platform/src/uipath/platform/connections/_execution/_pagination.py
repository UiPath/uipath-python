"""Paging state of a list response and following the connector's pages."""

import base64
import binascii
import json
import logging
import math
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..execution_types import (
    ExecuteActivityResult,
    ExecutePage,
    ExecuteResult,
)
from ._request import ExecuteRequest
from ._response_content import header_value
from ._v4_execute import to_v4_activity_result

HAS_MORE_HEADER = "elements-has-more"
NEXT_PAGE_TOKEN_HEADER = "elements-next-page-token"
NEXT_PAGE_PARAM = "nextPage"

# Most pages one call follows after the first. A connector that never ends its
# list would otherwise keep a `max_records=-1` call running for ever.
MAX_FOLLOWED_PAGES = 1000

logger = logging.getLogger(__name__)
# Some connectors issue tokens that are not base64url JSON; one warning covers them all.


class _WarnOnce:
    """Lets one warning through for the life of the process."""

    def __init__(self) -> None:
        self._warned = False

    def first_time(self) -> bool:
        """True on the first call only."""
        if self._warned:
            return False
        self._warned = True
        return True


_unreadable_token_warning = _WarnOnce()

_ALL_RECORDS = -1
# Marker a connector puts in its page token once the list is exhausted.
_PROVIDER_DONE = "DONE"


def resolve_max_records(max_records: int | None, caller: str) -> float | None:
    """Turn the caller's `max_records` into the record limit to page up to.

    Returns None when paging is off and `math.inf` for every record.
    """
    if max_records is None:
        return None
    if isinstance(max_records, bool) or not isinstance(max_records, int):
        raise ValueError(f"max_records must be a positive integer or -1 for {caller}")
    if max_records == _ALL_RECORDS:
        return math.inf
    if max_records <= 0:
        raise ValueError(f"max_records must be a positive integer or -1 for {caller}")
    return max_records


def _is_token_exhausted(token: str) -> bool:
    """A page token is base64url JSON; the connector marks the end of the list in it."""
    try:
        padded = token + "=" * (-len(token) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, binascii.Error):
        # An unreadable token is still a usable token: only a decodable one can
        # say the list is done.
        if _unreadable_token_warning.first_time():
            logger.warning(
                "execute_activity: page token could not be decoded, "
                "treating it as a next page"
            )
        return False
    if not isinstance(decoded, dict):
        return False
    provider_next_page = decoded.get("providerNextPage")
    return (
        isinstance(provider_next_page, str)
        and provider_next_page.upper() == _PROVIDER_DONE
    )


def extract_page(headers: Mapping[str, str], body: Any) -> ExecutePage | None:
    """Read the paging state of a list response.

    Returns the paging state when the connector has more records, otherwise
    None: the response is not a paged list, or the connector reported its last
    page.
    """
    has_more = header_value(headers, HAS_MORE_HEADER)
    next_page_token = header_value(headers, NEXT_PAGE_TOKEN_HEADER)
    if (
        (has_more or "").lower() != "true"
        or not next_page_token
        or not isinstance(body, list)
    ):
        return None
    if _is_token_exhausted(next_page_token):
        return None
    return ExecutePage(has_more=True, next_page_token=next_page_token)


def strip_pagination_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Drop the paging headers, for a result whose pages were already gathered."""
    dropped = (HAS_MORE_HEADER, NEXT_PAGE_TOKEN_HEADER)
    return {key: value for key, value in headers.items() if key.lower() not in dropped}


def to_activity_result(result: ExecuteResult) -> ExecuteActivityResult:
    """Add the paging state to a single-page result when the connector reported one."""
    return ExecuteActivityResult(
        **result.model_dump(), page=extract_page(result.headers, result.body)
    )


def next_page_request(request: ExecuteRequest, page: ExecutePage) -> ExecuteRequest:
    """The request for the page a token points to."""
    params = dict(request.params or {})
    params[NEXT_PAGE_PARAM] = page.next_page_token
    return replace(request, params=params)


def needs_paging(method: str, max_records: float | None, first: ExecuteResult) -> bool:
    """True when `max_records` asks the call to follow the connector's pages."""
    return (
        max_records is not None
        and method == "GET"
        and first.ok
        and isinstance(first.body, list)
    )


def page_to_follow(
    page: ExecutePage, seen_tokens: set[str], followed: int
) -> tuple[bool, ExecutePage | None]:
    """Decide whether a call that gathers pages follows this one.

    Paging stops when the connector hands back a token it already issued, or
    after `MAX_FOLLOWED_PAGES` pages, so a connector that never ends its list
    cannot keep the call running.

    Returns whether to follow the page, and the page the result should report:
    None for a repeated token, which leads back to a page already read.
    """
    if page.next_page_token in seen_tokens:
        logger.warning(
            "execute_activity: the connector repeated a page token, paging stopped"
        )
        return False, None
    if followed >= MAX_FOLLOWED_PAGES:
        logger.warning(
            "execute_activity: paging stopped after %d pages, "
            "continue from page.next_page_token",
            MAX_FOLLOWED_PAGES,
        )
        return False, page
    seen_tokens.add(page.next_page_token)
    return True, page


def gathered_result(
    first: ExecuteResult,
    last: ExecuteResult,
    records: list[Any],
    max_records: float,
    followed: int,
    page: ExecutePage | None,
) -> ExecuteActivityResult:
    """The result of a call that followed pages: every record gathered, as one list.

    `page` is the paging state left when the call stopped. When records remain
    past the ones returned, it hands the caller the token to continue from.
    """
    if followed == 0 and len(records) <= max_records:
        return to_activity_result(first)
    limit = len(records) if max_records == math.inf else int(max_records)
    return ExecuteActivityResult(
        ok=last.ok,
        status=last.status,
        status_text=last.status_text,
        body=records[:limit],
        headers=strip_pagination_headers(last.headers),
        page=page,
    )


class PageGathering:
    """The state of one `execute_activity` call across the connector's pages.

    Holds the first response and decides what the call sends next, so the
    synchronous and asynchronous forms share one loop: ask `next_request` for
    the page to fetch, hand its response to `add`, and read `result` when
    `next_request` returns None.
    """

    def __init__(
        self,
        request: ExecuteRequest,
        first: ExecuteResult,
        max_records: float | None,
        on_v4: bool,
    ) -> None:
        """Start from the first response of the call."""
        self._request = request
        self._first = first
        self._last = first
        self._limit = max_records
        self._records: list[Any] = []
        self._seen_tokens: set[str] = set()
        self._followed = 0
        self._page: ExecutePage | None = None
        self._done: ExecuteActivityResult | None = None

        if on_v4:
            self._done = to_v4_activity_result(first)
        elif max_records is None or not needs_paging(
            request.method, max_records, first
        ):
            self._done = to_activity_result(first)
        else:
            self._records = list(first.body)
            self._page = extract_page(first.headers, first.body)

    def next_request(self) -> ExecuteRequest | None:
        """The request for the next page, or None when the call is finished."""
        if self._done is not None or self._limit is None or self._page is None:
            return None
        if len(self._records) >= self._limit:
            return None
        follow, self._page = page_to_follow(
            self._page, self._seen_tokens, self._followed
        )
        if not follow or self._page is None:
            return None
        return next_page_request(self._request, self._page)

    def add(self, following: ExecuteResult) -> None:
        """Take in the response to the request `next_request` returned."""
        if not following.ok:
            # A page that fails is the result, so the caller sees the failure
            self._done = to_activity_result(following)
            return
        self._followed += 1
        self._last = following
        if isinstance(following.body, list):
            self._records.extend(following.body)
        self._page = extract_page(following.headers, following.body)

    def result(self) -> ExecuteActivityResult:
        """The result of the call, once `next_request` returned None."""
        if self._done is not None:
            return self._done
        assert self._limit is not None
        return gathered_result(
            self._first,
            self._last,
            self._records,
            self._limit,
            self._followed,
            self._page,
        )
