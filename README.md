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
  Wikibooks, the Internet Archive, arXiv, Europe PMC, Hacker News, Reddit, Bluesky,
  Mastodon, Lobsters, Lemmy, dev.to, news front pages, GitHub, Hugging Face, RSS feeds,
  and any web page, PDF, EPUB, DOI or arXiv number.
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
  reads from servers. Only GitHub uses a login, the one of your `gh` command (Reddit
  and X take API keys of your own, only if you give them).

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

- **Wiki** — free reading: Wikipedia and Project Gutenberg in one tab. Gutenberg's
  catalogue is searched as you type (its books first, labelled), Wikipedia when you press
  `enter`; `kind:gutenberg` or `kind:wiki` keeps one. Before a search it mixes Wikipedia's
  featured and most read with Gutenberg's most downloaded; `ctrl+r` picks from both.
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
- **News and social sites** — each lists its front page without a query (asked for at
  most every five minutes) and opens a post like Hacker News: the post, the article it
  links to, then the replies, threaded six deep. Settings › News sources holds the choices.
  - 👽 **Reddit** — r/popular, or the subreddits of the setting; `r/python` (or
    `r/python+rust`) in the box keeps those, words search. Posts marked NSFW are left out
    unless the setting allows them. Reddit refuses anonymous reading from many networks:
    then give it the keys of a Reddit app of your own (reddit.com/prefs/apps, type
    "script"), as `client_id:client_secret` in the setting (kept in the keychain) or in
    `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET`, and it uses Reddit's API.
  - 🦋 **Bluesky** — "What's Hot" through the public AppView; words search posts.
  - 🐘 **Mastodon** — trending posts and links of one instance (mastodon.social until you
    choose); words read a hashtag, as instances do not search posts without an account.
  - 🦞 **Lobsters** — the hottest stories (`sort:new` the newest); words search.
  - 🐭 **Lemmy** — the Hot posts of one instance (lemmy.world until you choose); words search.
  - 🔧 **dev.to** — the top articles of the day; a word lists its tag (`rust`).
  - 🌍 **Front pages** — the feeds of news sites, nothing to subscribe to: BBC, The Guardian,
    NPR, Ars Technica, The Verge, Techmeme, Quanta and Nature until you choose; also BBC
    World, The New York Times, Al Jazeera, Deutsche Welle, France 24, Le Monde, The
    Economist, the FT, Wired, LWN, Slashdot, Tildes, Science and New Scientist (their names
    are listed in the setting). AP and Reuters offer no public feed, so they are absent.
  - 🐦 **X** — only through X's official API, never scraped, so it is absent until you
    give a bearer token of your own (Settings › News sources, kept in the keychain, or
    `X_BEARER_TOKEN`). Words search the last seven days; a user token also lists your home
    timeline. Shown once the app starts again.
