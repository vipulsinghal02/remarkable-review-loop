# Setting up a project started from the tablet

A new subfolder `/Claude/<Folder>/` on the reMarkable, holding a document marked READY FOR REVIEW,
starts a project. The watcher's headless session follows this once per folder, before the review
round, with the home repo as its working directory. Adapt to your repo's conventions.

`<slug>` = the folder name in lower case, spaces and punctuation replaced by `_`.
If the project folder already exists, reuse it and only add to it.

1. Create `projects/<slug>/README.md`, written for a later interactive session:
   - where the project came from: the tablet folder, the document, the date, and the local copies
     under `rmk_home/docs/<Folder>/`
   - what the document is, in two or three sentences
   - every request and question in the annotations, transcribed, each with its page and what was
     done this round
   - what needs an interactive session
2. Add a line for the project wherever the repo indexes its work (a README, an index file, CLAUDE.md).
3. Run `rmk project-done <Folder> --dir projects/<slug>`.
4. Start the review notes with one paragraph saying where the project was set up, so the user can open
   a session with "read projects/<slug>/README.md and continue".

Do not commit; the user decides what goes into git.
