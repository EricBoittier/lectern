"""Chats with Claude Code or OpenCode over the whole window, kept like the notebook's notes.

A chat belongs to a rabbit hole and is a note there (see ``chats``); choosing
it again resumes its session. The lectern MCP server is attached for the
session only, told what is being read. The screen is installed in the app
while the program runs, as the notebook's editor is: ``alt+h`` (or
``ctrl+w h``) goes back to the text, ``action_chat`` returns. Leaving the
screen and the program's end bring the note's transcript up to date.

For the app: ``back`` (action ``chat``), ``pick`` (``chat_pick``), ``ask``
(``ask_claude``, ``ask_opencode``) and ``quote`` (``quote_to_chat``).
"""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Header, Static

from lectern import assistants, chats, notebook
from lectern.terminal import TerminalPane

SCREEN = "chat"


# -- what is being read ----------------------------------------------------------


def reading_of(app) -> assistants.Reading:
    """What the app shows: the text being read and the notebook note, if any."""
    vault = getattr(getattr(app, "notes", None), "vault", None)
    notebook_note = getattr(app, "notebook_path", None)
    fields: dict = {
        "vault": str(vault) if vault else "",
        "notebook_note": _shown(notebook_note, vault) if notebook_note and Path(notebook_note).exists() else "",
    }
    here = None
    reading_here = getattr(app, "_reading_here", None)
    if callable(reading_here):
        try:
            here = reading_here()
        except Exception:  # noqa: BLE001 - context is a nicety
            here = None
    if here:
        book, paragraph = here
        try:
            note = app.notes.find(book)
        except Exception:  # noqa: BLE001
            note = None
        try:
            total = len(app.screen.view.paras)
        except Exception:  # noqa: BLE001
            total = None
        try:
            url = book.url
        except Exception:  # noqa: BLE001
            url = ""
        fields |= {
            "text_id": book.id, "title": book.short_title, "authors": book.authors, "source": book.source, "url": url,
            "paragraph": paragraph + 1, "paragraphs_total": total, "text_note": _shown(note, vault) if note else "",
        }
    return assistants.Reading(**fields)


def _shown(path, vault) -> str:
    path = Path(path)
    if vault and path.is_relative_to(Path(vault)):
        return path.relative_to(Path(vault)).as_posix()
    return str(path)


# -- the screen -----------------------------------------------------------------------


class ChatScreen(Screen):
    """A chat in a terminal over the whole window."""

    DEFAULT_CSS = """
    ChatScreen TerminalPane { border-left: none; }
    ChatScreen #chat-hint { height: 1; color: $text-muted; padding: 0 1; }
    """

    def __init__(self, chat: chats.Chat, session: assistants.Session) -> None:
        super().__init__()
        self.chat = chat
        self.session = session
        self.title = title_of(chat)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield TerminalPane(id="chat-terminal")
        yield Static(
            "alt+h or ctrl+w h: back to the text (the chat keeps running) · the transcript is kept in the rabbit hole's note",
            id="chat-hint", markup=False,
        )

    @property
    def terminal(self) -> TerminalPane:
        return self.query_one(TerminalPane)

    def on_mount(self) -> None:
        try:
            self.terminal.run(self.session.command)
        except OSError as exc:
            self.app.notify(f"Could not start {assistants.NAMES[self.chat.tool]}: {exc}", severity="error", timeout=8)
            self.call_after_refresh(close, self.app)
            return
        self.terminal.focus()

    def on_screen_resume(self) -> None:
        self.terminal.focus()

    @on(TerminalPane.FocusTextRequested)
    def _leave(self) -> None:
        save_transcript(self.app, self)
        leave = getattr(self.app, "leave_tab", None)  # to the tab shown before (see workspace)
        leave(self) if leave else self.app.pop_screen()

    @on(TerminalPane.Exited)
    def _ended(self) -> None:
        save_transcript(self.app, self)
        close(self.app)


def title_of(chat: chats.Chat) -> str:
    return f"{assistants.NAMES[chat.tool]} · {chat.hole.name} › {chat.title}"


def installed(app) -> ChatScreen | None:
    try:
        screen = app.get_screen(SCREEN)
    except KeyError:
        return None
    return screen if isinstance(screen, ChatScreen) else None


