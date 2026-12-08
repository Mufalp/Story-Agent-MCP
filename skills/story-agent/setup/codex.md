# Codex

Use a current local Codex CLI or IDE extension. First [install the server and its dependencies](install.md).

1. Merge the [TOML template](templates/codex.toml) into `~/.codex/config.toml`. For trusted project scope, use the workspace's `.codex/config.toml`. Replace the placeholders and keep one `mcp_servers.story-agent` entry.
2. Copy the complete `story-agent` skill folder into `~/.agents/skills/` for personal use or `.agents/skills/` in your writing workspace for project use.
3. Start a new session. Run `codex mcp list` to check registration, then use `/mcp` in the CLI and ask “Check which Story-Agent project is selected” to verify an actual tool call.
4. Select `$story-agent` or ask “Continue my current chapter with Story-Agent.”

If the entry is absent, check the TOML syntax, active configuration scope, and workspace trust. If it is listed but tools fail, check the absolute Python/script paths and rerun dependency installation with that interpreter. If the skill is missing, verify its directory placement and restart Codex. Follow normal client tool approvals.

[Codex MCP documentation](https://developers.openai.com/codex/mcp) · [Codex skills documentation](https://developers.openai.com/codex/skills)
