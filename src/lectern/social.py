"""What the news and social sources share: settings, cached front pages,
polite pacing, the linked article and threaded replies as text.

Reddit, Bluesky, Mastodon, Lobsters, Lemmy, dev.to and the front-page feeds
are read like Hacker News (news.py): a post, the article it links to, then
its replies, indented by depth.
"""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
import threading
import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from lectern import documents, mail, net, remote
from lectern.net import BookNotAvailable, Progress
from lectern.remote import Tick, no_tick

CACHE_SECONDS = 300.0  # front pages are asked for at most every five minutes
MAX_REPLIES = 500
MAX_DEPTH = 6  # replies deeper than this are left out
MAX_INDENT = 12
DEFAULT_GAP = 1.0  # seconds between two requests to one host

# -- settings ------------------------------------------------------------------

# In the catalogue's meta table.
SUBREDDITS_KEY = "news_subreddits"  # "python science" — the Reddit tab's front page; empty: r/popular
NSFW_KEY = "news_nsfw"  # "on" lists posts marked NSFW / sensitive
MASTODON_KEY = "news_mastodon"  # an instance, such as mastodon.social
LEMMY_KEY = "news_lemmy"  # an instance, such as lemmy.world
FRONTPAGES_KEY = "news_frontpages"  # names of the preset feeds shown (frontpages.PRESETS)

DEFAULT_MASTODON = "mastodon.social"
DEFAULT_LEMMY = "lemmy.world"


@dataclass(frozen=True)
class Settings:
    subreddits: tuple[str, ...] = ()
    nsfw: bool = False
    mastodon: str = DEFAULT_MASTODON
    lemmy: str = DEFAULT_LEMMY
    frontpages: tuple[str, ...] | None = None  # None: the default set


settings = Settings()

_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
_SUBREDDIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_]{1,20}")


def normalise_host(value: str, default: str = "") -> str:
    """The host name of an instance typed as a host or a URL; '' if it is none."""
    value = value.strip().lower()
    if not value:
        return default
    host = urlsplit(value if "://" in value else f"https://{value}").hostname or ""
    return host if _HOST.fullmatch(host) else ""


def parse_subreddits(value: str) -> tuple[str, ...]:
    names = (part.removeprefix("/").removeprefix("r/") for part in re.split(r"[\s,;+]+", value) if part)
    return tuple(dict.fromkeys(name for name in names if _SUBREDDIT.fullmatch(name)))


def configure(get_meta: Callable[[str, str], str]) -> Settings:
    """Read the settings from the catalogue's meta table."""
    global settings
    pages = get_meta(FRONTPAGES_KEY, "")
    settings = Settings(
        subreddits=parse_subreddits(get_meta(SUBREDDITS_KEY, "")),
        nsfw=get_meta(NSFW_KEY, "") == "on",
        mastodon=normalise_host(get_meta(MASTODON_KEY, ""), DEFAULT_MASTODON) or DEFAULT_MASTODON,
        lemmy=normalise_host(get_meta(LEMMY_KEY, ""), DEFAULT_LEMMY) or DEFAULT_LEMMY,
        frontpages=tuple(pages.split()) if pages.strip() else None,
    )
    clear_cache()
    return settings


# -- keys kept in the keychain ---------------------------------------------------

_secrets: dict[tuple[str, str], str] = {}  # this session only, when there is no keychain


def get_secret(service: str, account: str, env: str = "") -> str | None:
    """A key from the environment, this session, then the keychain (never shown in ps)."""
    if env and os.environ.get(env, "").strip():
        return os.environ[env].strip()
    if (service, account) in _secrets:
        return _secrets[(service, account)]
    kind = mail.keychain()
    try:
        if kind == "macos":
            done = mail._run(["security", "find-generic-password", "-s", service, "-a", account, "-w"])
        elif kind == "secret-tool":
            done = mail._run(["secret-tool", "lookup", "service", service, "account", account])
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    value = done.stdout.strip() if done.returncode == 0 else ""
    return value or None


def has_secret(service: str, account: str, env: str = "") -> bool:
    """Whether a key exists, without reading it (no keychain dialog)."""
    if (env and os.environ.get(env, "").strip()) or (service, account) in _secrets:
        return True
    kind = mail.keychain()
    try:
        if kind == "macos":
            return mail._run(["security", "find-generic-password", "-s", service, "-a", account]).returncode == 0
        if kind == "secret-tool":
            return mail._run(["secret-tool", "search", "service", service, "account", account]).returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def set_secret(service: str, account: str, value: str, label: str) -> str:
    """Keep a key; returns where it went. On macOS it goes through `security -i` on stdin."""
    value = value.strip()
    if not value or any(char in value for char in "\r\n"):
        raise ValueError("a key is one line of text")
    kind = mail.keychain()
    q = mail._security_quote
    try:
        if kind == "macos":
            command = f"add-generic-password -U -s {q(service)} -a {q(account)} -l {q(label)} -w {q(value)}"
            done = mail._run(["security", "-i"], command + "\n")
        elif kind == "secret-tool":
            done = mail._run(["secret-tool", "store", f"--label={label}", "service", service, "account", account], value)
        else:
            done = None
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 0:
        _secrets.pop((service, account), None)
        return mail.KEYCHAIN_NAMES[kind]
    _secrets[(service, account)] = value
    return mail.KEYCHAIN_NAMES["session"]


