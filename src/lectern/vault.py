"""The Obsidian vault as a whole: its notes, tags, tasks, links and backlinks.

Folders Obsidian hides are skipped: hidden ones (``.obsidian``, ``.trash``),
the attachment folder and the "Excluded files" of ``.obsidian/app.json``. Notes
are read once and kept while their modification time stays the same, so that
scanning a vault again costs little more than listing it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote

TASK = re.compile(r"^\s*[-*+]\s+\[(.)\]\s+(.*)$")
DUE = re.compile(r"(?:📅|🗓️?)\s*(\d{4}-\d{2}-\d{2})|\[due::\s*(\d{4}-\d{2}-\d{2})\s*\]|(?<![\w\[])due:\s*(\d{4}-\d{2}-\d{2})")
_TASK_FIELDS = re.compile(r"\s*(?:🔁[^📅🗓⏳🛫✅➕#\n]*|(?:📅|🗓️?|⏳|🛫|✅|➕)\s*\S+|\[\w+::[^\]]*\]|(?<![\w\[])due:\s*\S+)")
TODO = re.compile(r"\b(TODO|FIXME)\b[:\s]*(.*)")
TAG = re.compile(r"(?<![\w&/#`\]])#([\w\-/]*[^\W\d_][\w\-/]*)")
WIKI = re.compile(r"(!?)\[\[([^\]\|#\^\n]*)(?:([#\^][^\]\|\n]*))?(?:\|([^\]\n]*))?\]\]")
MDLINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+\.md)(?:#[^)]*)?\)")
_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.S | re.M)
_INLINE_CODE = re.compile(r"`[^`\n]*`")


@dataclass(frozen=True)
class Task:
    path: Path
    line: int  # 1-based
    text: str
    due: date | None
    done: bool
    kind: str = "task"  # "task" (- [ ]) or "todo" (a TODO in the text)
    scheduled: date | None = None  # ⏳, else 🛫 (start)
    recurring: bool = False  # 🔁


@dataclass(frozen=True)
class Link:
    target: str  # as written, without heading or block
    anchor: str  # "#Heading" or "#^block", or ""
    label: str
    line: int


@dataclass
class Note:
    path: Path
    mtime: float
    created: float
    tags: set[str] = field(default_factory=set)
    tasks: list[Task] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)


# -- settings ---------------------------------------------------------------


def _app_settings(vault: Path) -> dict:
    try:
        data = json.loads((vault / ".obsidian" / "app.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def ignored(vault: Path) -> tuple[list[str], list[re.Pattern]]:
    """Folders (relative, POSIX) and patterns that Obsidian leaves out."""
    settings = _app_settings(vault)
    folders: list[str] = []
    attachments = str(settings.get("attachmentFolderPath") or "").strip()
    if attachments and attachments not in ("/", ".", "./") and not attachments.startswith("./"):
        folders.append(attachments.strip("/"))
    patterns: list[re.Pattern] = []
    for entry in settings.get("userIgnoreFilters") or []:
        if not isinstance(entry, str) or not entry.strip():
            continue
        if len(entry) > 2 and entry.startswith("/") and entry.endswith("/"):
            try:
                patterns.append(re.compile(entry[1:-1]))
            except re.error:
                pass
        else:
            folders.append(entry.strip("/"))
    return folders, patterns


def notes(vault: Path) -> list[Path]:
    """Every Markdown note Obsidian shows, in no particular order."""
    folders, patterns = ignored(vault)
    found: list[Path] = []
    stack = [vault]
    while stack:
        directory = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            path = Path(entry.path)
            relative = path.relative_to(vault).as_posix()
            if any(relative == folder or relative.startswith(folder + "/") for folder in folders):
                continue
            if any(pattern.search(relative) for pattern in patterns):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.name.endswith(".md") and entry.is_file():
                    found.append(path)
            except OSError:
                continue
    return found


# -- reading notes ----------------------------------------------------------


def _without_code(content: str) -> str:
    """The content with code blanked out, line numbers kept."""
    content = _FENCE.sub(lambda match: "\n" * match.group(0).count("\n"), content)
    return _INLINE_CODE.sub(lambda match: " " * len(match.group(0)), content)


def frontmatter_tags(content: str) -> set[str]:
    if not content.startswith("---\n"):
        return set()
    matter = content[4:].partition("\n---")[0]
    found: set[str] = set()
    match = re.search(r"^tags?:[ \t]*(.*)$", matter, re.M)
    if not match:
        return found
    inline = match.group(1).strip()
    if inline:
        found |= {word.strip(" \"'#") for word in inline.strip("[]").split(",")}
    else:
        for line in matter[match.end() :].split("\n")[1:]:
            item = re.match(r"^\s*-\s+(.+)$", line)
            if not item:
                break
            found.add(item.group(1).strip(" \"'#"))
    return {tag for tag in found if tag}


SCHEDULED = re.compile(r"⏳\s*(\d{4}-\d{2}-\d{2})|\[scheduled::\s*(\d{4}-\d{2}-\d{2})\s*\]|🛫\s*(\d{4}-\d{2}-\d{2})")


def _dated(pattern: re.Pattern, text: str) -> date | None:
    match = pattern.search(text)
    if not match:
        return None
    try:
        return date.fromisoformat(next(group for group in match.groups() if group))
    except ValueError:
        return None


def due_date(text: str) -> date | None:
    """The due date of a task in the syntax of Obsidian Tasks or Dataview."""
    match = DUE.search(text)
    if not match:
        return None
    try:
        return date.fromisoformat(next(group for group in match.groups() if group))
    except ValueError:
        return None


def parse(path: Path, content: str, mtime: float = 0.0, created: float = 0.0) -> Note:
    note = Note(path, mtime, created or mtime, frontmatter_tags(content))
    body = _without_code(content)
    if content.startswith("---\n"):  # front matter: no tags, tasks or links there
        end = content.find("\n---", 3)
        if end > 0:
            body = "\n" * content.count("\n", 0, end + 4) + body[end + 4 :]
    for number, line in enumerate(body.split("\n"), 1):
        if "#" in line:
            note.tags |= {match.group(1) for match in TAG.finditer(line)}
        task = TASK.match(line)
        if task:
            mark, rest = task.groups()
            day = due_date(rest)
            text = " ".join(_TASK_FIELDS.sub(" ", rest).split())
            note.tasks.append(Task(path, number, text, day, mark.lower() in ("x", "-"), "task", _dated(SCHEDULED, rest), "🔁" in rest))
        else:
            todo = TODO.search(line)
            if todo and "%%" not in line:
                text = " ".join(_TASK_FIELDS.sub(" ", line).strip(" -*>").split())
                note.tasks.append(Task(path, number, text, due_date(line), False, "todo"))
        if "[[" in line:
            for match in WIKI.finditer(line):
                target, anchor, label = match.group(2).strip(), (match.group(3) or "").strip(), (match.group(4) or "").strip()
                if target or anchor:
                    note.links.append(Link(target, anchor, label, number))
        if "](" in line:
            for match in MDLINK.finditer(line):
                target = unquote(match.group(1))
                if "://" not in target:
                    note.links.append(Link(target, "", "", number))
    return note


_cache: dict[Path, Note] = {}


def _created(stat: os.stat_result) -> float:
    return getattr(stat, "st_birthtime", 0.0) or stat.st_mtime


def scan(vault: Path) -> list[Note]:
    """Every note of the vault, read anew only when it changed."""
    found = []
    for path in notes(vault):
        try:
            stat = path.stat()
        except OSError:
            continue
        cached = _cache.get(path)
        if cached is None or cached.mtime != stat.st_mtime:
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            cached = _cache[path] = parse(path, content, stat.st_mtime, _created(stat))
        found.append(cached)
    return found


# -- what the calendar and pickers need -------------------------------------


def changed_on(scanned: list[Note]) -> dict[date, list[tuple[str, Note]]]:
    """The notes by the day they were made ("created") and last changed ("modified")."""
    days: dict[date, list[tuple[str, Note]]] = {}
    for note in scanned:
        modified = datetime.fromtimestamp(note.mtime).date()
        created = datetime.fromtimestamp(note.created).date()
        days.setdefault(modified, []).append(("modified" if created != modified else "created", note))
        if created != modified:
            days.setdefault(created, []).append(("created", note))
    return days


def tasks(scanned: list[Note], done: bool = False) -> list[Task]:
    return [task for note in scanned for task in note.tasks if done or not task.done]


def tags(scanned: list[Note]) -> dict[str, list[Path]]:
    """Each tag with the notes that have it; nested tags count for their parents too."""
    found: dict[str, list[Path]] = {}
    for note in scanned:
        names = set()
        for tag in note.tags:
            parts = tag.split("/")
            names |= {"/".join(parts[: index + 1]) for index in range(len(parts))}
        for name in names:
            found.setdefault(name, []).append(note.path)
    return dict(sorted(found.items(), key=lambda pair: pair[0].lower()))


def resolve(vault: Path, target: str, source: Path | None = None, scanned: list[Note] | None = None) -> Path | None:
    """The note a wiki link points to, the way Obsidian finds it."""
    target = target.strip()
    if not target:
        return source
    name = target if target.lower().endswith(".md") else f"{target}.md"
    if source is not None:
        near = (source.parent / name).resolve()
        if near.is_file() and near.is_relative_to(vault.resolve()):
            return near
    exact = vault / name
    if exact.is_file():
        return exact
    candidates = [note.path for note in scanned] if scanned is not None else notes(vault)
    wanted = Path(name).as_posix().lower()
    matches = []
    for path in candidates:
        relative = path.relative_to(vault).as_posix().lower()
        if relative == wanted or relative.endswith("/" + wanted):
            matches.append(path)
    if not matches:
        return None
    return min(matches, key=lambda path: (len(path.relative_to(vault).parts), path.as_posix()))


def backlinks(vault: Path, target: Path, scanned: list[Note]) -> list[tuple[Note, Link]]:
    """The links in other notes that lead to ``target``."""
    found = []
    stems = {target.stem.lower(), target.relative_to(vault).with_suffix("").as_posix().lower()} if target.is_relative_to(vault) else {target.stem.lower()}
    for note in scanned:
        if note.path == target:
            continue
        for link in note.links:
            name = link.target.removesuffix(".md").lower()
            if Path(name).name != target.stem.lower() and name not in stems:
                continue
            if resolve(vault, link.target, note.path, scanned) == target:
                found.append((note, link))
    return found


def grep(paths_: list[Path], words: str, tick=lambda: None, limit: int = 2000, root: Path | None = None) -> list[tuple[Path, int, str]]:
    """Lines that hold every word (smartcase), or the phrase in quotes.

    With ``root`` (the vault) ripgrep searches, if it is installed.
    """
    words = words.strip()
    if len(words) > 2 and words[0] == words[-1] == '"':
        needles = [words[1:-1]]
    else:
        needles = words.split()
    if not needles:
        return []
    sensitive = any(character.isupper() for character in words)
    if not sensitive:
        needles = [needle.lower() for needle in needles]
    if root is not None and shutil.which("rg"):
        try:
            return _ripgrep(root, set(paths_), needles, sensitive, limit)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass  # Python's way, below
    found = []
    for path in paths_:
        tick()
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        haystack = content if sensitive else content.lower()
        if not all(needle in haystack for needle in needles):
            continue
        for number, line in enumerate(content.split("\n"), 1):
            probe = line if sensitive else line.lower()
            if all(needle in probe for needle in needles):
                found.append((path, number, line.strip()))
                if len(found) >= limit:
                    return found
    return found


def _ripgrep(root: Path, allowed: set[Path], needles: list[str], sensitive: bool, limit: int) -> list[tuple[Path, int, str]]:
    command = ["rg", "--json", "--fixed-strings", "--no-ignore", "--glob", "*.md", "--max-count", "200"]
    if not sensitive:
        command.append("--ignore-case")
    done = subprocess.run(
        [*command, "-e", max(needles, key=len), "--", str(root)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
    )
    if done.returncode not in (0, 1):
        raise ValueError(done.stderr)
    found = []
    for row in done.stdout.splitlines():
        event = json.loads(row)
        if event.get("type") != "match":
            continue
        data = event["data"]
        path = Path(data["path"].get("text", ""))
        line = data["lines"].get("text", "").rstrip("\n")
        probe = line if sensitive else line.lower()
        if path in allowed and all(needle in probe for needle in needles):
            found.append((path, data["line_number"], line.strip()))
            if len(found) >= limit:
                break
    found.sort(key=lambda hit: (str(hit[0]), hit[1]))
    return found


def link_on_line(links: list[Link], line: int) -> Link | None:
    return next((link for link in links if link.line == line), None)


def wiki_link(vault: Path | None, path: Path, label: str = "", anchor: str = "") -> str:
    """``[[folder/note#anchor|label]]``, or the label alone outside the vault."""
    if vault is None or not path.is_relative_to(vault):
        return label or path.stem
    name = path.relative_to(vault).with_suffix("").as_posix()
    label = label.replace("|", "-").replace("]", ")")
    return f"[[{name}{anchor}{'|' + label if label else ''}]]"


def anchor_line(content: str, anchor: str) -> int | None:
    """The line (1-based) of ``#Heading`` or ``#^block`` in a note."""
    if not anchor:
        return None
    lines = content.split("\n")
    if anchor.startswith("#^") or anchor.startswith("^"):
        block = anchor.lstrip("#").lstrip("^")
        pattern = re.compile(rf"(?:^|\s)\^{re.escape(block)}\s*$")
    else:
        heading = anchor.lstrip("#").split("#")[-1].strip().lower()
        pattern = re.compile(rf"^#{{1,6}}\s+{re.escape(heading)}\s*#*\s*$", re.I)
    return next((number for number, line in enumerate(lines, 1) if pattern.search(line.strip())), None)


def toggle_task(path: Path, line: int) -> bool | None:
    """Tick or untick the task on a line, changing nothing else; its new state, or None."""
    from lectern import net

    with open(path, encoding="utf-8", newline="") as handle:  # read just before writing
        content = handle.read()
    rows = content.split("\n")
    if not 0 < line <= len(rows):
        return None
    match = re.match(r"^(\s*[-*+]\s+\[)(.)(\].*)$", rows[line - 1], re.S)
    if not match:
        return None
    done = match.group(2) == " "
    rows[line - 1] = match.group(1) + ("x" if done else " ") + match.group(3)
    net.write_atomic(path, "\n".join(rows).encode("utf-8"))
    return done
