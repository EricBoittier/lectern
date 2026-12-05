import json

import httpx
import pytest

from lectern import code, documents, github, huggingface, net, paths, sources, text
from lectern.app import BookList, LecternApp, ReaderScreen
from lectern.bookview import BookView

DIFF = """diff --git a/src/a.py b/src/a.py
index 1..2 100644
--- a/src/a.py
+++ b/src/a.py
@@ -1,3 +1,3 @@ def f():
 same $$ \\(x\\)

-old = "a"
+new = "b"
diff --git a/img.png b/img.png
new file mode 100644
Binary files /dev/null and b/img.png differ
"""


@pytest.fixture
def api(monkeypatch):
    """Answer gh calls from a table; records the paths asked for."""

    def install(answers):
        asked = []

        def gh(path, accept="application/vnd.github+json", tick=None, **fields):
            asked.append((path, accept, fields))
            for key in ((path, accept), path):
                if key in answers:
                    value = answers[key]
                    return value if isinstance(value, str) else json.dumps(value)
            raise net.BookNotAvailable(path)

        monkeypatch.setattr(github, "_gh", gh)
        return asked

    return install


def event(kind, **payload):
    return {"type": kind, "actor": {"login": "ann"}, "repo": {"name": "o/r"}, "created_at": "2026-12-01T10:00:00Z", "payload": payload}


def test_feed(api):
    events = [
        event("PullRequestEvent", action="opened", number=5, pull_request={"number": 5, "title": "Fix"}),
        event("IssueCommentEvent", action="created", issue={"number": 7, "title": "Bug"}, comment={"body": "hm"}),
        event("IssueCommentEvent", action="created", issue={"number": 5, "title": "Fix", "pull_request": {}, "x": 1} | {"pull_request": {"url": "u"}}, comment={"body": "ok"}),
        event("PushEvent", ref="refs/heads/main", before="a" * 40, head="b" * 40), event("WatchEvent", action="started"),
        event("CreateEvent", ref_type="branch"), event("ReleaseEvent", release={"tag_name": "v1", "name": "One"}), event("MemberEvent"),
    ]
    asked = api({"user": {"login": "me"}, "users/me/received_events": events})
    books = sources.search("github", "")
    assert [b.key for b in books] == ["pr:o/r#5", "issue:o/r#7", f"compare:o/r:{'a' * 40}...{'b' * 40}", "repo:o/r", "release:o/r:v1"]
    assert books[0].subjects == "ann opened a pull request" and books[0].url == "https://github.com/o/r/pull/5"
    assert asked[1][0] == "users/me/received_events"


def test_repository_browsing(api):
    contents = [
        {"type": "file", "name": "b.py", "path": "b.py", "size": 2000}, {"type": "dir", "name": "src", "path": "src"},
    ]
    api({"repos/o/r/contents/": contents, "repos/o/r/contents/src": contents[:1], "repos/o/r/pulls": [{"number": 3, "title": "T", "state": "open"}]})
    books = sources.search("github", "o/r")
    assert [b.key for b in books] == ["repo:o/r", "list:o/r:pr", "list:o/r:issue", "list:o/r:commit", "list:o/r:release", "dir:o/r:src", "file:o/r:b.py"]
    assert github.listing("dir:o/r:src") == "o/r/src" and github.listing("list:o/r:pr") == "o/r kind:pr"
    assert [b.key for b in sources.search("github", "o/r/src")] == ["file:o/r:b.py"]
    assert [b.key for b in sources.search("github", "o/r kind:pr")] == ["pr:o/r#3"]


def test_search_filters(api):
    asked = api({"search/issues": {"items": [{"number": 1, "title": "x", "repository_url": "https://api.github.com/repos/o/r"}]}, "search/repositories": {"items": []}})
    (book,) = sources.search("github", 'memory "dead lock" -wip kind:issue date:2024 sort:new')
    assert book.key == "issue:o/r#1"
    assert asked[0][2]["q"] == 'memory "dead lock" NOT wip updated:2024-01-01..2024-12-31 is:issue' and asked[0][2]["sort"] == "updated"
    sources.search("github", "author:psf requests lang:python")
    assert asked[1][2]["q"] == "requests user:psf language:python"


