import os
import re
import sqlite3
import uuid
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from database import Database, DatabaseSchemaError, CURRENT_SCHEMA_VERSION



MAX_PROJECTS = 100
MAX_DISPLAY_NAME_CHARACTERS = 100
PROJECT_ID_PATTERN = re.compile(r"story_[0-9a-f]{24}\Z")
DATABASE_FILENAME_PATTERN = re.compile(r"story_[0-9a-f]{24}\.db\Z")


REGISTRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS story_projects (
    project_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    database_filename TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS current_story_project (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_id TEXT NOT NULL,
    selected_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES story_projects(project_id) ON DELETE RESTRICT
);
"""


class ProjectRegistryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class StoryProject:
    project_id: str
    display_name: str
    database_filename: str
    created_at: datetime
    updated_at: datetime


def _now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProjectRegistry:
    """Safely maps generated project IDs to isolated story databases."""

    def __init__(self, root: str | Path, *, read_only: bool = False) -> None:
        self.root = Path(root).resolve()
        self.stories_directory = self.root / "stories"
        self.registry_path = self.root / "project_registry.db"
        self.read_only = read_only
        if not read_only:
            self._initialize()

    def selected_project_id(self) -> str | None:
        with self._connect() as connection:
            return self._selected_id(connection)

    def register_restored_project(self, validated_database: Path, display_name: str, validate):
        """Admin restore publication: fresh generated identity, never auto-select.

        Caller has validated a staged native database. The final-path callback
        validates health/index binding before the registry entry is committed.
        """
        name = self._display_name(display_name)
        timestamp = _now_text()
        target = None
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            candidate = name
            for attempt in range(1000):
                if not connection.execute("SELECT 1 FROM story_projects WHERE display_name=? COLLATE NOCASE", (candidate,)).fetchone():
                    break
                suffix = " (Imported)" if attempt == 0 else f" (Imported {attempt + 1})"
                candidate = name[:MAX_DISPLAY_NAME_CHARACTERS - len(suffix)] + suffix
            else:
                raise ProjectRegistryError("project_name_conflict", "A duplicate-safe project name could not be allocated.")
            try:
                for _ in range(10):
                    identifier = "story_" + uuid.uuid4().hex[:24]
                    target_candidate = self._safe_database_path(identifier + ".db")
                    try:
                        destination = target_candidate.open("xb")
                    except FileExistsError:
                        continue
                    target = target_candidate
                    with destination, Path(validated_database).open("rb") as source:
                        shutil.copyfileobj(source, destination)
                        destination.flush()
                        os.fsync(destination.fileno())
                    os.chmod(target, 0o600)
                    break
                else:
                    raise ProjectRegistryError("project_id_generation_failed", "A unique project ID could not be allocated.")
                details = validate(target)
                connection.execute("""INSERT INTO story_projects
                    (project_id,display_name,database_filename,created_at,updated_at) VALUES(?,?,?,?,?)""",
                    (identifier, candidate, identifier + ".db", timestamp, timestamp))
                row = connection.execute("SELECT * FROM story_projects WHERE project_id=?", (identifier,)).fetchone()
                published = self._public_project(self._project(row), selected=False)
                connection.commit()
            except Exception:
                connection.rollback()
                if target is not None:
                    target.unlink(missing_ok=True)
                    for suffix in ("-wal", "-shm", "-journal"):
                        target.with_name(target.name + suffix).unlink(missing_ok=True)
                raise
        return {"project": published, **details}

    def _initialize(self) -> None:
        self.stories_directory.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(REGISTRY_SCHEMA)

    def create_project(self, display_name: str) -> dict[str, object]:
        cleaned_name = self._display_name(display_name)
        timestamp = _now_text()
        created_path: Path | None = None
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute(
                "SELECT 1 FROM story_projects WHERE display_name = ? COLLATE NOCASE",
                (cleaned_name,),
            ).fetchone():
                raise ProjectRegistryError(
                    "project_name_exists",
                    f"A story project named '{cleaned_name}' already exists.",
                )

            for _ in range(10):
                project_id = f"story_{uuid.uuid4().hex[:24]}"
                filename = f"{project_id}.db"
                path = self._safe_database_path(filename)
                try:
                    descriptor = os.open(
                        path,
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                        0o600,
                    )
                except FileExistsError:
                    continue
                os.close(descriptor)
                created_path = path
                break
            else:
                raise ProjectRegistryError(
                    "project_id_generation_failed",
                    "A unique internal project identifier could not be generated.",
                )

            try:
                Database(created_path).initialize()
                connection.execute(
                    """INSERT INTO story_projects
                       (project_id, display_name, database_filename, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (project_id, cleaned_name, filename, timestamp, timestamp),
                )
                connection.execute(
                    """INSERT INTO current_story_project (id, project_id, selected_at)
                       VALUES (1, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET
                           project_id = excluded.project_id,
                           selected_at = excluded.selected_at""",
                    (project_id, timestamp),
                )
            except Exception:
                if created_path is not None:
                    created_path.unlink(missing_ok=True)
                raise

        project = self.get_project(project_id)
        return self._public_project(project, selected=True)

    def select_project(self, project_id: str) -> dict[str, object]:
        cleaned_id = self._project_id(project_id)
        timestamp = _now_text()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM story_projects WHERE project_id = ?", (cleaned_id,)
            ).fetchone()
            if row is None:
                raise ProjectRegistryError(
                    "project_not_found",
                    f"Story project '{cleaned_id}' is not registered.",
                )
            project = self._project(row)
            path = self._safe_database_path(project.database_filename)
            if not path.is_file():
                raise ProjectRegistryError(
                    "project_database_missing",
                    "The registered story project database is unavailable.",
                )
            try:
                Database(path).initialize()
            except DatabaseSchemaError as exc:
                raise ProjectRegistryError(exc.code, str(exc)) from exc
            connection.execute(
                """INSERT INTO current_story_project (id, project_id, selected_at)
                   VALUES (1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       project_id = excluded.project_id,
                       selected_at = excluded.selected_at""",
                (cleaned_id, timestamp),
            )
        return self._public_project(project, selected=True)

    def delete_project(
        self,
        project_id: str,
        confirmation_name: str,
        *,
        delete_selected: bool = False,
    ) -> dict[str, object]:
        """Delete one registered project without accepting caller-owned paths."""
        cleaned_id = self._project_id(project_id)
        if not isinstance(confirmation_name, str):
            raise ProjectRegistryError(
                "confirmation_mismatch", "Project deletion was not confirmed."
            )

        connection = self._connect()
        original_path: Path | None = None
        quarantine_path: Path | None = None
        project: StoryProject | None = None
        selected = False
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM story_projects WHERE project_id = ?", (cleaned_id,)
            ).fetchone()
            if row is None:
                raise ProjectRegistryError(
                    "project_not_found",
                    f"Story project '{cleaned_id}' is not registered.",
                )
            project = self._project(row)
            if confirmation_name.strip() != project.display_name:
                raise ProjectRegistryError(
                    "confirmation_mismatch", "Project deletion was not confirmed."
                )
            selected = self._selected_id(connection) == cleaned_id
            if selected and not delete_selected:
                raise ProjectRegistryError(
                    "project_is_selected",
                    "The selected project was not deleted. Select another project or "
                    "explicitly confirm deletion of the selected project.",
                )

            original_path = self._safe_database_path(project.database_filename)
            if not original_path.is_file():
                raise ProjectRegistryError(
                    "project_database_missing",
                    "The registered story project database is unavailable.",
                )
            quarantine_path = self.stories_directory / (
                f".{project.database_filename}.{uuid.uuid4().hex}.deleting"
            )
            original_path.replace(quarantine_path)
            if selected:
                connection.execute(
                    "DELETE FROM current_story_project WHERE project_id = ?",
                    (cleaned_id,),
                )
            connection.execute(
                "DELETE FROM story_projects WHERE project_id = ?", (cleaned_id,)
            )
            connection.commit()
        except Exception:
            connection.rollback()
            if (
                quarantine_path is not None
                and original_path is not None
                and quarantine_path.exists()
                and not original_path.exists()
            ):
                quarantine_path.replace(original_path)
            raise
        finally:
            connection.close()

        assert project is not None and quarantine_path is not None
        quarantine_path.unlink()
        # SQLite sidecars are internal names derived only from the validated DB
        # path. They normally do not exist with the default journal mode.
        assert original_path is not None
        for suffix in ("-wal", "-shm", "-journal"):
            original_path.with_name(original_path.name + suffix).unlink(missing_ok=True)
        return {
            "project_id": project.project_id,
            "display_name": project.display_name,
            "deleted": True,
            "selected_project_cleared": selected,
        }

    def list_projects(self) -> dict[str, object]:
        with self._connect() as connection:
            selected_id = self._selected_id(connection)
            total = int(
                connection.execute("SELECT COUNT(*) FROM story_projects").fetchone()[0]
            )
            rows = connection.execute(
                """SELECT * FROM story_projects
                   ORDER BY updated_at DESC, project_id
                   LIMIT ?""",
                (MAX_PROJECTS,),
            ).fetchall()
        projects = [
            self._public_project(
                self._project(row), selected=row["project_id"] == selected_id
            )
            for row in rows
        ]
        return {
            "projects": projects,
            "count": len(projects),
            "total_count": total,
            "truncated": total > len(projects),
            "selected_project_id": selected_id,
        }

    def current_project(self) -> dict[str, object]:
        with self._connect() as connection:
            selected_id = self._selected_id(connection)
            if selected_id is None:
                return {"selected": False, "project": None}
            row = connection.execute(
                "SELECT * FROM story_projects WHERE project_id = ?", (selected_id,)
            ).fetchone()
        if row is None:
            return {"selected": False, "project": None}
        return {
            "selected": True,
            "project": self._public_project(self._project(row), selected=True),
        }

    def current_database_path(self) -> Path | None:
        with self._connect() as connection:
            selected_id = self._selected_id(connection)
            if selected_id is None:
                return None
            row = connection.execute(
                "SELECT database_filename FROM story_projects WHERE project_id = ?",
                (selected_id,),
            ).fetchone()
        if row is None:
            return None
        path = self._safe_database_path(str(row["database_filename"]))
        if not path.is_file():
            raise ProjectRegistryError(
                "project_database_missing",
                "The selected story project database is unavailable.",
            )
        return path

    def get_project(self, project_id: str) -> StoryProject:
        cleaned_id = self._project_id(project_id)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM story_projects WHERE project_id = ?", (cleaned_id,)
            ).fetchone()
        if row is None:
            raise ProjectRegistryError(
                "project_not_found",
                f"Story project '{cleaned_id}' is not registered.",
            )
        return self._project(row)

    def registered_database_path(self, project_id: str) -> Path:
        """Resolve a registered ID for internal admin use without selecting it."""
        project = self.get_project(project_id)
        path = self._safe_database_path(project.database_filename)
        if not path.is_file():
            raise ProjectRegistryError(
                "project_database_missing",
                "The registered story project database is unavailable.",
            )
        return path

    def _public_project(
        self, project: StoryProject, *, selected: bool
    ) -> dict[str, object]:
        path = self._safe_database_path(project.database_filename)
        schema_version: int | None = None
        migration_required = False
        compatible = False
        story_title: str | None = None
        schema_error: str | None = None
        if path.is_file():
            try:
                status = Database(path).schema_status()
                schema_version = int(status["schema_version"])
                migration_required = bool(status["migration_required"])
                compatible = bool(status["compatible"])
                if compatible:
                    uri = f"{path.resolve().as_uri()}?mode=ro"
                    story_connection = sqlite3.connect(uri, uri=True)
                    try:
                        if story_connection.execute(
                            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                            "AND name = 'story_metadata'"
                        ).fetchone():
                            row = story_connection.execute(
                                "SELECT title FROM story_metadata WHERE id = 1"
                            ).fetchone()
                            story_title = str(row[0]) if row is not None else None
                    finally:
                        story_connection.close()
            except (DatabaseSchemaError, sqlite3.DatabaseError) as exc:
                schema_error = (
                    exc.code if isinstance(exc, DatabaseSchemaError) else "schema_invalid"
                )
        return {
            "project_id": project.project_id,
            "display_name": project.display_name,
            "initialized": story_title is not None,
            "story_title": story_title,
            "schema_version": schema_version,
            "current_schema_version": CURRENT_SCHEMA_VERSION,
            "migration_required": migration_required,
            "compatible": compatible,
            "schema_error": schema_error,
            "selected": selected,
            "created_at": project.created_at.isoformat(),
            "updated_at": project.updated_at.isoformat(),
        }

    def _safe_database_path(self, filename: str) -> Path:
        if not DATABASE_FILENAME_PATTERN.fullmatch(filename):
            raise ProjectRegistryError(
                "invalid_project_registry",
                "The project registry contains an invalid database identifier.",
            )
        path = (self.stories_directory / filename).resolve()
        if path.parent != self.stories_directory.resolve():
            raise ProjectRegistryError(
                "invalid_project_registry",
                "The project database identifier escapes the managed directory.",
            )
        return path

    @staticmethod
    def _display_name(display_name: str) -> str:
        if not isinstance(display_name, str):
            raise ProjectRegistryError(
                "invalid_display_name", "display_name must be a string."
            )
        cleaned = display_name.strip()
        if not cleaned:
            raise ProjectRegistryError(
                "invalid_display_name", "display_name must not be empty."
            )
        if len(cleaned) > MAX_DISPLAY_NAME_CHARACTERS:
            raise ProjectRegistryError(
                "invalid_display_name",
                f"display_name must not exceed {MAX_DISPLAY_NAME_CHARACTERS} characters.",
            )
        if any(ord(character) < 32 for character in cleaned):
            raise ProjectRegistryError(
                "invalid_display_name",
                "display_name must not contain control characters.",
            )
        return cleaned

    @staticmethod
    def _project_id(project_id: str) -> str:
        if not isinstance(project_id, str) or not PROJECT_ID_PATTERN.fullmatch(project_id):
            raise ProjectRegistryError(
                "invalid_project_id",
                "project_id is not a valid generated story project identifier.",
            )
        return project_id

    @staticmethod
    def _selected_id(connection: sqlite3.Connection) -> str | None:
        row = connection.execute(
            "SELECT project_id FROM current_story_project WHERE id = 1"
        ).fetchone()
        return str(row["project_id"]) if row is not None else None

    @staticmethod
    def _project(row: sqlite3.Row) -> StoryProject:
        return StoryProject(
            project_id=row["project_id"],
            display_name=row["display_name"],
            database_filename=row["database_filename"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            if not self.registry_path.is_file():
                raise ProjectRegistryError("project_registry_missing", "No story project registry exists.")
            connection = sqlite3.connect(f"{self.registry_path.as_uri()}?mode=ro", uri=True)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            return connection
        connection = sqlite3.connect(self.registry_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
