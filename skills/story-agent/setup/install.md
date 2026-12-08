# Install Story-Agent locally

You need Git or a GitHub source download, Python 3.11 or newer with `venv` and pip, and a local agent client with Agent Skills and stdio MCP. The backend uses local Python dependencies for MCP, embeddings, and reader export. Installation normally downloads those packages. The backend needs no LLM API key. Your chosen client provides the model and may require an account, subscription, or API key.

## Install the server

Use a Story-Agent checkout that includes the features you need. For reader export, verify that the checkout includes `export_story` in `mcp_server.py` and the export CLI. Older checkouts can support writing while lacking EPUB/TXT export. The skill ZIP contains instructions and config templates. Get the server separately. [Story-Agent MCP on GitHub](https://github.com/Mufalp/Story-Agent-MCP)

On macOS or Linux:

```bash
git clone https://github.com/Mufalp/Story-Agent-MCP.git
cd Story-Agent-MCP
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/story-agent --help
```

In Windows PowerShell, use `py -3 -m venv .venv` with Python 3.11 or newer, then `& .\.venv\Scripts\python.exe -m pip install -e .` and `& .\.venv\Scripts\story-agent.exe --help`. Python packages must be available for your platform.

Use the templates from one guide below. Replace every `/absolute/path/to/story-agent` placeholder with the clone's absolute path. On Windows use the venv's `.venv/Scripts/python.exe`. Forward slashes in absolute Windows paths avoid JSON and TOML backslash escaping. Point every client that should share stories at the same writable projects directory. Keep local config and story data private.

## Install the skill and connect the client

- [Codex](codex.md)
- [Claude Code](claude-code.md)
- [Cursor](cursor.md)

Copy the whole `story-agent` skill directory into the client location described in its guide. The source can be `skills/story-agent` in GitHub or the folder extracted from `story-agent.zip`. Keep `SKILL.md`, the references, and the setup files together.

After setup, ask “Check which Story-Agent project is selected.” A successful call to `get_current_story_project` can legitimately report no selection. Then try “Let's start a new story” or “Continue my current chapter.” See [troubleshooting](../references/troubleshooting.md) if the tool call fails.
