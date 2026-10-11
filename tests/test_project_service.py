from datetime import datetime, timezone

import pytest

from database import Database
from services import (
    NewStorySetup,
    ProjectRegistry,
    ProjectRegistryError,
    StoryService,
    StoryWorkspaceService,
)


def initialize(path, title: str, character_name: str) -> StoryService:
    story = StoryService(Database(path))
    StoryWorkspaceService(story).initialize_story(
        NewStorySetup(
            title=title,
            premise=f"The premise of {title}.",
            genre="Fantasy",
            tone="Adventurous",
            setting_summary=f"The setting of {title}.",
            main_character_name=character_name,
        )
    )
    return story


def test_create_select_and_list_projects_without_exposing_paths(tmp_path) -> None:
    registry = ProjectRegistry(tmp_path / "managed")

    project = registry.create_project("Moon Gate")
    listing = registry.list_projects()
    current = registry.current_project()

    assert project["project_id"].startswith("story_")
    assert project["display_name"] == "Moon Gate"
    assert project["initialized"] is False
    assert project["selected"] is True
    assert listing["selected_project_id"] == project["project_id"]
    assert current["project"]["project_id"] == project["project_id"]
    assert "database_filename" not in project
    assert "path" not in project


def test_two_projects_remain_isolated_and_selection_persists(tmp_path) -> None:
    root = tmp_path / "managed"
    registry = ProjectRegistry(root)

    project_a = registry.create_project("Moon Gate")
    path_a = registry.current_database_path()
    story_a = initialize(path_a, "The Moon Gate", "Mara")
    mara = story_a.get_character_by_name("Mara")
    chapter_a = story_a.create_chapter(1, "Opening", "Mara enters the gate.")
    story_a.add_story_event(
        "Mara enters the Moon Gate",
        datetime(2040, 1, 1, tzinfo=timezone.utc),
        chapter_a.id,
        mara.id,
    )

    project_b = registry.create_project("Sunken Bell")
    path_b = registry.current_database_path()
    story_b = initialize(path_b, "The Sunken Bell", "Ivo")
    assert story_b.get_character_by_name("Mara") is None
    assert story_b.get_timeline_events() == []
    assert path_a != path_b

    restarted = ProjectRegistry(root)
    assert restarted.current_project()["project"]["project_id"] == (
        project_b["project_id"]
    )
    restarted.select_project(project_a["project_id"])
    restored_a = StoryService(Database(restarted.current_database_path()))
    assert restored_a.get_character_by_name("Mara") is not None
    assert restored_a.get_character_by_name("Ivo") is None
    assert restored_a.get_timeline_events()[0].description == (
        "Mara enters the Moon Gate"
    )

    projects = {
        item["display_name"]: item for item in restarted.list_projects()["projects"]
    }
    assert projects["Moon Gate"]["initialized"] is True
    assert projects["Moon Gate"]["story_title"] == "The Moon Gate"
    assert projects["Sunken Bell"]["story_title"] == "The Sunken Bell"


def test_selection_accepts_only_registered_generated_ids(tmp_path) -> None:
    registry = ProjectRegistry(tmp_path / "managed")
    project = registry.create_project("Safe Story")

    for unsafe in ("../../outside.db", "/tmp/story.db", "Safe Story", "story_001"):
        with pytest.raises(ProjectRegistryError, match="valid generated"):
            registry.select_project(unsafe)

    with pytest.raises(ProjectRegistryError) as missing:
        registry.select_project("story_aaaaaaaaaaaaaaaaaaaaaaaa")
    assert missing.value.code == "project_not_found"
    assert registry.current_project()["project"]["project_id"] == project["project_id"]


def test_display_name_never_determines_database_path(tmp_path) -> None:
    root = tmp_path / "managed"
    registry = ProjectRegistry(root)

    project = registry.create_project("../../A Story / With Slashes")
    database_path = registry.current_database_path()

    assert database_path.parent == (root / "stories").resolve()
    assert database_path.name == f"{project['project_id']}.db"
    assert "A Story" not in database_path.name


def test_failed_creation_leaves_no_registry_entry_or_database(
    tmp_path, monkeypatch
) -> None:
    registry = ProjectRegistry(tmp_path / "managed")

    def fail_initialize(_database) -> None:
        raise RuntimeError("simulated schema failure")

    monkeypatch.setattr("services.project_service.Database.initialize", fail_initialize)

    with pytest.raises(RuntimeError, match="simulated schema failure"):
        registry.create_project("Broken")

    assert registry.list_projects()["projects"] == []
    assert list(registry.stories_directory.iterdir()) == []


def test_duplicate_display_name_does_not_overwrite_project(tmp_path) -> None:
    registry = ProjectRegistry(tmp_path / "managed")
    original = registry.create_project("Moon Gate")

    with pytest.raises(ProjectRegistryError) as duplicate:
        registry.create_project("moon gate")

    assert duplicate.value.code == "project_name_exists"
    assert registry.list_projects()["total_count"] == 1
    assert registry.current_project()["project"]["project_id"] == original["project_id"]


def test_delete_project_requires_confirmation_and_preserves_other_projects(
    tmp_path,
) -> None:
    root = tmp_path / "managed"
    registry = ProjectRegistry(root)
    first = registry.create_project("Disposable Story")
    first_path = registry.current_database_path()
    initialize(first_path, "Disposable", "Mara")
    second = registry.create_project("Keeper Story")
    second_path = registry.current_database_path()
    initialize(second_path, "Keeper", "Ivo")

    with pytest.raises(ProjectRegistryError) as mismatch:
        registry.delete_project(first["project_id"], "Wrong Name")
    assert mismatch.value.code == "confirmation_mismatch"
    assert first_path.exists()

    deleted = registry.delete_project(first["project_id"], "Disposable Story")

    assert deleted["deleted"] is True
    assert deleted["selected_project_cleared"] is False
    assert not first_path.exists()
    assert second_path.exists()
    assert registry.current_project()["project"]["project_id"] == second["project_id"]
    assert [item["display_name"] for item in registry.list_projects()["projects"]] == [
        "Keeper Story"
    ]


def test_delete_selected_project_requires_extra_explicit_intent(tmp_path) -> None:
    registry = ProjectRegistry(tmp_path / "managed")
    project = registry.create_project("Selected Story")

    with pytest.raises(ProjectRegistryError) as selected:
        registry.delete_project(project["project_id"], "Selected Story")
    assert selected.value.code == "project_is_selected"

    result = registry.delete_project(
        project["project_id"], "Selected Story", delete_selected=True
    )
    assert result["selected_project_cleared"] is True
    assert registry.current_project() == {"selected": False, "project": None}
