# Calibre library

This folder is a live Calibre library. Calibre owns every file in it except `.claude/`.

Use the `calibre-library` skill for all reading and changes. Its tool, `calctl`, is the only way to
write here: moving, renaming or editing files, or writing to `metadata.db`, breaks the link between
Calibre's database and the books.

Put scratch files and reports outside this folder. Calibre reports unknown files as library errors.
