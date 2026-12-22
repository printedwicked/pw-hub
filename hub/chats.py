"""
PW Hub chat registry: which claude.ai chats exist and which thread each belongs to (module chat_sync).
A browser extension syncs chat titles; a chat is filed by the [Tag] in its title, by itself (route / attach with
chat_uuid), by the router, or by the owner in the panel.
"""
import json, os, re, threading, unicodedata
from datetime import datetime

H = None   # the hub module, bound by hub.py


def bind(hub_module):
    global H
    H = hub_module


SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
  uuid TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', title_tag TEXT, thread_id INTEGER,
  created REAL, updated REAL, excerpt TEXT, routed_by TEXT, state TEXT NOT NULL DEFAULT 'unrouted',
  review_reason TEXT, retag INTEGER NOT NULL DEFAULT 0, first_seen REAL NOT NULL, seen REAL,
  gone_at REAL, routed_at REAL, hub_tag TEXT);
CREATE INDEX IF NOT EXISTS chats_thread ON chats(thread_id);
CREATE INDEX IF NOT EXISTS events_kind_ref ON events(kind, ref);
CREATE TABLE IF NOT EXISTS thread_tags (
  alias TEXT PRIMARY KEY COLLATE NOCASE, thread_id INTEGER NOT NULL, created REAL NOT NULL);
"""
STATES = ('unrouted', 'routed', 'needs_review')
GUESS = ('router', 'misc')     # routed_by values the hub guessed; an explicit filing replaces them
EXCERPT_MAX = 500
TITLE_MAX = 500
SYNC_MAX = 5000            # chats in one sync call
ROUTE_PER_SYNC = 25        # untagged chats routed per call (each may be a router model call); the rest wait a round
RENAME_PER_SYNC = 30
NEED_EXCERPT_MAX = 60
SYNC_LOCK = threading.Lock()   # POST /api/chats/sync: one at a time
SEED = os.environ.get('PWH_TAG_SEED', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'chat-tags-seed.json'))

UUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
TITLE_TAG = re.compile(r'^\s*\[([^\[\]\n]{1,24})\]\s*')
TAG_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&+'_-]{0,15}")
PLACEHOLDER = {'', 'untitled', 'new chat', 'new conversation'}
EMPTY = 'no title or first message yet'
_CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁦-⁩]')  # noqa: PLE2502, PLE2515  the class holds the bidi/zero-width chars it strips from chat titles


def migrate(c):
    if 'tag' not in {r[1] for r in c.execute('PRAGMA table_info(threads)')}:
        c.execute('ALTER TABLE threads ADD COLUMN tag TEXT')
    if 'hub_tag' not in {r[1] for r in c.execute('PRAGMA table_info(chats)')}:
        c.execute('ALTER TABLE chats ADD COLUMN hub_tag TEXT')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS threads_tag ON threads(tag COLLATE NOCASE) WHERE tag IS NOT NULL')
    ensure_tags(c)

# ---------------------------------------------------------------- tags


def split_title(title):
    """'[Hub] fix the router' -> ('Hub', 'fix the router'); no prefix -> (None, title without leading space).
    The rest is otherwise left exactly as typed: a rename changes the prefix and nothing else."""
    m = TITLE_TAG.match(title or '')
    if not m or not TAG_OK.fullmatch(m.group(1).strip()):   # "[2024 taxes: notes] Q3" is the owner's text, not a tag
        return None, (title or '').lstrip()
    return m.group(1).strip(), title[m.end():]


def _bare(title):
    return split_title(title)[1].strip().lower()


def valid_tag(tag):
    tag = ' '.join(str(tag or '').split())
    if not TAG_OK.fullmatch(tag):
        raise H.Refused("tag: 1-16 characters, letters, digits, space . & + ' _ -, starting with a letter or digit")
    return tag


def tag_owner(c, tag):
    """The thread a tag (or alias) names, or None. A merged thread's tag points at what it merged into."""
    if not tag:
        return None
    r = c.execute("SELECT id FROM threads WHERE tag = ? COLLATE NOCASE AND status != 'merged'", (tag,)).fetchone()
    if r:
        return r['id']
    r = c.execute('SELECT a.thread_id FROM thread_tags a JOIN threads t ON t.id = a.thread_id '
                  "WHERE a.alias = ? AND t.status != 'merged'", (tag,)).fetchone()
    return r['thread_id'] if r else None


