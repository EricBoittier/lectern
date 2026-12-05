"""Chats with Claude Code or OpenCode, kept like the notebook's notes.

Each chat belongs to a rabbit hole and is a Markdown note in its ``Chats``
folder (``<hole>/Chats/<title>.md``), so the rabbit hole's index lists it
and Obsidian shows it. The note's frontmatter names the program and its
session, which is how the chat is resumed; between two markers it holds the
transcript, rewritten from the program's own records (read-only):

- Claude Code: ``~/.claude/projects/<folder>/<session id>.jsonl``
  (``CLAUDE_CONFIG_DIR`` moves it);
- OpenCode: ``opencode session export <id>``; a new session's id is found in
  its database by folder and starting time, as OpenCode makes it up itself.

Everything outside the markers is the user's and is never changed.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from lectern import assistants, net, notebook
from lectern.notes import file_name

FOLDER = "Chats"
BEGIN = "%% lectern:chat-begin (the transcript, rewritten from the session; write outside the markers) %%"
END = "%% lectern:chat-end %%"
_REGION = re.compile(r"^%% lectern:chat-begin\b[^\n]*%%[ \t]*\n.*?^%% lectern:chat-end %%[ \t]*$", re.S | re.M)
_FIELD = re.compile(r"^(\w[\w-]*): (.*)$", re.M)
SPEAKERS = {"user": "You", assistants.CLAUDE: "Claude", assistants.OPENCODE: "OpenCode"}
MAX_TURN = 20_000  # characters of one turn in the note
_SKIP_USER = ("<command-", "<local-command", "<system-reminder", "Caveat: ", "<bash-", "[Request interrupted")


@dataclass(frozen=True)
class Chat:
    path: Path
    title: str
    tool: str
    session: str  # empty until OpenCode's id is known
    directory: Path  # where the program runs, and so where its session is kept
    started: float  # seconds since the epoch, to find OpenCode's new session

    @property
    def hole(self) -> Path:
        return self.path.parent.parent


# -- the notes ------------------------------------------------------------------


def chats_folder(hole: Path) -> Path:
    return hole / FOLDER


def is_chat(path: Path) -> bool:
    return path.parent.name == FOLDER and path.suffix == ".md"


def chats_in(hole: Path) -> list[Path]:
    """The chats of a rabbit hole, the most recently changed first."""
    folder = chats_folder(hole)
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.md"), key=lambda path: path.stat().st_mtime, reverse=True)


def _frontmatter(content: str) -> dict[str, str]:
    if not content.startswith("---\n"):
        return {}
    head = content[4:].partition("\n---")[0]
    found = {}
    for name, value in _FIELD.findall(head):
        try:
            found[name] = json.loads(value)
        except ValueError:
            found[name] = value.strip()
    return {name: str(value) for name, value in found.items()}


def load(path: Path) -> Chat:
    fields = _frontmatter(path.read_text(encoding="utf-8"))
    tool = fields.get("tool", assistants.CLAUDE)
    if tool not in assistants.NAMES:
        raise ValueError(f"{path.name}: not a chat (tool {tool!r})")
    directory = Path(fields.get("directory") or path.parent.parent)
    try:
        started = float(fields.get("started") or 0)
    except ValueError:
        started = 0.0
    return Chat(path, fields.get("title") or path.stem, tool, fields.get("session", ""), directory, started)


def new_file(title: str, tool: str, session: str, hole: Path, directory: Path, started: float) -> str:
    fields = {
        "title": title, "tool": tool, "session": session, "created": date.today().isoformat(),
        "started": round(started, 3), "directory": str(directory), "rabbit-hole": f"[[{hole.name}]]",
    }
    matter = "\n".join(f"{name}: {json.dumps(value, ensure_ascii=False)}" for name, value in fields.items())
    return f"---\n{matter}\ntags: [chat]\n---\n\n# {title}\n\n## Transcript\n\n{BEGIN}\n{END}\n"


def create(hole: Path, title: str, tool: str, vault: Path | None = None, now: float | None = None) -> Chat:
    """A new chat in a rabbit hole; Claude Code's session id is chosen now."""
    if tool not in assistants.NAMES:
        raise ValueError(f"unknown assistant {tool!r}")
    title = title.strip() or "Chat"
    folder = chats_folder(hole)
    folder.mkdir(parents=True, exist_ok=True)
    name = file_name(title)
    path = folder / f"{name}.md"
    number = 2
    while path.exists():
        path = folder / f"{name} ({number}).md"
        number += 1
    session = str(uuid.uuid4()) if tool == assistants.CLAUDE else ""
    started = datetime.now().timestamp() if now is None else now
    net.write_atomic(path, new_file(title, tool, session, hole, hole, started).encode("utf-8"))
    notebook.refresh_index(hole, vault)
    return Chat(path, title, tool, session, hole, started)


