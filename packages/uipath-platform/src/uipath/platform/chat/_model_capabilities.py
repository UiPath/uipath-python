"""Per-model parameter support, resolved from the LLM Gateway discovery API.

Newer models reject parameters that older ones accept: passing `temperature` to
a model that dropped it fails the whole request with HTTP 400. The gateway
publishes these constraints per model under `modelDetails`, so callers can strip
the parameter instead of guessing from the model name.

Discovery doesn't flag every model (BYO deployments, Automation Suite gateways,
models newer than the gateway's catalogue), so a 400 saying `temperature` is
unsupported or deprecated is also learnt from: the request is sent again without
it, and the model is remembered for that gateway and AgentHub config. The same goes
for a 400 saying function tools need `reasoning_effort` "none".
"""

import logging
import re
from typing import Any

from ..common._base_service import BaseService
from ..common._endpoints_manager import EndpointManager
from ..common._models import Endpoint
from ..constants import HEADER_AGENTHUB_CONFIG
from ..errors import EnrichedException

logger = logging.getLogger(__name__)

CacheKey = tuple[str, str | None]

# One fetch per (base_url, agenthub_config); an empty mapping caches "couldn't read
# discovery". Deliberately unlocked: a racing duplicate GET is cheaper than an
# asyncio.Lock pinned to whichever event loop touched it first.
_model_details: dict[CacheKey, dict[str, dict[str, Any]]] = {}

# Models that rejected a forced tool call, keyed like `_rejects_temperature`.
_rejects_forced_tool_choice: dict[CacheKey, set[str]] = {}

# Models that rejected `temperature`, per (base_url, agenthub_config) like discovery:
# a rejection seen through one tenant's gateway must not change another's requests.
_rejects_temperature: dict[CacheKey, set[str]] = {}

# Models that rejected function tools unless reasoning is off, keyed the same way.
_rejects_reasoning_with_tools: dict[CacheKey, set[str]] = {}

# What providers say when a model refuses the parameter itself, e.g. Azure's
# "Unsupported value: 'temperature' does not support 0", Anthropic's
# "`temperature` is deprecated for this model", or LiteLLM's "azure does not
# support parameters: ['temperature']" and "gpt-5 models don't support
# temperature=0.0". Deliberately narrow: an
# out-of-range value ("Invalid 'temperature': decimal above maximum value") or a
# body that merely quotes the word must still raise.
_UNSUPPORTED_TEMPERATURE = re.compile(
    r"temperature\W{0,3}\s+(?:is\s+)?(?:deprecated|not supported|unsupported)"
    r"|unsupported (?:value|parameter)\W{1,4}temperature"
    r"|does not support parameters:\s*\[[^\]]*\btemperature\b"
    r"|don.?t support temperature\s*=",
    re.IGNORECASE,
)

# OpenAI and Azure on /v1/chat/completions, also when no reasoning_effort was sent.
_REASONING_WITH_TOOLS = re.compile(
    r"function tools with reasoning_effort are not supported", re.IGNORECASE
)

_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")


async def should_skip_temperature(
    service: BaseService, model: str, agenthub_config: str | None
) -> bool:
    """Whether `model` rejects the `temperature` parameter.

    Args:
        service: Service used to call discovery; supplies base URL and auth.
        model: Model name as sent to the gateway.
        agenthub_config: AgentHub config scoping which models are visible.

    Returns:
        True when the model already rejected temperature in this process, or
        discovery explicitly reports it skips temperature. Unknown models,
        unreachable discovery, and any unexpected failure return False, leaving
        the caller's request untouched.
    """
    if model in _rejects_temperature.get(_cache_key(service, agenthub_config), ()):
        return True

    return await _is_flagged(service, model, agenthub_config, "shouldSkipTemperature")


async def should_skip_forced_tool_choice(
    service: BaseService, model: str, agenthub_config: str | None
) -> bool:
    """Whether `model` rejects a required or specific `tool_choice`.

    True when discovery says so or the model already refused one in this process.
    """
    key = _cache_key(service, agenthub_config)
    if model in _rejects_forced_tool_choice.get(key, ()):
        return True
    return await _is_flagged(
        service, model, agenthub_config, "shouldSkipForcedToolChoice"
    )


def remember_forced_tool_choice_refusal(
    service: BaseService, model: str, agenthub_config: str | None
) -> None:
    """Skip a forced tool call for `model` from now on, for this gateway and config."""
    key = _cache_key(service, agenthub_config)
    _rejects_forced_tool_choice.setdefault(key, set()).add(model)


async def _is_flagged(
    service: BaseService, model: str, agenthub_config: str | None, flag: str
) -> bool:
    try:
        details = await _details_for(service, model, agenthub_config)
    except Exception as e:
        logger.warning(
            "Could not resolve parameter support for model %s (%s); "
            "sending model parameters unchanged",
            model,
            e,
        )
        return False

    return bool(details.get(flag, False))


