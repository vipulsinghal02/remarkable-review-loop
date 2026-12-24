---
name: remarkable
description: Send decks, memos and reports to the user's reMarkable tablet, and pick them back up with the user's handwritten annotations for a review round (address questions, fix, answer, push back, upload the next version plus review notes). Also handles documents the user starts from the tablet by putting them in a subfolder of the Claude folder. Use when the user says "send this to my remarkable", "put it on the remarkable", "pick up my annotations", "READY FOR REVIEW", or names /remarkable. Enforces the configured upload policy and keeps a log of the user's recurring edits so the writing improves over time.
---

# /remarkable

The loop works like this:
1. I write a document and it goes to the user's reMarkable.
2. The user reads and annotates it by hand.
3. When done, the user writes **READY FOR REVIEW** at the top of page 1.
4. Either the watcher (`/remarkable-watch`) or a manual check (`/remarkable-check`) picks it up.
5. I read the annotations and decide what to do with each one.
6. I make a new version plus a short review-notes PDF, and send both back.

The user can also start a document from the tablet. Any document put into a subfolder of the remote
root (default `/Claude/<Folder>/`) is discovered. The first time a document in a new folder is marked
ready, the project is set up in the home repo (see "Projects started from the tablet").

Everything runs through `rmk` (the wrapper `install.sh` puts on the PATH; it runs `scripts/rmk.py`
with the configured Python, which needs numpy, Pillow and scipy). Configuration lives in
`~/.config/rmk/` (`$RMK_CONFIG`):

| File | Holds |
|---|---|
| `config.json` | paths, home repo, LaTeX command, headless settings, `paper_radio` (S6) |
| `policy.md` | what may and may not go to the tablet, in words; **read it before sending** |
| `policy.json` | the automatic policy terms |
| `checks_local.py` | optional extra automatic checks |
| `project_setup.md` | how to set up a project started from the tablet |
| `reviewer_habits.md` | the log of the user's recurring edits |

State and every downloaded or rendered file live in `rmk_home` (from `config.json`).

```
rmk pad    <pdf> --out <tablet pdf>   # tablet copy: each page unscaled on a 4:3 page, room on the left
rmk check  <pdf> --tex <tex>          # upload gate + page images for the visual review
rmk attest <pdf> --note "<what I looked at>"
rmk send   <pdf> --project <project> --tex <tex>
rmk status [<project>/<name>]
rmk pull   <project>/<name>
rmk crop   <project>/<name> --page N --box x0 y0 x1 y1 --out <png>
rmk scan                              # discover tablet docs, pull changed ones, list candidates
rmk mark   <project>/<name> not_ready|reviewed|closed
rmk project-done <Folder> --dir <project folder> --kb <knowledge folder>
rmk watch  on [--hours 48 | --always] | off | status
```

## Sending (S1 to S5)

- **S1. Write and compile.** Use the `latex_cmd` from `config.json`. Before writing, read
  `reviewer_habits.md` and apply its patterns, together with the home repo's writing rules
  (`writing_rules` in `config.json`, if set).
- **S1b. Page shape: fill the screen.** The reMarkable 2 and Paper Pro screens are 4:3. A page of
  another shape shows with grey bands; the user can write in them, but that ink is outside the PDF
  page, and the toolbar covers the page's left edge. This applies to every document, not only slides.
  - **Documents written for the tablet** (memos, reports, review notes): set the paper to the
    screen's shape from the start, portrait 3:4, for example
    `\usepackage[paperwidth=150mm,paperheight=200mm,left=22mm,right=12mm,top=14mm,bottom=14mm]{geometry}`,
    so the left margin clears the toolbar. A document also meant for printing keeps its paper and is
    padded instead.
  - **Anything else** (16:9 Beamer decks, A4 or Letter documents, PDFs from elsewhere): send a copy
    made by `rmk pad <pdf> --out <dir>/<name>_v<N>.pdf`. Each page's content goes unscaled on a page
    of the screen's shape (4:3 for a landscape page, 3:4 for a portrait one), with 7.5% of the page
    width clear on the left (`--left`) and the rest above and below. It enlarges the page boxes and
    shifts the content and link rectangles with pypdf (in `pdf_python`, default the rmc venv), so
    nothing is re-typeset and text and links survive. Keep the original for presenting or printing;
    check, attest and send the copy, with the original `.tex` as `--tex`. (pdfpages through
    tectonic segfaulted on a 126-page Beamer deck, so it is not used.)
  - **Several slides per page** (the user reads 4 slides at a time): `<pdf_python>
    scripts/nup4.py <deck.pdf> <out.pdf>` puts four slides on each 4:3 landscape page in Z order, the
    left 7.5% clear, without re-typesetting them. It records the cell positions (`/RmkCells`) for
    `/rmsesh`. Send it as is, not through `rmk pad`. Tablet page N holds slides 4N-3 to 4N.
  - `rmk check` warns when a page is not shaped like the screen.
