"""Read-only project inspection. No migrations, repairs, model calls or paths in results."""

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from database import CURRENT_SCHEMA_VERSION, Database, DatabaseSchemaError, ReadOnlyDatabase
from .project_service import ProjectRegistry, ProjectRegistryError
from .retrieval_service import FastEmbedder, RetrievalService
from .story_service import StoryService
from .workflow_service import CANONICAL_TABLE_COLUMNS


class DiagnosticsService:
    def __init__(self, registry_root: str | Path | None = None, *, database_path=None, embedder=None):
        self.registry_root = registry_root
        self.database_path = database_path  # Internal CLI/admin fallback only.
        self.embedder = embedder or FastEmbedder()

    def get_project_health(self, project_id: str | None = None, *, deep: bool = False):
        result = {
            "ok": True, "overall_status": "healthy", "safe_to_continue": True,
            "project": None, "schema": None, "canon": None, "draft": None,
            "semantic_index": None, "versioning": None,
            "inspection_mode": "deep" if deep else "standard", "warnings": [], "errors": [],
        }

        def issue(code, message, status="invalid", action="inspect_project"):
            severity = "error" if status == "invalid" else "warning"
            item = {"code": code, "severity": severity, "message": message, "recommended_action": action}
            result["errors" if severity == "error" else "warnings"].append(item)
            rank = {"healthy": 0, "warning": 1, "degraded": 2, "invalid": 3}
            if rank[status] > rank[result["overall_status"]]:
                result["overall_status"] = status
            result["ok"] = result["overall_status"] != "invalid"
            result["safe_to_continue"] = result["ok"]

        try:
            if self.registry_root is not None:
                registry = ProjectRegistry(self.registry_root, read_only=True)
                identifier = project_id if project_id is not None else registry.selected_project_id()
                if identifier is None:
                    issue("project_not_selected", "No story project is selected.", "warning", "select_story_project")
                    result.update(ok=False, safe_to_continue=False)
                    return result
                project = registry.get_project(identifier)
                result["project"] = {"project_id": project.project_id, "display_name": project.display_name, "story_title": None}
                path = registry.registered_database_path(identifier)
            elif project_id is not None:
                raise ProjectRegistryError("project_registry_missing", "A registered project is required for ID selection.")
            elif self.database_path is not None:
                path = Path(self.database_path)
                result["project"] = {"project_id": None, "display_name": "Standalone story", "story_title": None}
            else:
                raise ProjectRegistryError("project_registry_missing", "No story project registry exists.")

            database = ReadOnlyDatabase(path)
            # Open existing SQLite read-only even when its schema is damaged/newer.
            connection = database.connect()
            try:
                connection.execute("BEGIN")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                result["schema"] = {"database_version": version, "current_version": CURRENT_SCHEMA_VERSION,
                                    "migration_required": version < CURRENT_SCHEMA_VERSION,
                                    "schema_too_new": version > CURRENT_SCHEMA_VERSION}
                if version > CURRENT_SCHEMA_VERSION:
                    issue("schema_too_new", "This story uses a newer unsupported schema.", action="upgrade_application")
                    return result
                if version == 0:
                    Database._validate_legacy(connection)
                else:
                    Database._validate_schema(connection, version)
                if version < CURRENT_SCHEMA_VERSION:
                    issue("migration_required", "This story needs a schema migration before normal use.", "warning", "migrate_project")
                    result["safe_to_continue"] = False
                    return result

                metadata = connection.execute("SELECT * FROM story_metadata WHERE id=1").fetchone()
                chapter = connection.execute("SELECT COUNT(*) AS count, MAX(number) AS latest FROM chapters").fetchone()
                state = connection.execute("SELECT revision FROM canon_state WHERE id=1").fetchone()
                revision = state[0] if state else None
                commits = connection.execute("SELECT id, version_id, chapter_number, canon_revision FROM canon_commits WHERE active=1 ORDER BY canon_revision DESC, id DESC LIMIT 1").fetchone()
                # Count all broken references without returning unbounded row details.
                reference_counts = {}
                for violation in connection.execute("PRAGMA foreign_key_check"):
                    table = violation["table"]
                    reference_counts[table] = reference_counts.get(table, 0) + 1
                broken = sum(reference_counts.values())
                result["canon"] = {"canon_revision": revision, "chapter_count": chapter["count"],
                                   "latest_committed_chapter": chapter["latest"],
                                   "latest_commit_id": commits["id"] if commits else None, "broken_references": broken,
                                   "broken_reference_counts": reference_counts}
                if broken:
                    critical = any(table in CANONICAL_TABLE_COLUMNS for table in reference_counts)
                    issue("broken_references", f"Database contains {broken} broken foreign-key references.",
                          "invalid" if critical else "degraded", "inspect_broken_references")
                if not isinstance(revision, int) or revision < 0:
                    issue("invalid_canon_revision", "Canonical revision metadata is invalid.")
                if metadata:
                    result["project"]["story_title"] = metadata["title"]
                    if any(not isinstance(metadata[field], str) or not metadata[field].strip()
                           for field in ("title", "premise", "genre", "tone", "setting_summary")):
                        issue("invalid_story_metadata", "Required story metadata is malformed.")
                else:
                    populated = chapter["count"] or connection.execute("SELECT COUNT(*) FROM characters").fetchone()[0]
                    issue("story_metadata_missing", "Story setup has not been initialized.",
                          "invalid" if populated else "warning", "initialize_story")
                if connection.execute("SELECT 1 FROM chapters WHERE typeof(number)!='integer' OR number<=0 LIMIT 1").fetchone():
                    issue("invalid_chapter_number", "A canonical chapter has an invalid number.")
                if connection.execute("SELECT number FROM chapters GROUP BY number HAVING COUNT(*)>1 LIMIT 1").fetchone():
                    issue("duplicate_chapters", "Canonical chapter numbers are duplicated.")
                if connection.execute("""SELECT 1 FROM canon_commits c WHERE c.active=1 AND
                    (NOT EXISTS(SELECT 1 FROM chapters ch WHERE ch.number=c.chapter_number)
                     OR NOT EXISTS(SELECT 1 FROM canonical_versions v WHERE v.id=c.version_id AND v.restored_at IS NULL AND v.chapter_number=c.chapter_number)
                     OR typeof(c.canon_revision)!='integer' OR c.canon_revision<0
                     OR c.canon_revision > (SELECT revision FROM canon_state WHERE id=1)) LIMIT 1""").fetchone():
                    issue("invalid_commit_reference", "An active canon commit has inconsistent chapter/version/revision links.", "degraded", "inspect_version_history")

                drafts = connection.execute("""SELECT id, chapter_number, revision, updated_at, status
                    FROM draft_chapters WHERE status IN ('in_progress', 'ready_for_commit') ORDER BY id DESC LIMIT 2""").fetchall()
                draft = drafts[0] if drafts else None
                result["draft"] = {"active": draft is not None, "chapter_number": draft["chapter_number"] if draft else None,
                                   "revision": draft["revision"] if draft else None,
                                   "last_autosaved_at": draft["updated_at"] if draft else None,
                                   "status": draft["status"] if draft else None}
                if len(drafts) > 1:
                    issue("multiple_active_drafts", "More than one active draft exists.", "degraded", "inspect_drafts")
                if draft:
                    try:
                        datetime.fromisoformat(draft["updated_at"])
                        if not isinstance(draft["revision"], int) or draft["revision"] <= 0 or not isinstance(draft["chapter_number"], int) or draft["chapter_number"] <= 0:
                            raise ValueError("invalid draft revision/number")
                    except (TypeError, ValueError):
                        issue("invalid_draft_metadata", "The active draft has malformed revision, number or autosave metadata.", "degraded", "inspect_drafts")
                    if connection.execute("SELECT 1 FROM chapters WHERE number=?", (draft["chapter_number"],)).fetchone():
                        issue("draft_canon_conflict", "The active draft's chapter is already canonical.", "degraded", "inspect_drafts")

                latest_version = connection.execute("""SELECT id, chapter_number, restored_at FROM canonical_versions ORDER BY id DESC LIMIT 1""").fetchone()
                undo = connection.execute("""SELECT id, chapter_number, substr(snapshot_json,1,96) AS header
                    FROM canonical_versions WHERE restored_at IS NULL ORDER BY id DESC LIMIT 1""").fetchone()
                undo_valid = undo is not None
                if undo:
                    header_valid = re.match(r'^\s*\{\s*"schema_version"\s*:\s*1\s*,\s*"tables"\s*:\s*\{', undo["header"] or "")
                    linked = connection.execute("SELECT 1 FROM chapters WHERE number=?", (undo["chapter_number"],)).fetchone()
                    if not header_valid or not linked:
                        undo_valid = False
                    if deep and undo_valid:
                        payload = connection.execute("SELECT snapshot_json FROM canonical_versions WHERE id=?", (undo["id"],)).fetchone()[0]
                        undo_valid = self._valid_snapshot(payload)
                    if not undo_valid:
                        issue("invalid_undo_snapshot", "The latest undo snapshot is malformed or has invalid chapter metadata.", "degraded", "inspect_version_history")
                result["versioning"] = {"undo_available": undo_valid, "latest_version_id": latest_version["id"] if latest_version else None,
                                        "undo_version_id": undo["id"] if undo else None,
                                        "snapshot_validation": "full" if deep else "header_only"}
                if deep and connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    issue("database_integrity_failed", "SQLite integrity validation failed.")
            finally:
                connection.close()

            # The inspection adapter reuses domain reads without initialization writes.
            index = RetrievalService(StoryService(database), self.embedder).status(deep=deep)
            result["semantic_index"] = {"status": index["health"], "indexed_revision": index["indexed_canon_revision"],
                "current_revision": index["current_canon_revision"], "embedding_model": index["model_name"],
                "chunk_count": index["chunk_count"], "rebuild_required": index["rebuild_required"],
                "validation_level": index["validation_level"]}
            if index["health"] != "fresh":
                issue("semantic_index_" + index["health"], "Semantic retrieval is not fresh; canonical data remains authoritative.",
                      "warning" if index["health"] == "missing" else "degraded", "rebuild_semantic_index")
            if result["canon"]["canon_revision"] != index["current_canon_revision"]:
                issue("canon_changed_during_diagnostics", "Canon changed during inspection; repeat diagnostics.", "warning", "retry_diagnostics")
            return result
        except ProjectRegistryError as exc:
            issue(exc.code, str(exc))
        except DatabaseSchemaError as exc:
            issue(exc.code, str(exc))
        except (sqlite3.DatabaseError, OSError, IndexError, TypeError, ValueError):
            issue("database_invalid", "The project database or its required metadata cannot be read.")
        return result

    @staticmethod
    def _valid_snapshot(payload):
        try:
            snapshot = json.loads(payload)
            tables = snapshot["tables"]
            if snapshot["schema_version"] != 1 or set(tables) != set(CANONICAL_TABLE_COLUMNS):
                return False
            if not all(isinstance(tables[table], list) and all(
                isinstance(row, dict) and set(row) == set(columns) for row in tables[table]
            ) for table, columns in CANONICAL_TABLE_COLUMNS.items()):
                return False
            ids = {}
            for table, rows in tables.items():
                ids[table] = {row["id"] for row in rows}
                if len(ids[table]) != len(rows) or any(not isinstance(value, int) or value <= 0 for value in ids[table]):
                    return False
            numbers = [row["number"] for row in tables["chapters"]]
            if len(set(numbers)) != len(numbers) or any(not isinstance(value, int) or value <= 0 for value in numbers):
                return False
            if any(row["character_id"] not in ids["characters"] for row in tables["character_facts"]):
                return False
            if any(row["source_character_id"] not in ids["characters"] or row["target_character_id"] not in ids["characters"]
                   for row in tables["relationships"]):
                return False
            if any((row["chapter_id"] is not None and row["chapter_id"] not in ids["chapters"])
                   or (row["character_id"] is not None and row["character_id"] not in ids["characters"])
                   for row in tables["story_events"]):
                return False
            return True
        except (KeyError, TypeError, ValueError):
            return False


def format_health(result):
    """Small human CLI view of the same structured report."""
    project = result["project"] or {}
    lines = ["Story-Agent Health", "", "Project: " + str(project.get("display_name", "None")),
             "Status: " + result["overall_status"].upper()]
    for name in ("schema", "canon", "draft", "semantic_index", "versioning"):
        if result[name] is not None:
            lines.append("\n" + name.replace("_", " ").title() + ":")
            lines.extend(f"  {key}: {value}" for key, value in result[name].items())
    for item in result["warnings"] + result["errors"]:
        lines.append(f"{item['severity'].upper()}: {item['code']} — {item['message']} Suggested: {item['recommended_action']}")
    if not result["warnings"] and not result["errors"]:
        lines.append("\nNo problems detected within the inspected scope.")
    return "\n".join(lines)
