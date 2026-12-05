"""Tables, captions and references: from trimmed real pages to paragraphs and drawn lines."""

from pathlib import Path

from lxml import html as lxml_html

from lectern import bibliography, documents, htmltext, papers, tables, text

FIXTURES = Path(__file__).parent / "fixtures"


def wiki():
    return text.paragraphs(htmltext.convert((FIXTURES / "wiki_table_refs.html").read_text(), figures=True)[0])


def arxiv():
    tree = lxml_html.document_fromstring((FIXTURES / "arxiv_paper.html").read_bytes())
    return text.paragraphs(documents.tree_text(tree.xpath("//article")[0], figures=True))


def test_wiki_caption_markers_table_and_references():
    paras = wiki()
    assert paras[0] == "[Figure] The agent–environment loop"
    assert paras[1] == "Reinforcement learning[1] is studied widely.[2]"
    assert paras[2] == "[Table] Tallest buildings"
    table = tables.parse(paras[3])
    assert table is not None and table.columns == 5
    assert [row.head for row in table.rows] == [True, True, False, False, False]
    # merged cells: the second row of rank 8 takes rank, heights from above
    assert [cell.kind for cell in table.rows[4].cells] == ["up", "", "up", "up", ""]
    kinds = bibliography.kinds(paras)
    entries = [i for i, kind in kinds.items() if kind == "entry"]
    assert [paras[i][:4] for i in entries] == ["[1] ", "[2] "]
    assert kinds[0] == "caption" and kinds[2] == "caption"


def test_table_grid_fits_and_aligns_numbers():
    table = tables.parse(wiki()[3])
    lines = tables.layout(table, 70)
    assert all(len(line.text) <= 70 for line in lines)
    assert lines[0].style == "head" and lines[2].style == "rule" and set(lines[2].text.strip()) <= {"─", " "}
    burj = next(line for line in lines if "Burj" in line.text)
    assert burj.text.index("2,717") + 5 == burj.text.index("  2010") or "2,717  2010" in burj.text
    # every drawn character of a cell maps back to the paragraph
    para = wiki()[3]
    for line in lines:
        for x, offset in enumerate(line.offsets):
            if offset >= 0:
                assert para[offset] == line.text[x]


def test_narrow_tables_become_records():
    para = wiki()[3]
    lines = tables.layout(tables.parse(para), 24)
    assert all(len(line.text) <= 24 for line in lines)
    texts = [line.text for line in lines]
    assert any(t.strip().startswith("Height m") for t in texts)
    # the merged rank 8 is repeated for Tianjin
    tianjin = texts.index(next(t for t in texts if "Tianjin" in t))
    assert "8" in texts[tianjin - 1]


def test_arxiv_captions_above_tables_and_references():
    paras = arxiv()
    caption = paras.index("[Table 1] Maximum path lengths.")
    assert tables.parse(paras[caption + 1]) is not None
    assert "[Figure 1] The Transformer - model architecture." in paras
    entries = bibliography.entries(paras)
    assert [label for label in (bibliography.label_of(p) for _, p in entries)] == ["1", "2"]
    first, second = bibliography.references(paras)
    assert first.arxiv == "1607.06450" and first.year == "2016" and first.title == "Layer normalization"
    assert first.authors[0] == "Jimmy Lei Ba"
    assert second.arxiv == "1409.0473"


def test_markers_lead_to_entries():
    paras = arxiv()
    kinds = bibliography.kinds(paras)
    para = next(i for i, p in enumerate(paras) if p.startswith("Attention"))
    at = paras[para].index("2]")
    assert bibliography.marker_at(paras[para], at) == "2"
    assert bibliography.marker_at(paras[para], paras[para].index("[1")) == "1"
    entry = bibliography.find_entry(paras, kinds, "2", para)
    assert paras[entry].startswith("[2] Dzmitry")
    assert bibliography.marker_at("as shown (Smith et al., 2020).", 12) == "Smith 2020"


def test_epmc_tables_captions_references():
    paras = text.paragraphs(papers.jats_text((FIXTURES / "epmc_article.xml").read_bytes()))
    caption = paras.index("[Table 1] Parameter values.")
    table = tables.parse(paras[caption + 1])
    assert table is not None and tables._numeric(table) == [False, True]
    assert "[Figure 1] Contact rate." in paras
    assert "Table 1" not in paras  # the alt text
    entry = next(p for p in paras if p.startswith("[1] "))
    assert entry.startswith("[1] Carlos WG, Dela Cruz CS, … et al. (2020). “Novel Wuhan (2019-nCoV) coronavirus.”")
    reference = bibliography.from_entry(entry)
    assert reference.doi == "10.1164/rccm.2014P7" and reference.year == "2020"
    assert reference.title == "Novel Wuhan (2019-nCoV) coronavirus"
    assert reference.authors[:2] == ("Carlos WG", "Dela Cruz CS")


def test_old_tables_still_recognised():
    old = "  Name | Age\n  Ada | 36\n  Bob | 7"
    table = tables.parse(old)
    assert table is not None and table.rows[0].head and not table.rows[1].head
    assert tables.parse("  • a | b\n  • c | d") is None
    lines = tables.layout(table, 40)
    assert lines[0].text.strip().startswith("Name") and "─" in lines[1].text


