import io
import threading

import httpx
import pytest

from lectern import lookup

FORM = (
    '<span class="form-of-definition use-with-mention">present participle of '
    '<span class="form-of-definition-link"><i class="Latn mention" lang="en">'
    '<a rel="mw:WikiLink" href="/wiki/run#English" title="run">run</a></i></span></span>'
)
PAGES = {
    "running": {
        "en": [
            {"partOfSpeech": "Verb", "language": "English", "definitions": [{"definition": FORM}]},
            {
                "partOfSpeech": "Adjective",
                "language": "English",
                "definitions": [
                    {"definition": ""},
                    {"definition": 'Present, <a href="/wiki/current">current</a>.', "parsedExamples": [{"example": "<b>running</b> month"}]},
                ],
            },
        ]
    },
    "run": {
        "en": [
            {"partOfSpeech": "Symbol", "language": "Translingual", "definitions": [{"definition": "ISO code"}]},
            {
                "partOfSpeech": "Verb",
                "language": "English",
                "definitions": [
                    {"definition": "To move swiftly.\n<ol><li>To move on foot.</li></ol>", "examples": ["shared"]},
                    {"definition": "To move on foot.", "examples": ["<b>Run</b>, and you might catch it&#33;"]},
                ],
            },
        ],
        "fr": [{"partOfSpeech": "Noun", "language": "French", "definitions": [{"definition": "not this"}]}],
    },
    "Running": {"en": [{"partOfSpeech": "Proper noun", "language": "English", "definitions": [{"definition": "A surname."}]}]},
    "chat": {"fr": [{"partOfSpeech": "Noun", "language": "French", "definitions": [{"definition": "cat"}]}]},
}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setattr(lookup, "_memory", {})
    asked = []

    def handler(request):
        title = request.url.path.rsplit("/", 1)[1]
        asked.append(title)
        if title in PAGES:
            return httpx.Response(200, json=PAGES[title])
        return httpx.Response(404, json={"status": 404, "type": "Internal error"})

    return httpx.Client(transport=httpx.MockTransport(handler)), asked


def test_define_follows_the_lemma(server):
    http, asked = server
    found = lookup.define(http, "running")
    assert found.word == "running" and found.lemma == "run"
    assert found.url == "https://en.wiktionary.org/wiki/running#English"
    assert [(e.word, e.part_of_speech) for e in found.entries] == [("running", "Verb"), ("running", "Adjective"), ("run", "Verb")]
    assert found.entries[0].senses[0].text == "present participle of run"
    assert found.entries[1].senses == (lookup.Sense("Present, current.", "running month"),)
    # A parent sense keeps its own words only; the examples belong to its sub-senses.
    assert found.entries[2].senses == (lookup.Sense("To move swiftly."), lookup.Sense("To move on foot.", "Run, and you might catch it!"))
    assert asked == ["running", "run"]


def test_define_caches_and_tries_other_forms(server):
    http, asked = server
    assert lookup.define(http, "“Running,”").word == "running"  # the proper noun alone is not enough
    assert lookup.define(http, "“Running,”") is not None
    lookup._memory.clear()
    lookup.define(http, "“Running,”")  # from the disk cache: no new requests
    assert asked == ["Running", "running", "run"]
    assert lookup.define(http, "xyzzy") is None
    assert lookup.define(http, "chat") is None  # no English entry
    assert lookup.define(http, "chat", "fr").entries[0].senses[0].text == "cat"


def test_define_raises_on_server_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setattr(lookup, "_memory", {})
    http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    with pytest.raises(httpx.HTTPStatusError):
        lookup.define(http, "word")


def test_render(server):
    http, _ = server
    text = lookup.render(lookup.define(http, "running")).plain
    assert text.startswith("running  (see also run)\n")
    assert " 1. present participle of run" in text
    assert "“running month”" in text and "run Verb" in text
    assert text.endswith("Wiktionary · CC BY-SA 4.0\nhttps://en.wiktionary.org/wiki/running#English")


# -- reading aloud ------------------------------------------------------------


def test_chunks_end_at_sentences():
    words = "One two. Three four five. Six seven eight nine ten eleven".split()
    assert lookup.chunks(words, 0, size=2) == [(0, 2), (2, 5), (5, 9), (9, 11)]
    assert lookup.chunks(words, 3, size=50) == [(3, 11)]


def frame(words, index):
    line = " ".join(f"\x1b[1m{w}\x1b(B\x1b[m" if i == index else w for i, w in enumerate(words))
    return ("\r\x1b[M" + line).encode()


