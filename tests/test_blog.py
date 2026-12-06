"""The blog: posts with frontmatter, their media, and the exported site."""

from datetime import date
from pathlib import Path

import pytest
from lxml import etree, html

from lectern import blog

ATOM = "{http://www.w3.org/2005/Atom}"


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "vault" / blog.FOLDER
    write(root / "media" / "song.mp3", "ID3")
    (root / "media" / "pic.png").write_bytes(b"\x89PNG picture")
    write(
        root / "First.md",
        """---
title: "First post: on reading"
date: 2026-11-01
tags: [reading, "slow looking"]
draft: false
summary: "Why read slowly."
cover: media/pic.png
---

# First post: on reading

Hello *world*, see [[Second]].

![A quiet room](<media/pic.png> "Photo: the reading room")

::audio[A song](media/song.mp3)

::video[A talk](https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1m5s)

![[pic.png|the same picture]]

![a remote one](https://example.org/images/far.jpg)
""",
    )
    write(root / "Second.md", "---\ntitle: Second\ndate: 2026-11-05T10:30:00\ntags:\n  - reading\n  - '#notes'\n---\nPlain body text.\n")
    write(root / "Secret.md", "---\ntitle: Not yet\ndate: 2026-12-01\ndraft: true\n---\nUnfinished.\n")
    return root


def export(folder: Path, tmp_path: Path, **settings) -> blog.Report:
    return blog.export(folder, blog.Settings(title="Test blog", **settings), folder.parent, out=tmp_path / "site")


# -- frontmatter and posts ---------------------------------------------------------------


def test_frontmatter_is_parsed():
    meta, body = blog.split_frontmatter(
        '---\ntitle: "A: title"\ndate: 2026-01-02\ntags: [a, "b c"]\ndraft: true\n'
        "summary: 'it''s'\naliases:\n  - one\n  - two\ncover:\n---\nBody\n"
    )
    assert meta == {
        "title": "A: title", "date": "2026-01-02", "tags": ["a", "b c"], "draft": True, "summary": "it's",
        "aliases": ["one", "two"], "cover": "",
    }
    assert body == "Body\n"
    assert blog.split_frontmatter("No frontmatter\n") == ({}, "No frontmatter\n")


def test_posts_are_loaded_newest_first_without_drafts(folder):
    found = blog.posts(folder)
    assert [post.title for post in found] == ["Second", "First post: on reading"]
    first = found[1]
    assert first.slug == "first-post-on-reading" and first.tags == ["reading", "slow looking"] and first.cover == "media/pic.png"
    assert not first.body.lstrip().startswith("# ")  # the heading that repeats the title goes
    assert found[0].tags == ["reading", "notes"] and found[0].summary == "Plain body text."
    assert blog.posts(folder, drafts=True)[0].title == "Not yet"


def test_slugs_are_unique(tmp_path):
    write(tmp_path / "a.md", "---\ntitle: Same\ndate: 2026-01-01\n---\n")
    write(tmp_path / "b.md", "---\ntitle: Same\ndate: 2026-02-01\n---\n")
    assert sorted(post.slug for post in blog.posts(tmp_path)) == ["same", "same-2"]
    assert blog.slugify("Ça, c'est l'été!") == "ca-c-est-l-ete"


def test_new_post_is_a_draft(tmp_path):
    path = blog.create(tmp_path, "Hello: world", date(2026, 3, 4))
    post = blog.load(path)
    assert post.title == "Hello: world" and post.draft and post.date.date() == date(2026, 3, 4)
    assert blog.create(tmp_path, "Hello: world") == path  # the same title: the same file


def test_what_the_actions_write():
    assert blog.quote_lines("To be\nor not", "Hamlet", "https://example.org/h", "W. Shakespeare", "¶3") == [
        "", "> To be", "> or not", ">", "> — W. Shakespeare, [Hamlet](https://example.org/h), ¶3",
    ]
    assert blog.image_lines("media/a b.jpg", "A [cat]", 'By "me"') == ["", "![A (cat)](<media/a b.jpg> \"By 'me'\")"]
    assert blog.media_lines("media/talk.mp3", "Talk") == ["", "::audio[Talk](media/talk.mp3)"]
    assert blog.media_lines("https://youtu.be/dQw4w9WgXcQ") == ["", "::embed[](https://youtu.be/dQw4w9WgXcQ)"]
    assert blog.link_lines("Emma", "https://example.org/emma", "Jane Austen") == ["", "[Emma](https://example.org/emma) — Jane Austen"]


# -- embeds ---------------------------------------------------------------------------


