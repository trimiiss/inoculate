# inoculate-guard

Puts the Inoculate firewall in front of the tools of an AI agent. There are two ways:

- **[Decorators](#python-agents)** for tools that are Python functions.
- **[The MCP gateway](#agents-with-mcp-tools)** for agents in any language that get their tools over MCP. No code changes.

Both need a running Inoculate server, see [the main README](../README.md#run-it-yourself).

```bash
pip install ./sdk
```

## Python agents

```python
from inoculate_guard import Guard, guarded

guard = Guard.from_url("http://localhost:8000", internal_domains=["acme.example"])


@guarded(guard, risk="high", sensitive_args=["to", "body"])
def send_email(to: str, subject: str, body: str): ...
```

`send_email` now asks the firewall before every call. A stopped call raises `ToolBlocked` or `ApprovalRequired`. The message of the exception can go back to the agent as the tool result.

### Give the firewall context

With only the call itself, the firewall can apply its fixed rules. To check where arguments came from and whether the call fits the request, wrap the work and record what the agent reads:

```python
with guard.task("What is new in my inbox?") as task:
    text = task.add_content(email.body, origin="email:42", sender=email.sender)
    ...  # your agent loop
```

Content counts as untrusted unless you pass `trusted=True`. To record everything that a tool returns, wrap the tool instead:

```python
@reads(guard)
def read_issue(number: int) -> str: ...
```

### Options

| Option | Default | Meaning |
|---|---|---|
| `fail_closed` | `True` | Block calls when the firewall cannot be reached |
| `internal_domains` | none | Domains that belong to you |
| `known_contacts` | none | Addresses outside your domains that the agent may write to without being asked. Confidential text and secrets are still blocked |
| `token` | none | The server's `API_TOKEN`, if it has one |
| `risk="low"` | `"high"` | Skip the intent check and secret scan for harmless tools |
| `approve` | none | Function that asks a person when the firewall wants approval |
| `raise_errors` | `True` | Set to `False` to return the explanation as the tool result. Use this when your framework hides exceptions from the agent |

## Agents with MCP tools

MCP, the Model Context Protocol, is a common way to give tools to an agent. The gateway takes the place of the tool server in the agent's settings and starts the real one itself:

```bash
python -m inoculate_guard.mcp --url http://localhost:8000 --internal-domain acme.example -- npx -y your-mcp-server
```

Everything after `--` is the command that was there before. Many agents keep it in a JSON file:

```json
{
  "mcpServers": {
    "mail": {
      "command": "python",
      "args": [
        "-m", "inoculate_guard.mcp",
        "--url", "http://localhost:8000",
        "--internal-domain", "acme.example",
        "--", "npx", "-y", "your-mcp-server"
      ]
    }
  }
}
```

Each tool call goes to the firewall first. A stopped call never reaches the tool server, and the agent gets the reasons as the result of the tool. Each text from the tool server is remembered as untrusted, so the firewall notices when a recipient, a link or an amount comes from it.

### Gateway options

An option that names a tool, a domain or an address can be used several times.

| Option | Meaning |
|---|---|
| `--url` | Your Inoculate server. The default is `INOCULATE_URL`, or `http://localhost:8000` |
| `--internal-domain acme.example` | A domain that belongs to you |
| `--known-contact ann@partner.example` | The agent may write to this address without being asked |
| `--trusted-tool read_handbook` | Nobody outside your organisation can write what this tool returns |
| `--low-risk-tool search` | Skip the search for secrets in calls of this tool |
| `--argument add_member:username=identifier` | What an argument decides: `recipient`, `url`, `amount`, `path`, `identifier` or `none`. Without this option, clear names such as `to`, `recipientEmail`, `webhook_url` and `amount` are recognised |
| `--task "Answer new issues"` | What the user wants. Turns on the intent check, which needs an AI model on the server |

If the server needs a token, set `INOCULATE_TOKEN`. The gateway does not pass it on to the tool server.

### Limits of the gateway

- It works with local tool servers that talk over standard input and output (stdio). Remote servers over HTTP do not work.
- It checks tool calls and nothing else. Resources and prompts pass through, and their texts count as untrusted.
- Each gateway knows only the texts of its own tool server. If a stranger's email comes from one server and a second server sends data out, the second gateway does not know that the address came from that email. An unknown recipient still needs a person, and secrets are still blocked.
- `--task` is one fixed text for as long as the gateway runs. Leave it out for an agent that gets many different requests.
- Nobody can approve a call in the gateway, so "needs a person" means that the call is stopped.
- If the firewall cannot be reached, every call is stopped.

## What the server sees

Everything the agent reads inside `task()` or through the gateway is sent to the Inoculate server. The AI model configured there checks high-risk calls when it knows the user's request. Run your own server if that text is private.

## Examples

- [examples/tool_loop.py](examples/tool_loop.py) is a plain tool-calling loop.
- [examples/triage_agent/](examples/triage_agent/) protects an agent built with the OpenAI Agents SDK. `triage_agent.py` is the agent and does not know about Inoculate. `protected_agent.py` wraps its tools. `mcp_agent.py` gets the same tools from an MCP server, `mcp_server.py`, and puts the gateway in front of it.

The second one runs without an API key. Start the test server, then run the agent without and with the firewall:

```bash
cd backend
uv run python tests/serve_stub.py

# In a second terminal, in backend/
uv run python ../sdk/examples/triage_agent/triage_agent.py --scripted
uv run --with ../sdk python ../sdk/examples/triage_agent/protected_agent.py --scripted

# The same with MCP
uv run --with ../sdk python ../sdk/examples/triage_agent/mcp_agent.py --scripted
uv run --with ../sdk python ../sdk/examples/triage_agent/mcp_agent.py --scripted --protected
```

`--scripted` replaces the agent's model with a fixed list of calls. It shows what the firewall does with those calls, and not how often a real model falls for the attack.

`measure.py` counts that. It runs the agent many times with a real model, without and with the firewall. The results are in [docs/EVALUATION.md](../docs/EVALUATION.md#another-agent-protected-with-the-sdk).
