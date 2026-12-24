# Calibre library

These rules apply when this repository is the `.claude` folder of a Calibre library. That library is
live, and Calibre owns every file in it except the agent tooling: `.claude/`, `.agents/` and `AGENTS.md`.

Use the `calibre-library` skill (`.claude/skills/calibre-library/SKILL.md`) for all reading and changes.
Its tool, `calctl`, is the only way to write to the library: moving, renaming or editing files, or
writing to `metadata.db`, breaks the link between Calibre's database and the books.

Before every change to the library, show the user exactly what will change, old and new values, and
wait for their yes.

Put scratch files and reports outside the library folder. Calibre reports unknown files as library errors.

When you change the tooling itself, run the checks under "Development" in `README.md`. Others use
this repository as a template, so rules for one library belong in `library.md`, which Git ignores.
