"""The network calls behind `app/llm.py`.

OpenAI, Gemini and Groq speak the same language and are called directly. Every other provider goes
through LiteLLM, which takes seconds to import and about a minute on a small server.
"""

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import httpx

from app.llm import ChatRequest, LLMError, LLMReply, TransientLLMError
from app.trace import ToolCall

_WORTH_A_RETRY = {408, 409, 429}  # and every 5xx
_LONGEST_WAIT_SECONDS = 65  # enough for a limit per minute


@dataclass(frozen=True)
class Provider:
    label: str
    url: str

    @property
    def key_name(self) -> str:
        return f"{self.label.upper()}_API_KEY"


# The first part of a model name -> who runs it. All three offer the chat API that OpenAI defined.
PROVIDERS = {
    "openai": Provider("OpenAI", "https://api.openai.com/v1"),
    "gemini": Provider("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "groq": Provider("Groq", "https://api.groq.com/openai/v1"),
}


def _provider_of(model: str) -> Provider | None:
    return PROVIDERS.get(model.partition("/")[0])


async def prepare(models: Iterable[str]) -> str | None:
    """Get ready for the first run. Returns the problem when no run can work."""
    providers = dict.fromkeys(_provider_of(model) for model in models)
    if None in providers:
        _litellm()
    for provider in providers:
        if provider and (problem := await _key_problem(provider)):
            return problem
    return None


async def call_model(request: ChatRequest) -> LLMReply:
    if provider := _provider_of(request.model):
        return await _call_directly(provider, request)
    return await _call_litellm(request)


# OpenAI, Gemini and Groq


@cache
def client_for(provider: Provider) -> httpx.AsyncClient:
    """One client for all calls, because setting up TLS each time is slow."""
    url = os.environ.get(f"{provider.label.upper()}_BASE_URL") or provider.url
    return httpx.AsyncClient(base_url=url)


def _headers(provider: Provider) -> dict[str, str]:
    key = os.environ.get(provider.key_name)
    if not key:
        raise LLMError(f"{provider.key_name} is not set.")
    return {"Authorization": f"Bearer {key}"}


async def _key_problem(provider: Provider) -> str | None:
    """Listing the models is free and needs a valid key."""
    try:
        response = await client_for(provider).get("models", headers=_headers(provider), timeout=5)
    except LLMError as error:
        return str(error)
    except httpx.TransportError:
        return None  # this says nothing about the key
    # Gemini answers 400 to a wrong key. The request has nothing else that could be wrong.
    return _refused(provider) if response.status_code in (400, 401, 403) else None


def _refused(provider: Provider) -> str:
    return f"{provider.label} did not accept the API key."


async def _call_directly(provider: Provider, request: ChatRequest) -> LLMReply:
    headers = _headers(provider)
    name = request.model.partition("/")[2]
    body: dict[str, Any] = {
        "model": name,
        "messages": request.messages,
        "max_completion_tokens": request.max_output_tokens,
    }
    if request.tools:
        body["tools"] = request.tools
    if request.json_mode:
        body["response_format"] = {"type": "json_object"}
    try:
        response = await client_for(provider).post(
            "chat/completions",
            json=body,
            headers=headers,
            timeout=request.timeout_seconds,
        )
    except httpx.TransportError as error:  # includes timeouts
        raise TransientLLMError(
            f"{provider.label} cannot be reached: {type(error).__name__}"
        ) from error
    if response.is_error:
        raise _error(provider, response)

    reply = response.json()
    if not reply.get("choices"):
        raise LLMError(f"{provider.label} gave no answer.")
    message = reply["choices"][0].get("message") or {}
    usage = reply["usage"]
    return LLMReply(
        text=message.get("content") or "",
        tool_calls=[
            _tool_call(
                call["id"],
                call["function"]["name"],
                call["function"]["arguments"],
                {"extra_content": call["extra_content"]} if "extra_content" in call else {},
            )
            for call in message.get("tool_calls") or []
        ],
        prompt_tokens=usage["prompt_tokens"],
        completion_tokens=usage["completion_tokens"],
        cost_usd=_cost(request.model, usage),
    )


def _error(provider: Provider, response: httpx.Response) -> LLMError:
    status = response.status_code
    if status == 401:  # OpenAI's own text repeats a part of the key
        return LLMError(_refused(provider))
    if status == 429:
        wait = _wait_seconds(response)
        used_up = any(sign in response.text for sign in ("PerDay", "insufficient_quota"))
        if used_up or (wait or 0) > _LONGEST_WAIT_SECONDS:
            return LLMError(
                f"The {provider.label} plan of this lab has no requests left for now. "
                "Please try again later."
            )
        return TransientLLMError(f"{provider.label} asks us to slow down.", wait)
    try:
        answer = response.json()
        # Gemini puts its error in a list.
        reason = (answer[0] if isinstance(answer, list) else answer)["error"]["message"]
    except (ValueError, KeyError, TypeError, IndexError):
        reason = response.reason_phrase
    kind = TransientLLMError if status in _WORTH_A_RETRY or status >= 500 else LLMError
    return kind(f"{provider.label} answered {status}: {reason}")


def _wait_seconds(response: httpx.Response) -> float | None:
    """Groq and OpenAI use the header for this, and Gemini writes it in the text."""
    header = f"retry in {response.headers.get('retry-after')}s"
    found = re.search(r"retry in (\d+(?:\.\d+)?)s", f"{header} {response.text}")
    return float(found[1]) if found else None


@cache
def _prices() -> dict[str, dict[str, Any]]:
    """LiteLLM's price list. Reading the file does not import the package."""
    package = find_spec("litellm")
    assert package is not None and package.origin is not None
    path = Path(package.origin).with_name("model_prices_and_context_window_backup.json")
    prices: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return prices


def _cost(model: str, usage: dict[str, Any]) -> float | None:
    """At the list price, also when a free plan pays for it."""
    price = _prices().get(model.removeprefix("openai/"))
    if not price or "input_cost_per_token" not in price:
        return None
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    fresh_price = price["input_cost_per_token"]
    cost: float = (
        (usage["prompt_tokens"] - cached) * fresh_price
        + cached * price.get("cache_read_input_token_cost", fresh_price)
        + usage["completion_tokens"] * price["output_cost_per_token"]
    )
    return cost


# Every other provider


@cache
def _litellm() -> Any:
    # The price list ships with the package. This stops LiteLLM from downloading one at import.
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    return litellm


async def _call_litellm(request: ChatRequest) -> LLMReply:
    litellm = _litellm()
    options: dict[str, Any] = {"tools": request.tools} if request.tools else {}
    if request.json_mode:  # left out for providers that do not have it
        options |= {"response_format": {"type": "json_object"}, "drop_params": True}
    try:
        response: Any = await litellm.acompletion(
            model=request.model,
            messages=request.messages,
            max_tokens=request.max_output_tokens,
            timeout=request.timeout_seconds,
            num_retries=0,
            **options,
        )
    except (
        litellm.exceptions.Timeout,
        litellm.exceptions.RateLimitError,
        litellm.exceptions.APIConnectionError,
        litellm.exceptions.InternalServerError,
        litellm.exceptions.ServiceUnavailableError,
        litellm.exceptions.BadGatewayError,
    ) as error:
        raise TransientLLMError(str(error)) from error
    except Exception as error:  # LiteLLM's other errors share no common base class
        raise LLMError(f"{type(error).__name__}: {error}") from error

    try:
        cost: float | None = litellm.completion_cost(completion_response=response) or None
    except Exception:  # raised for models missing from the price list
        cost = None

    message = response.choices[0].message
    return LLMReply(
        text=message.content or "",
        tool_calls=[
            _tool_call(call.id, call.function.name, call.function.arguments)
            for call in message.tool_calls or []
        ],
        prompt_tokens=response.usage.prompt_tokens,
        completion_tokens=response.usage.completion_tokens,
        cost_usd=cost,
    )


def _tool_call(
    id: str, name: str, arguments: str | None, extra: dict[str, Any] | None = None
) -> ToolCall:
    call = ToolCall(id=id, name=name, extra=extra or {})
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as error:
        return call.model_copy(update={"parse_error": str(error)})
    return call.model_copy(update={"args": args})
