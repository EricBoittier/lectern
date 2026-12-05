import json
import random
import time
import zlib

import httpx
import pytest

from lectern import docs
from lectern.net import BookNotAvailable

INVENTORY = b"# Sphinx inventory version 2\n# Project: Python\n# Version: 3.15\n# The remainder of this file is compressed using zlib.\n" + zlib.compress(
    "\n".join([
        "str.split py:method 1 library/stdtypes.html#$ -",
        "str.splitlines py:method 1 library/stdtypes.html#$ -",
        "zip py:function 1 library/functions.html#$ -",
        "library/functions std:doc -1 library/functions.html Built-in Functions",
        "tutorial/index std:doc -1 tutorial/index.html The Python Tutorial",
        "PyObject_Call c:function 1 c-api/call.html#c.$ -",
        "a-label std:label -1 library/x.html#a-label A label",
    ]).encode()
)
RUST_ALL = """<h1>List of all items</h1>
<h3 id="structs">Structs</h3><ul class="all-items"><li><a href="vec/struct.Vec.html">vec::Vec</a></li>
<li><a href="str/struct.Split.html">str::Split</a></li></ul>
<h3 id="macros">Macros</h3><ul class="all-items"><li><a href="macro.vec.html">vec</a></li></ul>
<h3 id="primitives">Primitive Types</h3><ul class="all-items"><li><a href="primitive.str.html">str</a></li></ul>"""
MDBOOK_TOC = """<html><body><ol class="chapter"><li><a href="title-page.html">The Rust Programming Language</a></li>
<li><a href="ch04-01-what-is-ownership.html"><strong aria-hidden="true">4.1.</strong> What is Ownership?</a></li>
<li><a href="https://example.com/">elsewhere</a></li><li><a href="#top">top</a></li></ol></body></html>"""
CPP_SYMBOLS = """<a href="/cpp/container/vector" title="cpp/container/vector"><tt>vector</tt></a>
<a href="/cpp/numeric/math/abs" title="cpp/numeric/math/abs"><tt>abs&lt;&gt;()</tt></a>
<a href="/cpp/io/c/fprintf" title="cpp/io/c/fprintf"><tt>printf()</tt></a>"""
C_SYMBOLS = """<a href="/c/io/fprintf" title="c/io/fprintf"><tt>snprintf()</tt></a>
<a href="/c/io/fprintf" title="c/io/fprintf"><tt>printf()</tt></a>"""
GUIDELINES = """# <a name="main"></a>C++ Core Guidelines

Intro.

# <a name="s-functions"></a>F: Functions

## <a name="ss-fct-def"></a>F.def: Function definitions

### <a name="rf-package"></a>F.1: "Package" meaningful operations as carefully named functions

##### Reason

Factoring out common code.

```cpp
# not a heading
void f();
```

### <a name="rf-logical"></a>F.2: A function should perform a single logical operation

Short.
"""
FAQ = """<html><body><h1>Style FAQ</h1>
<h2><a name="virtual-dtor">
Why are destructors not virtual by default?</a></h2>
Because many classes are not designed to be used as base classes.
<pre>class Base {
    virtual ~Base();
};</pre>
<p>More text.</p>
<h2><a name="next">Another question?</a></h2>
Other answer.
</body></html>"""
PAPERS = """<a href="good_concepts.pdf">Concepts: The Future of Generic Programming</a>
<a href="21st-Century-C++.pdf">Plain pdf version</a>
<a href="http://www.open-std.org/x.pdf">elsewhere</a>"""
MDN_INDEX = [
    {"title": "Array.prototype.map()", "url": "/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array/map"},
    {"title": "Array.prototype.flatMap()", "url": "/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array/flatMap"},
    {"title": "HTML elements", "url": "/en-US/docs/Web/HTML/Element"},
]
ECMA_INDEX = """<html><body><div id="menu-toc"><ol class=toc>
<li><a href=./#sec-intro title=Introduction>Introduction</a></li>
<li><a href=indexed-collections.html#sec-array.prototype.map title="Array.prototype.map ( callback [ , thisArg ] )"><span class=secnum>23.1.3.21</span> Array.prototype.map</a></li>
</ol></div></body></html>"""
PEPS = {"8": {"number": 8, "title": "Style Guide for Python Code", "authors": "Guido van Rossum, Barry Warsaw"},
        "800": {"number": 800, "title": "Something else", "authors": "Someone"}}

