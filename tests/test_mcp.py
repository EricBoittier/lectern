"""The MCP server for Claude Code and OpenCode: its tools, its launch, and that mail is drafts only."""

import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from lectern import assistants, mcpserver, mcptools, paths
from lectern.annotations import Annotations
from lectern.catalog import Catalog, connect

SRC = Path(__file__).resolve().parent.parent / "src" / "lectern"
BOOK = "Pride and Prejudice\n\nIt is a truth universally acknowledged.\n\nMr. Bennet was among the earliest.\n\nElizabeth laughed at the truth.\n"


@pytest.fixture
def desk_data(tmp_path, monkeypatch, csv_path):
    """A data directory with a catalogue, a saved text, a highlight and a vault."""
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    conn = connect(paths.db_path())
    catalog = Catalog(conn)
    catalog.import_csv(csv_path)
    paths.book_path(1342).write_text(BOOK, encoding="utf-8")
    Annotations(conn).add(1342, (1, 0), (1, 5), "It is", note="the famous opening")
    vault = tmp_path / "vault"
    (vault / "Reading").mkdir(parents=True)
    (vault / "Notebook" / "Manners").mkdir(parents=True)
    (vault / "Notebook" / "Manners" / "Manners.md").write_text("# Manners\n", encoding="utf-8")
    (vault / "Notebook" / "Manners" / "Entailment.md").write_text("# Entailment\n\nSee [[Ideas]].\n", encoding="utf-8")
    (vault / "Ideas.md").write_text("# Ideas\n\n#topic/novels about truth\n\n- [ ] write essay 📅 2026-12-10\n", encoding="utf-8")
    (vault / "Elsewhere.md").write_text("Links to [[Ideas]] too.\n", encoding="utf-8")
    today = date.today()
    (vault / f"{today.isoformat()}.md").write_text("# Today\n\nRead some Austen.\n", encoding="utf-8")
    note = vault / "Reading" / "Pride and Prejudice.md"
    note.write_text('---\nlectern-id: 1342\n---\n\n# Pride and Prejudice\n\nmy thoughts\n', encoding="utf-8")
    with conn:
        conn.execute("INSERT INTO note_files (book_id, path) VALUES (1342, ?)", (str(note),))
        conn.execute("INSERT INTO history (book_id, opened_at) VALUES (1342, ?)", (f"{today.isoformat()}T09:00:00+00:00",))
    catalog.set_meta("obsidian_vault", str(vault))
    catalog.set_meta("notes_folder", "Reading")
    conn.close()
    return vault


@pytest.fixture
def desk(desk_data):
    return mcptools.Desk()


def test_the_database_is_opened_read_only(desk):
    with pytest.raises(sqlite3.OperationalError):
        desk.conn.execute("INSERT INTO meta (key, value) VALUES ('x', 'y')")


def test_search_finds_saved_texts_and_remembers_them(desk):
    found = desk.search_texts("pride")
    saved = found["results"]["saved"]
    assert [item["id"] for item in saved["items"]] == [1342]
    assert saved["items"][0]["saved"] is True
    assert "error" in found["results"]["library"]  # never indexed: said, not raised
    gutenberg = desk.search_texts("frankenstein", ["gutenberg"])["results"]["gutenberg"]
    assert gutenberg["items"][0]["id"] == 84  # the local catalogue, no network
    with pytest.raises(mcptools.DeskError):
        desk._search_source("nowhere", "x")


def test_read_text_numbers_paragraphs_from_one_and_pages(desk):
    first = desk.read_text(1342, 1, 2)
    assert first["paragraphs_total"] == 4
    assert [p["n"] for p in first["paragraphs"]] == [1, 2]
    assert first["paragraphs"][1]["text"].startswith("It is a truth")
    rest = desk.read_text(1342, first["next_start"], 50)
    assert [p["n"] for p in rest["paragraphs"]] == [3, 4] and rest["next_start"] is None
    with pytest.raises(mcptools.DeskError, match="not saved"):
        desk.read_text(84)  # in the catalogue, not downloaded, and fetch was not asked
    with pytest.raises(mcptools.DeskError):
        desk.read_text(424242)


