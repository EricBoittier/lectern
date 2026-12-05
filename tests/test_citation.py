import re

from lectern.catalog import Book
from lectern.citation import Reference, bibliography, bibtex, bibtex_key, from_book
from lectern.remote import make_book


def gutenberg(authors="Austen, Jane, 1775-1817", title="Pride and Prejudice", issued="1998-06-01"):
    return Book(1342, title, authors, "en", "Courtship -- Fiction; Sisters -- Fiction", "Category: Novels", issued)


def balanced(text: str) -> bool:
    depth = 0
    for match in re.finditer(r"\\.|[{}]", text):
        if match.group(0) == "{":
            depth += 1
        elif match.group(0) == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def test_gutenberg_book():
    ref = from_book(gutenberg(), accessed="2026-12-05")
    assert ref.kind == "book"
    assert ref.authors == ("Austen, Jane",)
    assert (ref.year, ref.date, ref.publisher, ref.language) == ("1998", "1998-06-01", "Project Gutenberg", "en")
    assert ref.url == "https://www.gutenberg.org/ebooks/1342"
    assert ref.keywords == ("Courtship -- Fiction", "Sisters -- Fiction")
    assert ref.accessed == "2026-12-05" and ref.lectern_id == 1342


def test_gutenberg_names_lose_dates_roles_and_placeholders():
    authors = "Dickens, Charles, 1812-1870; Leech, John, 1817-1864 [Illustrator]"
    assert from_book(gutenberg(authors)).authors == ("Dickens, Charles",)
    assert from_book(gutenberg("Plato, 428? BCE-348? BCE")).authors == ("Plato",)
    assert from_book(gutenberg("Wells, H. G. (Herbert George), 1866-1946")).authors == ("Wells, H. G.",)
    assert from_book(gutenberg("Smith, John, -1700; Doe, Jane, 1650-")).authors == ("Smith, John", "Doe, Jane")
    assert from_book(gutenberg("Various")).authors == ()
    assert from_book(gutenberg("Carroll, Lewis, 1832-1898 [Editor]")).authors == ("Carroll, Lewis",)


def test_gutenberg_subtitle_lines_are_joined():
    assert from_book(gutenberg(title="Alice\r\nIllustrated")).title == "Alice: Illustrated"


def test_arxiv_preprint():
    book = make_book(
        "arxiv", "1706.03762v5", "Attention Is All You Need", authors="Vaswani, Ashish; Shazeer, Noam",
        subjects="Computation and Language (cs.CL); Machine Learning (cs.LG)", issued="2017-06-12",
    )
    ref = from_book(book)
    assert ref.kind == "preprint"
    assert ref.arxiv == "1706.03762v5" and ref.doi == "10.48550/arXiv.1706.03762"
    assert ref.arxiv_class == "cs.CL" and ref.authors == ("Vaswani, Ashish", "Shazeer, Noam")
    assert ref.url == "https://arxiv.org/abs/1706.03762v5"
    entry = bibtex(ref)
    assert entry.startswith("@misc{vaswani2017attention,\n")
    assert "  eprint = {1706.03762v5}," in entry and "  archiveprefix = {arXiv}," in entry
    assert "  primaryclass = {cs.CL}," in entry and "  doi = {10.48550/arXiv.1706.03762}," in entry
    assert "  author = {Vaswani, Ashish and Shazeer, Noam}," in entry
    assert "  title = {{Attention Is All You Need}}," in entry


def test_hugging_face_paper_names_keep_their_order():
    book = make_book("arxiv", "2401.00001", "X", authors="Ashish Vaswani; Noam Shazeer", subjects="Hugging Face paper", issued="2024-01-01")
    ref = from_book(book)
    assert ref.keywords == () and ref.authors == ("Ashish Vaswani", "Noam Shazeer")
    assert bibtex_key(ref) == "vaswani2024x"


def test_epmc_article():
    book = make_book("epmc", "PMC123456", "A study", authors="Smith J, Doe AB, et al.", subjects="Nature", issued="2020-05-01")
    ref = from_book(book)
    assert ref.kind == "article" and ref.container == "Nature"
    assert ref.authors == ("Smith, J.", "Doe, A. B.")
    assert ref.url == "https://europepmc.org/article/PMC/PMC123456"
    entry = bibtex(ref)
    assert entry.startswith("@article{smith2020study,") and "  journal = {Nature}," in entry
    assert "PMCID: PMC123456" in entry


def test_wikis():
    ref = from_book(make_book("wikipedia", "en:Ada Lovelace", "Ada Lovelace", language="en", issued="2026-11-30"))
    assert (ref.kind, ref.publisher, ref.authors, ref.language) == ("encyclopedia", "Wikipedia", (), "en")
    assert ref.url == "https://en.wikipedia.org/wiki/Ada_Lovelace"
    assert bibtex_key(ref) == "wikipedia2026ada"
    assert "  howpublished = {Wikipedia}," in bibtex(ref)
    ref = from_book(make_book("wikisource", "de:Faust", "Faust"))
    assert (ref.kind, ref.publisher, ref.language) == ("webpage", "Wikisource", "de")