def _taken(c, tag, tid=None):
    r = c.execute('SELECT id FROM threads WHERE tag = ? COLLATE NOCASE', (tag,)).fetchone()
    if r and r['id'] != tid:
        return True
    a = c.execute('SELECT thread_id FROM thread_tags WHERE alias = ? COLLATE NOCASE', (tag,)).fetchone()
    return bool(a and a['thread_id'] != tid)


def make_tag(c, title, tid=None):
    """A short tag from a title: 'Garden sensors (wiring the greenhouse…)' -> 'Garden sensors'. Unique."""
    t = unicodedata.normalize('NFKD', title or '').encode('ascii', 'ignore').decode()
    t = re.split(r'\s+[(\[/:+|—–-]\s*|\s*[(\[:|]', t, maxsplit=1)[0]
    words, out = re.sub(r"[^A-Za-z0-9 .&+'_-]", ' ', t).split(), ''
    for w in words:
        if len((out + ' ' + w).strip()) > 16:
            break
        out = (out + ' ' + w).strip()
    out = (out or (words[0][:16] if words else '')).strip(" .&+'_-")
    if not out or not TAG_OK.fullmatch(out):
        out = f'T{tid}' if tid else 'Thread'
    base, n = out, 2
    while _taken(c, out, tid):
        suf = f' {n}'
        out = base[:16 - len(suf)].rstrip() + suf
        n += 1
    return out


_SEED = [None, []]


def _seed():
    """chat-tags-seed.json's tags, read again only when the file changes."""
    try:
        key = os.stat(SEED).st_mtime_ns
        if _SEED[0] != key:
            with open(SEED, encoding='utf-8') as f:
                tags = json.load(f).get('tags', [])
            _SEED[:] = [key, [x for x in tags if (x.get('title') or '').strip() and TAG_OK.fullmatch(x.get('tag') or '')]]
        return _SEED[1]
    except (OSError, ValueError, AttributeError):
        return []


def tag_thread(c, tid, title, seed=None):
    """Give one untagged thread its tag: the seed's when its title starts with a seed title and the tag is
    free (with the seed's aliases), otherwise one made from the title. Returns True when the seed gave it."""
    low = (title or '').strip().lower()
    for x in (_seed() if seed is None else seed):
        if low.startswith(x['title'].strip().lower()) and not _taken(c, x['tag'], tid):
            c.execute('UPDATE threads SET tag = ? WHERE id = ?', (x['tag'], tid))
            for a in x.get('aliases') or []:
                if TAG_OK.fullmatch(a) and a.lower() != x['tag'].lower() and not _taken(c, a, tid):
                    c.execute('INSERT OR IGNORE INTO thread_tags (alias, thread_id, created) VALUES (?,?,?)', (a, tid, H.now()))
            return True
    c.execute('UPDATE threads SET tag = ? WHERE id = ?', (make_tag(c, title, tid), tid))
    return False


def ensure_tags(c):
    """Every live thread has a tag: the seed's first, the title's otherwise. Cheap when all are tagged.
    Lowest id first, so the original thread wins a seed tag over a later one with a similar title."""
    rows = c.execute("SELECT id, title FROM threads WHERE tag IS NULL AND status != 'merged' ORDER BY id").fetchall()
    if not rows:
        return 0
    seed = _seed()
    # seed matches first, across all the untagged threads, so a made-up tag never takes a seed's name
    by_seed = [r for r in rows if any(r['title'].strip().lower().startswith(x['title'].strip().lower()) for x in seed)]
    seeded = sum(tag_thread(c, r['id'], r['title'], seed) for r in by_seed)
    for r in rows:
        if r not in by_seed:
            tag_thread(c, r['id'], r['title'], [])
    H.emit(c, 'hub', 'thread.tagged', None, {'threads': len(rows), 'seeded': seeded})
    return len(rows)


