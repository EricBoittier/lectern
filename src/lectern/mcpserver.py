"""``lectern mcp``: the desk as an MCP server over stdio, for Claude Code and OpenCode.

The tools are those of ``mcptools.Desk``. Only the protocol goes to stdout;
anything else the server has to say goes to stderr. Writing notes and
opening email drafts are offered only with ``--allow-writes``; no tool can
send email.
"""

from __future__ import annotations

import functools
import logging
import sys
from typing import Annotated, Literal

from pydantic import Field

from lectern import mcptools

NAME = "lectern"
INSTRUCTIONS = """\
Lectern is the user's reading desk: texts they saved (books, papers, web pages, docs), their highlights,
per-text note files, a notebook of topic notes grouped in rabbit holes, an Obsidian vault with daily notes
and tasks, a calendar of what was read and written, programming docs, and read-only mail.

Texts have integer ids (search_texts, grep_texts, list_highlights give them); paragraphs are numbered from 1,
as ¶ in the user's notes. Notes are named by their path in the vault (as returned) or by title.
Call current_context first when the user says "this", "what I'm reading" or "my note".
Email can only be drafted for the user to send (draft_email); it is never sent."""

READ = {"read_only_hint": True, "open_world_hint": False}
READ_ONLINE = {"read_only_hint": True, "open_world_hint": True}


def _annotations(values: dict):
    from mcp_types import ToolAnnotations

    return ToolAnnotations(**values)


def _guarded(function):
    """Failures as messages the model can act on, not as crashes."""
    from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ToolError:
            raise
        except mcptools.DeskError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - the model should hear what went wrong
            from lectern import net

            try:
                message = net.describe(exc)
            except Exception:  # noqa: BLE001
                message = str(exc)
            raise ToolError(f"{type(exc).__name__}: {message or exc}") from exc

    return wrapper


Limit = Annotated[int, Field(ge=1, le=mcptools.MAX_LIMIT, description="How many items at most")]
Offset = Annotated[int, Field(ge=0, description="How many items to skip (for the next page: next_offset)")]
TextId = Annotated[int, Field(description="The id of a text, from search_texts, grep_texts or list_highlights")]
Day = Annotated[str | None, Field(description="YYYY-MM-DD, or today / yesterday / tomorrow; default today")]


