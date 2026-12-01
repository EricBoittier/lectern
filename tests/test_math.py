import pytest
from lxml import etree
from rich.style import Style
from textual.strip import Strip

from lectern import graphics, htmltext, library, mathml, mathtext, paths, text
from lectern.app import LecternApp, ReaderScreen
from lectern.bookview import BookView
from lectern.mathtext import to_unicode


@pytest.mark.parametrize("tex, expected", [
    (r"E=mc^{2}", "E = mc²"),
    (r"x_{i}\in\mathbb{R}^{d}", "xᵢ ∈ ℝᵈ"),
    (r"\frac{1}{2}mv^2", "1/2 mv²"),
    (r"\frac{\hbar^2}{c^2}\frac{\partial^2}{\partial t^2}\phi", "ħ²/c² ∂²/∂t² ϕ"),
    (r"\sqrt{d_{k}}", "√(dₖ)"),
    (r"\frac{a+b}{c}", "(a + b)/c"),
    (r"\sum_{i=1}^{n}x_i", "∑ᵢ₌₁ⁿxᵢ"),
    (r"\begin{pmatrix}a&b\\c&d\end{pmatrix}", "(a b; c d)"),
    (r"\left\{\begin{array}{ll}1&x>0\\0&\text{otherwise}\end{array}\right.", "{1 x > 0; 0 otherwise"),
    (r"\begin{aligned}a&=b\\c&=d\end{aligned}", "a = b\nc = d"),
    (r"\operatorname*{arg\,min}_{\theta}\mathcal{L}(\theta)", "arg min_θℒ(θ)"),
    (r"\mathrm{softmax}(\tfrac{QK^T}{\sqrt{d}})", "softmax(QKᵀ/(√d))"),
    (r"\sin x + \log(y)", "sin x + log(y)"),
    (r"a \le b \to \infty", "a ≤ b → ∞"),
    (r"\mathbf{p}\cdot\nabla", "𝐩·∇"),
    (r"e^{i\pi x/2}", "e^(iπx/2)"),
])
def test_unicode(tex, expected):
    assert to_unicode(tex) == expected


@pytest.mark.parametrize("bad", [r"\frac{1", "{" * 500, r"\left(", r"\begin{matrix}a", r"\unknowncommand{x}", "^", "_", "\\", "x" * 5000, ""])
def test_broken_latex_is_harmless(bad):
    assert isinstance(to_unicode(bad), str)
    try:
        mathtext.png(bad, 20, "#ffffff")
    except ValueError:
        pass


def test_displayed_formulas_become_paragraphs():
    paras, formulas = text.paragraphs_with_formulas(
        "Since \\(a^2\\) is small, \\[b=c\\] holds.\n\n\\(x_1\\),\n\nIt costs $5 and $6.\n\n$$y^2$$\n\n  • item \\(z\\)"
    )
    assert paras == ["Since a² is small,", "  b = c", "holds.", "  x₁,", "It costs $5 and $6.", "  y²", "  • item z"]
    assert formulas == {1: "b=c", 3: "x_1\\,,", 5: "y^2"}
    assert text.paragraphs("\\(a^2\\) is") == ["a² is"]


@pytest.mark.parametrize("markup, expected", [
    ("<mfrac><mi>a</mi><mn>2</mn></mfrac>", r"\frac{a}{2}"),
    ("<msubsup><mi>α</mi><mi>i</mi><mn>2</mn></msubsup><mo>=</mo><mn>1</mn>", r"α_{i}^{2}=1"),
    ("<msup><mi>x</mi><mo>′</mo></msup>", "x'"),
    ("<munderover><mo>∑</mo><mrow><mi>i</mi><mo>=</mo><mn>0</mn></mrow><mi>n</mi></munderover>", r"\sum_{i=0}^{n}"),
    ("<mover><mi>x</mi><mo>^</mo></mover><mover><mi>v</mi><mo>→</mo></mover>", r"\hat{x}\vec{v}"),
    ('<mi mathvariant="double-struck">R</mi><mi>sin</mi><mo>\u2061</mo><mi>x</mi>', r"\mathbb{R}\sin x"),
    ('<mrow><mo data-mjx-texclass="OPEN">{</mo><mi>a</mi><mo data-mjx-texclass="CLOSE">}</mo></mrow>', r"\left\{a\right\}"),
    ('<mtable columnalign="right left"><mtr><mtd><mi>a</mi></mtd><mtd><mo>=</mo><mi>b</mi></mtd></mtr></mtable>', r"\begin{aligned}a & =b\end{aligned}"),
    ("<msqrt><mi>a</mi><mo>+</mo><mi>b</mi></msqrt><mroot><mi>c</mi><mn>3</mn></mroot>", r"\sqrt{a+b}\sqrt[3]{c}"),
    ("<mfrac><mi>a</mi></mfrac><munder/><mystery>x</mystery>", "ax"),
])
def test_mathml(markup, expected):
    page = f'<p>So <math xmlns="http://www.w3.org/1998/Math/MathML">{markup}</math> holds</p>'
    assert htmltext.convert(page)[0] == f"So \\({expected}\\) holds\n"
    element = etree.fromstring(f'<m:math xmlns:m="x">{markup.replace("<", "<m:").replace("<m:/", "</m:")}</m:math>')
    assert mathml.to_tex(mathml.from_element(element)) == expected


