"""Searching the web with a search engine of the reader's choice.

DuckDuckGo (its HTML page, no key), Startpage (its page), SearXNG (an
instance's JSON API) and, with a key of the reader's, the APIs of Brave
Search, Kagi and Google Programmable Search. Google is never scraped.

The engine is a setting (``websearch_engine`` in the catalogue's meta table)
and can be chosen for one query with a prefix such as ``!brave`` or ``!ddg``.
API keys live in the macOS Keychain or the Secret Service (service
``lectern-websearch``), else in memory for the session, or in the environment
(``BRAVE_API_KEY``, ``KAGI_API_KEY``, ``GOOGLE_API_KEY``); never in a file.

Results open like any web page, or in the source that knows them better
(arXiv, Wikipedia, GitHub, ...).
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from collections.abc import Callable
from urllib.parse import parse_qs, quote_plus, urlsplit

import httpx
from lxml import html as lxml_html

from lectern import mail, net, remote
from lectern.catalog import Book
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

SOURCE = "websearch"
NAME = "Web search"
SERVICE = "lectern-websearch"  # the name of the keys in the keychain

ENGINE_KEY = "websearch_engine"  # settings in the catalogue's meta table
SEARXNG_KEY = "websearch_searxng"
GOOGLE_CX_KEY = "websearch_google_cx"

TIMEOUT = httpx.Timeout(20.0, connect=10.0)
MIN_INTERVAL = 1.5  # seconds between two requests to one engine


@dataclass(frozen=True)
class Engine:
    id: str
    name: str
    prefixes: tuple[str, ...]  # ``!ddg`` and the like, without the ``!``
    needs_key: bool = False
    key_env: str = ""  # an environment variable that may hold the key
    key_help: str = ""


ENGINES = {
    engine.id: engine
    for engine in (
        Engine("ddg", "DuckDuckGo", ("ddg", "duckduckgo", "d")),
        Engine(
            "brave", "Brave Search", ("brave", "b"), True, "BRAVE_API_KEY",
            "a key of the Brave Search API (api-dashboard.search.brave.com; the free plan will do)",
        ),
        Engine("kagi", "Kagi", ("kagi", "k"), True, "KAGI_API_KEY", "a Kagi Search API token (kagi.com/settings?p=api)"),
        Engine("startpage", "Startpage", ("startpage", "sp")),
        Engine(
            "google", "Google", ("google", "g"), True, "GOOGLE_API_KEY",
            "a Google Programmable Search API key and a search engine ID (cx), both from programmablesearchengine.google.com",
        ),
        Engine("searxng", "SearXNG", ("searxng", "searx", "sx")),
    )
}
DEFAULT_ENGINE = "ddg"
_PREFIXES = {prefix: engine.id for engine in ENGINES.values() for prefix in engine.prefixes}


class SearchError(Exception):
    """The engine could not be used; the message is for the reader."""


@dataclass
class Settings:
    engine: str = DEFAULT_ENGINE
    searxng: str = ""  # an instance's address, e.g. https://searx.example.org
    google_cx: str = ""  # the ID of a Programmable Search Engine


settings = Settings()


def configure(get_meta: Callable[[str, str], str]) -> Settings:
    """Read the settings from the catalogue's meta table (at start, and after a change)."""
    engine = get_meta(ENGINE_KEY, DEFAULT_ENGINE)
    settings.engine = engine if engine in ENGINES else DEFAULT_ENGINE
    settings.searxng = get_meta(SEARXNG_KEY, "").strip()
    settings.google_cx = get_meta(GOOGLE_CX_KEY, "").strip()
    return settings


def save(set_meta: Callable[[str, str], None], engine: str | None = None, searxng: str | None = None, google_cx: str | None = None) -> None:
    """Change the settings given, both here and in the meta table."""
    if engine is not None:
        if engine not in ENGINES:
            raise ValueError(f"unknown search engine {engine!r}")
        settings.engine = engine
        set_meta(ENGINE_KEY, engine)
    if searxng is not None:
        searxng = normalise_instance(searxng) if searxng.strip() else ""
        settings.searxng = searxng
        set_meta(SEARXNG_KEY, searxng)
    if google_cx is not None:
        settings.google_cx = google_cx.strip()
        set_meta(GOOGLE_CX_KEY, settings.google_cx)


def normalise_instance(value: str) -> str:
    """A SearXNG instance's address, without a trailing slash; only http(s)."""
    value = value.strip().rstrip("/")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    try:
        parts.port  # noqa: B018 - raises for "javascript:alert(1)" and the like
    except ValueError:
        parts = urlsplit("")
    if parts.scheme not in ("http", "https") or not parts.hostname or any(char.isspace() for char in value):
        raise ValueError("that is not the address of a SearXNG instance")
    return value


