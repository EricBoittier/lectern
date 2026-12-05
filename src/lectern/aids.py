"""Reading aids: weight and colour that make prose easier to follow.

Syllables come from pyphen and function words from stop-words, which know many
languages. The English list is our own: the common ones hold too many nouns.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields, replace
from functools import lru_cache

from rich.style import Style
from rich.text import Text

from lectern import backdrop
from lectern.theme import blend

Span = tuple[int, int, Style]

# field: (label, choices, what it does)
CHOICES: dict[str, tuple[str, tuple, str]] = {
    "enabled": ("Reading aids", (False, True), "the aids down to column width; R in the text"),
    "starts": ("Word starts", ("off", "light", "medium", "strong"), "the eye catches the beginning of each word"),
    "style": ("Emphasis by", ("weight", "colour", "both", "background"), "colour or a tint, if your font has no bold"),
    "syllables": ("Syllables", (False, True), "alternating colours"),
    "function_words": ("Small words", ("normal", "faint"), "the, of, and … step back"),
    "sentences": ("Sentences", (False, True), "every other sentence in another colour"),
    "focus": ("Focus", ("off", "paragraph", "line"), "the rest of the page steps back"),
    "spacing": ("Line spacing", ("single", "double"), "a blank line between lines of prose"),
    "width": ("Column width", (45, 55, 65, 75, 92), "characters"),
    "pace": ("Pacer speed", (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 500), "words a minute; P starts it in the text"),
    "layout": ("Layout", ("one column", "two pages", "three columns"), "an open book or a newspaper, if wide enough"),
    "paging": ("Turning", ("scroll", "pages"), "scroll, or turn whole pages"),
    "margins": ("Margins", ("none", "narrow", "wide"), "room beside the text"),
    "align": ("Column", ("centred", "left"), "where the text stands in the window"),
    "justify": ("Justify", (False, True), "straight right edges for prose"),
    "hyphens": ("Hyphenation", (False, True), "long words break at a syllable"),
    "ruler": ("Reading ruler", (False, True), "a band on the line; L in the text, j k move it"),
    "progress": ("Progress", ("off", "status", "bar"), "minutes left in the chapter and the text"),
}
# Settings that work whether the aids are on or off.
LAYOUT = ("pace", "layout", "paging", "margins", "align", "justify", "hyphens", "ruler", "progress")
COLUMNS = {"one column": 1, "two pages": 2, "three columns": 3}
MARGINS = {"none": 0, "narrow": 1, "wide": 4}
_PORTION = {"light": 0.35, "medium": 0.5, "strong": 0.65}
_LANGUAGES = {
    "eng": "en", "english": "en", "fre": "fr", "fra": "fr", "french": "fr", "ger": "de", "deu": "de", "german": "de", "spa": "es",
    "spanish": "es", "ita": "it", "italian": "it", "por": "pt", "dut": "nl", "nld": "nl", "dan": "da", "swe": "sv", "nor": "no",
    "fin": "fi", "pol": "pl", "rus": "ru", "simple": "en", "": "en",
}
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_SENTENCE = re.compile(r"[.!?…]+[\"'”’)\]»]*(?:\s+|$)")
# Titles and initials do not end a sentence.
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|St|Prof|Rev|Hon|vs|etc|cf|e\.g|i\.e|No|Fig|Eq)|\b[A-Z])\.$")


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    starts: str = "medium"
    style: str = "weight"
    syllables: bool = False
    function_words: str = "normal"
    sentences: bool = False
    focus: str = "off"
    spacing: str = "single"
    width: int = 92
    pace: int = 200
    layout: str = "one column"
    paging: str = "scroll"
    margins: str = "narrow"
    align: str = "centred"
    justify: bool = False
    hyphens: bool = False
    ruler: bool = False
    progress: str = "status"  # how far, and the time left, in the header

    @classmethod
    def load(cls, stored: str) -> Settings:
        """Settings from their stored form; anything odd becomes the default."""
        try:
            values = json.loads(stored)
        except ValueError:
            return cls()
        if not isinstance(values, dict):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{name: value for name, value in values.items() if name in known and value in CHOICES[name][1]})

    def dump(self) -> str:
        return json.dumps(asdict(self))

    def step(self, name: str, direction: int) -> Settings:
        """The next or previous choice for a setting, going round."""
        choices = CHOICES[name][1]
        index = (choices.index(getattr(self, name)) + direction) % len(choices)
        return replace(self, **{name: choices[index]})


def language_code(language: str) -> str:
    """A two-letter code from what sources call a language."""
    first = re.split(r"[;,\s]", language.strip().lower(), maxsplit=1)[0]
    return _LANGUAGES.get(first) or first.split("-")[0][:2] or "en"


_ENGLISH = frozenset(
    """a an the and or nor but so yet if as than that which who whom whose this these those there here of in on at by to
    from for with into onto upon over under about after before between through during without within against among i me my
    you your he him his she her hers it its we us our they them their be am is are was were been being do does did have has
    had having will would shall should can could may might must not no""".split()
)


@lru_cache(maxsize=16)
def _hyphenator(language: str):
    import pyphen

    known = pyphen.language_fallback({"en": "en_US"}.get(language, language))
    return pyphen.Pyphen(lang=known) if known else None


@lru_cache(maxsize=16)
def _function_words(language: str) -> frozenset[str]:
    if language == "en":
        return _ENGLISH
    import stop_words

    try:
        words = stop_words.get_stop_words({"no": "nb"}.get(language, language))
    except stop_words.StopWordError:
        return frozenset()
    # the lists also hold common verbs and nouns; short words are the glue
    return frozenset(word for word in words if len(word) <= 5)


@lru_cache(maxsize=20000)
def _breaks(word: str, language: str) -> tuple[int, ...]:
    hyphenator = _hyphenator(language)
    return tuple(int(place) for place in hyphenator.positions(word)) if hyphenator else ()


def start_length(word: str, strength: str) -> int:
    """How many letters of a word to emphasise."""
    if len(word) <= 3:
        return 1
    return max(1, min(len(word) - 1, round(len(word) * _PORTION[strength])))


def readable(colour: str, background: str | tuple[str, ...], foreground: str) -> str:
    """The colour, moved towards the text's until it can be read (4.5:1) on every background."""
    grounds = (background,) if isinstance(background, str) else background
    for step in range(11):
        candidate = blend(foreground, colour, step / 10)
        if all(_contrast(candidate, ground) >= backdrop.MIN_CONTRAST for ground in grounds):
            return candidate
    return foreground


