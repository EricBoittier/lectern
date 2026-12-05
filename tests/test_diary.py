import json
from datetime import date, datetime, timezone
from pathlib import Path

from lectern import diary
from lectern.annotations import Annotations
from lectern.library import History


def test_moment_formats():
    day = date(2026, 12, 5)
    assert diary.format_day(day, "YYYY-MM-DD") == "2026-12-05"
    assert diary.format_day(day, "YYYY/MM/dddd, MMMM Do") == "2026/12/Saturday, December 5th"
    assert diary.format_day(day, "[Week] ww, D.M.YY") == "Week 49, 5.12.26"
    assert diary.format_day(date(2026, 12, 12), "Do") == "12th"


def test_daily_note_follows_the_vault_settings(tmp_path: Path):
    vault = tmp_path
    assert diary.daily_path(vault, date(2026, 12, 5)) == vault / "2026-12-05.md"
    (vault / ".obsidian").mkdir()
    (vault / "Templates").mkdir()
    (vault / "Templates" / "Day.md").write_text("# {{date:dddd}}\n\nfor {{title}}\n")
    (vault / ".obsidian" / "daily-notes.json").write_text(json.dumps({"folder": "Journal/", "format": "DD.MM.YYYY", "template": "Templates/Day"}))
    path = diary.daily_note(vault, date(2026, 12, 5))
    assert path == vault / "Journal" / "05.12.2026.md"
    assert path.read_text() == "# Saturday\n\nfor 05.12.2026\n"
    path.write_text("mine")
    assert diary.daily_note(vault, date(2026, 12, 5)).read_text() == "mine"  # never overwritten
    assert diary.daily_notes(vault) == {date(2026, 12, 5): path}


def test_activity_by_day(catalog, tmp_path: Path):
    conn = catalog.conn
    History(conn, catalog).opened(catalog.find(84))
    Annotations(conn).add(84, (3, 0), (3, 5), "It was on a dreary night", "yellow")
    notes = tmp_path / "Notebook" / "RL"
    notes.mkdir(parents=True)
    (notes / "Bandits.md").write_text("x")
    days = diary.activity(conn, tmp_path / "Notebook")
    today = datetime.now().astimezone().date()
    kinds = sorted(entry.kind for entry in days[today])
    assert kinds == ["highlight", "note", "read"]
    highlight = next(entry for entry in days[today] if entry.kind == "highlight")
    assert highlight.value == (84, 3) and "dreary" in highlight.label and "Frankenstein" in highlight.label
    assert next(entry for entry in days[today] if entry.kind == "note").label == "RL/Bandits"


def test_local_time_of_utc_stamps():
    moment = diary.local("2026-12-05T23:30:00+00:00")
    assert moment.utcoffset() == datetime.now().astimezone().utcoffset() or moment.tzinfo is not None
    assert moment.astimezone(timezone.utc).hour == 23
    assert diary.local("nonsense") is None
