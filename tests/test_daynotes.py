import json
from datetime import date, datetime, timedelta
from pathlib import Path

from lectern import diary
from lectern.annotations import Annotations
from lectern.library import History


def test_quick_notes_go_under_the_notes_heading(tmp_path: Path):
    when = datetime(2026, 12, 5, 9, 41)
    path = diary.capture(tmp_path, "an idea", when)
    assert path == tmp_path / "2026-12-05.md"
    assert path.read_text().endswith("## Notes\n\n- 09:41 an idea\n")
    path.write_text("# Day\n\nMy words.\n\n## Notes\n\n- 08:00 first\n\n## Later\n\nmore\n")
    diary.capture(tmp_path, "two\nlines", when, "[[Reading/Emma#^gt-3|Emma ¶4]]")
    assert path.read_text() == (
        "# Day\n\nMy words.\n\n## Notes\n\n- 08:00 first\n- 09:41 two\n  lines\n  — [[Reading/Emma#^gt-3|Emma ¶4]]\n\n## Later\n\nmore\n"
    )
    diary.capture(tmp_path, "linked", when, "[[Emma]]")
    assert "- 09:41 linked — [[Emma]]\n\n## Later" in path.read_text()


def test_quick_notes_to_the_inbox_and_beside_the_log(tmp_path: Path):
    inbox = tmp_path / "Inbox.md"
    when = datetime(2026, 12, 5, 7, 5)
    diary.capture(tmp_path, "one", when, inbox=inbox)
    diary.capture(tmp_path, "two", when, inbox=inbox)
    assert inbox.read_text() == "# Inbox\n\n- 07:05 one\n- 07:05 two\n"
    daily = tmp_path / "2026-12-05.md"
    daily.write_text(diary.update_log("# Day\n", "- [[Emma]]"))
    diary.capture(tmp_path, "note", when)
    content = daily.read_text()
    assert content.index("## Notes") < content.index(diary.LOG_HEADING) < content.index(diary.LOG_BEGIN)
    diary.capture(tmp_path, "again", when)
    assert "- 07:05 note\n- 07:05 again\n\n## Reading log" in daily.read_text()


def test_reading_log_is_idempotent_and_leaves_the_rest(catalog, tmp_path: Path):
    conn = catalog.conn
    vault = tmp_path / "vault"
    (vault / "Reading").mkdir(parents=True)
    note = vault / "Reading" / "Frankenstein.md"
    note.write_text("x")
    History(conn, catalog).opened(catalog.find(84))
    ident = Annotations(conn).add(84, (3, 0), (3, 5), "It was on a dreary night", "yellow")
    today = datetime.now().astimezone().date()
    path = diary.write_log(vault, conn, today, lambda book: note if book == 84 else None)
    content = path.read_text()
    assert f"- [[Reading/Frankenstein|Frankenstein" in content and "· 1 highlight\n" in content
    assert f"  - [[Reading/Frankenstein#^gt-{ident}|¶4]] It was on a dreary night\n" in content
    path.write_text("Mine above.\n\n" + content + "\nMine below.\n")
    before = path.read_text()
    assert diary.write_log(vault, conn, today, lambda book: note) == path
    assert path.read_text() == before
    Annotations(conn).add(84, (5, 0), (5, 5), "Another", "blue")
    diary.write_log(vault, conn, today, lambda book: note)
    after = path.read_text()
    assert after.startswith("Mine above.\n") and after.endswith("\nMine below.\n") and "· 2 highlights" in after
    assert after.count(diary.LOG_BEGIN) == 1
    assert diary.write_log(vault, conn, today - timedelta(days=400)) is None  # nothing to log, no note made


def test_reading_days_outlive_the_history(catalog):
    conn = catalog.conn
    yesterday = (datetime.now().astimezone() - timedelta(days=1))
    with conn:
        conn.execute("INSERT INTO history (book_id, opened_at) VALUES (84, ?)", (yesterday.isoformat(),))
    diary.remember_reading(conn)
    History(conn, catalog).opened(catalog.find(84))  # opened again today
    assert diary.read_on(conn, yesterday.date()) == [84]
    days = diary.activity(conn)
    assert [entry.kind for entry in days[yesterday.date()]] == ["read"]


def test_vault_entries_and_agenda(tmp_path: Path):
    vault = tmp_path / "v"
    (vault / "Notebook").mkdir(parents=True)
    (vault / "Projects.md").write_text("- [ ] report 📅 2026-12-10\n- [ ] overdue due: 2026-11-01\nTODO tidy up\n")
    (vault / "Notebook" / "Topic.md").write_text("- [ ] in the notebook [due:: 2026-12-07]\n")
    days = diary.vault_entries(vault, skip_folders=[vault / "Notebook"])
    today = datetime.now().date()
    changed = [entry.label for entry in days[today] if entry.kind == "vault"]
    assert changed == ["created · Projects"] or changed == ["modified · Projects"]
    assert [entry.label for entry in days[date(2026, 12, 10)]] == ["report  · Projects"]
    assert days[date(2026, 12, 7)][0].value == (vault / "Notebook" / "Topic.md", 1)
    assert any(entry.kind == "todo" and entry.label.startswith("TODO tidy up") for entry in days[today])
    merged = diary.merge({}, days)
    sections = diary.agenda(merged, date(2026, 12, 7), date(2026, 12, 5))
    assert [title for title, _ in sections][0] == "Mon 7 Dec"
    sections = diary.agenda(merged, date(2026, 11, 30), date(2026, 12, 5))
    titles = [title for title, _ in sections]
    assert titles[0] == "Overdue" and titles[-1] == "Upcoming" and "Sat 5 Dec  · today" in titles
    assert [entry.label for entry in sections[-1][1]] == ["in the notebook  · Topic", "report  · Projects"]


def test_the_same_quick_note_is_not_added_twice(tmp_path: Path):
    when = datetime(2026, 12, 5, 9, 41)
    path = diary.capture(tmp_path, "once", when)
    diary.capture(tmp_path, "once", when)
    assert path.read_text().count("once") == 1
