"""calctl: a safe front end to calibredb, made for AI agents. Run it through ./calctl.

How it stays safe:
  * Reads use a private snapshot of metadata.db, so they work while Calibre is open.
  * `plan` runs the real calibredb commands on a snapshot, so the diff is what Calibre
    will actually do, side effects included. Nothing live is touched.
  * `apply` re-checks the plan against the live library, takes a backup, writes only
    through calibredb, journals each step, then verifies the result.
  * `undo` turns an applied plan into a reverse plan.
"""

import sys

if sys.platform != 'darwin':
    # Elsewhere Calibre locks its library in other ways, and nothing here has been tested with them
    sys.exit('ERROR: calctl supports macOS only.')

import argparse
import contextlib
import fcntl
import functools
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import apsw
from calibre.constants import numeric_version
from calibre.db.cli import module_for_cmd
from calibre.db.cli.main import COMMANDS, option_parser_for, run_cmd
from calibre.db.legacy import LibraryDatabase
from calibre.ebooks.metadata import title_sort
from calibre.ebooks.metadata.book.base import field_from_string
from calibre.utils.config import prefs
from calibre.utils.date import is_date_undefined
from calibre.utils.imghdr import identify
from calibre.utils.localization import canonicalize_lang
from calibre.utils.lock import SingleInstance

KEEP_BACKUPS = 50
WRITABLE = (
    'title', 'title_sort', 'authors', 'author_sort', 'series', 'series_index', 'tags', 'publisher',
    'languages', 'rating', 'comments', 'identifiers', 'pubdate', 'cover',
)
ORDERED = {'authors', 'languages'}  # lists whose order carries meaning
DERIVED = {'folder'}  # Calibre computes these, so they are shown but never compared

READ_ONLY = {'list', 'search', 'show_metadata', 'custom_columns', 'list_categories', 'fts_search', 'export', 'catalog'}
TOOLING = '.claude,.agents,AGENTS.md'  # our own files in the library folder, for check_library to skip
RULES = '.claude/library.md'  # how this library is organised, written by its owner
PLAN_ONLY = {'set_metadata', 'set_custom', 'items', 'virtual_libraries', 'saved_searches'}


class Fail(Exception):
    pass


# ---------------------------------------------------------------- locations


def find_library():
    env = os.environ.get('CALCTL_LIBRARY')
    here = Path(__file__).resolve().parents
    candidates = [Path(env)] if env else ([here[4]] if len(here) > 4 else []) + [Path(prefs['library_path'] or '/')]
    for c in candidates:
        if (c / 'metadata.db').is_file():
            return c.resolve()
    raise Fail(f'No Calibre library found at: {", ".join(map(str, candidates))}')


def state_dir():
    # Kept outside the library: Calibre owns that folder and flags files it does not know
    root = os.environ.get('CALCTL_STATE') or '~/Library/Application Support/calctl'
    d = Path(root).expanduser()
    for sub in ('plans', 'backups', 'covers'):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d


def load_config():
    f = state_dir() / 'config.json'
    return json.loads(f.read_text()) if f.exists() else {}


def write_json(path, data):
    tmp = path.with_suffix('.tmp')
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save_plan(plan):
    write_json(state_dir() / 'plans' / f'{plan["id"]}.json', plan)


def load_plan(pid):
    f = state_dir() / 'plans' / f'{pid}.json'
    if not f.is_file():
        raise Fail(f'No plan named {pid}. See: calctl history')
    return json.loads(f.read_text())


def all_plans():
    return [json.loads(f.read_text()) for f in sorted((state_dir() / 'plans').glob('*.json'))]


def new_id(title):
    slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or 'change'
    base = pid = f'{time.strftime("%Y%m%d-%H%M%S")}-{slug}'
    n = 1
    while (state_dir() / 'plans' / f'{pid}.json').exists():
        n += 1
        pid = f'{base}-{n}'
    return pid


@contextlib.contextmanager
def exclusive():
    with open(state_dir() / 'lock', 'w') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Fail('Another calctl command is changing the library right now. Try again when it finishes.')
        yield


# ---------------------------------------------------------------- snapshots and backups


def copy_db(src, dest):
    """Consistent copy of a live SQLite database, using SQLite's own backup API."""
    s = apsw.Connection(str(src), flags=apsw.SQLITE_OPEN_READONLY)
    d = apsw.Connection(str(dest))
    try:
        s.set_busy_timeout(15000)
        d.set_busy_timeout(15000)
        with d.backup('main', s, 'main') as b:
            while not b.done:
                b.step(-1)
    finally:
        s.close()
        d.close()


def check_db(path):
    c = apsw.Connection(str(path), flags=apsw.SQLITE_OPEN_READONLY)
    try:
        res = c.execute('PRAGMA quick_check').fetchone()[0]
    finally:
        c.close()
    if res != 'ok':
        raise Fail(f'{path} is damaged ({res}). Nothing was changed.')


def make_backup(lib, reason):
    root = state_dir() / 'backups'
    dest = root / f'{time.strftime("%Y%m%d-%H%M%S")}-{reason}'
    n = 1
    while dest.exists():
        n += 1
        dest = root / f'{time.strftime("%Y%m%d-%H%M%S")}-{reason}-{n}'
    dest.mkdir()
    copy_db(lib / 'metadata.db', dest / 'metadata.db')
    check_db(dest / 'metadata.db')
    notes = lib / '.calnotes' / 'notes.db'
    if notes.exists():
        copy_db(notes, dest / 'notes.db')
    (dest / 'library.txt').write_text(str(lib))
    for old in sorted(p for p in root.iterdir() if (p / 'metadata.db').exists())[:-KEEP_BACKUPS]:
        shutil.rmtree(old)
    return dest