def test_github():
    repo = make_book("github", "repo:psf/requests", "psf/requests", authors="A simple HTTP library", issued="2024-02-03")
    ref = from_book(repo)
    assert (ref.kind, ref.authors, ref.publisher, ref.note) == ("software", ("psf",), "GitHub", "A simple HTTP library")
    assert ref.url == "https://github.com/psf/requests"
    entry = bibtex(ref)
    assert entry.startswith("@software{psf2024psf,") and "  author = {{psf}}," in entry
    issue = from_book(make_book("github", "issue:psf/requests#12", "#12 It broke", authors="some_user", bookshelves="psf/requests"))
    assert (issue.kind, issue.authors, issue.container) == ("forum", ("some_user",), "psf/requests")
    assert "  author = {{some\\_user}}," in bibtex(issue)
    commit = from_book(make_book("github", "commit:psf/requests@abc", "Fix it", authors="Jane Doe", bookshelves="psf/requests"))
    assert (commit.kind, commit.authors) == ("software", ("Jane Doe",))
    release = from_book(make_book("github", "release:psf/requests:v2.0", "Version 2", bookshelves="psf/requests"))
    assert release.note == "Release v2.0" and release.authors == ("psf",)
    folder = from_book(make_book("github", "dir:psf/requests:src", "▸ src/", subjects="psf/requests"))
    assert folder.title == "src" and folder.container == "psf/requests"


def test_hugging_face_hub():
    dataset = from_book(make_book("hf", "dataset:squad/v2", "squad/v2", issued="2023-01-01"))
    assert (dataset.kind, dataset.authors, dataset.publisher) == ("dataset", ("squad",), "Hugging Face")
    assert bibtex(dataset).startswith("@dataset{")
    model = from_book(make_book("hf", "model:google/bert", "google/bert"))
    assert (model.kind, model.note) == ("software", "Model")


def test_hacker_news_and_web():
    hn = from_book(make_book("hn", "42", "Show HN: Thing", authors="pg", issued="2024-01-01"))
    assert (hn.kind, hn.authors, hn.publisher, hn.url) == ("forum", ("pg",), "Hacker News", "https://news.ycombinator.com/item?id=42")
    web = from_book(make_book("web", "https://b.example/post", "A post", authors="Blog & Co", issued="2023-01-02"))
    assert (web.kind, web.authors, web.publisher, web.url) == ("webpage", (), "Blog & Co", "https://b.example/post")
    assert "  howpublished = {Blog \\& Co}," in bibtex(web)
    paper = from_book(make_book("web", "https://doi.org/10.1000/xyz123", "Paper", authors="doi.org"))
    assert (paper.kind, paper.doi) == ("article", "10.1000/xyz123")
    preprint = from_book(make_book("web", "https://arxiv.org/pdf/2101.00001v2", "Paper"))
    assert (preprint.kind, preprint.arxiv, preprint.doi) == ("preprint", "2101.00001v2", "10.48550/arXiv.2101.00001")


def test_key_folds_skips_stop_words_and_deduplicates():
    ref = Reference("book", "The Œuvre of Émile", authors=("Zoë Ångström",), year="1900")
    assert bibtex_key(ref) == "angstrom1900oeuvre"
    taken = {"angstrom1900oeuvre"}
    assert bibtex_key(ref, taken) == "angstrom1900oeuvrea"
    assert bibtex_key(ref, taken) == "angstrom1900oeuvreb"
    assert "angstrom1900oeuvreb" in taken
    assert bibtex_key(Reference("webpage", "On the a of")) == "anon"
    assert bibtex_key(Reference("book", "A Tale", authors=("Dickens, Charles",))) == "dickenstale"


def test_escaping_and_unicode():
    ref = Reference(
        "webpage", "50% of R&D costs $5 #1 a_b {x} ~y^ \\z", authors=("Müller, Jörg", "Smith and Sons", "ACME"),
        url="https://example.com/a_b%20c?x=1&y=#frag", note="Café", accessed="2026-12-05",
    )
    entry = bibtex(ref, "k")
    assert r"title = {{50\% of R\&D costs \$5 \#1 a\_b \{x\} \textasciitilde{}y\textasciicircum{} \textbackslash{}z}}" in entry
    assert "  author = {Müller, Jörg and {Smith and Sons} and {ACME}}," in entry
    assert "  url = {https://example.com/a_b%20c?x=1&y=#frag}," in entry
    assert "  urldate = {2026-12-05}," in entry and "  note = {Café}" in entry
    assert balanced(entry)


def test_entry_shape():
    entry = bibtex(from_book(gutenberg(), accessed="2026-12-05"))
    assert entry == (
        "@book{austen1998pride,\n"
        "  author = {Austen, Jane},\n"
        "  title = {{Pride and Prejudice}},\n"
        "  publisher = {Project Gutenberg},\n"
        "  year = {1998},\n"
        "  url = {https://www.gutenberg.org/ebooks/1342},\n"
        "  urldate = {2026-12-05},\n"
        "  note = {Project Gutenberg EBook 1342},\n"
        "  keywords = {Courtship -- Fiction, Sisters -- Fiction}\n"
        "}\n"
    )


def test_bibliography_keeps_order_and_unique_keys():
    first = from_book(gutenberg())
    second = from_book(gutenberg(authors="Austen, Jane", title="Persuasion"))
    text = bibliography([first, first, second])
    assert re.findall(r"^@\w+\{([^,]+),", text, re.MULTILINE) == ["austen1998pride", "austen1998pridea", "austen1998persuasion"]
    assert text.count("\n\n@") == 2 and balanced(text)
    assert bibliography([]) == ""
