import json
import subprocess

import pytest
from textual.app import App
from textual.color import Color

from lectern import aids, backdrop, font, fontpicker, readingthemes, themepicker
from lectern.app import LecternApp
from lectern.bookview import HIGHLIGHT_STYLES

FAMILIES = [
    "BlexMono Nerd Font Mono", "CommitMono Nerd Font", "CommitMono Nerd Font Mono", "FiraCode Nerd Font Mono", "JetBrainsMono Nerd Font Mono",
    "JetBrainsMonoNL Nerd Font Mono", "Menlo", "OpenDyslexicM Nerd Font Mono", "Symbols Nerd Font Mono", "Courier New",
]


def _contrast(a: str, b: str) -> float:
    return backdrop.contrast(backdrop.rgb(a), backdrop.rgb(b))


def _over(colour: str, ground: str) -> str:
    """A colour with alpha (or Textual's ``auto N%``) as drawn on a ground."""
    base = Color.parse(ground)
    if colour.startswith("auto"):
        return (base + base.get_contrast_text(int(colour.split()[1].rstrip("%")) / 100)).hex
    return (base + Color.parse(colour)).hex


@pytest.mark.parametrize("theme", readingthemes.THEMES, ids=lambda t: t.name)
def test_reading_themes_are_easy_to_read(theme):
    least = 7 if theme.name.endswith("high-contrast") else 4.5
    app = App()
    readingthemes.register(app)
    app.theme = theme.name
    v = app.get_css_variables()
    bg, fg = v["background"], v["foreground"]
    assert _contrast(fg, bg) >= 7
    for ground in ("background", "surface", "panel"):
        assert _contrast(fg, v[ground]) >= least, ground
        assert _contrast(_over(v["text-muted"], v[ground]), v[ground]) >= least, f"muted on {ground}"
    for colour in (theme.primary, theme.secondary, theme.accent, theme.warning, theme.error, theme.success):
        assert _contrast(colour, bg) >= least, colour
    # the selection of the screen, and the cursor of lists
    assert _contrast(fg, _over(v["screen-selection-background"], bg)) >= least
    cursor = _over(v["block-cursor-background"], v["surface"])
    assert _contrast(_over(v["block-cursor-foreground"], cursor), cursor) >= least
    # the reading ruler and the bands of the reading aids
    bands = aids.Aids(aids.Settings(enabled=True, style="background", ruler=True), v)
    for band in (bands.ruler, bands.start_band, bands.syllable_band):
        assert _contrast(fg, band.bgcolor.name) >= least
    for style in HIGHLIGHT_STYLES.values():
        band = style.bgcolor.name
        distance = sum((x - y) ** 2 for x, y in zip(backdrop.rgb(band), backdrop.rgb(bg))) ** 0.5
        assert _contrast(band, bg) >= 1.25 or distance >= 80, band  # the band stands out
        assert _contrast(style.color.name, band) >= 7  # and its text is read easily


def test_picker_groups_reading_themes_first():
    names = ["textual-dark", "kitty", "nord", *readingthemes.NAMES]
    grouped = themepicker.groups(names)
    assert [title for title, _ in grouped] == ["Reading", "Terminal", "Textual"]
    assert grouped[0][1] == list(readingthemes.NAMES) and grouped[2][1] == ["nord", "textual-dark"]
    assert themepicker.label("lectern-sepia") == "Sepia"
    sample = themepicker.sample({"foreground": "#000000", "background": "#ffffff", "primary": "#2f5b86", "panel": "#eeeeee"})
    assert "Chapter I" in sample.plain and all(colour in sample.plain for colour in HIGHLIGHT_STYLES)


async def test_reading_themes_are_offered_and_worn(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(100, 30)) as pilot:
        assert set(readingthemes.NAMES) <= set(app.available_themes)
        app.action_choose_theme()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, themepicker.ThemeScreen)
        assert screen.entries[:3] == [themepicker.AUTOMATIC, None, readingthemes.NAMES[0]]
        await pilot.press("down", "enter")  # past the heading of the group
        await pilot.pause()
        assert app.theme == readingthemes.NAMES[0] == app.catalog.get_meta("theme", "")


def test_faces_are_found_under_nerd_font_names():
    found = font.choices(FAMILIES)
    readable = {face.name: family for face, family in found.readable}
    assert readable["IBM Plex Mono"] == "BlexMono Nerd Font Mono"
    assert readable["JetBrains Mono"] == "JetBrainsMono Nerd Font Mono"  # not the NL one
    assert readable["Commit Mono"] == "CommitMono Nerd Font Mono"  # monospace icons
    assert readable["OpenDyslexic Mono"] == font.DYSLEXIC
    missing = {face.name for face in found.missing}
    assert "Atkinson Hyperlegible Mono" in missing
    assert font.install_hint(next(f for f in found.missing if f.name == "Atkinson Hyperlegible Mono")) == (
        "brew install --cask font-atkinson-hyperlegible-mono"
    )
    assert "Courier New" in found.others and "Symbols Nerd Font Mono" not in found.others


def _request(sequence: str) -> dict:
    assert sequence.startswith("\x1bP@kitty-cmd") and sequence.endswith("\x1b\\")
    return json.loads(sequence.removeprefix("\x1bP@kitty-cmd").removesuffix("\x1b\\"))