@functools.cache
def _cover_name(path, mtime, size):
    data = Path(path).read_bytes()
    fmt, w, h = identify(data)
    return f'{w}x{h}-{hashlib.sha256(data).hexdigest()[:16]}' if fmt else None


def cover_name(path):
    """Identifies a cover by size and content, like 1400x1768-0f3a... None if it is not an image."""
    st = os.stat(path)
    return _cover_name(str(path), st.st_mtime_ns, st.st_size)


def keep_cover(path):
    """Copy a cover into the state folder, so plans and undo do not depend on the original file."""
    dest = state_dir() / 'covers' / f'{cover_name(path)}.jpg'
    if not dest.exists():
        shutil.copyfile(path, dest)
    return dest


class Snapshot:
    """A private copy of the database, opened with Calibre's own code."""

    is_remote = False

    def __init__(self, dbfile, lib=None):
        self.lib = Path(lib or Path(dbfile).parent)
        self.tmp = tempfile.mkdtemp(prefix='calctl-')
        copy_db(dbfile, os.path.join(self.tmp, 'metadata.db'))
        self.library_path = self.tmp
        self.db = LibraryDatabase(self.tmp, is_second_db=True)
        self.api = self.db.new_api
        self.fm = self.api.field_metadata
        self.folders = {b: self.api.field_for('path', b) for b in self.api.all_book_ids()}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # The three methods below are what calibredb's command modules expect of a context
    def path(self, p):
        return p

    def run(self, name, *args):
        return module_for_cmd(name).implementation(self.api, None, *args)

    def cli(self, argv):
        """Run a calibredb command on this snapshot, through calibredb's own code."""
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                opts, args = option_parser_for(argv[0], argv[1:])().parse_args(['calibredb', *argv[1:]])
                rc = run_cmd(argv[0], opts, args[1:], self)
        except SystemExit as e:
            rc = e.code
        if rc:
            raise Fail(f'calibredb {argv[0]} refused: {rc if isinstance(rc, str) else out.getvalue().strip()}')

    # ---- reading

    def custom_fields(self):
        return [k for k in self.fm.custom_field_keys(include_composites=False) if not self.is_index(k)]

    def is_index(self, field):
        return field.endswith('_index') and self.fm.get(field[:-6], {}).get('datatype') == 'series'

    def meta(self, field):
        m = self.fm.get({'title_sort': 'sort'}.get(field, field))
        if m is None or not (field in WRITABLE or field.startswith('#')):
            cols = ', '.join(sorted((*WRITABLE, *self.custom_fields())))
            raise Fail(f'Unknown or read-only field: {field}. Writable fields: {cols}')
        return m

    def value(self, field, bid):
        v = self.api.field_for({'title_sort': 'sort', 'folder': 'path'}.get(field, field), bid)
        m = self.fm.get(field) or {}
        dt = m.get('datatype')
        if dt == 'rating':
            return v / 2 if v else None
        if dt == 'datetime':
            return None if v is None or is_date_undefined(v) else v.isoformat()
        if field == 'identifiers':
            return dict(sorted((v or {}).items()))
        if m.get('is_multiple'):
            keep = field in ORDERED or (m.get('display') or {}).get('is_names')
            return list(v or ()) if keep else sorted(v or (), key=lambda x: (x.lower(), x))
        return None if v == '' else v

    def book(self, bid):
        s = {f: self.value(f, bid) for f in WRITABLE if f != 'cover'}
        s['cover'] = self.cover(bid)
        for f in self.custom_fields():
            s[f] = self.value(f, bid)
            if self.fm[f]['datatype'] == 'series':
                s[f + '_index'] = self.value(f + '_index', bid) if s[f] else None
        if not s['series']:
            s['series_index'] = None
        s['folder'] = self.value('folder', bid)
        s['formats'] = self.formats(bid)
        return s

    def cover(self, bid):
        # The snapshot only has covers set on it. All others are still in the library.
        for folder in (Path(self.tmp, self.api.field_for('path', bid)), self.lib / self.folders.get(bid, '')):
            if (folder / 'cover.jpg').is_file():
                return cover_name(folder / 'cover.jpg')

    def state(self):
        return {
            'books': {b: self.book(b) for b in sorted(self.api.all_book_ids())},
            'virtual_library': dict(self.api.pref('virtual_libraries') or {}),
            'saved_search': dict(self.api.pref('saved_searches') or {}),
            'column': {f: self.fm[f]['datatype'] for f in self.fm.custom_field_keys() if not self.is_index(f)},
        }

    def formats(self, bid):
        return sorted(self.api.formats(bid, verify_formats=False))  # a snapshot has no book files to verify

    def files(self, bid):
        folder = self.api.field_for('path', bid)
        names = self.api.fields['formats']
        return [f'{folder}/{names.format_fname(bid, fmt)}.{fmt.lower()}' for fmt in self.formats(bid)]

    def search(self, expr):
        try:
            return sorted(self.api.search(expr))
        except Exception as e:
            raise Fail(f'Bad search expression {expr!r}: {e}')


# ---------------------------------------------------------------- diffs


def diff_states(a, b):
    out = []
    for bid in sorted({*a['books'], *b['books']}):
        x, y = a['books'].get(bid), b['books'].get(bid)
        if x is None or y is None:
            out.append({'kind': 'book_added' if x is None else 'book_removed', 'name': bid, 'field': '', 'title': (x or y)['title'], 'before': None, 'after': None})
            continue
        for f in dict.fromkeys((*x, *y)):
            if (f not in x or f not in y) and x.get(f, y.get(f)) in (None, [], {}):
                continue  # a column was added or removed, and this book has nothing in it
            if x.get(f) != y.get(f):
                out.append({'kind': 'book', 'name': bid, 'field': f, 'title': x['title'], 'before': x.get(f), 'after': y.get(f)})
    for kind in ('virtual_library', 'saved_search', 'column'):
        for name in sorted({*a[kind], *b[kind]}):
            if a[kind].get(name) != b[kind].get(name):
                out.append({'kind': kind, 'name': name, 'field': '', 'title': name, 'before': a[kind].get(name), 'after': b[kind].get(name)})
    return out