def test_say_progress_follows_highlights():
    words = ["-dash", "well-known", "U.S.A.", "don't", "end."]
    progress = lookup.SayProgress(words)
    out = b"\x1b[?25l" + frame(words, 0).replace(b"-dash", b"dash")
    for i in range(1, 5):
        out += frame(words, i)
    found = []
    for k in range(0, len(out), 7):  # split anywhere, even inside escapes
        found += progress.feed(out[k : k + 7])
    assert found == [0, 1, 2, 3, 4]


def test_say_progress_with_repeated_words():
    words = "the cat and the hat".split()
    progress = lookup.SayProgress(words)
    assert progress.feed(b"".join(frame(words, i) for i in range(5))) == [0, 1, 2, 3, 4]


class FakePopen:
    calls: list = []

    def __init__(self, command, **kwargs):
        FakePopen.calls.append((command, kwargs))
        self.pid = 4242
        words = command[-1].split()
        self.stdout = io.BufferedReader(io.BytesIO(b"".join(frame(words, i) for i in range(len(words)))))
        self.stderr = io.BytesIO(b"")

    def wait(self):
        return 0

    def communicate(self):
        return b"", b""


def test_speaker_with_say(monkeypatch):
    FakePopen.calls = []
    monkeypatch.setattr(lookup.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(lookup.shutil, "which", lambda name: "/usr/bin/" + name)
    seen, done = [], threading.Event()
    speaker = lookup.Speaker(seen.append, done.set, engine="say", voice="Alex", chunk_words=2)
    speaker.speak("Zero one. Two three. Four", 1, rate=250)
    assert done.wait(5)
    assert seen == [1, 2, 3, 4] and speaker.error == ""
    commands = [c for c, _ in FakePopen.calls]
    assert commands == [
        ["say", "--interactive=bold", "-v", "Alex", "-r", "250", "--", "one. Two three."],
        ["say", "--interactive=bold", "-v", "Alex", "-r", "250", "--", "Four"],
    ]
    kwargs = FakePopen.calls[0][1]
    assert kwargs["stdin"] is lookup.subprocess.DEVNULL and kwargs["start_new_session"]
    assert kwargs["env"]["TERM"] == "xterm"


def test_speaker_estimates_without_progress(monkeypatch):
    FakePopen.calls = []
    monkeypatch.setattr(lookup.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(lookup, "START_DELAY", 0.0)
    seen, done = [], threading.Event()
    speaker = lookup.Speaker(seen.append, done.set, engine="espeak-ng")
    speaker.speak(["a", "b"], rate=170)
    assert done.wait(5)
    # The fake engine finishes at once, so the estimate may not get far.
    assert seen in ([], [0], [0, 1])
    assert FakePopen.calls[0][0] == ["espeak-ng", "-s", "170", "--", "a b"]


def test_speaker_reports_failure(monkeypatch):
    def missing(command, **kwargs):
        raise FileNotFoundError("no say")

    monkeypatch.setattr(lookup.subprocess, "Popen", missing)
    done = threading.Event()
    speaker = lookup.Speaker(lambda i: None, done.set, engine="say")
    speaker.speak("hello")
    assert done.wait(5) and speaker.error == "no say"


def test_stop_and_pause(monkeypatch):
    started, release = threading.Event(), threading.Event()
    killed = []

    class Slow(FakePopen):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            self.stdout = self

        def read1(self, size):
            started.set()
            release.wait(5)
            return b""

    monkeypatch.setattr(lookup.subprocess, "Popen", Slow)
    monkeypatch.setattr(lookup.os, "killpg", lambda pid, sig: (killed.append(pid), release.set()))
    done = threading.Event()
    speaker = lookup.Speaker(lambda i: None, done.set, engine="say")
    speaker.speak("one two three", 1)
    assert started.wait(5) and speaker.speaking
    speaker.pause()
    assert killed == [4242] and speaker.paused and speaker.position == 1 and not speaker.speaking
    assert not done.wait(0.2)  # stopping is not finishing


def test_parse_voices():
    say = "Albert              en_US    # Hello! My name is Albert.\nEddy (English (US)) en_US    # Hello!\n"
    assert [(v.name, v.language) for v in lookup.parse_voices("say", say)] == [("Albert", "en_US"), ("Eddy (English (US))", "en_US")]
    espeak = "Pty Language       Age/Gender VoiceName          File                 Other Languages\n 5  af              --/M      Afrikaans          gmw/af\n"
    assert [v.name for v in lookup.parse_voices("espeak-ng", espeak)] == ["af"]
    spd = "NAME LANGUAGE VARIANT\nAnna de none\n"
    assert [v.name for v in lookup.parse_voices("spd-say", spd)] == ["Anna"]
