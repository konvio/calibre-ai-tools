# Calibre settings that matter

These decide whether series and topics reach a reader. They belong to the user: compare what is saved with
the table, then tell them which page to open, what to set, and to click **Apply**. Calibre can overwrite
its settings files while it runs, so leave the files alone.

| Setting | Where in Calibre | Value | Why |
|---|---|---|---|
| Metadata management | Preferences > Sending books to devices | Automatic management | Updates the books already on a Kobo each time it connects. On manual, new books never get their series unless sent twice |
| Collections, Collections columns | Kobo: Configure this device > Collections, covers & uploads | Both ticked, with `#collections` in the field | Makes Kobo collections from the topics |
| Create collections | Same tab | Ticked | Otherwise only collections that already exist are filled |
| Do not treat replacements as new books | Same tab | Ticked | Keeps the reading position when a book is sent again |
| Set series information | Kobo: Configure this device > Metadata, on device & advanced | Ticked | Writes the series |
| Plugboard | Preferences > Metadata plugboards | Format `epub`, device `SMART_DEVICE_APP`, source `{#collections}`, destination `tags` | Readers on the wireless connection, such as Verso, show tags as genres. Only the sent copy changes |
| Replace books with same calibre ID | Wireless device: Configure this device | Ticked | A book sent again replaces the old copy |
| Save template | Configure this device, for each device | Leave as it is once books are on the device | It sets the file path. On a USB reader, a new path means a second copy. With `Calibre/{title}`, books with the same title overwrite each other |
| Names to ignore | Check library window | `.claude,.agents,AGENTS.md` | Otherwise Calibre lists the agent tooling as errors |

- "Configure this device" is in the menu of the Device button while the device is connected. Metadata
  management is the opposite: Calibre locks it until the device is ejected.
- The save template under "Sending books to devices" only applies to devices without one of their own.
- To write while Calibre is open, see [server-mode.md](server-mode.md).

## Check what is saved

This only reads, and works while Calibre is open. Put the library's path in place of `LIBRARY`:

```sh
cd ~/Library/Preferences/calibre
grep -h '"manage_device_metadata"' global.py.json
grep -hE '"(manage_collections|use_collections_columns|collections_columns|create_collections|update_series|override_kobo_replace_existing|save_template)"' device_drivers_KOBOTOUCH.py.json
grep -h '"save_template"' device_drivers_SMART_DEVICE_APP.py.json
sqlite3 "file:LIBRARY/metadata.db?mode=ro" "select key, val from preferences where key in ('plugboards', 'check_library_ignore_names')"
```

- `manage_device_metadata` is `on_connect` for automatic, `manual`, or `on_send`. A value or file that is
  missing means the default: manual management, no collections, no plugboard.
- Print only these keys. The `SMART_DEVICE_APP` file can hold the user's wireless password.
- Plugboards and the names to ignore are stored in the library's database, so they move with the library
  and are in `calctl` backups. All other settings here belong to this Mac and are in neither.