def key(e):
    return e['kind'], e['name'], e['field']


def lookup(state, k):
    kind, name, field = k
    return state['books'].get(name, {}).get(field) if kind == 'book' else state.get(kind, {}).get(name)


def short(v):
    if v is None or v == [] or v == {}:
        return '(empty)'
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = ' '.join(s.split())
    return s if len(s) <= 140 else s[:137] + '...'


def describe(e):
    a, b, f = e['before'], e['after'], e['field']
    if isinstance(a, list) and isinstance(b, list) and f not in ORDERED:
        return f'{f}: ' + '  '.join([f'+{x}' for x in b if x not in a] + [f'-{x}' for x in a if x not in b])
    if isinstance(a, dict) and isinstance(b, dict):
        gone = [f'-{k}:{v}' for k, v in a.items() if b.get(k) != v]
        return f'{f}: ' + '  '.join(gone + [f'+{k}:{v}' for k, v in b.items() if a.get(k) != v])
    return f'{f}: {short(a)}  ->  {short(b)}'


def print_diff(diff):
    last = None
    for e in diff:
        if e['kind'] == 'book':
            if e['name'] != last:
                print(f'[{e["name"]}] {e["title"]}')
            last = e['name']
            print(f'    {describe(e)}')
        elif e['kind'].startswith('book_'):
            print(f'{e["kind"].replace("_", " ")}: [{e["name"]}] {e["title"]}')
        else:
            print(f'{e["kind"].replace("_", " ")} "{e["name"]}": {short(e["before"])}  ->  {short(e["after"])}')


# ---------------------------------------------------------------- turning requested changes into commands


