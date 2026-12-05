"""The code playground: scratch projects that run, or render, on every save.

A project is a folder, by default in the Obsidian vault (``<vault>/Playground``)
so that it syncs, else in the data directory. What is in the folder says what
it is: ``Cargo.toml`` a Rust program, ``main.ts`` TypeScript, ``main.js``
JavaScript, ``main.py`` Python, ``doc.typ`` Typst, ``doc.md`` Markdown,
``diagram.mmd`` Mermaid.

This module is free of Textual: it knows the kinds of projects, their
templates, the commands that run them, the tools they need, where the output
points into the sources (``path:line:column``) and what a run produced to look
at (SVG printed or written, ``out.png``, Typst pages). The screen is in
``playgroundscreen.py``, the processes in ``runner.py``.

"Try this" (``snippet``) takes the program text nearest the top of a page of
the reader, for ``PlaygroundActions.try_in_playground``.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

from lectern import paths

FOLDER = "Playground"
RENDER = ".render"  # what the app makes from a project: Typst pages, SVG printed
OUTPUTS = ("out.svg", "out.png", "out.html")
LIMIT = 1_000_000  # characters of output kept from a run
_SKIP_DIRS = {"target", RENDER, ".git", "node_modules", "__pycache__"}


@dataclass(frozen=True)
class Kind:
    id: str
    label: str
    entry: str  # the file the editor opens, relative to the folder
    language: str  # for code.py and pygments
    tool: str  # the program that is needed; "" for none
    install: str  # how to get it
    timeout: float = 10.0


KINDS: dict[str, Kind] = {
    kind.id: kind
    for kind in (
        Kind("typescript", "TypeScript", "main.ts", "typescript", "node", "Node.js 22.6 or newer: brew install node (or nodejs.org)"),
        Kind("javascript", "JavaScript", "main.js", "javascript", "node", "Node.js: brew install node (or nodejs.org)"),
        Kind("rust", "Rust", "src/main.rs", "rust", "cargo", "Rust: curl https://sh.rustup.rs -sSf | sh (or brew install rust)", 120.0),
        Kind("python", "Python", "main.py", "python", "python3", "Python 3: brew install python"),
        Kind("markdown", "Markdown", "doc.md", "markdown", "", ""),
        Kind("typst", "Typst", "doc.typ", "typst", "typst", "Typst: brew install typst (or cargo install typst-cli)", 30.0),
        Kind("mermaid", "Mermaid", "diagram.mmd", "mermaid", "mmdc", "Mermaid's CLI: npm install -g @mermaid-js/mermaid-cli", 30.0),
    )
}
# What says which kind a folder is, in this order.
_MARKERS = [
    ("Cargo.toml", "rust"), ("main.ts", "typescript"), ("main.js", "javascript"), ("main.py", "python"),
    ("doc.typ", "typst"), ("doc.md", "markdown"), ("diagram.mmd", "mermaid"),
]
_SUFFIXES = {
    ".ts": "typescript", ".mts": "typescript", ".js": "javascript", ".mjs": "javascript", ".rs": "rust", ".py": "python",
    ".typ": "typst", ".md": "markdown", ".mmd": "mermaid",
}


@dataclass(frozen=True)
class Project:
    folder: Path
    kind: Kind

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def entry(self) -> Path:
        return self.folder / self.kind.entry


# -- where projects live --------------------------------------------------------


def root(vault: Path | None, setting: str = "") -> Path:
    """The folder of all projects, made if need be.

    In the vault it is beside the notebook rather than in it, so that projects
    are not taken for rabbit holes.
    """
    if setting:
        path = Path(setting).expanduser()
        if not path.is_absolute() and vault is not None:
            path = vault / path
    elif vault is not None and vault.is_dir():
        path = vault / FOLDER
    else:
        path = paths.data_dir() / "playground"
    path.mkdir(parents=True, exist_ok=True)
    return path


def kind_of(folder: Path) -> Kind | None:
    for marker, kind in _MARKERS:
        if (folder / marker).is_file():
            return KINDS[kind]
    return None


def project(folder: Path) -> Project | None:
    kind = kind_of(folder)
    return Project(folder, kind) if kind else None


def projects(base: Path) -> list[Project]:
    """Every project, the most recently changed first."""
    found = [p for folder in base.iterdir() if folder.is_dir() and not folder.name.startswith(".") and (p := project(folder))]
    return sorted(found, key=lambda p: stamp(p.folder), reverse=True)


def sources(folder: Path) -> list[Path]:
    """The files of a project that are watched for changes."""
    out = []
    for path in folder.rglob("*"):
        parts = path.relative_to(folder).parts
        if any(part in _SKIP_DIRS or part.startswith(".") for part in parts[:-1]) or parts[-1].startswith("."):
            continue
        if path.is_file() and path.name not in OUTPUTS and path.suffix not in (".lock",):
            out.append(path)
    return out


def stamp(folder: Path) -> float:
    """When a source of the project last changed."""
    try:
        return max((path.stat().st_mtime for path in sources(folder)), default=folder.stat().st_mtime)
    except OSError:
        return 0.0


def slug(name: str) -> str:
    """A folder name that is also a fine package name for Cargo."""
    word = re.sub(r"[^A-Za-z0-9_-]+", "-", name.strip()).strip("-_").lower()
    if not word or not word[0].isalpha():
        word = "p-" + word if word else "scratch"
    return word[:60]


def free_name(base: Path, name: str) -> str:
    """``name``, or ``name-2`` and so on if that is taken."""
    word, number = slug(name), 2
    candidate = word
    while (base / candidate).exists():
        candidate, number = f"{word}-{number}", number + 1
    return candidate


# -- templates -------------------------------------------------------------------

_TS_HELLO = """\
// Saved files run at once: the output is on the right.
type Greeting = { who: string; times: number };

