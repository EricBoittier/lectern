"""Programming documentation: the standard libraries and manuals of C, C++,
Python, Rust, JavaScript and TypeScript.

Every text has a key ``site:path``, such as ``python:library/functions.html#zip``
or ``rust-book:ch04-01-what-is-ownership.html``. Each site publishes an index
of its pages (a Sphinx inventory, an mdBook contents page, a symbol list…);
the indices are cached for a week and searched locally.
"""

from __future__ import annotations

import json
import random
import re
import time
import zlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree
from lxml import html as lxml_html

from lectern import code, documents, net, paths, remote
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import SEARCH_LIMIT, Tick, make_book, no_tick

SOURCE = "docs"
INDEX_TTL = 7 * 24 * 3600  # seconds an index is kept before it is downloaded again
WORKERS = 4  # one per host at most, so that no site sees parallel requests

# -- the catalogue -----------------------------------------------------------


@dataclass(frozen=True)
class Site:
    """Where a set of pages lives and how its index is read."""

    id: str
    base: str  # pages are base + path
    kind: str  # sphinx, pep, mdbook, rustdoc, cppreference, guidelines, stroustrup, pdf, mdn, ecma
    index: str  # the URL of the index, relative to base; "" for a fixed list

    @property
    def host(self) -> str:
        return urlsplit(self.base).hostname or ""


@dataclass(frozen=True)
class Manual:
    """One authoritative text, as listed in the catalogue."""

    id: str
    site: str
    language: str  # Python, Rust, C++, C or JavaScript
    title: str
    authors: str
    license: str
    front: str  # the path opened from the catalogue
    prefix: str = ""  # the paths of the site that belong to this manual; several are separated by spaces
    about: str = ""
    # For a book read from start to end: the contents page that lists its
    # chapters. Opening ``front`` then gives every chapter, in order.
    chapters: str = ""


# The declarations of TypeScript's standard library, from the last release
# branch that keeps them in src/lib (main has moved on to the Go compiler).
TS_RELEASE = "release-5.9"
TS_LIBS = (
    "es5.d.ts", "es2015.core.d.ts", "es2015.collection.d.ts", "es2015.iterable.d.ts", "es2015.promise.d.ts",
    "es2015.proxy.d.ts", "es2015.reflect.d.ts", "es2015.symbol.wellknown.d.ts", "es2016.array.include.d.ts",
    "es2017.object.d.ts", "es2017.string.d.ts", "es2018.asynciterable.d.ts", "es2019.array.d.ts", "es2020.bigint.d.ts",
    "es2021.promise.d.ts", "es2021.weakref.d.ts", "es2022.array.d.ts", "es2022.error.d.ts", "es2023.array.d.ts",
    "esnext.collection.d.ts", "esnext.disposable.d.ts", "esnext.iterator.d.ts", "decorators.d.ts", "dom.generated.d.ts",
)
# Libraries too large to index member by member.
TS_TOP_LEVEL_ONLY = {"dom.generated.d.ts"}

SITES = {
    site.id: site
    for site in (
        Site("python", "https://docs.python.org/3/", "sphinx", "objects.inv"),
        Site("pep", "https://peps.python.org/", "pep", "api/peps.json"),
        Site("rust-std", "https://doc.rust-lang.org/std/", "rustdoc", "all.html"),
        Site("rust-book", "https://doc.rust-lang.org/book/", "mdbook", "toc.html"),
        Site("rust-reference", "https://doc.rust-lang.org/reference/", "mdbook", "toc.html"),
        Site("nomicon", "https://doc.rust-lang.org/nomicon/", "mdbook", "toc.html"),
        Site("rust-by-example", "https://doc.rust-lang.org/rust-by-example/", "mdbook", "toc.html"),
        Site("cppreference", "https://en.cppreference.com/", "cppreference", "cpp/symbol_index c/symbol_index"),
        Site(
            "cppcoreguidelines", "https://raw.githubusercontent.com/isocpp/CppCoreGuidelines/master/", "guidelines",
            "CppCoreGuidelines.md",
        ),
        Site("stroustrup", "https://www.stroustrup.com/", "stroustrup", "bs_faq.html bs_faq2.html papers.html"),
        Site("wg14", "https://www.open-std.org/jtc1/sc22/wg14/www/docs/", "pdf", ""),
        Site("mdn", "https://developer.mozilla.org/en-US/docs/", "mdn", "/en-US/search-index.json"),
        Site("ecma262", "https://tc39.es/ecma262/multipage/", "ecma", "index.html"),
        Site("typescript", "https://www.typescriptlang.org/", "typescript", "docs/handbook/intro.html docs/handbook/utility-types.html"),
        Site("ts-lib", f"https://raw.githubusercontent.com/microsoft/TypeScript/{TS_RELEASE}/src/lib/", "dts", " ".join(TS_LIBS)),
    )
}

