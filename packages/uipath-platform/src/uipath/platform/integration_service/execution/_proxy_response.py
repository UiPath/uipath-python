"""The version 3 HTTP passthrough: its request body and its answer."""

import io
import json
from typing import Any, Dict, Optional

from ..execution_types import (
    ExecuteHttpResult,
    ExecuteResult,
)


def _is_binary_body(body: Any) -> bool:
    """True for bytes or a file, which JSON cannot carry."""
    return isinstance(body, (bytes, bytearray, memoryview, io.IOBase))


def serialize_vendor_body(body: Any, caller: str) -> Optional[str]:
    """The vendor body as the string Integration Service takes.

    A string is sent as is, anything else as JSON. Bytes and files are refused.
    """
    if body is None or isinstance(body, str):
        return body
    if _is_binary_body(body):
        raise ValueError(
            f"{caller} cannot send a binary or file body; "
            "pass a string, or a value to send as JSON"
        )
    return json.dumps(body)


def build_proxy_body(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]],
    query_params: Optional[Dict[str, str]],
    body: Optional[str],
) -> Dict[str, Any]:
    """The request the version 3 passthrough accepts for one vendor call.

    `body` is the vendor body already serialized by `serialize_vendor_body`.
    """
    payload: Dict[str, Any] = {"method": method, "url": url}
    if headers is not None:
        payload["headers"] = headers
    if query_params is not None:
        payload["query"] = query_params
    if body is not None:
        payload["body"] = body
    return payload


def unwrap_proxy_response(result: ExecuteResult) -> ExecuteHttpResult:
    """Turn the answer to a version 3 passthrough call into the vendor's response.

    Integration Service answers 200 whatever the vendor said and reports the
    vendor's status, headers and body inside the response body. When the call
    never reached the vendor (the answer is not 2xx, or carries no vendor
    status), the Integration Service response is returned as is.
    """
    envelope = result.body
    if (
        not result.ok
        or not isinstance(envelope, dict)
        or not _is_http_status(envelope.get("code"))
    ):
        return ExecuteHttpResult(**result.model_dump(), is_vendor_error=False)

    code = int(envelope["code"])
    ok = 200 <= code < 300
    status_text = envelope.get("statusText")
    body = envelope.get("body")
    return ExecuteHttpResult(
        ok=ok,
        status=code,
        status_text=status_text if isinstance(status_text, str) else "",
        # The parsed body wins; `rawStringBody` carries a vendor body that is not
        # JSON. With no raw body the parsed one stands, so a vendor's JSON `null`
        # stays None.
        body=body if body is not None else envelope.get("rawStringBody"),
        headers=_to_header_record(envelope.get("headers")),
        is_vendor_error=not ok,
    )


def _is_http_status(code: Any) -> bool:
    """A vendor status is a whole number from 100 to 599.

    Any other `code` is not a vendor response.
    """
    if isinstance(code, bool) or not isinstance(code, (int, float)):
        return False
    return float(code).is_integer() and 100 <= code <= 599


def _to_header_record(value: Any) -> Dict[str, str]:
    """The vendor's headers as a flat record with lowercase names.

    A header sent more than once arrives as a list and is joined with `, `.
    """
    if not isinstance(value, dict):
        return {}
    headers: Dict[str, str] = {}
    for name, entry in value.items():
        if entry is None:
            continue
        if isinstance(entry, list):
            headers[str(name).lower()] = ", ".join(str(item) for item in entry)
        else:
            headers[str(name).lower()] = str(entry)
    return headers
