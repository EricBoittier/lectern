# Lectern

A reading desk for the terminal. Search Project Gutenberg, Wikipedia, the
Internet Archive, arXiv and more from one box, read in comfort, highlight, take
notes that live in Neovim and Obsidian.

![Searching, highlighting, taking notes and grepping saved texts](docs/demo.gif)

> **Credit where it is due.** Lectern grew out of
> [gutenberg-tui](https://github.com/simontjell/gutenberg-tui) by
> [Simon Tjell](https://github.com/simontjell), written together with Claude
> Fable 5.1. The catalogue, search, reader and shelf at its heart are theirs.
> See [Credits](#credits).

## What it does

- **One search box, many sources** — Project Gutenberg, Wikipedia, Wikisource,
  Wikibooks, the Internet Archive, arXiv, Europe PMC, Hacker News, GitHub, Hugging
  Face, RSS feeds, and any web page, PDF, EPUB, DOI or arXiv number.
- **A search language** — phrases, exclusions, fields, dates, authors' lifetimes.
- **Formulas** — LaTeX and MathML, drawn in kitty and Ghostty, as Unicode elsewhere.
- **Code** — repositories, diffs and pull requests, coloured, with the same notes.
- **Notes** — highlights in four colours, mirrored both ways to one Markdown file per
  text, with your own Neovim running beside the page.
- **Previews** — a summary or the opening lines of whatever is highlighted.
- **Familiar hands** — Vim keys, a which-key menu, Telescope-like pickers, Flash
  jumps.
- **Reading aids** — emphasised word starts, coloured syllables, quiet function words,
  focus, spacing, a pacer, OpenDyslexic. All off until you want them.
- **Good looks** — kitty's colours, translucency, and image backgrounds that keep
  the text readable.
- **Offline** — what you have opened stays readable. No tracking; the app only ever
  reads from servers. Only GitHub uses a login, the one of your `gh` command.

## Install

Python 3.12+ and [uv](https://docs.astral.sh/uv/):

```bash
uv sync
uv run lectern                   # or ./run.sh
uv run lectern 1706.03762        # open a URL, DOI or arXiv number
uv tool install .                # puts `lectern` on your PATH
```

The first start downloads the Gutenberg catalogue (6 MB); `esc` lets that go on in
the background. It is refreshed weekly, or with `r`. When gutenberg.org is down,
its pglaf.org mirrors are used.

**On macOS, keep the repository out of iCloud** (Documents and Desktop are often
synced). iCloud marks `.venv` as hidden, which makes Python ignore the editable
install (`No module named 'lectern'`), and it can duplicate files inside `.git`.

## Search

Gutenberg is searched as you type, with spelling correction; other sources when
you press `enter`. `?` shows this in the app:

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
kind:pr issue commit user  GitHub; kind:model dataset space paper  Hugging Face
owner/name  owner/name/folder  owner/name kind:pr   browse a GitHub repository
```

A warning says when a source cannot use a filter. Gutenberg's dates are release
dates; use `era:` for when the author lived.

- **Wikipedia, Wikisource, Wikibooks** — in the language chosen with `l`. Works
  split into chapter pages are downloaded whole, at most one per second to respect
  Wikimedia's limits (Dracula takes two minutes).
- **Internet Archive** — freely downloadable items with a text, mostly OCR. Comics,
  magazines, game guides and the like are left out without `kind:any`.
- **arXiv** — searched through DataCite, where arXiv registers its papers (the newest
  take a day or two to appear; `ctrl+o` opens them by number at once). `subject:` takes
  a category such as `cs.LG`. The HTML version is shown if there is one, else the text
  of the PDF.
- **Europe PMC** — full text of open-access life-science papers.
- **Hacker News** — the front page without a query. A story opens with the linked
  article followed by the discussion.
- **GitHub** — without a query, what the people and projects you follow are doing;
  words search repositories. `enter` walks into a repository and its folders,
  `backspace` back out. Pull requests come with description, discussion and diff;
  `o` lists the files of a diff. Needs the [`gh`](https://cli.github.com) command,
  logged in with `gh auth login`; Lectern never sees the token and only sends GETs.
  What you open, private repositories included, is saved like any other text.
- **Hugging Face** — daily papers and trending repositories without a query; models,
  datasets, spaces and papers otherwise. Papers open from arXiv.
- **Feeds** — RSS and Atom, managed with `f`; a site's own address usually works.
- **Docs** — the standard libraries and the manuals of their makers: Python's docs,
  tutorial and PEPs; the Rust book, Reference, Rustonomicon, Rust by Example and `std`;
  cppreference for C and C++, the C++ Core Guidelines (Stroustrup and Sutter) and
  Stroustrup's FAQs and papers; the C standard's free drafts (N1570, N3220); MDN and
  ECMA-262; the TypeScript Handbook and its standard library declarations (`lib.*.d.ts`). Names find their page (`str.split`, `std::vector`, `Vec`, `printf`,
  `Array.prototype.map`, `Partial`); `lang:rust`, `lang:ts` and the like narrow it. Only freely licensed texts
  are included; books such as Stroustrup's or K&R are not.
- **Start pages** — before a search, each tab shows what it finds for your rabbit holes,
  then what is popular there: Gutenberg's and the Archive's most downloaded, Wikipedia's
  featured and most read, featured works of Wikisource and Wikibooks, new arXiv papers
  in cs.LG and cs.AI, the manuals of Docs.
- **`R`** — a few texts at random from the tab's index.
- **`ctrl+o`** — anything else. A DOI opens the open-access full text if arXiv or
  Europe PMC has it, else the publisher's page.

## Keys

**Lists**

- `enter` read, `a` add to shelf, `i` details, `p` preview
- `ctrl+t` `t` `T` switch source, `/` search, `?` search help
- `ctrl+o` open anything, `f` feeds, `b` browse Gutenberg, `s` shelf, `R` a few texts at
  random from this tab
- `l` wiki language, `,` settings, `r` refresh the catalogue, `q` quit

**Reader**

- `j` `k` line, `ctrl+d` `ctrl+u` half page, `ctrl+f` `b` page, `g` `G` ends
- `/` search (smartcase), `n` `N` matches, `esc` clears the search
- `s` jump: two characters, then a label; `o` outline
- `v` select, at first a sentence; `v` or `space` anchors, then `h` `j` `k` `l` `{`
  `}` move, `V` takes the paragraph, `o` swaps ends. `enter` highlights, `1`–`4` with
  a colour, `c` adds a note, `y` copies. Dragging the mouse selects too.
- `c` note on this paragraph, `[` `]` previous/next highlight
- `m` notes panel (`enter` jump, `e` edit, `x` colour, `d` delete); `ctrl+h` `ctrl+l`
  move between text and panel, `alt+h` `alt+l` resize it
- `e` notes in your editor beside the text, `E` the text itself; `alt+h` or `ctrl+w h`
  goes back to the text, showing the passage whose quote the cursor is in (Neovim), `e`
  to the editor. `O` opens the note in Obsidian.
- `a` shelf, `i` details, `r` download again, `q` back

**Space opens a menu**

- `space f` find: `f` saved texts, `g` grep them, `w` grep the selection, `r` recent,
  `n` notes, `t` TODOs in notes, `.` resume the last search
- `space b` background: `t` translucent, `i` image, `p` images of the page, `n` next
  page image, `+` `-` stronger/fainter, `o` off
- `space x` text: `s` outline, `f` formulas as pictures or text
- `space w r` restore the last text

Pickers understand fzf's syntax (`'exact ^prefix suffix$ !not`); `ctrl+n` `ctrl+p`
move, `ctrl+d` `ctrl+u` scroll the preview.

## Reading aids

`space r` opens a menu with a live sample; `R` in the text switches everything on or
off. `P` starts the pacer, which moves a mark from word to word (`+` `-` speed, `esc`
stops).

- **Word starts** — the first letters of each word stand out, by weight, colour or both
- **Syllables** — in alternating colours
- **Small words** — articles, prepositions and the like step back
- **Sentences** — every other one in another colour
- **Focus** — everything but the current paragraph or line steps back
- **Line spacing**, **column width**, **pacer speed**
- **Font** — switches kitty to OpenDyslexic and back, in all its windows. Shown in
  kitty with a `kfont` script in its configuration directory. Elsewhere set your
  terminal's font to *OpenDyslexicM Nerd Font Mono* (from
  [Nerd Fonts](https://www.nerdfonts.com)). It has no bold: choose emphasis by colour.

Syllables and function words follow the language of the text. Colours are kept at a
contrast of at least 4.5:1 on the plain background. Program text is left alone.

## Formulas

Inline formulas become Unicode (`E = mc²`, `∑ᵢ₌₁ⁿ xᵢ ∈ ℝᵈ`). Displayed ones are
drawn in terminals with kitty's Unicode placeholders, also inside tmux with `set -g
allow-passthrough on`; everywhere else they are Unicode too. They can be searched,
highlighted and copied either way. Saved files keep the LaTeX source. Formulas in
PDFs are not recognised. Texts saved by earlier versions need `r` once.

## Notes, Neovim and Obsidian

Highlights and notes are mirrored to one Markdown file per text. Choose an Obsidian
vault with `,`; without one the files are in `notes/` of the data directory. Edit
notes in the app, in Neovim (`e`) or in Obsidian (`O`): the text below each quote is
read back when the app regains focus. Everything outside the two `%% lectern %%`
markers is yours and never changed. Deleting a quote in the file does not delete the
highlight; use `d` in the notes panel.

The editor is `$VISUAL` or `$EDITOR`, else Neovim, in a panel beside the text with
your own configuration; what you save shows up in the text at once. Editors with a
window of their own open there. `contrib/nvim` is a small plugin;
with lazy.nvim:

```lua
{ dir = "/path/to/lectern/contrib/nvim", cmd = { "Lectern", "LecternHere" } }
```

`:Lectern [url]` opens the reader in a tab, `:LecternHere` the link under the cursor.
Inside Neovim, `e` and `E` open a split of that Neovim instead of a panel. Either way
they are ordinary buffers, so plugins that work on buffers and selections, AI
assistants among them, work on your texts and notes. If `lectern` is not on your `PATH`, set
`vim.g.lectern_command = { "/path/to/lectern/run.sh" }`.

## Notebook and citations

The notebook holds notes on topics rather than texts, grouped in rabbit holes: a
rabbit hole "Recursive self-improvement" might hold "Gödel machines" and "Seed AI".
Each rabbit hole is a folder with an index note of its name that lists its notes (kept
up to date; write your own words above or below the list). `space n o` lists rabbit
holes and their notes, or starts a rabbit hole from what you type; in one, a new title
makes a note. `space n h` lists the notes of the current rabbit hole. Notes open in
your editor over the whole window; `alt+h` or `ctrl+w h` goes back to the text and
`space n n` returns to the note with the editor as you left it. In a text, `v` then
`n` quotes the selection into the note, `space n q` the paragraph (or selection). Each
quote is also a highlight, links to it in the text's own note (`[[Emma#^gt-12]]`),
and cites the text as `[@austen2004emma]` from `references.bib` beside the notes. The
notes are a folder of the Obsidian vault (`Notebook`, changed with `,`), so Obsidian,
Pandoc and citation plugins see them as they are.

`space c` makes BibTeX for this text, the shelf, or everything read, shelved or
annotated (copied; `w` saves a `.bib`), and sends texts to Zotero: Zotero desktop must
be running. `space c f` searches the Zotero library and opens the item, which needs
Zotero's local API (Settings › Advanced › "Allow other applications on this computer
to communicate with Zotero").

## Calendar

`space d` shows a month: a dot marks the days you read (cyan), highlighted (yellow),
wrote in the notebook (magenta) or have a daily note (green). `h` `l` `j` `k` move by
day and week, `[` `]` by month, `t` back to today; the list beside it holds the day's
texts, highlights and notes, and `enter` opens one. `d` opens the day's daily note,
`space D` today's: they follow the vault's settings for Obsidian's Daily notes (folder,
date format, template), so it is the note Obsidian opens. Every screen shows a clock.

## Appearance

With kitty modes in `~/.config/kitty/.kmode` and `modes/*.conf`, the app wears their
colours and follows changes. Image backgrounds use kitty's graphics; in other
terminals, tmux and Neovim the cells behind the text are coloured instead. Images are
tinted as far as body text needs (contrast 4.5:1). "Images of the page" works for web
pages, feeds, Hacker News, wikis and arXiv HTML, and uses the cover for Gutenberg and
the Internet Archive. `LECTERN_GRAPHICS=kitty` or `cells` overrides the detection.

## Data

`~/.local/share/lectern/` on Linux, `~/Library/Application Support/lectern/` on
macOS, or the directory named by `LECTERN_DATA`. An existing `gutenberg-tui`
directory keeps being used.

## Development

```bash
uv run pytest
uv run python docs/make-demo-gif.py /tmp/lectern-demo   # needs a catalogue there
```

`docs/superpowers/specs/` holds the original design of gutenberg-tui.

## Credits

- **[Simon Tjell](https://github.com/simontjell)** created
  [gutenberg-tui](https://github.com/simontjell/gutenberg-tui), with **Claude Fable
  5.1** as co-author of every commit: the design, the catalogue and its full-text
  search, the reader, the shelf and browsing.
- **[Eric Boittier](https://github.com/EricBoittier)** turned it into Lectern, with
  **Claude Opus 5.5** as co-author.
- Texts come from [Project Gutenberg](https://www.gutenberg.org), the
  [Wikimedia](https://www.wikimedia.org) projects, the
  [Internet Archive](https://archive.org), [arXiv](https://arxiv.org) (search by
  [DataCite](https://datacite.org)),
  [Europe PMC](https://europepmc.org), [GitHub](https://github.com), [Hugging
  Face](https://huggingface.co) and [Hacker News](https://news.ycombinator.com) (search
  by [Algolia](https://hn.algolia.com)). Thank you to arXiv for use of its
  open access interoperability.
- Built with [Textual](https://textual.textualize.io),
  [httpx](https://www.python-httpx.org), [lxml](https://lxml.de),
  [trafilatura](https://trafilatura.readthedocs.io),
  [pypdf](https://pypdf.readthedocs.io), [pyte](https://pyte.readthedocs.io),
  [Pygments](https://pygments.org), [Pyphen](https://pyphen.org),
  [stop-words](https://github.com/Alir3z4/python-stop-words), [markdown-it-py](https://markdown-it-py.readthedocs.io), [Pillow](https://python-pillow.github.io),
  [ziamath](https://ziamath.readthedocs.io), [resvg](https://github.com/linebender/resvg)
  and [pylatexenc](https://pylatexenc.readthedocs.io).

gutenberg-tui carries no licence, so none is granted here either; ask its author
before reusing the code.
