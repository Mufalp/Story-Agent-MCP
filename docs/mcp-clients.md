# MCP client connections

`story-agent` is a client-independent MCP server using the `stdio` transport.
All clients must point to the same project directory to share the project
registry and canonical story databases.

## Shared server configuration

Server command:

```text
/absolute/path/to/story-agent/.venv/bin/python
```

Server arguments:

```text
/absolute/path/to/story-agent/mcp_server.py
```

Environment:

```text
STORY_AGENT_PROJECTS_DIR=/absolute/path/to/story-agent/data/projects
STORY_AGENT_DATABASE=/absolute/path/to/story-agent/data/story_agent.db
```

Replace `/absolute/path/to/story-agent` with the repository's location on the
machine running the client.

`STORY_AGENT_PROJECTS_DIR` owns the safe project registry and isolated project
databases. `STORY_AGENT_DATABASE` is only the legacy fallback used when no
managed project is selected.

## Codex

Codex CLI and the Codex IDE extension share MCP configuration. Add this to
`~/.codex/config.toml`:

```toml
[mcp_servers.story-agent]
command = "/absolute/path/to/story-agent/.venv/bin/python"
args = ["/absolute/path/to/story-agent/mcp_server.py"]
default_tools_approval_mode = "approve"

[mcp_servers.story-agent.env]
STORY_AGENT_PROJECTS_DIR = "/absolute/path/to/story-agent/data/projects"
STORY_AGENT_DATABASE = "/absolute/path/to/story-agent/data/story_agent.db"
```

Restart the Codex MCP session after changing the configuration. The official
OpenAI documentation also documents `codex mcp add` and `codex mcp list` for
MCP configuration and verification.

## MCP Inspector

The official MCP Inspector can launch the same server directly over stdio.

```bash
npx --yes @modelcontextprotocol/inspector --cli \
  -e STORY_AGENT_PROJECTS_DIR=/absolute/path/to/story-agent/data/projects \
  -e STORY_AGENT_DATABASE=/absolute/path/to/story-agent/data/story_agent.db \
  /absolute/path/to/story-agent/.venv/bin/python \
  /absolute/path/to/story-agent/mcp_server.py \
  --method tools/list
```

## Persistence and client switching

The selected project is stored in `project_registry.db`, not in client memory.
Therefore, separate Inspector invocations, Inspector restarts, and Codex all
resolve the same selected project when they use the same
`STORY_AGENT_PROJECTS_DIR`.

Canonical state belongs to the SQLite project database. Semantic index data is
derived from that same canonical database and may be rebuilt with the existing
admin command.
