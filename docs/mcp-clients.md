# MCP client connections

`story-agent` is a client-independent MCP server using the `stdio` transport.
All clients must point to the same project directory to share the project
registry and canonical story databases.

## Shared server configuration

Server command:

```text
/home/lara/AI/story-agent/.venv/bin/python
```

Server arguments:

```text
/home/lara/AI/story-agent/mcp_server.py
```

Environment:

```text
STORY_AGENT_PROJECTS_DIR=/home/lara/AI/story-agent/data/projects
STORY_AGENT_DATABASE=/home/lara/AI/story-agent/data/story_agent.db
```

`STORY_AGENT_PROJECTS_DIR` owns the safe project registry and isolated project
databases. `STORY_AGENT_DATABASE` is only the legacy fallback used when no
managed project is selected.

## Codex

Codex CLI and the Codex IDE extension share MCP configuration. Add this to
`~/.codex/config.toml`:

```toml
[mcp_servers.story-agent]
command = "/home/lara/AI/story-agent/.venv/bin/python"
args = ["/home/lara/AI/story-agent/mcp_server.py"]
default_tools_approval_mode = "approve"

[mcp_servers.story-agent.env]
STORY_AGENT_PROJECTS_DIR = "/home/lara/AI/story-agent/data/projects"
STORY_AGENT_DATABASE = "/home/lara/AI/story-agent/data/story_agent.db"
```

Restart the Codex MCP session after changing the configuration. The official
OpenAI documentation also documents `codex mcp add` and `codex mcp list` for
MCP configuration and verification.

## MCP Inspector

The official MCP Inspector can launch the same server directly over stdio.
Current Inspector v2 requires Node 22.19 or newer:

```bash
npx --yes @modelcontextprotocol/inspector@2.8.0 --cli \
  -e STORY_AGENT_PROJECTS_DIR=/home/lara/AI/story-agent/data/projects \
  -e STORY_AGENT_DATABASE=/home/lara/AI/story-agent/data/story_agent.db \
  /home/lara/AI/story-agent/.venv/bin/python \
  /home/lara/AI/story-agent/mcp_server.py \
  --method tools/list
```

This development environment currently has Node 18.19, so portability was
verified with the older pinned Inspector 0.11 client:

```bash
npx --yes @modelcontextprotocol/inspector@0.11.0 --cli \
  -e STORY_AGENT_PROJECTS_DIR=/home/lara/AI/story-agent/data/projects \
  -e STORY_AGENT_DATABASE=/home/lara/AI/story-agent/data/story_agent.db \
  /home/lara/AI/story-agent/.venv/bin/python \
  /home/lara/AI/story-agent/mcp_server.py \
  --method tools/list
```

Inspector 0.11 supports the MCP capabilities used by story-agent:

- tool discovery and calls;
- static resources and parameterized resource templates;
- resource reads;
- prompt discovery and prompt retrieval.

Its CLI predates `--tool-args-json`; that flag is ignored. Pass structured
arguments using repeated `--tool-arg` values instead:

```bash
npx --yes @modelcontextprotocol/inspector@0.11.0 --cli \
  -e STORY_AGENT_PROJECTS_DIR=/home/lara/AI/story-agent/data/projects \
  /home/lara/AI/story-agent/.venv/bin/python \
  /home/lara/AI/story-agent/mcp_server.py \
  --method tools/call \
  --tool-name get_character \
  --tool-arg 'name=Mira'
```

This is an Inspector-version limitation. No compatibility branch or relaxed
validation is required in story-agent.

## Persistence and client switching

The selected project is stored in `project_registry.db`, not in client memory.
Therefore, separate Inspector invocations, Inspector restarts, and Codex all
resolve the same selected project when they use the same
`STORY_AGENT_PROJECTS_DIR`.

Canonical state belongs to the SQLite project database. Semantic index data is
derived from that same canonical database and may be rebuilt with the existing
admin command.
