# Writing and project workflows

Use [tool arguments](tools.md) for schemas and [troubleshooting](troubleshooting.md) for maintenance. Example requests can be used directly in chat.

## Start or switch stories

“Let's start a new story called The Flood Bell.”

1. Check `get_current_story_project`. Collect the requested project display name and missing required setup details in one conversational question. Use details supplied or explicitly approved by the user. Title and project display name can be the same when the user intends that.
2. For a new story, call `create_story_project` as soon as its display name is known. It selects the new empty project. If the user wants an existing project, resolve its generated ID with `list_story_projects` and call `select_story_project`. An existing empty project can be initialized when the user chooses it.
3. Call `initialize_story` with title, premise, genre, tone, setting summary, and main character name. Include optional supplied details. Check success. Initialization writes the foundation in one transaction and rejects initialized or non-empty projects.
4. “Switch to The Flood Bell” uses the same list/select workflow. Fetch the newly selected story's draft and relevant canon before resuming. Clients sharing the registry also share selection. Avoid switching projects from another client while a draft edit or commit is under review.

## Continue or revise a chapter

“Continue the chapter, keeping the dialogue restrained.”

1. Read `get_current_draft`. Its rolling summary and recent excerpt usually suffice. With no draft, use `get_story_status` to determine the latest committed chapter and pick the next number unless the user specifies one.
2. For several kinds of canon, use one `get_scene_context` call scoped to the scene's characters, chapter, and pertinent lore. For a single question or a scene without a character yet, use focused reads such as `get_chapter` or `search_lore`. Use `semantic_search_story` when an older passage or different wording matters, then check the underlying chapter, lore, event, or character fact with an exact read.
3. Draft in the user's style and append each generated continuation with `append_to_draft`. Preserve title and chapter number for an existing draft. Pass an updated rolling summary when useful. Omit it to preserve the stored summary. Confirm the save from the response. If the call timed out, inspect the current draft before retrying to avoid duplicating the passage.

“Rewrite the previous scene so the argument stays understated.”

Read the current revision and locate the scene. Use `get_draft_segment` to retrieve missing text. Replacement requires the **complete** draft. Use the recent excerpt as the whole draft only if its length covers `content_characters`. Otherwise page from `start=0` via `next_start` while `has_more` is true, and check each segment's `draft_id` and `revision`. Edit only the requested passage, preserve the other text verbatim, and call `replace_current_draft` with `expected_draft_revision`. On conflict, reread and reconcile before attempting another write. Existing pending changes survive a rewrite and must be reviewed against the new text.

## Review continuity

“Check the chapter for continuity issues.”

Read the relevant prose and exact evidence for character identity, facts, knowledge, relationships, chronology, and world rules. Send testable claims about established canon to `validate_story_claims` in bounded batches. The tool tests structured claims, while the agent interprets prose. Separate confirmed contradictions, likely inconsistencies, and insufficient evidence. A character or chapter introduced in the current draft can legitimately be absent from canon. A new development may be consistent even if the prior state differs. Cite the story evidence when available. Leave the text and canon untouched for a review-only request.

## Decide what deserves structured memory

- **Character record or fact** for a recurring character and durable traits, history, or established knowledge that matters later.
- **Relationship change** for a lasting change between two characters, such as an alliance or estrangement.
- **Timeline event** for a consequential occurrence with an established timezone-aware story timestamp. Leave an undated event in the prose until its timing is established.
- **Lore entry** for a reusable world rule, institution, custom, place, or artifact.
- **Pending change** for a durable development supported by the active draft. Use an exact excerpt as evidence. Ordinary descriptions, incidental details, and suspected implications can stay in the prose.
- “Remember this as canon” can authorize an independent lore or character write when the target and content are clear. Verify the relevant canon and obtain specific approval if the intended change is ambiguous. “Introduce a new character” during drafting ordinarily adds prose and, if durable, a pending proposal.

## Finish and commit

