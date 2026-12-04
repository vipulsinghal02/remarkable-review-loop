---
name: remarkable-watch
description: Turn on, turn off, or health-check the reMarkable watcher, a cron job that every 30 minutes discovers new documents in the tablet's Claude folder, pulls changed ones, and, when one says READY FOR REVIEW on page 1, runs the review round automatically in a headless Claude session. Use when the user runs /remarkable-watch, or says "watch my remarkable for the next N hours", "keep checking my remarkable", "stop watching the remarkable", "is the remarkable watcher running?", or "restart the watcher".
---

# /remarkable-watch

Arguments: `on` (48 hours, the default), `on <N>h`, `always`, `off`, `status` (also the default with no argument).

```
rmk watch on --hours 48     # window; the watcher switches itself off when it ends
rmk watch on --always       # until turned off
rmk watch off               # removes the cron line
rmk watch status            # health check (--quiet: print only problems, for a session-start hook)
```

## What the watcher does every 30 minutes (`rmk watch run`, from cron)

The first three steps use no Claude tokens.

1. **Stop or skip.**
   - It stops if the mode is off. If a time window has ended, it switches itself off and removes its cron line.
   - It skips this run if the previous run is still going. A lock file ensures two review rounds never overlap.
2. **Discover and pull.**
   - Documents in a subfolder of the remote root that are not yet tracked are registered. For PDFs, it
     keeps a copy of the original so the ink can be isolated later.
   - For every tracked document, it asks the cloud whether the document changed since the last pull,
     and pulls it if so.
3. **Pre-check for READY.** A document becomes a candidate only if the top 30% of page 1 changed since
   the last pull, since that is where READY FOR REVIEW is written. A candidate also must not already
   be marked `not_ready` or `reviewed`, and must have had fewer than 2 review attempts.
4. **Review.** For candidates only, it starts `claude -p` (headless) in the configured home repo with
   the `remarkable` skill. That session:
   - confirms READY FOR REVIEW, or marks the document `not_ready`
   - sets up any new project (`project_setup.md`)
   - runs the review round and sends the results back to the tablet
   - marks the document `reviewed`
   - appends its summary to `watch_reviews.md`
5. **Heartbeat.** It writes `watch_heartbeat.json`, recording the time, the outcome and any errors.

Files are in `rmk_home`:
- `watch.json` (mode)
- `watch.log` (cron output)
- `watch_heartbeat.json`
- `watch_reviews.md` (summaries of the automatic review rounds)
- `watch_claude_last.txt` (the last headless session's output)

## Health check and restart (`status`)

Run `rmk watch status` and act on each `PROBLEM` line:

| Problem | Meaning | Action |
|---|---|---|
| cron line missing while mode is on | the crontab was edited | `rmk watch on` with the same window reinstalls it (idempotent) |
| no run for more than 65 minutes | cron not running, or the machine was off | check `systemctl is-active cron` and the tail of `watch.log`; nothing is lost while off, since the next run pulls whatever changed |
| errors mentioning auth / token / 401 | the reMarkable token expired | only the user can fix this: run `rmapi` and enter a new one-time code |
| the last headless review failed | the review session exited non-zero | read `watch_claude_last.txt`; after 2 failed attempts a pull waits; fix the cause, then run `/remarkable-check` |

After any restart, run `rmk watch status` again and report what it says, in plain words.

When the user turns the watcher on, say when it ends (or that it runs until turned off), and remind them:
- READY FOR REVIEW goes at the top of page 1
- new projects start from a new subfolder of the Claude folder
- a review can start up to 30 minutes after the tablet syncs
- `/remarkable-check` runs a check immediately
