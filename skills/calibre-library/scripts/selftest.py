"""End-to-end test of calctl on a throwaway library. Run it after upgrading Calibre:

    calibre-debug -e selftest.py

It never touches the real library. With Calibre closed it tests both ways of writing (direct and
through a Content server). With Calibre open it can only test the server way. The parts do not
depend on each other: each has its own library and server, and server parts run at the same time.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix='calctl-selftest-')).resolve()
os.environ['CALIBRE_CONFIG_DIRECTORY'] = str(ROOT / 'config')  # must be set before Calibre is used
CALCTL = Path(__file__).resolve().with_name('calctl')
TEMPLATE = ROOT / 'template' / 'Test Library'
WORKERS = 4


def build_library(path):
    from calibre.db.legacy import LibraryDatabase
    from calibre.ebooks.metadata.book.base import Metadata
    from calibre.utils.img import create_canvas, image_to_data

    path.mkdir(parents=True)
    db = LibraryDatabase(str(path), is_second_db=True)
    api = db.new_api
    api.create_custom_column('collections', 'Collections', 'text', True)
    api.create_custom_column('pages', 'Pages', 'int', False)
    api.create_custom_column('state', 'State', 'enumeration', False, display={'enum_values': ['new', 'done']})
    epub = ROOT / 'x.epub'
    epub.write_bytes(b'PK\x05\x06' + b'\0' * 18)
    (ROOT / 'new.epub').write_bytes(b'another file')
    (ROOT / 'new.txt').write_text('text')
    with zipfile.ZipFile(ROOT / 'archive.zip', 'w') as z:  # Calibre unpacks this and adds the EPUB
        z.write(ROOT / 'new.epub', 'inside.epub')
    for n in range(1, 13):
        mi = Metadata(f'Book {n}', ['Ann Author' if n % 2 else 'Bob Writer'])
        mi.tags = ['General', 'Old'] if n < 9 else []
        mi.set_identifiers({'isbn': '9781101904046', 'bookfusion': str(n)})
        mi.languages = ['eng']
        bid = api.create_book_entry(mi)
        api.add_format(bid, 'EPUB', str(epub), run_hooks=False)
    # Not possible through calibredb, but possible in the GUI: one author with "and" in the name
    api.set_field('authors', {12: ['Smith and Sons']})
    for name, size in (('old', (60, 90)), ('new', (120, 180))):
        (ROOT / f'{name}.jpg').write_bytes(image_to_data(create_canvas(*size, '#336699'), fmt='JPEG'))
    api.set_cover({8: (ROOT / 'old.jpg').read_bytes()})
    db.close()


class Env:
    """One part of the test, with its own library, state folder and (in server mode) server."""

    def __init__(self, mode, part):
        base = ROOT / f'{mode}-{part}'
        self.mode, self.port, self.server = mode, free_port(), None
        self.lib, self.state = base / 'Test Library', base / 'state'
        self.lines, self.failed = [], 0
        shutil.copytree(TEMPLATE, self.lib)
        # Servers sharing a config folder would fight over its user database, so each part gets its own
        self.env = {**os.environ, 'CALIBRE_CONFIG_DIRECTORY': str(base / 'config'), 'CALCTL_LIBRARY': str(self.lib), 'CALCTL_STATE': str(self.state), 'CALCTL_SERVER': f'http://127.0.0.1:{self.port}'}
        if mode == 'server':
            self.server = start_server(self.lib, self.port, self.env)

    def check(self, name, ok, detail=''):
        self.lines.append(('  ok    ' if ok else '  FAIL  ') + name + ('' if ok else f'\n        {str(detail).strip()[:1500]}'))
        self.failed += not ok

    def run(self, *args, stdin=None):
        r = subprocess.run([str(CALCTL), *map(str, args)], input=stdin, capture_output=True, text=True, env=self.env)
        r.out = r.stdout + r.stderr
        return r

    def plan(self, *changes, title='test'):
        r = self.run('plan', '-', stdin=json.dumps({'title': title, 'changes': list(changes)}))
        r.id = next((x.split()[-1] for x in r.stdout.splitlines() if x.startswith('Apply with')), None)
        return r

    def books(self):
        r = self.run('list', '--json', '--fields', ','.join(FIELDS))
        return {b['id']: b for b in json.loads(r.stdout)}

    def record(self, pid):
        return json.loads((self.state / 'plans' / f'{pid}.json').read_text())


FIELDS = (
    'title title_sort authors author_sort series series_index tags publisher languages rating comments '
    'identifiers pubdate cover folder formats #collections #pages #state'
).split()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def start_server(lib, port, env):
    # main() holds Calibre's lock, or Calibre itself does, and a server normally refuses to start then.
    # This one only ever sees a throwaway library, so running beside Calibre is harmless.
    env = {**env, 'CALIBRE_NO_SI_DANGER_DANGER': '1'}
    logfile = lib.parent / 'server.log'
    exe = shutil.which('calibre-server') or '/Applications/calibre.app/Contents/MacOS/calibre-server'
    with open(logfile, 'a') as log:
        p = subprocess.Popen(
            [exe, '--listen-on', '127.0.0.1', '--port', str(port), '--enable-local-write', '--disable-use-bonjour', str(lib)],
            env=env, stdout=log, stderr=log,
        )
    for _ in range(150):
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{port}/ajax/library-info', timeout=1).read()
            return p
        except OSError:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError(f'The test server did not start: {logfile.read_text()}')


def stop(p):
    if p:
        p.terminate()
        p.wait()


def part_changes(e):
    """A broad change: planned, applied, verified and undone."""
    r = e.run('status')
    e.check('status points to the rules file', 'Rules:    none yet' in r.out and '.claude/library.md' in r.out, r.out)
    e.check('status sees the library and can write', 'Writing:  available' in r.out and ('Content server' in r.out) == (e.mode == 'server'), r.out)
    original = e.books()

    p = e.plan(
        {'books': [1, 2], 'set': {'series': 'Saga'}},
        {'books': 3, 'set': {'series': 'Saga', 'series_index': 2.5}},
        {'books': 4, 'set': {'title': 'The Zebra: A "Quoted" Tale', 'authors': ['Zoë Ångström', 'Taleb, Nassim']}},
        {'books': 5, 'set': {'rating': 4.5, 'publisher': "O'Reilly", 'languages': ['fr'], 'pubdate': '2020-05-17', 'comments': '<p>Line one\nline: two & 50%</p>'}},
        {'books': 6, 'add': {'identifiers': {'doi': '10.1/x'}, 'tags': ['Go'], '#collections': ['AI', 'To read']}, 'remove': {}},
        {'books': 7, 'remove': {'tags': ['general'], 'identifiers': ['isbn']}, 'set': {'#pages': 321, '#state': 'done'}},
        {'rename': 'tags', 'from': 'Old', 'to': ['New', 'Shiny']},
        {'books': 'title:"=Book 9"', 'add': {'#collections': ['AI']}},
        {'books': 8, 'set': {'cover': str(ROOT / 'new.jpg'), 'title': 'Covered'}},
        {'virtual_library': 'AI shelf', 'search': '#collections:"=AI"'},
        {'saved_search': 'untagged', 'search': 'tags:false'},
    )
    e.check('plan succeeds without side effects', p.returncode == 0 and p.id and 'WARNING' not in p.out, p.out)
    e.check('planning writes nothing', e.books() == original)
    r = e.run('apply', p.id)
    e.check('apply succeeds', r.returncode == 0 and 'verified' in r.out, r.out)
    b = e.books()
    e.check('series numbers are assigned in order', [(b[i]['series'], b[i]['series_index']) for i in (1, 2, 3)] == [('Saga', 1), ('Saga', 2), ('Saga', 2.5)], [b[i] for i in (1, 2, 3)])
    e.check('title and author sorts follow', b[4]['title_sort'] == 'Zebra: A "Quoted" Tale, The' and b[4]['author_sort'].startswith('Ångström, Zoë'), b[4])
    moved = json.loads(e.run('show', 4).stdout)[0]['files'][0]
    e.check('renamed book file is on disk', (e.lib / moved).is_file() and 'Zebra' in moved, moved)
    e.check('adding an identifier keeps the others', b[6]['identifiers'] == {'bookfusion': '6', 'doi': '10.1/x', 'isbn': '9781101904046'}, b[6])
    e.check('custom columns are set', b[6]['#collections'] == ['AI', 'To read'] and b[7]['#pages'] == 321 and b[7]['#state'] == 'done', b[7])
    e.check('tag split into two', b[1]['tags'] == ['General', 'New', 'Shiny'], b[1])
    e.check('comments and stars survive', b[5]['comments'] == '<p>Line one\nline: two & 50%</p>' and b[5]['rating'] == 4.5 and b[5]['languages'] == ['fra'], b[5])
    cover = e.lib / b[8]['folder'] / 'cover.jpg'
    e.check('new cover is on disk', b[8]['cover'].startswith('120x180-') and cover.read_bytes() == (ROOT / 'new.jpg').read_bytes(), b[8])
    e.check('applying twice is refused', e.run('apply', p.id).returncode == 1)
    r = e.run('undo', p.id)
    uid = next((x.split()[-1] for x in r.stdout.splitlines() if x.startswith('Apply with')), None)
    e.check('undo makes a clean plan', uid and 'WARNING' not in r.out, r.out)
    r = e.run('apply', uid)
    after = e.books()
    e.check('undo restores everything exactly', r.returncode == 0 and after == original, r.out + str([(k, f, original[k][f], after[k][f]) for k in original for f in FIELDS if original[k][f] != after[k][f]]))
    cover = e.lib / after[8]['folder'] / 'cover.jpg'
    e.check('undo brings the old cover back', cover.read_bytes() == (ROOT / 'old.jpg').read_bytes())
    r = e.run('status')
    e.check('undo removes the searches too', 'Virtual libraries: none' in r.out and 'Saved searches: none' in r.out, r.out)


def part_refusals(e):
    """Requests that must be refused, or loudly flagged."""
    original = e.books()
    bad = {
        'comma in a tag': {'books': 1, 'add': {'tags': ['a, b']}},
        'unknown field': {'books': 1, 'set': {'colour': 'red'}},
        'unknown book': {'books': 999, 'set': {'series': 'x'}},
        'search with no match': {'books': 'title:nothinghere', 'set': {'series': 'x'}},
        'series_index without a series': {'books': 1, 'set': {'series_index': 3}},
        'author Calibre would split': {'books': 1, 'set': {'authors': ['Simon and Garfunkel']}},
        'bad enum value': {'books': 1, 'set': {'#state': 'maybe'}},
        'text where a list belongs': {'books': 1, 'set': {'tags': 'Go'}},
        'renaming something absent': {'rename': 'tags', 'from': 'Nope', 'to': 'x'},
        'cover that is not an image': {'books': 1, 'set': {'cover': __file__}},
        'cover that does not exist': {'books': 1, 'set': {'cover': '/nope.jpg'}},
        'misspelled key': {'books': 1, 'set': {'series': 'x'}, 'serch': 'y'},
    }
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(e.plan, bad.values()))
    for name, r in zip(bad, results):
        e.check(f'refused: {name}', r.returncode == 1 and 'ERROR' in r.stderr and 'Traceback' not in r.stderr, r.out)
    p = e.plan({'books': 12, 'add': {'tags': ['Go']}})
    e.check('side effect is flagged', 'WARNING' in p.out and 'Smith' in p.out, p.out)
    e.check('side effect blocks apply', e.run('apply', p.id).returncode == 1 and e.books() == original)
    e.check('no-op plan says so', 'Nothing to do' in e.plan({'books': 1, 'add': {'tags': ['General']}}).out)


def part_interruptions(e):
    """Plans that went stale, and applies that were killed."""
    p1, p2 = e.plan({'books': 1, 'add': {'tags': ['One']}}), e.plan({'books': 1, 'add': {'tags': ['Two']}})
    e.run('apply', p1.id)
    r = e.run('apply', p2.id)
    e.check('stale plan is refused, nothing lost', r.returncode == 1 and 'changed since' in r.out and 'One' in e.books()[1]['tags'], r.out)

    p = e.plan(*[{'books': n, 'set': {'series': 'Long', 'title': f'Renamed {n}'}} for n in range(1, 11)])
    proc = subprocess.Popen([str(CALCTL), 'apply', p.id], env=e.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(600):
        if e.record(p.id)['progress'] >= 3:
            break
        time.sleep(0.02)
    proc.send_signal(signal.SIGKILL)
    proc.wait()
    time.sleep(3)  # the calibredb it had started may still be finishing
    done = sum(x['series'] == 'Long' for x in e.books().values())
    e.check('kill left it half done', 3 <= done < 10 and 'UNFINISHED' in e.run('status').out, done)
    r = e.run('apply', p.id)
    b = e.books()
    e.check('continuing finishes the job', r.returncode == 0 and [b[n]['series_index'] for n in range(1, 11)] == list(range(1, 11)) and b[10]['title'] == 'Renamed 10', r.out)


def part_commands(e):
    """Other calibredb commands, and restoring a whole backup."""
    r = e.run('run', '--', 'remove', '11')
    e.check('remove goes through and is reported', r.returncode == 0 and 'book removed: [11]' in r.out and 11 not in e.books(), r.out)
    r = e.run('run', '--', 'trash', 'restore', '11')
    e.check('removed book comes back from the trash', 11 in e.books() and (e.lib / json.loads(e.run('show', 11).stdout)[0]['files'][0]).is_file(), r.out)
    for argv in (['trash', 'empty'], ['remove', '--permanent', '11'], ['remove', '--perm', '11'], ['remove', '11', '--library-p', '/x'], ['remove_custom_column', '-f', 'pages'], ['set_metadata', '1', '-f', 'title:x'], ['add', '-m', 'overwrite', str(ROOT / 'new.epub')], ['add_format', '3', str(ROOT / 'new.epub')], ['add_format', '3', str(ROOT / 'archive.zip')]):
        r = e.run('run', '--', *argv)
        e.check(f'refused without approval: {" ".join(argv)}', r.returncode == 1 and 'ERROR' in r.stderr, r.out)
    if e.mode == 'direct':  # Calibre does not offer this check through its server
        (e.lib / 'AGENTS.md').write_text('rules')
        (e.lib / 'stray').mkdir()
        r = e.run('run', '--', 'check_library')
        e.check('check_library reports stray files, but not the agent tooling', r.returncode == 0 and 'stray' in r.out and 'AGENTS.md' not in r.out, r.out)
        (e.lib / 'AGENTS.md').unlink()
        (e.lib / 'stray').rmdir()
    book = e.lib / json.loads(e.run('show', 3).stdout)[0]['files'][0]
    e.check('those refusals changed nothing', 11 in e.books() and book.read_bytes() == (ROOT / 'x.epub').read_bytes())
    r = e.run('run', '--', 'add_format', '3', str(ROOT / 'new.txt'))
    e.check('adding a new format needs no approval', r.returncode == 0 and e.books()[3]['formats'] == ['EPUB', 'TXT'], r.out)
    extra = ['add_format', '--as-extra-data-file', '3', str(ROOT / 'new.txt')]
    e.check('an extra file is added once, not replaced', [e.run('run', '--', *extra).returncode for _ in range(2)] == [0, 1])
    r = e.run('run', '--permanent', '--', 'add_format', '3', str(ROOT / 'archive.zip'))
    e.check('replacing through an archive works once approved', r.returncode == 0 and book.read_bytes() == (ROOT / 'new.epub').read_bytes(), r.out)
    book.write_bytes(b'yet another')
    r = e.run('run', '--permanent', '--', 'add_format', '3', str(ROOT / 'new.epub'))
    e.check('replacing a file works once approved', r.returncode == 0 and book.read_bytes() == (ROOT / 'new.epub').read_bytes(), r.out)

    name = Path(e.run('backup').stdout.strip()).name
    saved = e.books()
    e.run('apply', e.plan({'books': 1, 'set': {'publisher': 'Oops'}}).id)
    e.check('restore previews first', 'Run again with --yes' in e.run('restore', name).out and e.books()[1]['publisher'] == 'Oops')
    r = e.run('restore', name, '--yes')
    if e.mode == 'server':
        e.check('restore is refused while Calibre runs', r.returncode == 1 and 'Quit Calibre' in r.out, r.out)
    else:
        e.check('restore works', r.returncode == 0 and e.books() == saved, r.out)
        r = e.run('run', '--', 'add_custom_column', 'extra', 'Extra', 'text')
        e.check('a new empty column is reported in one line', 'column "#extra"' in r.out and '[1]' not in r.out, r.out)
        r = e.run('run', '--permanent', '--', 'remove_custom_column', '-f', 'collections')
        e.check('removing an empty column is reported in one line', 'column "#collections"' in r.out and '[1]' not in r.out, r.out)

    # A server that serves a look-alike copy of the library must not be written to
    if e.mode == 'server':
        stop(e.server)
        copy = e.lib.parent / 'copy' / 'Test Library'
        shutil.copytree(e.lib, copy)
        e.server = start_server(copy, e.port, e.env)
        r = e.run('status')
        e.check('a server with a copy of the library is not trusted', 'not available' in r.out and 'different library' in r.out, r.out)


def part_sandbox(e):
    """Inside an agent's sandbox, such as Codex's, Calibre always looks closed. Writing must be refused."""
    p = e.plan({'books': 1, 'set': {'series': 'Boxed'}})
    temp = Path(os.environ.get('TMPDIR', '/tmp')).resolve()
    rules = e.lib.parent / 'sandbox.sb'
    strict = '(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal "/dev/null"))'

    def boxed(*args, stdin=None, writable=True):
        rules.write_text(strict + (f'(allow file-write* (subpath "{e.lib}") (subpath "{temp}"))' if writable else ''))
        return subprocess.run(['/usr/bin/sandbox-exec', '-f', str(rules), str(CALCTL), *args], input=stdin, capture_output=True, text=True, env=e.env)

    r = boxed('list', '--search', 'title:"=Book 1"')
    e.check('reading works in a sandbox', r.returncode == 0 and 'Book 1' in r.stdout, r.stderr)
    r = boxed('status')
    e.check('status explains the sandbox', "not from here" in r.stdout, r.stdout + r.stderr)
    r = boxed('plan', '-', stdin='{"changes": [{"books": 2, "set": {"series": "x"}}]}')
    e.check('planning explains itself', r.returncode == 1 and 'outside it' in r.stderr and 'Traceback' not in r.stderr, r.stderr)
    for args in (['apply', p.id], ['run', '--', 'remove', '2']):
        r = boxed(*args)
        e.check(f'refused in a sandbox: {args[0]}', r.returncode == 1 and 'sandbox' in r.stderr and 'Traceback' not in r.stderr, r.stderr)
    r = boxed('status', writable=False)
    e.check('a read-only sandbox gets an explanation', r.returncode == 1 and 'outside it' in r.stderr and 'Traceback' not in r.stderr, r.stderr)
    b = e.books()
    e.check('nothing was written from the sandbox', b[1]['series'] is None and 2 in b)


WRITING = (part_changes, part_interruptions, part_commands)
NOT_WRITING = (part_refusals, part_sandbox)


def run_part(mode, part):
    name = part.__name__[5:]
    e = None
    try:
        e = Env(mode, name)
        part(e)
        lines, failed = e.lines, e.failed
    except Exception as err:
        lines, failed = [*(e.lines if e else []), f'  FAIL  {name} crashed: {err!r}'], (e.failed if e else 0) + 1
    finally:
        if e:
            stop(e.server)
    print(f'\n{name}, {mode} writing', *lines, sep='\n', flush=True)
    return failed


def main():
    from calibre.utils.lock import SingleInstance

    start = time.time()
    failed = 0
    try:
        build_library(TEMPLATE)
        jobs = [('server', p) for p in WRITING] + [('no', p) for p in NOT_WRITING]
        with SingleInstance('db') as free, ThreadPoolExecutor(WORKERS) as pool:
            failed += sum(pool.map(lambda j: run_part(*j), jobs))
        if free:
            # Direct writes all need Calibre's one global lock, so these parts take turns
            failed += sum(run_part('direct', p) for p in WRITING)
        else:
            print('\nCalibre is open, so direct mode was skipped. Quit it and run this again to test that too.')
    finally:
        shutil.rmtree(ROOT, ignore_errors=True)
    print(f'\n{failed} failed' if failed else '\nAll passed', f'({time.time() - start:.0f}s)')
    sys.exit(bool(failed))


if __name__ == '__main__':
    main()
