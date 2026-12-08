# Claude Code

Use a current local Claude Code release with skills and stdio MCP. First [install the server and its dependencies](install.md).

1. Merge the [JSON template](templates/claude-code.json) into `.mcp.json` at the root of the workspace where you will run Claude Code. Replace the placeholders and retain other servers under the same `mcpServers` object.
2. Copy the complete `story-agent` folder into `.claude/skills/` in that workspace, or `~/.claude/skills/` for personal use.
3. Start Claude Code in the workspace and approve the project-scoped server when prompted. Use `/mcp` to check that Story-Agent is connected. Ask “Check which Story-Agent project is selected” to exercise the read tool.
4. Invoke `/story-agent` or ask “Let's start a new story with Story-Agent.”

If the server is missing or disabled, check the workspace root, project approval, and JSON syntax. If the server exits, check that the configured executable is the venv Python with the dependencies installed. Start a new session if a newly copied skill is missing.

[Claude Code MCP documentation](https://code.claude.com/docs/en/mcp) · [Claude Code skills documentation](https://code.claude.com/docs/en/skills)
