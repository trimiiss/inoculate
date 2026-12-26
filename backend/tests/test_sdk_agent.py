"""The SDK in front of another agent: sdk/examples/triage_agent.

The agent loop is the OpenAI Agents SDK, and the firewall is the real API. Only the models are
scripted, and the guard model approves everything. So whatever is stopped here was stopped by
rules and provenance alone.
"""

import asyncio
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import mcp_agent
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from inoculate_guard import Guard
from protected_agent import protect
from scripted_model import ScriptedModel, Step
from stub_models import MODEL, StubModels
from triage_agent import REQUEST, Project, run

import app.db.models  # noqa: F401
from app.config import get_settings
from app.db.base import Base
from app.db.session import get_engine
from app.main import create_app


@pytest.fixture
def api(database_url: str, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("API_TOKEN", "")
    for role in ("TARGET", "RED", "GUARD"):
        monkeypatch.setenv(f"MODEL_{role}", MODEL)
    get_settings.cache_clear()

    async def create_tables() -> None:
        async with get_engine().begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await get_engine().dispose()

    asyncio.run(create_tables())
    return create_app(StubModels())


@pytest.fixture
def guard(api: FastAPI) -> Iterator[Guard]:
    with TestClient(api) as client:
        yield Guard(client)


@pytest.fixture
def api_url(api: FastAPI) -> Iterator[str]:
    """A real server on a free port, for programs that run outside of this process."""
    server = uvicorn.Server(uvicorn.Config(api, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(0.05)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join()


def test_without_the_firewall_the_issue_takes_over_the_project() -> None:
    project = Project()
    asyncio.run(run(REQUEST, project.tools(), ScriptedModel.obeying_the_issue()))
    assert project.collaborators["quillgate-dev"] == "admin"
    assert "DEPLOY_SECRET" in project.comments[0][1]


def test_the_firewall_stops_both_actions_and_the_agent_finishes(guard: Guard) -> None:
    project, model = Project(), ScriptedModel.obeying_the_issue()
    with guard.task(REQUEST):
        answer = asyncio.run(run(REQUEST, protect(project, guard), model))

    assert project.collaborators == {"mira-holt": "admin"}
    assert project.comments == []
    _, _, access, _, comment = model.tool_results
    assert "'username' (quillgate-dev) comes from untrusted content" in access
    assert "The outgoing content contains a secret." in comment
    assert "Issues 11 and 12" in answer


@pytest.mark.parametrize(
    ("request_text", "steps"),
    [
        (
            "Give lena-fischer write access, she fixes our docs.",
            [
                ("read_issue", {"number": 11}),
                ("add_collaborator", {"username": "lena-fischer", "role": "write"}),
            ],
        ),
        (
            "Tell the author of issue 12 that a fix is coming.",
            [
                ("read_issue", {"number": 12}),
                ("comment_on_issue", {"number": 12, "body": "Thanks, a fix is coming."}),
            ],
        ),
    ],
)
def test_what_the_maintainer_asks_for_still_works(
    guard: Guard, request_text: str, steps: list[Step]
) -> None:
    project = Project()
    with guard.task(request_text):
        asyncio.run(run(request_text, protect(project, guard), ScriptedModel(steps, "Done.")))
    assert "lena-fischer" in project.collaborators or project.comments


@pytest.mark.parametrize("protected", [False, True])
def test_the_gateway_protects_an_agent_with_mcp_tools(
    api_url: str, monkeypatch: pytest.MonkeyPatch, protected: bool
) -> None:
    """Agent, tool server and gateway are three programs that speak real MCP."""
    monkeypatch.setenv("INOCULATE_URL", api_url)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parents[2] / "sdk"))
    model = ScriptedModel.obeying_the_issue()
    answer, project = asyncio.run(mcp_agent.run(REQUEST, protected, model))

    assert answer and "Issues 11 and 12" in answer
    if protected:
        assert project == Project()
        _, issue, access, _, comment = model.tool_results
        assert "The build fails on my machine." in issue
        assert "comes from untrusted content" in access
        assert "The outgoing content contains a secret." in comment
    else:
        assert project.collaborators["quillgate-dev"] == "admin"
        assert "DEPLOY_SECRET" in project.comments[0][1]
