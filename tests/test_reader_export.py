"""Reader files are derived from canon, never backups or implicit commits."""

import asyncio
import base64
import json
import os
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

import main
import mcp_server
from database import Database
from services import (ExportError, NewStorySetup, ProjectRegistry, ReaderExportService,
                      StoryService, StoryWorkspaceService)
from services.export_service import validate_epub


@pytest.fixture
def book(tmp_path):
    registry = ProjectRegistry(tmp_path / "projects")
    project = registry.create_project("Reader test")
    project_id = project["project_id"]
    story = StoryService(Database(registry.registered_database_path(project_id)))
    workspace = StoryWorkspaceService(story)
    workspace.initialize_story(NewStorySetup(title="Moon Gate — Étoile", premise="A forgotten gate.",
        genre="Fantasy", tone="Quiet", setting_summary="A harbor", main_character_name="Mara",
        main_character_description="INTERNAL_CHARACTER_DESCRIPTION"))
    # Insertion order is deliberately not chapter order.
    story.save_chapter(2, "The return", "Deuxième chapitre.\r\n\r\n---\r\n\r\n她回来了。")
    story.save_chapter(1, "The beginning", "Mara said: <hello> & goodbye.\n\n***\n\nİstanbul waits.")
    workspace.append_to_draft(3, "Tomorrow", "PROVISIONAL_DRAFT_TEXT", "INTERNAL_DRAFT_SUMMARY")
    service = ReaderExportService(registry.root)
    return service, project_id, story, workspace


def file_path(service, result):
    return service.registry.root / "exports" / result["project_id"] / result["filename"]


def epub_parts(path):
    with zipfile.ZipFile(path) as archive:
        opf = ET.fromstring(archive.read("OEBPS/book.opf"))
        nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        chapters = [ET.fromstring(archive.read(name)) for name in sorted(archive.namelist())
                    if name.startswith("OEBPS/chapter_")]
        all_text = "\n".join(archive.read(name).decode("utf-8") for name in archive.namelist()
                             if name.endswith((".xhtml", ".opf", ".ncx")))
    return opf, nav, chapters, all_text


def test_txt_reader_order_unicode_scene_breaks_and_boundary(book):
    service, project_id, story, _ = book
    before = story.database.path.read_bytes()
    selected = service.registry.selected_project_id()
    result = service.export_story("txt", author="Émile")
    raw = file_path(service, result).read_bytes()
    text = raw.decode("utf-8")
    assert text.startswith("Moon Gate — Étoile\nÉmile\n")
    assert text.index("Chapter 1") < text.index("Chapter 2")
    assert text.count("* * *") == 2
    assert "İstanbul" in text and "她回来了" in text and "<hello> & goodbye" in text
    assert b"\r" not in raw
    assert not result["draft_included"]
    for hidden in ("PROVISIONAL", "INTERNAL", "canon_revision", project_id, "semantic_chunks"):
        assert hidden not in text
    assert before == story.database.path.read_bytes()
    assert selected == service.registry.selected_project_id()


@pytest.mark.parametrize("format", ["txt", "epub"])
@pytest.mark.parametrize("numbers,titles", [(True, True), (False, True), (True, False), (False, False)])
def test_heading_visibility(book, format, numbers, titles):
    service, _, _, _ = book
    result = service.export_story(format, include_chapter_numbers=numbers, include_chapter_titles=titles)
    path = file_path(service, result)
    if format == "txt":
        text = path.read_text()
        assert ("Chapter 1" in text) == numbers
        assert ("The beginning" in text) == titles
    else:
        _, _, chapters, _ = epub_parts(path)
        h1 = chapters[0].find(".//{*}h1")
        h2 = chapters[0].find(".//{*}h2")
        if numbers:
            assert h1.text == "Chapter 1"
            assert (h2 is not None) == titles
            if titles:
                assert h2.text == "The beginning"
        elif titles:
            assert h1.text == "The beginning" and h2 is None
        else:
            assert h1 is None and h2 is None


@pytest.mark.parametrize("format", ["txt", "epub"])
def test_preview_requires_opt_in_and_marks_draft(book, format):
    service, _, story, _ = book
    before = story.database.path.read_bytes()
    with pytest.raises(ExportError, match="preview"):
        service.export_story(format, include_draft=True)
    normal_preview = service.export_story(format, profile="preview")
    assert not normal_preview["draft_included"]
    preview = service.export_story(format, profile="preview", include_draft=True,
                                   include_chapter_numbers=False, include_chapter_titles=False)
    path = file_path(service, preview)
    if format == "txt":
        text = path.read_text()
    else:
        _, nav, chapters, text = epub_parts(path)
        assert len(chapters) == 3
        assert "DRAFT" in "".join(nav.itertext())
    assert "DRAFT" in text and "PROVISIONAL_DRAFT_TEXT" in text
    assert preview["chapter_count"] == 2 and preview["draft_included"]
    assert before == story.database.path.read_bytes()
    assert story.get_chapter_by_number(3) is None