def save_transcript(app, screen: ChatScreen) -> None:
    """Rewrite the chat note's transcript from the session, in a thread."""

    def work() -> None:
        try:
            screen.chat = chats.refresh(screen.chat)
        except (OSError, ValueError) as exc:
            app.call_from_thread(app.notify, f"Could not save the chat: {exc}", severity="warning")

    app.run_worker(work, thread=True, group="chat-transcript", exclusive=True)


def close(app) -> None:
    """End the chat's screen and remove the session's files."""
    screen = installed(app)
    if screen is None:
        return
    if app.screen is screen:
        app.pop_screen()
    if screen not in app.screen_stack:
        app.uninstall_screen(SCREEN)
    screen.session.cleanup()


def start(app, chat: chats.Chat, resume: bool) -> None:
    """Show a chat: its running session, or the program started (or resumed) for it."""
    screen = installed(app)
    if screen is not None and screen.terminal.running and screen.chat.path == chat.path:
        if app.screen is not screen:
            app.push_screen(SCREEN)
        return
    if screen is not None:
        if screen.terminal.running:
            save_transcript(app, screen)
            screen.terminal.stop()
        close(app)
    try:
        session = assistants.prepare(chat.tool, reading_of(app), chat.directory, session=chat.session, resume=resume)
    except (OSError, ValueError) as exc:
        app.notify(str(exc), severity="error", timeout=8)
        return
    app.install_screen(ChatScreen(chat, session), SCREEN)
    app.push_screen(SCREEN)


def open_chat(app, path: Path) -> None:
    """Resume the chat of a note."""
    try:
        chat = chats.load(path)
    except (OSError, ValueError) as exc:
        app.notify(f"Not a chat: {exc}", severity="error", timeout=8)
        return
    if not chat.directory.is_dir():
        chat = chats.Chat(chat.path, chat.title, chat.tool, chat.session, chat.hole, chat.started)
    if chat.tool == assistants.CLAUDE:
        resume = bool(chat.session) and chats.claude_file(chat.session) is not None
    else:
        resume = bool(chat.session)
    start(app, chat, resume)


def new_chat(app, hole: Path, title: str, tool: str) -> None:
    try:
        chat = chats.create(hole, title, tool, app.notes.vault)
    except (OSError, ValueError) as exc:
        app.notify(f"Could not make the chat: {exc}", severity="error", timeout=8)
        return
    start(app, chat, resume=False)


# -- the app's actions --------------------------------------------------------------


def back(app) -> None:
    """Back to the running chat, else choose one."""
    screen = installed(app)
    if screen is not None and screen.terminal.running:
        if app.screen is not screen:
            app.push_screen(SCREEN)
        return
    pick(app)


def ask(app, tool: str) -> None:
    """Back to a running chat with this program, else choose a chat, new ones with it."""
    screen = installed(app)
    if screen is not None and screen.terminal.running and screen.chat.tool == tool:
        back(app)
    else:
        pick(app, tool=tool)


def _folder(app) -> Path | None:
    finder = getattr(app, "_notebook_folder", None)
    if callable(finder):
        return finder()
    return notebook.directory(app.notes)


def pick(app, initial: str = "", tool: str | None = None) -> None:
    """Rabbit holes with their chats; a new name starts a rabbit hole."""
    from lectern.picker import Item, PickerScreen, fuzzy

    folder = _folder(app)
    if folder is None:
        return
    holes = notebook.holes(folder)
    items = []
    for hole in holes:
        inside = chats.chats_in(hole)
        items.append(Item(Text.assemble(("▸ ", "bold"), (hole.name, "bold"), (f"  {len(inside)} chats", "dim")), hole.name, ("hole", hole)))
        items += [Item(Text.assemble((f"  {hole.name} › ", "dim"), path.stem), f"{hole.name} {path.stem}", path) for path in inside]

    def find(prompt: str, tick) -> list:
        found = fuzzy(items)(prompt, tick)
        name = prompt.strip()
        if name and not any(hole.name.lower() == name.lower() for hole in holes):
            found.append(Item(Text.assemble(("+ new rabbit hole: ", "bold"), name), name, ("new-hole", name)))
        return found

    def chosen(value) -> None:
        if value is None:
            return
        if isinstance(value, Path):
            open_chat(app, value)
        elif value[0] == "hole":
            pick_in_hole(app, value[1], tool=tool)
        elif value[0] == "new-hole":
            try:
                hole = notebook.create_hole(folder, value[1], app.notes.vault)
            except OSError as exc:
                app.notify(f"Could not make the rabbit hole: {exc}", severity="error", timeout=8)
                return
            pick_in_hole(app, hole, tool=tool)

    app.push_screen(
        PickerScreen("Chats · rabbit holes", find, _preview, initial=initial, hint="a rabbit hole or a chat; a new name starts a rabbit hole"),
        chosen,
    )


