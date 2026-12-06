"""The blog: Markdown posts in the vault, exported as a static website.

Posts are notes in the ``Blog`` folder of the vault (else ``blog`` in the data
directory), with YAML frontmatter::

    ---
    title: "A walk in the archive"
    date: 2026-12-06
    tags: [reading, archives]
    draft: false
    summary: "One line for the index and the feed."
    cover: media/cover.jpg
    ---

The body is Markdown. Besides text, quotes and images (``![alt](file "caption")``
or Obsidian's ``![[file]]``), a line of its own may embed media::

    ::audio[A caption](media/talk.mp3)
    ::video[A caption](https://www.youtube.com/watch?v=…)
    ::embed[A caption](https://vimeo.com/…)

An image whose file is audio or video, or a YouTube, Vimeo or PeerTube address,
is embedded the same way.

``export`` writes a self-contained site: ``index.html`` (newest first),
``posts/<slug>.html``, ``tags/<tag>.html`` and ``tags/index.html``, ``feed.xml``
(Atom), ``style.css`` and ``media/<slug>/`` with the local files the posts use.
Links are relative, so it works from file:// and on any static host. Drafts
are left out. No JavaScript, no fonts or scripts from elsewhere.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from lectern import net, paths

FOLDER = "Blog"
MEDIA = "media"  # inside the blog folder: files inserted into posts
MARKER = ".lectern-blog"  # marks a folder as a site written here, safe to rewrite

TITLE_KEY = "blog_title"
AUTHOR_KEY = "blog_author"
BASE_URL_KEY = "blog_base_url"
OUTPUT_KEY = "blog_output"
DOWNLOAD_KEY = "blog_download_remote"  # "on": remote images are copied into the site
LINK_CARDS_KEY = "blog_link_cards"  # "on": videos are links, not embedded players
LAST_POST_KEY = "blog_last_post"

AUDIO = {".mp3", ".ogg", ".oga", ".opus", ".wav", ".m4a", ".aac", ".flac"}
VIDEO = {".mp4", ".webm", ".ogv", ".mov", ".m4v"}
IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".bmp"}
_DIRECTIVE = re.compile(r"^::(audio|video|embed)\[(.*)\]\(\s*<?([^<>]+?)>?\s*\)\s*$")
_EMBED = re.compile(r"!\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
_WIKILINK = re.compile(r"(?<!!)\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
_COMMENT = re.compile(r"%%.*?%%", re.DOTALL)
_FENCE = re.compile(r"^\s*(```|~~~)")


# -- settings ---------------------------------------------------------------


@dataclass
class Settings:
    title: str = "Blog"
    author: str = ""
    base_url: str = ""  # such as https://example.org/blog/ ("" : the feed's links are relative)
    output: str = ""  # "": blog-site in the data directory
    download_remote: bool = False
    link_cards: bool = False

    @property
    def output_dir(self) -> Path:
        return Path(self.output).expanduser() if self.output.strip() else paths.data_dir() / "blog-site"


def settings(get_meta: Callable[[str, str], str]) -> Settings:
    return Settings(
        title=get_meta(TITLE_KEY, "") or "Blog",
        author=get_meta(AUTHOR_KEY, ""),
        base_url=get_meta(BASE_URL_KEY, ""),
        output=get_meta(OUTPUT_KEY, ""),
        download_remote=get_meta(DOWNLOAD_KEY, "") == "on",
        link_cards=get_meta(LINK_CARDS_KEY, "") == "on",
    )


def save_settings(set_meta: Callable[[str, str], None], value: Settings) -> None:
    set_meta(TITLE_KEY, value.title.strip())
    set_meta(AUTHOR_KEY, value.author.strip())
    set_meta(BASE_URL_KEY, value.base_url.strip())
    set_meta(OUTPUT_KEY, value.output.strip())
    set_meta(DOWNLOAD_KEY, "on" if value.download_remote else "")
    set_meta(LINK_CARDS_KEY, "on" if value.link_cards else "")


def directory(vault: Path | None) -> Path:
    """The folder of the posts, made if need be."""
    path = paths.data_dir() / "blog" if vault is None else vault / FOLDER
    path.mkdir(parents=True, exist_ok=True)
    return path


# -- frontmatter --------------------------------------------------------------


def _scalar(value: str):
    value = value.strip()
    if not value:
        return ""
    if value[0] == value[-1] == '"' and len(value) > 1:
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    if value[0] == value[-1] == "'" and len(value) > 1:
        return value[1:-1].replace("''", "'")
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [_scalar(part) for part in re.findall(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|[^,]+', inner) if part.strip()] if inner else []
    if value.lower() in ("true", "yes", "on"):
        return True
    if value.lower() in ("false", "no", "off"):
        return False
    return re.sub(r"\s+#.*$", "", value)


def split_frontmatter(text: str) -> tuple[dict, str]:
    """The frontmatter of a note (the YAML that posts use) and the rest."""
    text = text.lstrip("﻿")
    match = re.match(r"---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", text, re.DOTALL)
    if not match:
        return {}, text
    meta: dict = {}
    key = ""
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s*(.*)$", line) or re.match(r"^-\s+(.*)$", line)
        if item and key:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(_scalar(item.group(1)))
            continue
        pair = re.match(r"^([A-Za-z_][\w-]*)\s*:\s?(.*)$", line)
        if pair:
            key = pair.group(1).lower()
            meta[key] = _scalar(pair.group(2))
    return meta, text[match.end() :]


# -- posts ------------------------------------------------------------------------


def slugify(value: str) -> str:
    """A name for a URL: lower-case ASCII words joined by hyphens."""
    ascii_ = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")[:80].strip("-") or "post"


def _date(value, fallback: float) -> datetime:
    if isinstance(value, str) and value.strip():
        try:
            found = datetime.fromisoformat(value.strip())
        except ValueError:
            found = None
        if found is not None:
            return found if found.tzinfo else found.astimezone()
    return datetime.fromtimestamp(fallback).astimezone()


def _tags(value) -> list[str]:
    words = value if isinstance(value, list) else re.split(r"[,\s]+", str(value or ""))
    return list(dict.fromkeys(str(word).strip().lstrip("#") for word in words if str(word).strip().lstrip("#")))


@dataclass
class Post:
    path: Path
    title: str
    date: datetime
    body: str
    tags: list[str] = field(default_factory=list)
    draft: bool = False
    summary: str = ""
    cover: str = ""
    lang: str = ""
    slug: str = ""
    meta: dict = field(default_factory=dict)


def _first_paragraph(body: str, limit: int = 220) -> str:
    """Plain words of the first paragraph of prose, for a summary."""
    body = _COMMENT.sub("", body)
    for block in re.split(r"\n\s*\n", body):
        block = block.strip()
        if not block or block[0] in "#>!|<-*`~" or block.startswith("::") or _FENCE.match(block):
            continue
        text = re.sub(r"!?\[\[([^\]|]+)\|?([^\]]*)\]\]", lambda m: m.group(2) or m.group(1), block)
        text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
        text = " ".join(re.sub(r"[*_`]+", "", text).split())
        if len(text) > limit:
            text = text[:limit].rsplit(" ", 1)[0] + "…"
        return text
    return ""


def load(path: Path) -> Post:
    """A post from its file."""
    meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
    title = str(meta.get("title") or "").strip()
    if not title:
        heading = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = heading.group(1).strip() if heading else path.stem
    # a first heading that repeats the title is the page's own h1
    body = re.sub(rf"\A\s*#\s+{re.escape(title)}\s*\n", "", body, count=1)
    return Post(
        path=path,
        title=title,
        date=_date(str(meta.get("date") or ""), path.stat().st_mtime),
        body=body,
        tags=_tags(meta.get("tags")),
        draft=meta.get("draft") is True,
        summary=str(meta.get("summary") or "").strip() or _first_paragraph(body),
        cover=str(meta.get("cover") or "").strip(),
        lang=str(meta.get("lang") or "").strip(),
        slug=slugify(str(meta.get("slug") or "") or title),
        meta=meta,
    )


def posts(folder: Path, drafts: bool = False) -> list[Post]:
    """The posts, newest first, each with a slug of its own; drafts only if asked."""
    found = []
    for path in folder.rglob("*.md"):
        relative = path.relative_to(folder).parts
        if any(part.startswith(".") for part in relative) or relative[0] == MEDIA:
            continue
        try:
            post = load(path)
        except (OSError, UnicodeDecodeError):
            continue
        if drafts or not post.draft:
            found.append(post)
    found.sort(key=lambda post: (post.date, post.title), reverse=True)
    taken: set[str] = set()
    for post in reversed(found):  # the older post keeps the plain slug
        slug, n = post.slug, 2
        while slug in taken:
            slug, n = f"{post.slug}-{n}", n + 1
        post.slug = slug
        taken.add(slug)
    return found


def new_file(title: str, today: date | None = None) -> str:
    """A new post: a draft until its frontmatter says otherwise."""
    day = (today or datetime.now().astimezone().date()).isoformat()
    return (
        f"---\ntitle: {json.dumps(title, ensure_ascii=False)}\ndate: {day}\ntags: []\ndraft: true\n"
        f'summary: ""\ncover: ""\n---\n\n'
    )


def create(folder: Path, title: str, today: date | None = None) -> Path:
    """A new post file, or the one of that title."""
    from lectern.notes import file_name

    title = title.strip() or "Untitled"
    path = folder / f"{file_name(title)}.md"
    if not path.exists():
        net.write_atomic(path, new_file(title, today).encode("utf-8"))
    return path


def is_post(folder: Path, path: Path | None) -> bool:
    return path is not None and path.suffix == ".md" and path.resolve().is_relative_to(folder.resolve())


# -- what the "add to post" actions write ----------------------------------------


def _target(src: str) -> str:
    """A link target that survives spaces and brackets."""
    return f"<{src}>" if re.search(r"[\s()<>]", src) else src


def quote_lines(quote: str, title: str, url: str = "", authors: str = "", where: str = "") -> list[str]:
    """A blockquote and where it is from."""
    lines = [f"> {line}".rstrip() for line in quote.strip().split("\n")]
    source = f"[{title}]({_target(url)})" if url else f"*{title}*"
    by = f"{authors}, " if authors else ""
    return ["", *lines, ">", f"> — {by}{source}" + (f", {where}" if where else "")]


def image_lines(src: str, alt: str, caption: str = "") -> list[str]:
    """An image with its alt text; the caption becomes the figure's."""
    alt = alt.replace("[", "(").replace("]", ")").replace("\n", " ")
    title = f' "{caption.replace(chr(34), chr(39))}"' if caption else ""
    return ["", f"![{alt}]({_target(src)}{title})"]