def set_session(chat: Chat, session: str) -> Chat:
    """Record a session id found later (OpenCode's), touching only that field."""
    with open(chat.path, encoding="utf-8", newline="") as handle:
        content = handle.read()
    head, separator, rest = content.partition("\n---")
    line = f"session: {json.dumps(session)}"
    head = re.sub(r"^session: .*$", lambda match: line, head, count=1, flags=re.M) if re.search(r"^session: ", head, re.M) else f"{head}\n{line}"
    net.write_atomic(chat.path, (head + separator + rest).encode("utf-8"))
    return Chat(chat.path, chat.title, chat.tool, session, chat.directory, chat.started)


def update(content: str, transcript: str) -> str:
    """``content`` with the transcript replaced, or added at the end."""
    region = f"{BEGIN}\n{transcript.strip()}\n{END}" if transcript.strip() else f"{BEGIN}\n{END}"
    if _REGION.search(content):
        return _REGION.sub(lambda match: region, content, count=1)
    return f"{content.rstrip()}\n\n## Transcript\n\n{region}\n"


def write_transcript(chat: Chat, transcript: str) -> bool:
    """Bring the note's transcript up to date; whether it changed."""
    with open(chat.path, encoding="utf-8", newline="") as handle:
        old = handle.read()
    new = update(old.replace("\r\n", "\n"), transcript)
    if "\r\n" in old:
        new = new.replace("\n", "\r\n")
    if new == old:
        return False
    net.write_atomic(chat.path, new.encode("utf-8"))
    return True


# -- transcripts -------------------------------------------------------------------


def _safe(text: str) -> str:
    """Text that cannot end the transcript's region early."""
    text = text.replace("%% lectern:", "%% lectern -").strip()
    return text if len(text) <= MAX_TURN else text[:MAX_TURN].rstrip() + "\n\n[…]"


def _tool_line(name: str, arguments) -> str:
    if name.startswith("mcp__") and name.count("__") >= 2:
        _, server, rest = name.split("__", 2)
        name = f"{server} {rest}"
    detail = ""
    if isinstance(arguments, dict):
        for key in ("query", "command", "file_path", "path", "pattern", "url", "location", "note", "id", "key", "description", "prompt"):
            if key in arguments and arguments[key] not in (None, ""):
                detail = str(arguments[key])
                break
        else:
            detail = next((str(value) for value in arguments.values() if isinstance(value, (str, int)) and value != ""), "")
    detail = " ".join(detail.split())
    if len(detail) > 100:
        detail = detail[:99] + "…"
    return f"- *{name}*" + (f" `{detail.replace('`', '')}`" if detail else "")


