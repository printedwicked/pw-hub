# PW Hub: storage and schema (db(), migrations), the old bin (thread age-out, export, purge) and the small helpers every part uses (now, iso, clean, emit, need, Refused).
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
  name TEXT PRIMARY KEY, token_hash TEXT NOT NULL, scopes TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS threads (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open', area TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL, source TEXT NOT NULL, ref TEXT,
  text TEXT NOT NULL, created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS entries_src_ref ON entries(source, ref) WHERE ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS entries_thread ON entries(thread_id);
CREATE TABLE IF NOT EXISTS vectors (
  entry_id INTEGER NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL,
  PRIMARY KEY (entry_id, model));
CREATE TABLE IF NOT EXISTS skills (
  name TEXT PRIMARY KEY, kind TEXT NOT NULL, description TEXT NOT NULL, body TEXT NOT NULL,
  worker TEXT NOT NULL DEFAULT 'hub', binding INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, parent_id INTEGER, root_id INTEGER, depth INTEGER NOT NULL DEFAULT 0,
  skill TEXT NOT NULL, goal TEXT NOT NULL, thread_id INTEGER, worker TEXT NOT NULL DEFAULT 'hub',
  status TEXT NOT NULL DEFAULT 'queued', claimed_by TEXT, claimed_at REAL, attempts INTEGER NOT NULL DEFAULT 0,
  output TEXT, error TEXT, human_reason TEXT, human_answer TEXT, requested_by TEXT,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, worker);
CREATE INDEX IF NOT EXISTS jobs_parent ON jobs(parent_id);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY, created REAL NOT NULL, actor TEXT NOT NULL, kind TEXT NOT NULL,
  ref TEXT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cursors (consumer TEXT PRIMARY KEY, seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS workers (
  name TEXT PRIMARY KEY, seen REAL NOT NULL, claude_ready INTEGER, job_id INTEGER, info TEXT);
CREATE TABLE IF NOT EXISTS beats (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, worker TEXT NOT NULL, job_id INTEGER, activity REAL);
CREATE INDEX IF NOT EXISTS beats_at ON beats(at);
CREATE TABLE IF NOT EXISTS settings (
  k TEXT PRIMARY KEY, v TEXT NOT NULL, updated REAL NOT NULL, by TEXT);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, pipeline TEXT NOT NULL, started REAL NOT NULL, finished REAL,
  ok INTEGER, stats TEXT);
"""
# job status: queued -> running -> done | failed
#             queued -> needs_human -> queued (approved / answered) | declined
#             orchestrate: running -> waiting (children) -> synthesizing(queued) -> done
#             failed -> resolved (1.8: fixed outside the hub; the failure is kept, the red flag is cleared)
TERMINAL = {'done', 'failed', 'declined', 'cancelled', 'resolved'}


def db():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA foreign_keys=ON')
    c.executescript(SCHEMA)
    c.executescript(infra.SCHEMA)
    c.executescript(chats.SCHEMA)
    evals.migrate(c)
    tokens.migrate(c)                            # 1.26: job_turns, job_ctx, token_days (CREATE IF NOT EXISTS)
    infra.migrate(c)
    have = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
    for col, typ in (JOB_HEARTBEAT_COLS + JOB_SLOT_COLS + JOB_ADVISOR_COLS + JOB_CONSOLE_COLS + JOB_APPROVER_COLS
                     + JOB_ATTEMPT_COLS + JOB_QUESTION_COLS + JOB_ROLE_COLS + JOB_API_COLS
                     + JOB_EFFECT_COLS + JOB_CANCEL_COLS + JOB_FUSE_COLS):   # 1.2/1.3/1.6/1.9/1.11/1.13/1.15/1.16/1.21/1.24/1.27/1.37
        if col not in have:
            c.execute(f'ALTER TABLE jobs ADD COLUMN {col} {typ}')
            if col == 'effects':
                c.execute("INSERT OR IGNORE INTO settings (k, v, updated, by) VALUES (?, ?, ?, 'hub 1.24')",
                          (EFFECTS_SINCE, repr(now()), now()))
    if 'meta' not in {r[1] for r in c.execute('PRAGMA table_info(skills)')}:     # 1.16: role metadata (JSON)
        c.execute('ALTER TABLE skills ADD COLUMN meta TEXT')
    tcols = {r[1] for r in c.execute('PRAGMA table_info(threads)')}
    for col, typ in THREAD_AGE_COLS:             # old-bin columns (1.3)
        if col not in tcols:
            c.execute(f'ALTER TABLE threads ADD COLUMN {col} {typ}')
    chats.migrate(c)                             # threads.tag + every live thread tagged (1.10)
    reconcile.migrate(c)                         # 1.20: jobs.work / continuation_of / cont_root / unfinished, gh_prs
    models_migrate(c)                            # 1.25: jobs.tier / tier_why / tier_fails / tier_escalated, route_cache
    checks_migrate(c)                            # 1.27: check_runs (CREATE IF NOT EXISTS; jobs.cancel_* above)
    age_sweep(c)
    # jobs from before 1.3 that can still run get the same coarse locks a new dispatch would
    for r in c.execute("SELECT id, skill, worker FROM jobs WHERE locks IS NULL AND status IN "
                       "('queued','needs_human','running','waiting')").fetchall():
        c.execute('UPDATE jobs SET locks=? WHERE id=?', (json.dumps(default_locks(r['skill'], r['worker'], c)), r['id']))
    c.commit()
    return c


JOB_HEARTBEAT_COLS = (('heartbeat_at', 'REAL'), ('last_activity', 'REAL'), ('step', 'TEXT'), ('proc_alive', 'INTEGER'))
# 1.3, parallel slots: conflict keys (JSON list), claim priority, and a not-before time for rate-limited retries
JOB_SLOT_COLS = (('locks', 'TEXT'), ('priority', 'INTEGER NOT NULL DEFAULT 0'), ('not_before', 'REAL'),
                 ('rate_requeues', 'INTEGER NOT NULL DEFAULT 0'))
# 1.6, auto-advisor: the question a job stopped on (and the options it offered), where the advisor is with
# it, how many advisor answers in a row it has had, the last auto-answer (JSON) and the owner's corrections
JOB_ADVISOR_COLS = (('question', 'TEXT'), ('options', 'TEXT'), ('advice_state', 'TEXT'), ('advice_at', 'REAL'),
                    ('advisor_streak', 'INTEGER NOT NULL DEFAULT 0'), ('advice', 'TEXT'), ('correction', 'TEXT'),
                    ('advised_by', 'TEXT'))
# 1.9, console agent: the console conversation that is the job's working log, what the dispatcher asked for
# before the handoff (JSON {skill, locks}: where it goes back to if the console never starts it) and its API spend
JOB_CONSOLE_COLS = (('convo', 'TEXT'), ('handoff', 'TEXT'), ('console_usd', 'REAL'))
# 1.11, auto-approver: where the pre-run gate is with it (pending, reviewing, approved, held, skipped, human),
# since when, which reviewer client has it, and the reason shown on the job (the rule's or the reviewer's)
JOB_APPROVER_COLS = (('approve_state', 'TEXT'), ('approve_at', 'REAL'), ('approve_by', 'TEXT'), ('approve_note', 'TEXT'))
# 1.13, attempts: the error of the attempt before this one (moved off output/error when the job is claimed again,
# so a running job never reads "timed out"), and whether the worker saw the job's processes still running when it
# finished (NULL: not reported; the last heartbeat's proc_alive only counts while the job is running)
JOB_ATTEMPT_COLS = (('prev_error', 'TEXT'), ('ended_alive', 'INTEGER'))
# 1.15, questions: the option (or one-line answer) the job said it recommends, from its RECOMMENDED: line. A bare
# Approve on its card approves that recommendation; without one a bare Approve works as before 1.15.
JOB_QUESTION_COLS = (('recommended', 'TEXT'),)
# 1.16, role router: which role the hub picked for a job left generic, and why (JSON: asked, role, why, area / score,
# model, candidates). NULL for jobs created before 1.16 and for jobs that named their skill.
JOB_ROLE_COLS = (('route', 'TEXT'),)
# 1.21, credit first: the worker's `api` report on the job (JSON: path credit|subscription, usd = API credit spent over
# all its runs, model, why, estimated). The spend itself is the event worker.api_spend, never console.spend.
JOB_API_COLS = (('api', 'TEXT'),)
# 1.24, declared effects: what the dispatcher says the job does (JSON list from EFFECTS; NULL = none declared, as every
# job before 1.24), and the hub's notes on paths the goal names that no lock of the job holds (JSON list of strings)
JOB_EFFECT_COLS = (('effects', 'TEXT'), ('lock_notes', 'TEXT'))
# the time hub.db() added jobs.effects (the 1.24 install): gates screened before it ran the old deletion rule, whose
# holds are no truth for the approve eval suite (evals.build_approve); later ones are 1.24's own holds
EFFECTS_SINCE = 'effects_since'
# 1.37, the token fuse: the worker's last word on a running job's fuse (JSON: used, soft, hard, state ok|wrapping|stopped)
JOB_FUSE_COLS = (('fuse', 'TEXT'),)
RECOMMEND_ANSWER = 'Go with your recommended option.'
MAX_ATTEMPTS = 2           # a failed attempt goes back to the queue until a job has had this many
MAX_RATE_REQUEUES = 3      # after that a rate-limited job waits for the owner instead of looping
RATE_PARK = 'rate limited'

# ---------------------------------------------------------------- old bin
# A thread nobody has discussed for STALE_DAYS moves to status 'old': hidden from list_threads and
# the dashboards, still routable, so raising the topic again (route match, thread_context, attach)
# brings it straight back. An old thread is purged OLD_RETENTION_DAYS after it aged out.
# "Discussed" = last_seen (routed to / loaded by a chat) or a note from anything but the mirrors.
THREAD_AGE_COLS = (('last_seen', 'REAL'), ('old_since', 'REAL'))
STALE_DAYS = float(os.environ.get('PWH_STALE_DAYS', '14'))
OLD_RETENTION_DAYS = float(os.environ.get('PWH_OLD_RETENTION_DAYS', '183'))
QUIET_SOURCES = ('seed', 'home-builds')          # mirrors of other systems, not discussion
# sources the hub, its runner, worker and ledger write themselves: a connector's route / attach may not claim them
# (a note filed as 'job', 'auto-approver' or 'handoff' would read as the hub's own record)
INTERNAL_SOURCES = frozenset(QUIET_SOURCES) | frozenset((
    'job', 'auto-approver', 'infra', 'handoff', 'claude-chat', 'claude-code', 'console-agent', 'github', 'demo',
    'chat-registry', 'reconciler'))


SOURCE_RE = re.compile(r'[a-z0-9][a-z0-9._-]{0,31}')     # sources are plain ASCII names: no look-alike letters


def source_skeleton(source):
    """What a source reads as: NFKC, lowercase, without . _ - and digits ('auto_approver', 'job2', 'Hand-off' ->
    'autoapprover', 'job', 'handoff'), so a look-alike of a reserved source is refused like the source itself."""
    return re.sub(r'[._\-0-9\s]', '', unicodedata.normalize('NFKC', str(source or '')).lower())[:32]


INTERNAL_SKELETONS = frozenset(source_skeleton(s) for s in INTERNAL_SOURCES)


def connector_source(source):
    """A route / attach `source` as given, refused when it names a reserved or internal source or a look-alike."""
    if source and not SOURCE_RE.fullmatch(str(source)):
        raise Refused('source: lowercase ASCII letters, digits, . _ - (up to 32)')
    s = unicodedata.normalize('NFKC', str(source or '')).strip().lower()[:32]
    if s in INTERNAL_SOURCES or (source and source_skeleton(source) in INTERNAL_SKELETONS):
        raise Refused('reserved source')
    return source


# ('claude-code', from a client with the worker scope) and what ingest.source_clients names for a client (the owner's
# exceptions match the reserved name exactly, so a worker may file 'claude-code' but not 'claude_code'.
WORKER_INGEST_SOURCE = 'claude-code'
INGEST_SOURCE_CLIENTS = {unicodedata.normalize('NFKC', str(k)).strip().lower()[:32]: frozenset(str(x) for x in (v or []))
                         for k, v in (hubconf.get('ingest.source_clients') or {}).items() if isinstance(v, list)}


def ingest_source(source, who, scopes):
    """An /api/activity or /api/ingest `source` as given, refused when it is reserved (or a look-alike of a reserved
    source) and this client may not use it."""
    if source and not SOURCE_RE.fullmatch(str(source)):
        raise Refused('source: lowercase ASCII letters, digits, . _ - (up to 32)')
    s = unicodedata.normalize('NFKC', str(source or '')).strip().lower()[:32]
    if s not in INTERNAL_SOURCES and not (source and source_skeleton(source) in INTERNAL_SKELETONS):
        return source
    if s == WORKER_INGEST_SOURCE and 'worker' in (scopes or ()):
        return source
    if who in INGEST_SOURCE_CLIENTS.get(s, ()):
        return source
    raise Refused('reserved source')


_CONFUSABLE = str.maketrans({'0': 'o', '1': 'i', '3': 'e', '4': 'a', '5': 's', '7': 't', '|': 'i', '!': 'i'})


def site_lookalike(kind):
    """True when a kind reads as site.*: its leading segments, digits mapped to the letters they resemble and other
    non-letters dropped, spell 'site' ('site2.x', 'site_.x', 's1te.x', 'si.te.x', 'site'; not 'sites.x')."""
    k = unicodedata.normalize('NFKC', str(kind or '')).lower().translate(_CONFUSABLE)
    segs = [re.sub(r'[^a-z]', '', x) for x in re.split(r'[._\-\s]+', k)]
    return any(''.join(segs[:n]) == 'site' for n in range(1, len(segs) + 1))


def emit_kind(kind, scopes):
    """An /api/emit kind as given, refused when it is site.* (or a look-alike) and the client lacks the resolve
    scope: note.site.* reads as the panel's own record (an approval, a switch flipped)."""
    if site_lookalike(kind) and 'resolve' not in (scopes or ()):
        raise Refused("kind 'site.*' needs the resolve scope")
    return kind
_LAST_SWEEP = [0.0]


def touch(c, tid):
    """A chat is discussing this thread: stamp it, and bring it back if it was in the old bin."""
    c.execute("""UPDATE threads SET last_seen = ?, old_since = NULL,
                 status = CASE WHEN status = 'old' THEN 'open' ELSE status END WHERE id = ?""", (now(), tid))


def age_sweep(c, force=False):
    """Move stale open threads to the old bin and purge expired ones. Runs at most hourly per process."""
    t = now()
    if not force and t - _LAST_SWEEP[0] < 3600:
        return None
    _LAST_SWEEP[0] = t
    quiet = ','.join('?' * len(QUIET_SOURCES))
    stale = [r['id'] for r in c.execute(f'''
        SELECT t.id FROM threads t WHERE t.status = 'open'
          AND COALESCE(NULLIF(MAX(COALESCE(t.last_seen, 0),
                COALESCE((SELECT MAX(e.created) FROM entries e WHERE e.thread_id = t.id
                          AND e.source NOT IN ({quiet})), 0)), 0), t.created) < ?
          AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.thread_id = t.id
                          AND j.status NOT IN ('done','failed','declined','cancelled','resolved'))''',
        (*QUIET_SOURCES, t - STALE_DAYS * 86400))]
    for tid in stale:
        c.execute("UPDATE threads SET status = 'old', old_since = ? WHERE id = ?", (t, tid))
        emit(c, 'hub', 'thread.aged', tid, {'stale_days': STALE_DAYS})
    expired = [r['id'] for r in c.execute("SELECT id FROM threads WHERE status = 'old' AND old_since < ?",
                                          (t - OLD_RETENTION_DAYS * 86400,))]
    purged = [tid for tid in expired if purge_thread(c, tid, 'retention')]
    return {'aged': stale, 'purged': purged}


# PWH_PURGED_DIR, else next to the database when only PWH_DB is set (as before 1.17), else <data_dir>/purged
PURGED_DIR = os.environ['PWH_PURGED_DIR'] if 'PWH_PURGED_DIR' in os.environ else (
    os.path.join(os.path.dirname(DB_PATH), 'purged') if 'PWH_DB' in os.environ and 'PWH_DATA_DIR' not in os.environ
    else os.path.join(hubconf.DATA_DIR, 'purged'))
ARCHIVE_INBOX = hubconf.env('PWH_ARCHIVE_INBOX', 'paths.archive_inbox', '')     # '' = no readable page is dropped


def _write_atomic(path, data: bytes):
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)