- **S2. `rmk check`.**
  - **What it checks:** the policy terms in `policy.json`, figure names matching the blocked-figure
    pattern, PDF attachments, and whatever `checks_local.py` adds. It reads the PDF text layer
    (including text inside vector figures) and the `.tex` sources. It also blocks two layout
    faults the page images cannot show or that are easy to miss:
    - **inline streams** (a content stream written directly in a page's `/Contents` array, not as
      an indirect object): invalid PDF that poppler still draws but the tablet shows as a blank
      page. No override. Any script that builds pages with pypdf must add each stream with
      `writer._add_object` and list only references.
    - **content under the toolbar:** anything in the left 7.5% of a page (`toolbar_clear` in
      `config.json`). This applies to every layout, including several slides per page.
  - **Overrides:**
    - findings marked "no override" never pass
    - `--allow-token` is only for a token that is plainly harmless, such as a file name
    - `--allow-figure` is only after looking at the figure
    - `--term-ok "<quote>"` only with the user's explicit approval for that document, quoted
    - `--allow-left` only when the user asked for content under the toolbar
  - **If it fails,** fix the source and recompile. Never send a redacted copy whose source still has
    the material.
- **S3. Visual review: look at every page image** that `check` lists. Pages with raster images are
  also rendered at 110 dpi. Text checks cannot see inside images, so this is where anything
  `policy.md` forbids is caught when it appears in a figure.
- **S4. `rmk attest`** with a note naming what was looked at. `send` refuses without a passing check
  and an attest for the **same sha256**, so any recompile needs a new check.
- **S5. `rmk send --project <p>`.** The document goes to `<remote root>/<p>/<name>`. A `_v<N>` suffix
  on the name sets the version. Tell the user what was sent and where.
  Also tell the user: **open it on the tablet first**, and in the reMarkable desktop or phone app only
  after the tablet has synced it. If two devices open a new document before syncing, each builds its
  own page list and the cloud keeps both, so every page shows up twice on the tablet (seen
  2026-12-18: 42 pages for a 21-page PDF, each pair stamped by a different device). Ink is still read
  correctly, since pages are matched to the PDF by their `redir`, but the reader sees each page twice.
