"""Local pypub builder customizations for reader EPUB 3, not domain logic.

Uses pypub's assignment, build lifecycle, directory/container and packaging
APIs. Own templates avoid automatic covers and prose-altering HTML cleanup.
"""

from pathlib import Path

import pypub
from jinja2 import Environment, PackageLoader
from markupsafe import Markup
from pypub.builder import Assignment, EpubBuilder, copy_file, copy_static, epub_dirs


TEMPLATES = Environment(loader=PackageLoader("services", "export_templates"), autoescape=True)


class CanonicalChapterFactory:
    def render(self, logger, chapter, images, template, kwargs, **options):
        # Content is generated from escaped canonical text by export_service.
        # Never run pypub's HTML sanitizer, typography replacement or URL loader.
        return template.render(**kwargs, content=Markup(chapter.content.decode("utf-8"))).encode("utf-8")


class ReaderEpub(pypub.Epub):
    def assign_chapter(self):
        index = self.last_chapter - 1
        self.last_chapter += 1
        return Assignment("title" if index == 0 else f"chapter_{index:04d}",
                          "title.xhtml" if index == 0 else f"chapter_{index:04d}.xhtml", index + 1)


class ReaderBuilder(EpubBuilder):
    def __init__(self, epub, *, description, css, visible_toc):
        super().__init__(epub)
        self.description = description
        self.css = css
        self.visible_toc = visible_toc

    def begin(self):
        if self.dirs:
            return self.dirs
        self.template = TEMPLATES.get_template("page.xhtml.j2")
        self.dirs = epub_dirs(self.epub.epub_dir)
        copy_static("mimetype", self.dirs.basedir)
        copy_static("container.xml", self.dirs.metainf)
        (Path(self.dirs.styles) / "reader.css").write_text(self.css, encoding="utf-8")
        if self.epub.cover:
            self.cover = Path(self.epub.cover).name
            copy_file(self.epub.cover, self.dirs.images)
        return self.dirs

    def index(self):
        context = dict(epub=self.epub, uid=self.uid, description=self.description,
                       cover=self.cover, chapters=self.chapters[1:], title_page=self.chapters[0],
                       visible_toc=self.visible_toc,
                       modified=self.epub.date.strftime("%Y-%m-%dT%H:%M:%SZ"))
        for template, name in (("book.opf.j2", "book.opf"), ("book.ncx.j2", "book.ncx"),
                               ("nav.xhtml.j2", "nav.xhtml")):
            (Path(self.dirs.oebps) / name).write_text(TEMPLATES.get_template(template).render(**context), encoding="utf-8")
        if self.cover:
            (Path(self.dirs.oebps) / "cover.xhtml").write_text(
                TEMPLATES.get_template("cover.xhtml.j2").render(**context), encoding="utf-8")