def _contrast(a: str, b: str) -> float:
    return backdrop.contrast(backdrop.rgb(a), backdrop.rgb(b))


def tint(colour: str, background: str, foreground: str, strength: float) -> str:
    """A band of colour behind text: as strong as wanted while the text stays easy to read."""
    least = max(backdrop.MIN_CONTRAST, 0.7 * _contrast(foreground, background))
    amount = strength
    while amount > 0.02:
        candidate = blend(colour, background, amount)
        if _contrast(foreground, candidate) >= least:
            return candidate
        amount -= 0.02
    return background


def hyphenation(language: str):
    """Where words of a language may break, or None without a dictionary."""
    code = language_code(language)
    if _hyphenator(code) is None:
        return None
    return lambda word: _breaks(word, code)


class Aids:
    """The styles that a set of settings gives to paragraphs."""

    def __init__(self, settings: Settings, variables: dict[str, str], language: str = "en") -> None:
        self.settings = settings
        self.language = language_code(language)
        background, foreground = variables["background"], variables["foreground"]
        # bands behind text; colours of text must be readable on them too
        self.ruler = Style(bgcolor=tint(foreground, background, foreground, 0.14))
        self.zebra = Style(bgcolor=tint(foreground, background, foreground, 0.06))  # every other row of a table
        self.start_band = Style(bgcolor=tint(variables["accent"], background, foreground, 0.3))
        self.syllable_band = Style(bgcolor=tint(variables["secondary"], background, foreground, 0.22))
        grounds = [background]
        if settings.style == "background":
            grounds += [self.start_band.bgcolor.name, self.syllable_band.bgcolor.name]  # type: ignore[union-attr]
        if settings.ruler:
            grounds.append(self.ruler.bgcolor.name)  # type: ignore[union-attr]
        self.grounds = tuple(grounds)

        def tone(colour: str) -> Style:
            return Style(color=readable(colour, self.grounds, foreground))

        self.accent = tone(variables["accent"])
        self.faint = tone(blend(foreground, background, 0.55))
        self.syllable = tone(variables["secondary"])
        self.sentence = tone(blend(variables["primary"], foreground, 0.7))
        self.pacer = Style(color=background, bgcolor=readable(variables["accent"], background, foreground), bold=True)
        self._cache: dict[str, list[Span]] = {}

    @property
    def emphasis(self) -> Style:
        style = self.settings.style
        if style == "weight":
            return Style(bold=True)
        if style == "background":
            return self.start_band
        return self.accent if style == "colour" else self.accent + Style(bold=True)

    def spans(self, para: str) -> list[Span]:
        """Styles for a paragraph, weakest first."""
        found = self._cache.get(para)
        if found is None:
            if len(self._cache) > 3000:
                self._cache.clear()
            found = self._cache[para] = self._compute(para)
        return found

    def _compute(self, para: str) -> list[Span]:
        settings = self.settings
        if not settings.enabled:
            return []
        out: list[Span] = []
        if settings.sentences:
            for number, (start, end) in enumerate(sentences(para)):
                if number % 2:
                    out.append((start, end, self.sentence))
        small = _function_words(self.language) if settings.function_words == "faint" else frozenset()
        syllable = self.syllable_band if settings.style == "background" else self.syllable
        for match in _WORD.finditer(para):
            start, end = match.span()
            word = match.group(0)
            if word.lower() in small:
                out.append((start, end, self.faint))
                continue  # faint words are not emphasised
            if settings.syllables:
                places = (0, *_breaks(word, self.language), len(word))
                for number, (a, b) in enumerate(zip(places, places[1:])):
                    if number % 2:
                        out.append((start + a, start + b, syllable))
            if settings.starts != "off":
                out.append((start, start + start_length(word, settings.starts), self.emphasis))
        return out

    def apply(self, content: str) -> Text:
        """A styled copy, for showing what the settings do."""
        text = Text(content)
        for start, end, style in self.spans(content):
            text.stylize(style, start, end)
        return text