_FILTER = re.compile(r"(?i)(lang|date|year|after|before|era|sort|kind):\S*")
_FIELD = re.compile(r"(?i)^(-?)(title|author|subject):")


def split_engine(text: str, default: str | None = None) -> tuple[str, str]:
    """The engine a query asks for with ``!name``, and the query for the engine.

    Lectern's own filters (``date:``, ``sort:`` ...) are left out, its fields
    (``title:``) keep their words, and ``!word`` becomes the engines' ``-word``.
    """
    engine = default or settings.engine
    words = []
    for word in text.split():
        chosen = _PREFIXES.get(word[1:].lower()) if word.startswith("!") else None
        if chosen:
            engine = chosen
        elif _FILTER.fullmatch(word):
            continue
        else:
            word = _FIELD.sub(r"\1", word)
            if word.startswith("!") and len(word) > 1:
                word = "-" + word[1:]
            if word and word != "-":
                words.append(word)
    return engine, " ".join(words)


# -- keys --------------------------------------------------------------------

_session: dict[str, str] = {}


def get_key(engine: str) -> str | None:
    """The engine's API key: the environment, this session, then the keychain."""
    spec = ENGINES[engine]
    if spec.key_env and os.environ.get(spec.key_env, "").strip():
        return os.environ[spec.key_env].strip()
    if engine in _session:
        return _session[engine]
    kind = mail.keychain()
    try:
        if kind == "macos":
            done = mail._run(["security", "find-generic-password", "-s", SERVICE, "-a", engine, "-w"])
        elif kind == "secret-tool":
            done = mail._run(["secret-tool", "lookup", "service", SERVICE, "account", engine])
        else:
            return None
    except subprocess.TimeoutExpired as exc:
        raise SearchError(mail.KEYCHAIN_DIALOG if kind == "macos" else "the keyring did not answer: unlock it, then try again") from exc
    except (OSError, subprocess.SubprocessError):
        return None
    key = done.stdout.strip() if done.returncode == 0 else ""
    return key or None


def set_key(engine: str, key: str) -> str:
    """Keep an engine's API key; returns where it went."""
    key = key.strip()
    if not key or any(char in key for char in "\r\n"):
        raise ValueError("a key is one line of text")
    kind = mail.keychain()
    try:
        if kind == "macos":
            # Through stdin in interactive mode: an argument would show in ps.
            command = " ".join([
                "add-generic-password", "-U", "-s", mail._security_quote(SERVICE), "-a", mail._security_quote(engine),
                "-l", mail._security_quote(f"Lectern web search ({ENGINES[engine].name})"), "-w", mail._security_quote(key),
            ])
            done = mail._run(["security", "-i"], command + "\n")
        elif kind == "secret-tool":
            done = mail._run(["secret-tool", "store", f"--label=Lectern web search ({ENGINES[engine].name})", "service", SERVICE, "account", engine], key)
        else:
            done = None
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 0:
        _session.pop(engine, None)
        return mail.KEYCHAIN_NAMES[kind]
    _session[engine] = key
    return mail.KEYCHAIN_NAMES["session"]


def forget_key(engine: str) -> None:
    _session.pop(engine, None)
    kind = mail.keychain()
    try:
        if kind == "macos":
            mail._run(["security", "delete-generic-password", "-s", SERVICE, "-a", engine])
        elif kind == "secret-tool":
            mail._run(["secret-tool", "clear", "service", SERVICE, "account", engine])
    except (OSError, subprocess.SubprocessError):
        pass


def missing(engine: str) -> str:
    """What an engine still needs before it can search, or ''."""
    if engine == "searxng" and not settings.searxng:
        return "SearXNG needs the address of an instance (Settings, or the action websearch_settings)"
    if engine == "google" and not settings.google_cx:
        return "Google needs a search engine ID (cx) and an API key of Programmable Search; it is never scraped"
    return ""


# -- search ------------------------------------------------------------------

_lock = threading.Lock()
_last: dict[str, float] = {}


def _pause(engine: str, tick: Tick) -> None:
    """Keep MIN_INTERVAL between two requests to one engine."""
    with _lock:
        wait = _last.get(engine, 0.0) + MIN_INTERVAL - time.monotonic()
        _last[engine] = time.monotonic() + max(wait, 0.0)
    if wait > 0:
        remote.wait(wait, tick)