def test_kitty_requests(monkeypatch):
    monkeypatch.delenv("TMUX", raising=False)
    assert _request(font.preview("Menlo"))["payload"] == {"paths": [], "override": ["font_family=Menlo"]}
    assert _request(font.restore())["payload"]["ignore_overrides"] is True
    assert _request(font.size_request(15))["payload"] == {"size": 15, "all": False}
    assert _request(font.RELOAD)["cmd"] == "load-config"
    monkeypatch.setenv("TMUX", "/tmp/tmux,1,0")
    wrapped = font.size_request(15)
    assert wrapped.startswith("\x1bPtmux;\x1b\x1bP@kitty-cmd") and wrapped.endswith("\x1b\x1b\\\x1b\\")


def test_families_asks_kitty(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="Menlo\nFiraCode Nerd Font Mono\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert font.families() == ["Menlo", "FiraCode Nerd Font Mono"]
    assert calls[0][1] == "+runpy"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("kitty")))
    assert font.families() == []


def test_size_is_kept_with_the_family(tmp_path, monkeypatch):
    monkeypatch.setenv("KITTY_CONFIG_DIRECTORY", str(tmp_path))
    (tmp_path / "kitty.conf").write_text("font_family Menlo\nfont_size 17.0\n")
    assert font.size() == 17 and font.saved_size() is None and font.default_family() == "Menlo"
    assert font.keep_size(font.size() + 1) == 18
    assert font.keep_size(200) == font.LARGEST
    assert font.keep_size(18) == 18
    script = tmp_path / "kfont"
    script.write_text(
        '#!/bin/sh\nif [ "$1" = reset ]; then rm -f "$KITTY_CONFIG_DIRECTORY/current-font.conf"; '
        'else { echo "font_family $1"; [ -n "$2" ] && echo "font_size $2"; } > "$KITTY_CONFIG_DIRECTORY/current-font.conf"; fi\n'
    )
    script.chmod(0o755)
    font.use("Iosevka")
    assert font.current() == "Iosevka" and font.saved_size() == 18
    font.use("")
    assert font.current() == "" and font.saved_size() == 18


async def test_font_chooser_tries_keeps_and_undoes(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setenv("KITTY_CONFIG_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("TMUX", raising=False)
    (tmp_path / "kitty.conf").write_text("font_family FiraCode Nerd Font Mono\nfont_size 14\nallow_remote_control yes\n")
    monkeypatch.setattr(font, "families", lambda: FAMILIES)
    used = []
    monkeypatch.setattr(font, "available", lambda: True)
    monkeypatch.setattr(font, "use", used.append)
    app = LecternApp(db_path=tmp_path / "catalog.db")
    sent: list[str] = []
    monkeypatch.setattr(app, "_write", sent.append)
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_choose_font()
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, fontpicker.FontScreen)
        await pilot.press("down")  # the first readable face, past the heading
        await pilot.pause(0.4)
        assert _request(sent[-1])["payload"]["override"] == ["font_family=BlexMono Nerd Font Mono"]
        await pilot.press("plus")
        await pilot.pause()
        assert _request(sent[-1])["payload"] == {"size": 15, "all": False} and app.catalog.get_meta("font_size", "") == "15"
        await pilot.press("escape")
        await pilot.pause()
        assert _request(sent[-1])["payload"]["ignore_overrides"] is True and used == []

        app.action_choose_font()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.press("down", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert used == ["BlexMono Nerd Font Mono"]
        assert _request(sent[-1])["payload"]["ignore_overrides"] is True

        app.action_font_smaller()
        assert app.catalog.get_meta("font_size", "") == "14"
        assert _request(font.leaving())["payload"] == {"size": 0, "all": False}  # kitty's own size again
        assert font.leaving() == ""


async def test_fonts_outside_kitty_are_refused(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.delenv("KITTY_WINDOW_ID", raising=False)
    monkeypatch.setattr(font, "families", lambda: pytest.fail("kitty was asked"))
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_choose_font()
        app.action_font_bigger()
        await pilot.pause()
        assert not isinstance(app.screen, fontpicker.FontScreen)


async def test_size_needs_remote_control(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setenv("KITTY_CONFIG_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    (tmp_path / "kitty.conf").write_text("font_size 14\n")
    assert not font.remote_control()
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_font_bigger()
        await pilot.pause()
        assert app.catalog.get_meta("font_size", "") == ""
        assert any("allow_remote_control yes" in str(n.message) and str(n.message).startswith("! ") for n in app._notifications)


def test_reading_themes_paint_the_terminal_and_give_it_back(monkeypatch):
    monkeypatch.delenv("TMUX", raising=False)
    readingthemes.leaving()
    assert readingthemes.terminal_background("textual-dark") == ""
    assert readingthemes.terminal_background("lectern-night") == "\x1b]11;#110b05\x1b\\"
    assert readingthemes.terminal_background("nord") == "\x1b]111\x1b\\"
    readingthemes.terminal_background("lectern-paper")
    assert readingthemes.leaving() == "\x1b]111\x1b\\" and readingthemes.leaving() == ""