def _turns_markdown(turns: list[tuple[str, str, list[str]]], tool: str) -> str:
    """(speaker, text, tool lines) as Markdown; a speaker's turns in a row run together."""
    out: list[str] = []
    last = None
    for speaker, words, tools in turns:
        if not words.strip() and not tools:
            continue
        if speaker != last:
            out.append(f"### {SPEAKERS['user'] if speaker == 'user' else SPEAKERS[tool]}")
            last = speaker
        if words.strip():
            out.append(_safe(words))
        if tools:
            out.append("\n".join(tools))
    return "\n\n".join(out)


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def claude_file(session: str, home: Path | None = None) -> Path | None:
    """Where Claude Code keeps a session, in whichever project folder."""
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", session or ""):
        return None
    found = sorted((home or claude_home()).glob(f"projects/*/{session}.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)
    return found[0] if found else None


def claude_transcript(path: Path) -> str:
    """A Claude Code session (JSONL) as Markdown: what was said, each tool use in a line."""
    turns: list[tuple[str, str, list[str]]] = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for row in handle:
            try:
                entry = json.loads(row)
            except ValueError:
                continue
            if entry.get("type") not in ("user", "assistant") or entry.get("isSidechain") or entry.get("isMeta"):
                continue
            message = entry.get("message") or {}
            content = message.get("content")
            if entry["type"] == "user":
                if isinstance(content, list):
                    content = "\n\n".join(block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text")
                if isinstance(content, str) and content.strip() and not content.lstrip().startswith(_SKIP_USER):
                    turns.append(("user", content, []))
                continue
            words, tools = [], []
            for block in content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    words.append(block.get("text", ""))
                elif block.get("type") == "tool_use":
                    tools.append(_tool_line(str(block.get("name", "tool")), block.get("input")))
            turns.append(("assistant", "\n\n".join(words), tools))
    return _turns_markdown(turns, assistants.CLAUDE)


def opencode_transcript(export: dict) -> str:
    """An OpenCode session as ``opencode session export`` gives it, as Markdown."""
    turns: list[tuple[str, str, list[str]]] = []
    for message in export.get("messages") or []:
        kind = message.get("type") or (message.get("info") or {}).get("role")
        if kind == "user":
            words = message.get("text") or "\n\n".join(
                part.get("text", "") for part in message.get("content") or message.get("parts") or [] if part.get("type") == "text"
            )
            turns.append(("user", str(words), []))
        elif kind == "assistant":
            words, tools = [], []
            for part in message.get("content") or message.get("parts") or []:
                if part.get("type") == "text":
                    words.append(part.get("text", ""))
                elif part.get("type") == "tool":
                    tools.append(_tool_line(str(part.get("name") or part.get("tool") or "tool"), (part.get("state") or {}).get("input")))
            turns.append(("assistant", "\n\n".join(words), tools))
    return _turns_markdown(turns, assistants.OPENCODE)


def opencode_database() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "opencode" / "opencode.db"


def opencode_session_for(directory: Path, since: float, database: Path | None = None) -> str:
    """The id of the first OpenCode session started in ``directory`` after ``since``."""
    database = database or opencode_database()
    if not database.is_file():
        return ""
    places = {str(directory), str(directory.resolve())}
    marks = ",".join("?" * len(places))
    try:
        with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)) as conn:
            row = conn.execute(
                f"SELECT id FROM session WHERE directory IN ({marks}) AND parent_id IS NULL AND time_created >= ?"
                " ORDER BY time_created LIMIT 1",
                (*places, int((since - 5) * 1000)),
            ).fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row else ""


def opencode_export(session: str, program: str | None = None, timeout: float = 60) -> dict:
    """``opencode session export`` with a private server (the shared one is left alone)."""
    program = program or assistants.find_program(assistants.OPENCODE)
    if not program or not re.fullmatch(r"[\w-]+", session):
        return {}
    done = subprocess.run(
        [program, "session", "export", session, "--standalone"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False,
    )
    if done.returncode != 0:
        return {}
    try:
        found = json.loads(done.stdout)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def refresh(chat: Chat) -> Chat:
    """Bring the chat's note up to date with its session. Blocking (OpenCode runs a program)."""
    if chat.tool == assistants.OPENCODE:
        if not chat.session:
            found = opencode_session_for(chat.directory, chat.started)
            if not found:
                return chat
            chat = set_session(chat, found)
        transcript = opencode_transcript(opencode_export(chat.session))
    else:
        path = claude_file(chat.session)
        if path is None:
            return chat
        transcript = claude_transcript(path)
    if transcript:
        write_transcript(chat, transcript)
    return chat


# -- quoting into a chat -------------------------------------------------------------


def quote_text(quote: str, title: str, paragraph: int, key: str = "", link: str = "", text_id: int | None = None) -> str:
    """A passage to paste into a chat's prompt: the quote, where from, how to read on."""
    lines = [f"> {line}".rstrip() for line in quote.strip().split("\n")]
    source = f"— {title}, ¶{paragraph + 1}" + (f" [@{key}]" if key else "")
    lines.append(f"> {source}")
    if link:
        lines.append(f"(note: {link})")
    if text_id is not None:
        lines.append(f"(lectern text id {text_id}, paragraph {paragraph + 1})")
    return "\n".join(lines) + "\n"
