# AI tooling for a Calibre library

Lets an AI agent such as Claude Code manage a [Calibre](https://calibre-ebook.com) library safely:
series, collections, tags, authors, identifiers and virtual libraries. This repository holds only the
tooling. It contains no books and no library data.

`calctl` wraps `calibredb`. It dry-runs every change on a snapshot and shows the exact diff, takes a
backup, writes, verifies the result, and can undo it. It runs on the Python inside Calibre, so there
is nothing else to install. It has been tested on macOS with Calibre 9.21.

## Install

Clone it as the `.claude` folder of a library, then open Claude Code in the library folder:

```sh
git clone git@github.com:konvio/calibre-ai-tools.git "$HOME/Calibre Library/.claude"
"$HOME/Calibre Library/.claude/skills/calibre-library/scripts/calctl" status
```

With Calibre closed, add the column used for collections, once per library:

```sh
"$HOME/Calibre Library/.claude/skills/calibre-library/scripts/calctl" run -- add_custom_column --is-multiple collections Collections text
```

In Calibre's "Check library" window, add `.claude` to the names to ignore.

## Contents

- `CLAUDE.md`: ground rules for any AI session opened in the library
- `skills/calibre-library/SKILL.md`: how the agent works, and the change format
- `skills/calibre-library/server-mode.md`: writing while Calibre is open
- `skills/calibre-library/scripts/calctl`: the tool
- `skills/calibre-library/scripts/selftest.py`: end-to-end test on a throwaway library. Run it after
  upgrading Calibre with `calibre-debug -e selftest.py`

Plans and backups are kept outside the library, in `~/Library/Application Support/calctl`.