def set_tag(c, actor, tid, tag):
    """A thread's tag changes: the old one stays as an alias (old [Tags] still route here) and the
    thread's chats are retagged by the extension on its next sync."""
    tag = valid_tag(tag)
    t = c.execute('SELECT tag FROM threads WHERE id = ?', (tid,)).fetchone()
    if (t['tag'] or '') == tag:
        H.emit(c, actor, 'chat.retag', tid, {'from': tag, 'to': tag, 'chats': 0})    # their now: thread_tag lends it
        return
    if _taken(c, tag, tid):
        raise H.Refused(f'tag [{tag}] belongs to another thread')
    c.execute('DELETE FROM thread_tags WHERE alias = ? AND thread_id = ?', (tag, tid))
    c.execute('UPDATE threads SET tag = ? WHERE id = ?', (tag, tid))
    if t['tag']:
        c.execute('INSERT OR IGNORE INTO thread_tags (alias, thread_id, created) VALUES (?,?,?)', (t['tag'], tid, H.now()))
    n = c.execute('UPDATE chats SET retag = 1 WHERE thread_id = ? AND gone_at IS NULL', (tid,)).rowcount
    H.emit(c, actor, 'chat.retag', tid, {'from': t['tag'], 'to': tag, 'chats': n})


def add_alias(c, actor, tid, alias):
    """Another [Tag] that files into this thread (hub.py alias). Chats keep their titles: no retag.
    An old-bin thread keeps its aliases, and filing by tag never brings it back (only a move does)."""
    alias = valid_tag(alias)
    if _taken(c, alias, tid):
        raise H.Refused(f'tag [{alias}] belongs to another thread')
    if (c.execute('SELECT tag FROM threads WHERE id = ?', (tid,)).fetchone()['tag'] or '').lower() == alias.lower():
        return False
    if not c.execute('INSERT OR IGNORE INTO thread_tags (alias, thread_id, created) VALUES (?,?,?)',
                     (alias, tid, H.now())).rowcount:
        return False
    H.emit(c, actor, 'thread.alias', tid, {'add': alias})
    return True


def drop_alias(c, actor, tid, alias):
    alias = valid_tag(alias)
    n = c.execute('DELETE FROM thread_tags WHERE alias = ? AND thread_id = ?', (alias, tid)).rowcount
    if n:
        H.emit(c, actor, 'thread.alias', tid, {'remove': alias})
    return bool(n)


def aliases(c, tid):
    return [r['alias'] for r in c.execute('SELECT alias FROM thread_tags WHERE thread_id = ? ORDER BY alias', (tid,))]


def file_chat(c, actor, uuid, tid):
    """the owner's one-off filing from the CLI for a chat whose [Tag] no thread owns: it sticks (the tag names
    nothing, so a sync leaves it), the chat keeps its title and an old-bin thread stays in the bin.
    An untagged chat would be renamed to the thread's tag, and an owned tag would pull it back: refused."""
    uuid = uuid_ok(uuid)
    row = c.execute('SELECT * FROM chats WHERE uuid = ?', (uuid,)).fetchone()
    if not row:
        raise H.Refused('no such chat')
    if not row['title_tag']:
        raise H.Refused('the chat has no [Tag]: filing it would rename it; use a console move')
    owner = tag_owner(c, row['title_tag'])
    if owner and owner != tid:
        raise H.Refused(f"its [{row['title_tag']}] files it into #{owner}: add an alias, or move it on the console")
    t = c.execute('SELECT status FROM threads WHERE id = ?', (tid,)).fetchone()
    if not t or t['status'] == 'merged':
        raise H.Refused('no such thread')
    _assign(c, actor, uuid, tid, 'move', 'routed')
    return {'uuid': uuid, 'thread_id': tid, 'status': t['status']}


