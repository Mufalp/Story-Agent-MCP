"""Reader exports: one consistent canon snapshot, multiple renderers, no canon writes."""

import io
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from html import escape
from pathlib import Path
from xml.etree import ElementTree as ET

from database import ReadOnlyDatabase
from .project_service import ProjectRegistry


MAX_EXPORT_BYTES = 64 * 1024 * 1024
SCENE_BREAK = re.compile(r"^\s*(?:\*\s*\*\s*\*|---+|___+)\s*$")
CSS = """body { line-height: 1.5; } h1,h2 { text-align: center; }
p { margin: 0 0 .8em; } .scene-break { text-align: center; margin: 1.5em; }
img { max-width: 100%; height: auto; } .draft { font-weight: bold; }
"""


class ExportError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class BookChapter:
    number: int
    title: str
    content: str
    is_draft: bool = False


@dataclass(frozen=True, slots=True)
class BookExportModel:
    title: str
    author: str
    description: str
    chapters: tuple[BookChapter, ...]


def text_blocks(content: str):
    """Keep explicit separators and paragraph boundaries; never invent scenes."""
    paragraph = []
    for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        separator = bool(SCENE_BREAK.fullmatch(line))
        if separator or not line.strip():
            if paragraph:
                yield "paragraph", "\n".join(paragraph)
                paragraph = []
            if separator:
                yield "scene", "* * *"
        else:
            paragraph.append(line)
    if paragraph:
        yield "paragraph", "\n".join(paragraph)


def chapter_heading(chapter, numbers=True, titles=True):
    parts = ([f"Chapter {chapter.number}"] if numbers else [])
    if titles and chapter.title:
        parts.append(chapter.title)
    if chapter.is_draft:
        parts.insert(0, "DRAFT")
    return parts


def render_txt(book, *, numbers=True, titles=True):
    sections = [book.title + (f"\n{book.author}" if book.author else "")]
    for chapter in book.chapters:
        heading = "\n".join(chapter_heading(chapter, numbers, titles))
        body = "\n\n".join(text for _, text in text_blocks(chapter.content))
        sections.append((heading + "\n\n" if heading else "") + body)
    return ("\n\n" + "=" * 30 + "\n\n").join(sections).rstrip() + "\n"


def validate_cover(path: Path):
    from PIL import Image

    if path.stat().st_size > 10 * 1024 * 1024:
        raise ExportError("invalid_cover", "Cover must be a PNG or JPEG smaller than 10 MiB.")
    data = path.read_bytes()
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"PNG", "JPEG"} or image.width * image.height > 40_000_000:
                raise ValueError("unsupported cover")
            extension = "png" if image.format == "PNG" else "jpg"
            image.verify()
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise ExportError("invalid_cover", "Cover must be a valid bounded PNG or JPEG image.") from exc
    return extension, data


def render_epub(book, destination, *, numbers=True, titles=True, toc=True, cover=None):
    from datetime import datetime, timezone
    import pypub
    from .epub_renderer import CanonicalChapterFactory, ReaderBuilder, ReaderEpub

    output = ReaderEpub(book.title, creator=book.author, publisher="", language="und",
        date=datetime.now(timezone.utc), factory=CanonicalChapterFactory(),
        builder_factory=lambda epub: ReaderBuilder(epub, description=book.description, css=CSS, visible_toc=toc))
    title_page = f"<h1>{escape(book.title)}</h1>" + (f"<p>{escape(book.author)}</p>" if book.author else "")
    output.add_chapter(pypub.Chapter(book.title, title_page.encode("utf-8")))
    for index, chapter in enumerate(book.chapters, 1):
        headings = chapter_heading(chapter, numbers, titles)
        label = " — ".join(headings) or f"Section {index}"
        # DRAFT remains an explicit label even when heading visibility is disabled.
        header = ""
        if chapter.is_draft:
            header += '<p class="draft">DRAFT — Uncommitted preview</p>'
            headings = headings[1:]
        for level, heading in enumerate(headings, 1):
            header += f"<h{min(level, 2)}>{escape(heading)}</h{min(level, 2)}>"
        body = "".join('<div class="scene-break" role="separator">* * *</div>' if kind == "scene"
                       else f"<p>{escape(text).replace(chr(10), '<br/>')}</p>"
                       for kind, text in text_blocks(chapter.content))
        output.add_chapter(pypub.Chapter(label, (header + body).encode("utf-8")))
    # pypub owns temporary build cleanup and ZIP/container packaging. Never use
    # its default automatic-cover or network-capable HTML factory paths.
    with tempfile.TemporaryDirectory(prefix=".cover-", dir=Path(destination).parent) as directory:
        if cover:
            extension, data = cover
            path = Path(directory) / f"cover.{extension}"
            path.write_bytes(data)
            output.cover = str(path)
        output.create(str(destination))
    validate_epub(destination, len(book.chapters), bool(cover))