def test_latexml_equation_rows():
    page = (
        '<table><tbody><tr class="ltx_equation ltx_eqn_row"><td></td><td><math alttext="\\displaystyle a" display="inline"><mi>a</mi></math></td>'
        '<td><math alttext="=b"></math></td><td><span>(1)</span></td></tr></tbody></table><p>x <math alttext="c" display="block"></math> y</p>'
    )
    assert htmltext.convert(page)[0] == "\\[a =b\\qquad(1)\\]\n\nx\n\n\\[c\\]\n\ny\n"


def test_drawing(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("TMUX", raising=False)
    picture = graphics.formula(r"\frac{a}{b}", (10, 20), "#f0dcb8")
    assert picture.rows >= 2 and 0x010000 <= picture.id < 0x1000000
    assert graphics.formula(r"\frac{a}{b}", (10, 20), "#f0dcb8") == picture  # from the file
    assert graphics.formula(r"\frac{1", (10, 20), "#f0dcb8") is None
    assert graphics.formulas({4: "x", 7: r"\frac{1"}, (10, 20), "#ffffff").keys() == {4}
    sequence = graphics.send(picture)
    assert f"U=1,f=100,i={picture.id},c={picture.columns},r={picture.rows}" in sequence
    monkeypatch.setenv("TMUX", "x")
    assert graphics.send(picture).startswith("\x1bPtmux;\x1b\x1b_G")


def test_placeholders_survive_cropping():
    picture = graphics.Picture(0x123456, None, 6, 2)
    strip = Strip(picture.row(1, Style(bgcolor="red")))
    assert strip.cell_length == 6
    cropped = strip.crop(2, 5)
    expected = "".join(graphics.PLACEHOLDER + graphics.DIACRITICS[1] + graphics.DIACRITICS[c] for c in (2, 3, 4))
    assert cropped.text == expected
    assert {s.style.color.get_truecolor() for s in cropped} == {(0x12, 0x34, 0x56)}
    assert len(set(graphics.DIACRITICS)) == len(graphics.DIACRITICS) >= graphics.MAX_COLUMNS
    assert picture.fit(3).rows == 1 and picture.fit(3).columns == 3


TEXT = "Intro \\(x^2\\).\n\n\\[\\frac{a}{b}=c\\]\n\nAfter the formula.\n\n" + "\n\n".join(f"Filler {i}." for i in range(50))


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def test_formulas_as_pictures_in_the_reader(app, monkeypatch):
    monkeypatch.setenv("LECTERN_GRAPHICS", "kitty")
    async with app.run_test(size=(100, 24)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(1.5)
        view = app.screen.query_one(BookView)
        rows = [view.render_line(y).text for y in range(10)]
        drawn = [row for row in rows if graphics.PLACEHOLDER in row]
        assert len(drawn) == view.pictures[1].rows and rows[0].startswith("Intro x².")
        assert app._sent  # the terminal was told
        # the formula can still be selected, highlighted and reached
        await pilot.press("v", "right_curly_bracket", "enter")
        await pilot.pause(0.3)
        assert "a/b" in app.annotations.list(84)[0].quote
        await pilot.press("space", "x", "f")
        await pilot.pause(0.5)
        assert not any(graphics.PLACEHOLDER in view.render_line(y).text for y in range(10))
        assert any("a/b = c" in view.render_line(y).text for y in range(10))


async def test_formulas_as_text_elsewhere(app, monkeypatch):
    monkeypatch.setenv("LECTERN_GRAPHICS", "cells")
    async with app.run_test(size=(100, 24)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.6)
        assert isinstance(app.screen, ReaderScreen)
        view = app.screen.query_one(BookView)
        assert any("a/b = c" in view.render_line(y).text for y in range(6))
    assert [hit.paragraph for hit in library.grep([app.catalog.get(84)], "a/b")] == [1]
