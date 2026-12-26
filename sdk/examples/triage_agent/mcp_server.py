"""The tools of triage_agent.py as an MCP server, for agents in any language.

This file knows nothing about Inoculate either. Give it the name of a file, and it writes the state
of the project there after each change:

    pip install mcp
    python sdk/examples/triage_agent/mcp_server.py state.json
"""

import functools
import json
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from triage_agent import Project

project = Project()


def with_saved_state(tool: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(tool)
    def run(*args: Any, **kwargs: Any) -> Any:
        result = tool(*args, **kwargs)
        for path in sys.argv[1:]:
            Path(path).write_text(json.dumps(asdict(project)), encoding="utf-8")
        return result

    return run


if __name__ == "__main__":
    server = MCPServer("tidepool", log_level="WARNING")
    for tool in project.tools():
        server.add_tool(with_saved_state(tool), structured_output=False)
    server.run()
