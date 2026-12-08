# Cursor

Use a current local Cursor release with Agent Skills and stdio MCP. First [install the server and its dependencies](install.md).

1. Merge the [JSON template](templates/cursor.json) into your writing workspace's `.cursor/mcp.json`, or `~/.cursor/mcp.json` for user scope. Replace the placeholders and retain other servers under the same `mcpServers` object.
2. Copy the complete `story-agent` folder into `.cursor/skills/` at the workspace root.
3. Reload Cursor, open the workspace in Agent, and confirm Story-Agent is enabled and exposes tools in the MCP section of Cursor Settings. Ask “Check which Story-Agent project is selected” and allow the read call when prompted.
4. Ask “Use Story-Agent to continue my current chapter.” Select the skill from the slash menu if your Cursor version presents it there.

If Agent cannot find the server, check which workspace is open, that the server is enabled, and that Python and the script paths are accessible to the local client. If the skill is missing, check `.cursor/skills/story-agent/SKILL.md` and open a new Agent session.

[Cursor MCP configuration guide](https://cursor.com/guides/coding-agent-mcp) · [Cursor Agent Skills release announcement](https://forum.cursor.com/t/cursor-2-4-skills/149402)