- **S6. Paper Radio (optional).** Only if the `listen` skill is installed (`~/.claude/skills/listen`).
  It narrates a document and sends it to the user's Paper Radio app, so they can listen to it
  away from the desk before annotating it. Follow `paper_radio` in `config.json`:
  - `"ask"` (the default when the key is missing): after S5, ask once whether to send it to
    Paper Radio as well.
  - `"always"`: do it without asking.
  - `"never"`: skip this step.

  To send it, load the `listen` skill with the Skill tool. Narrate the original PDF, not the
  `rmk pad` tablet copy, and pass the `.tex` so equations are taken from it exactly. Use the
  `standard` length unless the user says otherwise, and `gist` for review notes. Paper Radio stores
  the document in the user's own claude.ai account. `policy.md` governs the tablet: if it also
  restricts Claude services, follow it here. Unattended rounds skip S6 (the watcher's prompt says so).

## Review round (R1 to R7)

- **R1. Find what is ready.** `rmk scan` discovers new tablet documents, pulls every tracked document
  that changed, and lists those whose **top of page 1 changed** since the last pull. Or `rmk pull` a
  document the user names.
- **R2. Check for READY.** Read `ready_check.png` (the top 30% of device page 1). If it does not say
  READY FOR REVIEW, run `rmk mark <doc> not_ready` and stop, unless the user said in chat to go ahead.
  For a second round, the user erases the old READY FOR REVIEW and writes it again; this changes the
  top of page 1.
- **R3. Read the annotations.**
  - For each page `pull` lists with ink, read `ink_pNN.png`: the user's ink in colour over a faded
    copy of the page. For pages the user inserted, this is the page itself (`rm_pNN.png`, drawn
    unclipped from the `.rm` file when `rmc` is installed). For notebooks it is `ann-N.png`, the
    page drawn from its `.rm` file over its whole ink extent (see "Notebooks" below).
  - Read `ann-NN.png` (the full annotated page) when the context is unclear, or re-render the page
    from `annotated.pdf` at 200 dpi.
  - Never guess at illegible words: write `[illegible]` and ask.
- **R4. Triage into `review.md`** in the new version's folder, one row per annotation:

  | # | device page | source location | ink (verbatim) | my reading | kind | disposition |
  |---|---|---|---|---|---|---|

  - **Kinds:** question, correction, confusion, request, disagreement, scratch work, approval, note-to-self.
  - **Dispositions:**
    - **fix in v<N+1>**
    - **answer in notes**
    - **no change**, with the reason
    - **ask the user**

  The annotations are input, not orders. If an annotation rests on a misreading, or a requested
  change would make the document wrong, say so with the reason and its source. Scratch work usually
  needs nothing, though checking the user's arithmetic is welcome. A question often means the text
  was unclear, so answer it **and** fix the text.
- **R5. New version and review notes.**
  - **New version** (only when I own the source):
    - Write `<base>_v<N+1>.tex` next to the source; never overwrite vN.
    - Apply the fixes. The new version states the corrected position cleanly and never refers to
      the annotations or the earlier draft.
    - Compile it.
  - **Review notes:** use `templates/review_notes.tex`. Cut each annotation out of the device page
    with `rmk crop` (boxes are in `pull.json`, pixel coordinates at 100 dpi). Give each one a crop,
    what I read, its kind and my response.
  - **Tablet documents** have no source to edit: the review notes carry the answers, and anything new
    I write goes in the project's folder.
  - **Send:** run S2 to S5 on each PDF; the notes go as `<base>_v<N+1>_REVIEW_NOTES`. Then run
    `rmk mark <doc> reviewed`. Then S6, with one question covering both PDFs.
- **R6. Learn.**
  - Log in `reviewer_habits.md` every annotation that reflects a writing habit: grammar, compressed
    or cryptic phrasing, an undefined term, a number without its base, notation, layout, or a figure
    that could not be read.
  - Turn a cause into a Pattern only when two or more entries share it.
  - Offer to promote a pattern to the home repo's writing rules once it has 3 or more entries from
    2 or more documents.
- **R7. Chat reply.** For a reader who saw none of the tool output, give:
  - how many annotations there were, and how many I fixed, answered, left unchanged and asked about
  - the table of the ones I did not fix and why
  - the questions back to the user
  - what was uploaded, and where

## Projects started from the tablet

`rmk scan` marks a candidate `"new_project": true` when its folder has no recorded setup. Before the
review round, follow `~/.config/rmk/project_setup.md`, then run
`rmk project-done <Folder> --dir ... --kb ...`. Without a `project_setup.md`, review the document
and record the project as set up with no folder.

## Behaviour of the reMarkable cloud (rmapi v0.0.35, sync 1.5)

- **Remote paths:** a document uploaded with `put` sits at `<remote root>/<project>/<pdf stem>`.
- **`mkdir`** on an existing folder prints "entry already exists" and exits 0.
- **`put`** refuses an existing name (it would need `--force`). New versions have new names, so this
  does not arise.
- **`stat`** prints JSON with `ModifiedClient` (UTC).
- **`find <dir>`** lists `[d]` and `[f]` lines with paths that have no leading slash.
- **`geta`:**
  - It fails on a document never opened on the tablet ("PageCount is 0").
  - It first downloads the raw bundle `<name>.zip` (`.content`, `.metadata`, `.pdf`, plus `.rm` ink
    files once annotated).
  - It keeps the original page size and renders the fineliner cleanly.
  - **Ink outside a PDF page is dropped by geta.** `pull` reads each page's `.rm` file with `rmc` and
    finds strokes outside the page. rmc's units are PDF points, and a page of W x H pt sits at
    x in [-W/2, W/2], y in [0, H] (checked against geta on a 4:3 Beamer page, 2026-12-14). Where
    there are any, the page's `ink_png` becomes `inkfull_pNN.png`: the faded page in a grey frame
    on a larger canvas, with every stroke drawn. `pull.json` records `ink_outside_page` (the
    count of strokes outside the page) and `page_offset_px`. `crop` then cuts from that canvas.
  - **Inserted pages come out clipped on the left**, because they are drawn at the document's page
    size. When `rmc` is installed (`rmc` in `config.json`, default `<rmk_home>/rmc_venv/bin/rmc`),
    `pull` redraws inserted pages and notebook pages from the bundle's `.rm` files (page order from
    the `.content` file's `cPages`) as `rm_pNN.png`, which then becomes the page's `ink_png`. Without
    `rmc`, mark clipped words `[clipped]` and give the guessed reading.
- **Notebooks** (documents started on the tablet, `file_type` `notebook` in the registry):
  - `geta` fails on newer notebook bundles ("archive does not contain a unique pagedata file"):
    their `.content` is formatVersion 2, with each page's template inside `cPages`, and there is no
    `.pagedata` file. Seen 2026-12-24.
  - So `pull` skips `geta` for notebooks (and falls back to this route when `geta` fails that way):
    it downloads the raw bundle with `get` and draws every page with `rmc` as `ann-N.png` (100 dpi)
    and `annotated.pdf` (200 dpi). Template lines are not drawn. This needs `rmc`.
  - Each page is drawn over its whole ink extent, not clipped to a page. Notebook pages grow
    downward as the user writes, and ink can sit left of the nominal page (on one notebook, from
    x = -319 pt, against a page edge at -224 pt), so there is no "outside the page".
  - The READY check compares strokes, not pixels: `pull.json` keeps `top_strokes`, hashes of the
    strokes reaching into the top 30% of page 1's nominal height (1872 device pixels x 72/226 pt).
    `ready_ink` is true when one is new since the last pull, or on the first pull when any exist.
