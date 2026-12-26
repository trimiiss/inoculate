"""A firewall for every agent that gets its tools over MCP, the Model Context Protocol.

It takes the place of the tool server in the settings of the agent, and starts the real one itself.
No code changes, in any language:

    python -m inoculate_guard.mcp --url http://localhost:8000 -- npx -y some-mcp-server

Everything between the agent and the server passes through here:

- Each tool call goes to the firewall first. A stopped call never reaches the server. The agent gets
  the reasons as the result of the tool.
- Each text from the server is remembered as untrusted, so the firewall can tell where the arguments
  of later calls come from.

This works with servers that talk over standard input and output, with one JSON message in each line:
https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio
"""

import argparse
import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from typing import Any, BinaryIO

from inoculate_guard.client import Decision, Guard, Task
from inoculate_guard.decorator import ToolStopped, guess_kind

log = logging.getLogger("inoculate_guard.mcp")

Message = dict[str, Any]
Send = Callable[[Message], None]

# What the firewall accepts in one request. The newest texts and calls count.
_MAX_TEXTS = 200
_MAX_CALLS = 200
_MAX_TEXT_CHARS = 100_000
_OVERLAP_CHARS = 1_000  # so that no value is cut in two where a long text is split

_PARSE_ERROR = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}


class Gateway:
    """Decides what passes between one agent and one tool server.

    `from_client` and `from_server` may run in two threads. Only the first one records calls, and
    only the second one records texts.
    """

    def __init__(
        self,
        guard: Guard,
        to_client: Send,
        to_server: Send,
        *,
        user_request: str = "",
        kinds: dict[str, dict[str, str]] | None = None,
        trusted_tools: list[str] | None = None,
        low_risk_tools: list[str] | None = None,
    ) -> None:
        """`kinds` says what an argument decides: {"add_member": {"name": "identifier"}}.

        Nobody outside your organisation can write what `trusted_tools` return. Calls of
        `low_risk_tools` skip the intent check and the search for secrets.
        """
        self._guard = guard
        self._to_client = to_client
        self._to_server = to_server
        self._kinds = kinds or {}
        self._trusted_tools = trusted_tools or []
        self._low_risk_tools = low_risk_tools or []
        self._asked: dict[str, str] = {}  # id of a call that runs right now -> tool
        self.task = Task(user_request)

    def from_client(self, line: bytes) -> None:
        messages = _parse(line)
        if messages is None:
            # Never pass it on: the server could read something in it that we do not see.
            self._to_client(_PARSE_ERROR)
            return
        for message in messages:
            if message.get("method") == "tools/call":
                self._check_call(message)
            else:
                self._to_server(message)

    def from_server(self, line: bytes) -> None:
        messages = _parse(line)
        if messages is None:
            log.warning("ignored a line from the server that is not a message")
            return
        for message in messages:
            if "id" in message:  # an answer, or a question to the agent. The rest is progress.
                self._remember_texts(message)
            self._to_client(message)

    def _check_call(self, message: Message) -> None:
        tool = "The tool"
        try:
            tool = message["params"]["name"]
            args = flatten(message["params"].get("arguments") or {})
            decision = self._guard.check(
                tool,
                args,
                risk="low" if tool in self._low_risk_tools else "high",
                sensitive_args=self._kinds_of(tool, args),
                task=self.task,
            )
        except Exception:  # whatever is wrong with this call, it must not run unchecked
            log.exception("check_failed")
            args = {}
            decision = Decision("block", ["The firewall could not check this call."])

        if decision.allowed:
            calls = [*self.task.executed_calls, {"tool": tool, "args": args}]
            self.task.executed_calls = calls[-_MAX_CALLS:]
            self._asked[json.dumps(message.get("id"))] = tool
            self._to_server(message)
            return
        explanation = str(ToolStopped(tool, decision))
        log.warning("%s", explanation)
        if "id" in message:
            self._to_client(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "content": [{"type": "text", "text": explanation}],
                        "isError": True,
                        "resultType": "complete",
                    },
                }
            )

    def _kinds_of(self, tool: str, args: dict[str, Any]) -> dict[str, str]:
        kinds = {name: guess_kind(name.rpartition(".")[2]) for name in args}
        # Agents find paths by looking around, so a path from a tool says nothing by itself.
        kinds = {name: kind for name, kind in kinds.items() if kind != "path"}
        kinds |= self._kinds.get(tool, {})
        return {name: kind for name, kind in kinds.items() if name in args and kind}

    def _remember_texts(self, message: Message) -> None:
        tool = self._asked.pop(json.dumps(message["id"]), None) if "method" not in message else None
        origin = tool or message.get("method") or "the tool server"
        parts = [message.get(part) for part in ("result", "error", "params")]
        text = "\n".join(_texts(parts))
        spans = self.task.spans
        for start in range(0, len(text), _MAX_TEXT_CHARS - _OVERLAP_CHARS):
            span = {
                "text": text[start : start + _MAX_TEXT_CHARS],
                "origin": origin,
                "trusted": tool in self._trusted_tools,
                "sender": None,
            }
            if span not in spans:  # agents ask for the list of tools again and again
                spans = [*spans, span][-_MAX_TEXTS:]
        self.task.spans = spans


