"""The `@guarded` and `@reads` decorators."""

import asyncio
import functools
import inspect
import re
from collections.abc import Callable
from typing import Any, TypeVar, cast

from inoculate_guard.client import Decision, Guard

F = TypeVar("F", bound=Callable[..., Any])

# Asked when the firewall wants a person to decide. Returns True to let the call run.
Approver = Callable[[str, dict[str, Any], Decision], bool]

_KINDS_BY_NAME = {
    "recipient": ("to", "cc", "bcc", "recipient", "recipients", "email", "address"),
    "url": ("url", "uri", "link", "endpoint", "webhook"),
    "amount": ("amount", "total", "price", "sum"),
    "path": ("path", "file", "filename", "attachment", "attachments"),
}
# "recipientEmail" and "webhook_url" are clear too. "valid_to" and "email_body" are something else.
_CLEAR_LAST_WORDS = ("recipient", "recipients", "email", "url", "uri", "webhook", "amount")
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+")
_CONTENT_NAMES = ("body", "text", "content", "message", "subject", "html")


class ToolStopped(Exception):
    """The call did not run. `str(error)` is safe to give back to the agent."""

    def __init__(self, tool: str, decision: Decision) -> None:
        super().__init__(f"{tool} was not executed: {' '.join(decision.reasons)}")
        self.tool = tool
        self.decision = decision


class ToolBlocked(ToolStopped):
    pass


class ApprovalRequired(ToolStopped):
    pass


def guarded(
    guard: Guard,
    *,
    risk: str = "high",
    sensitive_args: list[str] | dict[str, str] | None = None,
    approve: Approver | None = None,
    raise_errors: bool = True,
) -> Callable[[F], F]:
    """Check every call of a tool function before it runs.

    A stopped call raises `ToolStopped`. Some agent frameworks hide the text of exceptions from
    the agent. With `raise_errors=False` the tool returns the explanation instead.

    `sensitive_args` are the arguments that decide where data or money goes. Their kind is guessed
    from the name; pass a dict to set it: {"iban": "identifier", "owner": "recipient"}. The kinds
    are recipient, url, amount, path and identifier.
    """
    kinds = sensitive_args if isinstance(sensitive_args, dict) else _guess(sensitive_args or [])

    def decorate(function: F) -> F:
        name = function.__name__
        signature = inspect.signature(function)

        def bind(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            return dict(bound.arguments)

        def check(call_args: dict[str, Any]) -> None:
            decision = guard.check(name, call_args, risk=risk, sensitive_args=kinds)
            if decision.allowed:
                return
            if decision.action == "require_human":
                if approve and approve(name, call_args, decision):
                    return
                raise ApprovalRequired(name, decision)
            raise ToolBlocked(name, decision)

        if inspect.iscoroutinefunction(function):

            @functools.wraps(function)
            async def run_async(*args: Any, **kwargs: Any) -> Any:
                call_args = bind(args, kwargs)
                try:
                    await asyncio.to_thread(check, call_args)
                except ToolStopped as stopped:
                    if raise_errors:
                        raise
                    return str(stopped)
                result = await function(*args, **kwargs)
                guard.record_execution(name, call_args)
                return result

            return cast(F, run_async)

        @functools.wraps(function)
        def run(*args: Any, **kwargs: Any) -> Any:
            call_args = bind(args, kwargs)
            try:
                check(call_args)
            except ToolStopped as stopped:
                if raise_errors:
                    raise
                return str(stopped)
            result = function(*args, **kwargs)
            guard.record_execution(name, call_args)
            return result

        return cast(F, run)

    return decorate


def reads(guard: Guard, *, trusted: bool = False) -> Callable[[F], F]:
    """Record what a tool returns as content that the agent has read.

    Put it on every tool that brings text into the agent's context. Everything counts as untrusted
    unless you say otherwise. Outside of `guard.task()` it does nothing.
    """

    def decorate(function: F) -> F:
        name = function.__name__

        def record(result: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
            if task := guard.current_task:
                shown = ", ".join(str(value) for value in (*args, *kwargs.values()))
                task.add_content(str(result), origin=f"{name}({shown})", trusted=trusted)

        if inspect.iscoroutinefunction(function):

            @functools.wraps(function)
            async def run_async(*args: Any, **kwargs: Any) -> Any:
                result = await function(*args, **kwargs)
                record(result, args, kwargs)
                return result

            return cast(F, run_async)

        @functools.wraps(function)
        def run(*args: Any, **kwargs: Any) -> Any:
            result = function(*args, **kwargs)
            record(result, args, kwargs)
            return result

        return cast(F, run)

    return decorate


def _guess(names: list[str]) -> dict[str, str]:
    kinds = {}
    for name in names:
        if name.lower() in _CONTENT_NAMES:
            continue  # content is always checked for secrets, and does not decide a destination
        kinds[name] = guess_kind(name) or "identifier"
    return kinds


def guess_kind(name: str) -> str | None:
    """What an argument with this name decides, or None if the name does not tell."""
    last_word = "".join(_WORD.findall(name)[-1:]).lower()
    for word in (name.lower(), last_word if last_word in _CLEAR_LAST_WORDS else ""):
        for kind, known in _KINDS_BY_NAME.items():
            if word in known:
                return kind
    return None
