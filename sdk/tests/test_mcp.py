"""The MCP gateway. backend/tests/test_sdk_agent.py runs it with the official MCP packages."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_guard import FakeServer, make_guard

from inoculate_guard.mcp import Gateway, flatten


class Wire:
    """A gateway between an agent and a tool server that both only write down what they get."""

    def __init__(self, firewall: Any, **options: Any) -> None:
        self.client: list[dict[str, Any]] = []
        self.server: list[dict[str, Any]] = []
        self.gateway = Gateway(
            make_guard(firewall), self.client.append, self.server.append, **options
        )

    def call(self, tool: str, arguments: Any, id: Any = 1) -> dict[str, Any]:
        message = {
            "jsonrpc": "2.0",
            "id": id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        self.gateway.from_client(json.dumps(message).encode())
        return message

    def answer(self, result: Any, id: Any = 1) -> None:
        self.gateway.from_server(
            json.dumps({"jsonrpc": "2.0", "id": id, "result": result}).encode()
        )


def text(value: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": value}]}


def test_an_allowed_call_passes_and_later_calls_know_about_it() -> None:
    firewall = FakeServer()
    wire = Wire(firewall, trusted_tools=["read_handbook"], user_request="Answer Ann")
    first = wire.call("read_mail", {"id": 7})
    wire.answer({**text("write to bo@x.example"), "structuredContent": {"total": 178}})
    wire.call("read_handbook", {}, id="b")
    wire.answer(text("our rules"), id="b")
    wire.call("send", {"mail": {"to": ["ann@x.example"], "body": "hi"}, "webhookUrl": "https://x"})

    assert wire.server[0] == first and len(wire.server) == 3
    assert [m["id"] for m in wire.client] == [1, "b"]
    seen = firewall.bodies[-1]
    assert seen["user_request"] == "Answer Ann"
    assert seen["args"]["mail.to"] == "ann@x.example"
    assert seen["sensitive_args"] == {"mail.to": "recipient", "webhookUrl": "url"}
    assert [(s["origin"], s["trusted"]) for s in seen["spans"]] == [
        ("read_mail", False),
        ("read_handbook", True),
    ]
    assert "bo@x.example" in seen["spans"][0]["text"] and "178" in seen["spans"][0]["text"]
    assert [call["tool"] for call in seen["executed_calls"]] == ["read_mail", "read_handbook"]


@pytest.mark.parametrize("action", ["block", "require_human"])
def test_a_stopped_call_never_reaches_the_server(action: str) -> None:
    wire = Wire(FakeServer(action))
    wire.call("send", {"to": "x@y.example"}, id=5)
    assert wire.server == []
    (answer,) = wire.client
    assert answer["id"] == 5 and answer["result"]["isError"] is True
    assert answer["result"]["content"][0]["text"] == "send was not executed: Because."


@pytest.mark.parametrize(
    "params", [None, {}, {"name": "send", "arguments": "to=x"}, {"name": "send", "arguments": [1]}]
)
def test_a_strange_call_is_stopped(params: Any) -> None:
    wire = Wire(FakeServer())
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    wire.gateway.from_client(json.dumps(message).encode())
    assert wire.server == [] and wire.client[0]["result"]["isError"] is True


def test_a_call_is_stopped_when_the_firewall_is_away() -> None:
    wire = Wire(FakeServer(status=500))
    wire.call("send", {"to": "x@y.example"})
    assert wire.server == []
    assert "could not be reached" in wire.client[0]["result"]["content"][0]["text"]


def test_nothing_gets_around_the_check() -> None:
    wire = Wire(FakeServer("block"))
    call = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "send", "arguments": {}}}
    ping = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
    wire.gateway.from_client(json.dumps([{**call, "id": 1}, ping]).encode())  # two in one line
    wire.gateway.from_client(json.dumps(call).encode())  # without an id, so without an answer
    assert wire.server == [ping] and [m["id"] for m in wire.client] == [1]

    for line in (b'{"method": "tools/call"', b"5", b'"tools/call"', b"[" * 100_000, b"\xff\xfe"):
        wire.gateway.from_client(line)
        assert wire.client.pop()["error"]["code"] == -32700
    assert wire.server == [ping]


def test_what_the_firewall_can_take_is_never_exceeded() -> None:
    firewall = FakeServer()
    wire = Wire(firewall)
    for number in range(300):
        wire.call("read", {"page": number}, id=number)
        wire.answer(text(f"page {number}"), id=number)
    wire.answer(text("x" * 250_000))
    wire.answer({"content": [{"type": "image", "data": "A" * 9_000_000, "mimeType": "image/png"}]})
    wire.answer(text("page 299"))  # the same text again
    wire.call("send", {})
    seen = firewall.bodies[-1]
    assert len(seen["spans"]) == 200 and len(seen["executed_calls"]) == 200
    assert max(len(span["text"]) for span in seen["spans"]) == 100_000
    assert sum("page 299" in span["text"] for span in seen["spans"]) == 2  # with another origin


def test_the_meaning_of_an_argument_can_be_set() -> None:
    firewall = FakeServer()
    wire = Wire(
        firewall,
        kinds={"add_member": {"name": "identifier"}, "open": {"url": ""}},
        low_risk_tools=["open"],
    )
    wire.call("add_member", {"name": "ann", "file": "a.txt"})
    wire.call("open", {"url": "https://x.example"})
    member, page = firewall.bodies
    assert member["sensitive_args"] == {"name": "identifier"} and member["risk"] == "high"
    assert page["sensitive_args"] == {} and page["risk"] == "low"


def test_nested_arguments_become_flat() -> None:
    nested = {"a": 1, "to": ["x", "y"], "mail": {"cc": [{"email": "z"}], "none": None}, "tags": []}
    assert flatten(nested) == {
        "a": 1,
        "to": ["x", "y"],
        "mail": ["cc", "none"],
        "mail.cc": "email",
        "mail.cc.email": "z",
    }


TOOL_SERVER = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    print("a stray line")
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": message}), flush=True)
sys.exit(3)
"""


def run_program(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "inoculate_guard.mcp", *args],
        input=stdin,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_program_stops_calls_and_ends_with_the_server() -> None:
    calls = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pay"}},
    ]
    # Nothing listens on this port, so every call has to be stopped.
    options = ["--url", "http://127.0.0.1:9", "--", sys.executable, "-c", TOOL_SERVER]
    done = run_program(*options, stdin="".join(json.dumps(call) + "\n" for call in calls))
    answers = {m["id"]: m["result"] for m in map(json.loads, done.stdout.splitlines())}
    assert answers[1] == calls[0]
    assert "pay was not executed" in answers[2]["content"][0]["text"]
    assert done.returncode == 3, done.stderr


@pytest.mark.parametrize(
    "options", [["--url", "http://x"], ["--argument", "send:to=person", "--", "server"]]
)
def test_the_program_explains_wrong_options(options: list[str]) -> None:
    done = run_program(*options)
    assert done.returncode == 2 and "error:" in done.stderr
