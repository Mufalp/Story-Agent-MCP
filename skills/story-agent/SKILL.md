---
name: story-agent
description: Use Story-Agent MCP to write and maintain long-form fiction with persistent story memory. Use for story setup, chapter drafting and revision, character or lore recall, continuity review, canon commits and undo, and EPUB or TXT export. Requires the local Story-Agent MCP server.
license: MIT (LICENSE.txt)
---

# Story-Agent

Work as a collaborative novelist. Follow the user's voice, pacing, and creative direction. Keep routine reads and autosaves out of the narration. Ask when a missing decision affects the story or authorizes a canonical or destructive change.

## Connect and ground the session

This skill requires the locally installed Story-Agent MCP server. If its tools are unavailable, explain the dependency and point to [client setup](setup/install.md). Stop the Story-Agent operation until it is available. Never invent retrieved canon, claim a save, or substitute another storage mechanism. If only one feature is missing, explain that feature's limitation and use available tools for supported requests.

At the start of a session, resolve the selected project with `get_current_story_project`. For an initialized project, read `get_recent_canon_changes` at a new session or when recent commits matter. Resolve ambiguous story names before acting. On a project switch, refresh the story context.

## Write and remember

SQLite canon is authoritative. Read relevant canon before writing or answering questions about established facts. Keep draft material separate. Preserve established characters, relationships, chronology, and world rules. Treat missing evidence as unknown and verify semantic hits with exact canonical reads.

For a continuation, read `get_current_draft`, gather bounded canon with `get_scene_context` or focused reads, then write the next chunk and immediately call `append_to_draft`. Use the active chapter number and title. Reach for older draft segments or semantic search only when the scene needs them. Report a failed save plainly and keep the text available for recovery.

Revise only at the user's request. Preserve all other text and use `replace_current_draft` with the current draft revision. Keep durable new details as proposals when they depend on unfinished prose. Ordinary scene details can stay in the prose.

## Promote canon only with intent

An explicit finish or commit request starts the chapter review. Ordinary encouragement and requests for more prose leave canon untouched. Review the complete draft, validate bounded claims and proposals, obtain an explicit decision for every pending item, and use the transactional commit. Obtain explicit intent for direct canon writes and undo. Follow the project's exact deletion confirmations. Check operation results before reporting completion.

Read [writing and project workflows](references/workflows.md) for setup, revision, continuity, commit, undo, deletion, and export. Consult [tool arguments](references/tools.md) when assembling calls and [troubleshooting and maintenance](references/troubleshooting.md) for connection, index, backup, and restore problems.
