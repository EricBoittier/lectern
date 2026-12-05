import json
import os
from datetime import date
from pathlib import Path

from lectern import vault


def make_vault(root: Path) -> Path:
    (root / ".obsidian").mkdir(parents=True)
    (root / ".obsidian" / "app.json").write_text(json.dumps({"attachmentFolderPath": "Attachments", "userIgnoreFilters": ["Archive/", "/secret/"]}))
    (root / ".trash").mkdir()
    (root / ".trash" / "Gone.md").write_text("#gone")
    (root / "Attachments").mkdir()
    (root / "Attachments" / "image notes.md").write_text("x")
    (root / "Archive").mkdir()
    (root / "Archive" / "Old.md").write_text("x")
    (root / "secret.md").write_text("x")
    (root / "Projects").mkdir()
    (root / "Projects" / "Plan.md").write_text(
        "---\ntags: [work, planning]\n---\n# Plan\n\n"
        "- [ ] write the report 📅 2026-12-10 #work/report\n"
        "- [x] done already 📅 2026-12-01\n"
        "- [ ] call Ana [due:: 2026-12-12]\n"
        "- [ ] someday\n"
        "TODO: read [[Emma#^gt-3|the ball]] due: 2026-12-20\n"
        "See [[Ideas]] and [the map](Maps/World.md).\n"
        "```\n#notatag [[NotALink]]\n- [ ] not a task\n```\n"
        "Colour `#000` and an issue #12 are no tags.\n"
    )
    (root / "Ideas.md").write_text("---\ntags:\n  - thinking\n---\nBack to [[Projects/Plan]] #idea\n")
    (root / "Reading").mkdir()
    (root / "Reading" / "Emma.md").write_text("---\nlectern-id: 7\n---\n# Emma\n")
    return root


def test_notes_skip_what_obsidian_hides(tmp_path: Path):
    root = make_vault(tmp_path / "v")
    names = sorted(path.relative_to(root).as_posix() for path in vault.notes(root))
    assert names == ["Ideas.md", "Projects/Plan.md", "Reading/Emma.md"]


def test_tasks_tags_and_links(tmp_path: Path):
    root = make_vault(tmp_path / "v")
    notes = {note.path.name: note for note in vault.scan(root)}
    plan = notes["Plan.md"]
    assert plan.tags == {"work", "planning", "work/report"}
    assert notes["Ideas.md"].tags == {"thinking", "idea"}
    tasks = [(task.text, task.due, task.done, task.kind) for task in plan.tasks]
    assert tasks == [
        ("write the report #work/report", date(2026, 12, 10), False, "task"),
        ("done already", date(2026, 12, 1), True, "task"),
        ("call Ana", date(2026, 12, 12), False, "task"),
        ("someday", None, False, "task"),
        ("TODO: read [[Emma#^gt-3|the ball]]", date(2026, 12, 20), False, "todo"),
    ]
    assert [(link.target, link.anchor, link.label) for link in plan.links] == [
        ("Emma", "#^gt-3", "the ball"), ("Ideas", "", ""), ("Maps/World.md", "", ""),
    ]
    assert len(vault.tasks(vault.scan(root))) == 4
    tags = vault.tags(vault.scan(root))
    assert len(tags["work"]) == 1 and "work/report" in tags and "idea" in tags


def test_scan_reads_a_note_again_only_when_it_changed(tmp_path: Path, monkeypatch):
    root = make_vault(tmp_path / "v")
    vault.scan(root)
    reads = []
    original = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (self.suffix == ".md" and reads.append(self.name)) or original(self, *a, **k))
    vault.scan(root)
    assert reads == []
    ideas = root / "Ideas.md"
    ideas.write_text("#new")
    os.utime(ideas, (1e9, 1e9))
    assert {tag for note in vault.scan(root) for tag in note.tags} >= {"new"}
    assert reads == ["Ideas.md"]


def test_resolve_backlinks_and_anchors(tmp_path: Path):
    root = make_vault(tmp_path / "v")
    scanned = vault.scan(root)
    plan, emma = root / "Projects" / "Plan.md", root / "Reading" / "Emma.md"
    assert vault.resolve(root, "Emma", plan, scanned) == emma
    assert vault.resolve(root, "Projects/Plan", None, scanned) == plan
    assert vault.resolve(root, "Nowhere", None, scanned) is None
    assert [(note.path.name, link.line) for note, link in vault.backlinks(root, emma, scanned)] == [("Plan.md", 10)]
    assert [note.path.name for note, _ in vault.backlinks(root, plan, scanned)] == ["Ideas.md"]
    assert vault.anchor_line("# A\ntext ^blk\n## Two words\n", "#^blk") == 2
    assert vault.anchor_line("# A\ntext ^blk\n## Two words\n", "#Two words") == 3


def test_grep_and_links(tmp_path: Path):
    root = make_vault(tmp_path / "v")
    found = vault.grep(vault.notes(root), "call ana")
    assert [(path.name, line) for path, line, _ in found] == [("Plan.md", 8)]
    assert vault.grep(vault.notes(root), "Call") == []  # smartcase
    assert vault.wiki_link(root, root / "Reading" / "Emma.md", "Emma ¶4", "#^gt-3") == "[[Reading/Emma#^gt-3|Emma ¶4]]"
    assert vault.wiki_link(None, root / "x.md", "label") == "label"


def test_scheduled_ticking_and_grep_without_ripgrep(tmp_path: Path, monkeypatch):
    root = tmp_path / "v"
    root.mkdir()
    note = root / "T.md"
    note.write_text("- [ ] water plants ⏳ 2026-12-08 🔁 every week #home\n")
    (task,) = vault.scan(root)[0].tasks
    assert task.due is None and task.scheduled == date(2026, 12, 8) and task.recurring and task.text == "water plants #home"
    assert vault.toggle_task(note, 1) is True
    assert note.read_text() == "- [x] water plants ⏳ 2026-12-08 🔁 every week #home\n"
    assert vault.toggle_task(note, 1) is False and vault.toggle_task(note, 2) is None
    with_rg = vault.grep(vault.notes(root), "plants", root=root)
    monkeypatch.setattr(vault.shutil, "which", lambda name: None)
    assert vault.grep(vault.notes(root), "plants", root=root) == with_rg == [(note, 1, note.read_text().strip())]


def test_periodic_notes_settings_win_when_enabled(tmp_path: Path):
    from lectern import diary

    plugin = tmp_path / ".obsidian" / "plugins" / "periodic-notes"
    plugin.mkdir(parents=True)
    (plugin / "data.json").write_text(json.dumps({"daily": {"enabled": True, "folder": "Days", "format": "YYYY/MM-DD"}}))
    assert diary.daily_path(tmp_path, date(2026, 12, 5)) == tmp_path / "2026-12-05.md"  # plugin not on
    (tmp_path / ".obsidian" / "community-plugins.json").write_text('["periodic-notes"]')
    assert diary.daily_path(tmp_path, date(2026, 12, 5)) == tmp_path / "Days" / "2026" / "12-05.md"
