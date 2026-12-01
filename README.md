# Lectern

Search, read and annotate texts in the terminal: [Project
Gutenberg](https://www.gutenberg.org), Wikipedia, Wikisource, Wikibooks, the
[Internet Archive](https://archive.org), arXiv, Europe PMC, OpenAlex, Hacker
News, RSS feeds and any URL. No account is involved; the app only makes plain
HTTP GETs. (Formerly gutenberg-tui.)

![The app in its earlier form as gutenberg-tui](docs/demo.gif)

## Install and run

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run lectern                  # or ./run.sh
uv run lectern 1706.03762       # open a URL, DOI or arXiv number directly
```

On first start the app downloads the Gutenberg catalogue (about 6 MB) and indexes
it; `esc` lets that continue in the background. It is refreshed weekly, or with
`r`. When gutenberg.org is down, the official pglaf.org mirrors are used.

If `uv run lectern` says `No module named 'lectern'`, the repository is probably
in a folder synced by iCloud, which marks everything in `.venv` as hidden so that
Python ignores the editable install. Keep the environment elsewhere:

```bash
rm -rf .venv
uv venv ~/.local/share/venvs/lectern
ln -s ~/.local/share/venvs/lectern .venv
uv sync
```

## Search

Gutenberg is searched as you type, with spelling correction; the other sources
when you press `enter`. `?` shows this help:

```
pride prejudice            every word
"pride and prejudice"      a phrase
'pride                     the exact word, not a prefix
-zombies  !zombies         not this word
author:austen title:emma subject:gothic lang:fr
date:1850..1900  date:2024-05  date:1890s  date:30d
after:2020  before:2024-06
era:1800..1850             the author was alive then (Gutenberg only)
sort:new  sort:old  sort:title
kind:any                   Internet Archive: magazines, comics etc. too
```

A warning says when a source cannot use a filter. Gutenberg's dates are release
dates; use `era:` for when the author lived.

- Wikipedia, Wikisource, Wikibooks: in the language chosen with `l`. Works split
  into chapter pages are downloaded whole, at most one chapter per second to
  respect Wikimedia's rate limits (Dracula: 2 minutes).
- Internet Archive: freely downloadable items with a text, mostly OCR. Comics,
  magazines, game guides and the like are left out unless you add `kind:any`.
- arXiv: the HTML version if there is one, else the text of the PDF. Formulas are
  shown as LaTeX source.
- Europe PMC: full text of open-access life-science papers.
- OpenAlex: open-access papers, or look up a DOI; the best free copy that can be
  read, else the abstract. Set `OPENALEX_API_KEY` to use your own budget.
- Hacker News: the front page without a query. A story opens with the linked
  article followed by the discussion.
- Feeds: RSS and Atom, managed with `f`; a site's own address usually works too.
- `ctrl+o`: any web page, PDF, EPUB, text file, DOI, arXiv number or link to the
  sites above.

## Keys

Lists

- `enter` read, `a` add to shelf, `i` details, `p` preview
- `ctrl+t` `t` `T` switch source, `/` search, `?` search help
- `ctrl+o` open anything, `f` feeds, `b` browse Gutenberg, `s` shelf
- `l` wiki language, `,` settings, `r` refresh the catalogue, `q` quit

Reader

- `j` `k` line, `ctrl+d` `ctrl+u` half page, `ctrl+f` `b` page, `g` `G` ends
- `/` search (smartcase), `n` `N` matches, `esc` clears the search
- `s` jump: two characters, then a label; `o` outline
- `v` select: first at a sentence; `v` or `space` anchors, then `h` `j` `k` `l`
  `{` `}` move, `V` takes the paragraph, `o` swaps ends. `enter` highlights, `1`
  to `4` with a colour, `c` adds a note, `y` copies. Dragging the mouse selects too.
- `c` note on this paragraph, `[` `]` previous/next highlight
- `m` notes panel (`enter` jump, `e` edit, `x` colour, `d` delete);
  `ctrl+h` `ctrl+l` move between text and panel, `alt+h` `alt+l` resize it
- `e` notes in the editor, `E` the text in the editor, `O` open in Obsidian
- `a` shelf, `i` details, `r` download again, `q` back

Space opens a menu

- `space f` find: `f` saved texts, `g` grep them, `w` grep the selection, `r`
  recent, `n` notes, `t` TODOs in notes, `.` resume the last search
- `space b` background: `t` translucent, `i` image, `p` images of the page, `n`
  next page image, `+` `-` stronger/fainter, `o` off
- `space w r` restores the last text, `space x s` is the outline

Pickers understand fzf's syntax (`'exact ^prefix suffix$ !not`) and preview the
selection; `ctrl+n` `ctrl+p` move, `ctrl+d` `ctrl+u` scroll the preview.

## Notes, Neovim and Obsidian

Highlights and notes are mirrored to one Markdown file per text. Choose an
Obsidian vault with `,`; without one the files are in `notes/` of the data
directory. Notes can be edited in the app, in Neovim (`e`) or in Obsidian (`O`):
the text below each quote is read back when the app regains focus. Everything
outside the two `%% lectern %%` markers is yours and never changed. Deleting a
quote in the file does not delete the highlight; use `d` in the notes panel.

The editor is `$VISUAL` or `$EDITOR`, else Neovim. `contrib/nvim` is a small
plugin; with lazy.nvim:

```lua
{ dir = "/path/to/this/repository/contrib/nvim", cmd = { "Lectern", "LecternHere" } }
```

`:Lectern [url]` opens the reader in a tab, `:LecternHere` the link under the
cursor. Inside Neovim, `e` opens the note file as a tab of that Neovim. If
`lectern` is not on your `PATH`, set for example
`vim.g.lectern_command = { "/path/to/this/repository/run.sh" }`.

## Appearance

With kitty modes in `~/.config/kitty/.kmode` and `modes/*.conf`, the app wears
their colours and follows changes. Image backgrounds use kitty's graphics; in
other terminals, tmux and Neovim the cells behind the text are coloured instead.
Images are tinted as far as the text needs (contrast 4.5:1 for body text). Set
`LECTERN_GRAPHICS` to `kitty` or `cells` to choose yourself. "Images of the page"
works for web pages, feeds, Hacker News, wikis and arXiv HTML, and uses the cover
for Gutenberg and the Internet Archive.

## Data

Everything lives in `~/.local/share/lectern/` on Linux, `~/Library/Application
Support/lectern/` on macOS, or the directory named by `LECTERN_DATA`. An existing
`gutenberg-tui` directory keeps being used. Opened texts can be read offline.

## Development

```bash
uv run pytest
```
