# Agensi listing draft

## Product name

Story-Agent — Persistent Fiction Writing

## Short description

Write long-form fiction with an AI agent that keeps a local record of your characters, relationships, lore, and chapters. Draft in conversation, review what becomes canon, and export the manuscript as EPUB or TXT with a compatible backend.

## Full description

Story-Agent gives your writing sessions a shared story memory. Pick up a chapter where you left off, check what two characters know about each other, or recover a worldbuilding detail introduced much earlier. Your AI client uses the skill to retrieve focused context, draft in your preferred style, and autosave each continuation locally.

When a chapter is ready, review continuity and decide which developments become canon. Keep multiple novels separate and switch between them from chat. The Story-Agent MCP server stores projects in local SQLite databases you control. The backend needs no separate paid LLM API. Your chosen AI client supplies the writing model and may have its own fees or account requirements.

## Key features

- Persistent story memory for characters, relationships, events, and lore.
- Chapter drafting with autosave and user-directed revision.
- Focused continuity review before you promote a chapter and its approved changes to canon.
- Multiple isolated story projects and transactional undo for chapter commits.
- Local project storage and native backup/restore through the CLI.
- EPUB and TXT reader exports from committed chapters with a backend that exposes reader export.

## Installation and client compatibility

Requires a local Story-Agent MCP server, Python 3.11+, the project's Python dependencies, and a local agent client that can load Agent Skills and launch stdio MCP servers. Install the backend from GitHub, configure it in your client, then install the bundled skill folder. Reader exports require a backend revision with the `export_story` tool and the export CLI. [Story-Agent MCP repository](https://github.com/Mufalp/Story-Agent-MCP)

Setup guides are included for Codex, Claude Code, and Cursor. See the [validation report](skill-distribution.md) for the scope of client and protocol testing.

## Example requests

- “Continue the chapter. Let the two sisters disagree without saying what they're really arguing about.”
- “What did we establish about the flood bells in the earlier chapters?”
- “Rewrite the last scene so the letter arrives after the trial.”
- “Finish this chapter and show me which changes will become canon.”
- “Export this novel as an EPUB.”

## Categories and tags

**Primary category** — Writing & Content

**Tags** — fiction writing, long-form fiction, novel writing, worldbuilding, story continuity, persistent story memory, chapter drafting, local MCP, EPUB

## External dependency and known limitations

- **Requires** — Story-Agent MCP installed and run locally by the client. Agensi delivers the skill. The customer provides and configures the local server.
- Semantic search requires a built local index. The initial model download is opt-in. Exact story reads work without the model.
- Backup and import are CLI operations. Native restore accepts Story-Agent backup ZIPs.
- Export download presentation varies by client. Generated reader files are also available in the project's local export folder.
- Local storage is under the user's control. The AI client and its model provider process the story context supplied during writing under their own settings and terms.

## Submission notes for the maintainer

Before submitting this copy, make the export-capable backend and skill available from the installation source. The public checkout checked during packaging lacks the reader export implementation verified in the working tree. In Agensi's Permissions section, list the external local MCP dependency, local project/file access, and the optional network access for the initial embedding model download. [Agensi submission guide](https://www.agensi.io/docs/submit-on-the-website)