def test_stretch_keeps_answers_bounded():
    paras = ["x" * 30_000] * 5
    found = mcptools._stretch(paras, 1, 100)
    assert len(found["paragraphs"]) == 1 and found["next_start"] == 2


def test_grep_and_highlights(desk):
    hits = desk.grep_texts("truth")
    assert [(item["id"], item["paragraph"]) for item in hits["items"]] == [(1342, 2), (1342, 4)]
    highlights = desk.list_highlights()
    assert highlights["items"][0]["note"] == "the famous opening" and highlights["items"][0]["paragraph"] == 2
    assert desk.list_highlights(1342, query="nothing like it")["total"] == 0


def test_notes_are_listed_and_read_inside_the_vault_only(desk, desk_data, tmp_path):
    kinds = {item["kind"] for item in desk.list_notes("all")["items"]}
    assert {"text", "notebook", "rabbit hole index"} <= kinds
    holes = desk.list_notes("holes")["items"]
    assert holes[0]["name"] == "Manners" and holes[0]["notes"] == ["Entailment"]
    assert desk.read_note("Ideas")["content"].startswith("# Ideas")
    assert desk.read_note("Notebook/Manners/Entailment.md")["title"] == "Entailment"
    assert "my thoughts" in desk.read_note(text_id=1342)["content"]
    secret = tmp_path / "secret.md"
    secret.write_text("no", encoding="utf-8")
    with pytest.raises(mcptools.DeskError):
        desk.read_note(str(secret))
    with pytest.raises(mcptools.DeskError):
        desk.read_note("../secret")


def test_vault_search_backlinks_tags_tasks(desk):
    found = desk.vault_search("truth")
    assert any(line["path"] == "Ideas.md" for line in found["lines"])
    links = desk.backlinks("Ideas")
    assert {item["path"] for item in links["items"]} == {"Elsewhere.md", "Notebook/Manners/Entailment.md"}
    tags = {item["tag"]: item["notes"] for item in desk.tags()["items"]}
    assert tags["topic"] == 1 and tags["topic/novels"] == 1
    assert desk.tags("topic")["items"] == ["Ideas.md"]
    tasks = desk.tasks("2026-12-01", "2026-12-31")["items"]
    assert tasks[0]["text"].startswith("write essay") and tasks[0]["due"] == "2026-12-10"
    assert desk.tasks("2027-01-01")["total"] == 0


def test_calendar_and_daily_note(desk):
    today = date.today().isoformat()
    day = desk.calendar()["days"][0]
    assert day["day"] == today and day["daily_note"] == f"{today}.md"
    kinds = {entry["kind"] for entry in day["entries"]}
    assert {"read", "highlight"} <= kinds
    assert "Read some Austen" in desk.daily_note("today")["content"]
    assert desk.daily_note((date.today() - timedelta(days=400)).isoformat())["exists"] is False
    with pytest.raises(mcptools.DeskError):
        desk.calendar("2026-01-01", "2026-12-31")
    with pytest.raises(mcptools.DeskError):
        desk.calendar("next week")


def test_citations_change_nothing(desk, desk_data):
    key = desk.cite_key(1342)
    assert key["key"].startswith("austen") and key["in_bibliography"] is False
    found = desk.bibtex([1342, 999999])
    assert found["bibtex"].startswith("@") and key["key"] in found["bibtex"]
    assert found["problems"] and not (desk_data / "Notebook" / "references.bib").exists()


def test_writing_is_off_unless_allowed(desk):
    for call in (lambda: desk.add_to_notebook("X", "y"), lambda: desk.quick_note("x"), lambda: desk.draft_email("s", "b")):
        with pytest.raises(mcptools.DeskError, match="writing is off"):
            call()


