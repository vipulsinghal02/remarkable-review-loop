# remarkable-review-loop

Read on a reMarkable tablet, write your questions in the margin, and get them answered by
[Claude Code](https://claude.com/claude-code) on your laptop while you keep reading.

![You read and write on the tablet; your ink syncs to the reMarkable cloud; Claude checks it every minute and answers each slide you finish on a dashboard on your laptop](docs/figures/hero.png)

There are two ways to work. The **live reading session** is the main one: you read, and each slide
or section you finish is answered within a few minutes. The **review loop** works in rounds: you
annotate a whole document, and Claude sends back a revised version with review notes.

### Live reading session (the main mode)

Say `/rmsesh -n <name> <document>` and read. Write questions and remarks on the tablet as they come
up. When you finish a slide, its notes are answered on a dashboard in your browser, usually within
a few minutes, with LaTeX and figures where they help. The document itself is not changed during a
session. Claude keeps a running list of the edits it needs at the top of the dashboard, and offers a
new version with them when the session ends. See
[Live reading sessions](#live-reading-sessions) below.

### Review loop

![You annotate a whole document and write READY FOR REVIEW; it syncs to the cloud, is picked up within 30 minutes even overnight, and Claude sends back the next version with review notes](docs/figures/review-hero.png)

1. Claude writes a document (a LaTeX deck, memo or report) and sends the PDF to your reMarkable.
2. You read it on the tablet and annotate by hand: questions, corrections, scratch work.
3. When you are done, you write **READY FOR REVIEW** at the top of page 1.
4. Claude pulls the annotated copy, isolates your ink from the printed page, and works through each
   annotation. It fixes some, answers some, leaves some unchanged (with the reason), and asks about
   the unclear ones. Your annotations are input, not orders.
5. Claude sends back a new version and a short review-notes PDF. The notes show each annotation as a
   crop of your handwriting, what Claude read, and its response.
6. Over time Claude keeps a log of what you tend to correct or find unclear (`reviewer_habits.md`),
   and reads it before writing the next document.

You can also start from the tablet. Make a subfolder in the `Claude` folder, put a document in it,
and write READY FOR REVIEW on page 1. The first time this happens in a new subfolder, Claude sets up
a project for it in your home repo (as described in `project_setup.md`), then reviews the document.

A watcher (cron, every 30 minutes) does all of this unattended. Its polling uses no model tokens:
a headless Claude session starts only when the top of page 1 of a tracked document has changed.
You can also check by hand at any time.

### Which one

| | **Live reading session** | **Review loop** |
|---|---|---|
| You | write notes as you read | annotate a whole document, then write READY FOR REVIEW |
| Claude | answers each slide or section on a dashboard on your laptop, within a few minutes | revises the document and sends back a new version plus review notes |
| Rhythm | while you read; ends after an hour without new ink | rounds, hours or days apart; can run unattended |
| Skills | `/rmsesh` | `/remarkable`, `/remarkable-watch`, `/remarkable-check` |

## Skills

| Skill | What it does |
|---|---|
| `/rmsesh` | Live reading session: your notes on the documents in scope are answered on a local dashboard as you finish each slide or section. `/rmsesh [name]` resumes, `-n [name] <doc>...` starts a new dashboard, `-l` lists dashboards, `-a`/`-rm <doc>...` change the scope, `-s` stops |
| `/remarkable` | Sending (upload gate, visual review, upload) and the review round |
| `/remarkable-watch` | `on` (48 h), `on <N>h`, `always`, `off`, `status`: the 30-minute watcher and its health check |
| `/remarkable-check` | Check now and review in the current session |

## Live reading sessions

| You type | What happens |
|---|---|
| `/rmsesh -n [name] <doc> ...` | start a new dashboard on these documents (the name is optional) |
| `/rmsesh` | resume the last dashboard with its documents |
| `/rmsesh <name>` | resume that dashboard |
| `/rmsesh -l` | list dashboards: documents, entries, sessions and a one-line description |
| `/rmsesh -a <doc> ...` / `-rm <doc> ...` | add or remove documents (`-d <name>` for another dashboard); a running session follows |
| `/rmsesh -s` | stop |

A document is named the way you would say it (`my_deck_v3`); a remote path or any unique part of
one also works.

- **What counts as a unit.**
  - In a 4-up copy, each slide.
  - On a landscape page, the page.
  - In a portrait document with bookmarks (LaTeX with hyperref, Markdown via pandoc), each section.
  - Otherwise each page, including pages you insert on the tablet.
  - Nearby strokes are grouped first, and each group goes to the unit that holds most of it, so
    handwriting that runs over a slide's edge stays with its slide.
- **When a unit is answered.** Only when it looks finished, so half-written notes are never answered:
  - the next check shows new ink on a different unit, or
  - you draw a small, roughly filled square (∎, 2–4 mm) near its bottom right (for a section: on the
    right of the page). A ∎ closes everything you wrote on that tablet page as one entry, so a note
    that runs over several slides is answered once, or
  - it has had no new ink for 5 minutes (`--quiet`).
- **The dashboard.**
  - One row per unit: a crop of the slide with the new ink in its own colours (older ink pale grey),
    a transcription of what you wrote, and the answer.
  - It is served by `python -m http.server` on 127.0.0.1 only (port 8765), so it is not reachable
    from other machines.
  - The page refreshes itself every few seconds and shows whether the session is watching or
    answering, and which slides are still open.
  - At the top, a running list of the edits the documents need, collected from your notes; Claude
    offers to make them when the session ends.
  - "Tablet last synced" shows when the tablet last uploaded to the cloud. If it is old while you
    are writing, the tablet is not syncing (check its Wi-Fi), so nothing new can be answered.
  - Equations render with a local copy of MathJax.
  - Every dashboard is a folder under `~/.local/share/rmk/dashboards/<name>/`. Its `index.html` also
    opens from disk later, equations included.
- **How long it runs.** The session runs in the Claude Code chat that started it and ends after
  60 minutes without new ink (`--idle`).
  - If the laptop sleeps, the checker pauses and carries on when it wakes.
  - After a restart or a closed chat, `/rmsesh` resumes. Ink written in between counts as new, and
    only one checker ever runs.
- **Safeties.** A session cannot sweep up your whole tablet:
  - **Number of documents:** at most 5 per dashboard (`max_docs`), and never more than 10 whatever
    the setting.
  - **Where documents may be:** only single documents in the `Claude` folder, named one at a time.
    Folders, wildcards, and anything outside that folder are refused. To read a personal notebook in
    a session, move it into `Claude/` on the tablet.
  - **Size:** a document over 200 pages or 100 MB (`max_pages`, `max_mb`) needs your explicit
    approval once. It is remembered per document, so long-running notebooks work after that.
  - **How often each document is checked:** the document you last wrote on every minute, the
    others every 5 minutes (`slow_check_s`).
  - **Session length:** a session ends after 4 hours even with steady ink (`max_hours`).
    `/rmsesh` resumes it.

  Set these under `"rmsesh"` in `~/.config/rmk/config.json`.
- **Cost.** Checking uses no model tokens: one `rmapi stat` per document per minute, and a download
  only in the 10 minutes after the document changed or new ink arrived (the tablet uploads in stages,
  and later ink can arrive without a new timestamp). Claude works only when a unit is finished. If the cloud
  rate-limits (HTTP 429), the checks back off, to at most one every 10 minutes.

## How it works

- **Upload gate.** `rmk check` must pass before anything is sent. It applies your policy terms
  (`policy.json`) and optional extra checks (`checks_local.py`) to the PDF text layer and the LaTeX
  sources, and blocks PDFs with attachments. It also renders every page, which Claude must look at
  (`rmk attest`). `rmk send` refuses a file whose exact sha256 has not passed both steps.
- **Page shape.** The reMarkable 2 and Paper Pro screens are 4:3. A page of another shape (a 16:9
  slide, an A4 or Letter page) shows with grey bands you can write in, but that ink is outside the
  PDF page, and the toolbar covers the page's left edge. `rmk pad` makes a tablet copy: each page's
  content unscaled on a page of the screen's shape (4:3 for landscape pages, 3:4 for portrait), with
  room on the left for the toolbar. Nothing is re-typeset; text and links are kept. `rmk check` warns
  when a page is not screen-shaped. Documents written for the tablet can use 3:4 paper from the start.
- **4-up copies.** `<pdf_python> skills/remarkable/scripts/nup4.py deck.pdf out.pdf` puts four
  slides on each 4:3 landscape page in Z order (top left, top right, bottom left, bottom right), with
  the left 7.5% kept clear for the toolbar. Each slide is copied without re-typesetting. Tablet page N
  holds slides 4N-3 to 4N. The slide positions are recorded in the PDF, so `/rmsesh` knows which slide
  ink is on (`--portrait` for 3:4 pages).
- **Structure and margin checks.** `rmk check` also blocks two faults that page images do not show:
  a content stream written inline in a page (valid enough for most viewers, but the tablet shows the
  page blank), and anything drawn in the left 7.5% of a page, under the toolbar (`--allow-left`).
- **Ink isolation.**
  - The annotated PDF (from `rmapi geta`) is compared pixel by pixel with the PDF that was sent, so
    only your ink remains.
  - Pages you inserted are detected: they do not contain the original page's printed content.
  - Notebooks and other documents without an original are treated as all ink. Notebooks skip
    `rmapi geta`, which fails on newer notebook bundles: their pages are drawn from the raw `.rm`
    files with rmc, and the READY check compares strokes instead of pixels.
- **Change detection.** `rmapi stat` reports each document's modification time. A document is pulled
  when it changed. It becomes a review candidate when the top 30% of page 1 changed since the last
  pull, which is where READY FOR REVIEW goes. For a second round, erase it and write it again.
- **Unattended rounds.**
  - The watcher runs `claude -p` in your home repo with a restricted tool list. That session reads
    page 1, confirms READY FOR REVIEW, and runs the round.
  - It appends a summary to `watch_reviews.md`.
  - Failed rounds are retried at most twice per pull.
  - `rmk watch status` reports a missing cron line, stale runs, failed rounds and an expired
    reMarkable token.
## Setup

1. **rmapi** ([ddvk fork](https://github.com/ddvk/rmapi), v0.0.35 tested):
   ```
   mkdir -p ~/.local/share/rmk/bin && cd /tmp
   curl -LO https://github.com/ddvk/rmapi/releases/download/v0.0.35/rmapi-linux-amd64.tar.gz
   tar xzf rmapi-linux-amd64.tar.gz -C ~/.local/share/rmk/bin
   ~/.local/share/rmk/bin/rmapi     # enter the one-time code from my.remarkable.com/device/browser/connect
   ```
   The token is stored in `~/.config/rmapi/rmapi.conf`.
2. **Dependencies:**
   - Python with numpy, Pillow and scipy (and `markdown` for `/rmsesh`)
   - poppler-utils (`pdftoppm`, `pdftotext`, `pdfinfo`, `pdfimages`, `pdfdetach`)
   - a LaTeX engine for the review notes (`tectonic` works well)
   - Claude Code (`claude` on the PATH) for unattended rounds
   - recommended: a venv at `<rmk_home>/rmc_venv` with [rmc](https://github.com/ricklupton/rmc) and
     [pypdf](https://pypi.org/project/pypdf/)
     (`python3 -m venv <rmk_home>/rmc_venv && <rmk_home>/rmc_venv/bin/pip install rmc pypdf`):
     rmc draws ink that `rmapi geta` would clip, and pypdf makes the screen-shaped copies of `rmk pad`
   - for `/rmsesh`: a local MathJax, so dashboards work offline:
     `curl -L --create-dirs -o <rmk_home>/dashboards/_assets/tex-svg.js https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-svg-full.js`
3. **Install:** `./install.sh`. This symlinks the four skills into `~/.claude/skills/`, creates
   `~/.config/rmk/` from `config.example/`, and puts an `rmk` command in `~/.local/bin`.
4. **Configure** `~/.config/rmk/`:

   | File | Set |
   |---|---|
   | `config.json` | `rmk_home` (state and downloads; put it on a disk with room), `python`, `home_repo` (where unattended sessions run), `writing_rules` (your CLAUDE.md or style guide), `headless` (model, extra PATH and env, directories the session may edit) |
   | `policy.md` | what may go to the tablet, in words |
   | `policy.json` | the automatic policy terms |
   | `checks_local.py` | optional extra checks; see the example |
   | `project_setup.md` | how a project started from the tablet is set up in your repo |

5. **Optional.** Turn on the watcher with `rmk watch on --always`. Then add a session-start hook so a
   broken watcher is noticed whenever you open Claude Code in your repo, in `.claude/settings.local.json`:
   ```json
   {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "rmk watch status --quiet"}]}]}}
   ```

## Known limits

- **Ink outside the page:** `rmapi geta` draws each page at the PDF's page size, so ink outside it
  is lost: the left side of handwriting on an inserted page, and anything written in the grey bands
  around a page not shaped like the screen. With rmc installed, `pull` redraws inserted and notebook
  pages from the raw `.rm` files, and on pages of the PDF draws any strokes outside the page onto a
  larger canvas around it. (rmc's units are PDF points, with the page at x in [-W/2, W/2] and
  y in [0, H]; checked on documents in portrait orientation only.) Sending screen-shaped pages
  (`rmk pad`) avoids the problem.
- **Open a new document on the tablet first.** If the tablet and the desktop or phone app both open a
  newly sent document before they have synced, each builds its own page list and the cloud keeps
  both, so every page appears twice on the tablet. Ink is still read correctly; the duplicates are
  just in the way. Delete the empty copies in the tablet's page overview.
- **Pen types:** only the fineliner has been tested so far; highlighter and pencil rendering is
  unverified.
- **Security:** everything you send goes through the reMarkable cloud. The gate and the visual review
  are only as good as your policy; write it down in `policy.md`.