def refile(c, actor):
    """What a sync does for chats already in the registry, without the extension: a chat whose [Tag]
    names another thread follows it. No router calls, no renames."""
    moved = 0
    for row in c.execute('SELECT * FROM chats WHERE gone_at IS NULL AND title_tag IS NOT NULL').fetchall():
        before = row['thread_id']
        _file(c, actor, row, 0)
        after = c.execute('SELECT thread_id FROM chats WHERE uuid = ?', (row['uuid'],)).fetchone()['thread_id']
        moved += after != before
    return {'moved': moved, 'counts': counts(c), 'unmapped_tags': unmapped(c)}


def on_merge(c, actor, src, dst):
    """update_thread(merge_into): the chats follow, and the old tag becomes an alias of the target."""
    t = c.execute('SELECT tag FROM threads WHERE id = ?', (src,)).fetchone()
    c.execute('UPDATE thread_tags SET thread_id = ? WHERE thread_id = ?', (dst, src))
    if t and t['tag']:
        c.execute('UPDATE threads SET tag = NULL WHERE id = ?', (src,))
        if not _taken(c, t['tag'], dst):
            c.execute('INSERT OR IGNORE INTO thread_tags (alias, thread_id, created) VALUES (?,?,?)', (t['tag'], dst, H.now()))
    n = c.execute("UPDATE chats SET thread_id = ?, routed_by = CASE WHEN routed_by IN ('move', 'tag') THEN routed_by ELSE 'merge' END "
                  'WHERE thread_id = ?', (dst, src)).rowcount
    if n:
        H.emit(c, actor, 'chat.moved', dst, {'from': src, 'chats': n, 'why': 'merge'})


def misc_thread(c, actor):
    r = c.execute("SELECT id FROM threads WHERE area = 'misc' AND status != 'merged' ORDER BY id LIMIT 1").fetchone() \
        or c.execute("SELECT id FROM threads WHERE tag = 'Misc' COLLATE NOCASE AND status != 'merged'").fetchone()
    if r:
        return r['id']
    tid = H.new_thread_row(c, 'Misc', 'Chats that fit no other thread, and chats whose [Tag] no thread has yet. '
                                      'Move them to their thread from the control panel.', area='misc')
    if not _taken(c, 'Misc', tid):
        c.execute("UPDATE threads SET tag = 'Misc' WHERE id = ?", (tid,))
    H.emit(c, actor, 'thread.opened', tid, {'title': 'Misc', 'source': 'chat-registry'})
    return tid

# ---------------------------------------------------------------- input


def _ts(v):
    if isinstance(v, (int, float)) and 1e9 < v < 1e11:
        return float(v)
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace('Z', '+00:00')).timestamp()
        except ValueError:
            return None
    return None


def _text(v, n):
    s = _CTRL.sub('', unicodedata.normalize('NFC', str(v or '')))
    return ' '.join(s.split())[:n]


def uuid_ok(u):
    u = str(u or '').strip().lower()
    if not UUID_RE.fullmatch(u):
        raise H.Refused('chat uuid: the 36-character id from https://claude.ai/chat/<uuid>')
    return u

# ---------------------------------------------------------------- filing


_TT = threading.local()       # sync's memo of thread_tag per thread id (tags don't change during a sync)


def thread_tag(c, tid):
    memo = getattr(_TT, 'memo', None)
    if memo is not None:
        if tid not in memo:
            memo[tid] = _thread_tag(c, tid)
        return memo[tid]
    return _thread_tag(c, tid)


def _thread_tag(c, tid):
    """The [Tag] a chat filed under this thread carries, or None. None too when the thread was opened with no title
    given (route(commit=true) or an ingest made its title from the first message: its thread.opened event has no
    title), unless its tag is a seed tag or one the owner set (hub.py set-tag, even to the same value)."""
    r = c.execute('SELECT tag FROM threads WHERE id = ?', (tid,)).fetchone() if tid else None
    if not r or not r['tag']:
        return None
    ev = c.execute("SELECT body FROM events WHERE kind = 'thread.opened' AND ref = ? ORDER BY seq LIMIT 1", (str(tid),)).fetchone()
    if not ev or (json.loads(ev['body'] or '{}').get('title') or '').strip() or r['tag'].lower() in {
            x['tag'].lower() for x in _seed()} or c.execute(
            "SELECT 1 FROM events WHERE kind = 'chat.retag' AND ref = ? LIMIT 1", (str(tid),)).fetchone():
        return r['tag']
    return None