- **GitHub** — without a query, what the people and projects you follow are doing;
  words search repositories. `enter` walks into a repository and its folders,
  `backspace` back out. Pull requests come with description, discussion and diff;
  `o` lists the files of a diff. Needs the [`gh`](https://cli.github.com) command,
  logged in with `gh auth login`; Lectern never sees the token and only sends GETs.
  What you open, private repositories included, is saved like any other text.
- **Hugging Face** — daily papers and trending repositories without a query; models,
  datasets, spaces and papers otherwise. Papers open from arXiv.
- **Feeds** — RSS and Atom, managed with `f`; a site's own address usually works.
- **Mail** — newsletters and messages over IMAP, strictly read-only (nothing is marked
  read). `M` in the lists (or Settings › Mail accounts) adds an account: server, port, user and the folders or
  Gmail labels to show (`INBOX, Newsletters`). The password goes to the macOS Keychain
  (service `lectern-mail`), the Secret Service via `secret-tool` on Linux, or else is
  asked once per session; never to a file. Gmail and iCloud need an app password;
  ordinary IMAP works as is (e.g. `imap.example.org`, port 993). Without a query the tab
  lists the newest messages, newsletters first (date, size and folder beside each);
  `author:`, `title:`, words and `date:` search on the server. A message reads as text,
  links numbered and listed at the end with the attachments, and stays readable
  offline; `space x h` opens its HTML version in the browser. Gmail: list labels, not
  `[Gmail]/All Mail`, which repeats every labelled message.
- **Docs** — the standard libraries and the manuals of their makers: Python's docs,
  tutorial and PEPs; the Rust book, Reference, Rustonomicon, Rust by Example and `std`;
  cppreference for C and C++, the C++ Core Guidelines (Stroustrup and Sutter) and
  Stroustrup's FAQs and papers; the C standard's free drafts (N1570, N3220); MDN and
  ECMA-262; the TypeScript Handbook and its standard library declarations (`lib.*.d.ts`). Names find their page (`str.split`, `std::vector`, `Vec`, `printf`,
  `Array.prototype.map`, `Partial`); `lang:rust`, `lang:ts` and the like narrow it. Only freely licensed texts
  are included; books such as Stroustrup's or K&R are not. Books meant to be read
  through open whole from the catalogue, every chapter in order: the Rust books, the
  Python Tutorial and Language Reference, the TypeScript Handbook, ECMA-262, the Core
  Guidelines and the C drafts. The references (Python's library, `std`, cppreference,
  MDN) open at their contents, and their pages are found by name.
- **Library** — your own books and papers, searched as you type: PDFs, EPUBs, Markdown,
  text and HTML files in the folders you choose (Settings › Library, `,` on the tab;
  ~/Documents and ~/Books until you do), a Calibre library, the files
  attached in Zotero (read from `~/Zotero/zotero.sqlite`, so Zotero need not run) and
  the notes of your Obsidian vault. Titles and authors come from the files' own
  metadata. Indexing runs in the background and only rereads what changed. A book
  found in several places is listed once, its badge naming each (`PDF · Zotero ·
  Calibre`). `kind:pdf`, `kind:epub`, `kind:zotero`, `kind:calibre`, `kind:notes`
  narrow a search; without one, the tab lists what was added last. `kind:shelf` lists
  your shelf (what `a` adds, from any source); `s` opens it, `d` takes a text off.
- **Web search** — the web through DuckDuckGo (no key), Startpage, a SearXNG instance of
  yours (it must allow `format=json`), or with your own API key Brave Search, Kagi or
  Google Programmable Search (Google is never scraped). The engine is chosen with the
  command `websearch_engine`, or for one search with `!ddg`, `!sp`, `!sx`, `!brave`,
  `!kagi` or `!g`; the words go to the engine as typed (`site:`, quotes, `-word`). Keys go
  to the Keychain (service `lectern-websearch`) or the Secret Service, or come from
  `BRAVE_API_KEY`, `KAGI_API_KEY`, `GOOGLE_API_KEY`; never to a file. A result opens in
  the reader, from arXiv, a wiki or GitHub when it is one of theirs.
- **Browser** — the tabs open in Safari, Chrome, Arc, Brave, Edge and Firefox, their
  reading lists, bookmarks (with their folders) and history, one line per address, newest
  first. `kind:tab`, `kind:bookmark`, `kind:reading`, `kind:history`, `kind:safari`,
  `kind:firefox` and so on narrow it. Strictly read-only: databases are copied before
  they are read, and only browsers already running are asked for their tabs (macOS
  asks once whether the terminal may control each: System Settings › Privacy & Security
  › Automation). Safari's files need Full Disk Access for the terminal. Firefox's tabs
  come from its session file. The commands `find_browser` and `browser_tabs` search the
  same in a picker; `open_in_browser` (or `open_in_browser_choose`) sends the text, or the
  one highlighted, to a browser, `browser_links` one of its links, `search_in_browser` the
  search typed.
- **Start pages** — before a search, each tab shows what it finds for your rabbit holes,
  then what is popular there: Gutenberg's and the Archive's most downloaded, Wikipedia's
  featured and most read, featured works of Wikisource and Wikibooks, new arXiv papers
  in the categories of Settings › arXiv (cs.LG and cs.AI until you choose), the manuals of Docs.
- **`ctrl+r`** — a few texts at random from the tab's index (every source of a category).
- **Tabs are categories** — 📚 Library · 📄 Papers (arXiv + Europe PMC) · 💻 Code (GitHub +
  Hugging Face) · 📰 News (Feeds, Hacker News, Reddit, Lobsters, Bluesky, Mastodon, Lemmy,
  dev.to, Front pages) · 📖 Reference (Wikipedia, with Gutenberg's
  books mixed in, + Docs) · 🖼 Images (see [Images](#images)) · 🌐 Web (web search + browser) ·
  📧 Mail, once there is an account.
  A category searches its sources at once and shows each as it answers, a badge per row
  (📑 arXiv 🧬 PMC 🐙 GitHub 🤗 HF 📡 feed 🟧 HN 👽 Reddit 🦞 Lobsters 🦋 Bluesky 🐘 Mastodon
  🐭 Lemmy 🔧 dev.to 🌍 front pages 🐦 X W Wikipedia 📗 Gutenberg 📘 Docs 🔎 web 🧭 browser);
  the status line counts them (`💻 Code · 🐙 12 · 🤗 8 · 1.2s`). `in:hn` (or `kind:hn`,
  `in:github`, `in:pmc`, `in:wiki`, `in:pg`, `in:reddit`, `in:bsky`…) keeps one source. Settings › Tabs shows, hides
  and orders the tabs; `s` there splits a category into its own sources' tabs (or joins them
  again). Gutenberg, Wikisource, Wikibooks and the Internet Archive are tabs of their own,
  hidden at first. The app starts on the tab you left it on.
- **Symbols** — emoji stand in for words in the tabs, rows, status line and the top of the
  `space` menu; Settings › Symbols (or `space a s`) switches to plain words for fonts
  without emoji. Narrow terminals show the tabs' emoji alone.
- **`ctrl+o`** — anything else. A DOI opens the open-access full text if arXiv or
  Europe PMC has it, else the publisher's page.

## Keys

**Lists**

- `enter` read, `a` add to shelf, `i` details, `p` preview
- `ctrl+t` `t` `T` switch source, `/` search, `?` search help
- `ctrl+o` open anything, `f` feeds, `b` browse Gutenberg, `s` the shelf (in the
  Library tab), `ctrl+r` a few texts at random from this tab
- `l` wiki language, `,` settings, `r` refresh the catalogue, `q` quit
- `1`–`9` the tabs (categories), numbered when there is room; a click on a tab works too
- Keys on the list are commands; `/` goes to the search box (a letter that does nothing
  says so once, rather than typing). In the box, `enter` searches and returns to the list,
  `esc` or `↓` return without searching. `space` on the list is always the menu, and
  `ctrl+p` (palette) and `F1` (keys) work from the box too, though not in an editor or chat,
  where every key is the program's.

**Reader**

- `j` `k` line, `ctrl+d` `ctrl+u` half page, `ctrl+f` `b` page, `g` `G` ends. With
  pages turned rather than scrolled, every one of them turns a page (a spread of
  columns), and the wheel does too; with the reading ruler `j` `k` move the ruler
  instead, turning the page at its edge.
- `L` reading ruler on or off; a click puts it on another line
- `K` looks up the selected word (or, without a selection, the first word on the page or
  the ruler's line) in Wiktionary
- `A` reads aloud from the top of the page or the selection, the pacer's mark following
  the voice; `A` again pauses and reads on, `esc` stops. After scrolling away the page
  stays put; `A` brings it back to the voice. `space x a` has all of it.
- `R` reading aids on or off, `P` the pacer
- `Z` (anywhere) zen mode: only the text, without header, footer and status lines;
  `Z` again brings them back. It is remembered for the next start.
- `/` search (smartcase), `n` `N` matches, `esc` clears the search
- `s` jump: two characters, then a label; `o` outline
- `v` select, at first a sentence; `v` or `space` anchors, then `h` `j` `k` `l` `{`
  `}` move, `V` takes the paragraph, `o` swaps ends. `enter` highlights, `1`–`4` with
  a colour, `c` adds a note, `y` copies, `n` quotes into the notebook note, `a` into the
  open AI chat (not sent). Dragging the mouse selects and copies at once (📋), in the
  text and in the editor and chat panes.
- References: with the cursor of `v` on a citation marker (`[12]`, `[3, 7]`, `(Smith
  et al., 2020)`), `f` or `g d` goes to its entry under REFERENCES, `b` back. On an
  entry, `f` opens it (arXiv number, DOI or address), `B` shows its BibTeX, `z` sends it
  to Zotero.
- `c` note on this paragraph, `[` `]` previous/next highlight
- `m` notes panel (`enter` jump, `e` edit, `x` colour, `d` delete); `ctrl+h` `ctrl+l`
  move between text and panel, `alt+h` `alt+l` resize it
- `e` notes in your editor beside the text, `E` the text itself; `alt+h` or `ctrl+w h`
  goes back to the text, showing the passage whose quote the cursor is in (Neovim), `e`
  to the editor. `O` opens the note in Obsidian.
- `a` shelf, `i` details, `r` download again, `q` back

**Space opens a menu** of at most ten entries:

- `space f` find: `f` saved texts, `g` grep them, `w` grep the selection, `r` recent,
  `n` notes, `t` TODOs in notes, `.` resume the last search; in the vault `s` notes and
  their text, `#` tags, `b` backlinks
- `space j` jot a quick note into today's daily note
- `space n` notes: `q` quote the paragraph into the notebook, `o` rabbit holes and notes,
  `h` this rabbit hole, `n` back to the note, `d` today's daily note, `r` reading log,
  `l` links in this note, `O` open it in Obsidian, `m` email it
- `space c` cite: BibTeX of `t` this text, `s` the shelf, `a` everything; `z` `Z` to
  Zotero, `f` find in Zotero, `m` email the BibTeX
- `space o` open / web: `o` a URL, DOI or arXiv number (and, once there, `w` web
  search, `b` browser bookmarks and history, `t` browser tabs, `s` send to the browser)
- `space k` AI chats (once there): `k` back to the chat, `p` chats by rabbit hole, `q`
  quote the paragraph into the chat
- `space g` go to: `h` the lists, `s` the shelf, `l` library, `c` calendar, `a` agenda,
  `m` mail, `f` feeds, `r` the last text, `p` playground (`p` back, `o` projects, `n`
  new, `r` run, `t` try the code on this page); in the lists `t` and a letter a source tab
- `space x` (in a text) this text: `s` outline, `l` look up, `a` read aloud, `u` ruler,
  `f` formulas as pictures or text, `e` `E` notes or text in the editor, `m` notes panel,
  `o` its note in Obsidian, `i` details, `r` download again, `p` email the paragraph, `n`
  email its notes, `h` a message as HTML
- `space a` appearance: `t` colour theme, `f` typeface, `+` `-` `0` text size, `r`
  reading aids, `z` zen mode, `b` background (`t` translucent, `i` image, `p` images of the page, `n`
  next page image, `+` `-` stronger/fainter, `o` off)
- `space ?` help: `k` keys and commands, `p` command palette, `s` search syntax, `w`
  the welcome, `,` settings. Inside any menu `?` lists that menu's keys, `backspace`
  goes up a level, and entries can be clicked.

The keys of earlier versions still work without being shown (`space v`, `space w`,
`space b`, `space M`, `space y`, `space d`, `space D`, `space r`, `space s`, `space n c`,
`space R`, `space t` and the like); where an old path now means something else (`space n l`,
`space a f`), the new meaning wins, and `space o` is now a group: open is `space o o`.

**Settings** — `,` opens one screen with every setting, in sections: Notes & vault,
Library, Tabs, Symbols, arXiv start page, Mail accounts, Playground and Wiki language.

**Finding any key or command**

- `F1` (or `space ? k`) lists every key and menu command, generated from the app's
  own bindings; type to filter (`'reader` for the reader's), `enter` runs one that
  works where you are.
- `ctrl+p` the command palette: every command of this screen by name, its keys
  beside it, the ones you used lately first.
- The line above the footer says what the app is waiting for, or where help is.
  Shift-drag (option-drag in iTerm) selects text the terminal's own way.

Pickers understand fzf's syntax (`'exact ^prefix suffix$ !not`); `ctrl+n` `ctrl+p`
move, `ctrl+d` `ctrl+u` scroll the preview.

## Tabs

Every text, notebook note, AI chat, playground project and the calendar you open
is a tab, shown in a one-row strip at the top of those screens: 📖 text, 🗒️ note,
🤖 chat, 🧪 playground, 📅 calendar. 🏠 (click it, `space g h` or `alt+0`) goes to
the lists, which are not a tab. Switching keeps each text's place, selection and
notes panel, and the notebook, chat and playground keep their programs running.

- `alt+1`…`alt+9` — show tab n (also over a running editor or chat; option+1… on macOS)
- `g t` / `g T` — next / previous tab (`g` alone still goes to the top; `g t` puts the page back)
- `alt+.` / `alt+,` — next / previous tab, from anywhere
- `<` / `>` — move the tab left / right (at a group's edge the group moves)
- `q` / `esc` in a text or the calendar — close its tab, back to the previous tab or the lists
- `space g g` — pick a tab (fuzzy, with a preview); `space g x` closes one
- `space g P` — pin: pinned tabs come first and are not closed
- `space g G` — send the tab to a group; `space g S` / `space g o` save / open a named tab set

Tabs are grouped by rabbit hole: a note or chat by its own, a text by the hole it
was last quoted into or opened from. The open tabs, with each text's place, come
back at the next start without loading anything until a tab is first shown; they
and the sets are kept in `tabs.json` in the data folder.

Limits: several texts, as many as you like; notes share the notebook's single
editor (showing a note tab opens that file in it). Only one chat and one project
run at a time: showing another chat or project tab ends the running one after a
second press (the tab stays, and resumes). Closing a note, chat or project tab
leaves its program running, reachable as before (`space n n`, `space k k`,
`space g p p`). In the playground `<` `>` keep resizing the output.

## Reading aids

`space a r` opens a menu with a live sample; `R` in the text switches everything on or
off. `P` starts the pacer, which moves a mark from word to word (`+` `-` speed, `esc`
stops).

- **Word starts** — the first letters of each word stand out, by weight, colour or both
- **Syllables** — in alternating colours
- **Small words** — articles, prepositions and the like step back
- **Sentences** — every other one in another colour
- **Focus** — everything but the current paragraph or line steps back
- **Line spacing**, **column width**, **pacer speed**

These work with the aids on or off (`R` leaves them alone):

- **Layout** — one column, two pages side by side like an open book, or three
  newspaper columns. Columns have the chosen width and a gutter between them; in a
  narrow window they get narrower, then fewer. Text runs down one column into the next,
  and turning the page turns them all.
- **Turning** — scroll, or turn whole pages; the header then counts them, `p. 12 of 340`.
- **Margins** — none, narrow or wide; **Column** — centred or on the left.
- **Justify** and **Hyphenation** — straight right edges and long words broken at a
  syllable, for prose only: never the last line of a paragraph, program text, verse,
  indented blocks or formulas. Columns narrower than 45 stay ragged, and so does a line
  that would need more than three extra spaces a gap. Only words of six letters or more
  are broken (two before the break, three after), never names, addresses or words with
  a hyphen of their own, and never more than two lines in a row.
- **Emphasis by background** — word starts and syllables as tints behind the letters.
- **Reading ruler** — a band behind one line, the rest of the page steps back; `L`
  in the text switches it, `j` `k` and a click move it. The pacer takes it along.
- **Look up and read aloud** — `K` shows a word's entry from Wiktionary; `A` reads the
  text aloud with the system's voice (`say` on macOS, else `espeak-ng`, `espeak` or
  `spd-say`) at the pacer's speed, marking each word as it is spoken.
- **Progress** — in the header (the default) or as a thin bar under the text: how far, and
  `12 min left in chapter · 3 h in book`. The speed is your own, measured while you
  read (words passing per minute, smoothed and remembered); until a few measurements are
  in it says `learning your speed…`. Chapters are the headings of the outline (`o`).
- **Font** — switches kitty to OpenDyslexic and back, in all its windows. Shown in
  kitty with a `kfont` script in its configuration directory. Elsewhere set your
  terminal's font to *OpenDyslexicM Nerd Font Mono* (from
  [Nerd Fonts](https://www.nerdfonts.com)). It has no bold: choose emphasis by colour.

Syllables, hyphenation and function words follow the language of the text. Colours are
kept at a contrast of at least 4.5:1 on the plain background and on every band and tint.
Program text is left alone.

## Images

🖼 **The Images tab** (after 📖 Reference) searches open collections at once and shows
thumbnails in a grid: drawn by kitty's graphics (and Ghostty's), elsewhere in coloured half
blocks. Each cell has the source's badge, the title, a licence mark and the creator. Before a
search it shows Commons' Picture of the Day and featured pictures, NASA's newest, highlights
of The Met and Cleveland, new 4chan threads and popular fan art; `ctrl+r` picks at random.

- 📷 Wikimedia Commons · 🔓 Openverse · 🚀 NASA · 🗽 The Met (public domain only) · 🎭 Cleveland
  Museum of Art (CC0) · 🦕 Smithsonian (CC0; DEMO_KEY, or your api.data.gov key) · 🏰 Europeana
  (open reuse only) · 🏺 Internet Archive images: no key needed.
- Fan art, marked **© the artist, all rights reserved**: 🍀 4chan (worksafe boards only, from
  its read-only API, one request a second; threads vanish, so do their images) · 🎨 DeviantArt
  (non-adult only; its RSS, or its API with your app's `client_id:client_secret`) · 🖌 Danbooru
  and Safebooru (`rating:general` in every query, and checked again on every post).
- With a key of yours: 📸 Unsplash · 🌅 Pexels · 🌸 Flickr Commons · 🦁 Brave image search (web
  search's Brave key). Keys go to the keychain (service `lectern-images`), never to a file.
- Licences: ✓ free (public domain, CC0, CC BY, CC BY-SA) · ⚠ restricted (NC, ND, the Unsplash
  and Pexels licences) · © all rights reserved · ? unknown, to be treated as reserved.
- Grid keys: `h` `j` `k` `l` (or arrows) move, `enter` opens the image full-screen with its
  licence and attribution, `p` the preview (a larger picture and the details). In the grid and
  the viewer: `w` save into the vault's attachment folder (Obsidian's setting, else
  `Attachments`), `n` put it into the notebook's note (`![[file]]` and an attribution line),
  `y` copy its address, `Y` copy the attribution, `o` its page in the browser, `c` add it to
  `references.bib` as `@misc`.
- `in:commons`, `in:met`, `in:4chan`, `in:danbooru`… keep one source. Settings › Images (`,`
  on the tab) switches sources on and off, chooses 4chan's boards and takes the keys.
- Thumbnails are kept in the data folder (`thumbs`, at most 200 MB, the least used go first);
  four download at once, those in view first.

Any link to an image opens it on the screen too: from `ctrl+o` with an image address or a
picture file's path, from a click or `f` (in selection) on a link in a text, and from the links
of a text (`space o`, links). A link that does not look like an image but serves one is shown
too. `o` opens it in the browser, `y` copies its address, `esc` goes back.

## Tables, captions and references

Tables are drawn to fit the column: aligned columns, a thin rule under the header,
every other row tinted, numbers to the right, merged cells left blank below and beside
the cell they belong to. A table too wide for the column is shown as records, one block
per row with `header  value` lines. Tables stay text: search, selection and highlights
work in them; they are never justified, hyphenated or given reading aids.

Captions (`<figcaption>`, `<caption>`, Wikipedia's thumbnails, arXiv's and Europe PMC's
figure and table labels) become their own paragraphs, `[Figure 3] Text`, dim and italic
with the label in bold, above the table they describe. Figures themselves are not drawn.

References of Wikipedia, arXiv's HTML papers and Europe PMC become one paragraph per
entry under REFERENCES, `[12] Authors (year). “Title.” Venue. doi:… · PMID:…`; Europe
PMC's shorten long author lists (`Carlos WG, Dela Cruz CS, … et al.`). Citation markers
in the text stay as they are, dimmed (Wikipedia's are now kept).

🖱 Click a marker (`[12]`) to go to its entry, `b` to come back. Click an entry for:
🔗 `o` open it (arXiv, else DOI, else URL) · ❝ `b` add it to the notebook's
`references.bib` (once; its `[@key]` is copied) · 📋 `y` its BibTeX · 📚 `z` to Zotero.
With the keyboard: `v`, move onto it, then `f` (follow or open), `+` (add), `B`, `z`.

**Texts saved before this change** keep their old look until downloaded again with `r`
(tables written as `a | b | c` are still drawn as tables). Downloading again changes the
paragraphs: highlights and notes are found again by their quotes, but those inside
tables, captions or the references may not be.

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
`n` quotes the selection into the note, `space n q` the paragraph. Before a note is
chosen, the first quote asks for one (or a new one) and goes there; the reader's status
line shows where quotes go (`→ Recursive self-improvement › Gödel machines`). Each
quote is also a highlight, links to it in the text's own note (`[[Emma#^gt-12]]`),
and cites the text as `[@austen2004emma]` from `references.bib` beside the notes. The
notes are a folder of the Obsidian vault (`Notebook`, changed with `,`), so Obsidian,
Pandoc and citation plugins see them as they are.

`space c` makes BibTeX for this text, the shelf, or everything read, shelved or
annotated (copied; `w` saves a `.bib`), and sends texts to Zotero: Zotero desktop must
be running. `space c f` searches the Zotero library and opens the item, which needs
Zotero's local API (Settings › Advanced › "Allow other applications on this computer
to communicate with Zotero").

Emails go out without any password: the paragraph (`space x p`, or `v` … then the
selection), the notes of this text (`space x n`), the notebook note (`space n m`) or the
BibTeX (`space c m`). A new message opens in Mail.app on macOS, or through a `mailto:` link in
your mail program (`c` in the mail accounts screen switches); you check it and press
send.

## Playground

Write TypeScript, Rust, Python, JavaScript, Markdown, Typst or Mermaid in your editor
on the left and see what it does on the right, at every save. `space g p`:

- `p` back to the playground, `o` projects (a new name starts one), `n` new from a
  template — TypeScript: SVG chart, Rust: hello + SVG, Markdown with math, Typst and
  more — `r` run, `t` try the code nearest the top of the page (a Docs page, say)

A project is a folder in `<vault>/Playground` (else `playground` in the data folder;
Settings › Playground moves it): `main.ts` runs with `node` (22.6+
strips the types; `tsc`, if installed, checks them too), a Cargo project with `cargo
run` (its build goes to the data folder, not the vault), `main.py` with `python3`,
`doc.typ` compiles with `typst`, `diagram.mmd` with `mmdc`, `doc.md` is shown with its
formulas. A missing tool is named with the way to install it. The previous run is
stopped at each save; runs stop after 10 s (Cargo 120 s, compiling included) and keep
1 MB of output.

A program that prints an SVG, or writes `out.svg`, `out.png` or `out.html` beside
itself, is drawn: as a picture in kitty and Ghostty, in coloured blocks elsewhere.
`PLAYGROUND_THEME` tells it whether the app is `dark` or `light`.

In the output: `]e` `[e` next and previous error, the editor going there; `enter` the
line under the cursor; `j` `k` `g` `G` move; `r` run; `x` stop; `w` run on save on or
off; `s` swap sides; `z` zoom (output, editor, both); `+` `-` width; `y` copy; `e` or
`tab` the editor; `q` back. In the editor, `alt+h` or `ctrl+w h` go to the output.
Code tried from a page is not run until you press `r`.

## Calendar

`space g c` shows a month: a dot marks the days you read (cyan), highlighted (yellow),
wrote in the notebook (magenta) or have a daily note (green). `h` `l` `j` `k` move by
day and week, `[` `]` by month, `t` back to today; the list beside it holds the day's
texts, highlights and notes, and `enter` opens one. `d` opens the day's daily note,
`space n d` today's: they follow the vault's settings for Obsidian's Daily notes (folder,
date format, template, or those of the Periodic Notes plugin when it is on), so it is
the note Obsidian opens. Every screen shows a clock.

The rest of the vault shows too: a blue dot for notes made or changed that day, a red
`◆` for tasks due that day, counted under the month (Obsidian Tasks' `- [ ] … 📅 2026-12-10`, Dataview's
`[due:: 2026-12-10]` or `due: 2026-12-10`), a red `○` for open tasks and `TODO`s
without a date, on the day their note last changed. `enter` opens the note at the line.
`w` switches to a week: tasks overdue, the seven days, then tasks due in the next two
months. `x` ticks the highlighted task (only its box changes), `r` writes the day's reading log. Tasks scheduled (`⏳`) or started (`🛫`) without a due date show on that day.

**Quick notes.** `space j` (anywhere) asks for a fleeting note and adds it to today's
daily note under `## Notes`, with the time and, in a text, a link to the paragraph
(`[[Reading/Emma#^gt-12|Emma ¶4]]`, to the text's note if the paragraph has no
highlight). `enter` saves, `shift+enter`, `alt+enter` or `ctrl+j` start a new line,
`ctrl+t` sends it to `Inbox.md` instead.

**Reading log.** Today's daily note keeps a list of the texts read and the highlights
made that day, with links to them, between two `%% lectern:log %%` markers; it is
brought up to date when the app regains focus, when it quits, and with `space n r`.
Everything outside the markers is yours.

**The vault.** The whole vault is searched as Obsidian shows it (hidden folders, the
attachment folder and "Excluded files" left out): `space f s` notes by title and lines
that have the words, `space f #` tags, `space f b` backlinks of the text's note or of
the note being edited, `space n l` the wiki links of that note (the one under Neovim's cursor
at once): a link to a highlight opens the text there, one to a missing note makes it
in the notebook. In these pickers `enter` edits the note, `ctrl+o` opens it in
Obsidian; `space n O` opens the current note there.

## Appearance

`space a t` chooses a colour theme: the one highlighted is worn at once, so the screen
behind the list shows it; `enter` keeps it, `esc` goes back. "Automatic" wears kitty's
colours if there are any. The preview beside the lists is on unless you hide it with
`p` (or the terminal is under 60 columns).

The themes listed first are made for long reading: Paper, Sepia, Solarized light and
dark, E-ink, Night (amber on black, little blue light), Dusk and High contrast. Their
body text is at least 7:1 against the background, their coloured text at least 4.5:1,
and highlights of every colour stay visible on them. While one is worn, the terminal's
own background takes its colour (so margins and translucent windows match), and gets
its own back when you leave it or the app.

`space a f` chooses kitty's typeface the same way: the face highlighted is worn by the
whole terminal at once, `enter` keeps it, `esc` goes back. Readable faces come first
(Atkinson Hyperlegible Mono, iA Writer Mono and Duo, IBM Plex Mono, OpenDyslexic Mono,
JetBrains Mono, Iosevka, Fira Code, Source Code Pro, Commit Mono, SF Mono, Menlo), Nerd
Font versions included; missing ones are listed with their Homebrew cask, e.g.
`brew install --cask font-atkinson-hyperlegible-mono`. Faces are tried through kitty's
remote control (`allow_remote_control yes` in kitty.conf); the choice is kept by the
`kfont` script, in `current-font.conf` (without it, until kitty restarts).
`space a +`, `space a -` and `space a 0` (or `+ - 0` in the chooser) make the text of
the app's kitty window bigger, smaller or kitty's own size, a point at a time; the size
is remembered for the next start and given back to kitty when the app ends.
In Ghostty, set `font-family` and `font-size` in its config and reload it (cmd+shift+,).
Other terminals draw the app in the font set in their own settings.

With kitty modes in `~/.config/kitty/.kmode` and `modes/*.conf`, the app wears their
colours and follows changes. Image backgrounds use kitty's graphics; in other
terminals, tmux and Neovim the cells behind the text are coloured instead. Images are
tinted as far as body text needs (contrast 4.5:1). "Images of the page" works for web
pages, feeds, Hacker News, wikis and arXiv HTML, and uses the cover for Gutenberg and
the Internet Archive. `LECTERN_GRAPHICS=kitty` or `cells` overrides the detection.

## Claude Code and OpenCode

`lectern mcp` is an MCP server (stdio) that lets [Claude Code](https://claude.com/claude-code)
and [OpenCode](https://opencode.ai) see your desk. It reads the app's own data (the
database opened read-only) and answers in bounded pieces:

- texts — `search_texts` (saved texts and the Library; Gutenberg's catalogue and online
  sources only when asked), `read_text` (paragraphs numbered from 1, as ¶ in your notes),
  `grep_texts`, `open_location` (saves a URL, DOI or arXiv number as `ctrl+o` does)
- notes — `list_highlights`, `list_notes` (text notes, notebook, rabbit holes, vault),
  `read_note`, `vault_search`, `backlinks`, `tags`
- days — `calendar` (read, highlighted, written, tasks due), `tasks`, `daily_note`
- `bibtex`, `cite_key`, `docs_search`, `docs_read`, `mail_search`, `mail_read`
  (read-only: nothing is marked read), `current_context` (what you are reading)
- with `--allow-writes` only: `add_to_notebook`, `quick_note` (today's daily note or the
  inbox) and `draft_email`, which opens a new message for you to check and send. No tool
  can send email; a test checks the code for any way to.

**Chats** are kept like the notebook's notes. The chat picker (action `chat_pick`) lists
rabbit holes and their chats; a new title starts a Claude Code or OpenCode chat, a chat
already there resumes its session (`claude --resume`, `opencode --session`). Each chat is a
note in its rabbit hole, `<rabbit hole>/Chats/<title>.md`, listed in the rabbit hole's
index, with the program and session in its frontmatter and the transcript between two
`%% lectern:chat %%` markers: what was said, each tool used in a line, read from the
program's own records and rewritten when you leave the chat or it ends. Write your own
words outside the markers. The program runs over the window with the server attached for
that session only, told which text and paragraph you are reading and which notebook note
is open, so "summarise what I'm reading" works. `alt+h` or `ctrl+w h` goes back to the
text while the chat runs on; the action `chat` returns to it. A highlighted passage can be
quoted into the chat's prompt with its citation and a link (not sent: you press enter).
Claude Code gets `--mcp-config` with a file of its own (your own MCP servers stay); OpenCode
a config named by `OPENCODE_CONFIG` and a private server (`--standalone`). Your own
configuration files are never changed.

To have the server in every session, `lectern mcp-config claude` or `lectern mcp-config
opencode` prints what to add (`--allow-writes` to include the writing tools); it changes
nothing itself. For instance:

```bash
claude mcp add --scope user lectern -e LECTERN_DATA=/path/to/data -- /path/to/python -m lectern mcp
```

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