“Finish this chapter” starts review. “Looks good” or “next” alone does not authorize a commit.

1. Read the complete stored draft, using revision-consistent segments as needed. Review continuity as above and report anything requiring a decision. Skip a claim-validator call only if there are no objectively testable claims to submit. Never represent an unperformed review as complete.
2. Extract a small set of durable changes. Use `validate_story_change_proposal` with exact evidence and a bounded source excerpt. **Omit `chapter_number` for a new draft**. The optional parameter looks up an already-canonical chapter and otherwise flags events as missing their chapter. The commit transaction creates the new chapter before linking pending events. If a fact or relationship depends on a new character, review the dependency and include that character in the same accepted set. Use the tool's evidence, duplicate, and reference findings. Proposal validation is read-only and its result is not a pending payload. See [tool arguments](tools.md) for conversion.
3. While the draft is `in_progress`, save supported candidates with `save_pending_draft_changes`. Review the existing items and returned IDs together. Recheck retained proposals against the latest text and reject obsolete items during commit. Keep proposals within the 30-item review window where practical. If the list is truncated, use prior save results only if they establish the complete current set. Otherwise stop the commit and explain the missing review entries.
4. Obtain explicit accept/reject decisions covering every pending item and explicit intent to commit the chapter. A clear “accept all listed changes and commit” covers the entire displayed set. If there are none, send two empty lists when the user has authorized the commit. If the draft or project changed during review, resolve the target and review the changed text and proposals before continuing.
5. Call `mark_draft_ready` and inspect the result. Ready drafts are locked against further edits and new proposals, so wait until editorial review is complete. For a draft already ready, proceed after the same review and authorization. Call `commit_draft` with the complete disjoint ID lists and `continuity_reviewed=true`. The backend checks readiness and decisions and applies the chapter and accepted changes in a single transaction. It rolls back failures.
6. Check `ok`, the chapter, and the receipt's applied/skipped changes and revision. The receipt normally suffices. If the result was lost or ambiguous, verify with `get_recent_canon_changes` and focused reads before any retry.

The optional MCP prompt `write_next_chapter` is a separate guided path that requests additional resource reads, saves proposals during writing, and explicitly asks for a post-commit readback. When that prompt is used, validate its proposal before saving it and follow its readback step. Ordinary skill-driven writing can defer proposal work to chapter review. The optional `check_draft_continuity` and `review_story_changes` prompts can guide focused reviews. The skill can operate through tools in clients without MCP prompt or resource menus.

## Undo, delete, or export

- **“Undo the last chapter commit.”** Use `get_story_versions` to identify the highest returned version ID with `restored=false`. Increase `limit` to 50 if earlier entries have already been restored. If the backend returns no eligible version within that window, stop and explain the limit. Resolve which commit the user intends, then pass its ID as `expected_version_id` to `undo_last_commit` after explicit intent. Explain that undo restores the whole pre-commit canon, including rolling back later canon edits made since that snapshot. It does not restore drafts. The index must be rebuilt before semantic search can use it again. On a version conflict, re-resolve the target and user intent.
- **“Delete The Flood Bell.”** Resolve the exact registered project via `list_story_projects`, then ask for explicit confirmation of permanent deletion of that project. If selected, obtain explicit intent to delete the selected project. Pass the exact display name as `confirmation_name` with the project ID, and `delete_selected=true` only for a confirmed selected deletion. Success clears selection when applicable.
- **“Export my novel as EPUB.”** Resolve the managed project and use `export_story` with the requested format. Default reader exports contain committed chapters. Include the active draft only on request using `profile="preview"` and `include_draft=true`. Check `ok`, then use the returned `resource_uri` if the client can deliver the file. Otherwise give the returned filename and its local location under `STORY_AGENT_PROJECTS_DIR/exports/<project-id>/`. Treat older installations without the tool as a feature-version mismatch. See [local maintenance](troubleshooting.md) for CLI export and backups.