def test_video_sites_become_private_embeds():
    assert blog.embed_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1m5s") == (
        "YouTube", "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?start=65",
    )
    assert blog.embed_url("https://youtu.be/dQw4w9WgXcQ")[1] == "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"
    assert blog.embed_url("https://www.youtube.com/shorts/dQw4w9WgXcQ")[0] == "YouTube"
    assert blog.embed_url("https://vimeo.com/76979871") == ("Vimeo", "https://player.vimeo.com/video/76979871?dnt=1")
    assert blog.embed_url("https://peertube.example/w/kkGMgK9ZtnKfYAgnEtQxbv") == (
        "PeerTube", "https://peertube.example/videos/embed/kkGMgK9ZtnKfYAgnEtQxbv",
    )
    assert blog.embed_url("https://example.org/page") is None and blog.embed_url("media/x.mp4") is None
    assert [blog.media_kind(src) for src in ("a.mp3", "b.webm", "c.png", "https://vimeo.com/76979871", "d.pdf")] == [
        "audio", "video", "image", "embed", "link",
    ]


def test_players_and_link_cards(folder, tmp_path):
    export(folder, tmp_path)
    page = (tmp_path / "site" / "posts" / "first-post-on-reading.html").read_text(encoding="utf-8")
    assert '<audio controls preload="metadata" src="../media/first-post-on-reading/song.mp3">' in page
    assert 'src="https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?start=65"' in page
    assert "youtube.com/iframe_api" not in page and "<script" not in page
    export(folder, tmp_path, link_cards=True)
    page = (tmp_path / "site" / "posts" / "first-post-on-reading.html").read_text(encoding="utf-8")
    assert "<iframe" not in page and 'class="card" href="https://www.youtube.com/watch?v=dQw4w9WgXcQ&amp;t=1m5s"' in page


# -- the exported site -----------------------------------------------------------------


def test_export_writes_the_site_and_leaves_drafts_out(folder, tmp_path):
    report = export(folder, tmp_path)
    site = tmp_path / "site"
    assert (report.posts, report.drafts) == (2, 1)
    for name in ("index.html", "style.css", "feed.xml", "tags/index.html", "tags/reading.html", "tags/slow-looking.html",
                 "posts/first-post-on-reading.html", "posts/second.html"):
        assert (site / name).is_file(), name
    assert not (site / "posts" / "not-yet.html").exists()
    everything = "".join(path.read_text(encoding="utf-8") for path in site.rglob("*.html")) + (site / "feed.xml").read_text()
    assert "Not yet" not in everything and "Unfinished" not in everything
    index = (site / "index.html").read_text(encoding="utf-8")
    assert index.index("Second") < index.index("First post: on reading")  # newest first
    assert "Why read slowly." in index and 'src="media/first-post-on-reading/pic.png"' in index  # summary and cover
    style = (site / "style.css").read_text()
    assert "prefers-color-scheme: dark" in style and "@import" not in style and "url(http" not in style


def test_local_media_is_copied_and_remote_media_linked(folder, tmp_path):
    report = export(folder, tmp_path)
    media = tmp_path / "site" / "media" / "first-post-on-reading"
    assert sorted(path.name for path in media.iterdir()) == ["pic.png", "song.mp3"]  # the picture once, though used thrice
    assert (media / "pic.png").read_bytes() == b"\x89PNG picture" and report.media == 2 and not report.missing
    page = html.fromstring((tmp_path / "site" / "posts" / "first-post-on-reading.html").read_bytes())
    figure = page.xpath("//figure[figcaption='Photo: the reading room']")[0]
    assert figure.xpath("img/@alt") == ["A quiet room"] and figure.xpath("img/@src") == ["../media/first-post-on-reading/pic.png"]
    assert page.xpath("//img[@alt='the same picture']/@src") == ["../media/first-post-on-reading/pic.png"]  # ![[pic.png]]
    assert page.xpath("//img[@alt='a remote one']/@src") == ["https://example.org/images/far.jpg"]


def test_remote_images_are_downloaded_when_asked(folder, tmp_path):
    asked = []

    def fetch(url):
        asked.append(url)
        return b"JPEG"

    report = blog.export(folder, blog.Settings(download_remote=True), folder.parent, out=tmp_path / "site", fetch=fetch)
    assert asked == ["https://example.org/images/far.jpg"]  # images only: the video stays a link
    page = html.fromstring((tmp_path / "site" / "posts" / "first-post-on-reading.html").read_bytes())
    src = page.xpath("//img[@alt='a remote one']/@src")[0]
    assert src.startswith("../media/first-post-on-reading/") and src.endswith("far.jpg") and report.media == 3


def test_missing_media_is_reported(tmp_path):
    folder = tmp_path / "Blog"
    write(folder / "p.md", "---\ntitle: P\n---\n![gone](nowhere.png)\n")
    report = blog.export(folder, blog.Settings(), out=tmp_path / "site")
    assert report.missing == ["nowhere.png"] and "nowhere.png" in report.describe()