def test_pull_request_text(api):
    api({
        "repos/o/r/issues/5": {"title": "Fix", "state": "closed", "user": {"login": "ann"}, "created_at": "2026-01-02", "body_html": "<p>Why</p>", "comments": 1, "pull_request": {"merged_at": "x"}},
        ("repos/o/r/pulls/5", github.DIFF): DIFF,
        "repos/o/r/issues/5/comments": [{"user": {"login": "bob"}, "created_at": "2", "body_html": "<p>Looks good</p>"}],
        "repos/o/r/pulls/5/reviews": [], "repos/o/r/pulls/5/comments": [{"user": {"login": "cy"}, "created_at": "1", "path": "src/a.py", "body_html": "<p>Hm</p>"}],
    })
    content = github.fetch_text("pr:o/r#5")
    assert code.language(content) == "diff"
    paras = text.paragraphs(content)
    assert paras[0] == "Fix  (o/r#5)" and "merged · by ann" in paras[1] and paras[2] == "2 files changed, +1 −1"
    assert paras.index("▸ cy, 1 on src/a.py") < paras.index("▸ bob, 2")
    assert "■ src/a.py  (+1 −1)" in paras and "■ img.png  (+0 −0)" in paras
    assert any("same $$ \\(x\\)" in para for para in paras)  # code is not mathematics
    assert [paras[i] for i in text.headings(paras) if paras[i].startswith("■")] == ["■ src/a.py  (+1 −1)", "■ img.png  (+0 −0)"]
    styler = code.Styler("diff", paras, {k: "red" if k == "removed" else "green" for k in code.palette(dict.fromkeys(("success", "error", "secondary", "primary", "warning", "accent"), "#000000"))})
    changed = next(i for i, para in enumerate(paras) if "-old" in para)
    assert [(paras[changed][a:b], s.color.name) for a, b, s in styler.spans(changed)] == [('  -old = "a"', "red"), ('  +new = "b"', "green")]
    assert styler.spans(0) == []


def test_file_text_keeps_its_lines(api):
    source = "def f():\n\treturn 1\n\n\nx = 2\n"
    api({("repos/o/r/contents/a.py", "application/vnd.github.raw"): source, ("repos/o/r/contents/b.bin", "application/vnd.github.raw"): "a\0b"})
    content = github.fetch_text("file:o/r:a.py")
    assert code.language(content) == "python"
    assert text.paragraphs(content) == ["a.py", "  def f():\n      return 1", "  x = 2"]
    with pytest.raises(net.BookNotAvailable):
        github.fetch_text("file:o/r:b.bin")


def test_gh_only_ever_gets(monkeypatch):
    commands = []

    class Process:
        returncode = 1

        def __init__(self, words, **kwargs):
            commands.append(words)

        def communicate(self, timeout=None):
            return b"", b"gh: To get started with GitHub CLI, please run:  gh auth login"

        def poll(self):
            return 1

    monkeypatch.setattr(github.shutil, "which", lambda name: "/bin/gh")
    monkeypatch.setattr(github.subprocess, "Popen", Process)
    with pytest.raises(github.GitHubError, match="gh auth login"):
        github._gh("user", q="x")
    assert commands[0][:4] == ["gh", "api", "--method", "GET"]
    monkeypatch.setattr(github.shutil, "which", lambda name: None)
    with pytest.raises(github.GitHubError, match="not installed"):
        github._gh("user")