def test_writes_go_to_the_notebook_and_daily_note(desk_data):
    desk = mcptools.Desk(writes=True)
    made = desk.add_to_notebook("Heirs", "Some **thoughts**.", rabbit_hole="Manners")
    path = desk_data / made["path"]
    assert made["created"] and path.parent.name == "Manners" and path.read_text(encoding="utf-8").rstrip().endswith("Some **thoughts**.")
    assert "[[Notebook/Manners/Heirs|Heirs]]" in (desk_data / "Notebook" / "Manners" / "Manners.md").read_text(encoding="utf-8")
    again = desk.add_to_notebook("Heirs", "More.")
    assert not again["created"] and "More." in path.read_text(encoding="utf-8")
    with pytest.raises(mcptools.DeskError):
        desk.add_to_notebook("../../outside/x.md", "no")
    noted = desk.quick_note("an idea")
    content = (desk_data / noted["path"]).read_text(encoding="utf-8")
    assert "## Notes" in content and "an idea" in content and "Read some Austen." in content


def test_draft_email_only_opens_a_draft(desk_data, monkeypatch):
    from lectern import mail

    calls = []
    monkeypatch.setattr(mail, "compose", lambda subject, body, to="", via="auto": calls.append((subject, body, to, via)) or "Mail.app")
    found = mcptools.Desk(writes=True).draft_email("Notes", "Body", "someone@example.org")
    assert found["sent"] is False and calls == [("Notes", "Body", "someone@example.org", "auto")]


def test_open_location_saves_the_text_like_the_app(desk, monkeypatch):
    from lectern import sources
    from lectern.remote import make_book

    book = make_book("web", "https://example.org/essay", "An essay")

    def opened(value, dest_for, progress=None):
        dest_for(book.id).write_text("An essay\n\nFirst.\n\nSecond.\n", encoding="utf-8")
        return book

    monkeypatch.setattr(sources, "open_location", opened)
    monkeypatch.setattr(sources, "fetch", lambda *a, **k: pytest.fail("already saved"))
    found = desk.open_location("https://example.org/essay")
    assert found["id"] == book.id and found["paragraphs_total"] == 3
    assert any(b.id == book.id for b in mcptools.Desk().saved_texts())  # remembered in the database


def test_context_comes_from_the_apps_file(desk_data, tmp_path):
    assert mcptools.Desk().current_context()["reading"] is None
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"reading": {"id": 1342}}), encoding="utf-8")
    assert mcptools.Desk(context_file=context).current_context()["reading"]["id"] == 1342


# -- the server ------------------------------------------------------------------


async def test_the_server_lists_its_tools_and_reports_errors(desk_data):
    from mcp import Client

    async with Client(mcpserver.build(mcptools.Desk())) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {"search_texts", "read_text", "calendar", "mail_search", "bibtex", "docs_read"} <= names
        assert not names & {"add_to_notebook", "quick_note", "draft_email"}
        result = await client.call_tool("read_text", {"id": 1342, "count": 2})
        assert not result.is_error and "truth universally" in result.content[0].text
        result = await client.call_tool("read_text", {"id": 424242})
        assert result.is_error and "no text with id" in result.content[0].text
        templates = (await client.list_resource_templates()).resource_templates
        assert [t.uri_template for t in templates] == ["lectern://text/{id}"]
    async with Client(mcpserver.build(mcptools.Desk(writes=True))) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {"add_to_notebook", "quick_note", "draft_email"} <= names


def test_the_command_line_keeps_locations_working(monkeypatch, capsys):
    import lectern

    monkeypatch.setattr("sys.argv", ["lectern", "mcp-config", "claude"])
    with pytest.raises(SystemExit) as stop:
        lectern.main()
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert "claude mcp add --scope user lectern" in out and '"mcpServers"' in out
    served = []
    monkeypatch.setattr(mcpserver, "run", lambda writes=False: served.append(writes))
    assert mcpserver.cli(["mcp", "--allow-writes"]) == 0 and served == [True]


# -- email: drafts only ------------------------------------------------------------