def build(desk: mcptools.Desk | None = None, writes: bool = False):
    """The MCP server, its tools bound to ``desk``."""
    from mcp.server.mcpserver import MCPServer

    desk = desk or mcptools.Desk(writes=writes)
    server = MCPServer(NAME, instructions=INSTRUCTIONS, log_level="WARNING")

    def tool(annotations: dict = READ):
        def register(function):
            server.tool(annotations=_annotations(annotations))(_guarded(function))
            return function

        return register

    # -- texts ---------------------------------------------------------------

    @tool()
    def current_context() -> dict:
        """What the user is doing in lectern right now: the text being read (id, title, paragraph at the top
        of the page) and the notebook note last opened. Only known when the session was started from the app."""
        return desk.current_context()

    @tool(READ_ONLINE)
    def search_texts(
        query: Annotated[str, Field(description="Words; lectern's search syntax works: \"a phrase\", -not, author:, title:, date:1850..1900")],
        sources: Annotated[list[str] | None, Field(description=(
            "Where else to search. Default: saved texts and the Library index (the user's own PDFs, EPUBs, "
            "Zotero, Calibre, vault). Add 'gutenberg' for the local Gutenberg catalogue; online sources only "
            "when the user asks: wikipedia, wikisource, wikibooks, archive, arxiv, epmc, hn, github, hf, feeds, docs, mail"
        ))] = None,
        limit: Limit = 20,
        offset: Offset = 0,
    ) -> dict:
        """Find texts by title, author or subject: the user's saved texts and Library first, other sources on request.
        Returns ids for read_text. To search inside texts use grep_texts."""
        return desk.search_texts(query, sources, limit, offset)

    @tool(READ_ONLINE)
    def read_text(
        id: TextId,
        start_paragraph: Annotated[int, Field(ge=1, description="First paragraph, numbered from 1")] = 1,
        count: Annotated[int, Field(ge=1, le=mcptools.MAX_PARAGRAPHS, description="How many paragraphs")] = 20,
        fetch: Annotated[bool, Field(description="Download the text if it is not saved yet (network)")] = False,
    ) -> dict:
        """Read a stretch of a text, paragraphs numbered from 1 (¶ in the notes). Answers stay under ~40,000
        characters; continue from next_start. paragraphs_total tells the length."""
        return desk.read_text(id, start_paragraph, count, fetch)

    @tool({"read_only_hint": False, "destructive_hint": False, "idempotent_hint": True, "open_world_hint": True})
    def open_location(
        location: Annotated[str, Field(description="A URL, DOI, arXiv number (2401.01234), Gutenberg or Wikipedia link")],
    ) -> dict:
        """Fetch a text from the web and save it in lectern, as the app's ctrl+o does. Returns its id for read_text."""
        return desk.open_location(location)

    @tool()
    def grep_texts(
        query: Annotated[str, Field(description="Words that must all be in the paragraph, or \"an exact phrase\"; case counts only with capitals")],
        limit: Limit = 50,
        offset: Offset = 0,
    ) -> dict:
        """Search inside every saved text; returns text ids, paragraph numbers and the matching line."""
        return desk.grep_texts(query, limit, offset)

    # -- highlights and notes ---------------------------------------------------

    @tool()
    def list_highlights(
        id: Annotated[int | None, Field(description="Only this text's; default all, newest first")] = None,
        query: Annotated[str, Field(description="Only those whose quote, note or title has this")] = "",
        limit: Limit = 50,
        offset: Offset = 0,
    ) -> dict:
        """The user's highlights and their notes on them, with text id and paragraph."""
        return desk.list_highlights(id, query, limit, offset)

    @tool()
    def list_notes(
        kind: Annotated[Literal["all", "texts", "notebook", "holes", "vault"], Field(description=(
            "texts: the note file of each text; notebook: topic notes; holes: rabbit holes with their notes; "
            "vault: every note of the Obsidian vault; all: texts and notebook"
        ))] = "all",
        query: Annotated[str, Field(description="Only notes whose path or title has this")] = "",
        limit: Limit = 50,
        offset: Offset = 0,
    ) -> dict:
        """List notes, most recently changed first."""
        return desk.list_notes(kind, query, limit, offset)

    @tool()
    def read_note(
        note: Annotated[str, Field(description="A path as listed (relative to the vault) or a note's title")] = "",
        text_id: Annotated[int | None, Field(description="Instead of note: the note file of this text")] = None,
        start_line: Annotated[int, Field(ge=1)] = 1,
        max_lines: Annotated[int, Field(ge=1, le=mcptools.MAX_LINES)] = 400,
    ) -> dict:
        """Read a note of the vault, the notebook or a text's note file (Markdown), a stretch of lines at a time."""
        return desk.read_note(note, text_id, start_line, max_lines)

    # -- the vault --------------------------------------------------------------

    @tool()
    def vault_search(
        query: Annotated[str, Field(description="Words that must all be on the line, or \"an exact phrase\"")],
        limit: Limit = 50,
    ) -> dict:
        """Search the Obsidian vault: notes whose path has the words, and lines that have them."""
        return desk.vault_search(query, limit)

    @tool()
    def backlinks(note: Annotated[str, Field(description="A note's path or title")], limit: Limit = 100) -> dict:
        """The notes that link to a note, with the line of each link."""
        return desk.backlinks(note, limit)

    @tool()
    def tags(
        tag: Annotated[str, Field(description="A tag: list its notes. Empty: every tag with its count")] = "",
        limit: Limit = 100,
    ) -> dict:
        """Tags of the vault, or the notes that carry one."""
        return desk.tags(tag, limit)

    # -- the calendar ---------------------------------------------------------------

    @tool()
    def calendar(start: Day = None, end: Day = None) -> dict:
        """What happened on each day from start to end (at most 62 days): texts read, highlights made,
        notebook notes written, vault notes made or changed, tasks due, and the daily note's path."""
        return desk.calendar(start, end)

    @tool()
    def tasks(
        start: Day = None,
        end: Day = None,
        include_undated: Annotated[bool, Field(description="Also open tasks and TODOs without a date")] = False,
        include_done: bool = False,
        limit: Limit = 100,
    ) -> dict:
        """Tasks of the vault (Obsidian Tasks 📅/⏳, Dataview due::) due or scheduled from start to end, by date."""
        return desk.tasks(start, end, include_undated, include_done, limit)

    @tool()
    def daily_note(
        day: Day = None,
        start_line: Annotated[int, Field(ge=1)] = 1,
        max_lines: Annotated[int, Field(ge=1, le=mcptools.MAX_LINES)] = 400,
    ) -> dict:
        """Read the day's daily note (the one Obsidian opens), if there is one."""
        return desk.daily_note(day, start_line, max_lines)

    # -- citations -------------------------------------------------------------------

    @tool()
    def bibtex(ids: Annotated[list[int], Field(description="Text ids")]) -> dict:
        """BibTeX entries of texts, with the keys the notebook's references.bib uses for them."""
        return desk.bibtex(ids)

    @tool()
    def cite_key(id: TextId) -> dict:
        """The citation key of a text, as in [@key], and whether it is in the notebook's references.bib yet."""
        return desk.cite_key(id)

    # -- docs ------------------------------------------------------------------------------

    @tool(READ_ONLINE)
    def docs_search(
        query: Annotated[str, Field(description="A name or words: str.split, std::vector, Vec, Array.prototype.map")],
        lang: Annotated[str, Field(description="python, rust, c, cpp, js or ts; empty for all")] = "",
        limit: Limit = 20,
        offset: Offset = 0,
    ) -> dict:
        """Search the standard library docs and manuals of Python, Rust, C, C++, JavaScript and TypeScript."""
        return desk.docs_search(query, lang, limit, offset)

    @tool(READ_ONLINE)
    def docs_read(
        key: Annotated[str, Field(description="A key from docs_search, such as python:library/functions.html#zip")],
        start_paragraph: Annotated[int, Field(ge=1)] = 1,
        count: Annotated[int, Field(ge=1, le=mcptools.MAX_PARAGRAPHS)] = 40,
    ) -> dict:
        """Read a page of the docs."""
        return desk.docs_read(key, start_paragraph, count)

    # -- mail ----------------------------------------------------------------------------------

    @tool(READ_ONLINE)
    def mail_search(
        query: Annotated[str, Field(description="Words; author:, title:, date: work. Empty: the newest messages")] = "",
        folder: Annotated[str, Field(description="Only this folder or Gmail label; default the account's folders")] = "",
        limit: Limit = 20,
        offset: Offset = 0,
    ) -> dict:
        """Search the user's mail accounts set up in lectern (IMAP, read-only: nothing is marked read)."""
        return desk.mail_search(query, folder, limit, offset)

    @tool(READ_ONLINE)
    def mail_read(
        key: Annotated[str, Field(description="A message's key from mail_search (imap://…)")],
        start_paragraph: Annotated[int, Field(ge=1)] = 1,
        count: Annotated[int, Field(ge=1, le=mcptools.MAX_PARAGRAPHS)] = 60,
    ) -> dict:
        """Read a message as text, links numbered at the end (read-only: it stays unread)."""
        return desk.mail_read(key, start_paragraph, count)

    # -- writing ------------------------------------------------------------------------------

    if desk.writes:
        WRITE = {"read_only_hint": False, "destructive_hint": False, "idempotent_hint": False, "open_world_hint": False}

        @tool(WRITE)
        def add_to_notebook(
            note: Annotated[str, Field(description="The note's title (made if new) or its path in the notebook")],
            markdown: Annotated[str, Field(description="Markdown to add at the end of the note")],
            rabbit_hole: Annotated[str, Field(description="The rabbit hole (folder) for a new note; made if new")] = "",
        ) -> dict:
            """Add Markdown at the end of a notebook note; nothing already there is changed."""
            return desk.add_to_notebook(note, markdown, rabbit_hole)

        @tool(WRITE)
        def quick_note(
            text: Annotated[str, Field(description="The note")],
            inbox: Annotated[bool, Field(description="To the inbox note instead of today's daily note")] = False,
        ) -> dict:
            """Jot a timestamped line under ## Notes in today's daily note (or the inbox), as the app's space j does."""
            return desk.quick_note(text, inbox)

        @tool({**WRITE, "open_world_hint": True})
        def draft_email(
            subject: str,
            body: Annotated[str, Field(description="Plain text")],
            to: Annotated[str, Field(description="Address, if known")] = "",
        ) -> dict:
            """Open a new email for the user to check and send themselves (Mail.app or the mail program).
            It is a draft only: nothing is ever sent from here."""
            return desk.draft_email(subject, body, to)

    # -- resources ---------------------------------------------------------------------------

    @server.resource("lectern://text/{id}", name="text", mime_type="text/plain",
                     description="The first paragraphs of a saved text (read_text reads on)")
    def text_resource(id: str) -> str:
        found = desk.read_text(int(id), 1, mcptools.MAX_PARAGRAPHS)
        body = "\n\n".join(f"¶{para['n']} {para['text']}" for para in found["paragraphs"])
        return f"{found['title']}\n{found['authors']}\n\n{body}"

    @server.resource("lectern://context", name="context", mime_type="application/json",
                     description="What the user is reading in lectern")
    def context_resource() -> str:
        import json

        return json.dumps(desk.current_context(), ensure_ascii=False, indent=1)

    return server