@pytest.mark.parametrize("value, expected", [
    ("https://github.com/o/r", ("github", "repo:o/r")), ("github.com/o/r/pull/5/files", ("github", "pr:o/r#5")),
    ("https://github.com/o/r/commit/abc", ("github", "commit:o/r@abc")), ("https://github.com/o/r/blob/main/a/b.py", ("github", "file:o/r:a/b.py")),
    ("https://github.com/features", None), ("https://huggingface.co/papers/2401.00096", ("arxiv", "2401.00096")),
    ("https://huggingface.co/datasets/a/b", ("hf", "dataset:a/b")), ("https://huggingface.co/a/b", ("hf", "model:a/b")),
    ("https://huggingface.co/docs/hub", None),
])
def test_recognise(value, expected):
    assert sources.recognise(value) == expected


def test_web_urls():
    for key, url in (("repo:o/r", "o/r"), ("file:o/r:a/b.py", "o/r/blob/HEAD/a/b.py"), ("commit:o/r@abc", "o/r/commit/abc"), ("issue:o/r#1", "o/r/issues/1")):
        assert github.web_url(key) == f"https://github.com/{url}"
    assert huggingface.web_url("dataset:a/b") == "https://huggingface.co/datasets/a/b"


def test_hugging_face():
    def handler(request):
        path = request.url.path
        if path.startswith("/api/papers"):
            return httpx.Response(200, json=[{"paper": {"id": "2401.00096", "title": "P", "summary": "S"}}])
        if path in ("/api/models", "/api/datasets", "/api/spaces"):
            return httpx.Response(200, json=[{"id": f"a/{path[5:]}", "likes": 3}])
        if path == "/api/models/a/b":
            return httpx.Response(200, json={"id": "a/b", "tags": ["x", "license:mit", "region:us"], "siblings": [{"rfilename": "w.bin"}]})
        if path == "/a/b/raw/main/README.md":
            return httpx.Response(200, text="---\nlicense: mit\n---\n# Card\n\nSome *text*.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```py\nx = 1\n```\n")
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert [b.key for b in huggingface.search(http, "mace")] == ["model:a/models", "dataset:a/datasets", "2401.00096", "space:a/spaces"]
    assert [b.source for b in huggingface.search(http, "mace kind:paper")] == ["arxiv"]
    content = huggingface.fetch_text(http, "model:a/b")
    assert "CARD\n\nSome text." in content and "1 | 2" in content and "  x = 1" in content and "license: mit" not in content and "  w.bin" in content
    with pytest.raises(net.BookNotAvailable):
        huggingface.fetch_text(http, "model:../../x/y/z")


def test_markdown_document():
    document = net.Document(b"# Hi\n\n- one\n- two\n", "text/plain", "", "https://x.example/a.md")
    assert documents.extract(document).content == "HI\n\n  • one\n  • two\n"


async def test_walking_a_repository(catalog, tmp_path, monkeypatch, api):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    api({
        "search/repositories": {"items": [{"full_name": "o/r", "stargazers_count": 1}]},
        "repos/o/r/contents/": [{"type": "dir", "name": "src", "path": "src"}],
        "repos/o/r/contents/src": [{"type": "file", "name": "a.py", "path": "src/a.py", "size": 9}],
        ("repos/o/r/contents/src/a.py", "application/vnd.github.raw"): "x = 'hello'\n",
    })
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(120, 30)) as pilot:
        while app.screen.source != "code":
            await pilot.press("ctrl+t")
            await pilot.pause(0.05)
        await pilot.press("slash", *"thing", "enter")
        await pilot.pause(0.5)
        await pilot.press("enter")  # into the repository
        await pilot.pause(0.5)
        results = app.screen.query_one(BookList)
        results.highlighted = len(results.books) - 1
        await pilot.press("enter")  # into src
        await pilot.pause(0.5)
        assert [b.title for b in results.books] == ["a.py"]
        await pilot.press("enter")
        await pilot.pause(0.6)
        assert isinstance(app.screen, ReaderScreen)
        view = app.screen.query_one(BookView)
        assert view.paras[1] == "  x = 'hello'" and view.styler.spans(1)
        await pilot.press("q")
        await pilot.pause(0.2)
        await pilot.press("backspace", "backspace")
        await pilot.pause(0.5)
        assert [b.key for b in results.books] == ["repo:o/r"]