async def _details_for(
    service: BaseService, model: str, agenthub_config: str | None
) -> dict[str, Any]:
    key = _cache_key(service, agenthub_config)

    if key not in _model_details:
        _model_details[key] = await _fetch_model_details(service, agenthub_config)

    return _model_details[key].get(model, {})


async def _fetch_model_details(
    service: BaseService, agenthub_config: str | None
) -> dict[str, dict[str, Any]]:
    headers = {HEADER_AGENTHUB_CONFIG: agenthub_config} if agenthub_config else {}
    endpoint = Endpoint("/" + EndpointManager.get_discovery_endpoint())

    try:
        response = await service.request_async("GET", endpoint, headers=headers)
        models = response.json()
    except Exception as e:
        # Falling back to the caller's parameters is the pre-existing behaviour;
        # failing the LLM call because discovery is down would be worse.
        logger.warning(
            "LLM Gateway discovery unavailable (%s); sending model parameters unchanged",
            e,
        )
        return {}

    if not isinstance(models, list):
        logger.warning("Unexpected LLM Gateway discovery payload; expected a list")
        return {}

    return {
        model["modelName"]: model.get("modelDetails") or {}
        for model in models
        if isinstance(model, dict) and model.get("modelName")
    }


def _unescaped(body: str) -> str:
    r"""`body` with JSON `\uXXXX` escapes undone, at any nesting depth.

    The gateway sends quotes escaped (`\u0027temperature\u0027`), which the
    pattern would otherwise never see.
    """
    return _UNICODE_ESCAPE.sub(lambda m: chr(int(m[1], 16)), body)


def _cache_key(service: BaseService, agenthub_config: str | None) -> CacheKey:
    return (service._config.base_url, agenthub_config)


def drop_rejected_temperature(
    error: Exception, model: str, request_body: dict[str, Any]
) -> bool:
    """Remove `temperature` from `request_body` if `error` says the model rejected it.

    Nothing is remembered yet: call `remember_rejected_temperature` once the
    request without it succeeds, so a 400 that only looked like a refusal can't
    change later requests.

    Args:
        error: What sending `request_body` raised.
        model: Model name as sent to the gateway.
        request_body: The request that failed; changed in place.

    Returns:
        True when `temperature` was removed and the request should be sent again.
        A request without `temperature` never qualifies, so a resend happens at
        most once.
    """
    if (
        "temperature" not in request_body
        or not isinstance(error, EnrichedException)
        or error.status_code != 400
        or not _UNSUPPORTED_TEMPERATURE.search(_unescaped(error._response_body or ""))
    ):
        return False

    logger.warning(
        "Model %s rejected the temperature parameter; sending again without it",
        model,
    )
    del request_body["temperature"]
    return True


def remember_rejected_temperature(
    service: BaseService, model: str, agenthub_config: str | None
) -> None:
    """Skip `temperature` for `model` from now on, for this gateway and config.

    Args:
        service: Service that sent the request; its base URL scopes what is learnt.
        model: Model name as sent to the gateway.
        agenthub_config: AgentHub config the request was sent with.
    """
    _rejects_temperature.setdefault(_cache_key(service, agenthub_config), set()).add(
        model
    )


def rejects_reasoning_with_tools(
    service: BaseService, model: str, agenthub_config: str | None
) -> bool:
    """Whether `model` already refused function tools with reasoning on."""
    return model in _rejects_reasoning_with_tools.get(
        _cache_key(service, agenthub_config), ()
    )


def turn_off_rejected_reasoning(
    error: Exception, model: str, request_body: dict[str, Any]
) -> bool:
    """Set `reasoning_effort` to "none" if `error` says tools need that.

    Like `drop_rejected_temperature`, it changes `request_body` in place, returns
    whether to send it again, and qualifies at most once per request.
    """
    if (
        request_body.get("reasoning_effort") == "none"
        or not isinstance(error, EnrichedException)
        or error.status_code != 400
        or not _REASONING_WITH_TOOLS.search(error._response_body or "")
    ):
        return False

    logger.warning(
        "Model %s rejected function tools with reasoning on; sending again with it off",
        model,
    )
    request_body["reasoning_effort"] = "none"
    return True


def remember_rejected_reasoning_with_tools(
    service: BaseService, model: str, agenthub_config: str | None
) -> None:
    """Turn reasoning off for `model` when it gets tools, for this gateway and config."""
    _rejects_reasoning_with_tools.setdefault(
        _cache_key(service, agenthub_config), set()
    ).add(model)


def _reset_cache() -> None:
    """Clear the discovery cache and the learnt rejections. For tests."""
    _model_details.clear()
    _rejects_forced_tool_choice.clear()
    _rejects_temperature.clear()
    _rejects_reasoning_with_tools.clear()