class Compiler:
    """Turns a list of changes into calibredb commands, running each on the snapshot as it goes."""

    def __init__(self, snap):
        self.snap = snap
        self.commands = []
        self.requested = set()  # diff keys the caller asked for; anything else is a side effect

    def emit(self, *argv):
        self.snap.cli(list(argv))
        self.commands.append(list(argv))

    def compile(self, changes):
        if not isinstance(changes, list) or not changes:
            raise Fail('"changes" must be a non-empty list')
        for n, c in enumerate(changes, 1):
            try:
                self.one(c)
            except Fail as e:
                raise Fail(f'Change {n}: {e}')

    def one(self, c):
        if not isinstance(c, dict):
            raise Fail('each change must be an object')
        kinds = {
            'books': {'books', 'set', 'add', 'remove'},
            'rename': {'rename', 'from', 'to'},
            'delete': {'delete', 'items'},
            'virtual_library': {'virtual_library', 'search'},
            'saved_search': {'saved_search', 'search'},
        }
        kind = next((k for k in kinds if k in c), None)
        if kind is None:
            raise Fail(f'needs one of these keys: {", ".join(kinds)}')
        if extra := set(c) - kinds[kind]:
            raise Fail(f'unexpected keys for a "{kind}" change: {", ".join(sorted(extra))}')
        getattr(self, 'do_' + kind)(c)

    # ---- books

    def do_books(self, c):
        which = c['books']
        ids = self.snap.search(which) if isinstance(which, str) else which if isinstance(which, list) else [which]
        if not ids:
            raise Fail(f'no books match {which!r}')
        known = self.snap.api.all_book_ids()
        if bad := [i for i in ids if type(i) is not int or i not in known]:
            raise Fail(f'no such book ids: {bad}')
        ops = {k: c.get(k) or {} for k in ('set', 'add', 'remove')}
        if not any(ops.values()):
            raise Fail('give at least one of "set", "add", "remove"')
        names = [f for o in ops.values() for f in o]
        if len(names) != len(set(names)):
            raise Fail('the same field appears in more than one of "set", "add", "remove"')
        for bid in ids:
            values = dict(ops['set'])
            for op in ('add', 'remove'):
                for field, items in ops[op].items():
                    values[field] = self.merged(bid, field, items, op)
            self.set_fields(bid, values)

    def merged(self, bid, field, items, op):
        if not self.snap.meta(field)['is_multiple']:
            raise Fail(f'{field} holds a single value: use "set", not "{op}"')
        cur = self.snap.value(field, bid)
        if field == 'identifiers':
            if op == 'add':
                if not isinstance(items, dict):
                    raise Fail('identifiers to add must be an object, like {"isbn": "978..."}')
                return {**cur, **items}
            return {k: v for k, v in cur.items() if k not in items}
        if not isinstance(items, list):
            raise Fail(f'{field} needs a list of values')
        low = {str(x).lower() for x in items}
        if op == 'add':
            have = {x.lower() for x in cur}
            return cur + [x for x in items if str(x).lower() not in have]
        return [x for x in cur if x.lower() not in low]

    def set_fields(self, bid, values):
        snap, cur = self.snap, self.snap.book(bid)
        values = dict(values)
        for f in list(values):
            snap.meta(f)
        # calibredb keeps the old sort value when the title or authors change, so always send a new one
        if 'title' in values and 'title_sort' not in values:
            values['title_sort'] = title_sort(str(values['title']), lang=next(iter(cur['languages']), None))
        if 'authors' in values and 'author_sort' not in values and isinstance(values['authors'], list):
            values['author_sort'] = snap.api.author_sort_from_authors(values['authors'])
        for f in [f for f in values if snap.meta(f)['datatype'] == 'series']:
            idx = f + '_index'
            if not values[f]:
                values.pop(idx, None)
            elif values.get(idx) is None:
                same = cur[f] == values[f]
                values[idx] = cur[idx] if same else float(snap.api.get_next_series_num_for(values[f], field=f))
        for f in [f for f in values if snap.is_index(f)]:
            if not (values.get(f[:-6]) or cur[f[:-6]]):
                raise Fail(f'book {bid} has no {f[:-6]}, so {f} would be ignored. Set {f[:-6]} too.')

        fields, cleared, want = [], [], {}
        for f, v in values.items():
            raw = self.raw(f, v)
            if f == 'cover':  # Calibre may convert or shrink it, so only the dry run knows the result
                if cover_name(raw) != cur['cover']:
                    fields += ['-f', f'cover:{raw}']
                    self.requested.add(('book', bid, 'cover'))
                continue
            want[f] = self.canonical(f, raw)
            if f.startswith('#') and raw == '':
                cleared.append(f)
            else:
                fields += ['-f', f'{f}:{raw}']
        if all(cur[f] == w for f, w in want.items()) and ('book', bid, 'cover') not in self.requested:
            return  # already in place
        if fields:
            self.emit('set_metadata', *fields, '--', str(bid))
        for f in cleared:
            self.emit('set_custom', '--', f[1:], str(bid), '')
        got = snap.book(bid)
        for f, w in want.items():
            if got[f] != w:
                raise Fail(f'book {bid}: asked for {f} = {short(w)}, but Calibre would store {short(got[f])}. It cannot represent that value.')
        self.requested |= {('book', bid, f) for f in want}
        self.requested |= {('book', bid, f + '_index') for f in want if f + '_index' in got}

    def raw(self, field, v):
        """The text form calibredb expects for a value. '' clears the field."""
        m = self.snap.meta(field)
        dt = m['datatype']
        if field == 'cover' and v:
            p = Path(str(v)).expanduser()
            if not p.is_file() or not cover_name(p):
                raise Fail(f'cover must be the path of an image file, not {v!r}')
            return str(keep_cover(p))
        if v is None or v == [] or v == {} or v == '':
            if field in ('cover', 'title', 'authors', 'title_sort', 'author_sort') or self.snap.is_index(field):
                raise Fail(f'{field} cannot be emptied')
            return '0' if field == 'rating' else ''
        if field == 'identifiers':
            if not isinstance(v, dict):
                raise Fail('identifiers must be an object, like {"isbn": "978..."}')
            for k, x in v.items():
                if ',' in f'{k}{x}' or ':' in k or not str(x).strip():
                    raise Fail(f'identifier {k}:{x} contains a character Calibre uses as a separator, or is empty')
            return ','.join(f'{k}:{x}' for k, x in v.items())
        if m['is_multiple']:
            if not isinstance(v, list):
                raise Fail(f'{field} needs a list of values')
            sep = m['is_multiple']['ui_to_list']
            for x in v:
                if not isinstance(x, str) or not x.strip() or sep in x:
                    raise Fail(f'{x!r} is not a valid {field} value (it must be text without "{sep}")')
            return sep.join(x.strip() for x in v)
        if isinstance(v, (list, dict)):
            raise Fail(f'{field} holds a single value')
        if dt == 'bool':
            if not isinstance(v, bool):
                raise Fail(f'{field} must be true or false')
            return 'true' if v else 'false'
        if dt == 'rating':
            if not isinstance(v, (int, float)) or not 0 <= v <= 5 or v * 2 != int(v * 2):
                raise Fail(f'{field} must be 0 to 5 stars')
        return str(v).strip()

    def canonical(self, field, raw):
        """What snapshot.value() should return once `raw` is stored."""
        m = self.snap.meta(field)
        dt = m['datatype']
        if field == 'identifiers' or m['is_multiple']:
            if not raw:
                return {} if field == 'identifiers' else []
            if field == 'identifiers':
                return dict(sorted((k.lower(), x) for k, _, x in (p.partition(':') for p in raw.split(','))))
            vals = list(dict.fromkeys(x.strip() for x in raw.split(m['is_multiple']['ui_to_list'])))
            if field == 'languages':
                vals = [canonicalize_lang(x) or x for x in vals]
            keep = field in ORDERED or (m.get('display') or {}).get('is_names')
            return vals if keep else sorted(vals, key=lambda x: (x.lower(), x))
        if raw == '':
            return None
        if dt in ('int', 'float', 'rating', 'datetime', 'bool'):
            try:
                v = field_from_string(field, raw, m)
            except Exception as e:
                raise Fail(f'bad value for {field}: {raw!r} ({e})')
            if dt == 'datetime':
                from calibre.utils.date import as_local_time, utc_tz

                return as_local_time(v).astimezone(utc_tz).isoformat()
            return (v / 2 or None) if dt == 'rating' else v
        return raw

    # ---- whole-library changes

    def holders(self, field, item):
        ans = []
        for bid in self.snap.api.all_book_ids():
            v = self.snap.value(field, bid)
            if item.lower() in [x.lower() for x in (v if isinstance(v, list) else [v] if v else [])]:
                ans.append(bid)
        return ans

    def expect(self, field, bids):
        self.requested |= {('book', b, f) for b in bids for f in (field, field + '_index', *(['author_sort'] if field == 'authors' else []))}

    def do_rename(self, c):
        field, old, new = c['rename'], c.get('from'), c.get('to')
        m = self.snap.meta(field)
        if not old or not new:
            raise Fail('a rename needs "from" and "to"')
        sep = m['is_multiple'].get('ui_to_list') if m['is_multiple'] else None
        names = new if isinstance(new, list) else [new]
        if len(names) > 1 and not sep:
            raise Fail(f'{field} holds a single value, so "to" must be one name')
        if sep and any(sep in x for x in names):
            raise Fail(f'"to" contains "{sep}". To split into several values, give "to" as a list.')
        self.expect(field, self.holders(field, old))
        self.emit('items', '--', 'rename', field, old, (sep or '').join(names))

    def do_delete(self, c):
        field, items = c['delete'], c.get('items')
        self.snap.meta(field)
        if not isinstance(items, list) or not items:
            raise Fail('a delete needs "items": [...]')
        for i in items:
            self.expect(field, self.holders(field, i))
        self.emit('items', '--', 'remove', field, *items)

    def named_search(self, c, kind, cmd, add_opts):
        name, expr = c[kind], c.get('search')
        cur = dict(self.snap.state()[kind])
        self.requested.add((kind, name, ''))
        if expr:
            self.snap.search(expr)
            self.emit(cmd, *add_opts, '--', 'add', name, expr)
        elif name in cur:
            self.emit(cmd, '--', 'remove', name)
        else:
            raise Fail(f'there is no {kind.replace("_", " ")} named {name!r}')

    def do_virtual_library(self, c):
        self.named_search(c, 'virtual_library', 'virtual_libraries', ['--replace'])

    def do_saved_search(self, c):
        self.named_search(c, 'saved_search', 'saved_searches', [])


