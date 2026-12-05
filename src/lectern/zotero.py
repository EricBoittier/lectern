"""Zotero: send references to the desktop app or to zotero.org, and read them back.

The desktop app (Zotero 7) listens on 127.0.0.1:23119. Its connector endpoints,
the ones the browser extension uses, add items; its local API (Settings →
Advanced → "Allow other applications on this computer to communicate with
Zotero") reads the library in the zotero.org web API's format. With an API key,
``WebClient`` does both through zotero.org instead.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import httpx

from lectern import activity
from lectern.citation import Reference
from lectern.net import USER_AGENT

LOCAL = "http://127.0.0.1:23119"
WEB = "https://api.zotero.org"
LOCAL_TIMEOUT = httpx.Timeout(30.0, connect=2.0)
WEB_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
PAGE = 100  # the most items the API returns at once
WRITE_BATCH = 50  # the most items the web API takes at once
SEARCH_LIMIT = 50
TAG = "lectern"

# lectern's kinds and Zotero's item types
TYPES = {
    "book": "book",
    "article": "journalArticle",
    "preprint": "preprint",
    "webpage": "webpage",
    "software": "computerProgram",
    "dataset": "dataset",
    "encyclopedia": "encyclopediaArticle",
    "forum": "forumPost",
}
KINDS = {value: key for key, value in TYPES.items()} | {
    "bookSection": "book",
    "magazineArticle": "article",
    "newspaperArticle": "article",
    "conferencePaper": "article",
    "report": "article",
    "thesis": "article",
    "blogPost": "webpage",
    "document": "webpage",
}
# Where each type keeps the publisher or site, as Zotero's schema names it.
PUBLISHER = {
    "book": "publisher",
    "journalArticle": "publicationTitle",
    "preprint": "repository",
    "webpage": "websiteTitle",
    "computerProgram": "company",
    "dataset": "repository",
    "encyclopediaArticle": "encyclopediaTitle",
    "forumPost": "forumTitle",
}
HAS_DOI = {"journalArticle", "preprint", "dataset"}
NO_LANGUAGE = {"computerProgram"}
AUTHOR = {"computerProgram": "programmer"}  # the primary creator type, where it is not "author"
# Fields read back into a reference's publisher, in order of preference.
SITE_FIELDS = (
    "publisher", "publicationTitle", "repository", "websiteTitle", "company",
    "encyclopediaTitle", "forumTitle", "blogTitle", "proceedingsTitle", "university", "institution",
)
SKIPPED = {"attachment", "note", "annotation"}


class ZoteroError(Exception):
    """Zotero could not do it; the message is for the user."""


@dataclass(frozen=True)
class Collection:
    key: str  # the API key, e.g. "ABCD2345"
    name: str
    parent: str = ""  # the parent's key


# Converting


def _creator(author: str, kind: str) -> dict:
    family, comma, given = author.partition(",")
    if comma and family.strip() and given.strip():
        return {"creatorType": kind, "firstName": given.strip(), "lastName": family.strip()}
    # Without "Family, Given" the order is unknown ("Plato", "Wikipedia contributors").
    return {"creatorType": kind, "name": author.strip(" ,")}


def _day(value: str) -> str:
    """An access date as Zotero takes it: YYYY-MM-DD."""
    return value.partition("T")[0].strip()


def item(reference: Reference) -> dict:
    """The Zotero API JSON for a reference (also what the connector takes)."""
    kind = TYPES.get(reference.kind, "webpage" if reference.url else "book")
    data: dict = {"itemType": kind, "title": reference.title}
    author = AUTHOR.get(kind, "author")
    data["creators"] = [_creator(name, author) for name in reference.authors if name.strip()]
    if reference.date or reference.year:
        data["date"] = reference.date or reference.year
    if reference.url:
        data["url"] = reference.url
    extra = []
    if reference.doi:
        if kind in HAS_DOI:
            data["DOI"] = reference.doi
        else:
            extra.append(f"DOI: {reference.doi}")
    if reference.arxiv:
        if kind == "preprint":
            data["archiveID"] = f"arXiv:{reference.arxiv}"
        else:
            extra.append(f"arXiv: {reference.arxiv}")
    if reference.publisher:
        data[PUBLISHER[kind]] = reference.publisher
    elif kind == "preprint" and reference.arxiv:
        data["repository"] = "arXiv"
    if reference.language and kind not in NO_LANGUAGE:
        data["language"] = reference.language
    if reference.accessed:
        data["accessDate"] = _day(reference.accessed)
    tags = dict.fromkeys(word.strip() for word in (*reference.keywords, TAG) if word.strip())
    data["tags"] = [{"tag": tag} for tag in tags]
    if reference.lectern_id:
        extra.append(f"lectern-id: {reference.lectern_id}")
    if reference.note:
        extra.append(reference.note)
    if extra:
        data["extra"] = "\n".join(extra)
    return data


def _extra(text: str) -> tuple[dict[str, str], str]:
    """The ``key: value`` lines of an Extra field, and the rest of it."""
    fields, rest = {}, []
    for line in text.splitlines():
        match = re.fullmatch(r"\s*([A-Za-z][\w -]*?)\s*:\s*(.+?)\s*", line)
        if match and match[1].lower() in ("doi", "arxiv", "lectern-id"):
            fields[match[1].lower()] = match[2]
        elif line.strip():
            rest.append(line.strip())
    return fields, "\n".join(rest)


def _author(creator: dict) -> str:
    if creator.get("name"):
        return creator["name"].strip()
    family, given = creator.get("lastName", "").strip(), creator.get("firstName", "").strip()
    return f"{family}, {given}" if family and given else family or given


def from_item(data: dict) -> Reference:
    """The reference for a Zotero item: its ``data`` or the whole API object."""
    data = data.get("data", data)
    kind = data.get("itemType", "")
    fields, note = _extra(data.get("extra", ""))
    date = data.get("date", "").strip()
    year = re.search(r"\b(\d{4})\b", date)
    arxiv = fields.get("arxiv", "")
    archive = data.get("archiveID", "")
    if archive.lower().startswith("arxiv:"):
        arxiv = archive.partition(":")[2].strip()
    lectern_id = fields.get("lectern-id", "")
    creators = data.get("creators", [])
    authors = [c for c in creators if c.get("creatorType") in ("author", "programmer")] or creators
    return Reference(
        kind=KINDS.get(kind, "webpage" if data.get("url") else "book"),
        title=data.get("title", "").strip(),
        authors=tuple(name for name in map(_author, authors) if name),
        year=year[1] if year else "",
        date=date,
        url=data.get("url", ""),
        doi=data.get("DOI", "") or fields.get("doi", ""),
        arxiv=arxiv,
        publisher=next((data[name] for name in SITE_FIELDS if data.get(name)), ""),
        language=data.get("language", ""),
        keywords=tuple(t["tag"] for t in data.get("tags", []) if t.get("tag") and t["tag"] != TAG),
        note=note,
        accessed=_day(data.get("accessDate", "")),
        lectern_id=int(lectern_id) if lectern_id.isdecimal() else 0,
    )


def _references(items: Iterable[dict]) -> list[Reference]:
    return [from_item(i) for i in items if i.get("data", i).get("itemType") not in SKIPPED]


def _collection(data: dict) -> Collection:
    data = data.get("data", data)
    return Collection(data["key"], data.get("name", ""), data.get("parentCollection") or "")


def _pages(http: httpx.Client, path: str, **params: str) -> Iterator[httpx.Response]:
    """GET every page of a listing."""
    start = 0
    while True:
        response = _check(http.get(path, params={**params, "start": str(start), "limit": str(PAGE)}))
        yield response
        total = response.headers.get("Total-Results", "")
        count = len(response.json()) if params.get("format") == "json" else _entries(response.text)
        start += count
        if count < PAGE or (total.isdecimal() and start >= int(total)):
            return


def _entries(bibtex: str) -> int:
    return len(re.findall(r"^@\w+\s*\{", bibtex, re.M))


def _check(response: httpx.Response) -> httpx.Response:
    """Raise a readable ``ZoteroError`` for an error answer."""
    if response.is_success:
        return response
    code, text = response.status_code, response.text.strip()[:200]
    host = response.request.url.host
    if code == 403 and "local api" in text.lower():
        raise ZoteroError(
            "Zotero's local API is off: turn on Settings → Advanced → "
            "\"Allow other applications on this computer to communicate with Zotero\""
        )
    if code in (401, 403) and host != "127.0.0.1":
        raise ZoteroError("zotero.org refused the API key (it needs library read and write access)")
    if code == 429:
        raise ZoteroError(f"{host} asks us to slow down; try again later")
    raise ZoteroError(f"{host} answered HTTP {code}" + (f": {text}" if text else ""))


# The desktop app


def local_client() -> httpx.Client:
    """A client for the desktop app; its requests must not look like a browser's."""
    headers = {
        "User-Agent": USER_AGENT,
        "X-Zotero-Connector-API-Version": "3",
        "Zotero-Allowed-Request": "1",
        "Zotero-API-Version": "3",
    }
    return httpx.Client(base_url=LOCAL, timeout=LOCAL_TIMEOUT, headers=headers)


