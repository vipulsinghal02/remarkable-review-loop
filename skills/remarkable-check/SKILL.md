---
name: remarkable-check
description: Check the reMarkable right now for new or annotated documents and run the review round in this session, without waiting for the 30-minute watcher. Use when the user runs /remarkable-check or says "check my remarkable", "check the remarkable now", "I just marked it ready".
---

# /remarkable-check

The manual version of what the watcher does, run in this conversation so the user can follow along.

1. Run `rmk scan`. It registers new documents found in subfolders of the tablet's Claude folder,
   pulls every tracked document that changed, and prints the documents whose top of page 1 changed.
2. Also run `rmk status`. If the user names a document that `scan` did not list (READY FOR REVIEW
   written lower down, or already pulled earlier), `rmk pull` it explicitly.
3. For each candidate, follow the `remarkable` skill. Load it, set up a new project first if the
   candidate says `"new_project": true`, then run the review round R2 to R7. This is an interactive
   session, so ask the user when an annotation is ambiguous instead of guessing.
4. If the watcher is in the middle of a headless round, don't start a second round on the same
   document: `rmk watch status` will say "previous run still going". Wait, or tell the user.
5. If nothing is ready, say so in one line, listing each tracked document and when it last changed.