def test_spans_of_apparatus():
    assert bibliography.spans("[Figure 2] A cat.", "caption")[1] == (0, 10, "label")
    assert (0, 3, "number") in bibliography.spans("[1] Doe J (2020). “Cats.” doi:10.1/x", "entry")
    assert bibliography.spans("Known [3, 4] facts", None) == [(6, 12, "marker")]


# -- in the reader -----------------------------------------------------------

from textual.app import App, ComposeResult  # noqa: E402

from lectern.bookview import BookView  # noqa: E402


class ViewApp(App):
    def __init__(self, paras):
        super().__init__()
        self.paras = paras
        self.actions = []

    def compose(self) -> ComposeResult:
        yield BookView()

    def on_mount(self) -> None:
        self.query_one(BookView).set_paragraphs(self.paras)

    def on_book_view_reference_action(self, message) -> None:
        self.actions.append((message.paragraph, message.action))


async def test_reader_draws_tables_and_follows_citations():
    paras = arxiv()
    app = ViewApp(paras)
    async with app.run_test(size=(80, 40)) as pilot:
        view = app.query_one(BookView)
        await pilot.pause()
        table = next(i for i in range(len(paras)) if tables.parse(paras[i]))
        drawn = [line for para, line in view.lines if para == table and line.strip()]
        assert drawn[0].split() == ["Layer", "Type", "Complexity"] and "─" in drawn[1]
        assert "|" not in "".join(drawn) and tables.BODY not in "".join(drawn)
        # a selected word in a table is one of its cells' words
        recurrent = paras[table].index("Recurrent")
        y = view._line_of((table, recurrent))
        assert view.lines[y][1].strip().startswith("Recurrent")
        assert view._position_at(y, view.lines[y][1].index("Recurrent") + 2) == (table, recurrent + 2)
        # from the marker [2] to its entry, and on to opening it
        para = next(i for i, p in enumerate(paras) if p.startswith("Attention"))
        view._set_cursor((para, paras[para].index("2]")))
        await pilot.press("g", "d")
        assert paras[view.cursor[0]].startswith("[2] ")
        await pilot.press("f")
        await pilot.pause()
        assert app.actions == [(view.cursor[0], "open")]
        await pilot.press("b")
        assert view.cursor[0] == para


def _cell_of(view, para: int, offset: int = 1) -> tuple[int, int]:
    """Screen cell (x, y) showing a place of the text."""
    view.centre((para, offset))
    top = int(view.scroll_offset.y)
    for y in range(view.size.height):
        for x in range(view.size.width):
            if view.position_at_cell(x, y + top) == (para, offset):  # content cells; clicks count from the edge
                return x + view.content_region.x - view.region.x, y + view.content_region.y - view.region.y
    raise AssertionError("not on screen")


async def test_clicking_markers_and_entries():
    paras = arxiv()
    app = ViewApp(paras)
    async with app.run_test(size=(80, 40)) as pilot:
        view = app.query_one(BookView)
        await pilot.pause()
        entry = next(i for i, p in enumerate(paras) if p.startswith("[2] "))
        x, y = _cell_of(view, entry, 4)
        await pilot.click(BookView, offset=(x, y))
        await pilot.pause()
        assert app.actions[-1] == (entry, "menu")  # a click on an entry offers what to do with it
        para = next(i for i, p in enumerate(paras) if p.startswith("Attention"))
        x, y = _cell_of(view, para, paras[para].index("2]"))
        await pilot.click(BookView, offset=(x, y))
        await pilot.pause()
        assert view.cursor is not None and view.cursor[0] == entry  # a click on [2] goes to its entry


def test_adding_a_reference_to_the_bibliography_once(tmp_path):
    from lectern import citation, notebook

    paper = citation.Reference("preprint", "Attention Is All You Need", ("Vaswani, Ashish",), "2017", arxiv="1706.03762v7")
    key, new = notebook.add_reference(tmp_path, paper)
    assert new and key.startswith("vaswani2017")
    again, new = notebook.add_reference(tmp_path, citation.Reference("preprint", "Attention is all you need", arxiv="1706.03762"))
    assert (again, new) == (key, False)  # the same paper, another version: not added twice
    other, new = notebook.add_reference(tmp_path, citation.Reference("article", "Another paper", ("Vaswani, Ashish",), "2017", doi="10.1/x"))
    assert new and other != key
    assert (tmp_path / notebook.BIB).read_text().count("@") == 2


async def test_reference_menu_keys(catalog, tmp_path, monkeypatch):
    from lectern import citation
    from lectern.app import LecternApp, ReferenceMenu

    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    app = LecternApp(db_path=tmp_path / "catalog.db")
    paper = citation.Reference("preprint", "Attention Is All You Need", arxiv="1706.03762")
    async with app.run_test(size=(100, 30)) as pilot:
        for key, choice in (("o", "open"), ("b", "add"), ("y", "bibtex"), ("z", "zotero"), ("escape", None)):
            got = []
            app.push_screen(ReferenceMenu(paper), got.append)
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
            assert got == [choice]