def make_plan(lib, title, changes, undo_of=None):
    with Snapshot(lib / 'metadata.db') as snap:
        before = snap.state()
        comp = Compiler(snap)
        comp.compile(changes)
        diff = diff_states(before, snap.state())
    side = [e for e in diff if key(e) not in comp.requested and e['field'] not in DERIVED]
    plan = {
        'id': new_id(title), 'title': title, 'kind': 'plan', 'status': 'planned', 'library': str(lib),
        'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'undo_of': undo_of, 'changes': changes,
        'commands': comp.commands, 'progress': 0, 'diff': diff, 'side_effects': side, 'backup': None, 'error': None,
    }
    if diff:
        save_plan(plan)
    return plan


def print_plan(plan):
    diff = plan['diff']
    if not diff:
        print('Nothing to do: the library already looks like this. No plan was saved.')
        return
    print_diff(diff)
    books = len({e['name'] for e in diff if e['kind'] == 'book'})
    print(f'\nPlan {plan["id"]}: books to change: {books}, calibredb commands: {len(plan["commands"])}. Nothing has been written yet.')
    if plan['side_effects']:
        print('\nWARNING: Calibre would also make these changes, which were not asked for:')
        print_diff(plan['side_effects'])
        print('If the user accepts them, apply with --accept-side-effects.')
    print(f'Apply with: calctl apply {plan["id"]}')


# ---------------------------------------------------------------- talking to the live library


def calibredb():
    return shutil.which('calibredb') or '/Applications/calibre.app/Contents/MacOS/calibredb'


def live(conn, argv, capture=True):
    r = subprocess.run([calibredb(), argv[0], *conn, *argv[1:]], capture_output=capture, text=True, stdin=subprocess.DEVNULL)
    if r.returncode and capture:
        raise Fail((r.stderr.strip() or r.stdout.strip() or f'exit code {r.returncode}').splitlines()[-1])
    return r


def pids(*args):
    r = subprocess.run(['/usr/sbin/lsof', '-nP', '-t', *args], capture_output=True, text=True)
    return set(r.stdout.split())


def find_server(lib):
    """Arguments for reaching Calibre's Content server, but only if it serves this very library."""
    cfg = load_config()
    url = (os.environ.get('CALCTL_SERVER') or cfg.get('server') or 'http://127.0.0.1:8080').rstrip('/')
    port = urlparse(url).port or 8080
    listening = pids(f'-iTCP:{port}', '-sTCP:LISTEN')
    if not listening:
        return None, 'its Content server is off'
    auth = []
    if cfg.get('username') and cfg.get('password_file'):
        auth = ['--username', cfg['username'], '--password', f'<f:{Path(cfg["password_file"]).expanduser()}>']
    try:
        ids = live([], ['list', '--with-library', f'{url}/#-', *auth]).stdout.split('\n')
        with Snapshot(lib / 'metadata.db') as snap:
            mine = {(b, snap.api.field_for('uuid', b)) for b in snap.api.all_book_ids()}
        for lid in filter(None, (i.strip() for i in ids)):
            conn = ['--with-library', f'{url}/#{lid}', *auth]
            books = json.loads(live(conn, ['list', '-f', 'uuid', '--for-machine']).stdout or '[]')
            # Two copies of a library look alike, so also check that this server has our file open
            if {(b['id'], b['uuid']) for b in books} == mine and listening & pids('--', str(lib / 'metadata.db')):
                return conn, None
    except (Fail, ValueError) as e:
        return None, f'its Content server did not answer: {e}'
    return None, f'the server at {url} is serving a different library'


def lock_is_visible():
    """Whether we use the same lock file as the Calibre app.

    Calibre picks the first folder it can write to. In an agent's sandbox that is a different folder,
    so Calibre looks closed, to calibredb as well, even while it is running.
    """
    try:
        from calibre.utils.lock import singleinstance_path
    except ImportError:
        return True  # this platform does not use a lock file

    def allowed(d):  # by file permissions alone, which a sandbox does not change
        try:
            st = os.stat(d)
        except OSError:
            return False
        shift = 6 if st.st_uid == os.geteuid() else 3 if st.st_gid in os.getgroups() else 0
        return st.st_mode >> shift & 7 == 7

    usual = next((d for d in ('/Library/Caches', '/var/lock', os.path.expanduser('~')) if allowed(d)), None)
    try:
        return usual is None or os.path.dirname(singleinstance_path('db')) == usual
    except OSError:
        return False


SANDBOXED = "this command runs in the agent's sandbox, which hides whether Calibre is open"


def connect(lib):
    """(mode, calibredb arguments, reason). Mode is direct, server, blocked or sandboxed."""
    if not lock_is_visible():
        return 'sandboxed', None, SANDBOXED
    with SingleInstance('db') as free:
        if free:
            return 'direct', ['--library-path', str(lib)], None
    conn, why = find_server(lib)
    return ('server', conn, None) if conn else ('blocked', None, f'Calibre is open and {why}')