PSF = "Python Software Foundation"
RUST = "The Rust Project Developers"
RUST_LICENSE = "MIT or Apache-2.0"
MANUALS = [
    Manual(
        "python-library", "python", "Python", "The Python Standard Library", PSF,
        "PSF License (examples: Zero-Clause BSD)", "library/index.html", "library/ builtins/",
        "Every module, function and type of the standard library.",
    ),
    Manual(
        "python-reference", "python", "Python", "The Python Language Reference", f"Guido van Rossum; {PSF}",
        "PSF License", "reference/", "reference/", "The syntax and core semantics of Python.",
        chapters="reference/index.html",
    ),
    Manual(
        "python-tutorial", "python", "Python", "The Python Tutorial", f"Guido van Rossum; {PSF}",
        "PSF License", "tutorial/", "tutorial/", "An informal introduction, first written by Guido van Rossum.",
        chapters="tutorial/index.html",
    ),
    Manual(
        "python-docs", "python", "Python", "Python HOWTOs, FAQs and C API", PSF, "PSF License", "index.html", "",
        "The rest of docs.python.org: HOWTOs, FAQs, the C API, the glossary.",
    ),
    Manual(
        "peps", "pep", "Python", "Python Enhancement Proposals", "The Python community",
        "public domain or CC0-1.0", "0", "", "Design documents: style, typing, packaging and more.",
    ),
    Manual(
        "rust-std", "rust-std", "Rust", "The Rust Standard Library", RUST, RUST_LICENSE, "index.html", "",
        "Every type, trait, function and macro of std.",
    ),
    Manual(
        "rust-book", "rust-book", "Rust", "The Rust Programming Language", "Steve Klabnik, Carol Nichols, Chris Krycho",
        RUST_LICENSE, "print.html", "", "“The book”: Rust from the start.",
    ),
    Manual(
        "rust-reference", "rust-reference", "Rust", "The Rust Reference", RUST, RUST_LICENSE, "print.html", "",
        "The primary reference for the language.",
    ),
    Manual(
        "nomicon", "nomicon", "Rust", "The Rustonomicon", f"Alexis Beingessner; {RUST}", RUST_LICENSE, "print.html", "",
        "The dark arts of unsafe Rust.",
    ),
    Manual(
        "rust-by-example", "rust-by-example", "Rust", "Rust by Example", RUST, RUST_LICENSE, "print.html", "",
        "Runnable examples of Rust concepts and the standard library.",
    ),
    Manual(
        "cppreference-cpp", "cppreference", "C++", "cppreference: the C++ standard library", "cppreference.com contributors",
        "CC-BY-SA 3.0 and GFDL", "cpp", "cpp", "The language and standard library of C++, by header and symbol.",
    ),
    Manual(
        "cpp-core-guidelines", "cppcoreguidelines", "C++", "C++ Core Guidelines", "Bjarne Stroustrup; Herb Sutter",
        "Standard C++ Foundation licence (copy and modify freely)", "", "",
        "Rules for using modern C++ well, with their reasons.",
    ),
    Manual(
        "stroustrup-faq", "stroustrup", "C++", "Bjarne Stroustrup's FAQ", "Bjarne Stroustrup",
        "© Bjarne Stroustrup; free to read online", "bs_faq.html", "bs_faq.html", "About C++ and its history.",
    ),
    Manual(
        "stroustrup-style", "stroustrup", "C++", "Bjarne Stroustrup's C++ Style and Technique FAQ", "Bjarne Stroustrup",
        "© Bjarne Stroustrup; free to read online", "bs_faq2.html", "bs_faq2.html", "Questions about writing C++.",
    ),
    Manual(
        "stroustrup-papers", "stroustrup", "C++", "Bjarne Stroustrup's papers", "Bjarne Stroustrup",
        "© Bjarne Stroustrup and publishers; free to read online", "papers.html", "",
        "The papers he makes available, as PDF.",
    ),
    Manual(
        "cppreference-c", "cppreference", "C", "cppreference: the C standard library", "cppreference.com contributors",
        "CC-BY-SA 3.0 and GFDL", "c", "c", "The language and standard library of C, by header and symbol.",
    ),
    Manual(
        "c11", "wg14", "C", "C11 standard, final draft (N1570)", "ISO/IEC JTC1/SC22/WG14",
        "working draft published by WG14; free to read", "n1570.pdf", "n1570", "ISO/IEC 9899:2011 as last drafted (PDF).",
    ),
    Manual(
        "c23", "wg14", "C", "C23 standard, final draft (N3220)", "ISO/IEC JTC1/SC22/WG14",
        "working draft published by WG14; free to read", "n3220.pdf", "n3220", "ISO/IEC 9899:2024 as last drafted (PDF).",
    ),
    Manual(
        "mdn-js", "mdn", "JavaScript", "MDN JavaScript reference", "MDN contributors",
        "CC-BY-SA 2.5 (code samples: CC0)", "Web/JavaScript/Reference", "Web/JavaScript",
        "Built-in objects, statements and operators, with examples.",
    ),
    Manual(
        "ecma262", "ecma262", "JavaScript", "ECMAScript Language Specification (ECMA-262)", "Ecma International, TC39",
        "Ecma copyright; free to copy and publish", "", "", "The standard that defines JavaScript.",
    ),
    Manual(
        "ts-handbook", "typescript", "TypeScript", "The TypeScript Handbook", "Microsoft and the TypeScript contributors",
        "CC-BY-4.0 (code samples: MIT)", "docs/handbook/", "docs/",
        "The language guide and reference from typescriptlang.org, with the utility types.",
        chapters="docs/handbook/intro.html",
    ),
    Manual(
        "ts-lib", "ts-lib", "TypeScript", "TypeScript standard library declarations", "Microsoft and the TypeScript contributors",
        "Apache-2.0", "es5.d.ts", "", "The lib.*.d.ts files: Array<T>, Promise<T>, Partial<T>, the DOM and more.",
    ),
]
MANUAL_BY_ID = {manual.id: manual for manual in MANUALS}

# PEPs listed in the catalogue beside the manuals.
SELECTED_PEPS = {
    8: ("Style Guide for Python Code", "Guido van Rossum, Barry Warsaw, Alyssa Coghlan"),
    20: ("The Zen of Python", "Tim Peters"),
    257: ("Docstring Conventions", "David Goodger, Guido van Rossum"),
    484: ("Type Hints", "Guido van Rossum, Jukka Lehtosalo, Łukasz Langa"),
    3333: ("Python Web Server Gateway Interface v1.0.1", "Phillip J. Eby"),
}

LANGUAGES = {
    "python": "Python", "py": "Python", "python3": "Python",
    "rust": "Rust", "rs": "Rust",
    "c++": "C++", "cpp": "C++", "cxx": "C++",
    "c": "C",
    "javascript": "JavaScript", "js": "JavaScript", "ecmascript": "JavaScript",
    "typescript": "TypeScript", "ts": "TypeScript",
}


