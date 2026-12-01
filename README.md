# gutenberg-tui

A terminal UI for [Project Gutenberg](https://www.gutenberg.org), Wikipedia,
Wikisource, Wikibooks, the [Internet Archive](https://archive.org), Standard
Ebooks, arXiv, Europe PMC, OpenAlex, Hacker News, RSS feeds and any URL: search,
read in the terminal, search inside a text, and keep a personal shelf saved
locally. No account or login is involved; the app only makes plain HTTP GETs.

![Searching for Jane Austen, reading and searching inside a book, the shelf and the browse screen](docs/demo.gif)

## Install and run

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
./run.sh
```

On first start the app downloads the Gutenberg catalogue (about 6 MB) and
indexes it locally. It refreshes the catalogue in the background when it is
more than a week old, or on demand with `r`. When gutenberg.org is down, the official pglaf.org mirrors
are used instead.

If `uv run gutenberg-tui` says `No module named 'gutenberg_tui'`, the repository
is probably in a folder synced by iCloud. iCloud marks everything in `.venv` as
hidden, and Python then ignores the editable install. Keep the environment
outside the synced folder:

```bash
rm -rf .venv
uv venv ~/.local/share/venvs/gutenberg-tui
ln -s ~/.local/share/venvs/gutenberg-tui .venv
uv sync
```

## Sources

- Gutenberg: searched instantly in the local catalogue.
- Wikipedia, Wikisource, Wikibooks: searched online, in the language chosen
  with `l`. Works split into chapter pages are downloaded whole, at most one
  chapter per second to respect Wikimedia's rate limits (Dracula: 2 minutes).
- Internet Archive: the plain text (usually OCR, so expect scanning errors) of
  freely downloadable items. Lending-library items are left out. Results are
  the most downloaded first.
- Standard Ebooks: proofread public-domain books.
- arXiv: the HTML version of a paper if there is one, else the text of the PDF.
  Formulas are shown as LaTeX source.
- Europe PMC: full text of open-access life-science papers.
- OpenAlex: search open-access papers, or look up a DOI. The best free copy that
  can be read is shown, else the abstract. Works without a key on a small shared
  daily budget; set `OPENALEX_API_KEY` to use your own.
- Hacker News: the front page without a query. A story opens with the linked
  article followed by the discussion.
- Feeds: RSS and Atom, managed with `f`. A site's own address works too if it
  announces a feed.
- `ctrl+o`: read a web page, PDF, EPUB, text file, DOI, arXiv number or a link to
  any of the sites above.

Saved texts do not change; press `r` in the reader to download one again.

## Keys

Search screen

| Key | Action |
|-----|--------|
| type | search title, author, subject, bookshelf (prefix matching) |
| `enter` | in the search box: search an online source |
| `ctrl+t` | next source (in the results also `t` / `T`) |
| `ctrl+o` | open a URL, DOI or arXiv number (in the results also `o`) |
| `f` | manage feeds (in the results) |
| `l` | wiki language (in the results) |
| `↓` / `enter` | move from the search box to the results |
| `/` | back to the search box |
| `enter` | read the highlighted book |
| `a` | add to shelf (downloads the text) |
| `i` | book details |
| `b` | browse by bookshelf or language |
| `s` | my shelf |
| `r` | re-download the catalogue |
| `q` | quit |

Browse: `t` switches between bookshelves and languages, `tab` moves between
panes, `esc` goes back. Shelf: `d` removes the book and its local file.

Reader

| Key | Action |
|-----|--------|
| `j` `k` `↑` `↓` | scroll a line |
| `space` `b` `pgdn` `pgup` | scroll a page |
| `g` `G` | start / end |
| `/` | search in the book, then `n` / `N` for next / previous match |
| `a` | add to shelf |
| `i` | book details |
| `r` | download again |
| `esc` `q` | back |

The header shows the position in percent and, while searching, the current
match. Reading positions are remembered for books on the shelf.

## Data

Everything lives in `~/.local/share/gutenberg-tui/` on Linux,
`~/Library/Application Support/gutenberg-tui/` on macOS (or the directory named by
`GUTENBERG_TUI_DATA`): `catalog.db` holds the catalogue index, the shelf and
reading positions; `books/` holds downloaded texts. Books you have
opened once or added to the shelf can be read offline.

## Development

```bash
uv run pytest
```

The design is described in `docs/superpowers/specs/`.
