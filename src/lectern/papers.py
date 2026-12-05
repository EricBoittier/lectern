"""Scientific papers: arXiv and Europe PMC."""

from __future__ import annotations

import re
from datetime import date
from html import escape
from urllib.parse import quote

import httpx
from lxml import html as lxml_html

from lectern import documents, htmltext, mathml, mathtext, net, remote
from lectern import query as queries
from lectern.catalog import Book
from lectern.documents import local
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

DATACITE_API = "https://api.datacite.org/dois"
EPMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest"

DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>?#]+")
ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?")


def find_doi(value: str) -> str | None:
    match = DOI.search(value)
    return match.group(0).rstrip(".,;)") if match else None


def _clauses(query: Query, names: dict[str, str]) -> tuple[list[str], list[str]]:
    """Wanted and unwanted terms as ``prefix"words"`` clauses.

    ``names`` maps our fields, and '' for anywhere, to the source's prefixes.
    """
    wanted, unwanted = [], []
    for term in query.terms:
        for value in [term.text] if term.phrase else term.words:
            (unwanted if term.negated else wanted).append(f'{names[term.field]}"{value}"')
    return wanted, unwanted


# -- arXiv -----------------------------------------------------------------
#
# arXiv registers its papers with DataCite, whose search is open, fast and not
# limited the way arXiv's own API is. Only the papers come from arXiv.

_FIELDS = {"title": ("titles.title",), "author": ("creators.name",), "subject": ("subjects.subject",)}


def _datacite_clause(term: queries.Term) -> str:
    clauses = []
    for value in _values(term):
        if term.field:
            clauses.append(f'{_FIELDS[term.field][0]}:"{value}"')
        else:
            clauses.append(f'(titles.title:"{value}"^4 OR creators.name:"{value}"^2 OR descriptions.description:"{value}")')
    return "(" + " AND ".join(clauses) + ")"


def _values(term: queries.Term) -> list[str]:
    if term.field == "subject":  # a category such as physics.chem-ph, whole
        return [re.sub(r'["\\]', "", term.raw or term.text)]
    return [term.text] if term.phrase else list(term.words)


def _submitted(first: date, last: date) -> str:
    """A clause for papers submitted about then; days are sorted out afterwards."""
    last = min(last, date.today())
    # Since April 2007 a paper's number starts with its year and month. One
    # submitted on a month's last days may get the next month's.
    start, end = first.year * 12 + first.month - 1, last.year * 12 + last.month
    if date(2007, 4, 1) <= first <= last and end - start <= 25:
        months = (divmod(month, 12) for month in range(start, end + 1))
        return "(" + " OR ".join(f"suffix:arxiv.{year % 100:02d}{month + 1:02d}*" for year, month in months) + ")"
    return f"publicationYear:[{first.year} TO {max(first.year, last.year)}]"


def arxiv_query(query: Query) -> str:
    """The query in DataCite's syntax, or '' if it asks for nothing."""
    wanted = [_datacite_clause(term) for term in query.positive]
    if query.dated:
        wanted.append(_submitted(*query.span))
    if not wanted:
        return ""
    return " AND ".join(wanted + [f"NOT {_datacite_clause(term)}" for term in query.negative])