def media_kind(src: str) -> str:
    """audio, video, embed (a video site), image or link."""
    if embed_url(src):
        return "embed"
    suffix = Path(urlparse(src).path).suffix.lower()
    if suffix in AUDIO:
        return "audio"
    if suffix in VIDEO:
        return "video"
    if suffix in IMAGE:
        return "image"
    return "link"


def media_lines(src: str, caption: str = "") -> list[str]:
    """A media directive for a file or address."""
    kind = media_kind(src)
    kind = kind if kind in ("audio", "video") else "embed"
    caption = caption.replace("]", ")").replace("\n", " ")
    return ["", f"::{kind}[{caption}]({_target(src)})"]


def link_lines(title: str, url: str, authors: str = "") -> list[str]:
    by = f" — {authors}" if authors else ""
    return ["", f"[{title}]({_target(url)}){by}" if url else f"*{title}*{by}"]


# -- embeds ------------------------------------------------------------------------


def embed_url(src: str) -> tuple[str, str] | None:
    """The provider and a privacy-friendly player address for a video page, if it is one."""
    parsed = urlparse(src.strip())
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    query = parse_qs(parsed.query)
    if host in ("youtube.com", "youtube-nocookie.com", "music.youtube.com", "youtu.be"):
        if host == "youtu.be":
            ident = parsed.path.strip("/").split("/")[0]
        elif parsed.path == "/watch":
            ident = (query.get("v") or [""])[0]
        else:
            match = re.match(r"^/(?:embed|shorts|live|v)/([\w-]+)", parsed.path)
            ident = match.group(1) if match else ""
        if not re.fullmatch(r"[\w-]{6,20}", ident or ""):
            return None
        start = (query.get("t") or query.get("start") or [""])[0]
        seconds = _seconds(start)
        return "YouTube", f"https://www.youtube-nocookie.com/embed/{ident}" + (f"?start={seconds}" if seconds else "")
    if host in ("vimeo.com", "player.vimeo.com"):
        match = re.search(r"/(\d{5,})", parsed.path)
        return ("Vimeo", f"https://player.vimeo.com/video/{match.group(1)}?dnt=1") if match else None
    match = re.match(r"^/(?:w|videos/watch|videos/embed)/([\w-]{6,})/?$", parsed.path)
    if match:  # PeerTube instances are anywhere: known by their paths
        return "PeerTube", f"{parsed.scheme}://{parsed.netloc}/videos/embed/{match.group(1)}"
    return None