INDEX_PAGES = {
    "https://docs.python.org/3/objects.inv": INVENTORY,
    "https://peps.python.org/api/peps.json": json.dumps(PEPS).encode(),
    "https://doc.rust-lang.org/std/all.html": RUST_ALL.encode(),
    "https://doc.rust-lang.org/book/toc.html": MDBOOK_TOC.encode(),
    "https://en.cppreference.com/cpp/symbol_index": CPP_SYMBOLS.encode(),
    "https://en.cppreference.com/c/symbol_index": C_SYMBOLS.encode(),
    "https://raw.githubusercontent.com/isocpp/CppCoreGuidelines/master/CppCoreGuidelines.md": GUIDELINES.encode(),
    "https://www.stroustrup.com/bs_faq2.html": FAQ.encode(),
    "https://www.stroustrup.com/papers.html": PAPERS.encode(),
    "https://developer.mozilla.org/en-US/search-index.json": json.dumps(MDN_INDEX).encode(),
    "https://tc39.es/ecma262/multipage/index.html": ECMA_INDEX.encode(),
}


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    return tmp_path


def client(pages: dict[str, bytes], seen: list[str] | None = None) -> httpx.Client:
    def handler(request):
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if url in pages:
            return httpx.Response(200, content=pages[url])
        return httpx.Response(404, content=b"not here")

    return httpx.Client(transport=httpx.MockTransport(handler))


# -- indices -----------------------------------------------------------------


def test_sphinx_inventory():
    entries = docs._inventory(INVENTORY)
    assert ["str.split", "method", "library/stdtypes.html#str.split"] in entries
    assert ["Built-in Functions", "page", "library/functions.html"] in entries
    assert not any(entry[0] in ("PyObject_Call", "a-label") for entry in entries)
    with pytest.raises(ValueError):
        docs._inventory(b"<html>")


def test_other_indices():
    assert docs._rustdoc_all(RUST_ALL) == [
        ["std::vec::Vec", "struct", "vec/struct.Vec.html"], ["std::str::Split", "struct", "str/struct.Split.html"],
        ["std::vec", "macro", "macro.vec.html"], ["str", "primitive", "primitive.str.html"],
    ]
    assert docs._mdbook_toc(MDBOOK_TOC) == [
        ["The Rust Programming Language", "chapter", "title-page.html"],
        ["4.1. What is Ownership?", "chapter", "ch04-01-what-is-ownership.html"],
    ]
    assert docs._cppreference_symbols(CPP_SYMBOLS, "cpp")[1] == ["std::abs<>()", "C++ symbol", "cpp/numeric/math/abs"]
    assert docs._guidelines(GUIDELINES)[3] == [
        'F.1: "Package" meaningful operations as carefully named functions', "rule", "rf-package",
    ]
    assert docs._stroustrup(FAQ, "bs_faq2.html")[0] == ["Why are destructors not virtual by default?", "question", "bs_faq2.html#virtual-dtor"]
    assert docs._stroustrup(PAPERS, "papers.html") == [
        ["Concepts: The Future of Generic Programming", "paper", "good_concepts.pdf"],
        ["21st Century C++", "paper", "21st-Century-C++.pdf"],
    ]
    assert [entry[2] for entry in docs._mdn(MDN_INDEX)] == [
        "Web/JavaScript/Reference/Global_Objects/Array/map", "Web/JavaScript/Reference/Global_Objects/Array/flatMap",
    ]
    assert docs._ecma_toc(ECMA_INDEX) == [
        ["Introduction", "", "#sec-intro"],
        ["Array.prototype.map ( callback [ , thisArg ] )", "§ 23.1.3.21", "indexed-collections.html#sec-array.prototype.map"],
    ]
    assert docs._peps(PEPS)[0] == ["PEP 8", "Style Guide for Python Code", "8", "Guido van Rossum, Barry Warsaw"]


def test_index_is_cached_for_a_week(data):
    seen: list[str] = []
    with client(INDEX_PAGES, seen) as http:
        first = docs.load_index(http, "rust-std")
        assert docs.load_index(http, "rust-std") == first
    assert len(seen) == 1
    cache = data / "docs-index" / "rust-std.json"
    saved = json.loads(cache.read_text())
    saved["fetched"] = time.time() - docs.INDEX_TTL - 1
    cache.write_text(json.dumps(saved))
    with client({}, seen) as http:  # out of date, and the site is down: the old one will do
        assert docs.load_index(http, "rust-std") == first
    assert len(seen) == 2
    with client({}) as http, pytest.raises(httpx.HTTPStatusError):
        docs.load_index(http, "rust-book")


