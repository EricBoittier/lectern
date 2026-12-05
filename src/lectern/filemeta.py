"""Title, authors and date of a file on this computer, without reading all of it.

EPUBs have them in their OPF package, PDFs in their document information,
Markdown in its front matter or first heading, HTML in its <title>. Anything
else, or a file whose metadata is junk, is named after the file.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from lectern import documents

HEAD_BYTES = 65536  # how much of a text file is read for its title
MAX_PDF_BYTES = 300_000_000  # larger PDFs are named after the file
# Titles that tools write when the author did not give one.
_JUNK_TITLE = re.compile(
    r"(?i)^(untitled|unknown|title|document\d*|slide \d+|microsoft (word|powerpoint) - .*|.*\.(docx?|pptx?|tex|dvi|pdf|indd|qxd)|"
    r"(c|t)?:?\\.*|/.*|[\W\d_]*)$"
)
_JUNK_AUTHOR = re.compile(r"(?i)^(unknown|administrator|admin|user|owner|author|[\W\d_]*)$")


@dataclass(frozen=True)
class Meta:
    title: str
    authors: str = ""
    issued: str = ""  # YYYY, YYYY-MM or YYYY-MM-DD
    language: str = ""
    subjects: str = ""
    ident: str = ""  # doi:… or isbn:…, to find the same book elsewhere


def identifier(value: str) -> str:
    """A DOI or ISBN in ``value`` as doi:… or isbn:…, else ''."""
    value = value.strip()
    doi = re.search(r"(?i)\b(10\.\d{4,9}/\S+)", value)
    if doi:
        return "doi:" + doi.group(1).rstrip(".,;").lower()
    digits = re.sub(r"[\s-]", "", re.sub(r"(?i)^(urn:)?isbn:?", "", value))
    if re.fullmatch(r"\d{9}[\dXx]|\d{13}", digits):
        return "isbn:" + isbn13(digits.upper())
    return ""


def isbn13(isbn: str) -> str:
    """ISBN-10 as ISBN-13, so that both spellings of one book match."""
    if len(isbn) == 13:
        return isbn
    core = "978" + isbn[:9]
    check = (10 - sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core)) % 10) % 10
    return core + str(check)


def title_from_name(path: Path) -> str:
    """A readable title made of a file name: pride_and_prejudice.pdf → pride and prejudice."""
    stem = path.stem if path.suffix else path.name
    spaced = re.sub(r"[_]+", " ", stem)
    if " " not in spaced:
        spaced = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", spaced)
    return " ".join(spaced.split()) or path.name


def date_prefix(value: str) -> str:
    """The leading date of a value such as 2019-03-00, D:20190312…, 2019."""
    value = value.strip().removeprefix("D:")
    match = re.match(r"(\d{4})(?:-?(\d\d))?(?:-?(\d\d))?", value)
    if not match:
        return ""
    parts = [part for part in match.groups() if part and part != "00"]
    if not 1000 <= int(parts[0]) <= 2999:
        return ""
    if len(parts) > 1 and not 1 <= int(parts[1]) <= 12:
        parts = parts[:1]
    return "-".join(parts[:3])


def _clean(value) -> str:
    return " ".join(str(value or "").replace("\0", "").split())


def describe(path: Path, read_content: bool = True) -> Meta:
    """What the file says about itself. Never raises for a broken file.

    With ``read_content`` false (a file not downloaded from the cloud, say),
    only the name is used.
    """
    fallback = Meta(title_from_name(path))
    if not read_content:
        return fallback
    suffix = path.suffix.lower()
    try:
        if suffix == ".epub":
            found = epub(path)
        elif suffix == ".pdf":
            found = pdf(path)
        elif suffix in (".md", ".markdown"):
            found = markdown(path)
        elif suffix in (".html", ".htm"):
            found = html(path)
        else:
            found = None
    except Exception:  # noqa: BLE001 - a broken file still gets listed by name
        found = None
    if found is None:
        return fallback
    title = found.title if found.title and not _JUNK_TITLE.match(found.title) else fallback.title
    authors = found.authors if not _JUNK_AUTHOR.match(found.authors) else ""
    return Meta(title, authors, found.issued, found.language, found.subjects, found.ident)


def epub(path: Path) -> Meta | None:
    """Dublin Core metadata of an EPUB's package document."""
    with zipfile.ZipFile(path) as archive:
        container = documents.parse_xml(archive.read("META-INF/container.xml"))
        package_path = next((e.get("full-path") for e in container.iter() if documents.local(e) == "rootfile"), None)
        if not package_path or archive.getinfo(package_path).file_size > 5_000_000:
            return None
        package = documents.parse_xml(archive.read(package_path))
    values: dict[str, list[str]] = {}
    for element in package.iter():
        name = documents.local(element)
        if name in ("title", "creator", "date", "language", "subject", "identifier"):
            text = _clean("".join(element.itertext()))
            role = next((v for k, v in element.attrib.items() if k.rpartition("}")[2] == "role"), "aut")
            if text and (name != "creator" or role == "aut"):
                values.setdefault(name, []).append(text)
    first = lambda name: (values.get(name) or [""])[0]
    return Meta(
        first("title"), "; ".join(dict.fromkeys(values.get("creator", []))), date_prefix(first("date")),
        first("language"), "; ".join(dict.fromkeys(values.get("subject", []))),
        next(filter(None, map(identifier, values.get("identifier", []))), ""),
    )


def pdf(path: Path) -> Meta | None:
    """The document information dictionary of a PDF."""
    if path.stat().st_size > MAX_PDF_BYTES:
        return None
    import logging

    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    reader = PdfReader(path)
    info = reader.metadata
    if not info:
        return None
    return Meta(
        _clean(info.get("/Title")), _clean(info.get("/Author")),
        date_prefix(_clean(info.get("/CreationDate"))), "", _clean(info.get("/Keywords")),
    )


def _head(path: Path) -> str:
    with open(path, "rb") as handle:
        return documents.decode(handle.read(HEAD_BYTES))


def markdown(path: Path) -> Meta | None:
    """The front matter's title, author and date, else the first heading."""
    head = _head(path)
    title = authors = issued = tags = ""
    front = re.match(r"\A---\r?\n(.*?)\r?\n---[ \t]*\r?\n", head, re.DOTALL)
    if front:
        for line in front.group(1).splitlines():
            key, _, value = line.partition(":")
            value = value.strip().strip("'\"")
            key = key.strip().lower()
            if key == "title":
                title = value
            elif key in ("author", "authors") and value:
                authors = value.strip("[]")
            elif key in ("date", "created") and value:
                issued = date_prefix(value)
            elif key == "tags" and value:
                tags = "; ".join(tag.strip(" #'\"") for tag in value.strip("[]").split(",") if tag.strip(" #'\""))
        head = head[front.end():]
    if not title:
        heading = re.search(r"(?m)^#\s+(.+?)\s*#*\s*$", head)
        title = heading.group(1) if heading else ""
    return Meta(_clean(title), _clean(authors), issued, "", tags)


def html(path: Path) -> Meta | None:
    head = _head(path)
    match = re.search(r"(?is)<title[^>]*>(.*?)</title>", head)
    if not match:
        return None
    import html as entities

    author = re.search(r'(?is)<meta\s+name=["\']author["\']\s+content=["\']([^"\']*)', head)
    return Meta(_clean(entities.unescape(match.group(1))), _clean(entities.unescape(author.group(1))) if author else "")
