"""Native ZIP backups and staged, non-destructive restore (CLI/admin only)."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from importlib.metadata import PackageNotFoundError, version
from datetime import datetime, timezone
from pathlib import Path

from database import CURRENT_SCHEMA_VERSION, Database, DatabaseSchemaError, SCHEMA
from .diagnostics_service import DiagnosticsService
from .project_service import ProjectRegistry, ProjectRegistryError, PROJECT_ID_PATTERN
from .retrieval_service import FastEmbedder, RetrievalService
from .story_service import StoryService
from .workflow_service import PendingChangeBatch


BACKUP_FORMAT = "story-agent-backup"
BACKUP_FORMAT_VERSION = 1
MAX_DATABASE_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MEMBERS = {"manifest.json", "story.sqlite"}


class BackupError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _checksum(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _strip_index(path):
    with sqlite3.connect(path) as connection:
        for table in ("semantic_chunks", "semantic_index_state", "semantic_index_manifest"):
            connection.execute(f"DROP TABLE IF EXISTS {table}")
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.commit()
        # DROP alone leaves vectors in free pages; rewrite the staged file so
        # backups really omit derived vectors and do not carry their disk cost.
        connection.execute("VACUUM")


class StoryBackupService:
    def __init__(self, registry_root, *, embedder=None):
        self.root = Path(registry_root)
        self.embedder = embedder or FastEmbedder()

    def create_backup(self, output_file, project_id=None):
        registry = ProjectRegistry(self.root, read_only=True)
        identifier = project_id if project_id is not None else registry.selected_project_id()
        if identifier is None:
            raise BackupError("project_not_selected", "Select a project before creating a backup.")
        project = registry.get_project(identifier)
        source = registry.registered_database_path(identifier)
        with tempfile.TemporaryDirectory(prefix="story-backup-") as directory:
            staged = Path(directory) / "story.sqlite"
            original = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
            copied = sqlite3.connect(staged)
            try:
                original.backup(copied)
            finally:
                original.close()
                copied.close()
            self._validate_native(staged)
            if Database(staged).schema_status()["schema_version"] != CURRENT_SCHEMA_VERSION:
                raise BackupError("backup_migration_required", "Open/migrate the source project before creating a native backup.")
            _strip_index(staged)
            if staged.stat().st_size > MAX_DATABASE_BYTES:
                raise BackupError("backup_too_large", "Canonical backup database exceeds the size limit.")
            health = self._validate_story(staged, all_versions=True)
            manifest = {
                "format_name": BACKUP_FORMAT, "backup_format_version": BACKUP_FORMAT_VERSION,
                "schema_version": CURRENT_SCHEMA_VERSION,
                "original_project_id": identifier, "display_name": project.display_name,
                "story_title": health["project"]["story_title"],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "included_components": {"canonical_database": True, "drafts": True,
                                        "version_history": True, "semantic_index": False},
                "checksums": {"story.sqlite": _checksum(staged)},
            }
            try:
                manifest["story_agent_version"] = version("story-agent")
            except PackageNotFoundError:
                pass
            package = Path(directory) / "backup.zip"
            with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True))
                archive.write(staged, "story.sqlite")
            # No overwrite, even if another process creates the output concurrently.
            created = False
            try:
                with Path(output_file).open("xb") as destination, package.open("rb") as incoming:
                    created = True
                    os.fchmod(destination.fileno(), 0o600)
                    shutil.copyfileobj(incoming, destination)
                    destination.flush()
                    os.fsync(destination.fileno())
            except Exception:
                if created:
                    Path(output_file).unlink(missing_ok=True)
                raise
        return {"ok": True, "action": "backup_created", "project_id": identifier,
                "story_title": manifest["story_title"], "backup_format_version": BACKUP_FORMAT_VERSION,
                "schema_version": CURRENT_SCHEMA_VERSION, "included_components": manifest["included_components"]}

    def import_backup(self, input_file, *, rebuild_index=False):
        try:
            with tempfile.TemporaryDirectory(prefix="story-restore-") as directory:
                staged = Path(directory) / "story.sqlite"
                manifest = self._read_archive(Path(input_file), staged)
                self._validate_native(staged)
                actual_version = Database(staged).schema_status()["schema_version"]
                if actual_version != manifest["schema_version"]:
                    raise BackupError("backup_schema_mismatch", "Manifest schema version does not match the database.")
                # Derived data is never trusted, even if supplied in the package.
                _strip_index(staged)
                Database(staged).initialize()  # Forward migrations affect the temporary copy only.
                health = self._validate_story(staged, all_versions=True)
                if health["project"]["story_title"] != manifest["story_title"]:
                    raise BackupError("backup_title_mismatch", "Manifest story title does not match canonical metadata.")
                self._validate_components(staged, manifest)

                def validate_published(path):
                    story = StoryService(Database(path))
                    if rebuild_index:
                        RetrievalService(story, self.embedder).rebuild()
                    checked = self._validate_story(path, all_versions=True)
                    with story.database.connect() as connection:
                        drafts = connection.execute("SELECT COUNT(*) FROM draft_chapters").fetchone()[0]
                        versions = connection.execute("SELECT COUNT(*) FROM canonical_versions").fetchone()[0]
                    return {"story_title": checked["project"]["story_title"],
                            "chapters_imported": checked["canon"]["chapter_count"],
                            "canon_revision": checked["canon"]["canon_revision"],
                            "drafts_restored": drafts, "active_draft_restored": checked["draft"]["active"],
                            "versions_restored": versions, "migration_performed": actual_version != CURRENT_SCHEMA_VERSION,
                            "semantic_index_status": checked["semantic_index"]["status"],
                            "health_status": checked["overall_status"], "warnings": checked["warnings"]}

                # Allocate/create registry state only after staged validation succeeds.
                result = ProjectRegistry(self.root).register_restored_project(
                    staged, manifest["display_name"], validate_published)
                return {"ok": True, "action": "backup_imported", "selected": False,
                        "original_project_id": manifest["original_project_id"], **result}
        except BackupError:
            raise
        except DatabaseSchemaError as exc:
            code = "backup_schema_too_new" if exc.code == "schema_too_new" else "backup_database_invalid"
            raise BackupError(code, "Backup database is incompatible or invalid.") from exc
        except (zipfile.BadZipFile, sqlite3.DatabaseError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            raise BackupError("backup_import_failed", "Backup import failed; existing projects and selection were not changed.") from exc

    @staticmethod
    def _read_archive(path, destination):
        if path.stat().st_size > MAX_DATABASE_BYTES + MAX_MANIFEST_BYTES:
            raise BackupError("backup_too_large", "Backup package exceeds the size limit.")
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            for item in entries:
                mode = item.external_attr >> 16
                if (item.filename not in MEMBERS or "\\" in item.filename
                        or stat.S_ISLNK(mode) or item.is_dir() or item.flag_bits & 1
                        or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise BackupError("backup_unsafe_archive", "Backup contains an unsafe or unsupported archive entry.")
                limit = MAX_MANIFEST_BYTES if item.filename == "manifest.json" else MAX_DATABASE_BYTES
                if item.file_size > limit or item.file_size > max(1, item.compress_size) * 1000:
                    raise BackupError("backup_too_large", "Backup entry exceeds size/compression limits.")
            if len(set(names)) != len(names):
                raise BackupError("backup_duplicate_entry", "Backup contains duplicate archive entries.")
            if set(names) != MEMBERS:
                raise BackupError("backup_missing_component", "Backup must contain manifest.json and story.sqlite.")
            try:
                manifest = json.loads(archive.read("manifest.json"))
            except (ValueError, UnicodeError) as exc:
                raise BackupError("backup_manifest_invalid", "Backup manifest is not valid JSON.") from exc
            StoryBackupService._validate_manifest(manifest)
            total = 0
            with archive.open("story.sqlite") as incoming, destination.open("xb") as output:
                while block := incoming.read(64 * 1024):
                    total += len(block)
                    if total > MAX_DATABASE_BYTES:
                        raise BackupError("backup_too_large", "Extracted database exceeds the size limit.")
                    output.write(block)
            if _checksum(destination) != manifest["checksums"]["story.sqlite"]:
                raise BackupError("backup_checksum_mismatch", "Backup database checksum verification failed.")
            return manifest

    @staticmethod
    def _validate_manifest(manifest):
        try:
            if not isinstance(manifest, dict) or manifest["format_name"] != BACKUP_FORMAT:
                raise ValueError("format")
            if type(manifest["backup_format_version"]) is not int or manifest["backup_format_version"] != BACKUP_FORMAT_VERSION:
                raise BackupError("backup_format_unsupported", "Unsupported backup container version.")
            version = manifest["schema_version"]
            if type(version) is not int or version < 0:
                raise ValueError("schema")
            if version > CURRENT_SCHEMA_VERSION:
                raise BackupError("backup_schema_too_new", "This backup was created by a newer incompatible version.")
            if not isinstance(manifest["original_project_id"], str) or not PROJECT_ID_PATTERN.fullmatch(manifest["original_project_id"]):
                raise ValueError("identity")
            ProjectRegistry._display_name(manifest["display_name"])
            if not isinstance(manifest["story_title"], str) or not manifest["story_title"].strip() or len(manifest["story_title"]) > 1000:
                raise ValueError("title")
            created = datetime.fromisoformat(manifest["created_at"])
            if created.tzinfo is None:
                raise ValueError("timestamp")
            components = manifest["included_components"]
            if (not isinstance(components, dict) or set(components) != {"canonical_database", "drafts", "version_history", "semantic_index"}
                    or any(type(value) is not bool for value in components.values()) or not components["canonical_database"]):
                raise ValueError("components")
            digest = manifest["checksums"]["story.sqlite"]
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("checksum")
        except BackupError:
            raise
        except (KeyError, TypeError, ValueError, ProjectRegistryError) as exc:
            raise BackupError("backup_manifest_invalid", "Backup manifest has missing or invalid required fields.") from exc

    @staticmethod
    def _validate_native(path):
        # Native backups do not accept extensions, virtual tables, or custom SQL
        # triggers. Validate before any migration/write can execute payload SQL.
        reference = sqlite3.connect(":memory:")
        payload = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            reference.executescript(SCHEMA)
            expected = dict(reference.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'"))
            normalize = lambda sql: " ".join(sql.split()).replace("IF NOT EXISTS ", "")
            for kind, name, sql in payload.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL"):
                if kind == "view" or "CREATE VIRTUAL TABLE" in sql.upper():
                    raise BackupError("backup_database_unsupported", "Native backup contains unsupported database objects.")
                if kind == "trigger" and (name not in expected or normalize(sql) != normalize(expected[name])):
                    raise BackupError("backup_database_unsupported", "Native backup contains unrecognized database triggers.")
            if payload.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError("backup_database_invalid", "Backup database failed SQLite integrity validation.")
        finally:
            reference.close()
            payload.close()

    def _validate_story(self, path, *, all_versions):
        health = DiagnosticsService(database_path=path, embedder=self.embedder).get_project_health(deep=True)
        non_index_issues = [item for item in health["errors"] + health["warnings"] if not item["code"].startswith("semantic_index_")]
        if not health["ok"] or non_index_issues or not health["project"] or not health["project"]["story_title"]:
            raise BackupError("backup_health_invalid", "Backup canonical, draft, or version state failed health validation.")
        if all_versions:
            with sqlite3.connect(path) as connection:
                for (snapshot,) in connection.execute("SELECT snapshot_json FROM canonical_versions"):
                    if not DiagnosticsService._valid_snapshot(snapshot):
                        raise BackupError("backup_version_invalid", "Backup contains an invalid historical undo snapshot.")
                for (payload,) in connection.execute("SELECT delta_json FROM canon_commits"):
                    try:
                        delta = json.loads(payload)
                        if not isinstance(delta, dict) or any(not isinstance(value, list) for value in delta.values()):
                            raise ValueError("invalid delta")
                    except (ValueError, TypeError) as exc:
                        raise BackupError("backup_version_invalid", "Backup contains unreadable commit history.") from exc
                for payload, change_type, evidence in connection.execute(
                        "SELECT payload_json,change_type,evidence FROM pending_story_changes"):
                    try:
                        parsed = json.loads(payload)
                        PendingChangeBatch(changes=[{**parsed, "type": change_type, "evidence": evidence}])
                    except (ValueError, TypeError) as exc:
                        raise BackupError("backup_draft_invalid", "Backup contains unreadable pending draft changes.") from exc
        return health

    @staticmethod
    def _validate_components(path, manifest):
        flags = manifest["included_components"]
        with sqlite3.connect(path) as connection:
            for included, tables in ((flags["drafts"], ("draft_chapters", "pending_story_changes")),
                                    (flags["version_history"], ("canonical_versions", "canon_commits"))):
                if not included and any(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables):
                    raise BackupError("backup_component_mismatch", "Manifest component declarations do not match the database.")