def run(writes: bool = False) -> None:
    """Serve over stdio until the client goes."""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    stdout = sys.stdout
    sys.stdout = sys.stderr  # a stray print must not break the protocol
    try:
        server = build(writes=writes)
    finally:
        sys.stdout = stdout
    server.run("stdio")


def cli(argv: list[str]) -> int:
    """``lectern mcp [--allow-writes]`` and ``lectern mcp-config [claude|opencode] [--allow-writes]``."""
    import argparse

    from lectern import assistants

    if argv and argv[0] == "mcp-config":
        parser = argparse.ArgumentParser(
            prog="lectern mcp-config",
            description="Print how to register lectern's MCP server with Claude Code or OpenCode (changes nothing).",
        )
        parser.add_argument("tool", nargs="?", choices=[assistants.CLAUDE, assistants.OPENCODE], help="default: both")
        parser.add_argument("--allow-writes", action="store_true", help="include the tools that write notes and open email drafts")
        arguments = parser.parse_args(argv[1:])
        tools = [arguments.tool] if arguments.tool else [assistants.CLAUDE, assistants.OPENCODE]
        print("\n".join(assistants.registration(tool, arguments.allow_writes) for tool in tools), end="")
        return 0
    parser = argparse.ArgumentParser(
        prog="lectern mcp", description="Serve lectern's texts, notes, vault, calendar, docs and mail to MCP clients over stdio.",
    )
    parser.add_argument(
        "--allow-writes", action="store_true",
        help="also offer add_to_notebook, quick_note and draft_email (drafts only: nothing can send email)",
    )
    arguments = parser.parse_args(argv[1:])
    run(writes=arguments.allow_writes)
    return 0
