# story-agent

Work in progress. This file currently contains only the command reference.

MCP client connection examples for Codex and the official MCP Inspector are in
[docs/mcp-clients.md](docs/mcp-clients.md).

## Setup

Run commands from the project directory:

```bash
cd /home/lara/AI/story-agent
```

Install the `story-agent` command into the project virtual environment:

```bash
.venv/bin/pip install -e . --no-deps
```

If it is not installed, replace `story-agent` in the examples below with:

```bash
.venv/bin/python main.py
```

## Database selection

Each story should have its own SQLite database. Put `--database` before the
command name:

```bash
.venv/bin/story-agent --database data/my-story.db COMMAND
```

Examples of separate stories:

```text
data/fantasy-story.db
data/detective-story.db
```

## New story

Normal users can initialize through chat by saying:

```text
Create a new story.
```

Codex collects the missing required details and calls the controlled MCP
project and initialization tools. Each new story gets an isolated database and
is selected by the explicit create-project action. Users can also say:

```text
List my stories.
Switch to Moon Gate.
Create another story.
```

The selected project is intentionally preserved when the MCP server restarts.
Listing projects does not switch stories; switching requires an explicit
selection tool call. Internal database filenames and paths are never exposed.

The terminal wizard remains an admin/development fallback:

```bash
.venv/bin/story-agent --database data/my-story.db init
```

The wizard refuses to overwrite a database that already contains canonical
story data.

## Status and draft

Show story and draft status:

```bash
.venv/bin/story-agent --database data/my-story.db status
```

Show bounded context from the current draft:

```bash
.venv/bin/story-agent --database data/my-story.db draft
```

Read a specific bounded draft segment:

```bash
.venv/bin/story-agent --database data/my-story.db draft --start 0 --max-characters 4000
```

Append and autosave a chapter chunk:

```bash
.venv/bin/story-agent --database data/my-story.db draft-append 1 "Chapter title" "New chapter text"
```

Append a chunk and update the bounded summary:

```bash
.venv/bin/story-agent --database data/my-story.db draft-append 1 "Chapter title" "New chapter text" --summary "Summary so far"
```

Draft autosaves do not modify canonical chapters, facts, relationships, events,
or lore.

## Finish and commit a chapter

Explicitly mark the current draft ready:

```bash
.venv/bin/story-agent --database data/my-story.db draft-ready
```

Commit after continuity review when there are no pending canon changes:

```bash
.venv/bin/story-agent --database data/my-story.db commit --continuity-reviewed
```

Commit with explicit decisions for pending change IDs:

```bash
.venv/bin/story-agent --database data/my-story.db commit --continuity-reviewed \
  --accept-change 1 \
  --accept-change 2 \
  --reject-change 3
```

Every pending change must be accepted or rejected. The chapter and accepted
changes are committed together or rolled back together.

## Discard the active draft

```bash
.venv/bin/story-agent --database data/my-story.db discard-draft
```

This does not remove canonical chapters.

## Existing canonical commands

```bash
# Characters
.venv/bin/story-agent --database data/my-story.db character-create "Alex" --description "A reluctant courier"
.venv/bin/story-agent --database data/my-story.db character-get 1

# Character facts
.venv/bin/story-agent --database data/my-story.db fact-add 1 "Fears the tribunal"
.venv/bin/story-agent --database data/my-story.db fact-list 1

# Chapters
.venv/bin/story-agent --database data/my-story.db chapter-save 1 "Arrival" "Chapter content"
.venv/bin/story-agent --database data/my-story.db chapter-get 1
.venv/bin/story-agent --database data/my-story.db chapter-list

# Timeline
.venv/bin/story-agent --database data/my-story.db event-add "Alex reaches the city" "2040-01-01T12:00:00+00:00" --chapter-id 1 --character-id 1
.venv/bin/story-agent --database data/my-story.db timeline

# Relationships
.venv/bin/story-agent --database data/my-story.db relationship-save 1 2 "distrustful" --description "They suspect each other"
.venv/bin/story-agent --database data/my-story.db relationship-get 1 2

# Lore
.venv/bin/story-agent --database data/my-story.db lore-create "Red Stone" "The relic glows near broken oaths"
.venv/bin/story-agent --database data/my-story.db lore-search "relic"
```

The direct canonical write commands remain available for development and
administration. Normal chat-based writing should use drafts and an explicit
reviewed commit.

## Semantic search

Build or rebuild the local semantic index from canonical SQLite state:

```bash
.venv/bin/story-agent --database data/my-story.db search-index-rebuild
```

Allow downloading the configured free local embedding model if it is not
already installed:

```bash
.venv/bin/story-agent --database data/my-story.db search-index-rebuild --allow-model-download
```

Inspect index status:

```bash
.venv/bin/story-agent --database data/my-story.db search-index-status
```

Search canonical story passages:

```bash
.venv/bin/story-agent --database data/my-story.db semantic-search "Alex distrusts authority" --limit 5
```

Filter semantic results by source type:

```bash
.venv/bin/story-agent --database data/my-story.db semantic-search "the red stone" --source-type chapter --source-type lore
```

## Help

```bash
.venv/bin/story-agent --help
.venv/bin/story-agent commit --help
```
