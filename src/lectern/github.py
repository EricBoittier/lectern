"""GitHub through the ``gh`` command, which keeps the login to itself.

Only GET requests are made. In the search box:

    (nothing)               what the people and projects you follow do
    words                   repositories; kind:pr, issue, user or commit for others
    owner/name              a repository: README, pulls, issues, commits, files
    owner/name/some/path    a folder of it
    owner/name kind:pr      its pull requests (or issue, commit, release)
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from urllib.parse import quote

from lectern import activity, code, documents
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable
from lectern.query import Query
from lectern.remote import SEARCH_LIMIT, Tick, make_book, no_tick

TIMEOUT = 45.0
MAX_DIFF = 3_000_000
REPO = r"[A-Za-z0-9][\w.-]*/[\w.-]+"
DIFF = "application/vnd.github.diff"
HTML = "application/vnd.github.html"
FULL = "application/vnd.github.full+json"


class GitHubError(Exception):
    """gh could not answer; the message is for the user."""


def _gh(path: str, accept: str = "application/vnd.github+json", tick: Tick = no_tick, **fields: str) -> str:
    """GET an API path with the user's login."""
    if not shutil.which("gh"):
        raise GitHubError("the gh command is not installed (https://cli.github.com)")
    words = ["gh", "api", "--method", "GET", "-H", f"Accept: {accept}", path]
    for name, value in fields.items():
        words += ["-f", f"{name}={value}"]
    activity.report("waiting for github.com")
    process = subprocess.Popen(words, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    end = time.monotonic() + TIMEOUT
    try:
        while True:
            try:
                out, err = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                tick()
                if time.monotonic() > end:
                    raise GitHubError("github.com did not answer in time") from None
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    if process.returncode:
        message = err.decode("utf-8", "replace").strip().split("\n")[0]
        if "HTTP 404" in message:
            raise BookNotAvailable(path)
        if "auth login" in err.decode("utf-8", "replace") or "HTTP 401" in message:
            raise GitHubError("not logged in: run gh auth login")
        raise GitHubError(message.removeprefix("gh: ") or "gh failed")
    return out.decode("utf-8", "replace")


def _json(path: str, accept: str = "application/vnd.github+json", tick: Tick = no_tick, **fields: str):
    return json.loads(_gh(path, accept, tick, **fields))


def _book(key: str, title: str, **fields: str) -> Book:
    return make_book("github", key, title, **fields)


def _html(value: str | None) -> str:
    return documents.fragment_text(value).strip() if value else ""


# -- lists -----------------------------------------------------------------


def search(query: Query | str, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    raw = re.sub(r"\bkind:\S*", "", query.raw).strip()
    inside = re.fullmatch(rf"({REPO})(?:/(.*))?", raw)
    if inside:
        return _unique(_repository(inside.group(1), (inside.group(2) or "").strip("/"), query.kind, tick))
    if query.empty and not query.kind:
        return _unique(_feed(tick))
    return _unique(_search(query, tick))


def _unique(books: list[Book]) -> list[Book]:
    return list({book.id: book for book in books}.values())


def _feed(tick: Tick) -> list[Book]:
    login = _json("user", tick=tick)["login"]
    events = _json(f"users/{quote(login)}/received_events", tick=tick, per_page="100")
    books: dict[str, Book] = {}
    for event in events:
        book = event_book(event)
        if book:
            books.setdefault(book.key, book)  # the latest event stands for the rest
    return list(books.values())


def event_book(event: dict) -> Book | None:
    """What an event of the feed is about."""
    repo, actor = event["repo"]["name"], event["actor"]["login"]
    payload, kind = event.get("payload") or {}, event["type"]
    action = payload.get("action", "")
    common = {"authors": actor, "issued": (event.get("created_at") or "")[:10], "bookshelves": repo}

    def about(thing: dict, what: str, verb: str) -> Book:
        pull = what == "pr" or bool(thing.get("pull_request"))
        number = thing.get("number")
        title = thing.get("title") or f"{'Pull request' if pull else 'Issue'} #{number}"
        return _book(
            f"{'pr' if pull else 'issue'}:{repo}#{number}", f"{title}  ({repo}#{number})", subjects=f"{actor} {verb}",
            summary=((payload.get("comment") or payload.get("review") or thing).get("body") or "")[:2000], **common,
        )

    if kind in ("PullRequestEvent", "PullRequestReviewEvent", "PullRequestReviewCommentEvent"):
        verb = {"PullRequestEvent": f"{action} a pull request", "PullRequestReviewEvent": "reviewed"}.get(kind, "commented on the changes")
        return about({"number": payload.get("number")} | (payload.get("pull_request") or {}), "pr", verb)
    if kind in ("IssuesEvent", "IssueCommentEvent"):
        return about(payload.get("issue") or {}, "issue", f"{action} an issue" if kind == "IssuesEvent" else "commented")
    if kind == "PushEvent" and payload.get("head"):
        branch = (payload.get("ref") or "").removeprefix("refs/heads/")
        before = payload.get("before") or ""
        key = f"compare:{repo}:{before}...{payload['head']}" if before.strip("0") else f"commit:{repo}@{payload['head']}"
        messages = "\n".join(commit.get("message", "").split("\n")[0] for commit in payload.get("commits") or [])
        return _book(key, f"Push to {branch}  ({repo})", subjects=f"{actor} pushed", summary=messages, **common)
    if kind == "ReleaseEvent":
        release = payload.get("release") or {}
        return _book(
            f"release:{repo}:{release.get('tag_name')}", f"{release.get('name') or release.get('tag_name')}  ({repo})",
            subjects=f"{actor} released", summary=(release.get("body") or "")[:2000], **common,
        )
    verb = {"WatchEvent": "starred", "ForkEvent": "forked", "PublicEvent": "published", "CreateEvent": "created"}.get(kind)
    if not verb or kind == "CreateEvent" and payload.get("ref_type") != "repository":
        return None
    return _book(f"repo:{repo}", repo, subjects=f"{actor} {verb} this", **(common | {"authors": ""}))


def _repo_book(repo: dict) -> Book:
    facts = [f"★ {repo.get('stargazers_count', 0):,}", repo.get("language") or "", "private" if repo.get("private") else "", "archived" if repo.get("archived") else ""]
    return _book(
        f"repo:{repo['full_name']}", repo["full_name"], subjects=" · ".join(filter(None, facts)),
        issued=(repo.get("pushed_at") or "")[:10], summary=repo.get("description") or "", authors=(repo.get("description") or "")[:120],
    )


def _issue_book(repo: str, item: dict, pull: bool) -> Book:
    state = "draft" if item.get("draft") else item.get("state", "")
    labels = ", ".join(label["name"] for label in item.get("labels") or [])
    return _book(
        f"{'pr' if pull else 'issue'}:{repo}#{item['number']}", f"#{item['number']} {item['title']}", authors=(item.get("user") or {}).get("login", ""),
        subjects=" · ".join(filter(None, [state, labels])), issued=(item.get("updated_at") or "")[:10], bookshelves=repo,
        summary=(item.get("body") or "")[:3000],
    )


def _commit_book(repo: str, item: dict) -> Book:
    commit = item["commit"]
    return _book(
        f"commit:{repo}@{item['sha']}", commit["message"].split("\n")[0], authors=(commit.get("author") or {}).get("name", ""),
        issued=((commit.get("author") or {}).get("date") or "")[:10], bookshelves=repo, subjects=item["sha"][:8], summary=commit["message"],
    )


def _repository(repo: str, path: str, kind: str, tick: Tick) -> list[Book]:
    base, per_page = f"repos/{repo}", str(SEARCH_LIMIT)
    if kind in ("pr", "prs", "pull", "pulls"):
        return [_issue_book(repo, item, True) for item in _json(f"{base}/pulls", tick=tick, per_page=per_page, state="all", sort="updated", direction="desc")]
    if kind in ("issue", "issues"):
        items = _json(f"{base}/issues", tick=tick, per_page=per_page, state="all", sort="updated")
        return [_issue_book(repo, item, False) for item in items if not item.get("pull_request")]
    if kind in ("commit", "commits"):
        fields = {"per_page": per_page} | ({"path": path} if path else {})
        return [_commit_book(repo, item) for item in _json(f"{base}/commits", tick=tick, **fields)]
    if kind in ("release", "releases"):
        return [
            _book(
                f"release:{repo}:{item['tag_name']}", item.get("name") or item["tag_name"], issued=(item.get("published_at") or "")[:10],
                summary=(item.get("body") or "")[:3000], bookshelves=repo,
            )
            for item in _json(f"{base}/releases", tick=tick, per_page=per_page)
        ]
    items = _json(f"{base}/contents/{quote(path)}", tick=tick)
    if isinstance(items, dict):  # a file
        return [_file_book(repo, items)]
    items.sort(key=lambda item: (item["type"] != "dir", item["name"].lower()))
    books = []
    if not path:
        books = [_book(f"repo:{repo}", "README", subjects=repo)] + [
            _book(f"list:{repo}:{name}", f"▸ {title}", subjects=repo)
            for name, title in (("pr", "Pull requests"), ("issue", "Issues"), ("commit", "Commits"), ("release", "Releases"))
        ]
    return books + [_file_book(repo, item) for item in items]


def _file_book(repo: str, item: dict) -> Book:
    if item["type"] == "dir":
        return _book(f"dir:{repo}:{item['path']}", f"▸ {item['name']}/", subjects=repo)
    return _book(f"file:{repo}:{item['path']}", item["name"], subjects=activity.size(item.get("size") or 0), bookshelves=repo)


def _search(query: Query, tick: Tick) -> list[Book]:
    words = [("NOT " if t.negated else "") + (f'"{t.text}"' if t.phrase else t.text) for t in query.terms if t.field != "author"]
    words += [f"user:{t.text}" for t in query.positive if t.field == "author"]
    if query.language:
        words.append(f"language:{query.language}")
    kind = query.kind.rstrip("s")
    if query.dated:
        first, last = query.span
        name = {"issue": "updated", "pr": "updated", "commit": "committer-date", "user": "created"}.get(kind, "pushed")
        words.append(f"{name}:{first.isoformat()}..{last.isoformat()}")
    fields = {"per_page": str(SEARCH_LIMIT)}
    if query.sort in ("new", "old") and kind != "user":
        fields |= {"sort": "committer-date" if kind == "commit" else "updated", "order": "desc" if query.sort == "new" else "asc"}
    if kind in ("issue", "pr", "pull"):
        pull = kind != "issue"
        words.append("is:pr" if pull else "is:issue")
        items = _json("search/issues", tick=tick, q=" ".join(words), **fields)["items"]
        books = []
        for item in items:
            repo = item["repository_url"].partition("/repos/")[2]
            books.append(_issue_book(repo, item | {"title": f"{item['title']}  ({repo})"}, pull))
        return books
    if kind == "commit":
        items = _json("search/commits", tick=tick, q=" ".join(words), **fields)["items"]
        return [_commit_book(item["repository"]["full_name"], item) for item in items]
    if kind == "user":
        items = _json("search/users", tick=tick, q=" ".join(words), **fields)["items"]
        return [_book(f"user:{item['login']}", f"▸ {item['login']}", subjects=item.get("type", "")) for item in items]
    return [_repo_book(item) for item in _json("search/repositories", tick=tick, q=" ".join(words) or "stars:>1000", **fields)["items"]]


def listing(key: str) -> str | None:
    """The search that lists what a folder-like entry holds."""
    kind, _, rest = key.partition(":")
    if kind == "dir":
        repo, _, path = rest.partition(":")
        return f"{repo}/{path}"
    if kind == "list":
        repo, _, name = rest.partition(":")
        return f"{repo} kind:{name}"
    if kind == "user":
        return f"author:{rest} sort:new"
    return None


# -- texts -----------------------------------------------------------------


def fetch_text(key: str, tick: Tick = no_tick, brief: bool = False) -> str:
    """The text of an entry; ``brief`` leaves out what a preview can do without."""
    kind, _, rest = key.partition(":")
    if kind == "repo":
        return _readme(rest, tick, brief)
    if kind in ("pr", "issue"):
        repo, _, number = rest.partition("#")
        return _discussion(repo, number, kind == "pr", tick, brief)
    if kind == "commit":
        repo, _, sha = rest.partition("@")
        return _commit(repo, sha, tick)
    if kind == "compare":
        repo, _, span = rest.partition(":")
        return _compare(repo, span, tick)
    if kind == "release":
        repo, _, tag = rest.partition(":")
        item = _json(f"repos/{repo}/releases/tags/{quote(tag, safe='')}", FULL, tick)
        return f"{item.get('name') or tag}\n\n{repo} · {(item.get('published_at') or '')[:10]}\n\n{_html(item.get('body_html'))}\n"
    if kind == "file":
        repo, _, path = rest.partition(":")
        return _file(repo, path, tick)
    raise BookNotAvailable(key)


def _readme(repo: str, tick: Tick, brief: bool) -> str:
    info = _json(f"repos/{repo}", tick=tick)
    facts = [
        f"★ {info.get('stargazers_count', 0):,}", f"{info.get('forks_count', 0):,} forks", f"{info.get('open_issues_count', 0):,} open issues",
        info.get("language"), (info.get("license") or {}).get("spdx_id"), "archived" if info.get("archived") else "",
        f"pushed {(info.get('pushed_at') or '')[:10]}",
    ]
    parts = [repo, info.get("description") or "", " · ".join(filter(None, facts)), info.get("homepage") or ""]
    if info.get("topics"):
        parts.append(", ".join(info["topics"]))
    try:
        parts.append(_html(_gh(f"repos/{repo}/readme", HTML, tick)))
    except BookNotAvailable:
        parts.append("[There is no README.]")
    if not brief:
        tree = _json(f"repos/{repo}/git/trees/{quote(info['default_branch'], safe='')}", tick=tick, recursive="1")
        names = [item["path"] for item in tree.get("tree", []) if item["type"] == "blob"]
        shown = "\n".join(f"  {name}" for name in names[:600])
        if names:
            parts.append(f"FILES ({len(names)}{'+' if tree.get('truncated') else ''})\n\n{shown}")
    return "\n\n".join(part for part in parts if part) + "\n"


def _discussion(repo: str, number: str, pull: bool, tick: Tick, brief: bool) -> str:
    item = _json(f"repos/{repo}/issues/{number}", FULL, tick)
    state = item.get("state", "")
    if pull and ((item.get("pull_request") or {}).get("merged_at")):
        state = "merged"
    head = f"{state} · by {(item.get('user') or {}).get('login', '?')} · {(item.get('created_at') or '')[:10]}"
    parts = [f"{item['title']}  ({repo}#{number})", head, _html(item.get("body_html")) or "[No description.]"]
    diff = ""
    if pull:
        diff = _gh(f"repos/{repo}/pulls/{number}", DIFF, tick)[:MAX_DIFF]
        parts.insert(2, code.diff_summary(diff))
    if brief:
        return "\n\n".join(parts)
    comments = _json(f"repos/{repo}/issues/{number}/comments", FULL, tick, per_page="100") if item.get("comments") else []
    if pull:
        comments += [c for c in _json(f"repos/{repo}/pulls/{number}/reviews", FULL, tick, per_page="100") if c.get("body_html")]
        comments += _json(f"repos/{repo}/pulls/{number}/comments", FULL, tick, per_page="100")
    comments.sort(key=lambda c: c.get("created_at") or c.get("submitted_at") or "")
    if comments:
        parts.append(f"COMMENTS ({len(comments)})")
    for comment in comments:
        where = f" on {comment['path']}" if comment.get("path") else ""
        when = (comment.get("created_at") or comment.get("submitted_at") or "")[:10]
        parts.append(f"▸ {(comment.get('user') or {}).get('login', '?')}, {when}{where}")
        parts.append(_html(comment.get("body_html")))
    if diff:
        parts += ["CHANGES", code.format_diff(diff)]
    content = "\n\n".join(part for part in parts if part) + "\n"
    return code.wrap(content, "diff") if pull else content


def _commit(repo: str, sha: str, tick: Tick) -> str:
    item = _json(f"repos/{repo}/commits/{sha}", tick=tick)
    diff = _gh(f"repos/{repo}/commits/{sha}", DIFF, tick)[:MAX_DIFF]
    author = item["commit"].get("author") or {}
    parts = [item["commit"]["message"], f"{repo} · {item['sha'][:10]} · {author.get('name', '?')} · {(author.get('date') or '')[:10]}"]
    return code.wrap("\n\n".join([*parts, code.diff_summary(diff), code.format_diff(diff)]) + "\n", "diff")


def _compare(repo: str, span: str, tick: Tick) -> str:
    item = _json(f"repos/{repo}/compare/{span}", tick=tick)
    diff = _gh(f"repos/{repo}/compare/{span}", DIFF, tick)[:MAX_DIFF]
    messages = "\n".join(f"  • {c['sha'][:8]} {c['commit']['message'].split(chr(10))[0]}" for c in item.get("commits", []))
    return code.wrap("\n\n".join([f"{repo}: {len(item.get('commits', []))} commits", messages, code.diff_summary(diff), code.format_diff(diff)]) + "\n", "diff")


def _file(repo: str, path: str, tick: Tick) -> str:
    where = f"repos/{repo}/contents/{quote(path)}"
    if re.search(r"\.(md|markdown|rst)$", path, re.I):
        try:
            return f"{path}\n\n{_html(_gh(where, HTML, tick))}\n"
        except GitHubError:
            pass
    raw = _gh(where, "application/vnd.github.raw", tick)
    if "\0" in raw[:8000] or raw[:4000].count("�") > 40:
        raise BookNotAvailable(path)
    return code.wrap(f"{path}\n\n{code.indent(raw)}\n", code.language_of(path))


def web_url(key: str) -> str:
    kind, _, rest = key.partition(":")
    repo, separator, tail = re.match(rf"({REPO})?([#@:]?)(.*)", rest, re.S).groups()  # type: ignore[union-attr]
    if kind == "user":
        return f"https://github.com/{rest}"
    path = {
        "pr": "pull/", "issue": "issues/", "commit": "commit/", "compare": "compare/", "release": "releases/tag/", "file": "blob/HEAD/",
        "dir": "tree/HEAD/",
    }.get(kind)
    return f"https://github.com/{repo}" + (f"/{path}{quote(tail)}" if path else "")


def recognise(path: str) -> str | None:
    """The key of a github.com address."""
    match = re.match(rf"/({REPO})(?:/(pull|issues|commit|compare|blob|tree|releases/tag)/(.+?))?/?$", path)
    if not match:
        return None
    repo, kind, rest = match.groups()
    repo = repo.removesuffix(".git")
    if kind is None:
        return f"repo:{repo}"
    if kind in ("pull", "issues"):
        number = rest.split("/")[0]
        return f"{'pr' if kind == 'pull' else 'issue'}:{repo}#{number}" if number.isdecimal() else None
    if kind == "commit":
        return f"commit:{repo}@{rest.split('/')[0]}"
    if kind == "compare":
        return f"compare:{repo}:{rest}"
    if kind == "blob" and "/" in rest:
        return f"file:{repo}:{rest.partition('/')[2]}"
    if kind == "releases/tag":
        return f"release:{repo}:{rest}"
    return f"repo:{repo}"