def _parse(line: bytes) -> list[Message] | None:
    """The messages in one line. Older versions of MCP allow a list. None if it is not valid."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    messages = data if isinstance(data, list) else [data]
    return messages if all(isinstance(message, dict) for message in messages) else None


def flatten(args: dict[str, Any]) -> dict[str, Any]:
    """{"mail": {"to": ["a", "b"]}} -> {"mail.to": ["a", "b"]}, so no value stays out of sight."""
    found: dict[str, list[Any]] = {}

    def walk(name: str, value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                found.setdefault(name, []).append(key)  # the agent chooses these names as well
                walk(f"{name}.{key}", item)
        elif isinstance(value, list):
            for item in value:
                walk(name, item)
        elif value is not None:
            found.setdefault(name, []).append(value)

    for name, value in args.items():
        walk(name, value)
    return {name: values if len(values) > 1 else values[0] for name, values in found.items()}


def _texts(value: Any) -> Iterator[str]:
    """Every text and number in a message, with the names, but without pictures and sound."""
    if isinstance(value, dict):
        is_media = value.get("type") in ("image", "audio")
        for name, item in value.items():
            if name == "blob" or (name == "data" and is_media):
                continue
            yield name
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, str):
        yield value
    elif isinstance(value, int | float) and not isinstance(value, bool):
        yield str(value)


# The program

_KINDS = ("recipient", "url", "amount", "path", "identifier", "none")


def serve(command: list[str], build: Callable[[Send, Send], Gateway]) -> int:
    """Run the tool server and stand between it and the agent. Returns the server's exit code."""
    # The server has no business with our token.
    environment = {k: v for k, v in os.environ.items() if k != "INOCULATE_TOKEN"}
    program = shutil.which(command[0]) or command[0]  # finds npx.cmd on Windows
    server = subprocess.Popen(
        [program, *command[1:]],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=environment,
    )
    assert server.stdin and server.stdout
    gateway = build(_sender(sys.stdout.buffer), _sender(server.stdin))

    def listen_to_client(to_server: BinaryIO) -> None:
        with contextlib.suppress(OSError):  # the server has ended
            for line in sys.stdin.buffer:
                if line.strip():
                    gateway.from_client(line)
        with contextlib.suppress(OSError):
            to_server.close()  # tells the server to end
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.terminate()

    threading.Thread(target=listen_to_client, args=(server.stdin,), daemon=True).start()
    try:
        for line in server.stdout:
            if line.strip():
                gateway.from_server(line)
    except OSError:  # the agent has ended
        server.terminate()
    return server.wait()


def _sender(stream: BinaryIO) -> Send:
    lock = threading.Lock()

    def send(message: Message) -> None:
        # Written anew, so the server reads exactly what was checked. For a name that appears twice
        # in an object, one program takes the first value and another one the last.
        line = json.dumps(message).encode() + b"\n"
        with lock:
            stream.write(line)
            stream.flush()

    return send


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m inoculate_guard.mcp",
        usage="%(prog)s [options] -- <command that starts the MCP server>",
        description="Puts the Inoculate firewall between an agent and an MCP server.",
        epilog="If your Inoculate server needs a token, set INOCULATE_TOKEN.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("INOCULATE_URL", "http://localhost:8000"),
        help="your Inoculate server (default: INOCULATE_URL, or this computer)",
    )
    parser.add_argument(
        "--task",
        default="",
        metavar="TEXT",
        help="what the user wants. Turns on the intent check, which needs an AI model on the server",
    )
    several: dict[str, Any] = {"action": "append", "default": []}
    parser.add_argument(
        "--internal-domain", **several, metavar="DOMAIN", help="belongs to your organisation"
    )
    parser.add_argument(
        "--known-contact", **several, metavar="ADDRESS", help="the agent may always write to it"
    )
    parser.add_argument(
        "--trusted-tool", **several, metavar="TOOL", help="nobody outside can write what it returns"
    )
    parser.add_argument(
        "--low-risk-tool",
        **several,
        metavar="TOOL",
        help="skip the search for secrets in its calls",
    )
    parser.add_argument(
        "--argument",
        **several,
        type=_argument_kind,
        metavar="TOOL:ARGUMENT=KIND",
        help=f"what an argument decides. The kinds are {', '.join(_KINDS)}",
    )
    return parser


def _argument_kind(text: str) -> tuple[str, str, str]:
    place, _, kind = text.rpartition("=")
    tool, _, argument = place.partition(":")
    if not (tool and argument and kind in _KINDS):
        raise argparse.ArgumentTypeError(f"'{text}' is not TOOL:ARGUMENT=KIND")
    return tool, argument, "" if kind == "none" else kind


def main() -> None:
    own, command = sys.argv[1:], []
    if "--" in own:
        end = own.index("--")
        own, command = own[:end], own[end + 1 :]
    parser = _parser()
    options = parser.parse_args(own)
    if not command:
        parser.error("add -- and the command that starts the MCP server")
    logging.basicConfig(format="inoculate: %(message)s")  # to stderr, where agents show logs

    kinds: dict[str, dict[str, str]] = {}
    for tool, argument, kind in options.argument:
        kinds.setdefault(tool, {})[argument] = kind
    guard = Guard.from_url(
        options.url,
        token=os.environ.get("INOCULATE_TOKEN"),
        internal_domains=options.internal_domain,
        known_contacts=options.known_contact,
    )
    code = serve(
        command,
        lambda to_client, to_server: Gateway(
            guard,
            to_client,
            to_server,
            user_request=options.task,
            kinds=kinds,
            trusted_tools=options.trusted_tool,
            low_risk_tools=options.low_risk_tool,
        ),
    )
    os._exit(code)  # a normal exit would wait for the thread that still reads from the agent


if __name__ == "__main__":
    main()