const greet = ({ who, times }: Greeting): string[] =>
  Array.from({ length: times }, (_, i) => `${i + 1}. Hello, ${who}!`);

for (const line of greet({ who: "TypeScript", times: 3 })) console.log(line);
"""

_TS_SVG = r"""// Print an SVG and the playground draws it. PLAYGROUND_THEME is "dark" or "light".
const data: Record<string, number> = { Mon: 3, Tue: 7, Wed: 5, Thu: 9, Fri: 4, Sat: 6, Sun: 8 };

const dark = process.env.PLAYGROUND_THEME !== "light";
// One series, one hue; text in text inks, grid recessive (checked for both surfaces).
const ink = dark
  ? { surface: "#191919", bar: "#338ced", text: "#e8e8e8", muted: "#a3a3a3", grid: "#383838" }
  : { surface: "#ffffff", bar: "#257de0", text: "#1f1f1f", muted: "#6b6b6b", grid: "#e5e5e5" };

const width = 480, height = 260, left = 36, right = 12, top = 40, bottom = 28;
const entries = Object.entries(data);
const max = Math.ceil(Math.max(...entries.map(([, v]) => v)) / 2) * 2;
const plotH = height - top - bottom;
const step = (width - left - right) / entries.length;
const y = (v: number) => top + plotH - (plotH * v) / max;

const grid = Array.from({ length: max / 2 + 1 }, (_, i) => i * 2).map((v) =>
  `<line x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}" stroke="${ink.grid}" stroke-width="1"/>` +
  `<text x="${left - 6}" y="${y(v) + 4}" font-size="11" text-anchor="end" fill="${ink.muted}">${v}</text>`);

// Bars with 4px rounded tops, square at the baseline, 2px gaps between them.
const bars = entries.map(([label, value], i) => {
  const x = left + i * step + 1, w = step - 2, h = (plotH * value) / max, r = Math.min(4, h);
  const yt = y(value), base = y(0);
  const d = `M${x},${base} V${yt + r} Q${x},${yt} ${x + r},${yt} H${x + w - r} Q${x + w},${yt} ${x + w},${yt + r} V${base} Z`;
  return `<path d="${d}" fill="${ink.bar}"><title>${label}: ${value}</title></path>` +
    `<text x="${x + w / 2}" y="${height - 10}" font-size="11" text-anchor="middle" fill="${ink.muted}">${label}</text>`;
});
const best = entries.reduce((a, b) => (b[1] > a[1] ? b : a));
const bi = entries.indexOf(best);

