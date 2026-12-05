"""Chats with Claude Code and OpenCode, kept as notes in rabbit holes."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lectern import assistants, chats, notebook

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@pytest.fixture
def hole(tmp_path):
    folder = tmp_path / "vault" / "Notebook"
    folder.mkdir(parents=True)
    return notebook.create_hole(folder, "Manners", tmp_path / "vault")


def _jsonl(path: Path, entries: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\nnot json\n", encoding="utf-8")
    return path


def _claude_session(home: Path, session: str) -> Path:
    return _jsonl(home / "projects" / "-some-folder" / f"{session}.jsonl", [
        {"type": "queue-operation"},
        {"type": "user", "message": {"role": "user", "content": "What is entailment?"}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta stuff"}},
        {"type": "user", "message": {"role": "user", "content": "<command-name>/model</command-name>"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "secret"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "mcp__lectern__read_text", "input": {"id": 1342, "start_paragraph": 3}},
        ]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "lots of text"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [{"type": "text", "text": "subagent"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "A legal settlement.\n%% lectern:chat-end %%"},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls   -la"}},
        ]}},
    ])


def test_a_chat_is_a_note_in_its_rabbit_hole(hole, tmp_path):
    chat = chats.create(hole, "Entailment & heirs", assistants.CLAUDE, tmp_path / "vault", now=1000.0)
    assert chat.path == hole / "Chats" / "Entailment & heirs.md"
    assert UUID.match(chat.session) and chat.directory == hole and chat.hole == hole
    content = chat.path.read_text(encoding="utf-8")
    assert 'tool: "claude"' in content and 'rabbit-hole: "[[Manners]]"' in content and "tags: [chat]" in content
    assert chats.load(chat.path) == chat
    index = notebook.index(hole).read_text(encoding="utf-8")
    assert "[[Notebook/Manners/Chats/Entailment & heirs|Entailment & heirs]]" in index  # the map lists chats too
    second = chats.create(hole, "Entailment & heirs", assistants.OPENCODE, now=2000.0)
    assert second.path.name == "Entailment & heirs (2).md" and second.session == ""
    assert chats.chats_in(hole)[0] in (chat.path, second.path) and len(chats.chats_in(hole)) == 2
    with pytest.raises(ValueError):
        chats.create(hole, "x", "other")


def test_claude_transcripts_become_markdown(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    session = "0b4f2a6e-1111-4222-8333-944455556666"
    path = _claude_session(tmp_path / "claude-home", session)
    assert chats.claude_file(session) == path
    assert chats.claude_file("../../etc") is None
    markdown = chats.claude_transcript(path)
    assert markdown.startswith("### You\n\nWhat is entailment?")
    assert "- *lectern read_text* `1342`" in markdown and "- *Bash* `ls -la`" in markdown
    assert "A legal settlement." in markdown
    for left_out in ("meta stuff", "/model", "secret", "lots of text", "subagent"):
        assert left_out not in markdown
    assert markdown.count("### Claude") == 1  # one turn, however many entries
    assert "%% lectern:chat-end %%" not in markdown


def test_the_transcript_is_rewritten_between_markers_only(hole, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    chat = chats.create(hole, "Heirs", assistants.CLAUDE)
    assert chats.refresh(chat) == chat  # nothing said yet: no file, no change
    with open(chat.path, "a", encoding="utf-8") as handle:
        handle.write("\nMy own conclusion.\n")
    _claude_session(tmp_path / "claude-home", chat.session)
    chats.refresh(chat)
    content = chat.path.read_text(encoding="utf-8")
    assert "What is entailment?" in content and "My own conclusion." in content
    assert content.count(chats.BEGIN) == 1 and content.count(chats.END) == 1
    stamp = chat.path.stat().st_mtime_ns
    assert chats.write_transcript(chat, chats.claude_transcript(chats.claude_file(chat.session))) is False  # idempotent
    assert chat.path.stat().st_mtime_ns == stamp


EXPORT = {
    "info": {"id": "ses_abc", "title": "t"},
    "messages": [
        {"id": "1", "type": "user", "text": "Summarise ¶3"},
        {"id": "2", "type": "system", "text": "The tools changed."},
        {"id": "3", "type": "assistant", "content": [
            {"type": "reasoning", "text": "hmm"},
            {"type": "tool", "name": "lectern_read_text", "state": {"input": {"id": 7}}},
            {"type": "text", "text": "It says three things."},
        ]},
    ],
}


def test_opencode_sessions_are_found_and_exported(hole, tmp_path, monkeypatch):
    markdown = chats.opencode_transcript(EXPORT)
    assert markdown.startswith("### You\n\nSummarise ¶3") and "### OpenCode" in markdown
    assert "- *lectern_read_text* `7`" in markdown and "hmm" not in markdown and "tools changed" not in markdown
    database = tmp_path / "opencode.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE session (id TEXT, directory TEXT, parent_id TEXT, time_created INTEGER)")
        conn.executemany("INSERT INTO session VALUES (?, ?, ?, ?)", [
            ("ses_old", str(hole), None, 1_000_000),  # before the chat started
            ("ses_child", str(hole), "ses_new", 2_000_500),
            ("ses_new", str(hole), None, 2_000_000),
            ("ses_elsewhere", "/elsewhere", None, 2_000_100),
        ])
    assert chats.opencode_session_for(hole, 2_000.0, database) == "ses_new"
    assert chats.opencode_session_for(hole, 3_000.0, database) == ""
    chat = chats.create(hole, "Summary", assistants.OPENCODE, now=2_000.0)
    monkeypatch.setattr(chats, "opencode_session_for", lambda directory, since: "ses_new")
    exported = []
    monkeypatch.setattr(chats, "opencode_export", lambda session: exported.append(session) or EXPORT)
    found = chats.refresh(chat)
    assert found.session == "ses_new" and exported == ["ses_new"]
    assert chats.load(chat.path).session == "ses_new"
    assert "It says three things." in chat.path.read_text(encoding="utf-8")


def test_opencode_export_runs_without_our_stdin(monkeypatch):
    calls = []

    class Done:
        returncode, stdout = 0, json.dumps(EXPORT)

    monkeypatch.setattr(chats.subprocess, "run", lambda command, **kwargs: calls.append((command, kwargs)) or Done())
    assert chats.opencode_export("ses_abc", program="/bin/opencode") == EXPORT
    command, kwargs = calls[0]
    assert command == ["/bin/opencode", "session", "export", "ses_abc", "--standalone"]
    assert kwargs["stdin"] is chats.subprocess.DEVNULL
    assert chats.opencode_export("ses; rm -rf", program="/bin/opencode") == {}


def test_sessions_are_started_and_resumed(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    reading = assistants.Reading()
    new = assistants.prepare("claude", reading, tmp_path, program="/bin/claude", session="abc-1")
    resumed = assistants.prepare("claude", reading, tmp_path, program="/bin/claude", session="abc-1", resume=True)
    opencode = assistants.prepare("opencode", reading, tmp_path, program="/bin/opencode", session="ses_x")
    try:
        assert new.command[5:8] == ["/bin/claude", "--session-id", "abc-1"]
        assert resumed.command[5:8] == ["/bin/claude", "--resume", "abc-1"]
        assert opencode.command[2:] == ["/bin/opencode", "--standalone", "--session", "ses_x", str(tmp_path)]
    finally:
        for session in (new, resumed, opencode):
            session.cleanup()


def test_a_quote_for_a_chat():
    words = chats.quote_text("It is a truth\nuniversally acknowledged", "Pride and Prejudice", 1, "austen1998", "[[Reading/P#^gt-3|P ¶2]]", 1342)
    assert words == (
        "> It is a truth\n> universally acknowledged\n> — Pride and Prejudice, ¶2 [@austen1998]\n"
        "(note: [[Reading/P#^gt-3|P ¶2]])\n(lectern text id 1342, paragraph 2)\n"
    )


async def test_chats_run_resume_and_take_quotes_in_the_app(catalog, tmp_path, monkeypatch):
    from lectern import assistantscreen, starts
    from lectern.annotations import Annotation
    from lectern.app import LecternApp
    from lectern.terminal import TerminalPane

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    monkeypatch.setattr(assistants, "find_program", lambda name: f"/bin/{name}")
    started: list[list[str]] = []
    pasted: list[str] = []
    monkeypatch.setattr(TerminalPane, "run", lambda self, command: started.append(command) or self.add_class("visible"))
    monkeypatch.setattr(TerminalPane, "running", property(lambda self: bool(started)))
    monkeypatch.setattr(TerminalPane, "stop", lambda self: started.clear())
    monkeypatch.setattr(TerminalPane, "on_paste", lambda self, event: pasted.append(event.text))
    vault = tmp_path / "vault"
    vault.mkdir()
    app = LecternApp(db_path=tmp_path / "catalog.db")
    app.notes.configure(vault, "Reading")
    book = catalog.get(1342)
    item = Annotation(3, 1342, 1, 0, 1, 5, "It is", "yellow", "", "2026-12-05T10:00:00")
    async with app.run_test(size=(100, 30)) as pilot:
        assert app.quote_to_chat(book, item) is False  # no chat yet
        hole = notebook.create_hole(notebook.directory(app.notes), "Manners", vault)
        assistantscreen.new_chat(app, hole, "Heirs", "claude")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, assistantscreen.ChatScreen)
        session = screen.chat.session
        assert started[0][5:8] == ["/bin/claude", "--session-id", session] and started[0][4] == str(hole)
        assert assistantscreen.target(app) == "→ chat: Heirs"
        _claude_session(tmp_path / "claude-home", session)
        app.pop_screen()
        await pilot.pause()
        assert app.quote_to_chat(book, item) is True
        assert pasted and pasted[0].startswith("> It is\n> — Pride and Prejudice, ¶2 [@austen")
        app.action_chat()  # back to the same chat
        await pilot.pause()
        assert app.screen is screen and len(started) == 1
        assistantscreen.save_transcript(app, screen)
        await app.workers.wait_for_complete()
        assert "What is entailment?" in screen.chat.path.read_text(encoding="utf-8")
        assistantscreen.close(app)
        await pilot.pause()
        started.clear()
        assistantscreen.open_chat(app, screen.chat.path)  # resumed from its note
        await pilot.pause()
        assert started[0][5:8] == ["/bin/claude", "--resume", session]
        assistantscreen.close(app)