# -- search ------------------------------------------------------------------


def titles(books):
    return [book.title for book in books]


def test_exact_names_come_first():
    warnings: list[str] = []
    with client(INDEX_PAGES) as http:
        assert titles(docs.search(http, "str.split", warn=warnings.append))[:2] == ["str.split", "str.splitlines"]
        assert titles(docs.search(http, "Vec"))[:2] == ["std::vec::Vec", "std::vec"]
        assert titles(docs.search(http, "std::vector"))[0] == "std::vector"
        printf = docs.search(http, "printf")
        assert titles(printf)[:2] == ["printf()", "std::printf()"]
        assert len([book for book in printf if book.key == "cppreference:c/io/fprintf"]) == 1
        assert titles(docs.search(http, "Array.prototype.map"))[:2] == [
            "Array.prototype.map()", "Array.prototype.map ( callback [ , thisArg ] )",
        ]
        assert titles(docs.search(http, "pep 8"))[0] == "PEP 8 – Style Guide for Python Code"
        assert titles(docs.search(http, "F.1"))[0].startswith("F.1:")
    assert any("wg14" not in warning for warning in warnings)  # sites without a fake index are skipped


def test_language_filters():
    seen: list[str] = []
    with client(INDEX_PAGES, seen) as http:
        books = docs.search(http, "split rust")
        assert titles(books) == ["std::str::Split"]
        assert all(book.subjects.startswith("Rust ·") for book in books)
        assert {httpx.URL(url).host for url in seen} == {"doc.rust-lang.org"}
        assert titles(docs.search(http, "lang:python split"))[0] == "str.split"
        assert all(book.subjects.startswith("C ·") for book in docs.search(http, "printf lang:c"))
        assert titles(docs.search(http, "split -lines lang:python")) == ["str.split"]


def test_no_words_lists_the_manuals():
    with client({}) as http:
        everything = docs.search(http, "")
        assert titles(everything) == titles(docs.listing())
        rust = docs.search(http, "rust")
    assert "The Rustonomicon" in titles(rust) and all(book.subjects.startswith("Rust") for book in rust)
    assert "PEP 20 – The Zen of Python" in titles(everything)
    assert all(book.source == "docs" and book.id < 0 for book in everything)


def test_entry_books():
    with client(INDEX_PAGES) as http:
        book = docs.search(http, "zip")[0]
    assert book.key == "python:library/functions.html#zip"
    assert book.authors == "Python Software Foundation"
    assert book.subjects == "Python · The Python Standard Library · function"
    assert book.language == "en"


# -- reading -----------------------------------------------------------------

SPHINX_PAGE = b"""<html><head><title>Built-in Types</title></head><body>
<div class="related">navigation</div>
<div class="body" role="main"><section id="built-in-types"><h1>Built-in Types<a class="headerlink" href="#x">\xc2\xb6</a></h1>
<p>Intro.</p>
<dl class="py method"><dt class="sig" id="str.split"><span>str.split(sep=None)</span><a class="headerlink" href="#str.split">\xc2\xb6</a></dt>
<dd><p>Return a list. See also <a class="reference internal" href="#str.join"><code>join()</code></a>.</p>
<div class="highlight"><pre>&gt;&gt;&gt; '1,2'.split(',')
['1', '2']</pre></div></dd></dl>
<dl class="py method"><dt id="str.join">str.join(iterable)</dt><dd><p>Join.</p></dd></dl>
</section></div></body></html>"""


def test_sphinx_entry_alone():
    with client({"https://docs.python.org/3/library/stdtypes.html": SPHINX_PAGE}) as http:
        content = docs.fetch_text(http, "python:library/stdtypes.html#str.split")
    assert content.startswith("str.split(sep=None)\n")
    assert "See also join()." in content  # link text is kept
    assert "  >>> '1,2'.split(',')\n  ['1', '2']" in content  # code keeps its lines
    assert "Join." not in content and "navigation" not in content and "¶" not in content
    assert content.rstrip().endswith("Source: https://docs.python.org/3/library/stdtypes.html#str.split]")