def client() -> httpx.Client:
    """net's client (its user agent), with a shorter timeout."""
    http = net.client()
    http.timeout = TIMEOUT
    http.headers["Accept-Language"] = "en;q=0.9, *;q=0.5"
    return http


def search(text: str, tick: Tick = no_tick, engine: str | None = None, http: httpx.Client | None = None) -> list[Book]:
    """Search the web. ``text`` may start with ``!engine``. Blocking.

    Raises ``SearchError`` when the engine cannot be used, and
    ``httpx.HTTPError`` on network errors.
    """
    engine, words = split_engine(text, engine)
    if not words:
        return []
    problem = missing(engine)
    if problem:
        raise SearchError(problem)
    spec = ENGINES[engine]
    key = get_key(engine) if spec.needs_key else None
    if spec.needs_key and not key:
        raise SearchError(f"{spec.name} needs {spec.key_help}; set it with the action websearch_key")
    _pause(engine, tick)
    if http is None:
        with client() as own:
            return _search(engine, words, key, own, tick)
    return _search(engine, words, key, http, tick)


def _search(engine: str, words: str, key: str | None, http: httpx.Client, tick: Tick) -> list[Book]:
    name = ENGINES[engine].name
    if engine == "ddg":
        response = remote.get(http, "https://html.duckduckgo.com/html/", {"q": words, "kl": "wt-wt"}, tick, MAX_SEARCH_WAIT)
        found = parse_duckduckgo(response.text)
        if not found and "anomaly" in response.text.lower():
            raise SearchError("DuckDuckGo asks for a check that only a browser can pass; try again later or another engine")
    elif engine == "startpage":
        response = remote.get(http, "https://www.startpage.com/sp/search", {"query": words, "cat": "web"}, tick, MAX_SEARCH_WAIT)
        found = parse_startpage(response.text)
    elif engine == "brave":
        http.headers.update({"X-Subscription-Token": key or "", "Accept": "application/json"})
        data = _json(http, "https://api.search.brave.com/res/v1/web/search", {"q": words, "count": "20"}, tick, name)
        found = parse_brave(data)
    elif engine == "kagi":
        http.headers.update({"Authorization": f"Bot {key}"})
        data = _json(http, "https://kagi.com/api/v0/search", {"q": words, "limit": "30"}, tick, name)
        found = parse_kagi(data)
    elif engine == "google":
        data = _json(http, "https://www.googleapis.com/customsearch/v1", {"key": key or "", "cx": settings.google_cx, "q": words, "num": "10"}, tick, name)
        found = parse_google(data)
    elif engine == "searxng":
        data = _json(http, f"{settings.searxng}/search", {"q": words, "format": "json"}, tick, name, searxng=True)
        found = parse_searxng(data)
    else:
        raise ValueError(f"unknown search engine {engine!r}")
    return results_to_books(found, name)


def _json(http: httpx.Client, url: str, params: dict, tick: Tick, name: str, searxng: bool = False) -> dict:
    try:
        return remote.get_json(http, url, params, tick, MAX_SEARCH_WAIT)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (401, 403) and searxng:
            raise SearchError("this SearXNG instance does not answer in JSON (search.formats in its settings.yml)") from exc
        if code in (401, 403):
            raise SearchError(f"{name} refused the key (HTTP {code}); check it with the action websearch_key") from exc
        raise
    except ValueError as exc:  # not JSON
        raise SearchError(f"{name} did not answer in JSON") from exc


# -- results -----------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    url: str
    title: str
    snippet: str = ""
    date: str = ""  # YYYY-MM-DD when the engine knows it


def _text(element) -> str:
    return " ".join(element.text_content().split()) if element is not None else ""


def _ddg_target(href: str) -> str:
    """The address behind one of DuckDuckGo's redirects."""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if (parts.hostname or "").endswith("duckduckgo.com") and parts.path.startswith("/l/"):
        return parse_qs(parts.query).get("uddg", [""])[0]
    return href


def parse_duckduckgo(page: str) -> list[Result]:
    if not page.strip():
        return []
    tree = lxml_html.fromstring(page)
    out = []
    for block in tree.xpath('//div[contains(concat(" ", normalize-space(@class), " "), " result ")]'):
        classes = block.get("class", "")
        if "result--ad" in classes:
            continue
        links = block.xpath('.//a[contains(@class, "result__a")]')
        if not links:
            continue
        snippet = block.xpath('.//*[contains(@class, "result__snippet")]')
        out.append(Result(_ddg_target(links[0].get("href", "")), _text(links[0]), _text(snippet[0]) if snippet else ""))
    return out


