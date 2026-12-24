# AI tooling for a Calibre library

Created for personal use: it lets an AI agent, such as Claude Code or ChatGPT's Codex, look after a
[Calibre](https://calibre-ebook.com) library that is read on a Kobo and on a Kindle running
[Verso](https://github.com/ShaderCompilation/Verso).

**You can use it as a template for any device.** Open your Calibre library folder, start your agent there,
and tell it to follow this template. See [Install](#install).

It has three goals:

1. **Manage the library**: series, collections, tags, authors, covers, identifiers and virtual libraries.
2. **Give each reader the metadata it needs**, so series and topics show up on the device.
3. **Show before changing**: the agent presents the exact changes, old and new values, and waits for
   your yes before anything is written to Calibre's database.

This repository holds only the tooling. It contains no books and no library data, and it is not
affiliated with Calibre, Kobo, Amazon or Verso.

## How it works

`calctl` wraps `calibredb`. It dry-runs every change on a snapshot and shows the exact diff, takes a
backup, writes, verifies the result, and can undo it. Waiting for your yes is a rule in the agent's
instructions. `calctl` itself does not ask, except that it refuses commands that destroy data for good
unless they are run with `--permanent`.

You ask in plain words, such as "put my Manning books in one series". The agent then shows you
something like this, and applies it after your yes:

```
[12] Grokking Algorithms
    series: (empty)  ->  Manning
    series_index: (empty)  ->  1.0

Plan 20260105-101500-manning-series: books to change: 1, calibredb commands: 1. Nothing has been written yet.
```

Backups cover Calibre's database, not the book files, so keep your own backup of the library folder.

## Requirements

- macOS. `calctl` refuses to run elsewhere, because Calibre locks its library differently there.
- Calibre 9.21 or a later version that passes the self-test. `calctl` runs on the Python inside Calibre, so there is nothing else to install.
- Claude Code, or Codex. The Codex setup follows its documentation and is tested against an imitation of
  its sandbox, not yet in Codex itself.

## Install

### Ask your agent

1. Go to your Calibre library, the folder that contains `metadata.db`, and start your agent there. For
   Codex, type `codex` instead of `claude`:

   ```sh
   cd "$HOME/Calibre Library"
   claude
   ```

2. Tell it to follow this template, and name your device:

   > Set up this Calibre library by following the template at
   > https://github.com/konvio/calibre-ai-tools. I read on a [your device].
   > Show me each step before you do it.

3. When it is done, start a new session in the same folder, so that it loads the rules and the skill.

The agent follows the steps below. You can also do them yourself.

### Steps

Clone this repository as the `.claude` folder of your library. If your library is somewhere else, change
the path:

```sh
git clone https://github.com/konvio/calibre-ai-tools.git "$HOME/Calibre Library/.claude"
"$HOME/Calibre Library/.claude/skills/calibre-library/scripts/calctl" status
```

If the library already has a `.claude` folder, copy `skills/calibre-library` into its `skills` folder and
add the rules from `CLAUDE.md` to your own.

With Calibre closed, add the column used for collections, once per library:

```sh
"$HOME/Calibre Library/.claude/skills/calibre-library/scripts/calctl" run -- add_custom_column --is-multiple collections Collections text
```

In Calibre's "Check library" window, add `.claude`, `.agents` and `AGENTS.md` to the names to ignore.

### Your rules and readers

How you use series and topics, and which devices you read on, is up to you. Copy
`skills/calibre-library/assets/library.example.md` to `.claude/library.md` and edit it, or ask the agent
to write it with you. Git ignores that file.

The setup for a Kobo and for a Kindle with Verso is in the
[reader guide](skills/calibre-library/references/readers.md) and the list of
[Calibre settings](skills/calibre-library/references/calibre-settings.md). For any other device, name it
to the agent. It follows the steps under "Another device" in the reader guide: find out where the device
reads series and topics from, try a few books, and save what works in your `library.md`.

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
- `skills/calibre-library/references/readers.md`: how a Kobo and a Kindle with Verso get their metadata, and how
  to add another device
- `skills/calibre-library/references/calibre-settings.md`: the Calibre settings that matter, and how to check them
- `skills/calibre-library/references/server-mode.md`: writing while Calibre is open
- `skills/calibre-library/assets/library.example.md`: a template for your own rules and readers
- `skills/calibre-library/scripts/calctl`: the tool

Plans and backups are kept outside the library, in `~/Library/Application Support/calctl`.

## Development

`calctl` relies on Calibre's internal code, so run the self-test after every change and after upgrading
Calibre. It uses a throwaway library. Quit Calibre first, or it can only test half of the ways to write:

```sh
calibre-debug -e skills/calibre-library/scripts/selftest.py
```

GitHub Actions runs it for every pull request, and weekly against the newest Calibre, along with the
checks in `.github/workflows/test.yml`.

## License

[GPL-3.0](LICENSE), the same license as Calibre, whose code `calctl` uses.
