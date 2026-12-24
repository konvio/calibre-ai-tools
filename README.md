# AI tooling for a Calibre library

Lets an AI agent, such as Claude Code or ChatGPT's Codex, look after a
[Calibre](https://calibre-ebook.com) library. It has three goals:

1. **Manage the library**: series, collections, tags, authors, covers, identifiers and virtual libraries.
2. **Give each reader the metadata it needs**, so series and topics show up on a Kobo and on a Kindle
   running [Verso](https://github.com/ShaderCompilation/Verso).
3. **Show before changing**: the agent presents the exact changes, old and new values, and waits for
   your yes before anything is written to Calibre's database.

This repository holds only the tooling. It contains no books and no library data.

## How it works

`calctl` wraps `calibredb`. It dry-runs every change on a snapshot and shows the exact diff, takes a
backup, writes, verifies the result, and can undo it. Waiting for your yes is a rule in the agent's
instructions. `calctl` itself does not ask. It runs on the Python inside Calibre, so there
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

In Calibre's "Check library" window, add `.claude`, `.agents` and `AGENTS.md` to the names to ignore.

### Codex

Codex reads `AGENTS.md` and `.agents/skills`. Link them to the same files Claude uses, so there is only
one copy to maintain:

```sh
cd "$HOME/Calibre Library"
ln -s .claude/CLAUDE.md AGENTS.md
mkdir -p .agents/skills
ln -s ../../.claude/skills/calibre-library .agents/skills/calibre-library
```

Start Codex in the library folder. It runs commands in a sandbox, where nothing can tell whether
Calibre is open, so `calctl` only reads there. Approve its request to run `calctl` outside the sandbox
when you want a change saved. ChatGPT in the browser cannot run commands on your computer, so it
cannot use this.

## Contents

- `CLAUDE.md`: ground rules for any AI session opened in the library, for Codex too
- `skills/calibre-library/SKILL.md`: how the agent works, and the change format
- `skills/calibre-library/readers.md`: what the Kobo and the Kindle need, and their Calibre settings
- `skills/calibre-library/server-mode.md`: writing while Calibre is open
- `skills/calibre-library/scripts/calctl`: the tool
- `skills/calibre-library/scripts/selftest.py`: end-to-end test on a throwaway library. Run it after
  upgrading Calibre with `calibre-debug -e selftest.py`

Plans and backups are kept outside the library, in `~/Library/Application Support/calctl`.