def _prefix(manual: Manual, path: str) -> int:
    """The length of the manual's prefix that ``path`` starts with, or -1."""
    return max((len(prefix) for prefix in manual.prefix.split() or [""] if path.startswith(prefix)), default=-1)


def manual_of(site: str, path: str) -> Manual:
    """The manual a page belongs to: the one with the longest matching prefix."""
    candidates = [manual for manual in MANUALS if manual.site == site and _prefix(manual, path) >= 0]
    if not candidates:
        raise BookNotAvailable(f"{site}:{path}")
    return max(candidates, key=lambda manual: _prefix(manual, path))


def split_key(key: str) -> tuple[Site, str]:
    site, _, path = key.partition(":")
    if site not in SITES or ".." in path or path.startswith("/") or "://" in path:
        raise BookNotAvailable(key)
    return SITES[site], path


def web_url(key: str) -> str:
    """The page of a key on the web, for Book.url."""
    try:
        site, path = split_key(key)
    except BookNotAvailable:
        return ""
    if site.id == "pep":
        number, _, fragment = path.partition("#")
        return f"https://peps.python.org/pep-{int(number or 0):04d}/" + (f"#{fragment}" if fragment else "")
    if site.id == "cppcoreguidelines":
        return "https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines" + (f"#{path}" if path else "")
    if site.id == "ecma262" and path.startswith("#"):
        return f"https://tc39.es/ecma262/{path}"
    if site.id == "ecma262" and not path:
        return "https://tc39.es/ecma262/"  # the whole specification on one page
    if site.id == "ts-lib":
        return f"https://github.com/microsoft/TypeScript/blob/{TS_RELEASE}/src/lib/{path.partition('#')[0]}"
    return site.base + path