def test_links_are_relative(folder, tmp_path):
    export(folder, tmp_path)
    site = tmp_path / "site"
    for page in site.rglob("*.html"):
        tree = html.fromstring(page.read_bytes())
        for link in tree.xpath("//a/@href | //img/@src | //link/@href | //audio/@src"):
            if link.startswith(("https://", "http://")):
                continue
            assert not link.startswith(("/", "file:")), (page, link)
            target = (page.parent / link.split("#")[0]).resolve()
            assert target.exists(), (page.relative_to(site), link)
    first = html.fromstring((site / "posts" / "first-post-on-reading.html").read_bytes())
    assert first.xpath("//a[text()='Second']/@href") == ["../posts/second.html"]  # a wiki link to another post


def test_tag_pages_list_their_posts(folder, tmp_path):
    export(folder, tmp_path)
    reading = html.fromstring((tmp_path / "site" / "tags" / "reading.html").read_bytes())
    assert reading.xpath("//ul[@class='posts']//h2/a/text()") == ["Second", "First post: on reading"]
    slow = html.fromstring((tmp_path / "site" / "tags" / "slow-looking.html").read_bytes())
    assert slow.xpath("//ul[@class='posts']//h2/a/text()") == ["First post: on reading"]
    tags = html.fromstring((tmp_path / "site" / "tags" / "index.html").read_bytes())
    assert tags.xpath("//ul[@class='tag-list']/li/a/@href") == ["notes.html", "reading.html", "slow-looking.html"]


def test_atom_feed(folder, tmp_path):
    export(folder, tmp_path, base_url="https://example.org/blog")
    feed = etree.parse(str(tmp_path / "site" / "feed.xml")).getroot()
    assert feed.tag == f"{ATOM}feed"
    for name in ("title", "id", "updated", "author"):
        assert feed.find(f"{ATOM}{name}") is not None, name
    entries = feed.findall(f"{ATOM}entry")
    assert [entry.findtext(f"{ATOM}title") for entry in entries] == ["Second", "First post: on reading"]
    first = entries[1]
    assert first.find(f"{ATOM}link").get("href") == "https://example.org/blog/posts/first-post-on-reading.html"
    assert first.findtext(f"{ATOM}id") == "https://example.org/blog/posts/first-post-on-reading.html"
    assert first.findtext(f"{ATOM}updated").startswith("2026-1")
    content = first.find(f"{ATOM}content")
    assert content.get("type") == "html" and 'src="https://example.org/blog/media/first-post-on-reading/pic.png"' in content.text
    assert {category.get("term") for category in first.findall(f"{ATOM}category")} == {"reading", "slow looking"}


def test_atom_feed_without_base_url_has_ids(folder, tmp_path):
    export(folder, tmp_path)
    feed = etree.parse(str(tmp_path / "site" / "feed.xml")).getroot()
    ids = [node.text for node in feed.iter(f"{ATOM}id")]
    assert all(ident.startswith("urn:uuid:") for ident in ids) and len(set(ids)) == len(ids)
    assert feed.find(f"{ATOM}author/{ATOM}name").text == "Test blog"  # no author set: the site's name


def test_export_refuses_a_folder_that_is_not_a_site(folder, tmp_path):
    write(tmp_path / "site" / "mine.txt", "keep me")
    with pytest.raises(ValueError):
        export(folder, tmp_path)
    assert (tmp_path / "site" / "mine.txt").read_text() == "keep me"


def test_export_again_removes_what_is_gone(folder, tmp_path):
    export(folder, tmp_path)
    (folder / "Second.md").unlink()
    export(folder, tmp_path)
    assert not (tmp_path / "site" / "posts" / "second.html").exists()


def test_preview_includes_the_draft(folder, monkeypatch, tmp_path):
    from lectern import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    page = blog.preview(folder, folder / "Secret.md", blog.Settings())
    assert page.name == "not-yet.html" and "Unfinished" in page.read_text(encoding="utf-8")


def test_settings_round_trip():
    meta: dict[str, str] = {}
    assert blog.settings(lambda key, default: meta.get(key, default)).author == ""  # nothing personal by default
    blog.save_settings(meta.__setitem__, blog.Settings("Notes", "A. Writer", "https://example.org/", "/srv/site", True, False))
    again = blog.settings(lambda key, default: meta.get(key, default))
    assert (again.title, again.author, again.output_dir, again.download_remote, again.link_cards) == (
        "Notes", "A. Writer", Path("/srv/site"), True, False,
    )


def test_blog_menu_is_under_notes():
    from lectern import leader

    menu = leader.COMMON["n"][1]["b"][1]
    assert {target for _, target in menu.values()} >= {"blog_new", "blog_pick", "blog_quote", "blog_image", "blog_export"}