def _hubs(c, row):
    """True when the title's [Tag] is the hub's own (the last one it asked for), not text the owner typed. A chat the hub
    has not renamed since hub_tag came in: its tag is the hub's when it names the thread the hub filed it under."""
    tag = row['title_tag']
    if not tag:
        return False
    if row['hub_tag'] is not None:          # newline-separated: while a retag waits, the old tag the title still carries too
        return tag.lower() in {x.lower() for x in row['hub_tag'].split('\n')}
    return row['routed_by'] != 'tag' and tag_owner(c, tag) == row['thread_id']


def _assign(c, actor, uuid, tid, by, state, reason=None, retag=0, quiet=False):
    # a filed chat no longer needs its first message: only the review pile keeps an excerpt
    c.execute('UPDATE chats SET thread_id = ?, routed_by = ?, state = ?, review_reason = ?, retag = ?, routed_at = ?, '
              "excerpt = CASE WHEN ? = 'routed' AND excerpt IS NOT NULL THEN '' ELSE excerpt END WHERE uuid = ?",
              (tid, by, state, reason, retag, H.now(), state, uuid))
    if not quiet:          # a chat filed by its own [Tag] is counted in chat.sync, not one event each
        H.emit(c, actor, 'chat.review' if state == 'needs_review' else 'chat.routed', uuid,
               {'thread_id': tid, 'by': by, **({'why': reason} if reason else {})})


def _route_untagged(c, actor, row):
    """Route one untagged chat. Returns the model that answered (1.25: the router's, or hash-4096-v1). The write
    transaction is committed first, so the router's model call holds no lock."""
    text = (split_title(row['title'])[1].strip() + '\n' + (row['excerpt'] or '')).strip()[:4000]
    if not text or (not row['excerpt'] and _bare(row['title']) in PLACEHOLDER):
        _assign(c, actor, row['uuid'], misc_thread(c, actor), 'misc', 'needs_review', EMPTY)
        return None
    c.commit()
    r = H.route_chat(c, text, who=actor)
    cands = r['candidates']
    if r['decision'] == 'match':
        _assign(c, actor, row['uuid'], cands[0]['thread_id'], 'router', 'routed')
    elif r['decision'] == 'ambiguous':
        why = 'close call: ' + ' vs '.join(f"#{x['thread_id']} {x['title'][:40]} ({x['score']:.3f})" for x in cands[:2])
        _assign(c, actor, row['uuid'], cands[0]['thread_id'], 'router', 'needs_review', why)
    else:
        best = f" (best: #{cands[0]['thread_id']} {cands[0]['title'][:40]} {cands[0]['score']:.3f})" if cands else ''
        _assign(c, actor, row['uuid'], misc_thread(c, actor), 'misc', 'needs_review', 'no thread matched' + best)
    return r['model']


def _file(c, actor, row, budget):
    """Give a chat a thread if it has none, or follow a [Tag] the owner changed by hand.
    Returns the router's model when the router ran, else None."""
    tag = row['title_tag']
    owner = tag_owner(c, tag)
    if row['thread_id'] is not None:
        if waiting_for_content(row) and not tag and budget > 0 and (row['excerpt'] or _bare(row['title']) not in PLACEHOLDER):
            return _route_untagged(c, actor, row) or 'none'   # it was empty when first seen; it has words now
        hubs = _hubs(c, row)
        if owner and owner != row['thread_id'] and not (row['retag'] and hubs):
            # the title names another thread and it isn't the hub's own tag waiting to be replaced: the owner retagged it
            _assign(c, actor, row['uuid'], owner, 'tag', 'routed')
        elif row['retag'] and ((tag or '').lower() == (thread_tag(c, row['thread_id']) or '').lower() or (tag and not hubs)):
            # renamed as asked (the hub's tag is now just that one), or the owner typed a [Tag] no thread has: their text stays
            c.execute('UPDATE chats SET retag = 0, hub_tag = CASE WHEN ? THEN hub_tag ELSE ? END WHERE uuid = ?',
                      (int(bool(tag and not hubs)), tag or '', row['uuid']))
        return None
    if tag:
        if owner:
            _assign(c, actor, row['uuid'], owner, 'tag', 'routed', quiet=True)
        else:
            m = misc_thread(c, actor)
            if tag_owner(c, tag) == m:                  # [Misc] itself
                _assign(c, actor, row['uuid'], m, 'tag', 'routed', quiet=True)
            else:
                _assign(c, actor, row['uuid'], m, 'misc', 'needs_review', f'tag [{tag}] has no hub thread')
        return None
    if row['excerpt'] is None or budget <= 0:          # route on title + first message, once the excerpt is in
        return None
    return _route_untagged(c, actor, row) or 'none'