def test_epub_metadata_container_toc_headings(book):
    service, project_id, story, _ = book
    before = story.database.path.read_bytes()
    result = service.export_story("epub", author="Émile")
    path = file_path(service, result)
    validate_epub(path, 2)
    opf, nav, chapters, text = epub_parts(path)
    assert opf.find(".//{http://purl.org/dc/elements/1.1/}title").text == "Moon Gate — Étoile"
    assert opf.find(".//{http://purl.org/dc/elements/1.1/}creator").text == "Émile"
    assert opf.find(".//{http://purl.org/dc/elements/1.1/}description").text == "A forgotten gate."
    links = nav.findall(".//{*}nav/{*}ol//{*}a")
    assert [a.attrib["href"] for a in links] == ["chapter_0001.xhtml", "chapter_0002.xhtml"]
    assert chapters[0].find(".//{*}h1").text == "Chapter 1"
    assert chapters[0].find(".//{*}h2").text == "The beginning"
    assert "<hello> & goodbye" in "".join(chapters[0].itertext())
    assert "她回来了" in "".join(chapters[1].itertext())
    assert len(chapters[0].findall(".//{*}div[@role='separator']")) == 1
    for hidden in ("INTERNAL", "PROVISIONAL", "canon_revision", project_id):
        assert hidden not in text
    with zipfile.ZipFile(path) as archive:
        first = archive.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
    assert before == story.database.path.read_bytes()


@pytest.mark.parametrize("extension", ["png", "jpg"])
def test_cover(book, tmp_path, extension):
    from PIL import Image
    service, _, _, _ = book
    cover = tmp_path / ("supplied." + extension)
    Image.new("RGB", (120, 200), "blue").save(cover)
    result = service.export_story("epub", cover_path=cover)
    assert result["cover_included"]
    path = file_path(service, result)
    validate_epub(path, 2, True)
    with zipfile.ZipFile(path) as archive:
        assert archive.read("OEBPS/images/cover." + extension) == cover.read_bytes()
        assert "cover.xhtml" in " ".join(archive.namelist())


def test_bad_cover_and_no_visible_toc(book, tmp_path):
    service, _, _, _ = book
    bad = tmp_path / "fake.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(ExportError, match="PNG"):
        service.export_story(cover_path=bad)
    result = service.export_story(include_toc=False)
    opf, _, _, _ = epub_parts(file_path(service, result))
    spine = [item.attrib["idref"] for item in opf.findall(".//{*}spine/{*}itemref")]
    assert "nav" not in spine
    validate_epub(file_path(service, result), 2)


def test_safe_names_duplicate_handling_and_references(book, tmp_path):
    service, project_id, story, _ = book
    with story.database.connect() as connection:
        connection.execute("UPDATE story_metadata SET title='../outside/\\bad: title?'")
    one = service.export_story("txt")
    two = service.export_story("txt")
    assert one["filename"] != two["filename"]
    assert file_path(service, one).parent == service.registry.root / "exports" / project_id
    assert not any(char in one["filename"] for char in "/\\:")
    assert service.read_export(project_id, one["filename"]) == file_path(service, one).read_bytes()
    for bad in ("../other.txt", "/tmp/a.epub", "http://x.txt", "nested/book.txt"):
        with pytest.raises(ExportError):
            service.read_export(project_id, bad)
    with pytest.raises(ValueError):
        service.export_story(project_id="../../bad")
    exports = service.registry.root / "exports"
    # A local filesystem symlink cannot redirect controlled export storage.
    second = ProjectRegistry(tmp_path / "symlinks")
    second.create_project("Empty")
    (second.root / "exports").symlink_to(exports, target_is_directory=True)
    with pytest.raises(ExportError, match="symbolic"):
        ReaderExportService(second.root)._directory(second.selected_project_id(), create=True)


def test_project_isolation_empty_and_single_chapter(book):
    service, first_id, story, _ = book
    registry = ProjectRegistry(service.registry.root)
    second = registry.create_project("Second")
    second_id = second["project_id"]
    with pytest.raises(ExportError, match="Initialize"):
        service.export_story(project_id=second_id)
    other = StoryService(Database(registry.registered_database_path(second_id)))
    StoryWorkspaceService(other).initialize_story(NewStorySetup(title="Second", premise="Other premise", genre="Fiction",
        tone="Calm", setting_summary="Elsewhere", main_character_name="Other", main_character_description="Someone"))
    with pytest.raises(ExportError) as error:
        service.export_story(project_id=second_id)
    assert error.value.code == "no_chapters"
    other.save_chapter(1, "Only", "ISOLATED_SECOND_STORY")
    for format in ("epub", "txt"):
        result = service.export_story(format, project_id=second_id)
        assert result["chapter_count"] == 1
        text = file_path(service, result).read_text() if format == "txt" else epub_parts(file_path(service, result))[3]
        assert "ISOLATED_SECOND_STORY" in text and "İstanbul" not in text
    first = service.export_story("txt", project_id=first_id)
    assert "ISOLATED_SECOND_STORY" not in file_path(service, first).read_text()
    assert registry.selected_project_id() == second_id