def test_whole_page_and_missing_page():
    with client({"https://docs.python.org/3/library/stdtypes.html": SPHINX_PAGE}) as http:
        content = docs.fetch_text(http, "python:library/stdtypes.html")
        assert content.startswith("BUILT-IN TYPES\n\nIntro.")
        assert "Join." in content
        with pytest.raises(BookNotAvailable):
            docs.fetch_text(http, "python:library/nothing.html")
    with pytest.raises(BookNotAvailable):
        docs.split_key("python:../../etc/passwd")
    with pytest.raises(BookNotAvailable):
        docs.split_key("nowhere:x")


def test_flat_headings_are_cut_at_the_next_question():
    with client(INDEX_PAGES) as http:
        content = docs.fetch_text(http, "stroustrup:bs_faq2.html#virtual-dtor")
    assert content.startswith("WHY ARE DESTRUCTORS NOT VIRTUAL BY DEFAULT?\n\nBecause many classes")
    assert "virtual ~Base();" in content and "More text." in content
    assert "Other answer" not in content


def test_guideline_rule():
    assert "Factoring out common code." in docs.guideline_text(GUIDELINES, "rf-package")
    rule = docs.guideline_text(GUIDELINES, "rf-package")
    assert "# not a heading" in rule and "Short." not in rule
    section = docs.guideline_text(GUIDELINES, "s-functions")
    assert "F.2" in section and "Intro." not in section
    with pytest.raises(BookNotAvailable):
        docs.guideline_text(GUIDELINES, "nothing")


def test_mdn_page():
    page = {"doc": {"title": "Array.prototype.map()", "mdn_url": "/en-US/docs/x", "body": [
        {"type": "prose", "value": {"id": None, "title": None, "content": "<p>The <code>map()</code> method.</p>"}},
        {"type": "prose", "value": {"id": "syntax", "title": "Syntax", "isH3": False, "content": "<pre class=\"brush: js\">map(callbackFn)\nmap(callbackFn, thisArg)</pre>"}},
        {"type": "browser_compatibility", "value": {"title": "Browser compatibility"}},
    ]}}
    url = "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array/map/index.json"
    with client({url: json.dumps(page).encode()}) as http:
        content = docs.fetch_text(http, "mdn:Web/JavaScript/Reference/Global_Objects/Array/map")
    assert content.startswith("Array.prototype.map()\n\nThe map() method.\n\nSYNTAX\n\n  map(callbackFn)\n  map(callbackFn, thisArg)")
    assert "Browser compatibility" not in content
    assert "CC-BY-SA" in content


def test_ecma_clause():
    page = b"""<html><body><div id="spec-container"><emu-clause id="sec-array.prototype">
<h1><span class=secnum>23.1.3</span> Properties of the Array Prototype Object</h1>
<emu-clause id="sec-array.prototype.map"><h1><span class=secnum>23.1.3.21</span> Array.prototype.map ( callback )</h1>
<p>This method performs the following steps when called:</p>
<emu-alg><ol><li>Let <var>obj</var> be ? ToObject(this value).</li><li>Return <var>A</var>.</li></ol></emu-alg>
</emu-clause><emu-clause id="sec-other"><h1>Other</h1><p>Elsewhere.</p></emu-clause></emu-clause></div></body></html>"""
    with client({"https://tc39.es/ecma262/multipage/indexed-collections.html": page}) as http:
        content = docs.fetch_text(http, "ecma262:indexed-collections.html#sec-array.prototype.map")
    assert content.startswith("23.1.3.21 ARRAY.PROTOTYPE.MAP ( CALLBACK )")
    assert "1. Let obj be ? ToObject(this value)." in content and "Elsewhere" not in content


def test_pdf_goes_through_documents(monkeypatch):
    from lectern import documents

    monkeypatch.setattr(documents, "pdf", lambda data, tick: documents.Extracted("N1570", "Programming languages — C"))
    with client({"https://www.open-std.org/jtc1/sc22/wg14/www/docs/n1570.pdf": b"%PDF-1.4 fake"}) as http:
        content = docs.fetch_text(http, "wg14:n1570.pdf")
    assert content.startswith("N1570\n\nProgramming languages — C")


# -- addresses and the rest --------------------------------------------------


