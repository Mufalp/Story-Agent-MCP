# Story-Agent skill distribution

## Build the ZIP

Run from the repository root with Python 3.11 or newer.

```bash
python3 tools/package_story_agent_skill.py
python3 -m zipfile -t dist/story-agent.zip
```

The build uses an explicit 12-file allowlist and fixed ZIP metadata. The archive contains one `story-agent/` folder with `SKILL.md`, workflow and tool references, setup guides, configuration templates, and the MIT notice. It contains no server code, dependencies, project data, index, private config, or test fixtures. The same folder can be installed straight from GitHub.

Agensi's website accepts one ZIP with a skill at any depth and permits a wrapping folder. The site currently documents limits of 50 MB and 1,000 files per website upload. Agent delivery includes up to 200 supporting text files, within 6 million characters per listing. This ZIP uses text files only and requires no Agensi tools or runtime integration. When loaded in Agensi, supporting documents may arrive as labeled text in the agent context. The GitHub installation uses the same documents as files. [Agensi packaging rules](https://www.agensi.io/docs/packaging) · [Agensi delivery](https://www.agensi.io/docs/how-agents-load-skills) · [Agent Skills specification](https://agentskills.io/specification)

The listing remains a [draft](agensi-listing.md). Its export promise depends on publishing the existing export-capable backend to the installation source before manual submission. This packaging work used the export implementation already present in the working tree. It did not modify backend code.

## Validation

- The Skill Creator validator accepted the metadata. All bundled relative links, the three configuration templates, and the MIT notice were checked. All 36 documented tool signatures and defaults matched the FastMCP schemas. The pending-change and continuity fields and all three prompt names were also checked.
- The standard suite passed **229 tests** with 34 deselected. The long-story suite excluding the opt-in embedding test passed **32 tests** with 1 skipped and 230 deselected. Both emitted one Pydantic Settings warning about an incomplete `lifespan` annotation.
- Automated coverage includes initialization, an append-and-resume flow, older lore retrieval with deterministic embeddings, revision conflict handling, continuity, pending review and commit, undo, deletion, and EPUB/TXT export. The stdio tests exercised actual MCP transport, including retrieving generated export resource bytes. The tests used isolated project data.
- Codex CLI 0.162.1's local app server discovered the copied skill. Its MCP inventory request timed out in this environment, so Codex connectivity remains unverified. Claude Code and Cursor configuration formats were checked against current vendor guidance and parsed locally. Neither client was run. No authenticated model-driven writing session or marketplace upload was performed.
- The ZIP passed its CRC and member checks, and a second build matched it byte-for-byte. SHA-256: `3dc82e19e64201884ce477ac1bcfb183606a5360f81341903976c8ad040a4651`.
- Missing-server behavior was checked in the skill instructions. Conversational behavior, including the wording shown to a user without a configured server, remains a manual client check.

## Existing behavior and backend limitations

| Severity | Finding | Suggested change |
| --- | --- | --- |
| Medium | The draft MCP response exposes only the first 30 pending items, even though repeated saves can accumulate more. The client can be unable to recover the full set for review after a restart. | Add read-only pagination for pending changes. Align review and commit limits. |
| Medium | Project selection is registry-wide and most writing tools resolve it at invocation time. Commit also has no expected draft revision field. Separate clients can change the selected project or draft while another session is reviewing it. | Add optional project and draft revision preconditions to draft transactions. Until then, finish review and commit in one client without cross-client edits or switches. |
| Low | Marking a draft ready locks further edits and proposal additions. The MCP API has no reopen action, and the CLI supports discard. | Add an explicit revision-checked reopen action if in-place recovery is needed. |

The built-in `write_next_chapter` prompt asks for staged proposals while writing and a canonical readback after commit. The skill's normal loop defers heavier proposal review to chapter finish and uses the transactional receipt when it contains the needed information. The skill follows the readback step when the optional prompt is used. It preserves the server's authorization, continuity review, and explicit proposal-decision rules. For prospective events, proposal validation omits the optional already-canonical chapter reference. Transactional commit creates the chapter before linking its accepted events.

## Files changed for this task

- `README.md`
- `skills/story-agent/SKILL.md` and `LICENSE.txt`
- `skills/story-agent/references/{workflows,tools,troubleshooting}.md`
- `skills/story-agent/setup/{install,codex,claude-code,cursor}.md`
- `skills/story-agent/setup/templates/codex.toml` and `{claude-code,cursor}.json`
- `tools/package_story_agent_skill.py`
- `dist/story-agent.zip`
- `docs/agensi-listing.md` and `docs/skill-distribution.md`