def need_connection(lib):
    mode, conn, why = connect(lib)
    if mode == 'sandboxed':
        raise Fail(f'Nothing was changed: {why}. Run the same command again outside the sandbox, with the user\'s approval.')
    if mode == 'blocked':
        raise Fail(f'{why}, so changes cannot be written safely. Ask the user to quit Calibre (Cmd+Q), then run this again. Nothing was changed.')
    return mode, conn


def compatible(plan, before, after, resuming):
    """Check a plan still means the same thing for the library as it is now."""
    planned = {key(e): e for e in plan['diff'] if e['field'] not in DERIVED}
    problems = []
    for k, e in planned.items():
        now, then = lookup(before, k), lookup(after, k)
        if then != e['after'] or (now not in (e['before'], e['after']) and not resuming):
            problems.append(f'[{k[1]}] {k[2]}: planned {short(e["before"])} -> {short(e["after"])}, but it is now {short(now)}')
    for e in diff_states(before, after):
        if key(e) not in planned and e['field'] not in DERIVED:
            problems.append(f'[{e["name"]}] {e["field"]}: would now also change {short(e["before"])} -> {short(e["after"])}')
    if problems:
        raise Fail('The library changed since this plan was made. Nothing was written. Make a new plan.\n  ' + '\n  '.join(problems[:20]))


def cmd_apply(lib, a):
    with exclusive():
        plan = load_plan(a.plan)
        if plan['kind'] != 'plan' or plan['status'] in ('applied', 'undone'):
            raise Fail(f'{plan["id"]} is already {plan["status"]}')
        if plan['library'] != str(lib):
            raise Fail(f'This plan was made for another library: {plan["library"]}')
        if plan['side_effects'] and not a.accept_side_effects:
            raise Fail('This plan has side effects that were not asked for. Show them to the user, then use --accept-side-effects.')
        mode, conn = need_connection(lib)
        resuming = plan['status'] != 'planned'
        todo, first = plan['commands'][plan['progress']:], None
        skip = 0
        with Snapshot(lib / 'metadata.db') as snap:
            before = snap.state()
            for i, argv in enumerate(todo):
                try:
                    snap.cli(argv)
                except Fail:
                    if not (resuming and i == 0):
                        raise Fail('The library changed since this plan was made. Nothing was written. Make a new plan.')
                    skip = 1  # the interrupted command had in fact finished; the check below confirms it
                    continue
                first = first or snap.state()
            expected = snap.state()
        compatible(plan, before, expected, resuming)

        plan.update(backup=str(make_backup(lib, 'before-apply')), status='applying', error=None)
        plan['progress'] += skip
        for e in plan['diff']:
            if e['field'] == 'cover' and before['books'][e['name']]['cover'] == e['before'] and e['before']:
                keep_cover(lib / before['books'][e['name']]['folder'] / 'cover.jpg')
        save_plan(plan)
        try:
            for i, argv in enumerate(todo[skip:]):
                live(conn, argv)
                plan['progress'] += 1
                save_plan(plan)
                if i == 0:  # catch a wrong or misbehaving target before going any further
                    with Snapshot(lib / 'metadata.db') as snap:
                        now = snap.state()
                    if any(lookup(now, key(e)) != e['after'] for e in diff_states(before, first) if e['field'] not in DERIVED):
                        raise Fail('the first change did not show up in the library as expected')
            with Snapshot(lib / 'metadata.db') as snap:
                now = snap.state()
                touched = {e['name'] for e in plan['diff'] if e['kind'] == 'book'}
                missing = [f for b in touched if b in now['books'] for f in snap.files(b) if not (lib / f).exists()]
            wrong = [e for e in plan['diff'] if e['field'] not in DERIVED and lookup(now, key(e)) != e['after']]
            if wrong:
                raise Fail('these changes did not stick: ' + '; '.join(f'[{e["name"]}] {e["field"]}' for e in wrong[:10]))
            if missing:
                raise Fail(f'book files are missing on disk: {missing[:5]}')
        except (Fail, OSError) as e:
            plan.update(status='failed', error=str(e))
            save_plan(plan)
            raise Fail(
                f'Stopped after {plan["progress"]} of {len(plan["commands"])} commands: {e}\n'
                f'Continue with: calctl apply {plan["id"]}\nOr go back with: calctl undo {plan["id"]}'
            )
        plan.update(status='applied', finished=time.strftime('%Y-%m-%d %H:%M:%S'))
        save_plan(plan)
        if plan['undo_of']:
            old = load_plan(plan['undo_of'])
            old['status'] = 'undone'
            save_plan(old)
        print(f'Applied and verified: {plan["title"]} ({len(plan["commands"])} commands, {mode} mode).')
        others = [e for e in diff_states(expected, now) if e['field'] not in DERIVED]
        if others:
            print('Changed by something else in the meantime (for example, you in Calibre):')
            print_diff(others)
        print(f'Undo with: calctl undo {plan["id"]}')


# ---------------------------------------------------------------- other commands


def read_changes(src):
    try:
        data = json.loads(sys.stdin.read() if src == '-' else Path(src).read_text())
    except (OSError, ValueError) as e:
        raise Fail(f'Cannot read changes: {e}')
    if not isinstance(data, dict) or 'changes' not in data:
        raise Fail('Expected {"title": "...", "changes": [...]}')
    return data.get('title') or 'change', data['changes']


def cmd_plan(lib, a):
    print_plan(make_plan(lib, *read_changes(a.file)))


