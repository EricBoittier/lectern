"""The apparatus of a text: captions, citation markers and the list of references.

The converters write captions as ``[Figure 3] Text`` and each entry of a list
of references as its own paragraph, ``[12] Authors. Title. Venue, 2017.``,
after a heading such as REFERENCES. This module finds them again in the
paragraphs, for the reader to style them and to go from a marker to its entry,
and turns the entries into ``citation.Reference`` for BibTeX and Zotero.
"""

from __future__ import annotations

import re

from lectern.citation import Reference

CAPTION = re.compile(
    r"\[(?:Figure|Table|Algorithm|Listing|Scheme|Box|Chart|Plate)(?: [^\]\s]{1,12})?\]"
    r"|(?:Figure|Fig\.|Table|Algorithm|Listing)\s(?:[A-Z]?\d+[\w.]*|[IVX]+)(?<!\.)\s?[:.](?=\s)"
)
ENTRY = re.compile(r"\[([^\]\n]{1,40})\] (?=\S)")
HEADING = re.compile(
    r"(?i)(?:\d+(?:\.\d+)*\.?\s+)?(?:references?|bibliography|works cited|literature(?: cited)?|citations|notes(?: and references)?"
    r"|footnotes|sources|reference list|cited literature)"
)
# [1]  [12–14]  [3, 7]  [a]  [note 2]
MARKER = re.compile(r"\[(?:\d{1,4}(?:\s*[–-]\s*\d{1,4})?(?:\s*,\s*\d{1,4}(?:\s*[–-]\s*\d{1,4})?)*|[a-z]{1,2}|note \d{1,3})\]")
# (Smith et al., 2020)  (Pell, Kuang, & Chowell, 2018; Smirnova & Chowell, 2017)
AUTHOR_YEAR = re.compile(r"\((?:[A-Z][^()\d]{1,120}?,?\s\d{4}[a-z]?(?:;\s*)?)+\)")
_TITLE = re.compile(r"[\"“]([^\"”]{3,300})[\"”]")
_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+?)(?=[.,;)]?(?:\s|$))")
_ARXIV = re.compile(r"(?:arXiv:\s?|abs/)((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)", re.I)
_URL = re.compile(r"https?://\S+[^\s.,;)]")
_YEAR = re.compile(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)")

Span = tuple[int, int, str]  # start, end, kind


def is_heading(para: str) -> bool:
    return "\n" not in para and len(para) <= 40 and bool(HEADING.fullmatch(para.strip()))


def kinds(paras: list[str]) -> dict[int, str]:
    """"caption" and "entry" paragraphs, by index."""
    found: dict[int, str] = {}
    in_list = False
    for index, para in enumerate(paras):
        if para.startswith(" "):
            in_list = False
            continue
        if CAPTION.match(para):
            found[index] = "caption"
            continue
        if is_heading(para):
            in_list = True
            continue
        if in_list and ENTRY.match(para):
            found[index] = "entry"
        elif in_list and found.get(index - 1) == "entry":
            in_list = False
    return found


def spans(para: str, kind: str | None) -> list[Span]:
    """Kinds of style for parts of a paragraph: "caption", "label", "number", "title", "id", "marker"."""
    out: list[Span] = []
    if kind == "caption":
        match = CAPTION.match(para)
        out.append((0, len(para), "caption"))
        if match:
            out.append((0, match.end(), "label"))
        return out
    if kind == "entry":
        match = ENTRY.match(para)
        if match:
            out.append((0, match.end() - 1, "number"))
        title = _TITLE.search(para)
        if title:
            out.append((title.start(1), title.end(1), "title"))
        for pattern in (_DOI, _ARXIV, _URL):
            out += [(m.start(), m.end(), "id") for m in pattern.finditer(para)]
        return out
    for pattern in (MARKER, AUTHOR_YEAR):
        out += [(m.start(), m.end(), "marker") for m in pattern.finditer(para)]
    return out


def label_of(para: str) -> str:
    match = ENTRY.match(para)
    return match.group(1) if match else ""


