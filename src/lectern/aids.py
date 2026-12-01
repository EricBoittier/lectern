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
    "enabled": ("Reading aids", (False, True), "everything below; R switches it from the text"),
    "starts": ("Word starts", ("off", "light", "medium", "strong"), "the eye catches the beginning of each word"),
    "style": ("Emphasis by", ("weight", "colour", "both"), "colour, if your font has no bold"),
    "syllables": ("Syllables", (False, True), "alternating colours"),
    "function_words": ("Small words", ("normal", "faint"), "the, of, and … step back"),
    "sentences": ("Sentences", (False, True), "every other sentence in another colour"),
    "focus": ("Focus", ("off", "paragraph", "line"), "the rest of the page steps back"),
    "spacing": ("Line spacing", ("single", "double"), "a blank line between lines of prose"),
    "width": ("Column width", (45, 55, 65, 75, 92), "characters"),
    "pace": ("Pacer speed", (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 500), "words a minute; P starts it in the text"),
}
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


def readable(colour: str, background: str, foreground: str) -> str:
    """The colour, moved towards the text's until it can be read (4.5:1)."""
    for step in range(11):
        candidate = blend(foreground, colour, step / 10)
        if backdrop.contrast(backdrop.rgb(candidate), backdrop.rgb(background)) >= backdrop.MIN_CONTRAST:
            return candidate
    return foreground


class Aids:
    """The styles that a set of settings gives to paragraphs."""

    def __init__(self, settings: Settings, variables: dict[str, str], language: str = "en") -> None:
        self.settings = settings
        self.language = language_code(language)
        background, foreground = variables["background"], variables["foreground"]

        def tone(colour: str) -> Style:
            return Style(color=readable(colour, background, foreground))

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
                        out.append((start + a, start + b, self.syllable))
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