def pick_in_hole(app, hole: Path, initial: str = "", tool: str | None = None) -> None:
    """The chats of a rabbit hole, or a title for a new one."""
    from lectern.picker import Item, PickerScreen, fuzzy

    inside = chats.chats_in(hole)
    items = [Item(Text.assemble(path.stem, (f"  {_tool_of(path)}", "dim")), path.stem, path) for path in inside]
    tools = [tool] if tool else [_default_tool(app), *(name for name in assistants.NAMES if name != _default_tool(app))]

    def find(prompt: str, tick) -> list:
        found = fuzzy(items)(prompt, tick)
        title = prompt.strip()
        if title:
            for name in tools:
                found.append(Item(Text.assemble((f"+ new {assistants.NAMES[name]} chat: ", "bold"), title), title, ("new-chat", name, title)))
        return found

    def chosen(value) -> None:
        if value is None:
            return
        if isinstance(value, Path):
            open_chat(app, value)
        elif value[0] == "new-chat":
            new_chat(app, hole, value[2], value[1])

    app.push_screen(
        PickerScreen(f"Chats · {hole.name}", find, _preview, initial=initial, hint="a chat to resume, or a title for a new one"),
        chosen,
    )


def _default_tool(app) -> str:
    try:
        chosen = app.catalog.get_meta("chat_tool", assistants.CLAUDE)
    except Exception:  # noqa: BLE001
        chosen = assistants.CLAUDE
    return chosen if chosen in assistants.NAMES else assistants.CLAUDE


def _tool_of(path: Path) -> str:
    try:
        return assistants.NAMES[chats.load(path).tool]
    except (OSError, ValueError, KeyError):
        return ""


def _preview(value) -> Text:
    if isinstance(value, tuple):
        kind = value[0]
        if kind == "hole":
            inside = chats.chats_in(value[1])
            return Text("\n".join([value[1].name, "", *(path.stem for path in inside)] if inside else [value[1].name, "", "(no chats yet)"]))
        if kind == "new-hole":
            return Text(f"Start the rabbit hole “{value[1]}”", style="dim")
        return Text(f"A new {assistants.NAMES[value[1]]} chat “{value[2]}”", style="dim")
    try:
        return Text(value.read_text(encoding="utf-8")[-20_000:])
    except OSError as exc:
        return Text(str(exc))


# -- quoting into the chat -------------------------------------------------------------


def target(app) -> str:
    """Where a quote would go, for an indicator: "→ chat: <title>", or ""."""
    screen = installed(app)
    return f"→ chat: {screen.chat.title}" if screen is not None and screen.terminal.running else ""


def quote(app, book, item) -> bool:
    """Paste a highlighted passage, its citation and a link into the running chat's prompt (not sent)."""
    screen = installed(app)
    if screen is None or not screen.terminal.running:
        app.notify("No chat is running: start one with the chat picker, then quote again")
        return False
    key = _cite_key(app, book)
    link = ""
    try:
        note = app.notes.find(book)
        if note is not None:
            from lectern import vault as vaults

            link = vaults.wiki_link(app.notes.vault, note, f"{book.short_title} ¶{item.paragraph + 1}", f"#^gt-{item.id}")
    except Exception:  # noqa: BLE001 - the link is a nicety
        link = ""
    words = chats.quote_text(item.quote or item.note, book.short_title, item.paragraph, key, link, book.id)
    screen.terminal.on_paste(events.Paste(words))
    app.notify(f"Quoted into “{screen.chat.title}”; press enter there to send")
    return True


def _cite_key(app, book) -> str:
    """The key the notebook's bibliography uses or would use, without writing it."""
    from lectern import citation

    try:
        bib = _folder(app) / notebook.BIB
        content = bib.read_text(encoding="utf-8") if bib.is_file() else ""
        for match in notebook._ENTRY.finditer(content):
            if int(match.group(1)) == book.id:
                return match.group(2)
        return citation.bibtex_key(citation.from_book(book), set(notebook._KEY.findall(content)))
    except Exception:  # noqa: BLE001
        return ""