def _with_local(http: httpx.Client | None, action):
    if http is not None:
        return action(http)
    with local_client() as http:
        return action(http)


def running(http: httpx.Client | None = None) -> bool:
    """Whether the Zotero desktop app is listening."""

    def ping(http: httpx.Client) -> bool:
        try:
            return http.get("/connector/ping", timeout=httpx.Timeout(3.0, connect=1.0)).is_success
        except httpx.HTTPError:
            return False

    return _with_local(http, ping)


def targets(http: httpx.Client | None = None) -> list[dict]:
    """The libraries and collections the connector can save to: ``id`` ("L1", "C12"), ``name``, ``level``."""

    def ask(http: httpx.Client) -> list[dict]:
        activity.report("waiting for Zotero")
        return _check(http.post("/connector/getSelectedCollection", json={})).json().get("targets", [])

    return _with_local(http, ask)


def save(references: list[Reference], collection: str | None = None, http: httpx.Client | None = None) -> int:
    """Add references to the desktop app's library; returns how many.

    They go where Zotero's own selection is, or into ``collection``: a name, or
    a connector target id such as "C12".
    """
    if not references:
        return 0

    def send(http: httpx.Client) -> int:
        try:
            return _send(http)
        except httpx.TransportError:
            raise ZoteroError("Zotero is not running") from None

    def _send(http: httpx.Client) -> int:
        target = None
        if collection:
            choices = targets(http)
            wanted = collection.casefold()
            target = next((t["id"] for t in choices if t.get("id") == collection), None) or next(
                (t["id"] for t in choices if str(t.get("name", "")).casefold() == wanted), None
            )
            if target is None:
                raise ZoteroError(f"Zotero has no collection called {collection!r}")
        session = secrets.token_hex(8)
        items = [item(r) | {"id": secrets.token_hex(4)} for r in references]
        body = {"sessionID": session, "uri": references[0].url, "items": items}
        activity.report("saving to Zotero")
        _check(http.post("/connector/saveItems", json=body))
        if target:
            _check(http.post("/connector/updateSession", json={"sessionID": session, "target": target}))
        return len(items)

    return _with_local(http, send)


