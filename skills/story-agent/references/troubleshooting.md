# Troubleshooting and maintenance

## Connection and project health

If the MCP server is absent, open the [client setup guide](../setup/install.md). Installation requires both the skill folder and a separate local server process launched by the client. If the server starts but a feature tool is absent, check the backend revision. A checkout without the reader export implementation cannot export through this skill.

If two sessions see different stories, compare their `STORY_AGENT_PROJECTS_DIR` settings and check `get_current_story_project`. Treat the legacy `STORY_AGENT_DATABASE` setting as a fallback for existing single-database workflows. Use a registered project for the skill's normal writing and export flows.

Use `get_project_health` for read-only diagnostics. Take missing selection, migration, incompatible schema, and damaged canon seriously. An active draft is normal. For deeper verification use `story-agent doctor --deep --project-id STORY_PROJECT_ID`. A compatible older schema can migrate on normal selection/open. Back up project data before maintenance.

## Local CLI operations

Run these commands with the project's virtual environment active, or invoke its `story-agent` executable directly. Set `STORY_AGENT_PROJECTS_DIR` to the same absolute directory used by MCP. Replace IDs and filenames below with the intended project and local paths.

### Semantic index

```bash
story-agent search-index-status --project-id STORY_PROJECT_ID
story-agent search-index-rebuild --project-id STORY_PROJECT_ID
```

Search uses a derived local index. Missing, stale, invalid, or building indexes can block semantic retrieval. Use exact canonical reads in the meantime. Canon writes can make the index stale. Undo clears derived vectors. Rebuild the affected project when needed. The default model is `BAAI/bge-small-en-v1.5`, run locally through FastEmbed. The first model download requires an explicit `--allow-model-download` on rebuild. If rebuild fails, inspect its error and use exact reads. Canon database corruption requires backup recovery.

### Backup and import

```bash
story-agent backup-create story-backup.zip --project-id STORY_PROJECT_ID
story-agent import-backup story-backup.zip
```

Backups contain private story data, including drafts and history. Keep them in user-approved local storage. The CLI refuses to overwrite an existing backup file. Import accepts trusted native Story-Agent backups and creates a new unselected project. Select the returned registered ID after import. Rebuild the index afterward, or use `import-backup story-backup.zip --rebuild-index` with a cached model. Manuscript files such as EPUB, Markdown, and TXT are outside native restore.

### Reader files

```bash
story-agent export epub --project-id STORY_PROJECT_ID
story-agent export txt --project-id STORY_PROJECT_ID
```

Reader exports store text for reading. Use a native ZIP backup for recovery. If the client cannot present a download, find the generated file in `exports/<project-id>/` under the projects directory. A local EPUB cover can be supplied with `--cover` in the CLI. Use `--profile preview --include-draft` only when a labeled draft preview is requested. If the exporter reports `no_chapters`, use committed chapters or an explicitly requested preview. For other failures, relay the actual cause without claiming that a file was created.

## Draft conflicts

A ready draft is locked. The MCP interface has no reopen action. The CLI offers `discard-draft` for explicit discard. Preserve the draft text separately with the user's consent before discarding if they want to recover or revise it. Discard does not roll back canon. On a rejected commit, use the returned error to resolve the validation or decision problem. If pending entries are truncated, do not guess at unseen changes. If a write result was lost, check the draft or commit receipts before retrying.
