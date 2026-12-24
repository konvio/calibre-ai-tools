# Writing while Calibre is open

Calibre locks the library while it runs. The only safe way in is its own Content server. The user
sets this up; it is optional.

1. In Calibre: Preferences > Sharing over the net. Turn on "Require username and password", add a user
   on the User accounts tab, and start the server. Tick the option to start it with Calibre if wanted.
2. Restart Calibre if it asks.
3. The user saves the password in a file only they can read, for example `~/.config/calctl-password` with `chmod 600`.
4. Create `~/Library/Application Support/calctl/config.json`:

   ```json
   {"server": "http://127.0.0.1:8080", "username": "NAME", "password_file": "~/.config/calctl-password"}
   ```

5. `calctl status` should say writing is available through the Content server.

Calibre also has "Allow un-authenticated local connections to make changes". It needs no password, but
then any program on the Mac can change the library, and Calibre warns that websites open in Firefox can too.

`calctl` uses the server only if it has this library's own database file open, so another copy of the
library is never changed by mistake. Adding a custom column and `restore` still need Calibre closed.