def validate_epub(path, chapter_count, has_cover=False):
    """Offline container, XML, manifest, spine and navigation validation."""
    ns = {"o": "http://www.idpf.org/2007/opf", "h": "http://www.w3.org/1999/xhtml"}
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() or archive.read("mimetype") != b"application/epub+zip":
            raise ExportError("invalid_epub", "EPUB container validation failed.")
        root = ET.fromstring(archive.read("META-INF/container.xml"))
        opf_path = next(node.attrib["full-path"] for node in root.iter() if node.tag.endswith("rootfile"))
        folder = str(Path(opf_path).parent)
        package = ET.fromstring(archive.read(opf_path))
        items = {item.attrib["id"]: item for item in package.findall("o:manifest/o:item", ns)}
        for item in items.values():
            archive.getinfo(f"{folder}/{item.attrib['href']}")
        spine = [items[item.attrib["idref"]].attrib["href"] for item in package.findall("o:spine/o:itemref", ns)]
        expected = [f"chapter_{i:04d}.xhtml" for i in range(1, chapter_count + 1)]
        if [name for name in spine if name.startswith("chapter_")] != expected:
            raise ExportError("invalid_epub", "EPUB chapter order validation failed.")
        nav_item = next(item for item in items.values() if "nav" in item.attrib.get("properties", "").split())
        nav = ET.fromstring(archive.read(f"{folder}/{nav_item.attrib['href']}"))
        links = [a.attrib["href"] for a in nav.findall(".//h:nav/h:ol//h:a", ns)]
        if links != expected:
            raise ExportError("invalid_epub", "EPUB navigation order validation failed.")
        for name in expected:
            ET.fromstring(archive.read(f"{folder}/{name}"))
        if has_cover and not any("cover-image" in item.attrib.get("properties", "").split() for item in items.values()):
            raise ExportError("invalid_epub", "EPUB cover reference is missing.")


