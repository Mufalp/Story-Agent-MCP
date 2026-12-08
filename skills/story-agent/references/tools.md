# Story-Agent MCP tool arguments

Use the connected server's MCP schemas for exact types and bounds. Below, `=` gives the optional default and `null` is JSON null. Call with named JSON fields. No arguments means an empty object. MCP may wrap a response. Inspect the actual payload for errors, `ok: false`, or `found: false` as applicable.

## Projects, setup, and canon reads

| Tool | Arguments |
| --- | --- |
| `get_current_story_project` | None |
| `list_story_projects` | None |
| `create_story_project` | `display_name` |
| `select_story_project` | `project_id` |
| `delete_story_project` | `project_id`, `confirmation_name`, `delete_selected=false` |
| `get_project_health` | `project_id=null` |
| `get_story_status` | None |
| `initialize_story` | `title`, `premise`, `genre`, `tone`, `setting_summary`, `main_character_name`, `main_character_description=""`, `initial_character_facts=null`, `initial_lore=null`, `opening_event=null` |
| `get_character` | `name` |
| `get_chapter` | `number` |
| `get_recent_chapters` | `count` |
| `get_timeline` | `start_chapter=null`, `end_chapter=null` |
| `search_lore` | `query` |
| `get_relationship` | `character_a`, `character_b` |
| `get_scene_context` | `characters`, `current_chapter=null`, `recent_chapter_count=2`, `lore_queries=null` |
| `semantic_search_story` | `query`, `limit=5`, `source_types=null` |
| `get_story_versions` | `limit=10` (1–50) |
| `get_recent_canon_changes` | `count=3` (1–20) |
| `undo_last_commit` | `expected_version_id` |

Project IDs come from the server. Initialization takes optional fact strings, lore objects with `topic` and `content`, and an opening-event object with `description` and timezone-aware ISO 8601 `event_at`. Scene context takes one to four character names, a positive chapter number if supplied, zero to three recent chapters, and up to three lore queries. Semantic `source_types` can filter by `chapter`, `lore`, `event`, and `character_fact`. Semantic `limit` is 1–20.

## Draft and commit

| Tool | Arguments |
| --- | --- |
| `get_current_draft` | None |
| `get_draft_segment` | `start=0`, `max_characters=4000` (1–8000) |
| `append_to_draft` | `chapter_number`, `title`, `content_chunk`, `summary_so_far=null` |
| `replace_current_draft` | `content`, `expected_draft_revision`, `summary_so_far=null` |
| `save_draft` | `chapter_number`, `title`, `content`, `summary_so_far=""` |
| `save_pending_draft_changes` | `changes` |
| `mark_draft_ready` | None |
| `commit_draft` | `accepted_change_ids`, `rejected_change_ids`, `continuity_reviewed` |

Chapter numbers are positive and draft titles are 1–200 characters. Drafts are limited to 2,000,000 characters, chunks to 50,000, and summaries to 5,000. `save_draft` can begin a draft or save text with its existing content as an exact prefix. Use append for normal continuations and revision-checked replacement for authorized rewrites. Commit takes up to 100 integer IDs per list.

For `save_pending_draft_changes`, send up to 30 objects per call. Each requires `type`, `evidence` (1–500 characters), and the fields below. Repeated identical change payloads return the existing ID.

| `type` | Other fields |
| --- | --- |
| `new_character` | `name`, `description=""` |
| `character_fact` | `character`, `fact` |
| `relationship` | `character_a`, `character_b`, `relationship_type`, `description=""` |
| `lore` | `topic`, `content` |
| `event` | `description`, `event_at` (timezone-aware ISO 8601), `character_name=null` |

## Read-only validation

| Tool | Arguments |
| --- | --- |
| `validate_story_claims` | `claims` (1–30 objects) |
| `validate_story_change_proposal` | `text` (up to 100,000 characters), `proposal`, `chapter_number=null` |

Each claim has a `type` and the following fields.

| `type` | Other fields |
| --- | --- |
| `character_exists` | `character`, `expected=true` |
| `character_fact` | `character`, `fact`, `expected=true` |
| `character_knows` | `character`, `knowledge`, `expected=true` |
| `relationship_is` | `character_a`, `character_b`, `relationship_type` |
| `event_occurred_before` | `earlier_event`, `later_event` |
| `chapter_exists` | `chapter_number`, `expected=true` |
| `lore_contains` | `query`, `text`, `expected=true` |

The `proposal` object contains optional arrays (default empty), at most 8 items per category and 30 total. Every item requires `confidence` (`high`, `medium`, or `low`), an exact `evidence` excerpt of up to 500 characters, and `persistence_reason` of up to 300 characters.

| Proposal array | Other fields |
| --- | --- |
| `events` | `description` |
| `character_facts` | `character`, `fact` |
| `relationship_changes` | `character_a`, `character_b`, `relationship_type`, `description=""` |
| `new_characters` | `name`, `description=""` |
| `lore_entries` | `topic`, `content` |
| `knowledge_changes` | `character`, `knowledge` |
| `state_changes` | `subject`, `change` |

Build the appropriate pending object from a reviewed proposal. Keep `evidence`, omit `confidence` and `persistence_reason`, and add the pending `type`. Events also require a user-established timestamp. Important knowledge can be represented by a reviewed character fact. For general state changes, use a supported durable category only if it fits the evidence.

## Explicit canon writes and reader export

Use direct writes only for specific canonical changes the user explicitly authorized. For a chapter draft, use the transactional workflow.

| Tool | Arguments |
| --- | --- |
| `create_character` | `name`, `description=""` |
| `add_character_fact` | `character_name`, `fact` |
| `update_relationship` | `character_a`, `character_b`, `relationship_type`, `description=""` |
| `add_story_event` | `description`, `event_at` (timezone-aware ISO 8601 string), `chapter_number=null`, `character_name=null` |
| `add_lore_entry` | `topic`, `content` |
| `save_chapter` | `number`, `title`, `content`, `summary=null`, `allow_update=false` |
| `export_story` | `format="epub"`, `project_id=null`, `profile="reader"`, `author=""`, `include_draft=false`, `include_toc=true`, `include_chapter_numbers=true`, `include_chapter_titles=true` |

Optional event references must already exist for a direct write. `save_chapter` writes canon directly. Only set `allow_update=true` for an explicitly authorized replacement of existing canon. Reader formats are `epub` and `txt`. Profiles are `reader`, `plain`, and `preview`. Author is optional and supplied by the user.

Available canonical resources include `story://summary`, `story://characters`, `story://timeline`, `story://chapter/{number}`, and `story://character/{name}`. The export tool returns a `story://exports/{project_id}/{filename}` binary resource URI.