def test_web_urls_and_recognised_addresses():
    cases = {
        "python:library/functions.html#zip": "https://docs.python.org/3/library/functions.html#zip",
        "pep:8": "https://peps.python.org/pep-0008/",
        "rust-book:ch04-01-what-is-ownership.html": "https://doc.rust-lang.org/book/ch04-01-what-is-ownership.html",
        "rust-std:vec/struct.Vec.html": "https://doc.rust-lang.org/std/vec/struct.Vec.html",
        "cppreference:cpp/container/vector": "https://en.cppreference.com/cpp/container/vector",
        "cppcoreguidelines:rf-package": "https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines#rf-package",
        "stroustrup:bs_faq.html#invention": "https://www.stroustrup.com/bs_faq.html#invention",
        "wg14:n3220.pdf": "https://www.open-std.org/jtc1/sc22/wg14/www/docs/n3220.pdf",
        "mdn:Web/JavaScript/Reference/Global_Objects/Array/map": "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array/map",
        "ecma262:indexed-collections.html#sec-array.prototype.map": "https://tc39.es/ecma262/multipage/indexed-collections.html#sec-array.prototype.map",
        "ecma262:#sec-array.prototype.map": "https://tc39.es/ecma262/#sec-array.prototype.map",
    }
    for key, url in cases.items():
        assert docs.web_url(key) == url
        assert docs.recognise(url) == key
    assert docs.recognise("https://docs.python.org/3.12/library/os.html") == "python:library/os.html"
    assert docs.recognise("https://en.cppreference.com/w/c/io/fprintf") == "cppreference:c/io/fprintf"
    assert docs.recognise("https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines#Rf-package") == "cppcoreguidelines:rf-package"
    assert docs.recognise("https://example.com/") is None
    assert docs.web_url("nowhere:x") == ""


def test_manuals_and_listing():
    assert docs.manual_of("python", "library/os.html").id == "python-library"
    assert docs.manual_of("python", "builtins/functions.html").id == "python-library"
    assert docs.manual_of("python", "howto/logging.html").id == "python-docs"
    assert docs.manual_of("cppreference", "cpp/container/vector").id == "cppreference-cpp"
    assert docs.manual_of("cppreference", "c/io/fprintf").id == "cppreference-c"
    assert docs.manual_of("stroustrup", "bs_faq2.html#x").id == "stroustrup-style"
    assert {manual.language for manual in docs.MANUALS} == {"Python", "Rust", "C++", "C", "JavaScript", "TypeScript"}
    books = docs.listing()
    assert len({book.id for book in books}) == len(books)
    assert all(book.key.partition(":")[0] in docs.SITES for book in books)


def test_book_for_uses_the_cached_index():
    assert docs.book_for("rust-book:print.html").title == "The Rust Programming Language"
    assert docs.book_for("rust-std:vec/struct.Vec.html").title == "struct.Vec"  # no index yet
    with client(INDEX_PAGES) as http:
        docs.load_index(http, "rust-std")
    assert docs.book_for("rust-std:vec/struct.Vec.html").title == "std::vec::Vec"


def test_random_page():
    with client(INDEX_PAGES) as http:
        for seed in range(20):
            chooser = random.Random(seed)
            manual = random.Random(seed).choice([m for m in docs.MANUALS if m.site != "wg14"])
            if manual.site not in ("rust-std", "rust-book", "pep"):
                continue
            book = docs.random_page(http, chooser=chooser)
            assert book.source == "docs" and book.key.startswith(manual.site + ":")


# -- TypeScript --------------------------------------------------------------