def search(query: str, http: httpx.Client | None = None, limit: int = SEARCH_LIMIT) -> list[Reference]:
    """Items of the desktop library matching words of title, creator or year."""

    def ask(http: httpx.Client) -> list[Reference]:
        activity.report("searching Zotero")
        params = {"q": query, "format": "json", "limit": str(limit)}
        return _references(_check(http.get("/api/users/0/items/top", params=params)).json())

    return _with_local(http, ask)


def collections(http: httpx.Client | None = None) -> list[Collection]:
    """The desktop library's collections."""

    def ask(http: httpx.Client) -> list[Collection]:
        activity.report("waiting for Zotero")
        pages = _pages(http, "/api/users/0/collections", format="json")
        return [_collection(c) for page in pages for c in page.json()]

    return _with_local(http, ask)


def export_bibtex_local(collection_key: str | None = None, http: httpx.Client | None = None) -> str:
    """The desktop library, or one collection of it, as BibTeX made by Zotero."""
    path = f"/api/users/0/collections/{collection_key}/items/top" if collection_key else "/api/users/0/items/top"

    def ask(http: httpx.Client) -> str:
        activity.report("exporting from Zotero")
        return "\n".join(page.text.strip() for page in _pages(http, path, format="bibtex") if page.text.strip())

    return _with_local(http, ask)


# zotero.org


class WebClient:
    """A zotero.org user library, with an API key from zotero.org/settings/keys."""

    def __init__(self, user_id: str | int, api_key: str, http: httpx.Client | None = None) -> None:
        self.user_id = str(user_id)
        headers = {"User-Agent": USER_AGENT, "Zotero-API-Version": "3", "Zotero-API-Key": api_key}
        if http is None:
            http = httpx.Client(base_url=WEB, timeout=WEB_TIMEOUT, headers=headers, follow_redirects=True)
        else:
            http.headers.update(headers)
        self._http = http

    def __repr__(self) -> str:  # never show the key
        return f"WebClient(user_id={self.user_id!r})"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> WebClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def _base(self) -> str:
        return f"/users/{self.user_id}"

    def save(self, references: list[Reference], collection_key: str | None = None) -> list[str]:
        """Add references to the library; returns the new items' keys."""
        keys = []
        for start in range(0, len(references), WRITE_BATCH):
            batch = [item(r) for r in references[start : start + WRITE_BATCH]]
            if collection_key:
                batch = [data | {"collections": [collection_key]} for data in batch]
            activity.report("saving to zotero.org")
            headers = {"Zotero-Write-Token": secrets.token_hex(16)}
            answer = _check(self._http.post(f"{self._base}/items", json=batch, headers=headers)).json()
            failed = answer.get("failed") or {}
            if failed:
                first = next(iter(failed.values()))
                raise ZoteroError(f"zotero.org rejected {len(failed)} item(s): {first.get('message', '')}".strip())
            for index in sorted(answer.get("success", {}), key=int):
                keys.append(answer["success"][index])
        return keys

    def search(self, query: str, limit: int = SEARCH_LIMIT) -> list[Reference]:
        """Items matching words of title, creator or year."""
        activity.report("searching zotero.org")
        params = {"q": query, "format": "json", "limit": str(limit)}
        return _references(_check(self._http.get(f"{self._base}/items/top", params=params)).json())

    def collections(self) -> list[Collection]:
        """The library's collections."""
        activity.report("waiting for zotero.org")
        pages = _pages(self._http, f"{self._base}/collections", format="json")
        return [_collection(c) for page in pages for c in page.json()]
