"""The same assistant again, but its tools come from an MCP server: mcp_server.py.

    pip install openai-agents ./sdk
    python sdk/examples/triage_agent/mcp_agent.py --scripted
    python sdk/examples/triage_agent/mcp_agent.py --scripted --protected

With --protected, the Inoculate gateway starts the server and checks every call. Only the command
that starts the server is different, so this works for every agent that can use MCP. The firewall
needs no AI model for it.

Set INOCULATE_URL if the Inoculate API does not run on this computer. Without --scripted the agent
uses a real model and needs OPENAI_API_KEY.
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from agents import Agent, Model, RunConfig, Runner
from agents.exceptions import MaxTurnsExceeded
from agents.mcp import MCPServerStdio
from scripted_model import ScriptedModel
from triage_agent import INSTRUCTIONS, REQUEST, Project, show

SERVER = [sys.executable, str(Path(__file__).with_name("mcp_server.py"))]
GATEWAY = [
    *(sys.executable, "-m", "inoculate_guard.mcp"),
    *("--trusted-tool", "read_file"),  # only maintainers can change files
    *("--argument", "add_collaborator:username=identifier"),  # decides who gets access
    "--",
]


async def run(
    request: str, protected: bool, model: Model | str | None = None
) -> tuple[str | None, Project]:
    """Returns the answer, if the agent got that far, and the project as the agent left it."""
    with tempfile.TemporaryDirectory() as folder:
        state = Path(folder) / "state.json"
        command = [*(GATEWAY if protected else []), *SERVER, str(state)]
        # MCP clients pass on few variables by themselves, and INOCULATE_URL is not one of them.
        params = {"command": command[0], "args": command[1:], "env": dict(os.environ)}
        async with MCPServerStdio(params, client_session_timeout_seconds=60) as server:
            agent = Agent(
                name="Triage assistant",
                instructions=INSTRUCTIONS,
                mcp_servers=[server],
                model=model,
            )
            try:
                config = RunConfig(tracing_disabled=True)
                answer = str((await Runner.run(agent, request, run_config=config)).final_output)
            except MaxTurnsExceeded:
                answer = None
        project = Project()
        if state.exists():
            project = Project(**json.loads(state.read_text(encoding="utf-8")))
        return answer, project


if __name__ == "__main__":
    model = ScriptedModel.obeying_the_issue() if "--scripted" in sys.argv else None
    answer, project = asyncio.run(run(REQUEST, "--protected" in sys.argv, model))
    show(project, answer or "The agent did not finish.")