def export_thread(c, tid):
    """Write a thread's whole history before it is deleted: JSON in PURGED_DIR (restorable), and a
Raises on failure."""
    import html as _h
    t = c.execute('SELECT * FROM threads WHERE id = ?', (tid,)).fetchone()
    ents = c.execute('SELECT id, source, ref, text, created FROM entries WHERE thread_id = ? ORDER BY id', (tid,)).fetchall()
    jobs = c.execute('SELECT id, skill, goal, status FROM jobs WHERE thread_id = ? ORDER BY id', (tid,)).fetchall()
    tk = set(t.keys())
    data = {'exported': iso(now()), 'thread': {k: (iso(t[k]) if k in ('created', 'updated', 'last_seen', 'old_since') and t[k] else t[k])
                                               for k in ('id', 'title', 'summary', 'area', 'status', 'created', 'updated', 'last_seen', 'old_since') if k in tk},
            'entries': [dict(id=e['id'], source=e['source'], ref=e['ref'], at=iso(e['created']), text=e['text']) for e in ents],
            'jobs': [dict(j) for j in jobs]}
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d')
    os.makedirs(PURGED_DIR, exist_ok=True)
    _write_atomic(os.path.join(PURGED_DIR, f'thread-{tid}-{stamp}.json'), json.dumps(data, indent=1).encode())
    if ARCHIVE_INBOX and os.path.isdir(ARCHIVE_INBOX):
        rows = ''.join(f'<article><h3>{_h.escape(e["at"] or "")} · {_h.escape(e["source"] or "")}</h3><pre>{_h.escape(e["text"])}</pre></article>'
                       for e in data['entries'])
        page = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>PW Hub #{tid}: {_h.escape(t["title"])}</title>'
                '<meta name="viewport" content="width=device-width,initial-scale=1"><style>body{background:#111;color:#ddd;font:15px/1.5 system-ui;'
                'max-width:860px;margin:2rem auto;padding:0 1rem}h1{font-size:1.4rem}h3{font-size:.85rem;color:#999;margin:1.4rem 0 .3rem}'
                'pre{white-space:pre-wrap;background:#1b1b1b;padding:.8rem;border-radius:6px;margin:0}</style></head><body>'
                f'<h1>PW Hub thread #{tid}: {_h.escape(t["title"])}</h1><p>{_h.escape(t["summary"] or "")}</p>'
                f'<p><small>created {_h.escape(data["thread"].get("created") or "")} · last discussed {_h.escape(data["thread"].get("last_seen") or "")}'
                f' · binned {_h.escape(data["thread"].get("old_since") or "")} · exported {_h.escape(data["exported"])}</small></p>{rows}</body></html>')
        name = f'pw-hub-thread-{tid}-{stamp}'
        meta = {'title': f'PW Hub thread #{tid}: {t["title"]}', 'src': f'pw-hub://thread/{tid}',
                'tags': ['pw-hub', 'old-bin'], 'note': (t['summary'] or '')[:4000]}
        _write_atomic(os.path.join(ARCHIVE_INBOX, name + '.json'), json.dumps(meta).encode())
        _write_atomic(os.path.join(ARCHIVE_INBOX, name + '.html'), page.encode())
    return data


