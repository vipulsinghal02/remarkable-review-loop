---
name: rmsesh
description: Live reMarkable reading session. While the user reads documents on the tablet, it is checked every minute for new pen strokes on the documents in scope. Each finished slide or section (the user moved on to another, or drew a small filled square at its bottom right) is answered on a local live dashboard (http://127.0.0.1:8765, this laptop only, newest first, with LaTeX and images). No READY FOR REVIEW is needed. The session ends after 60 idle minutes (configurable). Dashboards are kept as HTML files and can be resumed, listed, and given documents to add or remove. Use for "/rmsesh", "/rmsesh <name>", "/rmsesh -l", "/rmsesh -a <file> ...", "/rmsesh -rm <file> ...", "/rmsesh -n [name] <file> ...", "/rmsesh -s", and for "start a reading session", "resume my reading session", "answer my notes as I read".
---

# /rmsesh: live reading sessions on the reMarkable

```
R="<python> <this skill>/scripts/rmsesh.py"     # python: "python" in ~/.config/rmk/config.json
```

## Arguments

| Typed | Meaning | Run |
|---|---|---|
| `/rmsesh` | resume the last dashboard with its documents | `$R start`, then the loop |
| `/rmsesh <name>` | resume that dashboard | `$R start --name <name>`, then the loop |
| `/rmsesh -n [name] <doc> ...` | new dashboard (a name is optional; documents are needed) | `$R start --new [--name <name>] <doc> ...`, then the loop |
| `/rmsesh -l` | list dashboards: documents, counts, one-line description | `$R list`; show it as a short table |
| `/rmsesh -a <doc> ... [-d <name>]` | add documents to the scope (default: the active or last dashboard) | `$R scope add <doc> ... [--name <name>]` |
| `/rmsesh -rm <doc> ... [-d <name>]` | remove documents from the scope | `$R scope rm <doc> ... [--name <name>]` |
| `/rmsesh -s` | stop the session | `$R stop`, then the ending (below) |
| `--max-hours H` | end the session after H hours even with steady ink (default 4; `/rmsesh` resumes) | pass to `start` |
| `--idle M`, `--quiet M` | idle minutes before the session ends (default 60, or `idle_min` under `"rmsesh"` in config.json); minutes before a quiet unit is answered (default 5) | pass to `start` |

- `<doc>` is a file name as the user calls it, such as `my_deck_v3`. A registry
  key, a remote path, or any unique part of one also works (`rmk status` lists them).
- Existing ink on a document new to a dashboard is ignored. Add `--include-existing` to `start`
  only if the user asks for that ink to be answered too.
- `-a` and `-rm` change only the scope; they never start a session. A running session follows the
  new scope from its next check. A removed document keeps its state, so re-adding it continues where
  it was.

**Safeties** (settable under `"rmsesh"` in `~/.config/rmk/config.json`):

| Limit | Default | When it is hit |
|---|---|---|
| documents per dashboard (`max_docs`) | 5, never more than 10 | `start`/`-a` refuse; tell the user to remove one with `-rm` |
| where documents may be | only single documents under the remote root (`/Claude/`) | refused: no folders, no wildcards, nothing outside it; the user can move a document into `/Claude/` on the tablet |
| size (`max_pages`, `max_mb`) | 200 pages, 100 MB | `NEEDS_APPROVAL`: ask the user, giving the page count and size. **Only after their explicit yes** run `$R approve <doc>`, then repeat the command. Approval is remembered per document (`~/.config/rmk/rmsesh_approved.json`). Never approve on your own. |
| how often each document is checked | the document last written on: every minute; the others: every `slow_check_s` (300 s); all every minute until the first ink | automatic; a switch to another document is seen within 5 min, then it becomes the one checked every minute |
| session length (`max_hours`) | 4 h | the session ends (`SESSION_ENDED`); answer the events, then tell the user `/rmsesh` resumes |

**Resuming.** Use bare `/rmsesh` after a laptop restart, a closed chat, or a session that ended.
- If the last session is still within its idle window, it reopens. Otherwise a new session starts
  on the same dashboard.
- Ink written in between counts as new.
- If a checker is already running (`start` prints "already running"), don't launch a second one.
- Sleep needs nothing: the background checker pauses with the laptop and carries on when it wakes.

## Units and when they are answered

- **A unit is:**
  - one slide: a cell of a 4-up copy (`remarkable/scripts/nup4.py`), or a landscape page
  - one section of a portrait document, from the PDF bookmarks
  - otherwise one page; pages inserted on the tablet are one page each
- **Grouping:** nearby strokes are grouped first, and each group goes to the unit holding most of
  it.
- **A unit is answered only when it is finished:**
  - a roughly filled small square (∎, about 2–4 mm) near its bottom right (for a section: on the
    right of the page). A ∎ closes **everything written on that tablet page** since the last answer,
    as one entry, so a note that runs over several slides is answered once (`where` then names them
    all, e.g. "page 5, top left + top right (PDF pages 9, 10)")
  - fresh ink on a different unit (if several units got fresh ink in one check, all but the last in
    reading order are finished)
  - `--quiet` minutes with no fresh ink on it
  - the session ending

## The loop

1. **Start.**
   - Run `start` as the table says.
   - `open <dashboard url>`.
   - Tell the user in two lines: the url, and "move to another slide or draw ∎ when done with one".
2. **Wait.** Run `$R wait` with `run_in_background: true`.
   - Never poll it; you are re-invoked when it exits.
   - Exit 4 (`ALREADY_WAITING`) means another checker is running: do nothing.
3. **On EVENT lines.** For each event:
   - **Read the crops.** Read `crops[0]` and any others; `page_pngs` give context. New ink is in its
     own colours, older ink pale grey. `where` names the slide or section.
   - **Read the source.** Read the source `.tex` for that slide or section (`source_tex` in the rmk
     registry, `~/.local/share/rmk/registry.json`).
   - **Write the answer** to a Markdown file in the scratchpad, following the user's reply rules
     (main point first, then details; define terms; every ratio states its base):
     - **`--said`:** a faithful transcription of everything written, ` · ` between notes. Write
       `[illegible]` rather than guessing.
     - **`--title`:** a one-line answer.
     - **body:**
       - Answer each question.
       - Check each restatement or correction, saying plainly where it is wrong.
       - Use `$...$` and `$$...$$` for maths, and `![](absolute path)` for any figure you make.
       - Keep it short: the user reads it between pages.
   - **Post it:** `$R add --eid <eid> --said ... --title ... --body <file>`.
   - **Revise if needed:** `$R add --replace <id> ...` revises an entry, for example when a later unit
     continues an earlier thought.
   - **Relaunch** `$R wait` in the background, unless the output said `SESSION_ENDED`.
4. **Don't edit documents during a session.**
   - Record each edit the document needs (unclear text, an undefined term, an error the user found)
     as soon as you answer the unit that revealed it:
     `$R change --eid <eid> "<edit 1>" "<edit 2>" ...`. The dashboard shows the running list
     at the top. `$R change` alone lists it; `--done c1 c2` ticks edits off once made.
   - Log writing-habit annotations in `~/.config/rmk/reviewer_habits.md`, as step R6 of the
     `remarkable` skill does.
5. **Ending** (exit 2, `SESSION_ENDED`, or `-s`):
   - Run `$R describe "<one line: what this dashboard covered>"`, so `-l` stays useful.
   - Tell the user in chat:
     - entries answered
     - the dashboard url and its file `~/.local/share/rmk/dashboards/<name>/index.html`
     - the open edits from `$R change`, and an offer to make the next version with them (then
       `--done` the ones made)

## Files

- `~/.local/share/rmk/dashboards/<name>/`: `index.html` (self-contained; opens from disk, equations
  included, offline), `entries.json`, `changes.json` (edits to make afterwards), `status.json`, `meta.json` (scope, per-document stroke state,
  sessions, description), `img/`, `pending/`, `done/`.
- `dashboards/_assets/tex-svg.js`: local MathJax. If it is missing, download it from
  `https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-svg-full.js`.
- `~/.local/share/rmk/read_session.json`: the active session (dashboard, scope, last ink, checker
  pid).
- The page is served by `python -m http.server` on 127.0.0.1 only (port `read_session_port` in
  config.json, default 8765). It polls `entries.json` and `status.json` every 3 s.

## Notes

- **Stroke comparison:** pen strokes are compared by a hash of their points, per page id. Pages
  inserted or reordered on the tablet keep their ids.
- **The halmos test:**
  - It draws the strokes at least 1.4 pt wide (a fineliner is about 0.67 pt), then needs ≥45% of
    the blob's box and ≥55% of its middle half covered.
  - It catches rough fills 7–12 pt across.
  - It ignores outline squares, letters, words, and scribbled-out words.
- **"Tablet last synced"** on the dashboard is the cloud copy's timestamp. If the user says ink is
  missing and that time is old, the tablet isn't syncing (Wi-Fi, sign-in), not the checker. `wait`
  downloads the document on every check for 10 min after the timestamp changes, and for 10 min after
  any download that brought new ink: the tablet uploads in stages, and later ink files can arrive
  without a new timestamp. Every document is also re-downloaded at least every `refetch_s` (300 s), since ink files
  can arrive long after the timestamp with no change to it.
- **Rate limits:** one `stat` per document per minute. If the cloud rate-limits (429), `wait` waits
  longer between checks, up to 10 minutes.
- **Don't screenshot the dashboard with Chrome** from Claude Code on macOS: Chrome's updater makes
  macOS ask the user to grant the editor "App Management".