def waiting_for_content(row):
    return row['routed_by'] == 'misc' and row['state'] == 'needs_review' and row['review_reason'] == EMPTY


def _rename(c, row):
    """The new name for a chat, or None. Only the [Tag] prefix ever changes; a guess under review writes none."""
    guess = row['state'] == 'needs_review' and row['routed_by'] in GUESS      # waiting_for_content is one
    if row['thread_id'] is None or guess or _bare(row['title']) in PLACEHOLDER:
        return None
    want = thread_tag(c, row['thread_id'])
    tag, rest = split_title(row['title'])
    if not rest.strip():
        return None
    if not want:            # a thread that lends no tag: the hub's old tag comes off (retag), none goes on
        return rest if row['retag'] and tag else None
    if tag is None or (row['retag'] and tag.lower() != want.lower()):
        return f'[{want}] {rest}'
    return None


def sync(c, actor, items, complete=False):
    """The extension's bulk upsert. items: [{uuid, title, created, updated, excerpt?}]; an excerpt key
    (even '') means the extension looked. complete=true: this is every chat, so the missing ones are gone."""
    _TT.memo = {}                       # each thread's tag is looked up once per sync, not up to 3 times per chat
    try:
        return _sync(c, actor, items, complete)
    finally:
        _TT.memo = None