ES5_DTS = """/// <reference no-default-lib="true"/>

declare var NaN: number;

/**
 * Represents an array.
 */
interface Array<T> {
    /**
     * Gets the length of the array.
     */
    length: number;
    /**
     * Calls a function on each element.
     */
    map<U>(callbackfn: (value: T, index: number, array: T[]) => U, thisArg?: any): U[];
    [n: number]: T;
    readonly [Symbol.unscopables]: object;
}

interface ArrayConstructor {
    new (arrayLength?: number): any[];
    isArray(arg: any): arg is any[];
}

declare var Array: ArrayConstructor;

/**
 * Make all properties in T optional
 */
type Partial<T> = {
    [P in keyof T]?: T[P];
};

type Record<K extends keyof any, T> = {
    [P in K]: T;
};
"""
TS_SIDEBAR = """<html><body><nav><a href="/docs/">Docs</a>
<a href="/docs/handbook/intro.html">Handbook</a><a href="/docs/handbook/2/narrowing.html">Narrowing</a>
<a href="/docs/handbook/2/narrowing.html#typeof">again</a><a href="/play">Playground</a></nav></body></html>"""
TS_UTILITY = """<html><body><div id="handbook-content"><h1>Utility Types</h1>
<h2 id="partialtype"><a href="#partialtype" class="anchor before"><svg></svg></a>Partial&lt;Type&gt;</h2>
<p>Constructs a type with all properties of Type set to optional.</p>
<pre class="shiki twoslash lsp"><div class="language-id">ts</div><div class='code-container'><code><div class='line'><span>type</span><span> A = Awaited&lt;Promise&lt;string&gt;&gt;;</span></div><div class='meta-line'><span class='popover-prefix'>    </span><span class='popover'><div class='arrow'></div>type A = string</span></div><div class='line'>&nbsp;</div><div class='line'>message();</div><span class="error"><span>This expression is not callable.</span><span class="code">2349</span></span><span class="error-behind">This expression is not callable.</span></code></div></pre>
<h2 id="requiredtype">Required&lt;Type&gt;</h2><p>Elsewhere.</p></div></body></html>"""
TS_PAGES = {
    **INDEX_PAGES,
    "https://www.typescriptlang.org/docs/handbook/intro.html": TS_SIDEBAR.encode(),
    "https://www.typescriptlang.org/docs/handbook/utility-types.html": TS_UTILITY.encode(),
    f"https://raw.githubusercontent.com/microsoft/TypeScript/{docs.TS_RELEASE}/src/lib/es5.d.ts": ES5_DTS.encode(),
}


def test_dts_index():
    entries = docs._dts(ES5_DTS, "es5.d.ts")
    names = [entry[0] for entry in entries]
    assert names == [
        "NaN", "Array<T>", "Array.length", "Array.map", "Array.Symbol.unscopables", "ArrayConstructor",
        "ArrayConstructor.isArray", "Partial<T>", "Record<K extends keyof any, T>",
    ]
    assert ["Array.map", "method", "es5.d.ts#Array.map"] in entries
    assert ["Array<T>", "interface", "es5.d.ts#Array"] in entries  # declare var Array shares the page
    assert not [entry for entry in docs._dts(ES5_DTS, "dom.generated.d.ts") if entry[1] in ("method", "property")]


def test_dts_declarations():
    partial = docs.dts_declaration(ES5_DTS, "Partial")
    assert partial.startswith("/**\n * Make all properties in T optional\n */\ntype Partial<T> = {")
    assert partial.endswith("};") and "Record" not in partial
    array = docs.dts_declaration(ES5_DTS, "Array")
    assert "interface Array<T> {" in array and "declare var Array: ArrayConstructor;" in array
    assert "isArray" not in array
    member = docs.dts_declaration(ES5_DTS, "Array.map")
    assert member.startswith("interface Array<T> { …\n    /**")
    assert "Calls a function on each element." in member and "map<U>(" in member and "length" not in member
    with pytest.raises(BookNotAvailable):
        docs.dts_declaration(ES5_DTS, "Nothing")


def test_typescript_index_and_search():
    pages = docs._typescript_pages(TS_SIDEBAR, "docs/handbook/intro.html")
    assert pages == [
        ["Handbook", "page", "docs/handbook/intro.html"],
        ["Narrowing", "page", "docs/handbook/2/narrowing.html"],
    ]
    assert docs._typescript_pages(TS_UTILITY, "docs/handbook/utility-types.html") == [
        ["Partial<Type>", "utility type", "docs/handbook/utility-types.html#partialtype"],
        ["Required<Type>", "utility type", "docs/handbook/utility-types.html#requiredtype"],
    ]
    seen: list[str] = []
    with client(TS_PAGES, seen) as http:
        books = docs.search(http, "Partial lang:ts")
        assert titles(books)[:2] == ["Partial<Type>", "Partial<T>"]
        assert books[1].subjects == "TypeScript · TypeScript standard library declarations · type in lib.es5.d.ts"
        assert titles(docs.search(http, "Array.map typescript"))[0] == "Array.map"
        assert titles(docs.search(http, "narrowing ts")) == ["Narrowing"]
        assert all(not book.subjects.startswith("TypeScript") for book in docs.search(http, "map js"))
    assert {httpx.URL(url).host for url in seen} >= {"www.typescriptlang.org", "raw.githubusercontent.com"}