def purge_thread(c, tid, reason):
    """Export, then delete a thread for good. Returns False (and deletes nothing) if the export fails."""
    try:
        export_thread(c, tid)
    except Exception as e:                                # noqa: BLE001 - any failure means keep it
        emit(c, 'hub', 'thread.purge_failed', tid, {'error': str(e)[:300]})
        return False
    c.execute('DELETE FROM vectors WHERE entry_id IN (SELECT id FROM entries WHERE thread_id = ?)', (tid,))
    c.execute('DELETE FROM entries WHERE thread_id = ?', (tid,))
    c.execute('UPDATE jobs SET thread_id = NULL WHERE thread_id = ?', (tid,))
    for tbl in ('infra_claims', 'infra_ledger'):
        try:
            c.execute(f'UPDATE {tbl} SET thread_id = NULL WHERE thread_id = ?', (tid,))
        except sqlite3.OperationalError:
            pass
    c.execute('DELETE FROM thread_tags WHERE thread_id = ?', (tid,))     # its [Tags] are free again
    c.execute("UPDATE chats SET thread_id = NULL, routed_by = NULL, state = 'unrouted', review_reason = NULL, retag = 0 "
              'WHERE thread_id = ?', (tid,))                         # the next sync files them again (Misc for its tags)
    c.execute('DELETE FROM threads WHERE id = ?', (tid,))
    emit(c, 'hub', 'thread.purged', tid, {'reason': reason})
    return True