def _sync(c, actor, items, complete):
    if not isinstance(items, list) or len(items) > SYNC_MAX:
        raise H.Refused(f'chats: a list of up to {SYNC_MAX}')
    t0, new, budget, routed = H.now(), 0, ROUTE_PER_SYNC, 0
    uuids, too_long = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            u = uuid_ok(it.get('uuid'))
        except H.Refused:
            continue
        title = str(it.get('title') or '')       # as claude.ai has it: a rename must match it exactly
        if len(title) > TITLE_MAX:
            title = title[:TITLE_MAX]
            too_long.add(u)                       # stored cut, so never renamed from the cut copy
        tag = split_title(title)[0]
        have = c.execute('SELECT uuid FROM chats WHERE uuid = ?', (u,)).fetchone()
        if not have:
            c.execute('INSERT INTO chats (uuid, first_seen) VALUES (?,?)', (u, t0))
            new += 1
        c.execute('UPDATE chats SET title = ?, title_tag = ?, created = COALESCE(?, created), updated = COALESCE(?, updated), '
                  'seen = ?, gone_at = NULL WHERE uuid = ?',
                  (title, tag, _ts(it.get('created')), _ts(it.get('updated')), t0, u))
        if 'excerpt' in it:
            c.execute('UPDATE chats SET excerpt = ? WHERE uuid = ?', (_text(it.get('excerpt'), EXCERPT_MAX), u))
        uuids.append(u)
    gone = 0
    if complete and uuids:
        gone = c.execute('UPDATE chats SET gone_at = ?, excerpt = NULL WHERE gone_at IS NULL AND (seen IS NULL OR seen < ?)',
                         (t0, t0)).rowcount
    c.commit()                                  # the list is in; routing below commits around each embedder call
    out, renames, need = {}, [], []
    for u in uuids:
        row = c.execute('SELECT * FROM chats WHERE uuid = ?', (u,)).fetchone()
        model = _file(c, actor, row, budget)
        if model:
            routed += 1
            budget -= 1
            if model == 'hash-4096-v1' and H.router_on(c) and H.router_key():
                budget = 0                      # 1.25: the router can't run right now (API down, the cap): the rest wait
                                                # for the next sync rather than being filed by the hashed scorer
        row = c.execute('SELECT * FROM chats WHERE uuid = ?', (u,)).fetchone()
        empty_then = waiting_for_content(row) and not row['excerpt'] and (row['updated'] or 0) > (row['routed_at'] or 0)
        if ((row['thread_id'] is None and row['excerpt'] is None) or empty_then) and len(need) < NEED_EXCERPT_MAX:
            need.append(u)
        to = _rename(c, row) if u not in too_long else None
        if to and to != row['title'] and len(renames) < RENAME_PER_SYNC:
            renames.append({'uuid': u, 'from': row['title'], 'to': to})
            want = thread_tag(c, row['thread_id']) or ''                    # '' : took it off
            old = row['title_tag'] if row['retag'] and _hubs(c, row) and (row['title_tag'] or '').lower() != want.lower() else None
            c.execute('UPDATE chats SET hub_tag = ? WHERE uuid = ?', (old + '\n' + want if old else want, u))   # old: until it lands
        out[u] = {'thread_id': row['thread_id'], 'tag': thread_tag(c, row['thread_id']), 'state': row['state']}
    stats = {'chats': len(uuids), 'new': new, 'routed_now': routed, 'renames': len(renames), 'gone': gone,
             'complete': bool(complete), 'need_excerpt_n': len(need)}
    c.execute('INSERT INTO settings(k, v, updated, by) VALUES(?,?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, '
              'updated=excluded.updated, by=excluded.by', ('chats_last_sync', json.dumps(stats), t0, actor))
    H.emit(c, actor, 'chat.sync', None, stats)
    return {'map': out, 'rename': renames, 'need_excerpt': need, 'counts': counts(c), 'unmapped_tags': unmapped(c), **stats}


def register(c, actor, uuid, tid):
    """A chat filed itself (route / attach / new_thread with chat_uuid). The latest filing wins, except over
    the owner's: a console move, or a [Tag] they typed that names another thread. A tag the hub wrote is not their."""
    uuid = uuid_ok(uuid)
    row = c.execute('SELECT * FROM chats WHERE uuid = ?', (uuid,)).fetchone()
    if not row:
        c.execute('INSERT INTO chats (uuid, first_seen) VALUES (?,?)', (uuid, H.now()))
        _assign(c, actor, uuid, tid, 'self', 'routed')
        return 'registered'
    mine = bool(row['title_tag']) and not _hubs(c, row)      # a [Tag] the owner typed, whether or not a thread has it
    if (mine and tag_owner(c, row['title_tag']) != tid) or (row['routed_by'] == 'move' and row['thread_id'] != tid):
        return 'kept'
    review, same = row['state'] == 'needs_review', row['thread_id'] == tid      # only the owner clears the review pile
    if same and row['routed_by'] not in GUESS:
        return 'awaiting review' if review else 'confirmed'
    # retag: the title carries the hub's old tag, or the hub may already have handed out a rename from the old
    # filing; either way a [Tag] other than this thread's that turns up next is the hub's, not the owner's
    retag = int(not same and not mine and bool(row['title_tag'] or _rename(c, row)))   # clears once the title is right
    why = row['review_reason'] if same else f'the chat filed itself under #{tid}; was: {row["review_reason"] or "?"}'[:300]
    _assign(c, actor, uuid, tid, 'self', 'needs_review' if review else 'routed', why if review else None, retag=retag)
    if retag:                 # the title's tag is the hub's: pin it, so the next sync replaces it rather than follows it
        c.execute('UPDATE chats SET hub_tag = COALESCE(title_tag, hub_tag) WHERE uuid = ?', (uuid,))
    return ('awaiting review' if same else 'routed, awaiting review') if review else ('confirmed' if same else 'routed')