def parse_startpage(page: str) -> list[Result]:
    if not page.strip():
        return []
    tree = lxml_html.fromstring(page)
    out = []
    for block in tree.xpath('//div[contains(concat(" ", normalize-space(@class), " "), " result ")]'):
        links = block.xpath('.//a[contains(@class, "result-title") or contains(@class, "result-link")]')
        if not links:
            continue
        heading = links[0].xpath(".//h2|.//h3")
        snippet = block.xpath('.//p[contains(@class, "description")]')
        out.append(Result(links[0].get("href", ""), _text(heading[0] if heading else links[0]), _text(snippet[0]) if snippet else ""))
    return out


def _date(value) -> str:
    value = str(value or "")
    return value[:10] if re.match(r"\d{4}-\d{2}-\d{2}", value) else ""


def _clean(value) -> str:
    """Engines' snippets carry a little HTML (<strong>)."""
    value = str(value or "")
    return " ".join(lxml_html.fromstring(f"<p>{value}</p>").text_content().split()) if "<" in value else " ".join(value.split())


def parse_brave(data: dict) -> list[Result]:
    return [
        Result(item.get("url", ""), _clean(item.get("title")), _clean(item.get("description")), _date(item.get("page_age")))
        for item in (data.get("web") or {}).get("results", [])
    ]


def parse_kagi(data: dict) -> list[Result]:
    if data.get("error"):
        problem = data["error"][0].get("msg", "error") if isinstance(data["error"], list) and data["error"] else data["error"]
        raise SearchError(f"Kagi: {problem}")
    return [
        Result(item.get("url", ""), _clean(item.get("title")), _clean(item.get("snippet")), _date(item.get("published")))
        for item in data.get("data", [])
        if item.get("t") == 0
    ]


def parse_google(data: dict) -> list[Result]:
    return [Result(item.get("link", ""), _clean(item.get("title")), _clean(item.get("snippet"))) for item in data.get("items", [])]


def parse_searxng(data: dict) -> list[Result]:
    return [
        Result(item.get("url", ""), _clean(item.get("title")), _clean(item.get("content")), _date(item.get("publishedDate")))
        for item in data.get("results", [])
    ]


def results_to_books(results: list[Result], engine_name: str) -> list[Book]:
    books: list[Book] = []
    seen: set[str] = set()
    for result in results:
        if not result.url.startswith(("http://", "https://")) or result.url in seen:
            continue
        seen.add(result.url)
        host = (urlsplit(result.url).hostname or "").removeprefix("www.")
        books.append(link_book(
            result.url, result.title or result.url, authors=host, subjects=engine_name, issued=result.date,
            summary=f"{result.snippet}\n\n{result.url}".strip(),
        ))
        if len(books) >= SEARCH_LIMIT:
            break
    return books


def link_book(url: str, title: str, **fields: str) -> Book:
    """A text for a link: in the source that knows it better (arXiv, a wiki, ...), else a web page."""
    from lectern import docs, sources  # sources imports this module

    known = None
    try:
        known = sources.recognise(url)
    except Exception:  # noqa: BLE001 - an odd address is just a web page
        known = None
    if known:
        source, key = known
        if source == "docs":
            try:
                return docs.book_for(key)
            except Exception:  # noqa: BLE001
                pass
        elif source in sources.WIKIS:
            return make_book(source, key, key.partition(":")[2], language=key.partition(":")[0], **{k: v for k, v in fields.items() if k != "language"})
        elif source in ("arxiv", "epmc", "hn", "github", "hf", sources.ARCHIVE):
            return make_book(source, key, title, **fields)
    return make_book(sources.WEB, url, title, **fields)


def search_page(text: str, engine: str | None = None) -> str:
    """The address of the engine's own page of results, for a browser."""
    engine, words = split_engine(text, engine)
    q = quote_plus(words)
    pages = {
        "ddg": f"https://duckduckgo.com/?q={q}",
        "brave": f"https://search.brave.com/search?q={q}",
        "kagi": f"https://kagi.com/search?q={q}",
        "startpage": f"https://www.startpage.com/sp/search?query={q}",
        "google": f"https://www.google.com/search?q={q}",
    }
    if engine == "searxng" and settings.searxng:
        return f"{settings.searxng}/search?q={q}"
    return pages.get(engine, pages["ddg"])


HELP = (
    "Words go to the search engine as typed (quotes, -word, site:example.org work there). "
    "!ddg !brave !kagi !sp !g !sx choose an engine for one search."
)
