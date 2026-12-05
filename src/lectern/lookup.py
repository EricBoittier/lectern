"""Reading helpers: look up a word in Wiktionary, and read text aloud."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote

import httpx
from rich.text import Text

from lectern import htmltext, net, paths
from lectern.remote import Tick, get, no_tick

# -- dictionary -----------------------------------------------------------------

API = "https://en.wiktionary.org/api/rest_v1/page/definition/"
PAGE = "https://en.wiktionary.org/wiki/"
LICENCE = "CC BY-SA 4.0"
LICENCE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
MAX_ENTRIES = 4  # parts of speech per headword
MAX_SENSES = 4  # senses per part of speech
MAX_LEMMA_ENTRIES = 2  # parts of speech shown for the lemma of an inflected word
MAX_EXAMPLE = 240  # characters

_memory: dict[tuple[str, str], Definition | None] = {}
_FORM_OF = re.compile(r'class="form-of-definition-link".*?href="/wiki/([^"#]+)', re.S)
_SUBLIST = re.compile(r"<(?:ol|ul|dl)\b.*", re.S)
_STRIP = "\"'“”‘’«»()[]{}.,;:!?…—–-_*"


@dataclass(frozen=True)
class Sense:
    text: str
    example: str = ""


@dataclass(frozen=True)
class Entry:
    word: str  # the headword: the looked-up word, or its lemma
    part_of_speech: str
    language: str  # e.g. "English"
    senses: tuple[Sense, ...]


@dataclass(frozen=True)
class Definition:
    word: str  # as found in Wiktionary (possibly lower-cased)
    entries: tuple[Entry, ...]
    url: str
    lemma: str | None = None  # the base form also shown, e.g. "run" for "running"
    source: str = "Wiktionary"
    licence: str = LICENCE
    licence_url: str = LICENCE_URL


def _plain(html: str) -> str:
    """One line of plain text from a fragment of definition HTML."""
    text, _links = htmltext.convert(html)
    return " ".join(text.split())


def _sense(item: dict) -> Sense | None:
    html = item.get("definition") or ""
    parent = _SUBLIST.search(html)  # its sub-senses, and their examples, follow as items of their own
    text = _plain(html[: parent.start()] if parent else html)
    if not text:
        return None
    examples = [] if parent else [e.get("example", "") for e in item.get("parsedExamples") or []] or item.get("examples") or []
    example = next((plain for e in examples if (plain := _plain(e))), "")
    if len(example) > MAX_EXAMPLE:
        example = example[: MAX_EXAMPLE - 1].rstrip() + "…"
    return Sense(text, example)


def _lemma_of(items: list[dict]) -> str | None:
    """The base form when every sense is "form of" another word ("plural of cat")."""
    lemmas = [m.group(1) if (m := _FORM_OF.search(item.get("definition") or "")) else None for item in items]
    lemmas = [lemma for lemma in lemmas if lemma is not None] if all(lemmas) else []
    return unquote(lemmas[0]).replace("_", " ") if lemmas else None


def parse(data: dict, word: str, language: str = "en") -> tuple[list[Entry], str | None]:
    """Entries for one language of an API answer, and the lemma they point to."""
    groups = [g for g in data.get(language) or [] if isinstance(g, dict)]
    if language == "en" and any(g.get("language") != "Translingual" for g in groups):
        groups = [g for g in groups if g.get("language") != "Translingual"]
    entries, lemma = [], None
    for group in groups:
        items = [item for item in group.get("definitions") or [] if isinstance(item, dict)]
        senses = [s for item in items if (s := _sense(item))]
        if not senses:
            continue
        if not entries:
            lemma = _lemma_of(items)
        entries.append(Entry(word, group.get("partOfSpeech", ""), group.get("language", ""), tuple(senses[:MAX_SENSES])))
    return entries[:MAX_ENTRIES], lemma


def _cache_file(word: str) -> Path:
    path = paths.data_dir() / "lookup"
    path.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(word.encode()).hexdigest()[:10]  # "Running" and "running" on a case-blind disk
    return path / f"{quote(word, safe='')[:80]}-{digest}.json"


def fetch(http: httpx.Client, word: str, tick: Tick = no_tick) -> dict | None:
    """The raw API answer for a page title (all languages), or None if there is no page.

    Answers, including missing pages, are kept on disk under ``data_dir()/lookup``.
    """
    cache = _cache_file(word)
    try:
        return json.loads(cache.read_text(encoding="utf-8")) or None
    except (OSError, ValueError):
        pass
    try:
        data = get(http, API + quote(word.replace(" ", "_"), safe=""), tick=tick).json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        net.write_atomic(cache, json.dumps(data).encode())
    except OSError:
        pass
    return data or None


def _candidates(word: str) -> list[str]:
    word = " ".join(word.split()).strip(_STRIP).replace("’", "'")
    out = [word, word.lower(), word.capitalize()]
    return [w for i, w in enumerate(out) if w and w not in out[:i]]


def define(http: httpx.Client, word: str, language: str = "en", tick: Tick = no_tick) -> Definition | None:
    """Look a word up in Wiktionary; None if it has no entry in ``language``.

    Tries the word as given, then lower-case and capitalised (a capitalised word
    that is only a proper noun also brings the common word). When the senses are
    all inflections ("present participle of run"), the lemma's entries follow.
    Raises ``httpx.HTTPError`` when Wiktionary cannot be reached.
    """
    key = (language, word)
    if key in _memory:
        return _memory[key]
    result = None
    candidates = _candidates(word)
    for i, candidate in enumerate(candidates):
        entries, lemma = _entries(http, candidate, language, tick)
        if not entries:
            continue
        lower = candidate.lower()
        if lower != candidate and lower in candidates[i + 1 :] and all(e.part_of_speech == "Proper noun" for e in entries):
            common, common_lemma = _entries(http, lower, language, tick)  # "Running" at the start of a sentence
            if common:
                candidate, entries, lemma = lower, common + entries, common_lemma
        anchor = "#" + quote(entries[0].language.replace(" ", "_")) if entries[0].language else ""
        url = PAGE + quote(candidate.replace(" ", "_"), safe="") + anchor
        result = Definition(candidate, tuple(entries[: 2 * MAX_ENTRIES]), url, lemma)
        break
    _memory[key] = result
    return result


def _entries(http: httpx.Client, word: str, language: str, tick: Tick) -> tuple[list[Entry], str | None]:
    """A word's entries, followed by its lemma's when it is only an inflection."""
    data = fetch(http, word, tick)
    entries, lemma = parse(data, word, language) if data else ([], None)
    if not entries or not lemma or lemma == word:
        return entries, None
    data = fetch(http, lemma, tick)
    more, _ = parse(data, lemma, language) if data else ([], None)
    return (entries + more[:MAX_LEMMA_ENTRIES], lemma) if more else (entries, None)


def render(definition: Definition) -> Text:
    """The definition for a popup."""
    out = Text()
    out.append(definition.word, style="bold")
    if definition.lemma:
        out.append(f"  (see also {definition.lemma})", style="dim")
    out.append("\n")
    for entry in definition.entries:
        out.append("\n")
        if entry.word != definition.word:
            out.append(entry.word + " ", style="bold")
        out.append(entry.part_of_speech or "—", style="italic")
        out.append("\n")
        for number, sense in enumerate(entry.senses, 1):
            out.append(f"{number:>2}. ", style="dim")
            out.append(sense.text + "\n")
            if sense.example:
                out.append(f"    “{sense.example}”\n", style="dim italic")
    out.append(f"\n{definition.source} · {definition.licence}\n{definition.url}", style="dim")
    return out


# -- reading aloud ----------------------------------------------------------------

DEFAULT_RATE = 175  # words per minute, roughly what the engines use by default
CHUNK_WORDS = 120  # words per process, ended at a sentence break
START_DELAY = 0.15  # seconds before an estimating engine starts speaking
_SENTENCE_END = re.compile(r"[.!?…:;][\"'”’)\]]*$")
# say --interactive=bold under TERM=xterm wraps the current word in these:
_HIGHLIGHT = re.compile(rb"\x1b\[1m(.*?)\x1b[\[(]", re.S)


@dataclass(frozen=True)
class Voice:
    name: str
    language: str  # as the engine gives it, e.g. "en_US"
    engine: str


def find_engine() -> str | None:
    """The first speech program found: ``say``, ``espeak-ng``, ``espeak`` or ``spd-say``."""
    names = ["say"] if sys.platform == "darwin" else []
    names += ["espeak-ng", "espeak", "spd-say"]
    return next((name for name in names if shutil.which(name)), None)


def chunks(words: list[str], start: int, size: int = CHUNK_WORDS) -> list[tuple[int, int]]:
    """Ranges of words to speak at a time, ending at sentence breaks where possible."""
    out, begin = [], start
    for i in range(start, len(words)):
        count = i + 1 - begin
        if (count >= size and _SENTENCE_END.search(words[i])) or count >= 2 * size:
            out.append((begin, i + 1))
            begin = i + 1
    if begin < len(words):
        out.append((begin, len(words)))
    return out


def _clean(word: str) -> str:
    """A word safe to put on one line of speech input (no embedded say commands)."""
    return " ".join(word.split()).replace("[[", "[ [").replace("]]", "] ]")


class SayProgress:
    """Follows ``say --interactive`` output and turns it into word indexes.

    ``say`` reprints the line for every word with that word highlighted; each
    highlighted token is looked for in the text from the last position found, so
    tokens that ``say`` splits or trims ("-dash" → "dash") still line up.
    """

    def __init__(self, words: list[str]) -> None:
        self.text = ""
        self.starts: list[int] = []
        for word in words:
            self.starts.append(len(self.text) + (1 if self.text else 0))
            self.text = f"{self.text} {word}" if self.text else word
        self.cursor = 0
        self.buffer = b""

    def feed(self, data: bytes) -> list[int]:
        """Indexes (within the chunk) of the words that began in this output."""
        self.buffer += data
        found, end = [], 0
        for match in _HIGHLIGHT.finditer(self.buffer):
            end = match.end()
            token = match.group(1).decode("utf-8", "replace").strip()
            at = self.text.find(token, self.cursor, self.cursor + 200 + len(token)) if token else -1
            if at < 0:
                continue
            self.cursor = at + len(token)
            index = bisect_right(self.starts, at) - 1
            if not found or found[-1] != index:
                found.append(index)
        self.buffer = self.buffer[end:][-4096:]
        return found


class Speaker:
    """Reads words aloud with the system voice, reporting each word as it starts.

    ``on_word(index)`` gets the index into the list given to ``speak``;
    ``on_done()`` runs when the reading reaches the end or fails (see ``error``),
    not after ``stop`` or ``pause``. Both are called from a worker thread: the app
    must marshal them with ``call_from_thread``.

    On macOS ``say --interactive`` reports real word progress. Other engines
    (``espeak-ng``, ``espeak``, ``spd-say``) report nothing, so progress is
    estimated from the rate (words per minute), word length and punctuation, and
    can drift within a chunk; each chunk starts in sync again.

    Text goes to the engine a chunk (about a paragraph) at a time, in a process of
    its own session, so ``stop`` kills it at once. ``pause`` stops and remembers
    the word; ``resume`` starts again from it. Each new ``say`` process takes about
    a second to start, so there is a short gap between chunks on macOS.
    """

    def __init__(
        self,
        on_word: Callable[[int], None],
        on_done: Callable[[], None],
        engine: str | None = None,
        voice: str | None = None,
        chunk_words: int = CHUNK_WORDS,
    ) -> None:
        self.on_word = on_word
        self.on_done = on_done
        self.engine = engine if engine is not None else find_engine()
        self.voice = voice
        self.chunk_words = chunk_words
        self.error = ""
        self.position = 0  # the word being spoken, or where to resume
        self.paused = False
        self._words: list[str] = []
        self._rate: int | None = None
        self._lock = threading.Lock()
        self._run: threading.Event | None = None  # set when the current run is cancelled
        self._proc: subprocess.Popen | None = None

    # -- queries ------------------------------------------------------------

    def available(self) -> bool:
        return self.engine is not None and shutil.which(self.engine) is not None

    @property
    def speaking(self) -> bool:
        return self._run is not None and not self._run.is_set()

    def voices(self) -> list[Voice]:
        """The voices the engine offers (empty if they cannot be listed)."""
        if not self.available():
            return []
        command = {"say": ["say", "-v", "?"], "spd-say": ["spd-say", "-L"]}.get(self.engine, [self.engine, "--voices"])
        try:
            out = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=False).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return parse_voices(self.engine, out)

    # -- control ------------------------------------------------------------

    def speak(self, words: list[str] | str, start_index: int = 0, rate: int | None = None) -> None:
        """Start reading ``words`` (or the words of a text) from ``start_index``."""
        self.stop()
        self._words = words.split() if isinstance(words, str) else list(words)
        self._rate = rate
        self.position = start_index
        self.paused = False
        self.error = ""
        if start_index >= len(self._words):
            self.on_done()
            return
        run = threading.Event()
        self._run = run
        threading.Thread(target=self._work, args=(run, start_index), daemon=True, name="speaker").start()

    def stop(self) -> None:
        """Stop speaking at once."""
        with self._lock:
            run, proc = self._run, self._proc
            self._run = self._proc = None
        if run is not None:
            run.set()
        self.paused = False
        if proc is not None:
            _kill(proc)
        if run is not None and self.engine == "spd-say":
            try:  # the speech daemon keeps talking after its client dies
                subprocess.run(["spd-say", "-C"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
            except (OSError, subprocess.SubprocessError):
                pass

    def pause(self) -> None:
        if self.speaking:
            position = self.position
            self.stop()
            self.position, self.paused = position, True

    def resume(self) -> None:
        if self.paused:
            self.speak(self._words, self.position, self._rate)

    # -- worker -------------------------------------------------------------

    def _report(self, run: threading.Event, index: int) -> None:
        if not run.is_set():
            self.position = index
            self.on_word(index)

    def _work(self, run: threading.Event, start: int) -> None:
        for begin, end in chunks(self._words, start, self.chunk_words):
            words = [_clean(w) for w in self._words[begin:end]]
            try:
                ok = self._speak_chunk(run, begin, words)
            except OSError as exc:
                ok, self.error = False, str(exc)
            if run.is_set():
                return
            if not ok:
                break
        with self._lock:
            if run.is_set():
                return
            run.set()
            self._run = self._proc = None
        self.on_done()

    def _command(self, text: str) -> list[str]:
        rate, voice = self._rate, self.voice
        if self.engine == "say":
            command = ["say", "--interactive=bold"]
            command += ["-v", voice] if voice else []
            command += ["-r", str(rate)] if rate else []
        elif self.engine == "spd-say":
            command = ["spd-say", "-w"]
            command += ["-y", voice] if voice else []
            command += ["-r", str(max(-100, min(100, (rate - DEFAULT_RATE) // 2)))] if rate else []
        else:
            command = [self.engine or "espeak"]
            command += ["-v", voice] if voice else []
            command += ["-s", str(rate)] if rate else []
        return command + ["--", text]

    def _speak_chunk(self, run: threading.Event, begin: int, words: list[str]) -> bool:
        """Speak some words; False if the engine failed."""
        env = dict(os.environ, TERM="xterm", COLUMNS="1000000")  # say: known escapes, one line
        proc = subprocess.Popen(
            self._command(" ".join(words)),
            stdin=subprocess.DEVNULL,  # never the app's terminal
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=env,
        )
        with self._lock:
            if run.is_set():
                _kill(proc)
                return False
            self._proc = proc
        if self.engine == "say":
            progress = SayProgress(words)
            while data := proc.stdout.read1(65536):
                for index in progress.feed(data):
                    self._report(run, begin + index)
            stderr = proc.stderr.read()
        else:
            finished = threading.Event()
            timer = threading.Thread(target=self._estimate, args=(run, finished, begin, words), daemon=True)
            timer.start()
            _out, stderr = proc.communicate()
            finished.set()
        code = proc.wait()
        if code != 0 and not run.is_set():
            self.error = stderr.decode("utf-8", "replace").strip() or f"{self.engine} exited with {code}"
            return False
        return True

    def _estimate(self, run: threading.Event, finished: threading.Event, begin: int, words: list[str]) -> None:
        """Report words by timing, since the engine does not say where it is."""
        from lectern.aids import reading_time

        rate = self._rate or DEFAULT_RATE
        wait = START_DELAY
        for index, word in enumerate(words):
            if finished.wait(wait) or run.is_set():
                return
            self._report(run, begin + index)
            wait = reading_time(word, rate) / 0.9  # reading_time is tuned for silent reading


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


_SAY_VOICE = re.compile(r"^(.+?)\s+([a-z]{2,3}[_-][A-Za-z0-9]+)\s+#")


def parse_voices(engine: str, out: str) -> list[Voice]:
    """Voices from the listing that ``say -v ?``, ``espeak-ng --voices`` or ``spd-say -L`` prints."""
    voices = []
    for line in out.splitlines():
        if engine == "say":
            if match := _SAY_VOICE.match(line):
                voices.append(Voice(match.group(1).strip(), match.group(2), engine))
        elif engine == "spd-say":
            fields = line.split()
            if len(fields) >= 2 and fields[0] != "NAME":
                voices.append(Voice(fields[0], fields[1], engine))
        else:  # Pty Language Age/Gender VoiceName File Other Languages
            fields = line.split()
            if len(fields) >= 4 and fields[0].isdigit():
                voices.append(Voice(fields[1], fields[1], engine))  # -v takes the language code
    return voices