def move(c, actor, uuid, tid):
    """the owner on the console: this chat belongs to that thread. Moving to its own thread confirms a review."""
    uuid = uuid_ok(uuid)
    row = c.execute('SELECT * FROM chats WHERE uuid = ?', (uuid,)).fetchone()
    if not row:
        raise H.Refused('no such chat')
    t = c.execute('SELECT id, status FROM threads WHERE id = ?', (tid,)).fetchone()
    if not t or t['status'] == 'merged':
        raise H.Refused('no such thread')
    ensure_tags(c)
    want = (thread_tag(c, tid) or '').lower()
    retag = int((row['title_tag'] or '').lower() != want)
    c.execute("UPDATE chats SET thread_id = ?, routed_by = 'move', state = 'routed', review_reason = NULL, retag = ?, "
              "hub_tag = COALESCE(title_tag, hub_tag), routed_at = ?, excerpt = CASE WHEN excerpt IS NULL THEN NULL ELSE '' END WHERE uuid = ?", (tid, retag, H.now(), uuid))
    if t['status'] == 'old':
        H.touch(c, tid)
    H.emit(c, actor, 'chat.moved', uuid, {'from': row['thread_id'], 'to': tid})
    return {'uuid': uuid, 'thread_id': tid, 'tag': thread_tag(c, tid), 'retag': bool(retag)}

# ---------------------------------------------------------------- views


def counts(c):
    r = c.execute("""SELECT COUNT(*) n, SUM(state = 'routed') routed, SUM(state = 'needs_review') review,
                     SUM(thread_id IS NULL) unrouted FROM chats WHERE gone_at IS NULL""").fetchone()
    return {'chats': r['n'] or 0, 'routed': r['routed'] or 0, 'needs_review': r['review'] or 0, 'unrouted': r['unrouted'] or 0}


def unmapped(c):
    """[Tags] in chat titles that no thread has, with how many chats carry each."""
    out = {}
    for r in c.execute('SELECT title_tag t, COUNT(*) n FROM chats WHERE gone_at IS NULL AND title_tag IS NOT NULL '
                       'GROUP BY title_tag COLLATE NOCASE ORDER BY n DESC'):
        if not tag_owner(c, r['t']):
            out[r['t']] = r['n']
    return out


def last_sync(c):
    r = c.execute("SELECT v, updated, by FROM settings WHERE k = 'chats_last_sync'").fetchone()
    if not r:
        return None
    try:
        stats = json.loads(r['v'])
    except ValueError:
        stats = {}
    return {'at': H.iso(r['updated']), 'ago_s': round(H.now() - r['updated']), 'by': r['by'], **stats}


def panel(c):
    """Everything the Threads tab needs: chats by thread, the review pile, counts and the last sync."""
    ensure_tags(c)
    chats = []
    for r in c.execute('SELECT * FROM chats WHERE gone_at IS NULL ORDER BY COALESCE(updated, first_seen) DESC LIMIT ?', (SYNC_MAX,)):
        d = {'uuid': r['uuid'], 'title': r['title'], 'thread_id': r['thread_id'], 'state': r['state'],
             'routed_by': r['routed_by'], 'updated': H.iso(r['updated'] or r['first_seen']), 'retag': bool(r['retag'])}
        if r['state'] != 'routed':
            d['why'] = r['review_reason']
            d['excerpt'] = (r['excerpt'] or '')[:200]
        chats.append(d)
    ids = {x['thread_id'] for x in chats if x['thread_id']}
    threads = [dict(id=r['id'], title=r['title'], tag=r['tag'], status=r['status'], area=r['area'], updated=H.iso(r['updated']))
               for r in c.execute("SELECT * FROM threads WHERE status IN ('open', 'old', 'closed') ORDER BY updated DESC")
               if r['status'] == 'open' or r['id'] in ids]
    return {'chats': chats, 'threads': threads, 'counts': counts(c), 'unmapped_tags': unmapped(c), 'last_sync': last_sync(c)}