SENDING = [
    r"\bsmtplib\b", r"\bSMTP(?:_SSL)?\s*\(", r"\bsendmail\b", r"\bsend_message\b",
    r"(?i)\bsend\s+(?:the|outgoing|new)?\s*message\b",
    r"(?i)tell\s+\w+\s+to\s+send\b",
]


@pytest.mark.parametrize("module", ["mail.py", "mcptools.py", "mcpserver.py", "assistants.py", "mailscreen.py"])
def test_nothing_can_send_email(module):
    source = (SRC / module).read_text(encoding="utf-8")
    for pattern in SENDING:
        assert not re.search(pattern, source), f"{module} matches {pattern}"


def test_the_mail_script_only_makes_a_visible_draft():
    from lectern import mail

    words = mail._MAIL_SCRIPT.split()
    assert not re.search(r"(?im)^\s*send\b", mail._MAIL_SCRIPT)
    assert "send" not in words and "make new outgoing message" in mail._MAIL_SCRIPT and "visible:true" in mail._MAIL_SCRIPT


# -- launching Claude Code and OpenCode ----------------------------------------------


READING = assistants.Reading(text_id=1342, title="Pride and Prejudice", paragraph=12, paragraphs_total=300, notebook_note="Notebook/Manners/Heirs.md")


def test_claude_gets_a_session_only_mcp_config(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    session = assistants.prepare("claude", READING, tmp_path, "summarise this", program="/bin/claude")
    try:
        command = session.command
        assert command[:5] == ["/bin/sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", str(tmp_path)]
        claude = command[5:]
        assert claude[:2] == ["/bin/claude", "summarise this"]  # the prompt before the many-valued options
        assert "--strict-mcp-config" not in claude
        config = json.loads(Path(claude[claude.index("--mcp-config") + 1]).read_text())
        server = config["mcpServers"]["lectern"]
        assert server["args"] == ["-m", "lectern", "mcp", "--allow-writes"]
        assert server["env"]["LECTERN_DATA"] == str(tmp_path / "data")
        context = json.loads(Path(server["env"][mcptools.CONTEXT_ENV]).read_text())
        assert context["reading"]["id"] == 1342 and context["reading"]["paragraph_at_top_of_page"] == 12
        prompt = claude[claude.index("--append-system-prompt") + 1]
        assert "read_text(id=1342, start_paragraph=12)" in prompt and "Heirs.md" in prompt
        allowed = claude[claude.index("--allowedTools") + 1]
        assert "mcp__lectern__read_text" in allowed and "add_to_notebook" not in allowed and "draft_email" not in allowed
    finally:
        session.cleanup()
    assert not session.directory.exists()


def test_opencode_gets_its_config_through_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    session = assistants.prepare("opencode", READING, tmp_path, program="/bin/opencode")
    try:
        command = session.command
        assert command[0] == "/usr/bin/env" and command[1].startswith("OPENCODE_CONFIG=")
        assert command[2:] == ["/bin/opencode", "--standalone", str(tmp_path)]
        config = json.loads(Path(command[1].partition("=")[2]).read_text())
        assert config["mcp"]["lectern"]["type"] == "local" and config["mcp"]["lectern"]["command"][-1] == "--allow-writes"
        assert "Pride and Prejudice" in Path(config["instructions"][0]).read_text()
    finally:
        session.cleanup()


def test_a_missing_program_is_named(monkeypatch):
    monkeypatch.setattr(assistants, "find_program", lambda name: None)
    with pytest.raises(FileNotFoundError, match="OpenCode is not installed"):
        assistants.prepare("opencode", READING)


def test_registration_is_printed_not_written(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    claude = assistants.registration("claude")
    assert "claude mcp add --scope user lectern" in claude and "--allow-writes" not in claude
    opencode = assistants.registration("opencode", writes=True)
    snippet = json.loads(opencode[opencode.index("{") : opencode.rindex("}") + 1])
    assert snippet["mcp"]["lectern"]["command"][-1] == "--allow-writes"
    with pytest.raises(ValueError):
        assistants.registration("other")