# -- cache and pacing ------------------------------------------------------------

_lock = threading.Lock()
_cache: dict[Hashable, tuple[float, object]] = {}
_last: dict[str, float] = {}


def cached[T](key: Hashable, load: Callable[[], T], seconds: float = CACHE_SECONDS) -> T:
    """``load()``, or what it gave less than ``seconds`` ago."""
    with _lock:
        hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < seconds:
        return hit[1]  # type: ignore[return-value]
    value = load()
    with _lock:
        _cache[key] = (time.monotonic(), value)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def pace(host: str, tick: Tick = no_tick, gap: float = DEFAULT_GAP) -> None:
    """Wait so that requests to ``host`` are at least ``gap`` seconds apart."""
    with _lock:
        now = time.monotonic()
        start = max(now, _last.get(host, 0.0) + gap)
        _last[host] = start
    if start > now:
        remote.wait(start - now, tick)


def get_json(http: httpx.Client, url: str, params=None, tick: Tick = no_tick, gap: float = DEFAULT_GAP, **kwargs):
    """A polite GET of JSON: paced per host; 429 and Retry-After are honoured by remote.get."""
    pace(httpx.URL(url).host, tick, gap)
    return remote.get(http, url, params, tick, **kwargs).json()


# -- the text of a post ----------------------------------------------------------


@dataclass
class Reply:
    author: str
    text: str
    replies: list[Reply] = field(default_factory=list)
    note: str = ""  # such as "12 points"


def article(http: httpx.Client, url: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    """The linked article as text, or a line saying why it could not be read."""
    try:
        return "ARTICLE\n\n" + documents.extract(net.get_document(url, progress, http), tick).content
    except (httpx.HTTPError, httpx.InvalidURL, net.TooLarge, BookNotAvailable, documents.IsFeed, ValueError) as exc:
        reason = net.describe(exc) if isinstance(exc, (httpx.HTTPError, net.TooLarge)) else "no readable text"
        return f"[The article could not be loaded: {reason}]"


def is_article(url: str, own_hosts: tuple[str, ...] = ()) -> bool:
    """Whether a link is worth reading as an article: not a picture, video or the site itself."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").removeprefix("www.")
    if parts.scheme not in ("http", "https") or not host:
        return False
    if any(host == own or host.endswith("." + own) for own in own_hosts):
        return False
    if re.search(r"\.(jpe?g|png|gif|gifv|webp|mp4|webm|mov)$", parts.path, re.IGNORECASE):
        return False
    return host not in ("i.redd.it", "v.redd.it", "i.imgur.com", "imgur.com", "youtube.com", "youtu.be", "m.youtube.com")


def thread_lines(replies: list[Reply], max_depth: int = MAX_DEPTH) -> list[str]:
    """Replies in reading order, each indented by its depth."""
    out: list[str] = []
    stack = [(reply, 0) for reply in reversed(replies)]
    while stack:
        reply, depth = stack.pop()
        if depth < max_depth:
            stack += [(child, depth + 1) for child in reversed(reply.replies)]
        body = re.sub(r"\n{2,}", "\n", reply.text).strip("\n")
        if not body.strip():
            continue  # deleted
        indent = " " * min(2 + 2 * depth, MAX_INDENT)
        head = f"▸ {reply.author or '?'}" + (f" · {reply.note}" if reply.note else "")
        out.append(textwrap.indent(f"{head}\n{textwrap.dedent(body)}", indent))
    return out


def compose(
    title: str,
    byline: str,
    body: str = "",
    link: str = "",
    replies: list[Reply] | None = None,
    http: httpx.Client | None = None,
    progress: Progress | None = None,
    tick: Tick = no_tick,
    own_hosts: tuple[str, ...] = (),
    source_url: str = "",
) -> str:
    """A post as text: title, byline, its own text, the linked article, then the replies."""
    parts = [title, byline]
    if body.strip():
        parts.append(body)
    if link:
        parts.append(link)
        if http is not None and is_article(link, own_hosts):
            parts.append(article(http, link, progress, tick))
    lines = thread_lines(replies or [])
    parts.append(f"REPLIES ({len(lines)})" if lines else "No replies yet.")
    parts += lines[:MAX_REPLIES]
    if len(lines) > MAX_REPLIES:
        parts.append(f"[{len(lines) - MAX_REPLIES} more replies were left out.]")
    if source_url:
        parts.append(f"[Source: {source_url}]")
    return "\n\n".join(part.strip("\n") for part in parts if part.strip()) + "\n"


def html_text(markup: str) -> str:
    """Text of an HTML fragment (posts and comments), or the text itself."""
    return documents.fragment_text(markup) if "<" in markup or "&" in markup else markup


def counts(**numbers: int | None) -> str:
    """"12 points, 3 comments" from points=12, comments=3."""
    return ", ".join(f"{value} {name}" for name, value in numbers.items() if value is not None)