def cmd_undo(lib, a):
    plan = load_plan(a.plan)
    if plan['kind'] != 'plan' or plan['status'] not in ('applied', 'failed', 'applying'):
        raise Fail(f'{plan["id"]} cannot be undone automatically (it is {plan["kind"]}, {plan["status"]})')
    with Snapshot(lib / 'metadata.db') as snap:
        now = snap.state()
    sets, changes, skipped = {}, [], []
    for e in plan['diff']:
        k, cur = key(e), lookup(now, key(e))
        if e['field'] in DERIVED or cur == e['before']:
            continue
        if cur != e['after']:
            skipped.append(e)
        elif e['field'] == 'cover':
            if e['before']:
                sets.setdefault(k[1], {})['cover'] = str(state_dir() / 'covers' / f'{e["before"]}.jpg')
            else:
                print(f'[{k[1]}] {e["title"]}: had no cover before. Calibre cannot remove one, so the new cover stays.\n')
        elif e['kind'] == 'book':
            if not (e['field'].endswith('_index') and e['before'] is None):
                sets.setdefault(k[1], {})[k[2]] = e['before']
        else:
            changes.append({e['kind']: e['name'], 'search': e['before']})
    for bid, s in sets.items():
        for f, sort in (('title', 'title_sort'), ('authors', 'author_sort')):
            if f in s:
                s.setdefault(sort, now['books'][bid][sort])
        changes.append({'books': bid, 'set': s})
    if skipped:
        print('Left alone, because these were changed again since:')
        print_diff(skipped)
        print()
    if not changes:
        raise Fail('Nothing to undo.')
    print_plan(make_plan(lib, f'Undo {plan["title"]}', changes, undo_of=plan['id']))


def cmd_list(lib, a):
    with Snapshot(lib / 'metadata.db') as snap:
        ids = snap.search(a.search) if a.search else sorted(snap.api.all_book_ids())
        rows = [{'id': b, **snap.book(b)} for b in ids[: a.limit]]
    fields = a.fields.split(',') if a.fields else ['title', 'authors', 'series', 'series_index', 'tags']
    if rows and (bad := [f for f in fields if f not in rows[0]]):
        raise Fail(f'Unknown fields: {", ".join(bad)}. Available: {", ".join(rows[0])}')
    if a.json:
        print(json.dumps([{'id': r['id'], **{f: r[f] for f in fields}} for r in rows], ensure_ascii=False, indent=1))
        return
    print('\t'.join(['id', *fields]))
    for r in rows:
        cells = (', '.join(v) if isinstance(v, list) else '' if v is None or v == {} else short(v) for v in (r[f] for f in fields))
        print('\t'.join([str(r['id']), *cells]))
    print(f'({len(rows)} of {len(ids)} matching books)')


def cmd_show(lib, a):
    with Snapshot(lib / 'metadata.db') as snap:
        known = snap.api.all_book_ids()
        if bad := [i for i in a.ids if i not in known]:
            raise Fail(f'No such book ids: {bad}')
        print(json.dumps([{'id': b, **snap.book(b), 'files': snap.files(b)} for b in a.ids], ensure_ascii=False, indent=1))


def cmd_items(lib, a):
    with Snapshot(lib / 'metadata.db') as snap:
        snap.meta(a.field)
        counts = {}
        for b in snap.api.all_book_ids():
            v = snap.value(a.field, b)
            for x in v if isinstance(v, (list, dict)) else [v] if v is not None else [None]:
                counts[x] = counts.get(x, 0) + 1
    for x, n in sorted(counts.items(), key=lambda t: (-t[1], str(t[0]).lower())):
        print(f'{n}\t{"(none)" if x is None else x}')


def cmd_status(lib, a):
    mode, _, why = connect(lib)
    print(f'Library:  {lib}')
    print(f'Calibre:  {".".join(map(str, numeric_version))}')
    print('Reading:  available')
    print('Writing:  ' + {
        'direct': 'available (Calibre is closed)',
        'server': 'available (through the Content server of the running Calibre)',
        'blocked': f'not available. {why}. Quit Calibre to write.',
        'sandboxed': f'not from here: {why}. Run outside the sandbox to write.',
    }[mode])
    with Snapshot(lib / 'metadata.db') as snap:
        s = snap.state()
    print(f'Contents: {len(s["books"])} books, {len({b["series"] for b in s["books"].values()} - {None})} series, '
          f'{len({t for b in s["books"].values() for t in b["tags"]})} tags')
    for kind, label in (('column', 'Custom columns'), ('virtual_library', 'Virtual libraries'), ('saved_search', 'Saved searches')):
        print(f'{label}: ' + (', '.join(f'{k} ({v})' for k, v in s[kind].items()) or 'none'))
    backups = [p for p in (state_dir() / 'backups').iterdir() if p.is_dir()]
    print(f'Backups:  {len(backups)} in {state_dir() / "backups"}')
    rules = lib / RULES
    print(f'Rules:    {rules if rules.is_file() else f"none yet ({rules})"}')
    for p in all_plans():
        if p['status'] in ('applying', 'failed'):
            print(f'UNFINISHED: {p["id"]} stopped at {p["progress"]}/{len(p["commands"])}. Continue with apply, or undo it.')


def cmd_history(lib, a):
    for p in all_plans()[-a.limit:]:
        print(f'{p["id"]}\t{p["status"]}\t{p["title"]}')


def cmd_backup(lib, a):
    print(make_backup(lib, 'manual'))