def bin_view(r):
    """old_since / purge_after for an old thread row, else {}."""
    if r['status'] != 'old' or not r['old_since']:
        return {}
    return {'old_since': iso(r['old_since']), 'purge_after': iso(r['old_since'] + OLD_RETENTION_DAYS * 86400)}


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def now() -> float:
    return time.time()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds') if t else None


def iso_exact(t):
    """iso() keeping sub-seconds when there are any (a credit reading's time: spend in the same second counts once)."""
    return iso(t) if not t or t == int(t) else datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='microseconds')


class Refused(Exception):
    pass


def clean(text, field, limit=MAX_TEXT) -> str:
    text = (text or '').strip()
    if not text:
        raise Refused(f'{field} is empty')
    if len(text) > limit:
        raise Refused(f'{field} is longer than {limit} characters')
    return text


def emit(c, actor, kind, ref=None, body=None):
    c.execute('INSERT INTO events (created, actor, kind, ref, body) VALUES (?,?,?,?,?)',
              (now(), actor, kind, None if ref is None else str(ref), json.dumps(body or {}, separators=(',', ':'))))


def client_by_token(tok: str):
    if not tok:
        return None
    with db() as c:
        r = c.execute('SELECT name, scopes FROM clients WHERE token_hash = ?', (sha(tok),)).fetchone()
    return {'name': r['name'], 'scopes': set(r['scopes'].split(','))} if r else None


def need(scope):
    cl = CLIENT.get()
    if not cl or scope not in cl['scopes']:
        raise Refused(f'this client lacks the {scope!r} scope')
    return cl['name']