def recognise(url: str) -> str | None:
    """The key of a documentation page on the web, or None."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    path = parts.path
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    if host == "docs.python.org":
        match = re.match(r"/3(?:\.\d+)?/(.*)", path)
        return f"python:{match.group(1) or 'index.html'}{fragment}" if match else None
    if host == "peps.python.org":
        match = re.match(r"/pep-(\d+)", path)
        return f"pep:{int(match.group(1))}{fragment}" if match else None
    if host == "doc.rust-lang.org":
        match = re.match(r"/(?:stable/|beta/|nightly/)?(std|book|reference|nomicon|rust-by-example)/(.*)", path)
        if match:
            site = {"std": "rust-std", "book": "rust-book", "reference": "rust-reference"}.get(match.group(1), match.group(1))
            return f"{site}:{match.group(2) or 'index.html'}{fragment}"
        return None
    if host == "en.cppreference.com":
        match = re.match(r"/(?:w/)?((?:cpp|c)(?:/.*)?)$", path)
        return f"cppreference:{match.group(1).removesuffix('.html')}" if match else None
    if host == "isocpp.github.io" and path.startswith("/CppCoreGuidelines/CppCoreGuidelines"):
        return f"cppcoreguidelines:{parts.fragment.lower()}"  # the anchors of the source are lower case
    if host == "stroustrup.com":
        name = path.lstrip("/")
        return f"stroustrup:{name}{fragment}" if re.fullmatch(r"[\w.+-]+\.(html|pdf)", name) else None
    if host == "open-std.org":
        match = re.search(r"/wg14/www/docs/(n1570|n3220)\.pdf$", path)
        return f"wg14:{match.group(1)}.pdf" if match else None
    if host == "developer.mozilla.org":
        match = re.match(r"/[\w-]+/docs/(Web/JavaScript(?:/.*)?)$", path)
        return f"mdn:{match.group(1).rstrip('/')}" if match else None
    if host == "tc39.es":
        if path.startswith("/ecma262/multipage/"):
            return f"ecma262:{path[len('/ecma262/multipage/'):]}{fragment}"
        if path in ("/ecma262", "/ecma262/"):
            return f"ecma262:{fragment}"
    if host == "typescriptlang.org" and path.startswith("/docs/"):
        return f"typescript:{path[1:]}{fragment}"
    if host == "github.com":
        match = re.fullmatch(r"/microsoft/TypeScript/blob/[^/]+/src/lib/([\w.]+\.d\.ts)", path)
        return f"ts-lib:{match.group(1)}" if match else None
    return None


# -- indices ---------------------------------------------------------------

# An entry is [name, detail, path], and for PEPs also the authors.
Entry = list[str]


def _index_dir() -> Path:
    path = paths.data_dir() / "docs-index"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _get_text(http: httpx.Client, url: str, tick: Tick) -> str:
    return remote.get(http, url, tick=tick).text


def _inventory(data: bytes) -> list[Entry]:
    """Objects and pages from a Sphinx ``objects.inv``."""
    header = data.split(b"\n", 4)
    if len(header) < 5 or not header[0].startswith(b"# Sphinx inventory version 2"):
        raise ValueError("not a Sphinx inventory")
    body = zlib.decompress(header[4]).decode("utf-8", "replace")
    wanted = {
        "py:module", "py:class", "py:function", "py:method", "py:exception", "py:attribute", "py:data",
        "py:property", "py:decorator", "py:classmethod", "py:staticmethod", "std:doc", "std:term",
    }
    entries = []
    for line in body.splitlines():
        match = re.match(r"(.+?)\s+(\S+?:\S+)\s+-?\d+\s+(\S*)\s*(.*)", line)
        if not match or match.group(2) not in wanted:
            continue
        name, role, uri, shown = match.groups()
        uri = uri[:-1] + name if uri.endswith("$") else uri
        kind = role.partition(":")[2]
        if role == "std:doc":
            entries.append([shown if shown and shown != "-" else name, "page", uri])
        else:
            entries.append([name, kind, uri])
    return entries


def _peps(data: dict) -> list[Entry]:
    return [
        [f"PEP {pep['number']}", pep.get("title", ""), str(pep["number"]), pep.get("authors", "")]
        for pep in data.values()
        if isinstance(pep, dict) and "number" in pep
    ]


def _mdbook_toc(html: str) -> list[Entry]:
    tree = lxml_html.document_fromstring(html)
    entries: dict[str, Entry] = {}
    for link in tree.iter("a"):
        href = link.get("href") or ""
        if href and not href.startswith(("#", "http:", "https:", "/")) and href.endswith(".html"):
            entries.setdefault(href, [" ".join(link.text_content().split()), "chapter", href])
    return list(entries.values())


def _rustdoc_all(html: str) -> list[Entry]:
    entries = []
    for section in re.split(r'<h3 id="', html)[1:]:
        kind = section.partition('"')[0].rstrip("s")
        for href, name in re.findall(r'<li><a href="([^"]+)">([^<]+)</a>', section):
            name = name if kind == "primitive" else f"std::{name}"
            entries.append([name, kind, href])
    return entries


def _cppreference_symbols(html: str, area: str) -> list[Entry]:
    entries = []
    for href, name in re.findall(rf'<a href="/({area}/[^"#]*)"[^>]*><tt>([^<]+)</tt>', html):
        name = lxml_html.fromstring(f"<span>{name}</span>").text_content()
        entries.append([f"std::{name}" if area == "cpp" else name, "C++ symbol" if area == "cpp" else "C symbol", href])
    return entries


_GUIDELINE_HEADING = re.compile(r'^(#{1,4}) *<a name="([^"]+)"></a>(.*)$', re.M)


def _guidelines(markdown: str) -> list[Entry]:
    return [[title.strip().replace("`", ""), "rule" if level == "###" else "section", anchor] for level, anchor, title in _GUIDELINE_HEADING.findall(markdown)]


def _stroustrup(html: str, page: str) -> list[Entry]:
    if page == "papers.html":
        entries = {}
        for href, name in re.findall(r'<a href="(?:https?://www\.stroustrup\.com/)?([\w.+-]+\.pdf)">(.*?)</a>', html, re.S):
            name = " ".join(re.sub(r"<[^>]+>", "", name).split())
            if not name or re.fullmatch(r"(?i)(plain )?pdf( version)?.*", name):
                name = href.removesuffix(".pdf").replace("_", " ").replace("-", " ")
            entries.setdefault(href, [name, "paper", href])
        return list(entries.values())
    return [
        [" ".join(re.sub(r"<[^>]+>", "", question).split()), "question", f"{page}#{anchor}"]
        for anchor, question in re.findall(r'<h2>\s*<a name="([^"]+)">(.*?)</a>', html, re.S)
    ]


def _mdn(data: list) -> list[Entry]:
    prefix = "/en-US/docs/"
    return [
        [item["title"], "", item["url"][len(prefix):]]
        for item in data
        if item.get("url", "").startswith(prefix + "Web/JavaScript")
    ]


def _ecma_toc(html: str) -> list[Entry]:
    tree = lxml_html.document_fromstring(html)
    menu = tree.get_element_by_id("menu-toc", None)
    entries = []
    for link in (menu if menu is not None else tree).iter("a"):
        href = (link.get("href") or "").removeprefix("./")
        if "#sec-" not in href:
            continue
        number = link.find("span")
        detail = f"§ {number.text_content().strip()}" if number is not None else ""
        entries.append([link.get("title") or link.text_content().strip(), detail, href])
    return entries


def _typescript_pages(html: str, page: str) -> list[Entry]:
    """The pages in the sidebar of the handbook, or the headings of the utility types."""
    tree = lxml_html.document_fromstring(html)
    if page.endswith("utility-types.html"):
        return [
            [" ".join(heading.text_content().split()), "utility type", f"{page}#{heading.get('id')}"]
            for heading in tree.iter("h2") if heading.get("id")
        ]
    entries: dict[str, Entry] = {}
    for link in tree.iter("a"):
        href = (link.get("href") or "").partition("#")[0]
        name = " ".join(link.text_content().split())
        if href.startswith("/docs/") and href.endswith(".html") and name:
            entries.setdefault(href, [name, "page", href[1:]])
    return list(entries.values())


_DECLARATION = re.compile(
    r"^(?:declare\s+)?(?:abstract\s+)?(interface|type|var|const|let|function|class|namespace)\s+([\w$]+)(<[^{=(]*?>)?", re.M,
)
_MEMBER = re.compile(r"^    (?:readonly\s+)?(\[[\w$.]+\]|[\w$]+)\??\s*([(<:])")  # not index signatures


def _block_end(lines: list[str], start: int) -> int:
    """The line after a declaration that starts at ``start``."""
    depth = 0
    for number in range(start, len(lines)):
        line = re.sub(r"//.*", "", lines[number])
        depth += line.count("{") + line.count("(") - line.count("}") - line.count(")")
        if depth <= 0 and line.rstrip().endswith((";", "}")):
            return number + 1
    return len(lines)


def _dts(source: str, name: str) -> list[Entry]:
    """Top-level declarations of a ``lib.*.d.ts``, and the members of its interfaces."""
    lines = source.split("\n")
    entries: dict[str, Entry] = {}
    for number, line in enumerate(lines):
        match = _DECLARATION.match(line)
        if not match:
            continue
        kind, identifier, generics = match.groups()
        entries.setdefault(f"{name}#{identifier}", [identifier + (generics or ""), kind, f"{name}#{identifier}"])
        if kind != "interface" or name in TS_TOP_LEVEL_ONLY:
            continue
        for member_line in lines[number + 1:_block_end(lines, number)]:
            member = _MEMBER.match(member_line)
            if member and member.group(1) != "new":
                path = f"{name}#{identifier}.{member.group(1).strip('[]')}"
                kind = "method" if member.group(2) in "(<" else "property"
                entries.setdefault(path, [f"{identifier}.{member.group(1).strip('[]')}", kind, path])
    return list(entries.values())


def _with_comment(lines: list[str], start: int) -> int:
    """Where a declaration starts with the JSDoc comment above it."""
    if start and lines[start - 1].strip().endswith("*/"):
        while start and not lines[start - 1].lstrip().startswith("/**"):
            start -= 1
        return max(start - 1, 0)
    return start


def dts_declaration(source: str, target: str) -> str:
    """Every declaration of ``target`` (``Array`` or ``Array.map``) in a .d.ts, with its comments."""
    lines = source.split("\n")
    name, _, member = target.partition(".")
    parts = []
    for number, line in enumerate(lines):
        match = _DECLARATION.match(line)
        if not match or match.group(2) != name:
            continue
        end = _block_end(lines, number)
        if not member:
            parts.append("\n".join(lines[_with_comment(lines, number):end]))
            continue
        for inner in range(number + 1, end):
            found = _MEMBER.match(lines[inner])
            if found and found.group(1).strip("[]") == member:
                parts.append(f"{match.group(0)} {{ …\n" + "\n".join(lines[_with_comment(lines, inner):_block_end(lines, inner)]) + "\n}")
    if not parts:
        raise BookNotAvailable(f"no declaration of {target}")
    return "\n\n".join(parts)


WG14 = [
    ["N1570: C11, final draft of ISO/IEC 9899:2011", "standard", "n1570.pdf"],
    ["N3220: C23, final draft of ISO/IEC 9899:2024", "standard", "n3220.pdf"],
]


def _download_index(http: httpx.Client, site: Site, tick: Tick) -> list[Entry]:
    if site.kind == "pdf":
        return WG14
    if site.kind == "sphinx":
        return _inventory(remote.get(http, site.base + site.index, tick=tick).content)
    if site.kind == "pep":
        return _peps(remote.get_json(http, site.base + site.index, tick=tick))
    if site.kind == "mdn":
        return _mdn(remote.get(http, urljoin(site.base, site.index), tick=tick).json())
    if site.kind == "mdbook":
        return _mdbook_toc(_get_text(http, site.base + site.index, tick))
    if site.kind == "rustdoc":
        return _rustdoc_all(_get_text(http, site.base + site.index, tick))
    if site.kind == "ecma":
        return _ecma_toc(_get_text(http, site.base + site.index, tick))
    if site.kind == "guidelines":
        return _guidelines(_get_text(http, site.base + site.index, tick))
    entries: list[Entry] = []
    if site.kind == "dts":
        for name in site.index.split():
            try:
                entries += _dts(_get_text(http, site.base + name, tick), name)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:  # a library renamed in a later release
                    raise
        return entries
    for page in site.index.split():
        html = _get_text(http, site.base + page, tick)
        if site.kind == "cppreference":
            entries += _cppreference_symbols(html, page.partition("/")[0])
        elif site.kind == "typescript":
            entries += _typescript_pages(html, page)
        else:
            entries += _stroustrup(html, page)
    return entries


def load_index(http: httpx.Client, site: str, tick: Tick = no_tick) -> list[Entry]:
    """The pages of a site, from the cache if it is less than a week old."""
    cache = _index_dir() / f"{site}.json"
    stale: list[Entry] | None = None
    if cache.exists():
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            if time.time() - saved["fetched"] < INDEX_TTL:
                return saved["entries"]
            stale = saved["entries"]
        except (ValueError, KeyError, TypeError):
            pass
    try:
        entries = _download_index(http, SITES[site], tick)
    except (httpx.HTTPError, ValueError, zlib.error, etree.LxmlError):
        if stale is not None:
            return stale  # better old than nothing
        raise
    if not entries:
        if stale is not None:
            return stale
        raise BookNotAvailable(f"the index of {site} is empty")
    data = json.dumps({"fetched": time.time(), "entries": entries}, ensure_ascii=False, separators=(",", ":"))
    net.write_atomic(cache, data.encode("utf-8"))
    return entries


def cached_index(site: str) -> list[Entry]:
    """The cached index of a site, however old, without the network."""
    try:
        return json.loads((_index_dir() / f"{site}.json").read_text(encoding="utf-8"))["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _load_many(http: httpx.Client, sites: list[str], tick: Tick, warn: Callable[[str], None]) -> dict[str, list[Entry]]:
    """The indices of several sites; one worker per host keeps each site polite."""
    by_host: dict[str, list[str]] = {}
    for site in sites:
        by_host.setdefault(SITES[site].host, []).append(site)
    found: dict[str, list[Entry]] = {}
    failures: list[Exception] = []

    def load(group: list[str]) -> None:
        for site in group:
            try:
                found[site] = load_index(http, site)
            except (httpx.HTTPError, BookNotAvailable, ValueError, zlib.error, etree.LxmlError) as exc:
                failures.append(exc)
                warn(f"the {site} index could not be loaded: {net.describe(exc)}")

    with ThreadPoolExecutor(WORKERS) as pool:
        pending = {pool.submit(load, group) for group in by_host.values()}
        try:
            while pending:
                tick()
                _, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
        except BaseException:
            for future in pending:
                future.cancel()
            raise
    if failures and not found:
        raise failures[0]
    return found


# -- search ----------------------------------------------------------------


def _language_of(word: str) -> str:
    return LANGUAGES.get(word.lower(), "")


def _plain(name: str) -> str:
    """A name as compared with a query: lower case, without ``()`` and ``<>``."""
    name = name.lower().replace("()", "").replace("<>", "").strip()
    return re.sub(r"\s+", " ", name)


def _heads(name: str, lower: bool = True) -> set[str]:
    """Forms of a name that count as exact: before a colon, dash or parenthesis."""
    plain = _plain(name) if lower else re.sub(r"\s+", " ", name.replace("()", "").replace("<>", "").strip())
    heads = {plain, re.split(r": | – | — |\s*\(", plain)[0].strip()}
    heads |= {re.sub(r"<[^<>]*>$", "", head) for head in heads}  # Partial<T> is Partial
    return {head for head in heads if head}


def _ends(heads: set[str], phrase: str) -> bool:
    return any(head.endswith(("." + phrase, "::" + phrase, "/" + phrase)) for head in heads)


def _has(text: str, word: str) -> bool:
    """Whether ``word`` occurs in ``text``; one or two letters only at the start of a word."""
    if len(word) > 2:
        return word in text
    return re.search(rf"(?<![a-z0-9]){re.escape(word)}", text) is not None


def rank(name: str, detail: str, phrase: str, words: list[str], typed: str = "") -> int | None:
    """0 for the exact name, then its last part, a prefix, all words; None if no match.

    Names written as ``typed`` (with its capitals) come before others of their rank.
    """
    heads = _heads(name)
    cased = _heads(name, lower=False) if typed else set()
    if phrase in heads:
        return 0 if not typed or typed in cased else 1
    if _ends(heads, phrase):
        return 2 if not typed or _ends(cased, typed) else 3
    plain = _plain(name)
    boundary = not phrase[-1:].isalnum() or not plain[len(phrase):len(phrase) + 1].isalnum()
    if plain.startswith(phrase) and boundary:
        return 4
    if all(_has(plain, word) for word in words):
        return 5
    if all(_has(f"{plain} {detail.lower()}", word) for word in words):
        return 6
    return None


def _terms(query: Query) -> tuple[str, list[str], str, str]:
    """The name searched for (also as typed), its words and the language asked for."""
    language = _language_of(query.language)
    terms = [term for term in query.positive]
    if len(terms) > 1 and not language:
        for term in terms:
            if _language_of(term.raw.lstrip("'")):
                language = _language_of(term.raw.lstrip("'"))
                terms.remove(term)
                break
    typed = " ".join(term.raw.strip("'\"") if not term.phrase else term.text for term in terms)
    words = [word.lower() for term in terms for word in term.words]
    return _plain(typed), words, language, typed.replace("()", "")


def _entry_book(site: str, entry: Entry) -> Book:
    name, detail, path = entry[0], entry[1], entry[2]
    manual = manual_of(site, path)
    if site == "pep":
        title, authors = f"{name} – {detail}", entry[3] if len(entry) > 3 else manual.authors
        kind = ""
    else:
        title, authors, kind = name, manual.authors, detail
    if site == "ts-lib":
        kind = f"{detail} in lib.{path.partition('#')[0]}"  # the same interface is in several files
    subjects = f"{manual.language} · {manual.title}" + (f" · {kind}" if kind else "")
    return make_book(
        SOURCE, f"{site}:{path}", title, authors=authors, subjects=subjects, language="en",
        summary=f"{kind.capitalize() + ' in ' if kind else ''}{manual.title}. Licence: {manual.license}.",
    )


def manual_book(manual: Manual) -> Book:
    """The catalogue entry of a manual: its front page or the whole text."""
    return make_book(
        SOURCE, f"{manual.site}:{manual.front}", manual.title, authors=manual.authors,
        subjects=f"{manual.language} · {manual.title}", language="en",
        summary=f"{manual.about}\n\nLicence: {manual.license}.\n{web_url(f'{manual.site}:{manual.front}')}",
    )


def listing() -> list[Book]:
    """The catalogue of manuals, with a few PEPs everyone should know."""
    books = []
    for manual in MANUALS:
        books.append(manual_book(manual))
        if manual.id == "peps":
            books += [
                make_book(
                    SOURCE, f"pep:{number}", f"PEP {number} – {title}", authors=authors,
                    subjects="Python · Python Enhancement Proposals", language="en",
                    summary=f"PEP {number}. Licence: {manual.license}.",
                )
                for number, (title, authors) in SELECTED_PEPS.items()
            ]
    return books


def search(
    http: httpx.Client, query: str | Query, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None,
) -> list[Book]:
    """Pages of the manuals whose names match, exact names first.

    ``lang:rust`` or a word such as rust, python, cpp, c, js beside others
    keeps to one language. Without words, the catalogue of manuals.
    """
    query = queries.parse(query)
    phrase, words, language, typed = _terms(query)
    manuals = [manual for manual in MANUALS if not language or manual.language == language]
    if not words:
        return [book for book in listing() if not language or book.subjects.startswith(language + " ·")]
    excluded = [word.lower() for term in query.negative for word in term.words]
    sites = list(dict.fromkeys(manual.site for manual in manuals))
    indices = _load_many(http, sites, tick, warn)
    order = {manual.id: number for number, manual in enumerate(MANUALS)}
    scored: list[tuple[int, int, int, Book]] = []
    for manual in manuals:
        score = rank(manual.title, manual.about, phrase, words)
        if score is not None:
            scored.append((min(score, 5), order[manual.id], 0, manual_book(manual)))
    for site, entries in indices.items():
        for entry in entries:
            score = rank(entry[0], entry[1], phrase, words, typed)
            if score is None:
                continue
            text = f"{entry[0]} {entry[1]}".lower()
            if any(word in text for word in excluded):
                continue
            try:
                manual = manual_of(site, entry[2])
            except BookNotAvailable:
                continue
            if language and manual.language != language:
                continue
            scored.append((score, order[manual.id], len(entry[0]), _entry_book(site, entry)))
    scored.sort(key=lambda item: item[:3])
    unique: dict[int, Book] = {}
    for *_, book in scored:
        unique.setdefault(book.id, book)  # a page named several times: by its best name
    return list(unique.values())[:SEARCH_LIMIT]


def random_page(http: httpx.Client, tick: Tick = no_tick, chooser: random.Random | None = None) -> Book:
    """A random page of a random manual."""
    chooser = chooser or random.Random()
    manuals = [manual for manual in MANUALS if manual.site != "wg14"]
    manual = chooser.choice(manuals)
    entries = [
        entry for entry in load_index(http, manual.site, tick)
        if manual_of(manual.site, entry[2]) == manual
    ]
    pages = [entry for entry in entries if entry[1] in ("page", "chapter")] or entries
    if not pages:
        return manual_book(manual)
    return _entry_book(manual.site, chooser.choice(pages))


def book_for(key: str) -> Book:
    """A book for a key, named from the cached index if it is there."""
    site, path = split_key(key)
    for entry in cached_index(site.id):
        if entry[2] == path or (path.startswith("#") and entry[2].endswith(path)):
            return _entry_book(site.id, entry)
    for manual in MANUALS:
        if manual.site == site.id and manual.front == path:
            return manual_book(manual)
    manual = manual_of(site.id, path)
    name = path.partition("#")[2] or path.rstrip("/").rpartition("/")[2].removesuffix(".html") or manual.title
    return make_book(
        SOURCE, key, name.replace("_", " "), authors=manual.authors,
        subjects=f"{manual.language} · {manual.title}", language="en",
    )


# -- reading ---------------------------------------------------------------

# Navigation and decoration in the pages of each kind of site.
_CHROME = {
    "sphinx": ["headerlink", "related", "sphinxsidebar", "footer"],
    "pep": ["headerlink"],
    "mdbook": ["nav-wrapper", "nav-chapters", "mobile-nav-chapters"],
    "rustdoc": ["src", "anchor", "rustdoc-breadcrumbs", "hideme", "notable-trait-badge-container", "out-of-band"],
    "cppreference": ["t-navbar", "editsection", "printfooter", "t-plot", "t-image", "toc"],
    "ecma": ["utils", "secnum-utils"],
    "typescript": ["language-id", "anchor", "whitespace-tight"],
}
_ROOTS = {
    "sphinx": ['//div[@role="main"]', '//div[contains(@class,"body")]'],
    "pep": ['//section[@id="pep-content"]', "//article"],
    "mdbook": ["//main"],
    "rustdoc": ['//section[@id="main-content"]'],
    "cppreference": ['//div[@id="mw-content-text"]', '//div[@id="content"]'],
    "stroustrup": ["//body"],
    "ecma": ['//div[@id="spec-container"]', "//body"],
    "typescript": ['//*[@id="handbook-content"]', "//article"],
}
# Where a page's own title is, when it is not the first heading of its text.
_TITLES = {"cppreference": '//h1[@id="firstHeading"]', "pep": '//h1[contains(@class,"page-title")]'}
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def _class_has(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def _heading_section(heading) -> object:
    """A heading with what follows it up to the next heading of its rank."""
    parent = heading.getparent()
    first = next((child for child in parent if isinstance(child.tag, str) and child.tag in _HEADINGS), None)
    if parent.tag == "section" or "section" in (parent.get("class") or "").split() or parent.tag.startswith("emu-"):
        if first is heading:
            return parent
    level = int(heading.tag[1])
    part = lxml_html.Element("div")
    part.append(deepcopy(heading))
    for sibling in heading.itersiblings():
        if isinstance(sibling.tag, str) and sibling.tag in _HEADINGS and int(sibling.tag[1]) <= level:
            break
        part.append(deepcopy(sibling))
    return part


def _fragment(tree, fragment: str):
    """The part of a page an anchor names: an entry, a section or a clause."""
    found = tree.xpath("//*[@id=$name or @name=$name]", name=fragment)
    if not found:
        return None
    element = found[0]
    if element.tag == "dt" and element.getparent() is not None and element.getparent().tag == "dl":
        return element.getparent()
    for candidate in (element, *element.iterancestors()):
        if not isinstance(candidate.tag, str):
            continue
        if candidate.tag in _HEADINGS:
            return _heading_section(candidate)
        if candidate.tag in ("section", "dl", "emu-clause", "emu-annex", "body", "main"):
            break
    return element


def _twoslash(tree) -> None:
    """Make the highlighted code of typescriptlang.org plain lines; hover notes become comments."""
    for pre in tree.iter("pre"):
        rows = pre.xpath(f".//div[{_class_has('line')} or {_class_has('meta-line')}] | .//span[{_class_has('error')}]")
        if not rows:
            continue
        lines = []
        for row in rows:
            content = row.text_content().replace("\xa0", " ").rstrip()
            if _class_has_value(row, "error"):
                message = row.find("span")
                content = "// error: " + " ".join((message.text_content() if message is not None else content).split())
            elif _class_has_value(row, "meta-line"):
                content = "// " + " ".join(content.split()) if content.strip() else ""
            lines.append(content)
        for child in list(pre):
            pre.remove(child)
        pre.text = "\n".join(lines)


def _class_has_value(element, name: str) -> bool:
    return name in (element.get("class") or "").split()


def _heading_text(element) -> str:
    heading = next(iter(element.iter(*_HEADINGS, "dt")), None)
    return " ".join(heading.text_content().replace("¶", "").split()) if heading is not None else ""


def html_text(data: bytes, kind: str, fragment: str = "") -> tuple[str, str]:
    """The title and text of a documentation page, or of the part ``fragment`` names."""
    tree = lxml_html.document_fromstring(data)
    page_title = " ".join((tree.findtext(".//title") or "").split())
    for name in _CHROME.get(kind, []):
        for element in tree.xpath(f"//*[{_class_has(name)}]"):
            element.drop_tree()
    if kind == "typescript":
        _twoslash(tree)
    for button in list(tree.iter("button")):
        button.drop_tree()  # its label would show in the title
    for link in tree.iter("a"):
        link.attrib.pop("class", None)  # Sphinx's "reference" would be taken for a footnote
    titled = tree.xpath(_TITLES[kind]) if kind in _TITLES else []
    root = None
    for path in _ROOTS.get(kind, ["//body"]):
        found = tree.xpath(path)
        if found:
            root = found[0]
            break
    if root is None:
        root = tree
    title = (" ".join(titled[0].text_content().split()) if titled else "") or _heading_text(root) or page_title
    if fragment:
        part = _fragment(tree, fragment)
        if part is not None:
            root = part
            title = _heading_text(part) or title
    content = documents.tree_text(root)
    if not content.strip():
        raise BookNotAvailable("the page is empty")
    return title, content


def guideline_text(markdown: str, anchor: str = "") -> str:
    """The C++ Core Guidelines, or the section or rule ``anchor`` names."""
    if anchor:
        lines = markdown.split("\n")
        start = next((n for n, line in enumerate(lines) if f'<a name="{anchor}"></a>' in line and line.startswith("#")), None)
        if start is None:
            raise BookNotAvailable(f"no guideline {anchor}")
        level = len(lines[start]) - len(lines[start].lstrip("#"))
        end, fenced = len(lines), False
        for n in range(start + 1, len(lines)):
            if lines[n].startswith("```"):
                fenced = not fenced
            heading = re.match(r"(#{1,6}) ", lines[n])
            if heading and not fenced and len(heading.group(1)) <= level:
                end = n
                break
        markdown = "\n".join(lines[start:end])
    return documents.markdown(markdown)


def _mdn_text(data: dict) -> tuple[str, str]:
    doc = data.get("doc") or {}
    parts = []
    for section in doc.get("body") or []:
        value = section.get("value") or {}
        if section.get("type") != "prose" or not value.get("content"):
            continue
        heading = f"<h{3 if value.get('isH3') else 2}>{value['title']}</h{3 if value.get('isH3') else 2}>" if value.get("title") else ""
        parts.append(heading + value["content"])
    content = documents.fragment_text("".join(parts))
    if not content.strip():
        raise BookNotAvailable(doc.get("mdn_url", "MDN page"))
    return doc.get("title", ""), content


def _with_title(title: str, content: str) -> str:
    if title and not content.lstrip().lower().startswith(title.lower()):
        return f"{title}\n\n{content}"
    return content


def fetch_text(http: httpx.Client, key: str, tick: Tick = no_tick, progress: Progress | None = None) -> str:
    """The text of a page, a section of one, or a whole manual."""
    site, path = split_key(key)
    page, _, fragment = path.partition("#")
    manual = manual_of(site.id, path)
    url = web_url(key)
    try:
        if manual.chapters and path == manual.front:
            title, content = manual.title, _whole(http, site, manual, tick, progress)
        else:
            title, content = _read(http, site, page, fragment, tick, progress)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (404, 410):
            raise BookNotAvailable(url) from exc
        raise
    text = _with_title(title, content).rstrip("\n") + f"\n\n[{manual.title}. Licence: {manual.license}. Source: {url}]\n"
    return code.wrap(text, "typescript") if site.kind == "dts" else text


def _read(http: httpx.Client, site: Site, page: str, fragment: str, tick: Tick, progress: Progress | None) -> tuple[str, str]:
    if site.kind == "pdf" or page.endswith(".pdf"):
        extracted = documents.extract(net.get_document(site.base + page, progress, http), tick)
        return extracted.title, extracted.content
    if site.kind == "mdn":
        return _mdn_text(remote.get_json(http, f"{site.base}{page}/index.json", tick=tick))
    if site.kind == "guidelines":
        markdown = _get_text(http, site.base + site.index, tick)
        return ("C++ Core Guidelines" if not page else ""), guideline_text(markdown, page)
    if site.kind == "dts":
        source = _get_text(http, site.base + page, tick)
        body = dts_declaration(source, fragment) if fragment else source
        return (f"{fragment} ({page})" if fragment else f"lib.{page}"), code.indent(body)
    if site.kind == "pep":
        url = f"https://peps.python.org/pep-{int(page or 0):04d}/"
    elif site.kind == "ecma" and not page:
        url = "https://tc39.es/ecma262/"  # the single-page edition: the whole specification
    else:
        url = site.base + page
    data = net.get_document(url, progress, http).data
    return html_text(data, site.kind, fragment)


def chapters(html: str, kind: str, contents: str) -> list[str]:
    """The pages of a book in reading order, from its contents page at ``contents``.

    Sphinx: the top-level entries of the table of contents. typescriptlang.org:
    the introduction, then the handbook's own pages in the sidebar.
    """
    tree = lxml_html.document_fromstring(html)
    if kind == "sphinx":
        hrefs = tree.xpath(
            f'//div[{_class_has("toctree-wrapper")}]//li[{_class_has("toctree-l1")}]/a/@href'
        )
    else:
        hrefs = [contents.rpartition("/")[2]] + [
            href for href in tree.xpath("//a/@href") if href.startswith("/docs/handbook/2/")
        ]
    folder = contents.rpartition("/")[0] + "/"
    pages: list[str] = []
    for href in hrefs:
        path = urljoin("/" + contents, href.partition("#")[0]).lstrip("/")
        if path.startswith(folder) and path.endswith(".html") and path not in pages:
            pages.append(path)
    return pages


def _whole(http: httpx.Client, site: Site, manual: Manual, tick: Tick, progress: Progress | None) -> str:
    """Every chapter of a book, one after another, as mdBook's print.html gives them."""
    pages = chapters(_get_text(http, site.base + manual.chapters, tick), site.kind, manual.chapters)
    if not pages:
        raise BookNotAvailable(f"no chapters in {site.base + manual.chapters}")
    parts = []
    for number, page in enumerate(pages):
        if progress:
            progress(number, len(pages))  # also lets the reader cancel
        tick()
        title, content = html_text(net.get_document(site.base + page, None, http).data, site.kind)
        parts.append(_with_title(title, content).rstrip("\n"))
    if progress:
        progress(len(pages), len(pages))
    return "\n\n\n".join(parts)