def sentences(para: str) -> list[tuple[int, int]]:
    """The sentences of a paragraph."""
    out, start = [], 0
    for match in _SENTENCE.finditer(para):
        if _ABBREVIATION.search(para[max(start, match.start() - 8) : match.start() + 1]):
            continue
        out.append((start, match.end()))
        start = match.end()
    if start < len(para):
        out.append((start, len(para)))
    return out


def reading_time(word: str, pace: int) -> float:
    """Seconds for a word: long ones and the ends of phrases take longer."""
    factor = 1.0 + max(0, len(word) - 6) * 0.06
    if re.search(r"[.!?…:;]\W*$", word):
        factor += 0.7
    elif re.search(r",\W*$", word):
        factor += 0.3
    return 60 / pace * factor * 0.9


class SpeedMeter:
    """Words a minute, from how far the text moves on while it is being read.

    Moves are measured over at least ``window`` seconds, so that reading a page
    and then turning it counts as reading. Jumps, going back and long pauses
    start a new measurement; the speed is smoothed over many of them.
    """

    LEARNED = 3  # measurements before the speed is trusted

    def __init__(self, wpm: float | None = None, window: float = 20.0) -> None:
        self.wpm = wpm
        self.window = window
        self.samples = self.LEARNED if wpm else 0
        self._mark: tuple[float, int] | None = None

    def observe(self, now: float, words: int) -> bool:
        """Note where the reader is; True when the speed changed."""
        if self._mark is None:
            self._mark = (now, words)
            return False
        then, before = self._mark
        elapsed, moved = now - then, words - before
        if moved < 0 or moved > 3000 or not 0 <= elapsed <= 600:
            self._mark = (now, words)
            return False
        if elapsed < self.window:
            return False
        self._mark = (now, words)
        rate = moved / elapsed * 60
        if not 40 <= rate <= 1500:
            return False
        self.wpm = rate if self.wpm is None else 0.8 * self.wpm + 0.2 * rate
        self.samples += 1
        return True

    @property
    def learned(self) -> bool:
        return self.wpm is not None and self.samples >= self.LEARNED


def duration(minutes: float) -> str:
    """``7 min``, ``2 h 5 min``."""
    whole = max(1, round(minutes))
    if whole < 60:
        return f"{whole} min"
    hours, rest = divmod(whole, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def time_left(chapter_words: int, text_words: int, wpm: float) -> str:
    """``12 min left in chapter · 3 h in book``, as e-readers put it."""
    wpm = max(wpm, 1)
    if text_words <= 0:
        return "at the end"
    if chapter_words <= 0 or chapter_words >= text_words:
        return f"{duration(text_words / wpm)} left in book"
    return f"{duration(chapter_words / wpm)} left in chapter · {duration(text_words / wpm)} in book"


def bar(fraction: float, width: int) -> tuple[str, str]:
    """The done and the remaining part of a thin progress bar."""
    width = max(width, 0)
    done = round(min(max(fraction, 0.0), 1.0) * width)
    return "━" * done, "─" * (width - done)
