# remarkable-review-loop

A review loop between [Claude Code](https://claude.com/claude-code) and a reMarkable tablet.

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

## Skills

| Skill | What it does |
|---|---|
| `/remarkable` | Sending (upload gate, visual review, upload) and the review round |
| `/remarkable-watch` | `on` (48 h), `on <N>h`, `always`, `off`, `status`: the 30-minute watcher and its health check |
| `/remarkable-check` | Check now and review in the current session |
| `/rmsesh` | Live reading session: your notes on the documents in scope are answered on a local dashboard as you finish each slide or section. `/rmsesh [name]` resumes, `-n [name] <doc>...` starts a new dashboard, `-l` lists dashboards, `-a`/`-rm <doc>...` change the scope, `-s` stops |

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
- **Ink isolation.**
  - The annotated PDF (from `rmapi geta`) is compared pixel by pixel with the PDF that was sent, so
    only your ink remains.
  - Pages you inserted are detected: they do not contain the original page's printed content.
  - Notebooks and other documents without an original are treated as all ink.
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

- **Reading sessions (`/rmsesh`).**
  - While you read, the tablet is checked every minute for new pen strokes on the documents in
    scope.
  - Strokes are grouped by unit: a slide (one cell of a 4-up copy made by `nup4.py`, or a landscape
    page), a section of a portrait document (from the PDF bookmarks), or else a page.
  - A unit is answered once you move to another unit, or draw a small filled square (∎) at its
    bottom right, or after 5 quiet minutes.
  - Answers appear on a dashboard served on 127.0.0.1 only (port 8765), newest first, with LaTeX
    (local MathJax) and images.
  - The session ends after 60 minutes without new ink.
  - Each dashboard is a folder under `~/.local/share/rmk/dashboards/` whose `index.html` also opens
    from disk.
  - The session runs inside the Claude Code chat that started it. After a restart, `/rmsesh`
    resumes it.
- **4-up copies.** `python skills/remarkable/scripts/nup4.py deck.pdf out.pdf` puts four slides on
  each 4:3 landscape page (Z order, the left 7.5% kept clear for the toolbar), copying each slide
  without re-typesetting it. It records the slide positions in the PDF so `/rmsesh` knows which
  slide ink is on (`--portrait` for 3:4).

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
   - Python with numpy, Pillow and scipy
   - poppler-utils (`pdftoppm`, `pdftotext`, `pdfinfo`, `pdfimages`, `pdfdetach`)
   - a LaTeX engine for the review notes (`tectonic` works well)
   - Claude Code (`claude` on the PATH) for unattended rounds
   - recommended: a venv at `<rmk_home>/rmc_venv` with [rmc](https://github.com/ricklupton/rmc) and
     [pypdf](https://pypi.org/project/pypdf/)
     (`python3 -m venv <rmk_home>/rmc_venv && <rmk_home>/rmc_venv/bin/pip install rmc pypdf`):
     rmc draws ink that `rmapi geta` would clip, and pypdf makes the screen-shaped copies of `rmk pad`
3. **Install:** `./install.sh`. This symlinks the three skills into `~/.claude/skills/`, creates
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
- **Pen types:** only the fineliner has been tested so far; highlighter and pencil rendering is
  unverified.
- **Security:** everything you send goes through the reMarkable cloud. The gate and the visual review
  are only as good as your policy; write it down in `policy.md`.