def test_typescript_pages_are_read():
    with client(TS_PAGES) as http:
        content = docs.fetch_text(http, "typescript:docs/handbook/utility-types.html#partialtype")
        declaration = docs.fetch_text(http, "ts-lib:es5.d.ts#Partial")
    assert content.startswith("PARTIAL<TYPE>\n\nConstructs a type")
    assert "  type A = Awaited<Promise<string>>;\n  // type A = string\n  message();\n  // error: This expression is not callable.\n" in content
    assert "Elsewhere" not in content and "CC-BY-4.0" in content
    from lectern import code

    assert code.language(declaration) == "typescript"
    assert "  type Partial<T> = {" in code.strip(declaration) and "Apache-2.0" in declaration


def test_typescript_addresses():
    cases = {
        "typescript:docs/handbook/2/narrowing.html": "https://www.typescriptlang.org/docs/handbook/2/narrowing.html",
        "ts-lib:es5.d.ts": f"https://github.com/microsoft/TypeScript/blob/{docs.TS_RELEASE}/src/lib/es5.d.ts",
    }
    for key, url in cases.items():
        assert docs.web_url(key) == url
        assert docs.recognise(url) == key
    assert docs.web_url("ts-lib:es5.d.ts#Partial").endswith("/src/lib/es5.d.ts")
    assert docs.recognise("https://github.com/someone/else") is None
    assert docs.manual_of("ts-lib", "es5.d.ts#Partial").language == "TypeScript"


def test_a_book_opens_whole():
    contents = b"""<html><body><div role="main"><h1>The Python Tutorial</h1>
<div class="toctree-wrapper compound"><ul>
<li class="toctree-l1"><a class="reference internal" href="appetite.html">1. Whetting Your Appetite</a></li>
<li class="toctree-l1"><a class="reference internal" href="controlflow.html">4. More Control Flow Tools</a><ul>
<li class="toctree-l2"><a class="reference internal" href="controlflow.html#if-statements">4.1. if Statements</a></li></ul></li>
<li class="toctree-l1"><a class="reference internal" href="https://example.com/">elsewhere</a></li>
</ul></div></div></body></html>"""
    page = "<html><body><div role='main'><h1>{0}</h1><p>{0} text.</p></div></body></html>"
    pages = {
        "https://docs.python.org/3/tutorial/index.html": contents,
        "https://docs.python.org/3/tutorial/appetite.html": page.format("Whetting Your Appetite").encode(),
        "https://docs.python.org/3/tutorial/controlflow.html": page.format("More Control Flow Tools").encode(),
    }
    seen, progress = [], []
    with client(pages, seen) as http:
        content = docs.fetch_text(http, "python:tutorial/", progress=lambda done, total: progress.append((done, total)))
    assert content.startswith("The Python Tutorial\n\nWHETTING YOUR APPETITE")
    assert content.index("Whetting Your Appetite text.") < content.index("More Control Flow Tools text.")
    assert "example.com" not in " ".join(seen) and seen.count("https://docs.python.org/3/tutorial/controlflow.html") == 1
    assert progress == [(0, 2), (1, 2), (2, 2)]
    assert docs.book_for("python:tutorial/").title == "The Python Tutorial"
    assert docs.recognise(docs.web_url("python:tutorial/")) == "python:tutorial/"


def test_typescript_handbook_chapters():
    sidebar = b"""<nav><a href="/docs/handbook/intro.html">The TypeScript Handbook</a>
<a href="/docs/handbook/2/basic-types.html">The Basics</a><a href="/docs/handbook/2/narrowing.html#x">Narrowing</a>
<a href="/docs/handbook/2/basic-types.html">again</a><a href="/docs/handbook/utility-types.html">Utility Types</a></nav>"""
    assert docs.chapters(sidebar.decode(), "typescript", "docs/handbook/intro.html") == [
        "docs/handbook/intro.html", "docs/handbook/2/basic-types.html", "docs/handbook/2/narrowing.html",
    ]


def test_ecma_opens_the_single_page_edition():
    spec = b"""<html><body><div id="spec-container"><emu-clause id="sec-intro"><h1>Introduction</h1><p>Intro.</p></emu-clause>
<emu-clause id="sec-other"><h1>Other</h1><p>All of it.</p></emu-clause></div></body></html>"""
    with client({"https://tc39.es/ecma262/": spec}) as http:
        content = docs.fetch_text(http, "ecma262:")
    assert "Intro." in content and "All of it." in content
    assert docs.web_url("ecma262:") == "https://tc39.es/ecma262/"
