# Calibre library

This folder is a live Calibre library. Calibre owns every file in it except
the agent tooling: `.claude/`, `.agents/` and `AGENTS.md`.

Use the `calibre-library` skill (`.claude/skills/calibre-library/SKILL.md`) for all reading and
changes. Its tool, `calctl`, is the only way to
write here: moving, renaming or editing files, or writing to `metadata.db`, breaks the link between
Calibre's database and the books.

Before every change to the library, show the user exactly what will change, old and new values, and
wait for their yes.

Put scratch files and reports outside this folder. Calibre reports unknown files as library errors.
