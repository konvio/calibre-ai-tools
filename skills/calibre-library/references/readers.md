# What each reader needs

A book is ready when it has a title, a real author, a cover, at least one topic in `#collections`, and a
series if the owner's rules give it one. Find books that are not ready:

```sh
calctl list --search 'not #collections:true or authors:"=Unknown" or cover:false'
```

Readers only get metadata when Calibre sends a book or syncs. Files copied straight from the library
folder do not carry it. The settings below belong to the user: tell them what to change in Calibre.

## Kobo (USB)

Calibre's Kobo driver writes the series and creates collections from `#collections`.

- **Configure this device**: "Collections columns" is `#collections`, and "Create collections" and "Set
  series information" are ticked.
- **Preferences > Sending books to devices**: "Automatic management" updates books already on the Kobo at
  each connection. With "Manual management", a changed book must be sent again. Calibre locks this
  setting while a device is connected.
- New books get their series only once the Kobo has imported them: eject it, let it finish, and connect it
  again. This needs automatic management. With manual management that second connection writes nothing.
- Automatic management takes the library's books out of collections made by hand on the Kobo, unless
  they are listed in "Ignore collections".
- Do not name a topic `Im_Reading`, `Read`, `Closed`, `Shortlist` or `Archived`. The driver reserves them.

## Kindle with Verso (Wi-Fi)

[Verso](https://github.com/ShaderCompilation/Verso) reads the series and genres from inside the book
file. Its genres are the book's tags, so a plugboard fills the tags of the sent copy from `#collections`.
The tags in the library stay as they are.

- **Preferences > Metadata plugboards**: format `epub`, device `SMART_DEVICE_APP`, source template
  `{#collections}`, destination field `tags`. Calibre keeps this in the library's database.
- Send books with Calibre's wireless device connection, not Verso's upload page.
- After a change, send the book again. Verso replaces the file and keeps the reading position. It
  ignores updates that come without the file.
- Verso hides a genre that only one book on the Kindle has.