console.log(`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" font-family="sans-serif">
  <rect width="100%" height="100%" fill="${ink.surface}"/>
  <text x="${left}" y="22" font-size="14" font-weight="600" fill="${ink.text}">Commits per day</text>
  ${grid.join("\n  ")}
  ${bars.join("\n  ")}
  <text x="${left + bi * step + step / 2}" y="${y(best[1]) - 6}" font-size="11" text-anchor="middle" fill="${ink.text}">${best[1]}</text>
</svg>`);
console.log(`busiest: ${best[0]} (${best[1]})`);
"""

_JS_HELLO = """\
// Saved files run at once: the output is on the right.
const squares = [1, 2, 3, 4, 5].map((n) => n * n);
console.log("squares:", squares);
"""

_RUST_HELLO = """\
// Saved files run at once (cargo run); errors are listed on the right,
// and enter on one moves the editor to it.
fn main() {
    let words = ["Hello", "from", "Rust"];
    println!("{}!", words.join(" "));
    let total: u32 = (1..=10).sum();
    println!("1 + 2 + ... + 10 = {total}");
}
"""

_RUST_SVG = """\
// Hello, and a picture: a program that writes out.svg is drawn on the right.
use std::fmt::Write;

fn main() {
    println!("Hello from Rust! Drawing a spiral...");
    let (w, h) = (320.0, 320.0);
    let mut path = String::new();
    for i in 0..720 {
        let t = i as f64 * 0.05;
        let r = 4.0 * t;
        let (x, y) = (w / 2.0 + r * t.cos(), h / 2.0 + r * t.sin());
        write!(path, "{}{x:.1},{y:.1} ", if i == 0 { "M" } else { "L" }).unwrap();
    }
    let svg = format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">
<rect width="100%" height="100%" fill="white"/>
<path d="{path}" fill="none" stroke="#c0392b" stroke-width="2"/>
</svg>"##
    );
    std::fs::write("out.svg", svg).expect("could not write out.svg");
    println!("wrote out.svg");
}
"""

_PY_HELLO = """\
# Saved files run at once: the output is on the right.
from collections import Counter

text = "the quick brown fox jumps over the lazy dog the end"
for word, count in Counter(text.split()).most_common(3):
    print(f"{word:>6} {count}")
"""

_MARKDOWN_MATH = """\
# Notes with formulas

Markdown is shown formatted on the right whenever it is saved. Inline
formulas such as $e^{i\\pi} + 1 = 0$ become text, displayed ones pictures:

$$
\\int_{-\\infty}^{\\infty} e^{-x^2}\\,dx = \\sqrt{\\pi}
$$

- lists, **bold**, *italic* and `code`
- and fenced code:

```ts
const area = (r: number) => Math.PI * r ** 2;
```

$$\\sum_{n=1}^{\\infty} \\frac{1}{n^2} = \\frac{\\pi^2}{6}$$
"""

_TYPST = """\
#set page(width: 12cm, height: auto, margin: 1cm)
#set text(size: 12pt)

= Typst in the playground

Saved, compiled, drawn. The Gaussian integral:

$ integral_(-oo)^oo e^(-x^2) dif x = sqrt(pi) $

#table(columns: 3, [*n*], [*n²*], [*n³*], ..range(1, 5).map(n => ([#n], [#(n * n)], [#(n * n * n)])).flatten())
"""

_MERMAID = """\
flowchart LR
  save[Save in Neovim] --> run[Run or render]
  run --> ok{Errors?}
  ok -- no --> picture[Picture or text]
  ok -- yes --> jump[enter jumps to the line]