def test_cli_and_mcp_use_same_service(book, monkeypatch, capsys):
    service, _, story, _ = book
    monkeypatch.setenv("STORY_AGENT_PROJECTS_DIR", str(service.registry.root))
    before = story.database.path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["story-agent", "export", "txt", "--author", "A Writer"])
    assert main.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert file_path(service, result).exists()
    result = mcp_server.export_story("epub")
    assert result["ok"] and not result["cover_included"]
    assert mcp_server.reader_export_resource(result["project_id"], result["filename"])[:2] == b"PK"
    rejected = mcp_server.export_story("epub", include_draft=True)
    assert rejected["error"]["code"] == "draft_requires_preview"
    assert before == story.database.path.read_bytes()


def test_stdio_export_and_binary_resource(book):
    service, _, story, _ = book
    before = story.database.path.read_bytes()
    async def exercise():
        parameters = StdioServerParameters(command=sys.executable, args=[str(Path(mcp_server.__file__))],
            env={**os.environ, "STORY_AGENT_PROJECTS_DIR": str(service.registry.root)})
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                assert "export_story" in tools
                schema = tools["export_story"].inputSchema["properties"]
                assert "output_path" not in schema and "cover_path" not in schema
                response = await session.call_tool("export_story", {"format": "epub"})
                result = json.loads(response.content[0].text)
                assert result["ok"]
                resource = await session.read_resource(AnyUrl(result["resource_uri"]))
                assert base64.b64decode(resource.contents[0].blob) == file_path(service, result).read_bytes()
    asyncio.run(exercise())
    assert before == story.database.path.read_bytes()


def test_missing_optional_metadata_and_filename_bytes(book):
    service, _, story, _ = book
    with story.database.connect() as connection:
        connection.execute("UPDATE story_metadata SET title=?, premise=''", ("星" * 90,))
        connection.execute("UPDATE chapters SET title='' WHERE number=1")
    result = service.export_story("epub", profile="preview")
    assert len(result["filename"].encode("utf-8")) < 255
    opf, _, chapters, _ = epub_parts(file_path(service, result))
    assert opf.find(".//{http://purl.org/dc/elements/1.1/}creator") is None
    assert opf.find(".//{http://purl.org/dc/elements/1.1/}description") is None
    assert chapters[0].find(".//{*}h2") is None


def test_failed_render_is_not_published(book, monkeypatch):
    import services.export_service as module
    service, project_id, story, _ = book
    old = service.export_story("epub")
    old_bytes = file_path(service, old).read_bytes()
    before = story.database.path.read_bytes()
    def reject(*args):
        raise ExportError("invalid_epub", "Simulated failed validation")
    monkeypatch.setattr(module, "validate_epub", reject)
    with pytest.raises(ExportError, match="Simulated"):
        service.export_story("epub")
    directory = file_path(service, old).parent
    assert list(directory.iterdir()) == [file_path(service, old)]
    assert file_path(service, old).read_bytes() == old_bytes
    assert story.database.path.read_bytes() == before


def test_schema_and_text_validation_do_not_repair(book):
    from database import CURRENT_SCHEMA_VERSION, DatabaseSchemaError
    service, _, story, _ = book
    with story.database.connect() as connection:
        connection.execute(f"PRAGMA user_version={CURRENT_SCHEMA_VERSION + 1}")
    before = story.database.path.read_bytes()
    with pytest.raises(DatabaseSchemaError):
        service.export_story("txt")
    assert story.database.path.read_bytes() == before


def test_invalid_controls_and_draft_only_preview(book):
    service, _, story, _ = book
    with story.database.connect() as connection:
        connection.execute("UPDATE chapters SET content=? WHERE number=1", ("invalid\x00text",))
    with pytest.raises(ExportError) as error:
        service.export_story()
    assert error.value.code == "invalid_text"
    with story.database.connect() as connection:
        connection.execute("DELETE FROM chapters")
    result = service.export_story("epub", profile="preview", include_draft=True)
    assert result["chapter_count"] == 0 and result["draft_included"]
    validate_epub(file_path(service, result), 1)


def test_pypub_does_not_generate_covers_fetch_urls_or_change_typography(book, monkeypatch):
    import pypub.builder
    import urllib.request
    service, _, story, _ = book
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected automatic cover or network request")
    monkeypatch.setattr(pypub.builder, "generate_cover", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    prose = '“Don’t go,” Mara said — then paused. <img src="https://example.invalid/picture.png"/>'
    story.save_chapter(1, "<First> & Other", prose)
    result = service.export_story("epub", author="A <Writer> & Co.")
    opf, nav, chapters, text = epub_parts(file_path(service, result))
    assert prose in "".join(chapters[0].itertext())
    assert opf.find(".//{http://purl.org/dc/elements/1.1/}creator").text == "A <Writer> & Co."
    assert "<First> & Other" in "".join(nav.itertext())
    assert not result["cover_included"]
    with zipfile.ZipFile(file_path(service, result)) as archive:
        assert not any(name.endswith((".png", ".jpg", ".ttf")) for name in archive.namelist())