class ReaderExportService:
    def __init__(self, registry_root):
        self.registry = ProjectRegistry(registry_root, read_only=True)

    def load_book(self, project_id=None, *, author="", include_draft=False):
        project_id = project_id or self.registry.selected_project_id()
        if not project_id:
            raise ExportError("no_project_selected", "Select a story project before exporting.")
        path = self.registry.registered_database_path(project_id)
        database = ReadOnlyDatabase(path)
        database.initialize()  # Refuse incompatible schemas; export never migrates.
        with database.connect() as connection:
            connection.execute("BEGIN")
            metadata = connection.execute("SELECT title, premise FROM story_metadata WHERE id=1").fetchone()
            if not metadata:
                raise ExportError("story_not_initialized", "Initialize the selected story before exporting.")
            rows = connection.execute("SELECT number,title,content FROM chapters ORDER BY number").fetchall()
            chapters = [BookChapter(row["number"], row["title"], row["content"]) for row in rows]
            if include_draft:
                drafts = connection.execute("SELECT chapter_number,title,content FROM draft_chapters WHERE status IN ('in_progress','ready_for_commit')").fetchall()
                if len(drafts) > 1:
                    raise ExportError("invalid_draft", "More than one active draft exists.")
                chapters.extend(BookChapter(row["chapter_number"], row["title"], row["content"], True) for row in drafts)
        if not chapters:
            raise ExportError("no_chapters", "There are no chapters to export.")
        numbers = [chapter.number for chapter in chapters if not chapter.is_draft]
        if any(type(n) is not int or n < 1 for n in numbers) or len(set(numbers)) != len(numbers):
            raise ExportError("invalid_chapters", "Canonical chapter numbers are invalid.")
        if any(not isinstance(c.content, str) or not c.content.strip() or not isinstance(c.title, str) for c in chapters):
            raise ExportError("invalid_chapters", "Chapter text is unreadable or empty.")
        for text in [metadata["title"], metadata["premise"], author, *(c.content + c.title for c in chapters)]:
            if not isinstance(text, str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]", text):
                raise ExportError("invalid_text", "Story text contains unsupported control characters.")
        return project_id, BookExportModel(metadata["title"], author, metadata["premise"], tuple(chapters))

    def _directory(self, project_id, *, create=False):
        self.registry.get_project(project_id)  # Registered ID validation, never paths.
        base = self.registry.root / "exports"
        directory = base / project_id
        if base.is_symlink() or directory.is_symlink():
            raise ExportError("unsafe_export_path", "Export directory must not be a symbolic link.")
        if create:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def export_story(self, format="epub", *, project_id=None, profile="reader", author="",
                     include_draft=False, include_toc=True, include_chapter_numbers=True,
                     include_chapter_titles=True, cover_path=None):
        if format not in {"txt", "epub"} or profile not in {"reader", "plain", "preview"}:
            raise ExportError("invalid_export_options", "Choose EPUB/TXT and reader/plain/preview.")
        if include_draft and profile != "preview":
            raise ExportError("draft_requires_preview", "Drafts require the explicit preview profile.")
        if len(author) > 200 or "\n" in author or "\r" in author:
            raise ExportError("invalid_author", "Author must be one line, at most 200 characters.")
        if cover_path and format != "epub":
            raise ExportError("invalid_cover", "Covers are supported only for EPUB.")
        cover = validate_cover(Path(cover_path)) if cover_path else None
        project_id, book = self.load_book(project_id, author=author, include_draft=include_draft)
        directory = self._directory(project_id, create=True)
        stem = re.sub(r"[^\w-]+", "_", book.title, flags=re.UNICODE).strip("_.-")[:80] or "Story"
        stem = stem.encode("utf-8")[:180].decode("utf-8", errors="ignore")
        if profile == "preview":
            stem += "_preview"
        # Build and validate before publishing; exclusive hard-link publication
        # is atomic and cannot overwrite another concurrent export.
        with tempfile.TemporaryDirectory(prefix=".reader-", dir=directory) as temporary:
            staged = Path(temporary) / ("book." + format)
            if format == "txt":
                staged.write_text(render_txt(book, numbers=include_chapter_numbers, titles=include_chapter_titles), encoding="utf-8", newline="\n")
            else:
                render_epub(book, staged, numbers=include_chapter_numbers, titles=include_chapter_titles, toc=include_toc, cover=cover)
            if staged.stat().st_size > MAX_EXPORT_BYTES:
                raise ExportError("export_too_large", "Reader exports are limited to 64 MiB.")
            staged.chmod(0o600)
            for suffix in range(1, 10001):
                filename = f"{stem}{'' if suffix == 1 else '_' + str(suffix)}.{format}"
                try:
                    os.link(staged, directory / filename)
                    break
                except FileExistsError:
                    continue
            else:
                raise ExportError("export_name_exhausted", "Too many exports share this title.")
        return {"ok": True, "project_id": project_id, "format": format, "profile": profile,
                "filename": filename, "resource_uri": f"story://exports/{project_id}/{filename}",
                "chapter_count": sum(not c.is_draft for c in book.chapters),
                "draft_included": any(c.is_draft for c in book.chapters), "cover_included": bool(cover),
                "bytes": (directory / filename).stat().st_size}

    def read_export(self, project_id, filename):
        if not re.fullmatch(r"[\w-]{1,100}\.(?:epub|txt)", filename, flags=re.UNICODE):
            raise ExportError("invalid_export_reference", "Invalid reader export reference.")
        path = self._directory(project_id) / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_EXPORT_BYTES:
            raise ExportError("export_not_found", "Reader export is unavailable.")
        return path.read_bytes()