"""


@dataclass(frozen=True)
class Template:
    id: str
    label: str
    kind: str
    files: dict[str, str] = field(default_factory=dict)


TEMPLATES: dict[str, Template] = {
    template.id: template
    for template in (
        Template("ts", "TypeScript: hello", "typescript", {"main.ts": _TS_HELLO}),
        Template("ts-svg", "TypeScript: SVG chart", "typescript", {"main.ts": _TS_SVG}),
        Template("rust", "Rust: hello", "rust", {"src/main.rs": _RUST_HELLO}),
        Template("rust-svg", "Rust: hello + SVG", "rust", {"src/main.rs": _RUST_SVG}),
        Template("python", "Python: hello", "python", {"main.py": _PY_HELLO}),
        Template("js", "JavaScript: hello", "javascript", {"main.js": _JS_HELLO}),
        Template("markdown", "Markdown with math", "markdown", {"doc.md": _MARKDOWN_MATH}),
        Template("typst", "Typst document", "typst", {"doc.typ": _TYPST}),
        Template("mermaid", "Mermaid diagram", "mermaid", {"diagram.mmd": _MERMAID}),
    )
}


def _cargo_toml(name: str) -> str:
    return f'[package]\nname = "{slug(name).replace("-", "_")}"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n'


def create(base: Path, name: str, template: Template | str, content: str | None = None) -> Project:
    """A new project from a template, in a folder of its own.

    ``content`` replaces the template's entry file, for code tried from a page.
    """
    template = TEMPLATES[template] if isinstance(template, str) else template
    kind = KINDS[template.kind]
    folder = base / free_name(base, name)
    files = dict(template.files)
    if content is not None:
        files[kind.entry] = content if content.endswith("\n") else content + "\n"
    if kind.id == "rust":
        files.setdefault("Cargo.toml", _cargo_toml(folder.name))
        files.setdefault(".gitignore", "/target\n")
    for relative, text in files.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return Project(folder, kind)


def default_name(template: Template | str) -> str:
    template = TEMPLATES[template] if isinstance(template, str) else template
    return f"{template.id}-{date.today().isoformat()}"


# -- tools and commands ------------------------------------------------------------


@lru_cache(maxsize=8)
def _version(tool: str) -> tuple[int, ...]:
    try:
        done = subprocess.run(
            [tool, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", done.stdout)
    return tuple(int(part) for part in match.groups() if part) if match else ()


def missing(kind: Kind) -> str | None:
    """What to install before a project of this kind can run; None if all is there."""
    if not kind.tool:
        return None
    if kind.id == "python":
        return None  # this very Python will do
    if not shutil.which(kind.tool):
        return f"{kind.tool} was not found. Install {kind.install}"
    if kind.id == "typescript":
        version = _version("node")
        if version and version < (22, 6):
            return f"Node {'.'.join(map(str, version))} cannot run TypeScript. Install {kind.install}"
    return None


def command(project: Project) -> list[str] | None:
    """The command that runs or renders a project; None for Markdown, drawn in the app."""
    kind, entry = project.kind, project.kind.entry
    if kind.id == "typescript":
        version = _version("node")
        flags = ["--experimental-strip-types", "--no-warnings"] if version and version < (23, 6) else []
        return ["node", *flags, entry]
    if kind.id == "javascript":
        return ["node", entry]
    if kind.id == "rust":
        return ["cargo", "run", "--quiet", "--message-format=json-diagnostic-rendered-ansi", "--color=always"]
    if kind.id == "python":
        return [shutil.which("python3") or sys.executable, "-u", entry]
    if kind.id == "typst":
        return ["typst", "compile", "--format", "png", "--ppi", "144", "--diagnostic-format", "short", entry, f"{RENDER}/page-{{0p}}.png"]
    if kind.id == "mermaid":
        return ["mmdc", "--quiet", "-i", entry, "-o", f"{RENDER}/diagram.svg", "-b", "white"]
    return None


def environment(project: Project, dark: bool = True) -> dict[str, str]:
    """The environment of a run: colours on, and Cargo's build outside the vault.

    ``PLAYGROUND_THEME`` is ``dark`` or ``light``, the app's, for programs that draw.
    """
    env = {name: value for name, value in os.environ.items() if name not in ("NVIM", "TERM_PROGRAM")}
    env |= {"FORCE_COLOR": "1", "CLICOLOR_FORCE": "1", "PYTHONUNBUFFERED": "1", "TERM": "xterm-256color"}
    env["PLAYGROUND_THEME"] = "dark" if dark else "light"
    env.pop("NO_COLOR", None)
    if project.kind.id == "rust":
        key = hashlib.sha256(str(project.folder.resolve()).encode()).hexdigest()[:12]
        env["CARGO_TARGET_DIR"] = str(paths.data_dir() / "playground-target" / f"{project.name}-{key}")
    return env


# -- reading the output -------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_PYTHON_FRAME = re.compile(r'File "([^"]+)", line (\d+)')
_PLACE = re.compile(
    r"(?:file://)?(?P<path>(?:[A-Za-z]:)?[^\s:()\"'<>│┌─]*?[\w-]+\.(?:ts|mts|cts|js|mjs|cjs|rs|py|typ|md|mmd|toml))"
    r":(?P<line>\d+)(?::(?P<column>\d+))?"
)


@dataclass(frozen=True)
class Location:
    path: Path
    line: int
    column: int = 0

    def __str__(self) -> str:
        return f"{self.path.name}:{self.line}" + (f":{self.column}" if self.column else "")


def plain(text: str) -> str:
    """Without colours and other terminal sequences."""
    return _ANSI.sub("", text)


def location(line: str, folder: Path) -> Location | None:
    """Where in the project a line of output points, if it does.

    Knows ``path:line:column`` (Cargo, Node, Typst, tsc) and Python's
    tracebacks; places outside the project (the standard library, Node's
    internals, Cargo's registry) are left out.
    """
    line = plain(line)
    candidates: list[tuple[str, int, int]] = [(m.group(1), int(m.group(2)), 0) for m in _PYTHON_FRAME.finditer(line)]
    candidates += [(m["path"], int(m["line"]), int(m["column"] or 0)) for m in _PLACE.finditer(line)]
    base = folder.resolve()
    for name, number, column in candidates:
        path = Path(name)
        path = (path if path.is_absolute() else base / path).resolve()
        if number > 0 and path.is_file() and path.is_relative_to(base):
            return Location(path, number, column)
    return None


_TSC = re.compile(r"^(?P<path>[^\s(]+\.(?:ts|mts|cts|tsx))\((?P<line>\d+),(?P<column>\d+)\): (?P<level>error|warning)")


def tsc_location(line: str, folder: Path) -> Location | None:
    """``main.ts(3,7): error TS2322: …``, as tsc writes without --pretty."""
    match = _TSC.match(plain(line))
    if not match:
        return None
    path = (folder / match["path"]).resolve()
    return Location(path, int(match["line"]), int(match["column"])) if path.is_file() else None


@dataclass(frozen=True)
class Diagnostic:
    level: str  # "error" or "warning"
    text: str  # with colours, maybe several lines
    where: Location | None


def cargo_message(line: str, folder: Path) -> Diagnostic | str | None:
    """A line of ``cargo --message-format=json-diagnostic-rendered-ansi``.

    A compiler message gives a Diagnostic; other JSON messages of Cargo
    (artifacts, the build finished) None; anything else is the program's own
    output, returned as it is.
    """
    if not line.startswith('{"reason":'):
        return line
    import json

    try:
        message = json.loads(line)
    except ValueError:
        return line
    if message.get("reason") != "compiler-message":
        return None
    diagnostic = message.get("message") or {}
    level = diagnostic.get("level", "")
    if level not in ("error", "warning"):
        return None
    rendered = (diagnostic.get("rendered") or diagnostic.get("message") or "").rstrip("\n")
    if level == "error" and plain(rendered).startswith("error: aborting due to"):
        return None
    where = None
    spans = [span for span in diagnostic.get("spans") or [] if span.get("is_primary")]
    for span in spans:
        path = (folder / span.get("file_name", "")).resolve()
        if path.is_file() and path.is_relative_to(folder.resolve()):
            where = Location(path, int(span.get("line_start", 1)), int(span.get("column_start", 0)))
            break
    if level == "warning" and plain(rendered).startswith("warning:") and " warning" in plain(rendered).split("\n")[0] and not spans:
        return None  # "warning: `x` (bin) generated 2 warnings"
    return Diagnostic(level, rendered, where)


def summary(ok: bool, seconds: float, errors: int, warnings: int, verb: str = "ran", note: str = "") -> str:
    """One line, like bacon's: ``✓ ran 0.8 s · 0 errors · 2 warnings``."""
    mark = "✓" if ok and not errors else "✗"
    plural = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"
    line = f"{mark} {verb} {seconds:.1f} s · {plural(errors, 'error')} · {plural(warnings, 'warning')}"
    return f"{line} · {note}" if note else line


def tsc_noise(line: str) -> bool:
    """Complaints about Node's own names (process, require) without @types/node."""
    return bool(re.search(r"error TS(2580|2591|2584|2307)\b", line))


def tsc_command(project: Project) -> list[str] | None:
    """Type checking of a TypeScript project, if tsc is installed (Node only strips types)."""
    if project.kind.id != "typescript" or not shutil.which("tsc"):
        return None
    return [
        "tsc", "--noEmit", "--pretty", "false", "--strict", "--target", "es2022", "--module", "nodenext",
        "--allowImportingTsExtensions", "--skipLibCheck", project.kind.entry,
    ]


def is_error(line: str) -> bool:
    words = plain(line).lower()
    return bool(re.search(r"\berror\b|exception|panicked|traceback|^\s*\w*error:", words))


# -- what a run made to look at ------------------------------------------------------

_SVG = re.compile(r"(?:<\?xml[^>]*\?>\s*)?(?:<!DOCTYPE svg[^>]*>\s*)?<svg\b.*?</svg>", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class Render:
    kind: str  # "svg", "png" or "html"
    path: Path


def split_svg(output: str) -> tuple[str, list[str]]:
    """The output without the SVG documents printed in it, and those documents."""
    found = [match.group(0) for match in _SVG.finditer(plain(output))]
    if not found:
        return output, []
    return _SVG.sub("", plain(output)), found


def renders(project: Project, output: str, since: float) -> tuple[str, list[Render]]:
    """The text to show of a run's output, and the pictures and pages it made.

    SVG printed is saved in ``.render/``; ``out.svg``, ``out.png`` and
    ``out.html`` count if written since ``since``; Typst pages and Mermaid
    diagrams are found in ``.render/``.
    """
    text, printed = split_svg(output)
    shown: list[Render] = []
    folder = project.folder
    render = folder / RENDER
    for old in render.glob("stdout-*.svg") if render.is_dir() else []:
        old.unlink(missing_ok=True)
    if printed:
        render.mkdir(exist_ok=True)
        for number, svg in enumerate(printed, 1):
            path = render / f"stdout-{number}.svg"
            path.write_text(svg, encoding="utf-8")
            shown.append(Render("svg", path))
    for name in OUTPUTS:
        path = folder / name
        try:
            fresh = path.stat().st_mtime >= since - 1
        except OSError:
            continue
        if fresh:
            shown.append(Render(path.suffix[1:], path))
    if project.kind.id in ("typst", "mermaid") and render.is_dir():
        pattern = "page-*.png" if project.kind.id == "typst" else "diagram.svg"
        for path in sorted(render.glob(pattern)):
            if path.stat().st_mtime >= since - 1:
                shown.append(Render(path.suffix[1:], path))
    return text, shown


def clear_renders(project: Project) -> None:
    """Forget Typst pages of an earlier compile, so that removed pages go too."""
    render = project.folder / RENDER
    render.mkdir(exist_ok=True)  # Typst and mmdc do not make it
    if render.is_dir():
        for path in render.glob("page-*.png"):
            path.unlink(missing_ok=True)


# -- Markdown --------------------------------------------------------------------

_DISPLAY_MATH = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
_INLINE_MATH = re.compile(r"(?<![\\$\w])\$(?=\S)([^$\n]+?)(?<=\S)\$(?![\w$])")
_FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.DOTALL | re.MULTILINE)


def markdown(source: str) -> tuple[list[str], dict[int, str]]:
    """A Markdown document as paragraphs, and the LaTeX of the displayed formulas.

    ``$…$`` and ``$$…$$`` are kept from Markdown, which would eat their
    backslashes, and handed to mathtext as ``\\(…\\)`` and ``\\[…\\]``.
    """
    from lectern import documents, mathtext

    kept: list[str] = []

    def keep(text: str) -> str:
        kept.append(text)
        return f"LECTERNMATH{len(kept) - 1}X"

    fences: list[str] = []

    def hide_fence(match: re.Match) -> str:
        fences.append(match.group(0))
        return f"\x00{len(fences) - 1}\x00"

    source = _FENCE.sub(hide_fence, source)
    source = _DISPLAY_MATH.sub(lambda m: "\n\n" + keep("\\[" + " ".join(m.group(1).split()) + "\\]") + "\n\n", source)
    source = _INLINE_MATH.sub(lambda m: keep("\\(" + m.group(1) + "\\)"), source)
    source = re.sub("\x00(\\d+)\x00", lambda m: fences[int(m.group(1))], source)
    text = documents.markdown(source)
    text = re.sub(r"LECTERNMATH(\d+)X", lambda m: kept[int(m.group(1))], text)
    paragraphs = [para for para in re.split(r"\n{2,}", text) if para.strip()]
    return mathtext.split(paragraphs)


# -- "try this" ------------------------------------------------------------------

_HINTS = {
    "typescript": "typescript", "ts": "typescript", "tsx": "typescript", "javascript": "javascript", "js": "javascript",
    "rust": "rust", "rs": "rust", "python": "python", "py": "python", "typst": "typst", "markdown": "markdown",
}
_TEMPLATE_OF = {"typescript": "ts", "javascript": "js", "rust": "rust", "python": "python", "typst": "typst", "markdown": "markdown"}


def _is_code(para: str) -> bool:
    lines = [line for line in para.split("\n") if line.strip()]
    return bool(lines) and all(line.startswith("  ") for line in lines)


def snippet(paras: list[str], top: int) -> str | None:
    """The program text nearest the top of a page: the first block of code at
    or after paragraph ``top``, else the last one before it.

    Code is indented on every line in the reader's text (see htmltext); blocks
    split by blank lines are joined again.
    """
    blocks: list[tuple[int, str]] = []
    start = None
    for number, para in enumerate([*paras, ""]):
        if _is_code(para):
            start = number if start is None else start
            continue
        if start is not None and not para.strip() and number < len(paras):
            continue
        if start is not None:
            blocks.append((start, "\n\n".join(p for p in paras[start:number] if p.strip())))
            start = None
    if not blocks:
        return None
    after = [block for block in blocks if block[0] >= top]
    _, chosen = after[0] if after else blocks[-1]
    return textwrap.dedent(chosen).strip("\n") + "\n"


def guess_language(content: str, hint: str = "") -> str:
    """The kind of project for a piece of code: from a hint, such as the
    page's language or site, else from the code itself."""
    hint = hint.lower().strip()
    for word in re.findall(r"[a-z]+", hint):
        if word in _HINTS:
            return _HINTS[word]
    if re.search(r"\bfn\s+\w+\s*[(<]|\blet\s+mut\b|println!|\bimpl\b|::new\(|\buse\s+std::", content):
        return "rust"
    if re.search(r"^\s*(def|class)\s+\w+.*:\s*$|^\s*(import|from)\s+\w+|\bprint\(|\bself\b", content, re.MULTILINE) and not re.search(r"[{};]\s*$", content, re.MULTILINE):
        return "python"
    if re.search(r":\s*(string|number|boolean|any|unknown|void)\b|\binterface\s+\w+|\btype\s+\w+\s*=|<\w+>\(|\bas\s+const\b", content):
        return "typescript"
    if re.search(r"\b(const|let|var|function)\b|=>|console\.", content):
        return "javascript"
    return "typescript"


def prepare(content: str, language: str) -> str:
    """Make a snippet something that runs: Rust without ``fn main`` gets one."""
    content = re.sub(r"^\s*(\$|>>>|\.\.\.) ?", "", content, flags=re.MULTILINE) if re.match(r"\s*(>>>|\$ )", content) else content
    if language == "rust" and not re.search(r"\bfn\s+main\s*\(", content):
        items = re.search(r"^\s*(pub\s+)?(fn|struct|enum|trait|impl|use|mod|const|static|type)\b", content, re.MULTILINE)
        if items:
            content = content.rstrip() + "\n\nfn main() {\n}\n"
        else:
            content = "fn main() {\n" + textwrap.indent(content.rstrip(), "    ") + "\n}\n"
    return content


def template_for(language: str) -> str:
    return _TEMPLATE_OF.get(language, "ts")