def _seconds(value: str) -> int:
    if value.isdigit():
        return int(value)
    parts = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", value or "")
    if not parts or not any(parts.groups()):
        return 0
    hours, minutes, seconds = (int(part or 0) for part in parts.groups())
    return hours * 3600 + minutes * 60 + seconds


# -- export -------------------------------------------------------------------------


@dataclass
class Report:
    out: Path
    posts: int = 0
    drafts: int = 0
    media: int = 0
    missing: list[str] = field(default_factory=list)  # files a post names that were not found

    def describe(self) -> str:
        words = f"{self.posts} post{'s' * (self.posts != 1)}"
        if self.drafts:
            words += f", {self.drafts} draft{'s' * (self.drafts != 1)} left out"
        if self.media:
            words += f", {self.media} media file{'s' * (self.media != 1)}"
        if self.missing:
            words += f"; not found: {', '.join(self.missing[:3])}" + ("…" if len(self.missing) > 3 else "")
        return words


def _remote(src: str) -> bool:
    return urlparse(src).scheme in ("http", "https")


def _e(value: str) -> str:
    return html.escape(value, quote=True)


class Site:
    """Writes the site of the posts of ``folder`` into ``out``."""

    def __init__(
        self, folder: Path, out: Path, config: Settings, vault: Path | None = None, drafts: bool = False,
        fetch: Callable[[str], bytes] | None = None,
    ) -> None:
        self.folder = folder
        self.out = out
        self.config = config
        self.vault = vault
        self.drafts = drafts
        self.fetch = fetch or net.get_bytes
        self.report = Report(out)
        self._copied: dict[tuple[str, str], str] = {}  # (slug, source) → its place in the site
        self._names: dict[str, list[Path]] | None = None
        self._slugs: dict[str, str] = {}

    # -- media ---------------------------------------------------------------

    def _by_name(self, name: str) -> list[Path]:
        """Files of the blog folder and the vault by name, for ``![[file]]``."""
        if self._names is None:
            self._names = {}
            for root in dict.fromkeys(r for r in (self.folder, self.vault) if r is not None and r.is_dir()):
                for path in root.rglob("*"):
                    if path.is_file() and not any(part.startswith(".") for part in path.relative_to(root).parts):
                        self._names.setdefault(path.name.lower(), []).append(path)
        return self._names.get(name.lower(), [])

    def _find(self, src: str, post: Post) -> Path | None:
        name = unquote(src.split("#")[0].split("?")[0])
        if name.startswith("file://"):
            name = urlparse(name).path
        candidate = Path(name).expanduser()
        if candidate.is_absolute():
            return candidate if candidate.is_file() else None
        for base in (post.path.parent, self.folder, self.folder / MEDIA, self.vault):
            if base is not None and (base / candidate).is_file():
                return base / candidate
        found = self._by_name(candidate.name)
        return found[0] if found else None

    def _place(self, slug: str, name: str, data_or_path: bytes | Path) -> str:
        """Put a file into media/<slug>/, a new name if another file has the name."""
        folder = self.out / MEDIA / slug
        folder.mkdir(parents=True, exist_ok=True)
        stem, suffix = Path(name).stem, Path(name).suffix
        clean = (re.sub(r"[^\w.-]+", "-", stem).strip("-") or "file") + suffix.lower()
        data = data_or_path.read_bytes() if isinstance(data_or_path, Path) else data_or_path
        target, n = folder / clean, 2
        while target.exists() and target.read_bytes() != data:
            target, n = folder / f"{Path(clean).stem}-{n}{suffix.lower()}", n + 1
        if not target.exists():
            net.write_atomic(target, data)
            self.report.media += 1
        return f"{MEDIA}/{slug}/{target.name}"

    def media(self, src: str, post: Post, image: bool = False) -> str:
        """Where a post's file is in the site (from its root), or the address as it is."""
        src = src.strip()
        if not src or src.startswith(("data:", "mailto:", "#")):
            return src
        key = (post.slug, src)
        if key in self._copied:
            return self._copied[key]
        place = src
        if _remote(src):
            if image and self.config.download_remote:
                try:
                    data = self.fetch(src)
                except Exception:  # noqa: BLE001 - a remote image that fails stays a link
                    data = b""
                if data:
                    name = Path(unquote(urlparse(src).path)).name or "image"
                    if not Path(name).suffix:
                        name += ".jpg"
                    name = f"{hashlib.sha1(src.encode()).hexdigest()[:8]}-{name}"
                    place = self._place(post.slug, name, data)
        elif urlparse(src).scheme in ("", "file"):
            found = self._find(src, post)
            if found is None:
                self.report.missing.append(unquote(src))
            else:
                place = self._place(post.slug, found.name, found)
        self._copied[key] = place
        return place

    # -- rendering -----------------------------------------------------------

    def _player(self, kind: str, src: str, caption: str, post: Post, prefix: str) -> str:
        """The HTML of an audio, video or embedded player, in a figure."""
        caption_html = f"<figcaption>{_e(caption)}</figcaption>" if caption else ""
        found = embed_url(src) if kind in ("embed", "video") else None
        if found:
            provider, player = found
            label = caption or f"{provider} video"
            if self.config.link_cards:
                inner = (
                    f'<a class="card" href="{_e(src)}"><span class="card-kind">▶ {_e(provider)}</span>'
                    f"<span class=\"card-title\">{_e(label)}</span><span class=\"card-url\">{_e(src)}</span></a>"
                )
                return f'<figure class="embed link-card">{inner}</figure>'
            return (
                f'<figure class="embed"><div class="frame"><iframe src="{_e(player)}" title="{_e(label)}" loading="lazy" '
                f'allow="fullscreen; picture-in-picture" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe></div>'
                f'{caption_html}<p class="embed-link"><a href="{_e(src)}">Watch on {_e(provider)}</a></p></figure>'
            )
        where = self.media(src, post)
        href = where if _remote(where) else prefix + where
        kind = kind if kind in ("audio", "video") else media_kind(src)
        if kind == "audio":
            return f'<figure class="audio"><audio controls preload="metadata" src="{_e(href)}"><a href="{_e(href)}">{_e(caption or "Listen")}</a></audio>{caption_html}</figure>'
        if kind == "video":
            return f'<figure class="video"><video controls preload="metadata" src="{_e(href)}"><a href="{_e(href)}">{_e(caption or "Watch")}</a></video>{caption_html}</figure>'
        return f'<p class="link-card"><a class="card" href="{_e(href)}"><span class="card-title">{_e(caption or src)}</span><span class="card-url">{_e(src)}</span></a></p>'

    def _prepare(self, post: Post, prefix: str) -> str:
        """The Markdown with Obsidian's syntax and the media directives turned into plain Markdown and HTML."""
        out: list[str] = []
        fenced = False
        for line in _COMMENT.sub("", post.body).split("\n"):
            if _FENCE.match(line):
                fenced = not fenced
                out.append(line)
                continue
            if fenced:
                out.append(line)
                continue
            directive = _DIRECTIVE.match(line.strip())
            if directive:
                kind, caption, src = directive.groups()
                out += ["", self._player(kind, src, caption.strip(), post, prefix), ""]
                continue
            line = _EMBED.sub(lambda m: f"![{(m.group(2) or '').strip()}]({_target(m.group(1).strip())})", line)
            line = _WIKILINK.sub(lambda m: self._wikilink(m.group(1).strip(), (m.group(2) or "").strip()), line)
            out.append(line)
        return "\n".join(out)

    def _wikilink(self, target: str, label: str) -> str:
        slug = self._slugs.get(Path(target).name.lower())
        text = label or Path(target).name
        return f"[{text}](lectern-post:{slug})" if slug else text

    def render(self, post: Post, prefix: str) -> str:
        """The HTML of a post's body; ``prefix`` leads from the page to the site's root."""
        from markdown_it import MarkdownIt
        from markdown_it.token import Token

        md = MarkdownIt("commonmark", {"html": True, "typographer": True}).enable(["table", "strikethrough", "replacements", "smartquotes"])
        tokens = md.parse(self._prepare(post, prefix))
        for token in tokens:
            if token.type == "inline" and token.children:
                self._inline(token.children, post, prefix)
        out: list[Token] = []
        i = 0
        while i < len(tokens):
            token = tokens[i]
            alone = (
                token.type == "paragraph_open" and i + 2 < len(tokens) and tokens[i + 1].type == "inline"
                and tokens[i + 1].children is not None
                and [c.type for c in tokens[i + 1].children if not (c.type == "text" and not c.content.strip()) and c.type != "softbreak"]
                in (["image"], ["html_inline"])
            )
            if alone:
                child = next(c for c in tokens[i + 1].children or [] if c.type in ("image", "html_inline"))
                block = Token("html_block", "", 0)
                block.content = (self._figure(child) if child.type == "image" else child.content) + "\n"
                out.append(block)
                i += 3
                continue
            out.append(token)
            i += 1
        return md.renderer.render(out, md.options, {})

    def _inline(self, children, post: Post, prefix: str) -> None:
        for index, child in enumerate(children):
            if child.type == "image":
                src = unquote(str(child.attrGet("src") or ""))
                kind = media_kind(src)
                if kind in ("audio", "video", "embed"):
                    alt = "".join(c.content for c in child.children or [] if c.type in ("text", "code_inline"))
                    replaced = type(child)("html_inline", "", 0)
                    replaced.content = self._player(kind, src, alt or str(child.attrGet("title") or ""), post, prefix)
                    children[index] = replaced
                    continue
                where = self.media(src, post, image=True)
                child.attrSet("src", where if _remote(where) or where.startswith("data:") else prefix + where)
                child.attrSet("loading", "lazy")
            elif child.type == "link_open":
                href = str(child.attrGet("href") or "")
                if href.startswith("lectern-post:"):
                    child.attrSet("href", f"{prefix}posts/{href.split(':', 1)[1]}.html")
                elif not _remote(href) and urlparse(href).scheme in ("", "file") and not href.startswith("#"):
                    local = unquote(href)
                    target = self._find(local, post)
                    if target is not None and target.suffix == ".md" and is_post(self.folder, target):
                        slug = self._slugs.get(target.stem.lower())
                        if slug:
                            child.attrSet("href", f"{prefix}posts/{slug}.html")
                    elif target is not None:
                        child.attrSet("href", prefix + self.media(local, post))

    def _figure(self, image) -> str:
        """A lone image as a figure; its title is the caption, its alt text the description."""
        alt = "".join(c.content for c in image.children or [] if c.type in ("text", "code_inline")) or image.content
        title = str(image.attrGet("title") or "")
        img = f'<img src="{_e(str(image.attrGet("src")))}" alt="{_e(alt)}" loading="lazy">'
        caption = f"<figcaption>{_e(title)}</figcaption>" if title else ""
        return f"<figure>{img}{caption}</figure>"

    # -- pages ---------------------------------------------------------------

    def _page(self, title: str, body: str, prefix: str, lang: str = "en", description: str = "", image: str = "") -> str:
        config = self.config
        head_title = title if title == config.title else f"{title} · {config.title}"
        meta = f'<meta name="description" content="{_e(description)}">\n' if description else ""
        if image:
            meta += f'<meta property="og:image" content="{_e(image)}">\n'
        if config.author:
            meta += f'<meta name="author" content="{_e(config.author)}">\n'
        year = datetime.now(UTC).year
        owner = f"© {year} {_e(config.author)} · " if config.author else ""
        return (
            f'<!DOCTYPE html>\n<html lang="{_e(lang or "en")}">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{_e(head_title)}</title>\n{meta}"
            f'<link rel="stylesheet" href="{prefix}style.css">\n'
            f'<link rel="alternate" type="application/atom+xml" title="{_e(config.title)}" href="{prefix}feed.xml">\n'
            f"</head>\n<body>\n"
            f'<header class="site"><a class="site-title" href="{prefix}index.html">{_e(config.title)}</a>'
            f'<nav><a href="{prefix}index.html">Posts</a> <a href="{prefix}tags/index.html">Tags</a> '
            f'<a href="{prefix}feed.xml">Feed</a></nav></header>\n'
            f"<main>\n{body}\n</main>\n"
            f'<footer class="site">{owner}<a href="{prefix}feed.xml">Atom feed</a></footer>\n</body>\n</html>\n'
        )

    def _cover(self, post: Post, prefix: str) -> str:
        if not post.cover:
            return ""
        where = self.media(post.cover, post, image=True)
        return where if _remote(where) else prefix + where

    def _tag_links(self, post: Post, prefix: str) -> str:
        if not post.tags:
            return ""
        links = " ".join(f'<a href="{prefix}tags/{slugify(tag)}.html">#{_e(tag)}</a>' for tag in post.tags)
        return f'<span class="tags">{links}</span>'

    def _when(self, post: Post) -> str:
        return f'<time datetime="{post.date.date().isoformat()}">{post.date.day} {post.date.strftime("%B %Y")}</time>'

    def _listing(self, items: list[Post], prefix: str) -> str:
        rows = []
        for post in items:
            cover = self._cover(post, prefix)
            picture = f'<a class="cover" href="{prefix}posts/{post.slug}.html"><img src="{_e(cover)}" alt="" loading="lazy"></a>' if cover else ""
            draft = ' <span class="draft">draft</span>' if post.draft else ""
            summary = f"<p>{_e(post.summary)}</p>" if post.summary else ""
            rows.append(
                f'<li class="entry">{picture}<div><h2><a href="{prefix}posts/{post.slug}.html">{_e(post.title)}</a>{draft}</h2>'
                f'<p class="meta">{self._when(post)} {self._tag_links(post, prefix)}</p>{summary}</div></li>'
            )
        return '<ul class="posts">\n' + "\n".join(rows) + "\n</ul>" if rows else "<p>No posts yet.</p>"

    def _post_page(self, post: Post, newer: Post | None, older: Post | None) -> str:
        prefix = "../"
        cover = self._cover(post, prefix)
        picture = f'<figure class="cover"><img src="{_e(cover)}" alt=""></figure>' if cover else ""
        draft = '<p class="draft">Draft: not in the exported site</p>' if post.draft else ""
        links = []
        if newer:
            links.append(f'<a rel="prev" href="{newer.slug}.html">← {_e(newer.title)}</a>')
        if older:
            links.append(f'<a rel="next" href="{older.slug}.html">{_e(older.title)} →</a>')
        nav = f'<nav class="pager">{" ".join(links)}</nav>' if links else ""
        body = (
            f'<article>\n<header><h1>{_e(post.title)}</h1><p class="meta">{self._when(post)} {self._tag_links(post, prefix)}</p></header>\n'
            f"{draft}{picture}\n{self.render(post, prefix)}</article>\n{nav}"
        )
        image = self._absolute(cover.removeprefix(prefix)) if cover else ""
        image = image if _remote(image) else ""  # og:image must be absolute
        return self._page(post.title, body, prefix, post.lang, post.summary, image)

    def _absolute(self, where: str) -> str:
        if _remote(where) or not self.config.base_url:
            return where
        return self.config.base_url.rstrip("/") + "/" + where

    def feed(self, items: list[Post]) -> bytes:
        """The Atom feed of the posts."""
        from lxml import etree

        atom = "http://www.w3.org/2005/Atom"
        base = self.config.base_url.rstrip("/") + "/" if self.config.base_url else ""

        def sub(parent, tag: str, text: str = "", **attrs: str):
            node = etree.SubElement(parent, f"{{{atom}}}{tag}", {k: v for k, v in attrs.items()})
            if text:
                node.text = text
            return node

        def ident(path: str) -> str:
            return base + path if base else uuid.uuid5(uuid.NAMESPACE_URL, f"{self.config.title}/{path}").urn

        root = etree.Element(f"{{{atom}}}feed", nsmap={None: atom})
        sub(root, "title", self.config.title)
        sub(root, "id", ident("feed.xml"))
        newest = max((post.date for post in items), default=datetime.now(UTC))
        sub(root, "updated", newest.astimezone(UTC).isoformat(timespec="seconds"))
        sub(root, "link", href=f"{base}feed.xml", rel="self", type="application/atom+xml")
        sub(root, "link", href=f"{base}index.html", rel="alternate", type="text/html")
        author = sub(root, "author")
        sub(author, "name", self.config.author or self.config.title)
        sub(root, "generator", "lectern")
        for post in items:
            entry = sub(root, "entry")
            page = f"posts/{post.slug}.html"
            sub(entry, "title", post.title)
            sub(entry, "id", ident(page))
            sub(entry, "link", href=base + page, rel="alternate", type="text/html")
            stamp = post.date.astimezone(UTC).isoformat(timespec="seconds")
            sub(entry, "published", stamp)
            sub(entry, "updated", stamp)
            for tag in post.tags:
                sub(entry, "category", term=tag)
            if post.summary:
                sub(entry, "summary", post.summary)
            sub(entry, "content", self.render(post, base), type="html")
        return etree.tostring(root, xml_declaration=True, encoding="utf-8", pretty_print=True)

    # -- the whole site ------------------------------------------------------

    def _clear(self) -> None:
        """Make the output folder ready: new, or a site written here before."""
        if self.out.exists() and any(self.out.iterdir()) and not (self.out / MARKER).exists():
            raise ValueError(f"{self.out} is not empty and is not a site exported here; choose another folder")
        self.out.mkdir(parents=True, exist_ok=True)
        for name in ("posts", "tags", MEDIA):
            shutil.rmtree(self.out / name, ignore_errors=True)
        (self.out / MARKER).write_text("A static site written by lectern's blog export; it is rewritten at each export.\n", encoding="utf-8")

    def build(self) -> Report:
        items = posts(self.folder, drafts=self.drafts)
        self.report.drafts = 0 if self.drafts else len(posts(self.folder, drafts=True)) - len(items)
        self._slugs = {post.path.stem.lower(): post.slug for post in items}
        self._slugs.update({post.title.lower(): post.slug for post in items})
        self._clear()
        (self.out / "posts").mkdir()
        (self.out / "tags").mkdir()
        net.write_atomic(self.out / "style.css", STYLE.encode("utf-8"))
        for i, post in enumerate(items):
            newer = items[i - 1] if i > 0 else None
            older = items[i + 1] if i + 1 < len(items) else None
            net.write_atomic(self.out / "posts" / f"{post.slug}.html", self._post_page(post, newer, older).encode("utf-8"))
        index = f'<h1 class="visually-hidden">{_e(self.config.title)}</h1>\n{self._listing(items, "")}'
        net.write_atomic(self.out / "index.html", self._page(self.config.title, index, "").encode("utf-8"))
        tags: dict[str, list[Post]] = {}
        for post in items:
            for tag in post.tags:
                tags.setdefault(tag, []).append(post)
        for tag, tagged in tags.items():
            body = f"<h1>#{_e(tag)}</h1>\n{self._listing(tagged, '../')}"
            net.write_atomic(self.out / "tags" / f"{slugify(tag)}.html", self._page(f"#{tag}", body, "../").encode("utf-8"))
        cloud = "".join(
            f'<li><a href="{slugify(tag)}.html">#{_e(tag)}</a> <span class="count">{len(tagged)}</span></li>'
            for tag, tagged in sorted(tags.items(), key=lambda pair: pair[0].lower())
        )
        body = f'<h1>Tags</h1>\n<ul class="tag-list">{cloud}</ul>' if cloud else "<h1>Tags</h1>\n<p>No tags yet.</p>"
        net.write_atomic(self.out / "tags" / "index.html", self._page("Tags", body, "../").encode("utf-8"))
        net.write_atomic(self.out / "feed.xml", self.feed(items))
        self.report.posts = len(items)
        return self.report