def marker_at(para: str, offset: int) -> str | None:
    """The label of the citation at an offset: one number of ``[3, 7]``; ``Smith 2020`` for author and year."""
    for match in MARKER.finditer(para):
        if match.start() <= offset < match.end() + 1:
            inner = match.group(0)[1:-1]
            if not re.match(r"\d", inner):
                return inner
            parts = [(m.start() + match.start() + 1, m.group(0)) for m in re.finditer(r"\d+", inner)]
            before = [number for at, number in parts if at <= max(offset, match.start() + 1)]
            return before[-1] if before else parts[0][1]
    for match in AUTHOR_YEAR.finditer(para):
        if match.start() <= offset < match.end():
            pieces = match.group(0)[1:-1].split(";")
            at = match.start() + 1
            for piece in pieces:
                if offset < at + len(piece) + 1 or piece is pieces[-1]:
                    year = _YEAR.search(piece)
                    name = re.match(r"\s*([^\s,&]+)", piece)
                    return f"{name.group(1)} {year.group(1)}" if name and year else None
                at += len(piece) + 1
    return None


def find_entry(paras: list[str], found: dict[int, str], label: str, after: int = 0) -> int | None:
    """The entry paragraph for a marker's label, the first after paragraph ``after`` if any."""
    entries = [index for index, kind in found.items() if kind == "entry"]
    if re.fullmatch(r"\S+ \d{4}[a-z]?", label):  # author and year
        name, year = label.rsplit(" ", 1)
        matching = [i for i in entries if name.lower() in paras[i][:80].lower() and year[:4] in paras[i]]
    else:
        matching = [i for i in entries if label_of(paras[i]) == label]
    later = [i for i in matching if i > after]
    return (later or matching or [None])[0]


def from_entry(para: str) -> Reference:
    """A reference from the text of an entry; authors, title and year as far as they can be told."""
    body = ENTRY.sub("", para, count=1).strip()
    doi = _DOI.search(body)
    arxiv = _ARXIV.search(body)
    url = _URL.search(body)
    bare = _URL.sub(" ", _ARXIV.sub(" ", _DOI.sub(" ", body)))
    stated = re.search(r"\((1[5-9]\d\d|20\d\d)[a-z]?\)", bare)
    years = [stated.group(1)] if stated else _YEAR.findall(bare)
    title_match = _TITLE.search(body)
    authors: tuple[str, ...] = ()
    apa = re.match(r"(.+?)\s\((?:1[5-9]\d\d|20\d\d)[a-z]?\)\.?\s+(.+?)(?:\.\s|\.?$)", bare.strip())
    if title_match:
        title = title_match.group(1).strip().rstrip(".,")
        head = body[: title_match.start()]
    elif apa:  # Authors (2014). Title. Venue — the APA way
        head, title = apa.group(1), apa.group(2)
    else:  # Authors. Title. Venue — the arXiv and ACM way
        parts = [part.strip() for part in re.split(r"(?<![\s.][A-Z])\.\s+", body) if part.strip()]
        title = parts[1] if len(parts) >= 3 else (parts[0] if parts else body)
        head = parts[0] if len(parts) >= 3 else ""
    head = re.sub(r"\(\d{4}[a-z]?\)\.?\s*$", "", head).strip().rstrip(".")
    if head:
        separator = ";" if ";" in head else ","
        names = [n.strip() for n in re.split(rf"{separator}\s*|\s+and\s+|\s*&\s*", head) if n.strip() and n.strip() != "and" and "et al" not in n]
        if separator == ",":  # "Smith, J., Doe, A." pairs again
            if all(len(n.replace(".", "").replace(" ", "")) <= 3 for n in names[1::2]) and len(names) % 2 == 0:
                names = [f"{a}, {b}" for a, b in zip(names[::2], names[1::2])]
        authors = tuple(names[:50])
    kind = "preprint" if arxiv else "article" if doi else "webpage" if url and not years else "article"
    return Reference(
        kind, title=title.strip(), authors=authors, year=years[-1] if years else "",
        doi=doi.group(1).rstrip(".") if doi else "", arxiv=arxiv.group(1) if arxiv else "",
        url=url.group(0) if url else "",
    )


def entries(paras: list[str]) -> list[tuple[int, str]]:
    """The entry paragraphs of a text: (index, text)."""
    return [(index, paras[index]) for index, kind in sorted(kinds(paras).items()) if kind == "entry"]


def references(paras: list[str]) -> list[Reference]:
    return [from_entry(para) for _, para in entries(paras)]


def references_of(book) -> list[Reference]:
    """The references a saved text cites, in order (empty if it has no list of them)."""
    from lectern import gutenberg, paths, text

    path = paths.book_path(book.id)
    if not path.exists():
        return []
    return references(text.paragraphs(text.strip_boilerplate(gutenberg.read_book(path))))


def target(reference: Reference) -> str:
    """What to open for a reference: arXiv number, DOI or address."""
    return reference.arxiv or reference.doi or reference.url
