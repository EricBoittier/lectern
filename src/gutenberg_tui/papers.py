"""Scientific papers: arXiv, Europe PMC and, through OpenAlex, any DOI."""

from __future__ import annotations

import os
import re
from html import escape
from urllib.parse import quote, urlsplit

import httpx
from lxml import html as lxml_html

from gutenberg_tui import documents, htmltext, net, remote
from gutenberg_tui import query as queries
from gutenberg_tui.catalog import Book
from gutenberg_tui.documents import local
from gutenberg_tui.net import BookNotAvailable, Progress
from gutenberg_tui.query import Query
from gutenberg_tui.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

ARXIV_API = "https://export.arxiv.org/api/query"
EPMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest"
OPENALEX_API = "https://api.openalex.org/works"
OPENALEX_FIELDS = "id,doi,title,ids,authorships,publication_date,open_access,best_oa_location,locations,abstract_inverted_index"

DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>?#]+")
ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?")
# Below this many characters a web page is probably just the abstract.
MIN_FULL_TEXT = 6000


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


def search_arxiv(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    if ARXIV_ID.fullmatch(query.raw.strip()):
        params = {"id_list": query.raw.strip()}
    else:
        wanted, unwanted = _clauses(query, {"": "all:", "title": "ti:", "author": "au:", "subject": "cat:"})
        wanted = [re.sub(r'^cat:"(.*)"$', r"cat:\1*", clause) for clause in wanted]
        if query.dated:
            first, last = query.span
            wanted.append(f"submittedDate:[{first:%Y%m%d}0000 TO {last:%Y%m%d}2359]")
        if not wanted:
            return []
        params = {
            "search_query": " ANDNOT ".join([" AND ".join(wanted), *unwanted]),
            "max_results": str(SEARCH_LIMIT),
            "sortBy": "submittedDate" if query.sort in ("new", "old") else "relevance",
            "sortOrder": "ascending" if query.sort == "old" else "descending",
        }
    root = documents.parse_xml(remote.get(http, ARXIV_API, params, tick, MAX_SEARCH_WAIT).content)
    books = []
    for entry in root:
        if local(entry) != "entry":
            continue
        fields: dict[str, list[str]] = {}
        for child in entry:
            value = child.get("term") if local(child) == "category" else " ".join("".join(child.itertext()).split())
            fields.setdefault(local(child), []).append(value or "")
        identifier = fields["id"][0].partition("/abs/")[2]
        if not identifier:  # arXiv reports errors as an entry
            continue
        books.append(make_book(
            "arxiv", identifier, fields.get("title", [""])[0], authors="; ".join(fields.get("author", [])),
            subjects="; ".join(fields.get("category", [])), issued=fields.get("published", [""])[0][:10],
            summary=fields.get("summary", [""])[0],
        ))
    return books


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
    data = remote.get_json(http, f"{EPMC_API}/search", params, tick, MAX_SEARCH_WAIT)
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
    "object-id", "inline-graphic", "custom-meta-group", "xref-group", "processing-meta",
}
_JATS_BLOCKS = {
    "p": "p", "list-item": "li", "caption": "div", "fig": "div", "table-wrap": "div",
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
            body = _tex(tex[0].text or "") if tex else " ".join("".join(element.itertext()).split())
            out.append(f" {escape(body)} " if name == "inline-formula" else f"<p>{escape(body)}</p>")
        elif name == "break":
            out.append("<br>")
        elif name == "ref-list":
            out.append("<h2>References</h2><ol>")
            for ref in element:
                if local(ref) == "ref":
                    words = " ".join(
                        t for c in ref if local(c) and local(c) != "label" for t in c.itertext() if t.strip()
                    )
                    out.append(f"<li>{escape(words)}</li>")
            out.append("</ol>")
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


def _tex(source: str) -> str:
    match = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", source, re.S)
    return " ".join((match.group(1) if match else source).split()).strip("$ ")


# -- OpenAlex --------------------------------------------------------------


def _openalex_params(**params: str) -> dict[str, str]:
    key = os.environ.get("OPENALEX_API_KEY")
    if key:
        params["api_key"] = key
    return params


def _openalex_book(work: dict) -> Book:
    doi = (work.get("doi") or "").removeprefix("https://doi.org/")
    key = doi or work["id"].rpartition("/")[2]
    access = work.get("open_access") or {}
    return make_book(
        "openalex", key, work.get("title") or key,
        authors="; ".join((a.get("author") or {}).get("display_name") or "" for a in (work.get("authorships") or [])[:12]),
        subjects="" if access.get("is_oa", True) else "no free copy known",
        issued=work.get("publication_date") or "",
        summary=_abstract(work.get("abstract_inverted_index")),
    )


def search_openalex(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    doi = find_doi(query.raw)
    if doi:
        return [_openalex_book(_openalex_work(http, doi, tick, MAX_SEARCH_WAIT))]
    words, filters = [], ["is_oa:true"]
    for term in query.terms:
        content = f'"{term.text}"' if term.phrase else term.text
        name = {"title": "title.search", "author": "raw_author_name.search", "subject": "abstract.search"}.get(term.field)
        if name and not term.negated:
            filters.append(f"{name}:{content}")
        else:
            words.append(f"NOT {content}" if term.negated else content)
    if query.after:
        filters.append(f"from_publication_date:{query.after.isoformat()}")
    if query.before:
        filters.append(f"to_publication_date:{query.before.isoformat()}")
    if query.language:
        filters.append(f"language:{query.language}")
    params = _openalex_params(
        filter=",".join(filters), per_page=str(SEARCH_LIMIT),
        select="id,doi,title,authorships,publication_date,open_access,abstract_inverted_index",
    )
    if words:
        params["search"] = " ".join(words)
    if query.sort in ("new", "old"):
        params["sort"] = "publication_date:" + ("desc" if query.sort == "new" else "asc")
    elif not words:
        params["sort"] = "cited_by_count:desc"
    data = remote.get_json(http, OPENALEX_API, params, tick, MAX_SEARCH_WAIT)
    return [_openalex_book(work) for work in data.get("results", [])]


def _openalex_work(http: httpx.Client, key: str, tick: Tick = no_tick, max_wait: float = remote.MAX_WAIT) -> dict:
    name = f"doi:{quote(key, safe='/')}" if key.startswith("10.") else quote(key, safe="")
    try:
        return remote.get_json(http, f"{OPENALEX_API}/{name}", _openalex_params(select=OPENALEX_FIELDS), tick, max_wait)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(key) from exc
        raise


def lookup_doi(http: httpx.Client, doi: str, tick: Tick = no_tick) -> Book:
    return _openalex_book(_openalex_work(http, doi, tick, MAX_SEARCH_WAIT))


def copies(work: dict) -> list[tuple[str, str]]:
    """Free copies of a work as (kind, key), the most readable ones first."""
    ids = work.get("ids") or {}
    found: dict[tuple[str, str], None] = {}
    locations = [work.get("best_oa_location")] + (work.get("locations") or [])
    locations = [place for place in locations if place and place.get("is_oa")]
    urls = [u for place in locations for u in (place.get("pdf_url"), place.get("landing_page_url")) if u]
    pmc = re.search(r"articles/(?:PMC)?(\d+)", ids.get("pmcid") or "")
    if pmc:
        found["epmc", f"PMC{pmc.group(1)}"] = None
    for url in [ids.get("arxiv") or "", *urls]:
        match = re.search(rf"arxiv\.org/(?:abs|pdf|html)/({ARXIV_ID.pattern})", url)
        if match:
            found["arxiv", match.group(1)] = None
    for url in urls:
        if urlsplit(url).scheme in ("http", "https") and "arxiv.org/" not in url:
            found["web", url] = None
    return list(found)


def openalex_text(http: httpx.Client, key: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    """The best free copy that can actually be read, else the abstract."""
    work = _openalex_work(http, key, tick)
    tried: list[str] = []
    short = ""
    for kind, where in copies(work)[:8]:
        tick()
        try:
            if kind == "epmc":
                content = epmc_text(http, where, tick)
            elif kind == "arxiv":
                content = arxiv_text(http, where, progress, tick)
            else:
                content = documents.extract(net.get_document(where, progress, http), tick).content
        except (httpx.HTTPError, httpx.InvalidURL, BookNotAvailable, documents.IsFeed, net.TooLarge) as exc:
            reason = "no readable text" if isinstance(exc, (BookNotAvailable, documents.IsFeed)) else net.describe(exc)
            tried.append(f"{where} ({reason})")
            continue
        if len(content) >= MIN_FULL_TEXT or kind != "web":
            return f"{content}\n\n[Copy: {where}]\n"
        tried.append(f"{where} (only a short page)")
        short = max(short, content, key=len)
    abstract = _abstract(work.get("abstract_inverted_index"))
    if not abstract and not short:
        raise BookNotAvailable(key)
    note = "No free full text could be read; this is all there is."
    if tried:
        note += "\n\nTried:\n\n" + "\n".join(f"  • {item}" for item in tried)
    return f"{work.get('title') or key}\n\n{abstract or short}\n\n{note}\n\n[https://doi.org/{key}]\n"


def _abstract(index: dict | None) -> str:
    places = sorted((place, word) for word, where in (index or {}).items() for place in where)
    return " ".join(word for _, word in places)