def search_arxiv(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    number = re.fullmatch(rf"(?i:arxiv:)?\s*({ARXIV_ID.pattern})", query.raw.strip())
    if number:
        bare = re.sub(r"v\d+$", "", number.group(1))
        terms = f'doi:"10.48550/arxiv.{bare.lower()}"'
    else:
        terms = arxiv_query(query)
    if not terms:
        return []
    params = {
        "query": terms, "client-id": "arxiv.content", "page[size]": str(2 * SEARCH_LIMIT if query.dated else SEARCH_LIMIT),
        "sort": {"new": "-created", "old": "created"}.get(query.sort, "relevance"),
        "fields[dois]": "doi,titles,creators,dates,subjects,descriptions,publicationYear",
    }
    data = remote.get_json(http, DATACITE_API, params, tick, MAX_SEARCH_WAIT)
    books = [_arxiv_book(item["attributes"], number.group(1) if number else "") for item in data.get("data", [])]
    if query.dated and not number:
        first, last = query.span
        books = [book for book in books if first.isoformat() <= book.issued <= last.isoformat()]
    if query.sort in ("new", "old"):
        books.sort(key=lambda book: book.issued, reverse=query.sort == "new")
    elif query.sort == "title":
        books.sort(key=lambda book: book.title.lower())
    return books[:SEARCH_LIMIT]


def _arxiv_book(item: dict, key: str = "") -> Book:
    def readable(value: str) -> str:  # titles and abstracts hold LaTeX
        return re.sub(r"(?<!\\)\$([^$]+)\$", lambda match: mathtext.to_unicode(match.group(1)).replace("\n", " "), value)

    submitted = sorted(entry["date"][:10] for entry in item.get("dates") or [] if entry.get("dateType") == "Submitted" and entry.get("date"))
    abstract = next((d.get("description") or "" for d in item.get("descriptions") or [] if d.get("descriptionType") == "Abstract"), "")
    names = [subject["subject"] for subject in item.get("subjects") or [] if not subject["subject"].startswith("FOS:")]
    return make_book(
        "arxiv", key or re.sub(r"(?i)^10\.48550/arxiv\.", "", item["doi"]),
        readable((item.get("titles") or [{}])[0].get("title") or ""),
        authors="; ".join(creator.get("name") or "" for creator in item.get("creators") or []), subjects="; ".join(names),
        issued=submitted[0] if submitted else str(item.get("publicationYear") or ""), summary=readable(" ".join(abstract.split())),
    )


def arxiv_text(http: httpx.Client, identifier: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    try:
        page = net.get_document(f"https://arxiv.org/html/{quote(identifier)}", progress, http)
        tree = lxml_html.document_fromstring(page.data, parser=lxml_html.HTMLParser(encoding="utf-8"))
        articles = tree.xpath("//article[contains(@class, 'ltx_document')]")
        if articles:
            return documents.tree_text(articles[0], figures=True)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
    # No HTML version: extract the text of the PDF.
    try:
        page = net.get_document(f"https://arxiv.org/pdf/{quote(identifier)}", progress, http)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(identifier) from exc
        raise
    return documents.extract(page, tick).content


# -- Europe PMC ------------------------------------------------------------


def search_epmc(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    pmcid = re.fullmatch(r"(?i)pmc\d+", query.raw.strip())
    if pmcid:
        terms = f"PMCID:{pmcid.group(0).upper()}"
    else:
        wanted, unwanted = _clauses(query, {"": "", "title": "TITLE:", "author": "AUTH:", "subject": "KW:"})
        if query.dated:
            first, last = query.span
            wanted.append(f"FIRST_PDATE:[{first.isoformat()} TO {last.isoformat()}]")
        if query.language:
            wanted.append(f'LANG:"{query.language}"')
        if not wanted:
            return []
        terms = " AND ".join([f"({' AND '.join(wanted)})", "OPEN_ACCESS:y", "IN_EPMC:y"])
        terms += "".join(f" NOT {clause}" for clause in unwanted)
    params = {"query": terms, "format": "json", "pageSize": str(SEARCH_LIMIT), "resultType": "core"}
    if query.sort in ("new", "old"):
        params["sort"] = "FIRST_PDATE_D " + ("desc" if query.sort == "new" else "asc")
    return _epmc_books(remote.get_json(http, f"{EPMC_API}/search", params, tick, MAX_SEARCH_WAIT))


def _epmc_books(data: dict) -> list[Book]:
    return [
        make_book(
            "epmc", paper["pmcid"], paper.get("title", ""), authors=paper.get("authorString", ""),
            subjects=((paper.get("journalInfo") or {}).get("journal") or {}).get("title", ""), issued=paper.get("firstPublicationDate", ""),
            summary=documents.fragment_text(paper.get("abstractText") or ""),
        )
        for paper in data.get("resultList", {}).get("result", [])
        if paper.get("pmcid")
    ]


def epmc_text(http: httpx.Client, pmcid: str, tick: Tick = no_tick) -> str:
    try:
        response = remote.get(http, f"{EPMC_API}/{quote(pmcid, safe='')}/fullTextXML", tick=tick)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(pmcid) from exc
        raise
    return jats_text(response.content)


_JATS_SKIP = {
    "graphic", "media", "supplementary-material", "permissions", "journal-meta", "author-notes", "aff",
    "object-id", "inline-graphic", "alt-text", "custom-meta-group", "xref-group", "processing-meta",
}
_JATS_BLOCKS = {
    "p": "p", "list-item": "li", "caption": "div", "fig": "figure", "table-wrap": "figure",
    "abstract": "section", "sec": "section", "ack": "section", "body": "section", "back": "section",
    "disp-quote": "blockquote", "boxed-text": "section", "statement": "div", "verse-group": "div",
    "table": "table", "thead": "thead", "tbody": "tbody", "tr": "tr", "td": "td", "th": "th",
    "def-list": "dl", "def-item": "div", "term": "dt", "def": "dd", "fn": "p", "table-wrap-foot": "div",
}


def jats_text(data: bytes) -> str:
    """Plain text of a JATS article, the XML format of PubMed Central."""
    root = documents.parse_xml(data)
    out: list[str] = []

    def emit(element, depth: int) -> None:
        name = local(element)
        tail = escape(element.tail or "")
        if not name or name in _JATS_SKIP:
            out.append(tail)
            return
        if name in ("tex-math", "annotation"):
            out.append(escape(_tex(element.text or "")))
        elif name in ("inline-formula", "disp-formula"):
            tex = [e for e in element.iter() if local(e) == "tex-math"]
            if tex:
                source = escape(_tex(tex[0].text or ""), quote=True)
                display = "" if name == "inline-formula" else ' display="block"'
                out.append(f'<math alttext="{source}"{display}></math>')
            elif any(local(e) == "math" for e in element.iter()):
                formula = next(e for e in element.iter() if local(e) == "math")
                source = escape(mathml.to_tex(mathml.from_element(formula)), quote=True)
                display = "" if name == "inline-formula" else ' display="block"'
                out.append(f'<math alttext="{source}"{display}></math>')
            else:
                body = escape(" ".join("".join(element.itertext()).split()))
                out.append(f" {body} " if name == "inline-formula" else f"<p>{body}</p>")
        elif name == "break":
            out.append("<br>")
        elif name == "label" and local(element.getparent()) in ("fig", "table-wrap"):
            pass  # goes into the caption
        elif name == "caption" and local(element.getparent()) in ("fig", "table-wrap"):
            parent = element.getparent()
            label = next((" ".join("".join(c.itertext()).split()) for c in parent if local(c) == "label"), "")
            out.append(f"<figcaption>{escape(label)}{'. ' if label and not label.endswith('.') else ' '}{escape(element.text or '')}")
            for child in element:
                emit(child, depth)
            out.append("</figcaption>")
        elif name == "ref-list":
            out.append("<h2>References</h2>")
            number = 0
            for ref in element:
                if local(ref) == "ref":
                    number += 1
                    label = next((" ".join("".join(c.itertext()).split()) for c in ref if local(c) == "label"), "") or str(number)
                    words = _jats_reference(ref) or " ".join(
                        " ".join(t.split()) for c in ref if local(c) and local(c) != "label" for t in c.itertext() if t.strip()
                    )
                    out.append(f"<p>[{escape(label.strip('[]. '))}] {escape(words)}</p>")
        else:
            section = name in ("sec", "abstract", "ack")
            if name == "title":
                tag = "h2" if depth <= 1 else "h3"
                parent = element.getparent()
                if parent is not None and local(parent) == "caption":
                    tag = "p"
            elif name == "list":
                tag = "ol" if element.get("list-type") == "order" else "ul"
            else:
                tag = _JATS_BLOCKS.get(name, "span")
            has_title = any(local(child) == "title" for child in element)
            if name == "abstract" and not has_title:
                out.append("<h2>Abstract</h2>")
            if name == "ack" and not has_title:
                out.append("<h2>Acknowledgements</h2>")
            # fig/table labels run on into their captions
            end = ". " if name == "label" and not (element.text or "").rstrip().endswith(".") else ""
            out.append(f"<{tag}>{escape(element.text or '')}")
            for child in element:
                emit(child, depth + section)
            out.append(f"{end}</{tag}>")
        out.append(tail)

    meta = next((e for e in root.iter() if local(e) == "article-meta"), None)
    if meta is not None:
        title = next((e for e in meta.iter() if local(e) == "article-title"), None)
        if title is not None:
            out.append("<p>")
            emit(title, 0)
            out.append("</p>")
        names = []
        for contrib in meta.iter():
            if local(contrib) == "contrib":
                parts = {local(e): e.text or "" for e in contrib.iter()}
                name = f"{parts.get('given-names', '')} {parts.get('surname', '')}".strip() or parts.get("collab", "")
                names.append(name)
        if any(names):
            out.append(f"<p>{escape(', '.join(filter(None, names)))}</p>")
        for child in meta:
            if local(child) == "abstract":
                emit(child, 0)
    for child in root:
        if local(child) in ("body", "back", "floats-group"):
            emit(child, 0)
    return htmltext.convert("".join(out), figures=True)[0]


def _jats_reference(ref) -> str:
    """An entry as ``Smith J, Doe A, … et al. (2020). “Title.” Journal 12. doi:…``, from a structured citation."""
    citation = next((c for c in ref.iter() if local(c) in ("element-citation", "mixed-citation", "citation")), None)
    if citation is None:
        return ""

    def text(name: str) -> str:
        found = next((e for e in citation.iter() if local(e) == name), None)
        return " ".join("".join(found.itertext()).split()) if found is not None else ""

    names = []
    for person in citation.iter():
        if local(person) == "name":
            parts = {local(e): " ".join((e.text or "").split()) for e in person}
            initials = "".join(word[0] for word in re.split(r"[\s.-]+", parts.get("given-names", "")) if word)
            names.append(f"{parts.get('surname', '')} {initials}".strip())
        elif local(person) == "collab":
            names.append(" ".join("".join(person.itertext()).split()))
    title = text("article-title") or text("chapter-title")
    if not names or not (title or text("source")):
        return ""
    authors = ", ".join(names) if len(names) <= 3 else ", ".join(names[:2]) + ", … et al."
    out = authors + (f" ({text('year')})" if text("year") else "") + "."
    if title:
        out += f" “{title.rstrip('.')}.”"
    source = text("source")
    if source:
        out += f" {source}" + (f" {text('volume')}" if text("volume") else "") + "."
    ids = []
    for pub in citation.iter():
        if local(pub) == "pub-id" and pub.get("pub-id-type") in ("doi", "pmid", "pmcid", "arxiv"):
            kind = {"doi": "doi", "pmid": "PMID", "pmcid": "PMCID", "arxiv": "arXiv"}[pub.get("pub-id-type")]
            value = (pub.text or "").strip()
            ids.append(value if kind == "PMCID" else f"{kind}:{value}")
    uri = text("uri") or next((e.get("{http://www.w3.org/1999/xlink}href") for e in citation.iter() if local(e) == "ext-link"), "")
    if uri and not ids:
        ids.append(uri)
    return out + (" " + " · ".join(ids) if ids else "")


def _tex(source: str) -> str:
    match = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", source, re.S)
    return " ".join((match.group(1) if match else source).split()).strip("$ ")


# -- DOI --------------------------------------------------------------------


def lookup_doi(http: httpx.Client, doi: str, tick: Tick = no_tick) -> Book | None:
    """The open-access paper with a DOI, if Europe PMC has its full text."""
    params = {"query": f'DOI:"{doi}" AND OPEN_ACCESS:y AND IN_EPMC:y', "format": "json", "pageSize": "1", "resultType": "core"}
    books = _epmc_books(remote.get_json(http, f"{EPMC_API}/search", params, tick, MAX_SEARCH_WAIT))
    return books[0] if books else None
