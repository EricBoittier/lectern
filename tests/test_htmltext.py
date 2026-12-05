from lectern.htmltext import convert, subpages
from lectern.text import paragraphs


def blocks(html):
    return paragraphs(convert(html)[0])


def test_prose_headings_and_references():
    assert blocks(
        '<div><p>A <b>bold</b>\nclaim.<sup class="reference">[1]</sup></p>'
        '<div class="mw-heading"><h2>History</h2><span class="mw-editsection">[edit]</span></div>'
        "<h3>Early days</h3><p>More<br/></p></div>"
    ) == ["A bold claim.[1]", "HISTORY", "Early days", "More"]


def test_skips_nested_chrome():
    assert blocks(
        '<style>.x{}</style><table class="infobox"><tr><td><div>no<br>no<img></div></td></tr></table>'
        '<p>yes</p><div class="ws-noexport"><p>no</p></div><span style="display: none">no</span>'
    ) == ["yes"]


def test_lists_keep_their_lines():
    assert blocks("<ul><li>one</li><li>two<ol><li>a</li><li>b</li></ol></li></ul><p>end</p>") == [
        "  • one\n  • two\n    1. a\n    2. b",
        "end",
    ]


def test_verse_and_preformatted():
    assert blocks("<div class='poem'><p>Roses are red,<br />\nViolets blue.</p></div>") == [
        "  Roses are red,\n  Violets blue."
    ]
    assert blocks("<pre>if x:\n    y()</pre>") == ["  if x:\n      y()"]


def test_tables_become_rows():
    assert blocks("<table><tr><th>Name</th><th>Age</th></tr><tr><td><p>Ada</p></td><td>36</td></tr></table>") == [
        "  \u2062Name | Age\n  \u2064Ada | 36"
    ]


def test_math_uses_tex_once():
    annotation = '<annotation encoding="application/x-tex">{\\displaystyle E=mc^{2}}</annotation>'
    assert blocks(f"<p>So <math><mi>E</mi>{annotation}</math>.</p>") == ["So E = mc²."]
    assert blocks('<p><math alttext="{\\displaystyle x}"><mi>x</mi></math></p>') == ["  x"]


def test_subpages_in_order_without_repeats():
    _, links = convert(
        '<a href="/wiki/Dracula/Chapter_1">1</a><a href="/wiki/Dracula/Chapter_2#x">2</a>'
        '<a href="/wiki/Dracula/Chapter_1">again</a><a href="/wiki/Other">o</a>'
        '<a href="https://example.org/wiki/Dracula/x">e</a>'
    )
    assert subpages(links, "Dracula") == ["Dracula/Chapter 1", "Dracula/Chapter 2"]