def cmd_restore(lib, a):
    root = state_dir() / 'backups'
    src = root / a.backup
    if not (src / 'metadata.db').is_file():
        names = '\n  '.join(sorted(p.name for p in root.iterdir())) or '(none)'
        raise Fail(f'Give the name of a backup. Available:\n  {names}')
    if (src / 'library.txt').read_text() != str(lib):
        raise Fail(f'That backup belongs to another library: {(src / "library.txt").read_text()}')
    check_db(src / 'metadata.db')
    with Snapshot(lib / 'metadata.db') as x, Snapshot(src / 'metadata.db', lib) as y:
        print_diff(diff_states(x.state(), y.state()))
        missing = [f for b in y.api.all_book_ids() for f in y.files(b) if not (lib / f).exists()]
    if missing:
        print(f'\nWARNING: {len(missing)} book files are not where this backup expects them, for example {missing[0]}')
    if not a.yes:
        print('\nThis is what restoring would change. Run again with --yes to do it. Prefer "undo" for a single change.')
        return
    if not lock_is_visible():
        need_connection(lib)
    with exclusive(), SingleInstance('db') as free:  # holding Calibre's own lock keeps it from starting meanwhile
        if not free:
            raise Fail('Quit Calibre first. Nothing was changed.')
        print(f'Current state saved as {make_backup(lib, "before-restore").name}')
        copy_db(src / 'metadata.db', lib / 'metadata.db')
        if (src / 'notes.db').exists():
            copy_db(src / 'notes.db', lib / '.calnotes' / 'notes.db')
        check_db(lib / 'metadata.db')
    print('Restored.')


def replaces_file(lib, opts, args):
    """Whether add_format would write over a file. Calibre keeps no copy of the old one."""
    if getattr(opts, 'as_extra_data_file', False):
        return True
    if len(args) < 2 or not args[0].isdigit():
        return False  # calibredb will refuse this
    with Snapshot(lib / 'metadata.db') as snap:
        book = int(args[0])
        return book in snap.api.all_book_ids() and Path(args[1]).suffix[1:].upper() in snap.formats(book)


def cmd_run(lib, a):
    argv = a.argv[1:] if a.argv[:1] == ['--'] else a.argv
    if not argv or argv[0] not in COMMANDS:
        raise Fail(f'Give a calibredb command: {", ".join(COMMANDS)}')
    name = argv[0]
    # Calibre's own parser, because it also accepts shortened options such as --perm
    opts, args = option_parser_for(name, argv[1:])().parse_args(['calibredb', *argv[1:]])
    if opts.library_path:
        raise Fail('The library is chosen automatically, so leave out --with-library.')
    if name == 'check_library' and not opts.ignore_names:
        argv += ['-n', TOOLING]
    if name in PLAN_ONLY:
        raise Fail(f'Use "calctl plan" instead of {name}: it shows a diff, verifies the result and can be undone.')
    destructive = (
        name in ('remove_custom_column', 'restore_database')
        or (name == 'remove' and opts.permanent)
        or (name == 'trash' and {'delete', 'empty'} & set(args))
        or (name == 'add' and opts.automerge == 'overwrite')
        or (name == 'add_format' and opts.replace and replaces_file(lib, opts, args[1:]))
    )
    if destructive and not a.permanent:
        raise Fail(f'"{" ".join(argv)}" destroys data for good. Get a clear yes from the user, then add --permanent before "--".')
    with exclusive():
        _, conn = need_connection(lib)
        if name in READ_ONLY:
            sys.exit(live(conn, argv, capture=False).returncode)
        backup = make_backup(lib, f'before-{name}')
        with Snapshot(lib / 'metadata.db') as snap:
            before = snap.state()
        sys.stdout.flush()
        rc = live(conn, argv, capture=False).returncode
        with Snapshot(lib / 'metadata.db') as snap:
            diff = diff_states(before, snap.state())
        title = ' '.join(argv)
        save_plan({
            'id': new_id(title), 'title': title, 'kind': 'run', 'status': 'failed (exit code)' if rc else 'done', 'library': str(lib),
            'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'commands': [argv], 'progress': 1, 'diff': diff, 'backup': str(backup),
        })
        print('\nChanges in the library:' if diff else '\nNo changes in the library database. Book files are not compared.')
        print_diff(diff)
        sys.exit(rc)


def main():
    p = argparse.ArgumentParser(prog='calctl', description='Safe access to the Calibre library for AI agents.')
    sub = p.add_subparsers(dest='cmd', required=True)

    def add(name, fn, help):
        s = sub.add_parser(name, help=help, description=help)
        s.set_defaults(fn=fn)
        return s

    add('status', cmd_status, 'library, connection mode, unfinished work')
    s = add('list', cmd_list, 'list books')
    s.add_argument('--search', help='Calibre search expression')
    s.add_argument('--fields', help='comma separated')
    s.add_argument('--limit', type=int)
    s.add_argument('--json', action='store_true')
    add('show', cmd_show, 'everything about some books, as JSON').add_argument('ids', type=int, nargs='+')
    add('items', cmd_items, 'values of a field with book counts').add_argument('field')
    add('plan', cmd_plan, 'dry-run a JSON change file and show the diff').add_argument('file', help='path, or - for stdin')
    s = add('apply', cmd_apply, 'write a plan to the library, or continue an interrupted one')
    s.add_argument('plan')
    s.add_argument('--accept-side-effects', action='store_true')
    add('undo', cmd_undo, 'make a plan that reverses an applied one').add_argument('plan')
    add('history', cmd_history, 'past plans and runs').add_argument('--limit', type=int, default=20)
    add('backup', cmd_backup, 'back up the database now')
    s = add('restore', cmd_restore, 'put a whole database backup back (last resort)')
    s.add_argument('backup', nargs='?', default='', help='leave out to list the backups')
    s.add_argument('--yes', action='store_true')
    s = add('run', cmd_run, 'run another calibredb command, with a backup and a diff')
    s.add_argument('--permanent', action='store_true', help='allow commands that destroy data for good')
    s.add_argument('argv', nargs=argparse.REMAINDER)
    a = p.parse_args()
    try:
        a.fn(find_library(), a)
    except Fail as e:
        sys.stdout.flush()
        print(f'ERROR: {e}', file=sys.stderr)
        sys.exit(1)
    except OSError as e:
        sys.stdout.flush()
        print(f'ERROR: {e}. In a sandbox, run the same command again outside it, with the user\'s approval.', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
