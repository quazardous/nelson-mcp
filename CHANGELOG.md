# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

## [0.16.0] — 2026-12-29

Writer template fields are read, kept and set by name; the Python package
is renamed so Nelson can sit next to other extensions of its family; Calc
reads dates and decimal commas correctly.

### Added

- **Writer template fields** (GitHub #62): input fields and user
  variables, the fields a template is filled through. No new tool:
  - `doc_info` lists them (`fields`: kind, name, value, how many places
    show it), and the document's custom properties (`custom`);
  - `doc_set_properties` sets them by name, `writer: {fields: {name:
    value}}`, without turning them into static text: a user variable is
    set once and every reference follows; an unknown name writes nothing.
    It also adds, changes or removes custom properties (`custom`);
  - `text_read` shows each as `[field input ClientName: ACME s.r.o.]` and
    lists the paragraph's `fields`, as it does equations;
  - `text_set`, `text_insert(position='replace')` and
    `text_apply_range(target='range')` refuse to overwrite one
    (`has_fields`); `text_replace` and `text_apply_range(target='search')`
    leave matches inside an input field alone and say so.

### Changed

- **The Python package is now `nelson_mcp`, no longer `plugin`** (GitHub
  #63). LibreOffice runs every Python extension in one interpreter, so an
  extension of the same family with its own top-level `plugin` package
  (LibreHarper, WriterAgent) got Nelson's instead and failed to load. The
  source tree moves from `plugin/` to `nelson_mcp/`; the extension id,
  settings and tool names do not change.

### Fixed

- **`calc_query` date filters matched every row or none** (PR #65, by
  mschmicking): an ISO date in `where` was compared as text with the
  serial number Calc stores. ISO dates are now converted with the
  document's NullDate; a filter that can only give a wrong answer against
  a column of numbers or dates (`>= '01.12.2026'`) answers
  `invalid_query`, and a number and a text no longer have an order.
  `=` on a date matches that exact moment, so a row with a time of day is
  not equal to the bare date: select a day with `>=` and `<`.
- **`calc_import_csv` lost decimal commas** (PR #65): `1.234,56` stayed
  text and `1.234` became 1.234. The decimal separator is worked out per
  column (new optional `decimal_separator`), a column mixing both is
  refused before anything is written, ISO and `DD.MM.YYYY` dates become
  real dates, and `01.12.2026;Rent;-1.200,50` splits at the semicolons.
  Behaviour change: ISO dates in a CSV used to stay text, and a quoted
  `"1,5"` in a comma-separated file is now 1.5.

- **The tool reference page (`/api/tools`) listed 26 tools out of 137**
  (reported in GitHub #62): it asked for the tools of no document type,
  which are only those that need no document. It now documents every tool.

- **License notices** (GitHub #66). The two files vendored from
  ikks/aihordeclient (`nelson_mcp/lib/aihordeclient/__init__.py`,
  `nelson_mcp/lib/translation.py`) wrongly carried Nelson's MPL header above
  their MIT attribution; they now carry the full MIT notice instead, with
  the repository's current address. Files where Keith Curtis wrote a
  substantial share of the lines (LocalWriter era) now name him in their
  copyright header too.

- **A new OpenAI image instance could not generate** (GitHub #64): it
  defaulted to `dall-e-3`, which OpenAI shut down on 12 May 2026. The
  default is now `gpt-image-2.6-flare`. For GPT image models the request
  no longer sends `response_format` (they always answer in base64) and the
  size is fitted to their limits (edges multiples of 16, at most 3840,
  aspect 1:3 to 3:1, 655,360 to 8,294,400 pixels). Instances already
  configured keep the model they name; change it in Options if it is
  `dall-e-3`.

## [0.15.3] — 2026-12-17

Ranges and search work in table cells and on Windows, replace-all
replaces each match once, and an endpoint can serve every open document
type.

### Changed

- **A custom endpoint can list the tools of every open document type**
  (option *Every open document type*), not only the one in front: a
  client connected while Calc is in front then sees Writer's tools too,
  and passes `_document` to target a document. The endpoint's tool lines
  still narrow it. The idea comes from Tekno125's fork, which adds a
  separate `/mcp/all` endpoint; here it is an option, so the list a
  client sees stays as short as its tool lines make it.
- **Edits to the custom endpoints apply at once**, without a restart.
- **`text_apply_range(target='range')` takes `expect`**: the text the
  range should hold, such as the match `text_find` returned. If the
  document changed and the range holds something else, nothing is written
  (`range_mismatch`). `text_find` now also returns `count`, and its
  description names the `ranges` key (GitHub #51).
- **Custom endpoints take tool families.** A wildcard line names a family:
  `table_*` exposes every table tool, including ones added later, and
  removing the line takes them all away. The `writer-edit` and
  `writer-read` presets now leave tables out, with a commented `table_*`
  (`table_list`) line to switch them on. Only the first word of a line
  counts, and `#` starts a comment anywhere on it.

### Fixed

Several of these were found and reported in Tekno125's fork of Nelson.

- **Enabling or disabling the MCP server in Options** waited for a restart:
  the Options dialog saves settings as a batch, which the MCP module did
  not read.

- **A `text_find` match in a table cell could not be used as a range**: its
  offsets counted from the start of the cell. They now count from the top
  of the body, merged, split and nested cells included, and the match
  names its `table` and `cell`; `text_get_range` and `text_apply_range`
  land in the cell. The selection's offsets, inside a cell, too.

- **Replace-all rewrote one match up to 200 times** (GitHub #51). After
  each replacement it searched again from the top: with change recording
  on it found the deleted text, which stays in the document, and a new
  text containing the old one ("dog" → "dogs") was found again too. All
  matches are now found first, those inside tracked deletions left out,
  and each is replaced once. A replace that stops at 200 says so.

- **Range offsets drifted on Windows.** A cursor writes a paragraph break
  as the platform's line end, two characters on Windows, one elsewhere;
  offsets assumed one everywhere, so on Windows every `text_find` →
  `text_get_range` / `text_apply_range` round trip moved a character per
  paragraph. The break is now measured.
- **`text_find(start=...)` skipped the match at that very offset** after
  an equation (and on Windows after any paragraph break): it moved there
  with `goRight()`. The start is now placed by measuring, like ranges.
- **A table was reported on page 1** by `nav_resolve`, `nav_page_objects`,
  `nav_goto_page` and the search page map: a table has no `getStart()`,
  and the error fell back to page 1. Its first cell is used now, and
  `nav_surroundings` finds a table's slot in the body instead of dropping
  it from its `tables`.
- **Navigation tools failed while the cursor was in a table cell.** Saving
  the view cursor built a range in the body text, which cannot hold a
  cell; `nav_page_objects` and others returned an error. The cursor is now
  saved in its own text and restored exactly.
- **A paragraph tool aimed at a table's slot** (`text_set`,
  `text_set_style`, `text_insert_batch`, `link_insert`, `table_create`)
  died on a raw UNO traceback; it now answers `not_a_paragraph`.
- **`paragraph_index: -1` hit the last paragraph** instead of being
  refused.
- **`summary_add` removed the existing summary before checking its
  target**: a bad index or a table's slot lost it. The target is checked
  first now.
- **A replace whose only matches are deleted text** (change recording)
  says so instead of "no matches found".
- A missing paragraph target now says how to start an empty document
  (`paragraph_index=0`, or `text_apply_range(target='full')`).

### Documentation

- `docs/known-issues.md`: what a DOCX round trip does to equation names
  (renumbered on reopen), equation sources, tracked-change counts, and
  package parts; `equation_list` says to list again after a reopen
  (GitHub #49).

## [0.15.2] — 2026-11-24

Ranges land where `text_find` says, and a partial export keeps what a
full one does.

### Fixed

- **Ranges after an equation landed off target** (the "range coordinate
  mismatch" of `docs/known-issues.md`). `text_find` offsets count table
  text and tracked deletions but not equations; `text_get_range` and
  `text_apply_range` with a range moved there with `goRight()`, which steps
  over equations too, so every range after one drifted. Positions are now
  found by measuring the text, the way `text_find` counts it.
- **A partial export lost formatting, tables, equations and tracked
  changes.** `text_get_range` with `scope` `range` or `selection` rebuilt
  plain paragraphs in a scratch document. It now exports a copy of the
  document cut to the range, like a full export: headings, tables,
  `[equation: …]` and `<del>`/`<ins>` come out as they do there.
- **A replace under change recording garbled the text.** The
  format-preserving replace used by `text_apply_range` for plain text went
  character by character; with recording on, each
  deleted character stays in place and the rest shifted ("closes" replaced
  by "ends" read "Deltandses"). With recording on, or when the range holds
  an equation, it now replaces in one step, which also reads as one
  deletion and one insertion in review. It also positioned itself from the
  top of the body, which was wrong for a range in a table cell.

## [0.15.1] — 2026-11-24

Every read now shows tracked changes and equations the way `text_read`
does.

### Fixed

- **`text_get_range` exported each equation as a base64 PNG image** (GitHub
  #49). LibreOffice's Markdown and HTML filters write an embedded object as
  its picture, so an agent got about 700 bytes of image instead of the
  formula, and writing that content back turned equations into images. The
  full-document export now shows each equation as `[equation: <StarMath>]`,
  like `text_read`.
- **The outline, heading content and document tree ran tracked deletions
  into the text and left equations out** (GitHub #48, #49). `nav_outline`
  read a heading "Beta" replaced by "Delta" as "Intro BetaDelta", and a
  paragraph holding only an equation as empty. `nav_outline`,
  `nav_heading_content`, `nav_tree`, section and bookmark reads and the
  proximity view now read text as `text_read` does, following
  `writer.tracked_changes_view`.
- **`text_search` found tracked deletions**: it now searches the text as
  `text_read` shows it. **`text_find`**, whose positions count deleted
  text, flags a match inside a tracked deletion with `in_deletion: true`.

## [0.15.0] — 2026-11-24

Equations in Writer can be listed, read, changed, inserted and deleted, and
rewriting a paragraph no longer deletes the equations in it.

### Added

- **Equation tools for Writer** (GitHub #49). `equation_list` lists the
  equations (LibreOffice Math objects) with their StarMath source and where
  each sits: body paragraph, table cell, frame, header or footer, inline or
  on its own, and the number of a numbered equation; with `name` it reads
  one, with its base font size and alignment. `equation_set` changes one,
  `equation_insert` adds one (in its own centred paragraph, inline in a
  paragraph, or in a table cell), `equation_delete` removes one. A formula
  that looks broken gets a warning. Plan and findings:
  `docs/analysis/equations-plan.md`.
- **Setting `writer.equation_update`**: `replace` (default) swaps the
  equation for a new one with the same name, place and settings, so one
  `doc_undo` reverts it; `in_place` keeps the same object, which Writer's
  undo does not see.

### Fixed

- **Rewriting a paragraph deleted its equations** (GitHub #49). `text_set`
  and `text_insert` with `replace` set the paragraph's text, which deletes
  the equations anchored in it, and `text_read` since 0.14.7 shows them as a
  marker an agent could write back. Both now refuse such a paragraph with
  `paragraph_has_equations`, and any other Writer write that removes
  equations says which in `equations_removed`.

### Changed

- **The `text_read` marker is `[equation: …]`** and the paragraph's field
  `equations`, matching the new tools (`[formula: …]` and `formulas` in
  0.14.7).

## [0.14.7] — 2026-11-24

Formulas in Writer are no longer read as empty paragraphs.

### Fixed

- **A paragraph holding only a formula read as empty** (GitHub #49). A
  formula is an embedded object anchored as a character, and a paragraph's
  string leaves it out. `text_read` now puts each Math formula in the text
  as `[formula: <StarMath source>]`, in its place, and lists it in the
  paragraph's `formulas` with its object name.

### Changed

- **`text_read` names the view it applied to tracked changes
  `tracked_changes_view`**, like the setting, instead of `changes_view`
  (noted on GitHub #48).

## [0.14.6] — 2026-11-19

Four fixes from user reports: undo works again, inserted text makes its own
paragraph, tracked changes no longer read as duplicated text, and tables
with merged cells are read in full.

### Fixed

- **`doc_undo` and `doc_redo` did nothing** (GitHub #47). Like every write,
  they ran inside an undo context of their own, and LibreOffice refuses to
  undo or redo while one is open: right after any Nelson edit, `doc_undo`
  answered `undone: 0, can_undo: false` and left the document as it was. Each
  Nelson call is now undone, and redone, in one step, as documented.
- **`text_insert` joined its text to the target paragraph** (GitHub #46). With
  `position` `before` or `after`, the text went into the target paragraph
  behind a line break, so an entry inserted into a numbered list shared the
  next entry's number. It now makes a paragraph of its own, and `style`
  applies to that paragraph.
- **`text_read` ran deleted and inserted text together** (GitHub #48). Change
  recording keeps deleted text in the paragraph, so a tracked replace of
  "Beta" by "Delta" read back as `DeltaBeta paragraph.`, which an agent took
  for duplicated text. `text_read` now reads the text as if the changes were
  accepted, and flags those paragraphs with `tracked_changes: true`.
- **`table_list` dropped cells of Writer tables with merged cells** (GitHub
  #45). It counted columns with `getColumns()`, which answers 1 for a table
  whose first row is one merged cell, so every cell right of the first
  column was left out, without a word. Tables are now read by cell name:
  rows may differ in length, and such a table is flagged `irregular` with
  each cell's name. `table_write_row` writes the cells the row really has
  and says when values were left over; past 26 columns it addressed the
  wrong cells, as Writer names column 27 `a`, not `AA`.

### Added

- **Setting `writer.tracked_changes_view`** (Options > Nelson > Writer): how
  `text_read` shows tracked changes. `accepted` (default) as if they were
  accepted, `original` as before them, `marked` with insertions in `<ins>`
  and deletions in `<del>`.

## [0.14.5] — 2026-11-03

With no document open, Nelson no longer reports the Start Center as one.

### Fixed

- **The Start Center was taken for the active document** (GitHub #43). With
  no file open, LibreOffice's current component is the Start Center, which has
  no model. After the first `tools/list`, `/health` reported
  `available: true` with no `doc_type`, and `doc_info` failed with
  `execution_error` / `getURL` while `doc_list_open` listed nothing. A document
  is now a component that supports `com.sun.star.document.OfficeDocument`:
  `/health` says `available: false` while nothing is open, and a tool called
  without `_document` answers `no_document`.

### Added

- **A `LICENSE` file at the repository root** (GitHub #44), with the MPL 2.0
  text, so GitHub and other tools detect the license.

## [0.14.4] — 2026-09-27

Nelson is listed in the official MCP registry, and a locked document now
names the machine that holds it, not the login.

### Fixed

- **`document_locked` named the login instead of the machine** (GitHub #40).
  A LibreOffice lock file holds the full name, the login, the host, the time
  and the profile URL, in that order; Nelson read the second field as the
  host. "locked by Test User on test" now reads "on otherhost", and
  `locked_by` carries the right `user` and `host`

### Changed

- **Nelson is published to the official MCP registry.** `server.json` was
  never accepted: its description was over the registry's 100-character
  limit, and it declared `http://localhost:8766/mcp` as a remote, which the
  registry refuses. It now has no remote and points to the install
  instructions, as the registry prescribes for servers embedded in an
  application. The CI publishes it on every release tag, after the smoke

## [0.14.3] — 2026-09-22

The config API can no longer undo the protections set for an agent, and
with LibreOffice's KDE interface a call right after opening a document no
longer lands on the previous one.

### Fixed

- **With LibreOffice's KDE interface, the call right after `doc_open` or
  `doc_create` could land on the previous document.** The window manager can
  hand focus back to the previous window for about 100 ms after the switch,
  and the next call arrives within milliseconds. Nelson now keeps the
  document a tool just made active as the active one for two seconds, unless
  it is closed. Measured with the new KDE smoke mode: the opening checks
  failed about one run in three, and now pass 12 of 12

### Security

- **The config API could undo the protections set for an agent.**
  `POST /api/config` wrote any setting. An agent with access could clear the
  access token, change the address, switch off the guard against disabling
  change recording, set the command a launcher runs, or widen the folders its
  tools reach. `GET` also returned the token and providers' API keys in clear.
  The settings that decide what is exposed, what runs and what can be reached
  are now reserved to Options:
  - `http.*`, `tunnel.*`, `debug.*`, `launcher.*`;
  - `*.instances`;
  - `core.force_track_changes`.

  A request that touches one is refused with `403` and writes nothing, and
  secrets read back as `***`. Everything else (read limits, exchange format,
  the name on tracked changes, MCP endpoints) stays open to the agent

### Added

- **README: "Let the agent configure Nelson"**: what the config API is for,
  how to switch it on, and what it cannot change. `API.md` documents the
  reserved settings, the `403` and masked secrets, and the current `/health`
  response; the option's help text in Options says what stays reserved

## [0.14.2] — 2026-09-22

`doc_open` no longer hangs when LibreOffice has a question about the file
(a lock, a password, damage): it says what the problem is at once.

### Fixed

- **`doc_open` hung for 60 s, then failed with a 504, when LibreOffice had a
  question.** It loaded with no interaction handler, so a file locked by
  someone else (or by a crashed session), a password or a damaged file opened
  a dialog nobody could answer. Every later call queued behind it. It now
  answers at once: `document_locked` (with who holds the lock and since
  when), `password_required` or `document_damaged`, never retryable. Nelson
  never removes a lock file and never approves anything on the user's
  behalf. A CSV still opens: its import dialog takes the defaults

### Added

- **`doc_open` takes `read_only`**, to read a document someone else has
  locked without taking the lock

## [0.14.1] — 2026-09-22

Fixes from braklo's testing of 0.14.0. The most important is `doc_open`
on a file that was already open, which could leave it open with no lock
file (GitHub #40).

### Fixed

- **`doc_open` on a file that was already open loaded it a second time**
  (GitHub #40). The result was two documents over one file, two `doc_id`s
  both reported active, and closing either one removed the lock file while
  the other stayed open, so another application could open the file for
  writing without warning. `doc_open` now switches to the open document
  and returns its `doc_id` with `already_open: true`. `doc_list_open` marks
  the active document by identity, not by URL and title
- **`/health` could report a stale active document after `doc_open`**
  (GitHub #41). It answers from a snapshot kept by document events, which
  a document loaded over MCP did not always update. The snapshot is now
  refreshed at the end of every tool call, on the main thread
- **A chart name freed by a delete was never used again** (GitHub #32,
  follow-up): new charts now get the lowest free `Chart_N`
- **Some Calc errors carried their reason in `error` instead of
  `message`** (GitHub #33, follow-up). Every error result now has
  `message`; `error` stays for clients that read it

## [0.14.0] — 2026-09-16

**Writer content is now exchanged as Markdown by default.** An agent that
parses the HTML of `text_get_range` must pass `format: "html"`, or set
Options > Nelson > Document format back to HTML. That change, the access token,
and the new tools (`calc_query`, `calc_columns`, `style_set`, `doc_insert_toc`,
`writer.change_author`) make this a minor version. It also fixes the
cold-start deadlock of GitHub #35/#37: LibreOffice could hang for good when
started with a document.

### Security

- **Nelson could be exposed to the network or the internet with no
  authentication at all** — there was no access control anywhere in the
  server. Binding to `0.0.0.0`, or following the Tailscale guide, which runs
  `tailscale funnel on` and publishes the server on the public internet, gave
  whoever found the URL read and write access to every open document and
  `doc_open` on any file the user can read — and the guide said none of that.
  There is now an **access token** (`http.auth_token`, Options > Nelson MCP >
  HTTP): once set, every request needs it, as `Authorization: Bearer <token>`
  or `?token=<token>` for clients that can only be given a URL, compared in
  constant time, applied without a restart. Nelson **refuses to bind to
  anything but localhost, and refuses to start a tunnel, until a token is
  set** — a tunnel's traffic arrives from localhost, so only a token can tell
  it apart from a local client. The built-in launchers write the token into
  the Claude Code, Gemini CLI and OpenCode configs they generate. Local use
  with no token set is unchanged. The Tailscale guide now opens with what
  exposing Nelson gives away, and the README has a Security section.
  `make smoke` checks the token live: 401 without it, 200 with either form,
  applied without a restart, and the server reopened to local clients once it
  is cleared

### Changed

- **Writer content is exchanged as Markdown by default** (#2650).
  `text_get_range` returned HTML unless told otherwise. Measured on the bench
  documents, Markdown is about a third smaller: the RGPD `.docx` reads in one
  call as Markdown (362 000 characters), while its HTML (626 000) exceeds the
  500 000-character read limit, so rewriting it from HTML lost 40% of the
  text. Rewriting from Markdown loses what Markdown cannot carry (text
  colours, underline, footnotes, merged cells); `text_apply_range` now says
  so and recommends `format: "html"` or a targeted rewrite for formatted
  documents. HTML stays available per call and through Options > Nelson >
  Document format; a setting already saved as HTML is kept

### Fixed

- **Comments added by an agent showed "(no date)"** — `comment_add`, the
  reply of `comment_resolve` and the workflow status comment are now dated
  when they are created

- **LibreOffice sometimes never came up when started with a document**
  (GitHub #35, #37; #2625). Two threads waited on each other: the main
  thread, opening the document, held LibreOffice's global lock and waited for
  the menu configuration, which a Nelson background thread held while it
  waited for the global lock to set menu icons. Reproduced on 5 of 20 cold
  starts with `/health` polled during launch. Nelson now does all its UNO
  work at startup on the main thread (menu icons, module start, cache
  prebuild removed), the sidebar panel and menu commands wait for startup
  instead of forcing it, and `/health` and `tools/list` answer from a
  document-event watcher instead of querying LibreOffice from the HTTP
  thread. 50 cold starts out of 50 came up. `make coldstart-wbox` repeats
  the scenario and saves a gdb backtrace of any hang; `make smoke` fails
  when UNO is used off the main thread
- **A crash in a tool was reported as `retryable`** (#2637) — only
  disconnections, timeouts and a disposed document now are. Parameters that
  belong to another action of a merged tool are refused with the action and
  the parameters it accepts, instead of being silently ignored
- **`text_search` did not look inside tables, and `comment_add` could not
  anchor there** (#2637). `text_search` searches table cells by default
  (`include_tables`), reporting the table and cell of each match;
  `comment_add` takes `occurrence`, anchors in cells, frames and footnotes,
  says where it anchored, and refuses text it cannot find as not retryable
- **`track_changes_list` returned every change in one block** (#2636) — 120
  changes on a reviewed contract. It now returns a summary by author and
  type, filters by `author` and `type`, pages with `offset`/`limit`, and gives
  each change its text and paragraph index
- **Writing one formula into a range put the same formula in every cell**
  (#2633) — `=C2+D2` written into E2:E9 referenced row 2 eight times. The
  formula is now filled like Calc's fill handle: relative references shift,
  `$` references stay
- **Charts had no legend, and `chart_create` ignored `has_legend`** (#2641);
  a chart with several series, or a pie, now gets one by default

- **`calc_read_range` read cell by cell** (#2630) — four UNO calls per cell,
  5.4 s on the main thread for A1:CA2000. It now reads a range in two calls
  (`getDataArray`, `getFormulaArray`), with the same output. `format="rows"`
  returns values as plain rows and formulas listed apart, about ten times
  smaller than the per-cell objects, and allows 100 000 cells per call
- **FILTER, SORT, UNIQUE and other array formulas returned one value with
  `status: ok`** (#2631). LibreOffice does not spill array results: written
  into a single cell, `=SORT(FILTER(...))` showed its first value and the
  rest of the table silently disappeared. `calc_write_formula` (and a lone
  formula in `calc_write_range`) now recognises a formula whose outermost
  function returns an array, measures its result, and enters it as an array
  formula over exactly those cells — refusing, without writing anything, if
  any of them is occupied. An error result (a FILTER that matches nothing) is
  reported as an error, a result over 100 000 cells is refused, and the
  answer gives the range, its size and the first rows. `=SUM(FILTER(...))`
  stays an ordinary formula; `array` forces either way. On an explicit range
  the formula fills that range and warns when the result does not fit.
  `calc_read_range` reports `array_range` for cells of an array formula
- **Closing a document could crash LibreOffice** (#2651). Nelson wraps every
  change in an undo context, so one Ctrl+Z undoes a whole agent action — and
  `doc_close` counted as a change: the document was destroyed while its undo
  manager still had that context open. After a rewrite involving tables,
  notes or comments, LibreOffice aborted, taking every open document with
  it. It was in every version since 0.7.1. `doc_close` now runs outside any
  undo context and leaves and clears the undo stack before closing; a tool
  declares `opens_undo_context = False` when it destroys its document.
  `make smoke` rewrites a document with a table twice and closes it, three
  times over — which crashed LibreOffice before the fix
- **Markdown given to `text_apply_range` landed as literal `#` and `**`**
  (#2635). The tool says it takes Markdown or HTML, but the import filter came
  from a global format setting, HTML in practice, so a Markdown report went
  through the HTML filter and came out as plain text with its syntax showing —
  with `status: ok`. The filter now follows the content: HTML when it has
  HTML tags, Markdown when it has Markdown syntax (headings, lists, tables,
  emphasis, code, links), using LibreOffice's own Markdown filter; `format`
  forces one or the other
- **The first full-text search on a long document took seconds** — building
  the index stemmed every word through the pure-Python Snowball stemmer, 90%
  of the time. Moby Dick is 213 000 words but 17 000 distinct ones: each is
  now stemmed once, same index: in LibreOffice the build logs 0.6 s instead
  of several seconds. A first call right after opening a long document can
  still wait a few seconds while LibreOffice lays the document out on the
  thread tools run on; the tool description now says so
- **Reads had no size limit, and the two settings meant to set one were
  never read** (#39). `text_get_range` returned Moby Dick as 1.36 MB of HTML
  in one result, and `calc_read_range` 13 MB for A1:CA2000, while
  `writer.max_content_chars` and `calc.max_rows_display` sat in Options with
  no effect. `text_get_range` now stops at `max_chars`, or the Max Content
  Size setting (50 000 characters), never above 500 000, cutting on a clean
  boundary rather than inside a tag; `calc_read_range` stops at the Max Rows
  Display setting (1 000 rows) and 20 000 cells per call, across all the
  ranges asked for. A capped result is never silent: `truncated: true`, the
  totals, a `hint` on reading the rest, and for Calc `next_range`, the exact
  range to read next. Both settings take effect without a restart. `make
  smoke` reads a 65 000-character document and 1 500 rows, follows
  `next_range` to the last row, and changes both settings live
- **Listing documents marked them modified and wrote an id into them**
  (#2627). `doc_id` was stored in each document as a `NelsonDocId` custom
  property, written the first time Nelson touched it — `doc_list_open`, the
  `_resolved` of any call, even resolving `id:` — so documents the agent had
  only listed could ask "Save changes?" on close, and a saved `.odt`/`.docx`
  carried the id, visible in File > Properties > Custom Properties to
  whoever received it. The id now lives in memory: stable while the document
  is open (Save and Save As included), distinct for every open document,
  forgotten when it closes, and nothing is written into the document. A
  `doc_id` therefore no longer survives a LibreOffice restart — use `path:`
  to find a document again across sessions. `doc_save_as` keeps the
  document's `doc_id` instead of minting a new one. Files saved by earlier
  versions may still hold a `NelsonDocId` property; Nelson ignores it and
  does not remove it (that would modify the document) — delete it from
  File > Properties > Custom Properties if you want it gone. `make smoke`
  opens a file outside Nelson, lists and addresses it, and checks over UNO
  that it is neither modified nor carrying the property
- **`make wbox-down` killed itself** — its `pkill -f` pattern matched the
  shell running `pkill`, whose command line contains the pattern, so make
  stopped there and `make wbox-deploy` never deployed. The pattern no longer
  matches its own text
- **A read could return another document's paragraphs, and edits made in
  the GUI were invisible to navigation and search** — two faults in the
  document caches. The paragraph cache was keyed by the `id()` of a pyuno
  proxy, but every lookup of a document returns a new proxy: the cache
  almost never hit, never emptied (holding on to closed documents'
  paragraphs), and when Python reused an id a call read a different or
  closed document — a search after `doc_open` counting 0, or
  "SwXParagraph: disposed or invalid" in the middle of an edit. And the
  document service was never connected to the event bus, so the
  heading-tree, bookmark, proximity and full-text-index caches, which are
  keyed by URL and do persist, were never told of any change: after an edit
  `nav_tree` and `text_search_fulltext` kept answering about the old text.
  Caches are now matched by UNO identity, each document has a modify
  listener, so an edit from any source — a tool or the user — invalidates
  them, and a closed document's entry is dropped. A tool still sees stable
  paragraph numbering while it runs (a batch across all its steps) and
  invalidates once when it returns; Nelson's hidden heading bookmarks and
  saves invalidate nothing. `make smoke` churns 30 documents, then edits a
  document over UNO from outside Nelson and checks `nav_tree` and the index
  see it

- **`nav_heading_content` could return the wrong section** — it walked the
  outline to the heading, then looked the heading up again by its title, so
  with two headings of the same title and level (a "Notes" section in every
  chapter) it returned the first one's text, without an error. It now reads
  from the heading's own paragraph index. `nav_outline` gives every heading
  its `path` (`"2.4"`, what `nav_heading_content` takes) and `para_index`,
  so an agent no longer counts positions by hand; `nav_heading_content` also
  accepts an exact title when only one heading has it, lists the matching
  paths when several do, and every lookup error states the expected format
- **Responses named two documents at once** — `_resolved` was read after the
  tool ran, from the document that was active before the call: `doc_open`
  and `doc_create` returned the new document's `doc_id` next to a `_resolved`
  naming the previous one, and `doc_close` a `_resolved` with no id, since
  the document it described was gone. `_resolved` is now read before the
  call, and only for tools that work on a document

- **`doc_close` reported success whether or not it closed anything** (#36,
  fault 2). It returned "Document closed." whenever `close()` did not raise,
  and a close LibreOffice declined or ignored looked exactly like a real one.
  It now checks the document is really gone, returns `document_not_closed`
  (with the reason when LibreOffice vetoed) otherwise, and says which
  document it closed (`closed`: title and URL), so a caller can tell a close
  of the wrong document from the right one. `make smoke` closes a document
  that is not the active one and checks which one went. Faults 1 and 3 of
  #36 are not reproduced yet
- **Calc charts landed on the sheet their data came from** (#31). A chart over
  `'Data Sheet'.A1:B5` was added to `Data Sheet`, `sheet_name` was ignored by
  `calc_chart create`, and `position` was measured on the active sheet while
  the chart went on another. Charts now go where Insert > Chart puts them —
  on `sheet_name` if given, else the sheet named in `position`, else the
  active sheet — with the data read from wherever `data_range` points. The
  response names the chart and both sheets
- **A second chart on another sheet failed with an empty error** (#32). New
  charts were named after the count of charts on their own sheet, but names
  must be unique across the document, so `Chart_0` came back on the second
  sheet and `addNewByName` refused it with an exception that has no text.
  Names are now unique across the workbook, and chart errors always carry a
  message
- **Calc writes accepted a sheet prefix that contradicted `sheet_name`**
  (#33). The refusal introduced in 0.12.1 lived in the read path only;
  `calc_write_range` and `calc_comment` picked the prefix silently. Both now
  refuse the contradiction, and an unknown sheet lists the sheets that exist
  on writes as it already did on reads. Sheet names compare case-insensitively,
  as Calc does. A single-cell read no longer echoes the address with an
  upper-cased sheet prefix (`'DATA SHEET'.B2`): it returns `B2`, like a range

- **Reading a Writer document's structure changed the document, and could
  save it behind the user's back** — `nav_tree`, `nav_heading_children`,
  `nav_heading` and `nav_surroundings` give every heading a hidden
  `_mcp_<hex>` bookmark so agents can address it by a stable name. Adding
  them marked the document modified, left undo steps, and — when the
  document had a file — called `store()` right away, so a pure read saved
  whatever the user had typed, and the bookmarks ended up in `.odt`/`.docx`
  files shared with others. `bookmark_cleanup` saved silently too. Neither
  saves any more, and creating the bookmarks no longer touches the modified
  flag or the undo stack. A new option decides what happens to them,
  `writer.nav.heading_bookmarks` (Options > Nelson MCP > Writer navigation):
  **`strip_on_save`** (default) keeps them while the document is open and
  leaves them out of every save — removed just before the file is written and
  put back under the same names right after, so agents' names stay valid;
  **`keep`** saves them with the document, as before; **`off`** never creates
  them, and headings are addressed by paragraph index. `make smoke` saves a
  document under each value and counts the bookmarks in `content.xml`

- **The call right after `doc_open` or `doc_create` could miss the new
  document** (#34) — both returned as soon as LibreOffice had loaded it, but
  its window only became the active one a few tens of milliseconds later. The
  next call, which resolves the active document, then failed with
  `no_document` (`retryable: false`), or silently worked on whatever document
  was active before. It only happened with the real GUI and when the Start
  Center was the current component, which is why headless tests never saw it.
  Both tools now activate the new document's frame before returning — the
  synchronous step the `_document` path always took, and the reason naming the
  document explicitly never raced — and say so in a `warning` if it still is
  not active. When documents are open but none is active, the error is now
  `no_active_document`, retryable, with a hint to pass `_document`.
  `make smoke-wbox` reproduced the race on every run before the fix and passes
  after it; `make smoke` gains a check that the first opened document is the
  one the next call targets
- **A LibreOffice restart left every MCP client silently dead** (#38) — a
  session id from before the restart was answered with `409`, which no client
  acts on, so the client kept listing the server as connected and failed on
  every call until someone reconnected it by hand. It is now `404`, the signal
  the Streamable HTTP spec requires a client to answer with a fresh
  `initialize` on the same URL — which Nelson already accepted. Conformant
  clients now recover by themselves. It restores the connection, not the work:
  documents that were open when LibreOffice went down are still gone
- **`DELETE /mcp` claimed to end a session it did not end** (#38) — it answered
  `200` and terminated nothing. Nelson has one session id for the whole process,
  shared by every client, so ending it on one client's request would cut all
  the others off. It now answers `405`, the spec's answer for a server that
  does not let clients terminate sessions

### Added

- **`writer.change_author`: sign the agent's tracked changes with a name of
  its own** (#2636). Writer signs a tracked change with the user's name
  (Tools > Options > User Data), so an agent's edits could not be told
  from the user's, or read "Unknown Author" on a profile without a name.
  Set this option, e.g. to "AI agent (Nelson)", and Nelson puts that name
  in the LibreOffice profile for the length of each editing call, then
  puts the user's name back. If LibreOffice dies mid-call, the name is
  restored at the next start. `change_set` now says who will sign, and
  warns when that is "Unknown Author"

- **ISO dates are written as dates, and `calc_columns` sizes columns and
  freezes panes** (#2632). `calc_write_range` and `calc_write_formula` stored
  "2026-10-01" as text, so a planning column neither sorted nor formatted as
  dates. ISO dates and date-times (`2026-10-01`, `2026-10-01 14:30`) now
  become real date values, counted from the document's own NullDate, and get
  a YYYY-MM-DD format only if the cell still has the standard one; a leading
  apostrophe keeps one as text. Nothing else changes: "1-2" stays text. The
  new `calc_columns` sets a width in mm, auto-fits, hides or shows columns,
  and freezes or unfreezes panes at a cell, answering with the widths before
  and after
- **`calc_query` — answer a question about a sheet without reading it all**
  (#2630). Filters (`=`, `!=`, `<`…, `contains`, `in`, `empty`,
  `not_empty`), column selection, sorting, `group_by` with `sum`, `avg`,
  `min`, `max` and `count`, on columns named by header or letter; numbers
  stored as text compare as numbers. It reads only the columns the query
  uses, in bulk, and never changes the sheet. "Top 10 emitters of 2022" on a
  50 000-row sheet is one call instead of megabytes of cells or sorting the
  user's table in place. `calc_sheet_overview` now also gives each column's
  header, type and filled count, and five sample rows
- **Page numbers, tables of contents and page breaks for reports** (#2634).
  `header_footer_set` turns `{page}`, `{pages}`, `{date}` and `{title}` into
  real fields, so `Page {page} of {pages}` numbers pages instead of printing
  the braces (`{{` for a literal brace); `doc_insert_toc` inserts a table of
  contents built from the headings, at the start, after the first heading or
  before a paragraph; `text_insert_break` starts a paragraph on a new page or
  column. `make smoke` saves such a report as .docx and finds the PAGE and
  NUMPAGES fields, the TOC field and the page break in the XML
- **Choose Markdown or HTML for reading Writer content** (#2650). The format
  setting existed in the code but was never declared, so reads were always
  HTML. It is now *Document format for agents* in Options (HTML by default
  for now), and `text_get_range` takes `format` per call and says which
  format it returned. Markdown costs about a third less than HTML on a
  formatted document
- **`style_set` — change a style** (#2647). "Change the font of the body
  text" had no answer: `style_list` and `style_info` only read. `style_set`
  changes a paragraph, character or page style through readable properties —
  `font_name`, `font_size` (pt), `bold`, `italic`, `color`, `parent_style`;
  `space_before`, `space_after` (mm), `line_spacing` (%), `align` for
  paragraphs; margins (mm) and `orientation` for pages — rather than raw UNO
  names and units. It answers with each property's value before and after,
  refuses an unknown property or a bad value with what is allowed, suggests
  close names for a misspelt style, and warns when a font is not installed
  (LibreOffice accepts any name and shows a substitute). One undo step.
  `make smoke` restyles the body text and checks `styles.xml` after saving
- **`text_search` and `text_read` report each paragraph's style, and
  `text_search` filters on it** (`style`, `exclude_style`). A table of
  contents repeats every chapter title in body text; without the style an
  agent searching for "CHAPTER" could not tell an entry from the heading, and
  restyling the results restyled the table of contents too. A style filter
  searches the body with the direct backend
- **`make smoke-wbox` and the `wbox-*` targets** — run LibreOffice's real GUI
  inside a nested wbox compositor from make, offscreen by default and visible
  with `WBOX_VISIBLE=1`. Headless LibreOffice has no event loop and no Start
  Center, which hides a class of bugs; the smoke suite run this way already
  reproduces the document-activation race of #34 on every run

## [0.13.0] — 2026-09-16

A browser origin that is not explicitly allowed can no longer reach the
server. If you were calling Nelson from a web page, name that origin in
**Allowed Browser Origins** — it is a minor version rather than a patch for
that reason. MCP clients send no `Origin` header and are unaffected.

### Security

- **Any web page could drive LibreOffice through the MCP endpoint** — the
  server answered every request with `Access-Control-Allow-Origin: *` and
  accepted every CORS preflight unconditionally, while validating the `Origin`
  header nowhere. Binding to localhost did not help: a page the user was
  visiting could POST to `http://localhost:8766/mcp`, and the wildcard let it
  read the answer — list the open documents, read them, edit them, save them.
  No DNS rebinding was needed, which is the attack the MCP Streamable HTTP spec
  asks servers to prevent by validating `Origin`. The server now refuses any
  browser origin that is not on the new `http.allowed_origins` list (empty by
  default) with a `403` carrying no CORS headers, and echoes an allowed origin
  exactly rather than answering `*`. **MCP clients are unaffected** — they send
  no `Origin` header, which remains allowed. `scripts/smoke_test.py` asserts
  both halves against a live server

### Fixed

- **Extension metadata changes never shipped** — `extension/description.xml.tpl`
  was missing from `MANIFEST_SOURCES`, so editing it did not invalidate the
  generated manifest: the manifest step was skipped, and the build bundled the
  previous `description.xml` while reporting success. Any change to the
  publisher, the minimum version or the description silently did not reach the
  `.oxt`. A version bump touches `plugin/version.py`, which regenerates
  everything, which is why releases picked metadata changes up anyway and hid
  this. Caught by unzipping the built `.oxt` rather than trusting the build's
  own output

### Changed

- **The extension says who publishes it, and what it is** — the publisher was
  literally named "Developer" and linked to a personal mailbox; it is now
  *David Berlioz*, pointing at the repository. There was no
  `<extension-description>` at all, so the Extension Manager showed a bare
  name; it now carries a description
- **`LibreOffice-minimal-version` is no longer 4.1** — that release is from
  2013 and predates the Python 3.6 the code needs for its f-strings, so the
  declaration was simply false, and on the extensions site a false floor earns
  bug reports that are not bugs. It is now 7.4: conservative rather than
  derived, because nothing older than 26.2 has ever actually been run
- **The docs no longer describe v0.7** — `docs/roadmap.md` still opened with
  "Nelson MCP v0.7 exposes 148 tools" and presented the tool broker as the next
  deliverable, five minor versions and one explicit refusal later; the README's
  feature list claimed 160+ tools while its own table said 140. A reviewer read
  both this week and came away with three wrong facts, including two bugs that
  shipped fixed in 0.10.1 and 0.11.x. The roadmap now marks the broker refused
  (pointing at `docs/analysis/tool-broker-decision.md`), marks integration tests
  shipped as `make smoke`, and confirms CI/CD and the range coordinate fix still
  open. `tier` keeps its declarations — `scripts/bench_broker.py` reads them, and
  that script is what would measure the broker question if it is reopened — but
  its docstring stopped promising a broker that does not exist

### Added

- **`server.json`** — the MCP registry manifest, describing Nelson as a
  `streamable-http` remote. Its version string is hand-kept for now and will
  drift from `plugin/version.py`

## [0.12.1] — 2026-07-25

### Fixed

- **Sheet-qualified ranges are accepted** (#30) — reported by @braklo. `parse_range_string` had no room for a sheet prefix, so `Summary.D4:D6` and every variant were rejected outright and no Calc tool could address anything but the active sheet. Cross-sheet work had to route through `switch_sheet`, a stateful operation that moves the active sheet under the user, and a chart could not be built over data sitting on a data sheet — the ordinary workbook layout. All four syntaxes now resolve: `Sheet1.A1:C5`, `'Sheet One'.A1`, `Sheet1!A1`, `'Sheet One'!A1`. Supported by `calc_read_range`, `calc_write_range`, `calc_clear_range`, `calc_comment` and `calc_chart`; a prefix wins over `sheet_name`, and disagreeing between the two is an error rather than a silent choice
- **Sheet names are no longer upper-cased in errors** (#30) — the parser upper-cased the whole reference, so a sheet called `Summary` was reported back as `SUMMARY`. Only the address part is normalised now, and an unknown sheet lists the ones that exist
- **Invalid Calc input no longer logs as an error** — an unknown sheet or a malformed address is the caller's mistake, not a fault, and logging it at ERROR buried the real ones

## [0.12.0] — 2026-07-25

Nothing in the API changes here. This release is about helping an AI client
pick the right tool — the complaint behind #2 — by spending the `initialize`
instructions on decisions rather than internals, and by making tools that get
confused for each other say what the other one is for.

### Changed

- **The `initialize` instructions now guide tool choice** (#27, #2) — MCP clients inject this text straight into the model's context, and Nelson spent a third of it saying "All UNO operations run on the main thread for thread safety", which cannot change any decision a model makes. It now states the things that go wrong in practice: start from `doc_list_open` and never reach for `doc_create` when the user names a document that already exists; call `nav_outline` before editing a Writer document and address edits by bookmark rather than by counting paragraphs; the tool list depends on which document is active; work on a copy before a large edit
- **Tools on a decision boundary name the alternative** (#27) — `doc_create` now says it will not open an existing document and points at `doc_list_open`/`doc_recent`/`doc_open`; those three say what each other is for; `text_insert` distinguishes itself from `text_set` and `text_apply_range`. Descriptions are what a model reads when it chooses, so the ones that get confused for each other should say so
- **Tool groups are derived from the name** (#27) — the hand-written `intent` attribute was read by nothing and had drifted: 24 of 140 tools carried none, and `doc_open`, `doc_create`, `doc_close` and `doc_list_open` were all tagged `media`. Since every tool is now `domain_verb`, the group follows from the prefix (`document`, `text`, `navigate`, `review`, `media`, `calc`, `draw`, `system`), with an explicit `group` available when a prefix would mislead. A test asserts every declared tool resolves, so a new one cannot land ungrouped

## [0.11.1] — 2026-07-25

### Fixed

- **`text_search_fulltext` missed text frames and table cells** (#28) — the index covered body paragraphs only, so a caption inside a text frame was found by `text_search` and returned *nothing* by the index-backed search: two backends, one document, opposite answers, and the failure was silent rather than saying the container was not covered. Frames and table cells are now indexed too (table cells were previously stored as the literal string `[Table]`). Results carry `source: "body" | "frame" | "table"` with the frame or table name, and the response reports what was and was not searched, so an empty result can be told apart from a gap in coverage. Headers and footers remain uncovered and now say so
- **`text_insert` crashed on a table** — inserting at a paragraph index occupied by a table raised `AttributeError: getStart` instead of reporting the problem. It now returns a clear error pointing at `table_write_cell`

## [0.11.0] — 2026-07-25

Change recording is no longer switched on for you. If you relied on MCP edits
being redlined automatically, enable **Turn change recording on for MCP edits**
in Nelson's options — it is off by default now, deliberately.

### Changed

- **Nelson no longer switches change recording on by itself** (#22) — reported and measured by @braklo. Every MCP edit used to force `RecordChanges` on, and the flag is document-wide and sticky: the first agent edit put the document into recording mode permanently, so *everything typed afterwards was recorded too, including the user's own manual edits*, with superseded content kept inside the saved file (`xl/revisions/` for `.xlsx`, `<w:del>` for `.docx`). A document that arrives without change recording is now left alone. The old behaviour is still available, opt-in and off by default, as **Turn change recording on for MCP edits**
- **`force_track_changes` is now a lock, not a switch** (#22) — it used to override the person at the keyboard while exempting the agent, which is backwards: the agent was the one party that could turn recording off. It now does the opposite. While recording is on, an MCP call that tries to disable it is refused with `track_changes_locked`; a human turning it off in LibreOffice is always honoured

### Added

- **`change_set` works on Calc** (#22) — Calc keeps superseded cell values in `xl/revisions/`, so a spreadsheet needs the off switch as much as a Writer file. `change_list`, `change_accept_all` and `change_reject_all` stay Writer-only, and now say why: the Calc change track has no UNO API, and the Calc accept/reject commands open a dialog rather than running headless
- **`doc_save` and `doc_export_pdf` report change recording** (#22) — when recording is on, the response carries a `change_recording` block warning that the file keeps superseded content. An agent-driven workflow may never open the file to notice

## [0.10.1] — 2026-07-25

### Fixed

- **Calc cell comments read back empty from a reopened `.xlsx`** (#21) — a second, distinct cause from the one fixed in 0.9.3, found and diagnosed by @braklo. Once a workbook has been closed and reopened from `.xlsx`, LibreOffice has not yet built the caption object for its notes, and until it exists *no* `XSheetAnnotation` read path returns the text — while `xl/comments*.xml` plainly holds it. The read now falls back to `getAnnotationShape()`, which LibreOffice implements as `GetOrCreateCaption()`, so the caption is materialised on demand. Unlike forcing the note visible, this changes neither what the user sees nor the undo stack: verified that the note stays hidden and the document stays unmodified
- An empty `date` on a `.xlsx` comment is **not** a defect and is no longer treated as one — the format has no date field on a comment element. Dates continue to work for ODF

## [0.10.0] — 2026-07-25

This release reworks the tool surface. **No existing caller breaks**: every
former tool name stays callable as an alias, it is simply no longer
advertised in `tools/list`. Custom endpoints and agent prompts configured
with old names keep working.

### Changed

- **Redundant tools merged** (#11) — 163 tools down to 140. Tools that differed only by verb now take an `action`: `calc_sheet` (was create/rename/delete/list/switch/summary), `calc_chart` (create/edit/delete/info/list), `calc_condformat`, `calc_comment`, `calc_search` (search/replace), `gallery_query` (list/search/get) and `table_structure` (add/delete rows or columns). `image_list`, `frame_list` and `table_list` absorbed their detail counterparts — pass a name to get one item's detail instead of the list. **Nothing breaks: every former name stays callable**, with the arguments its name implied pinned automatically (`add_table_rows` → `table_structure` with `action=add, axis=rows`). Measured: a Calc session drops from 63 tools / 10,467 tokens to 47 / 8,908 (-14.9%); Writer from 100 / 17,283 to 94 / 16,666
- **Tools renamed to a `domain_verb` convention** (#11) — 156 of the 163 tools were inconsistently named (`insert_image` vs `docs_gallery_list` vs `get_document_info`), which made the set hard to scan and hard for an LLM to pick from. They now share a prefix per domain: `image_*`, `text_*`, `table_*`, `nav_*`, `doc_*`, `calc_*`, `draw_*`, `shape_*`, `frame_*`, `style_*`, `comment_*`, `change_*`, `link_*`, `section_*`, `bookmark_*`, `header_footer_*`, `workflow_*`, `task_*`, `summary_*`, `batch_*`, `job_*`, `gallery_*`/`docgallery_*`. **Nothing breaks: every former name remains callable as an alias**, it is simply no longer advertised in `tools/list`. Shape tools are prefixed `shape_` rather than `draw_` because they work on any document type with a drawing layer, not just Draw/Impress
- **`tools/list` payload cut by ~17%** (#11) — the `_document` meta-parameter is injected on ~96 tools, so its description was repeated ~96 times and made up 31% of the entire schema payload; it is now terse. Multi-type tools also shipped their `calc`/`draw` option blocks to Writer sessions (and vice versa) even though only the block matching the active document type can apply — the inapplicable ones are now dropped (the full schema is still sent when no document is open). Measured on a Writer document: 20,767 → 17,281 tokens for the same 100 tools

### Added

- **Tool aliases** (#11) — a tool can declare `aliases = [...]`: former names stay callable but are never advertised in `tools/list`, so renaming a tool no longer breaks existing callers. Custom-endpoint tool filters and `tools/call` both resolve through the alias map, so an endpoint configured with a tool's old name keeps working

### Fixed

- **`make test` is a usable gate again** — the suite aborted during collection, so nothing was actually gated on it. `tests/legacy/` (13 files) imported `core.*` and `chatbot`, packages removed in the framework rewrite; the two that did import contained no assertion at all. They are gone (git history keeps them). Five config tests still expected a `nelson.json` that has not existed since config moved to the LibreOffice registry, and three tool-registry tests asserted an error contract replaced by structured MCP errors. 77 tests pass, none fail
- **Config writes could vanish silently** — `ConfigService` stores values in the LibreOffice configuration registry, and a write with no UNO context returned without storing anything and without a word in the log, so a later read quietly returned the default. It now warns, reports whether the value was stored, and accepts an in-memory store (which is what makes the service testable outside LibreOffice)
- **A logo inserted into a header no longer overlaps the body text** (#18) — reported by @braklo on 0.9.4. The image was anchored `AT_CHARACTER`, so it floated above the text without contributing to the line height: the header kept its original height and the image spilled over the header text and down into the body. Images inserted into a header or footer are now anchored `AS_CHARACTER` (in the text flow) and the region is set to grow with its content, so it sizes itself to the image with no manual step. `set_header_footer` gains an `auto_height` parameter and `get_header_footer` now reports `auto_height` and `height_mm`; `insert_image` accepts `writer.auto_height: false` to opt out
- **HTTP server failed to start after a restart** — relaunching LibreOffice raced the previous process releasing the port, so the bind failed with `[Errno 98] Address already in use` and the server never came up (the `HTTP server ready` line was never logged). The socket now sets `allow_reuse_address` and retries the bind briefly before giving up with a plain message naming the port. A failed start also no longer discards the handle to an already-running server, and the server is not started twice
- **Aliased calls were wrongly rejected when no document was open** (#11) — the `requires_doc` pre-check bypassed alias resolution, so a tool invoked by a former name looked unknown and was treated as requiring an open document

## [0.9.4] — 2026-07-25

### Added

- **Page header/footer read & write** (#18) — new `get_header_footer` and `set_header_footer` tools reach the page header/footer text that was previously unreachable (only `get_document_content` could *read* it, with no write path). `set_header_footer` writes or appends text to a page style's header/footer, turning the region on automatically; tab characters split the left/centre/right portions (`"ACME Corp\tJoint Letter\t2026-07-25"`). `insert_image` gains a Writer `target: "header" | "footer"` option (with optional `page_style`), so a letterhead logo can be inserted straight into the header — the use case that previously forced editing the DOCX outside LibreOffice. Both default to the page style under the cursor
- **`rename_sheet` and `delete_sheet`** (#23) — completes the Calc sheet lifecycle alongside `create_sheet`/`list_sheets`/`switch_sheet`. `rename_sheet` is a thin wrapper over `XNamed::setName()`, so LibreOffice rewrites every reference to the sheet automatically (formulas, cross-sheet references, named ranges, chart data ranges) — a rename that can't be done by editing the saved file externally without silently breaking the workbook. `delete_sheet` removes a sheet by name and refuses to delete the last remaining one (a workbook must keep at least one sheet)

## [0.9.3] — 2026-07-25

### Added

- **Tool list updates live when the active document changes** (#24) — the tool set is filtered by document type (writer/calc/draw), but MCP clients only refetch `tools/list` when told to. Nelson now advertises `capabilities.tools.listChanged: true` and, while any SSE client is connected, watches the active document type and broadcasts a `notifications/tools/list_changed` frame on every transition (e.g. switching focus Writer→Calc). Clients that honour the notification refetch the now-correct tool set automatically. The poller only runs while a client is listening and re-baselines on reconnect, so idle sessions and reconnects never spuriously notify

### Fixed

- **`list_cell_comments` returned empty `text` and `date`** (#21) — the read path pulled these from the `XSheetAnnotations` collection item (`getAnnotations().getByIndex(i)`), whose `getString()`/`getDate()` come back empty in current LibreOffice, while the write path stores them on the cell's own `CellAnnotation`. The read path now resolves each note through `cell.getAnnotation()` (mirroring the write path), so the comment body and date round-trip correctly

## [0.9.2] — 2026-07-24

### Fixed

- **`save_document_as` no longer overwrites the original file** (#19) — it now persists via `storeAsURL` (a real "File > Save As") instead of `storeToURL` (an export/copy), so the open document rebinds to the new location. Previously the model stayed bound to its original URL, so a later `save_document` wrote back to — and silently overwrote — the source file while the save-as target stayed frozen
- **Distinct documents no longer share a `doc_id`** (#20) — the per-document id is stored inside the file, so a copied or `save_document_as`'d file used to inherit the source's id, making two open documents collide and `id:` addressing target the wrong one. `get_doc_id` now detects when a persisted id is already in use by another open document and reassigns a fresh one (self-healing on the next save); `save_document_as` proactively mints a new id for the freshly written file so it gets its own identity from the start

## [0.9.1] — 2026-07-24

### Fixed

- **CJK-locale Windows startup crash** (#16, #17) — on Windows systems whose ANSI code page is not UTF-8 (zh-CN cp936/GBK, ja-JP cp932, ko-KR cp949…), extension registration aborted with `UnicodeDecodeError` while `options_handler.py` read `_layout.py` at import time (an em-dash byte is illegal in GBK). Registration stopped there, `Jobs.xcu` never registered, and the MCP server never started even though the extension looked installed. The four startup-critical reads (`_layout.py`, `version.py`, `_build_id.py`, `module.yaml`) now open explicitly with `encoding="utf-8"`. Thanks @7errry for the diagnosis, fix, and verification on Windows 11 zh-CN / LO 26.2.4.2

## [0.9.0] — 2026-06-28

### Added

- **`fit_image` tool** (#10) — auto-fit a Writer image using its real content aspect ratio (read server-side from the embedded image data, so it stays correct even after a manual rotation). `fit="width"`/`"height"` keep one dimension and recompute the other; `fit="frame"` fits the image to its parent text frame's inner width and resizes the frame height to match. Resets cropping
- **`wrap_image_in_frame` tool** (#12) — wrap an existing frameless Writer image into a captioned text frame, preserving size/rotation/anchor. Reuses the embedded image data directly, so it works even when the source file path is unknown
- **Image rotation** (#9) — `set_image_properties` gains a `rotation` parameter (degrees clockwise), mapped to Writer's `GraphicRotation`
- **`get_image_info` enrichment** (#12) — now returns `native_width_px`, `native_height_px`, `native_ratio` (real content ratio) and `rotation`, plus an `OriginURL` fallback for the otherwise-empty `graphic_url`
- **Search backend option** — new `search_backend` Writer option (`direct` exact/regex, default, vs `index` stemmed/fuzzy). `search_in_document` gains a per-call `backend` override; the index backend falls back to direct for regex or when the index module is unavailable

### Changed

- **`replace_image` adapts to aspect ratio** (#8) — by default (`fit="width"`) it now resets cropping and recomputes the height from the new image's aspect ratio, so portrait↔landscape swaps are no longer distorted. `fit="height"` keeps the height; `fit="exact"` preserves the previous behaviour (old frame size). Explicit `width_mm`/`height_mm` still override
- **`search_in_document` searches text frames** (#5) — body + text frames are now both searched (toggle with `include_frames`), so image captions/legends placed in frames are findable. Frame matches carry the frame name, a snippet, and the anchor paragraph. Results gain `source`, `backend`, `body_count`, `frame_count` fields
- **`goto_page` returns page topology** (#13) — by default also returns the images, tables and text frames on the target page (pass `topology=false` to skip), removing the need for a follow-up `get_page_objects` call

## [0.8.2] — 2026-04-08

### Fixed

- **Dynamic gallery sync** — adding/removing image or document folders in Options takes effect immediately (no restart needed). Both `images_folder` and `documents_folder` now subscribe to `config:changed`

## [0.8.1] — 2026-04-08

### Added

- **Scripts framework** — scripts are now declared in `module.yaml` with tags (`install`, `auto`, `once`, `button`, `visible`, `pause`). Centralized launch via `plugin/framework/deps.py` and `plugin/framework/terminal.py`. Build validates declared scripts vs files
- **`sqlite3_ctypes`** — pure-Python DB-API 2.0 wrapper using `ctypes.CDLL` to load `sqlite3.dll` directly. No `.pyd` needed — works on all Windows machines regardless of LO's custom `python312.dll`. Bundled `sqlite3.dll` v3.51.3 from sqlite.org (FTS5 included)
- **Build ID** — each `.oxt` is stamped with a `timestamp-hash` for traceability (visible in first log line)
- **BUILD_TAG** — `plugin/version.py` supports patch release suffixes (e.g. `nelson-0.8.1-2.oxt`)
- **SQLite3 status check** — Options > Nelson MCP shows `[OK] sqlite3 3.51.3` or `[FAIL]`
- **`NELSON_LOG_LEVEL`** — env var overrides configured log level
- **`NELSON_SQLITE3_DLL`** — env var overrides sqlite3 DLL path
- **Dynamic gallery sync** — adding/removing image or document folders in Options takes effect immediately (no restart needed)

### Changed

- **Log level deferred** — configured log level is applied after bootstrap completes, so all boot messages are visible
- **`make deploy`** uses `build-force` (no stale docker cache)
- **Versioned `.oxt`** — build output is `nelson-0.8.1.oxt` (was `nelson.oxt`)

### Fixed

- **sqlite3 on Windows** (#3) — `_sqlite3.pyd` from both pysqlite3 and LO fails to load due to missing symbols in LO's `python312.dll`. Replaced with pure-ctypes approach + bundled DLL

## [0.7.2] — 2026-03-29

### Added

- **`requires_service` tool attribute** — tools can declare a service dependency (`requires_service = "images"`). If the service has no registered instances, the tool is hidden from `tools/list`. Applied to image gallery (6 tools), document gallery (6 tools), and AI image generation (2 tools). Agents on a fresh install without galleries configured see only relevant tools

### Fixed

- **Tailscale tunnel not starting on fresh Windows installs** — LibreOffice's Python may not inherit the user's full PATH. `_find_tailscale()` now checks `C:\Program Files\Tailscale\` and `%LOCALAPPDATA%\Tailscale\` before falling back to bare `tailscale` name

## [0.7.1] — 2026-03-19

### Added

- **HTML help system** — `generate_help.py --html` converts module docs to static HTML pages with sidebar navigation. Bundled in .oxt at `help/`, opened from Help menu entry via default browser
- **How-To guides** — 4 guides in `docs/howto/`: Connect ChatGPT via Tailscale, Generate images with Forge, Index photos with Ollama, Set up an image gallery
- **Help menu entry** — "Help" action in Nelson menu opens HTML help index in browser

### Changed

- **Makefile `docs` target** — switched from `--xhp` to `--html`
- **Help sidebar nav** — left-side fixed panel with section headers (How-To / Modules), one link per line, GitHub link at top

## [0.7.0] — 2026-03-19

### Added

- **Custom MCP endpoints** — configurable filtered endpoints in Options > MCP. Each endpoint exposes a subset of tools (one per line in textarea). Presets available: minimal (8), writer-edit (25), writer-read (15), calc (20), gallery (10). Useful for smaller LLMs (fixes #2)
- **Tool reference page** — `/api/tools` HTML endpoint with searchable tool documentation, auto-generated from schemas. "Tool Reference" button in Options opens it
- **Undo support** — all MCP mutations wrapped in `UndoContext`, Ctrl+Z reverts entire tool operation. Each action has a unique `_action_id` visible in undo history and MCP results
- **MCP bridge** — `dev/mcp-bridge/server.py` stdio-to-HTTP proxy with auto re-initialize on 409, `-Xutf8` for Windows UTF-8
- **Dev Docker build** — persistent `nelson-dev` container with `docker exec`, Make targets with file dependencies (skip vendor/manifest/icons if unchanged). `make build` from PowerShell works
- **md2xhp converter** — `tools/md2xhp/md2xhp.py` converts Markdown subset to LibreOffice XHP help format (headings, lists, code, notes, inline formatting)
- **PageMap** (idxV2, disabled) — sparse paragraph↔page cache with interpolation, kept as commented code for future unified index

### Changed

- **Insert image with frame + caption** — TextFrame wraps image + caption (AS_CHARACTER + CharHeight 1 pattern). Aspect ratio always preserved, `max_height_mm` default 160
- **follow_activity** — uses `goto_paragraph` (same as panel Show), disabled complex PageMap estimation
- **Cache invalidation** — moved AFTER tool execution (tool uses valid cache). Prebuild at boot with retry + status bar
- **`_enrich_result` simplified** — no scanning, no PageMap estimation, no `vc.getPage()` in hot paths
- **Makefile** — Docker dev container (`make dev-up`), PowerShell compatible (`make deploy` works from PS), `make rebuild` forces clean build, `build_oxt.py --check` skips if up to date
- **Menu groups** — `menu_group` field on modules, sorted with separators (ai, network, tools). Debug menu removed
- **Deploy** — polls log + health instead of `sleep 12`, pip-cache Docker volume

### Fixed

- **Viewport jump on insert** — `lockControllers` during `get_paragraph_ranges` enumeration, cache invalidation after (not before) tool execution
- **Panel Show freeze** — uses cached `find_paragraph_element` instead of full enumeration
- **Idle rebuild loop** — disabled (idxV2), was causing infinite cursor events

## [0.6.1] — 2026-03-18

### Added

- **Insert image with frame + caption** — Writer images are wrapped in a TextFrame with auto-caption (description > title > filename). Aspect ratio always preserved, `max_height_mm` default 160 for portrait images. `caption=false` for standalone mode
- **PageMap** — sparse `{para_index → page}` cache with linear interpolation for fast navigation. Self-correcting: enriched by every goto_paragraph, tool result, and cursor movement
- **Cursor tracker** — `XSelectionChangeListener` on the document controller tracks `current_page` in real-time, zero overhead
- **MCP bridge** — `dev/mcp-bridge/server.py`: stdio-to-HTTP proxy with auto re-initialize on 409, `-Xutf8` for Windows UTF-8 support
- **Systematic result enrichment** — `_enrich_result` adds `paragraph_index`, `_page`, `_bookmark` to every Writer tool response. Calc gets `_sheet`, Draw/Impress gets `_page_index`. All resolved from cached data (no scan)
- **Ollama install scripts** — `install.ps1` / `install.sh` for detect/install/pull model

### Changed

- **follow_activity works** — auto-scrolls to mutation location via `jumpToPage` (instant) or `goto_paragraph` (PageMap-assisted). Tools return `paragraph_index` for the event
- **goto_paragraph** — iterative page jumps via PageMap instead of O(n) scan. Skips jump if already on correct page, skips gotoRange if already at paragraph
- **Panel "Show" button** — uses PageMap-based goto_paragraph (no freeze)
- **Cache invalidation preserves PageMap** — PageMap is a flexible guide, not a binary cache. Never cleared on mutation, self-corrects via observations
- **Deploy** — polls `/health` + log marker instead of `sleep 12`. Returns immediately when ready

### Fixed

- **Post-insertion freeze** — `_enrich_result` no longer calls `goto_paragraph` or `find_heading_for_paragraph` (both triggered full para scan after cache invalidation). Uses PageMap estimation + cached bookmark map instead
- **ActionLog nested args** — resolves `writer.paragraph_index` for panel "Show" button
- **UTF-8 in MCP bridge** — `-Xutf8` flag fixes accent corruption on Windows

## [0.6.0] — 2026-03-17

### Added

- **AI text module** — `plugin/modules/ai` with `AiService` registry, `LlmProvider` ABC, instance-based provider management
- **Ollama provider** — `plugin/modules/ai_ollama` with list_detail instances, start/stop menu, detect/install scripts (ps1/sh), create preset button, combo_text model selector
- **Multi-pass AI indexation** — 3-pass pipeline: CLIP caption (pass 1), folder universe via LLM (pass 2), per-image contextual tags via LLM (pass 3)
- **Hierarchical folder universe** — pass 2 processes top-down (root first), parent universe propagated as context to child folders
- **Categorized themes** — pass 2 produces structured tags (context/activities/places/people) instead of flat generic lists, avoiding vague tags like "outdoor", "people", "scenic"
- **Template manager** — `plugin/framework/template_manager.py` with `{placeholder}` substitution, per-module `templates/` directory, language variant support
- **Indexation language config** — `ai_images.index_language` option to force tag language (French, English, etc.) with auto-detect fallback
- **Folder context files** — pass 2 reads all `.txt`/`.md` files in a folder as context, with LLM summary if content exceeds 2000 chars
- **Per-image context** — `<image>.txt` sidecar files injected into pass 3 prompt
- **CLIP noise removal** — pass 3 asks LLM to identify and remove CLIP hallucinations (art movements, artist names) via `"remove"` field
- **`combo_text` widget** — split combo for Options: select dropdown + editable text field, with listener sync. Works in list_detail item fields
- **`menu_group`** — modules declare their menu group; menus sorted by group with separators between groups (ai, network, tools)
- **`index_stage` column** — tracks which passes have been completed per image, with schema version check and auto-reset on mismatch

### Changed

- **Indexer menu** — two toggle entries "Pass 1 — Image AI (CLIP)" and "Pass 2 — Text AI (LLM)" with per-pass stop label
- **Non-blocking launch** — indexation starts directly in background job, no more HTTP check freezing the LO main thread
- **Status bar progress** — real partial fill (X/Y per image), not flash-to-100%
- **ImageMagick subprocess** — `CREATE_NO_WINDOW` on Windows (no flashing terminal)
- **DB reset** — soft reset via `DELETE FROM` instead of `os.remove` (fixes Windows file lock)
- **HTTP Server menu** — actions wrapped in submenu
- **Debug menu removed** — actions available via `/api/debug` endpoint only

## [0.5.1] — 2026-03-17

### Added

- **`GET /health` endpoint** — readiness probe returning version, session ID, tool count, active document, and `default_save_dir` for agent bootstrapping
- **`_resolved` context in all tool responses** — every response includes `_resolved` (doc_id, doc_type, title) and `_session` so agents always know which document was targeted
- **Structured error codes** — all errors now include `code`, `message`, `hint`, `retryable` fields (e.g. `document_not_found`, `unsaved_document`, `incompatible_doc_type`, `invalid_params`, `server_busy`, `execution_timeout`)
- **Enum suggestions on validation** — invalid enum values trigger "Did you mean 'X'?" hints using Levenshtein distance (e.g. `chart_type: "lines"` → `Did you mean 'line'?`)
- **`default_save_dir` resolution** — `DocumentService.get_default_save_dir()` resolves the best save directory: document gallery folder → LibreOffice `$(work)` path → `~/Documents`
- **Batch step timings** — `execute_batch` results include per-step `elapsed_ms`

### Fixed

- **Save path bug** — `_save_to_path` now normalizes paths (`expanduser`, `abspath`), creates parent directories, and adds the `Overwrite` property
- **"Save As" semantics** — `storeToURL` + `.uno:SaveAs` dispatch fallback ensures the document adopts its new file path (URL, title, modified state all updated). Previously `storeToURL` alone would export a copy without updating the document's internal URL
- **`save_document_as` description** — corrected from "save a copy" to "save as" (document adopts the new path)
- **Validation errors in Actions panel** — `tool:failed` events now emitted for parameter validation and doc_type incompatibility errors, so they appear in the sidebar panel
- **Session validation** — stale `Mcp-Session-Id` now returns `409 Conflict` with structured error instead of being silently accepted

### Changed

- **`save_document` error on unsaved docs** — now returns `default_save_dir` and example path in the hint instead of a generic "use File > Save As" message
- **`create_document` path tip** — description suggests using `get_recent_documents` to discover valid directories on the target machine

## [0.5.0] — 2026-03-17

### Added

- **Document IDs** — every document gets a persistent `NelsonDocId` (UUID stored in UserDefinedProperties). Survives save, save-as, and close+reopen. Returned by `create_document`, `open_document`, `list_open_documents`, and `get_document_info`
- **`_document` meta-parameter** — all tools accept an optional `_document` parameter to target a specific document instead of the active one. Supports `id:<doc_id>`, `path:<file_path>`, `title:<frame_title>`, or bare 32-char hex doc_id
- **Multi-document awareness** — `get_document_info` now includes `_other_open_documents` hint listing other open docs with their `doc_id`, title, and type
- **`save_document` first-save support** — accepts an optional `path` parameter to save unsaved documents for the first time (no more "Use File > Save As" error)
- **`create_document` with `path`** — optional `path` parameter to create and save a document in a single call (recommended to avoid ambiguity with multiple unsaved docs)
- **`read_log` tool (mcp-dev)** — new tool in the dev MCP proxy to read Nelson and LibreOffice logs with level/pattern filtering, so agents can diagnose friction without filesystem access

### Changed

- **`enumerate_open_documents` helper** — centralized in DocumentService, used by `list_open_documents` (replaces per-tool frame enumeration)
- **`_document` URI resolution** — protocol handler activates the matching frame before tool execution, so all existing tools benefit from document targeting without code changes
- **`_document` schema injection** — `schema_convert.py` auto-injects the `_document` parameter into all tools with `requires_doc=True`
- **Error messages** — `save_document` on unsaved docs now suggests the `path` parameter and lists supported extensions

## [0.4.1] — 2026-03-14

### Added

- **Document gallery** — new `documents` and `documents.folder` modules, mirroring the image gallery architecture with provider registry, folder provider, and SQLite+FTS5 indexing
- **Document gallery tools** — `docs_gallery_list`, `docs_gallery_get`, `docs_gallery_search`, `docs_gallery_providers`, `docs_gallery_update`, `docs_folder_rescan` (all `requires_doc=False`)
- **Document metadata extraction** — reads title, description, subject, keywords, creator, page count, word count, character count, paragraph count, image count, table count from ODF (`meta.xml` + `document-statistic`) and OOXML (`docProps/core.xml` + `app.xml`) via pure stdlib `zipfile` — no LibreOffice needed
- **Document metadata writing** — `docs_gallery_update` writes title, description, subject, keywords into ODF and OOXML files via zip rewriting (atomic temp-file swap); supports creating `docProps/core.xml` when absent
- **Document type filter** — `docs_gallery_list` and `docs_gallery_search` accept `doc_type` filter (writer, calc, impress, draw, other)
- **Document index** — SQLite+FTS5 database per folder (`~/.config/nelson/documents_<hash>.db`) with incremental mtime-based scanning, same pattern as image gallery

## [0.4.0] — 2026-03-13

### Added

- **Follow activity** — `core.follow_activity` config option auto-scrolls the document view to the location of MCP mutation operations (page granularity). Subscribes to `tool:completed` events; only triggers for MCP-caller mutations with a `paragraph_index` in the result
- **BM25 search ranking** — `search_fulltext` now scores results using BM25 relevance (IDF + term frequency normalization) with 2× heading boost, replacing the previous unranked set intersection
- **Search heading context** — `search_in_document` enriches results with nearest heading bookmark via `writer_tree.enrich_search_results()`
- **Panel "Show" button** — Actions panel now tracks `paragraph_index` per entry and shows a "Show" button to navigate to the paragraph of a completed action
- **Tunnel status dialog** — redesigned with separate MCP and SSE endpoint URLs, per-field copy buttons, and provider name in menu text
- **Options tab support** — modules with many settings can use tabs in their Options page; shared layout constants in `plugin/_layout.py`
- **`tool:completed` event enrichment** — EventBus now passes `is_mutation` and `doc` to `tool:completed` subscribers

### Changed

- **Mutation detection** — extended `_READ_PREFIXES` with `resolve_`, `navigate_`, `goto_`, `scan_`, `check_`, `export_`, `print_`, `document_health` so these tools are no longer misclassified as mutations
- **`get_page_count`** — now uses `model.getPropertyValue("PageCount")` (no cursor movement) instead of `jumpToLastPage()` with save/restore

### Fixed

- **Viewport stability on read operations** — all tools that resolve page numbers via the view cursor (`get_document_tree`, `get_document_stats`, `list_images`, `get_page_objects`, `search_fulltext` with pages, `resolve_locator page:`) now properly save/restore the viewport position using the pattern: save page + lock → work → unlock → `jumpToPage(saved_page)` + `gotoRange(saved)`
- **`annotate_pages` nested locking** — refactored from per-node `get_page_for_paragraph` calls (each locking/unlocking) to a single lock cycle with cached `para_ranges`
- **`list_images_writer` viewport jump** — wrapped image enumeration in a single lock cycle with save/restore after unlock
- **`_build_page_map` (fulltext search)** — added cursor restore after unlock
- **`get_page_objects` viewport jump** — added cursor save/restore around view cursor page resolution
- **Options handler early logging** — ensures nelson logger has a handler when `options_handler.py` loads before `main.py`

## [0.3.3] — 2026-03-10

### Added

- **Slide placeholders** — `list_placeholders`, `get_placeholder_text`, `set_placeholder_text` for Impress/Draw with role detection (title, subtitle, body) via ClassName or positional heuristic
- **`write_cell_range`** — bulk-write a 2D array of values to Calc cells (strings, numbers, booleans, formulas, null)
- **Hyperlink edit/remove** — `edit_hyperlink` and `remove_hyperlink` for Writer (inline HyperLinkURL + TextField.URL) and Calc (cell text fields)
- **`requires_doc` attribute** — `ToolBase.requires_doc = False` allows `create_document`, `open_document`, `list_open_documents`, `get_recent_documents` to work when no document is open

### Fixed

- **`create_document` with no doc open** — MCP protocol no longer blocks tools when no document is open; checks `requires_doc` attribute before rejecting
- **`insert_hyperlink` Writer** — fixed `IllegalArgumentException` by using inline `HyperLinkURL` property instead of `TextField.URL` via `insertTextContent()`
- **`insert_hyperlink` Calc double kwargs** — filtered shared params from kwargs to avoid `got multiple values` error
- **Conditional formatting entry parsing** — `_entry_to_dict()` now uses `XSheetCondition` interface methods (getOperator/getFormula1/getFormula2) instead of broken `getPropertyValues()`

## [0.3.2] — 2026-03-10

### Added

- **Impress detection** — `detect_doc_type()` now returns `"impress"` for Impress documents (previously conflated with `"draw"`), enabling future Impress-specific tools
- **`is_impress()` helper** — new method on `DocumentService` for explicit Impress type checks
- **Doc-type parameter namespacing** — `_flatten_doc_type_params()` in `ToolRegistry` allows tools to declare doc-type-specific params as nested objects (`"writer": {...}`, `"calc": {...}`) that are auto-flattened before execution
- **`get_draw_page()` bridge function** — resolves the correct `DrawPage` for any document type (Writer single page, Calc per-sheet, Draw/Impress multi-page)
- **Tool coverage analysis** — `docs/analysis/tool-coverage.md` with UNO API overlap research, unification roadmap, and doc-type namespacing design
- **Calc search tools** — `search_in_spreadsheet` and `replace_in_spreadsheet` with per-sheet and all-sheets modes
- **Calc comment tools** — `list_cell_comments`, `add_cell_comment`, `delete_cell_comment` via `XSheetAnnotation` API
- **Calc navigation tools** — `list_named_ranges` and `get_sheet_overview` (used area, charts, annotations, shapes)
- **Impress speaker notes** — `get_speaker_notes` and `set_speaker_notes` (first Impress-only tools)
- **Impress transitions** — `get_slide_transition` and `set_slide_transition` with 25 FadeEffect types, speed, auto-advance duration
- **Impress layouts** — `get_slide_layout` and `set_slide_layout` with 30 named layout types
- **Print tool** — `print_document` for all document types via `XPrintable`
- **Undo/Redo tools** — `undo` and `redo` for all document types via `XUndoManager`
- **`graphic_query.py` framework helper** — cross-document image listing/lookup via `getGraphicObjects()` (Writer) and DrawPage shape iteration (Calc/Draw/Impress)
- **Writer table tools** — `delete_table`, `set_table_properties` (equal columns, custom column widths, alignment, repeat header, background color, width), `add_table_rows`, `add_table_columns`, `delete_table_rows`, `delete_table_columns`, `write_table_row`
- **Calc chart tools** — `list_charts`, `get_chart_info`, `edit_chart`, `delete_chart` for managing embedded charts on sheets
- **Calc conditional formatting** — `list_conditional_formats`, `add_conditional_format`, `remove_conditional_format`, `clear_conditional_formats` via `XSheetConditionalEntries`
- **Impress/Draw master slides** — `list_master_slides`, `get_slide_master`, `set_slide_master` for master page management
- **Hyperlink tools** — `list_hyperlinks` and `insert_hyperlink` for Writer (URL text fields + inline HyperLinkURL) and Calc (cell text fields)

### Changed

- **Image tools unified** — `insert_image`, `list_images`, `get_image_info`, `delete_image` now work on all document types; non-Writer docs support `shape_index` lookup; `insert_image` uses doc-type namespacing for placement params
- **Validation order fix** — `ToolRegistry.execute()` now validates parameters before `_flatten_doc_type_params()`, so nested doc-type objects validate correctly against the schema

- **Styles tools unified** — `list_styles` and `get_style_info` now work on all document types (Writer, Calc, Draw, Impress) via `XStyleFamiliesSupplier`; auto-discovers available families when called without `family` param
- **Shape tools unified** — `create_shape`, `edit_shape`, `delete_shape`, `get_draw_summary` now work on all document types with drawing layer support; use doc-type namespacing for page/sheet selection
- **Draw tools support Impress** — all `doc_types = ["draw"]` updated to `["draw", "impress"]` for pages and slide tools
- **`download_image` unlocked** — now available on all document types (no UNO dependency)

### Fixed

- **close_document context loss** — closing a document no longer loses MCP context; `CloseDocument` now enumerates remaining frames and activates the next document via `frame.activate()`
- **Cache deploy missing icons** — `make cache` now syncs `build/generated/assets/` (PNG icons generated from SVG) into the extension cache

### Removed

- **Broker tools** — deleted `list_available_tools` and `request_tools` (legacy chatbot feature, was broken — missing `get_tool_summaries`/`get_tool_names_by_intent` methods)

## [0.3.0] — 2026-03-07

### Added

- **HTTP client utilities** — `plugin/framework/http_client.py` with shared `parse_endpoint()`, `http_request()`, `http_json()` used by all image providers
- **HTTP helper functions** — centralized `read_json_body()`, `send_json()`, `send_cors_headers()` in `http_server.py`, eliminating 3× duplication across modules
- **Config API gate** — `http.enable_config_api` option (disabled by default) controls `/api/config` endpoint exposure
- **Debug API gate** — `debug.enable_api` option (disabled by default) controls `/api/debug` endpoint exposure
- **Debug module HTTP API** — `/api/debug` endpoint moved from MCP protocol to dedicated debug module with eval, exec, call_tool, trigger, services, config actions
- **AI images indexer** — `plugin/modules/ai_images/indexer.py` for CLIP-based gallery auto-tagging
- **SD WebUI scripts** — install, launch, and stop scripts for Forge/A1111

### Changed

- **Type hints** — added to all framework base classes (`ToolBase`, `ServiceBase`, `ModuleBase`, `ToolContext`, `EventBus`, `ServiceRegistry`) and provider ABCs (`ImageProvider`, `GalleryProvider`)
- **SD WebUI provider** — refactored to use shared `http_json()`, proper connection cleanup via `try/finally`
- **OpenAI provider** — refactored to use shared `http_json()`, removed raw `http.client` usage
- **Silent error handling** — replaced bare `except: pass` with `log.debug(..., exc_info=True)` across indexer, sdapi module, and service registry
- **Debug endpoint path** — renamed from `/debug` to `/api/debug` for consistency with `/api/config`
- **MCP protocol cleanup** — removed debug handlers from `mcp/protocol.py` (now in debug module)

### Security

- `/api/config` and `/api/debug` endpoints are now **disabled by default** — must be explicitly enabled in Options

## [0.2.1] — 2026-03-05

### Added

- **Options page scrollbar** — pages with overflowing content now get a vertical scrollbar at runtime
- **Ollama model selector** — OpenCode config has a dropdown populated from installed Ollama models

### Changed

- **Windows launcher fixes** — proper `CREATE_NEW_CONSOLE` subprocess, PowerShell quoting for args with spaces, "Press Enter to close" on exit
- **Recent documents tool** — rewritten to use LO configuration registry (`PickList` history)
- **Sidebar panel background** — reads system DialogColor from LO theme instead of hardcoded value (fixes black background on Windows)
- **Launcher CWD defaults** — empty CWD field now shows the default path via `default_provider`; helper says "Clear to restore default"
- **OpenCode AGENTS.md** — rewritten for small local models: step-by-step workflow, concrete tool call examples, locator patterns (`bookmark:`, `heading_text:`)

### Removed

- `--continue` flag from OpenCode default args (caused stale session issues)

## [0.2.0] — 2026-03-05

### Added

- **Sidebar panel factory** with Actions and Jobs panels in the Nelson deck
- **Job manager** — framework-level background task runner with `get_job` / `list_jobs` tools
- **AI image generation/editing tools** — `generate_image` and `edit_image` submit background jobs, with gallery auto-save and configurable filename templates
- **Launcher modules** — Claude Code, Gemini CLI, and OpenCode launchers with install scripts and prompt templates
- **Panel module** — UNO panel factory registration for sidebar panels
- **Options widgets**: `button` (with optional confirm dialog), `check` (runtime status display), multiline helpers
- **Folder gallery tools**: `rescan` tool, rescan/reset buttons in Options, `rescan_on_startup` config toggle
- `.mcp.json-dist` template for MCP server configuration

### Changed

- Refactored `generate_manifest.py` — extracted `_emit_field` / `_add_widget` to deduplicate XDL generation across pages, inline children, and list_detail dialogs
- About dialog now shows the extension logo and updated GitHub URL (`nelson-mcp`)
- `constants.py` URLs updated to `quazardous/nelson-mcp`
- Folder gallery provider supports `dest_name` with subdirectory creation
- `FolderIndex.scan()` accepts `force` flag for full re-index
- AI Horde provider passes `prompt_strength` parameter

## [0.1.0] — 2026-03-05

### Changed

- Project renamed from **LocalWriter** to **Nelson**. Version numbering reset to 0.1.0 to reflect the new project identity. Previous versions (1.x) refer to the LocalWriter era.

## [1.7.3] — 2026-02-28

### Changed

- Sidebar panels use programmatic Python layout instead of XDL files (fixes cross-VCL-backend rendering issues on KDE/Qt)
- Added `plugin/framework/panel_layout.py` with `create_panel_window()` and `add_control()` helpers
- Removed `LocalWriterDialogs/` (XDL sidebar dialogs no longer needed)
- Cross-renderer testing documentation in DEVEL.md and AGENTS.md

## [1.7.2] — 2026-02-27

### Changed

- Chat spinner: braille circling dot animation
- Removed `chatbot.show_panel` option (LO sidebar API limitation)
- `description.xml` generated from template (`description.xml.tpl`)
- Release process documented in AGENTS.md and DEVEL.md

## [1.7.0] — 2026-02-27

### Added

- Inline submodule config: `config_inline: true` merges fields onto parent page with labeled separators
- `config_inline` accepts explicit module name (e.g., `config_inline: main`) for cross-module grouping
- Page titles (bold) and helpers on all module config pages
- Automatic cleanup of stale XDL files during build

### Changed

- Tunnel submodules (bore, cloudflare, ngrok, tailscale) inlined onto parent Tunnel page
- Core and debug modules inlined onto Main page
- Writer and calc modules inlined onto Doc page
- Renamed module `common` to `doc`
- Bold title (font-weight 150) and semibold separator labels (font-weight 110) via `dlg:styles`

### Fixed

- `get_provider_options()` missing `services` parameter (tunnel provider dropdown was empty)
- Options handler early return on modules with no own config but with inline children
- Submodules with no visible config fields no longer show empty separators

## [1.6.0] — 2026-02-26

### Added

- Tool broker: two-tier tool delivery with core tools always sent, extended tools on demand
- Intent-based tool grouping: 78 extended tools tagged (navigate/edit/review/media)
- Meta-tools: `request_tools(intent="...")` and `list_available_tools()`
- Lazy probe: Enter sends without tools, auto-retries if LLM needs them
- Chat vs Do modes: Enter=lazy, Ctrl+Enter=force tools, status label hint
- BROKER_HINT in system prompt to guide LLM on intent activation
- Ollama model pull/status support
- Cross-platform Makefile, Windows dev setup scripts

### Changed

- OpenAI streaming improvements
- Broker logging in streaming.py (broker vs classic mode)

## [1.5.1] — 2026-02-25

### Changed

- Unified streaming + tool-calling loop into `chat_event_stream()` generator in `streaming.py`
- Panel and HTTP API chatbot handlers now consume the same NDJSON event stream

## [1.5.0] — 2026-02-25

### Added

- Document context strategies (full/page/tree/stats/auto) with config `chatbot.context_strategy`
- Session summary compression: older messages condensed when history exceeds 24K chars
- Chatbot HTTP API module (`chatbot_api`): REST/SSE endpoints for external integrations
- Debug module: System Info and Test AI Providers actions (conditional on `debug.enabled`)
- Dummy AI provider (`ai_dummy`): Homer Simpson mode for testing (streams "D'oh!")
- Enter-to-send in chat panel (Shift+Enter for newline), configurable via `chatbot.enter_sends`
- Query input history with up/down arrow keys, persisted across sessions
- EndpointImageProvider: separate image instance when `image: true` on ai_openai instances
- Model name displayed in AI Settings dropdown labels
- `internal: true` support in module.yaml config fields (hidden from Options UI, stored in registry)

### Changed

- AI Settings panel: fixed height, inline labels ("Text AI" / "Image AI") next to dropdowns
- AI Settings panel: wider dropdowns, better vertical spacing

## [1.4.0] — 2026-02-25

### Changed

- Removed `LlmService` and `ImageService` shims — `AiService` is the sole AI service
- Moved provider ABCs (`LlmProvider`, `ImageProvider`) from `core/services/` to `ai/provider_base.py`
- Writer image tools use `services.ai.generate_image()` directly (no more `services.image`)
- Module dependencies: `chatbot`, `writer`, `draw` now require `ai` instead of `llm`/`image`
- AI provider modules no longer declare `provides_services: [llm]` or `[image]`
- Core module no longer provides `llm` or `image` services

## [1.3.0] — 2026-02-25

### Added

- AI Settings sidebar panel with dropdown selects for Text AI and Image AI instances
- Volatile instance selection: sidebar changes are session-only, Options panel sets persistent defaults
- `AiService.set_active_instance()` / `get_active_instance()` for volatile overrides
- Dynamic status display in query label ("Ask (Ready)", "Ask (...)")

### Changed

- Renamed config keys `ai.text_instance` / `ai.image_instance` → `ai.default_text_instance` / `ai.default_image_instance`
- Chat panel: removed "Chat:" response label, response area starts at top
- Chat panel: query label shows status instead of separate status field
- Sidebar panel order: AI Settings first, Chat with Document second
- Dropdown controls created programmatically via `addControl()` for proper rendering in sidebar

## [1.2.0] — 2026-02-25

### Added

- Unified AI service (`plugin/modules/ai/`) with model catalog, instance registry, and capability-based routing
- Flat model catalog format: each model has `ids` (provider-specific IDs) and `capability` field
- `resolve_model_id()` helper for provider-aware model ID resolution
- YAML model files support both new flat format and old grouped format (backward-compatible)
- `providers` field on custom models to restrict visibility to specific providers
- Endpoint-based image provider (`ai_openai/image_provider.py`)
- Menus, dialogs, icons, and dispatch handler via module manifests
- `generate_manifest.py`: XDL dialog generation, Addons.xcu menus, Accelerators.xcu shortcuts
- Options handler: list_detail widget, file picker, number spinner, dynamic options_provider
- Chatbot module: panel factory, dialog-based settings, multi-instance support
- Document service helpers (`core/services/document.py`)
- Example YAML model files in `contrib/yaml/`

### Changed

- Renamed AI modules: `openai_compat` → `ai_openai`, `ollama` → `ai_ollama`, `horde` → `ai_horde`
- Model catalog: nested `{provider: {cap: [...]}}` dict → flat list with `ids`/`capability` per model
- Deduplicated cross-provider models (Llama 3.3, Mistral Large, GPT-OSS, Mistral 7B, Pixtral Large)
- `get_model_catalog(providers=)` accepts provider key list instead of single `provider_type`
- AI module `get_model_options()` functions now use provider-filtered catalog

### Removed

- Old status bar icons (`running_*.png`, `starting_*.png`, `stopped_*.png`)

## [1.1.1] — framework branch

> The master port is not yet complete.

### Added

- Modular plugin framework with service registry, tool registry, event bus, and YAML-based module manifests
- 39 tools ported from mcp-libre (editing, search, images, frames, workflow, lifecycle, impress, diagnostics)
- HTTP server, tunnel, batch, writer navigation, and writer index modules

### Changed

- Architecture: flat `core/` monolith → modular `plugin/framework/` + `plugin/modules/`
- Config: `localwriter.json` → per-module YAML schemas with LibreOffice native Options panel
- Build: `build.sh` → `Makefile` + Python scripts (cross-platform)

### Removed

- `core/` directory, root-level `main.py`/`chat_panel.py`, custom settings dialogs
- `localwriter.json.example`, `build.sh`, root `META-INF/`
- `pricing.py`, `eval_runner.py` (not yet ported)

### Fixed

- UNO context going stale — now uses fresh `get_ctx()` on every call
- `search_in_document` regex compilation and result counting
- `set_image_properties` crop parameter handling
