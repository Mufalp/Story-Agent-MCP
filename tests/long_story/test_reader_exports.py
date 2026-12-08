"""Reader exports preserve full chapter order at each deterministic story scale."""

import hashlib
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from services import ReaderExportService
from services.export_service import validate_epub


pytestmark = pytest.mark.long_story


@pytest.mark.parametrize("name", ["long_story_5", "long_story_50", "long_story_120"])
def test_all_reader_chapters_and_toc_at_scale(story_catalog, name):
    case = story_catalog.get(name)
    service = ReaderExportService(case.path.parent.parent)
    project_id = case.path.stem
    before = hashlib.sha256(case.path.read_bytes()).digest()
    txt = service.export_story("txt", project_id=project_id)
    epub = service.export_story("epub", project_id=project_id)
    directory = service.registry.root / "exports" / project_id
    text = (directory / txt["filename"]).read_text(encoding="utf-8")
    offsets = []
    for number in range(1, case.chapters + 1):
        heading = f"\nChapter {number}\n"
        assert text.count(heading) == 1
        offsets.append(text.index(heading))
    assert offsets == sorted(offsets)
    path = directory / epub["filename"]
    validate_epub(path, case.chapters)
    with ZipFile(path) as archive:
        nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        links = nav.findall(".//{*}nav/{*}ol//{*}a")
        assert [a.attrib["href"] for a in links] == [f"chapter_{i:04d}.xhtml" for i in range(1, case.chapters + 1)]
        for number in range(1, case.chapters + 1):
            chapter = ET.fromstring(archive.read(f"OEBPS/chapter_{number:04d}.xhtml"))
            assert chapter.find(".//{*}h1").text == f"Chapter {number}"
    assert epub["chapter_count"] == txt["chapter_count"] == case.chapters
    assert before == hashlib.sha256(case.path.read_bytes()).digest()
