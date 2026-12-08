"""Finding a reference online when its entry has no DOI or arXiv number: Crossref and arXiv faked."""

import httpx
import pytest

from lectern import bibliography, citation, net, paths, refsearch
from lectern.app import FoundReferences, LecternApp, ReaderScreen, ReferenceMenu
from lectern.bookview import BookView

ENTRY = "[1] Vaswani A, Shazeer N. Attention is all you need. In Advances in Neural Information Processing Systems, 2017."

ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/1706.03762v7</id>
    <published>2017-06-12T17:57:34Z</published>
    <title>Attention Is All
      You Need</title>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <arxiv:primary_category term="cs.CL"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2501.00001v1</id>
    <published>2025-01-01T00:00:00Z</published>
    <title>Retention is all you need</title>
    <author><name>Someone Else</name></author>
  </entry>
</feed>"""


def crossref_items(*items):
    return {"message": {"items": list(items)}}


SLIDES = {"DOI": "10.9999/slides", "title": ["Attention Is All You Need"], "author": [{"family": "Talker", "given": "A"}],
          "issued": {"date-parts": [[2025]]}, "type": "other"}
DQN = {"DOI": "10.1038/nature14236", "title": ["Human-level control through deep reinforcement learning"],
       "author": [{"family": "Mnih", "given": "Volodymyr"}], "issued": {"date-parts": [[2015, 2]]}, "type": "journal-article",
       "container-title": ["Nature"]}


def client(crossref=None, atom=ATOM, asked=None):
    def handler(request):
        if asked is not None:
            asked.append(request.url)
        if request.url.host == "api.crossref.org":
            if crossref is None:
                raise httpx.ConnectError("down", request=request)
            return httpx.Response(200, json=crossref)
        if request.url.host == "export.arxiv.org":
            if atom is None:
                raise httpx.ConnectError("down", request=request)
            return httpx.Response(200, content=atom)
        raise AssertionError(request.url)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_arxiv_preprint_wins_over_a_later_namesake():
    asked = []
    wanted = bibliography.from_entry(ENTRY)
    matches = refsearch.find(client(crossref_items(SLIDES), asked=asked), wanted, ENTRY)
    assert [m.reference.arxiv or m.reference.doi for m in matches] == ["1706.03762", "10.9999/slides"]
    best = refsearch.sure(matches)
    assert best and best.source == "arXiv" and best.reference.arxiv_class == "cs.CL"
    assert best.reference.title == "Attention Is All You Need" and best.reference.year == "2017"
    assert "Retention" not in str([m.reference.title for m in matches])  # too unlike to show
    crossref_query = next(url for url in asked if url.host == "api.crossref.org")
    assert "Attention is all you need" in crossref_query.params["query.bibliographic"]


def test_a_title_the_entry_holds_counts_even_when_the_title_was_misread():
    entry = "[5] Mnih V et al — Human-level control through deep reinforcement learning — Nature 518 (2015)"
    wanted = citation.Reference("article", "Mnih V et al — Human-level control through deep reinforcement learning — Nature 518", year="2015")
    matches = refsearch.find(client(crossref_items(DQN), atom=None), wanted, entry)  # arXiv down: Crossref alone
    assert refsearch.sure(matches).reference.doi == "10.1038/nature14236"


def test_unsure_answers_and_failures():
    wanted = bibliography.from_entry(ENTRY)
    twins = crossref_items(SLIDES, dict(SLIDES, DOI="10.9999/slides2"))
    matches = refsearch.find(client(twins, atom=b"<feed xmlns='http://www.w3.org/2005/Atom'/>"), wanted, ENTRY)
    assert len(matches) == 2 and refsearch.sure(matches) is None  # two alike: the reader chooses
    with pytest.raises(httpx.ConnectError):
        refsearch.find(client(None, atom=None), wanted, ENTRY)


def test_merge_keeps_what_only_the_entry_knew():
    entry = citation.Reference("article", "A title", ("Doe, Jane",), "2019", container="J. Things")
    found = citation.Reference("preprint", "A Title", year="2018", arxiv="1801.00001")
    merged = refsearch.merge(entry, found)
    assert merged.arxiv == "1801.00001" and merged.authors == ("Doe, Jane",) and merged.year == "2018"
    assert bibliography.target(merged) == "1801.00001"


def test_apa_entries_without_a_venue():
    reference = bibliography.from_entry("[3] Kingma, D. P., & Ba, J. (2014). Adam: A method for stochastic optimization.")
    assert reference.title == "Adam: A method for stochastic optimization" and reference.year == "2014"
    assert reference.authors[0] == "Kingma, D. P."


# -- in the reader -------------------------------------------------------------

TEXT = "Transformers [1] and more [2].\n\nREFERENCES\n\n" + ENTRY + "\n\n[2] Doe J. Twin papers. 2025."


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def open_entry(app, pilot, label):
    app.open_book(app.catalog.get(84))
    await pilot.pause(0.4)
    assert isinstance(app.screen, ReaderScreen)
    view = app.screen.query_one(BookView)
    para = next(i for i, p in enumerate(view.paras) if p.startswith(f"[{label}] "))
    view.post_message(BookView.ReferenceAction(para, "menu"))
    await pilot.pause()
    assert isinstance(app.screen, ReferenceMenu)
    return app.screen


async def test_search_from_the_menu_then_act_on_what_was_found(app, monkeypatch):
    opened = []
    monkeypatch.setattr(net, "client", lambda: client(crossref_items(SLIDES)))
    monkeypatch.setattr(LecternApp, "open_location", lambda self, target: opened.append(target))
    async with app.run_test(size=(110, 30)) as pilot:
        menu = await open_entry(app, pilot, "1")
        assert menu.query_one("#reference-choices").highlighted == 4  # nothing to open: searching is offered
        await pilot.press("s")
        await app.workers.wait_for_complete()
        await pilot.pause()
        menu = app.screen
        assert isinstance(menu, ReferenceMenu) and menu.found == "arXiv" and menu.reference.arxiv == "1706.03762"
        await pilot.press("o")
        await pilot.pause()
        assert opened == ["1706.03762"]


async def test_open_without_an_address_searches_and_offers_a_choice(app, monkeypatch):
    twins = crossref_items({"DOI": "10.1/a", "title": ["Twin papers"], "issued": {"date-parts": [[2025]]}},
                           {"DOI": "10.1/b", "title": ["Twin papers"], "issued": {"date-parts": [[2025]]}})
    monkeypatch.setattr(net, "client", lambda: client(twins, atom=None))
    async with app.run_test(size=(110, 30)) as pilot:
        await open_entry(app, pilot, "2")
        await pilot.press("o")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, FoundReferences) and len(app.screen.matches) == 2
        await pilot.press("down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, ReferenceMenu) and app.screen.reference.doi == "10.1/b"