def export(folder: Path, config: Settings, vault: Path | None = None, out: Path | None = None, drafts: bool = False, fetch=None) -> Report:
    """Write the site; blocking."""
    return Site(folder, out or config.output_dir, config, vault, drafts, fetch).build()


def preview(folder: Path, post: Path, config: Settings, vault: Path | None = None) -> Path:
    """Write a site with the drafts too, for looking at; the page of ``post``."""
    out = paths.data_dir() / "blog-preview"
    site = Site(folder, out, config, vault, drafts=True)
    site.build()
    slug = next((one.slug for one in posts(folder, drafts=True) if one.path == post), "")
    return out / "posts" / f"{slug}.html" if slug else out / "index.html"


STYLE = """\
:root {
  color-scheme: light dark;
  --bg: #fdfcf9; --fg: #1f1d1a; --muted: #6b665e; --accent: #8a3b12; --rule: #e4e0d8; --card: #f4f1ea;
  --serif: Charter, "Bitstream Charter", "Sitka Text", Cambria, Georgia, serif;
  --sans: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #16161a; --fg: #e6e3dc; --muted: #a29d94; --accent: #f0a46c; --rule: #2e2d33; --card: #202026; }
}
* { box-sizing: border-box; }
html { font-size: 112.5%; -webkit-text-size-adjust: 100%; }
body {
  margin: 0 auto; max-width: 42rem; padding: 1.5rem 1.25rem 3rem;
  background: var(--bg); color: var(--fg); font-family: var(--serif); line-height: 1.6;
  text-rendering: optimizeLegibility; hyphens: auto; overflow-wrap: break-word;
}
a { color: var(--accent); text-underline-offset: 0.15em; }
header.site { display: flex; flex-wrap: wrap; gap: 0.5rem 1.5rem; align-items: baseline; justify-content: space-between;
  border-bottom: 1px solid var(--rule); padding-bottom: 0.75rem; margin-bottom: 2rem; font-family: var(--sans); }
.site-title { font-weight: 700; font-size: 1.15rem; color: var(--fg); text-decoration: none; }
header.site nav a { margin-left: 1rem; font-size: 0.9rem; }
footer.site { margin-top: 4rem; padding-top: 1rem; border-top: 1px solid var(--rule); color: var(--muted); font: 0.85rem var(--sans); }
h1, h2, h3, h4 { font-family: var(--sans); line-height: 1.25; margin: 2rem 0 0.75rem; }
h1 { font-size: 2rem; margin-top: 0; }
article header h1 { margin-bottom: 0.25rem; }
.meta { color: var(--muted); font: 0.85rem var(--sans); margin-top: 0; }
.tags a { margin-right: 0.5rem; text-decoration: none; }
.draft { color: #b3261e; font: 600 0.8rem var(--sans); text-transform: uppercase; letter-spacing: 0.05em; }
blockquote { margin: 1.5rem 0; padding: 0.25rem 0 0.25rem 1.25rem; border-left: 3px solid var(--accent); color: var(--fg); font-style: italic; }
blockquote p:last-child { font-style: normal; font-size: 0.9rem; color: var(--muted); }
img, video, iframe { max-width: 100%; height: auto; }
figure { margin: 2rem 0; }
figure img, figure video { display: block; margin: 0 auto; border-radius: 4px; }
figure audio { width: 100%; }
figcaption { color: var(--muted); font: 0.85rem/1.4 var(--sans); margin-top: 0.5rem; text-align: center; }
.frame { position: relative; aspect-ratio: 16 / 9; }
.frame iframe { position: absolute; inset: 0; width: 100%; height: 100%; border: 0; border-radius: 4px; }
.embed-link { font: 0.8rem var(--sans); text-align: center; margin: 0.25rem 0 0; }
.card { display: block; padding: 0.75rem 1rem; border: 1px solid var(--rule); border-radius: 6px; background: var(--card);
  text-decoration: none; color: var(--fg); font-family: var(--sans); }
.card span { display: block; }
.card-kind, .card-url { color: var(--muted); font-size: 0.8rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.card-title { font-weight: 600; }
pre, code { font-family: var(--mono); font-size: 0.85em; }
pre { background: var(--card); padding: 0.75rem 1rem; border-radius: 6px; overflow-x: auto; line-height: 1.45; }
:not(pre) > code { background: var(--card); padding: 0.1em 0.3em; border-radius: 3px; }
table { border-collapse: collapse; width: 100%; font: 0.9rem var(--sans); display: block; overflow-x: auto; }
th, td { border-bottom: 1px solid var(--rule); padding: 0.4rem 0.6rem; text-align: left; }
hr { border: 0; border-top: 1px solid var(--rule); margin: 2.5rem 0; }
ul.posts { list-style: none; padding: 0; margin: 0; }
.entry { display: flex; gap: 1rem; padding: 1.25rem 0; border-bottom: 1px solid var(--rule); }
.entry h2 { margin: 0 0 0.25rem; font-size: 1.3rem; }
.entry h2 a { color: var(--fg); text-decoration: none; }
.entry p { margin: 0.25rem 0; }
.entry .cover { flex: 0 0 7rem; }
.entry .cover img { width: 7rem; height: 5rem; object-fit: cover; border-radius: 4px; display: block; }
.tag-list { list-style: none; padding: 0; display: flex; flex-wrap: wrap; gap: 0.5rem 1.25rem; font-family: var(--sans); }
.count { color: var(--muted); font-size: 0.8rem; }
.pager { display: flex; justify-content: space-between; gap: 1rem; margin-top: 3rem; font: 0.9rem var(--sans); }
.pager a[rel=next] { margin-left: auto; text-align: right; }
.visually-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
@media (max-width: 34rem) {
  html { font-size: 106%; }
  .entry { flex-direction: column; }
  .entry .cover, .entry .cover img { width: 100%; height: auto; max-height: 12rem; }
  h1 { font-size: 1.6rem; }
}
@media print { header.site nav, footer.site, .pager { display: none; } body { max-width: none; } }
"""
