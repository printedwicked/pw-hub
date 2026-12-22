#!/usr/bin/env python3
"""
PW Hub token records and context rollups: per-turn token counts per job (model ids and tool names only, never text) from the worker's heartbeats and the console agent's spend reports; the context % against the model's window (one table, CONTEXT_WINDOWS), compactions with the context before and after, tokens per worker per day, all pruned after 30 days.
"""
import json, re, time

# ---------------------------------------------------------------- the one table of context windows (tokens)
# Update here. Longest matching prefix wins; a model id ending in [1m] (Claude Code's 1M-context variants, e.g.
# "claude-sonnet-4-5[1m]") is 1,000,000 whatever its prefix says. Anything not listed gets DEFAULT_WINDOW.
# --output-format json`, modelUsage.<model>.contextWindow). A Claude Code job's own reported window, when the
# worker sends it, wins over this table for that job.
CONTEXT_WINDOWS = {
    'claude-opus-5-5': 1_000_000,
    'claude-sonnet-5-5': 1_000_000,
    'claude-haiku-5-5': 1_000_000,
}
DEFAULT_WINDOW = 200_000
ONE_M_SUFFIX = '[1m]'

DEFAULT_COMPACT_PCT = 40.0         # setting context_compact_pct: "needs compaction" (amber)
DEFAULT_CRITICAL_PCT = 80.0        # setting context_critical_pct: "critical, compact now" (red)

KEEP_DAYS = 30
MAX_PER_CALL = 400                 # records in one heartbeat / spend / finish (the worker sends at most 150 a beat
                                   # and at most this many with a finish); more in one call fold into one record
MAX_FOLD = 2000                    # records past MAX_PER_CALL that are folded; anything past this is refused
MAX_ROWS_PER_JOB = 4000            # rows kept per job; later records fold into its `overflow` row (totals stay exact)
MAX_COMPACT_ROWS = 200             # compaction rows per job (past the turn cap too); later points count in the rollup only
OVERFLOW = 2                       # job_turns.fix: 1 = an end-of-run output fix, 2 = the overflow row (records past the cap)
MAX_COMPACTIONS = 24               # compaction points kept in a job's rollup
MAX_TOKENS = 50_000_000            # one record's token counts are clamped here
PRUNE_EVERY_S = 3600

K_RE = re.compile(r'[A-Za-z0-9:._-]{1,64}')
MODEL_RE = re.compile(r'[A-Za-z0-9._:\[\]-]{1,80}')
TOOL_RE = re.compile(r'[A-Za-z0-9_.:-]{1,64}')
TRIGGERS = ('auto', 'manual', 'hub')

SCHEMA = """
CREATE TABLE IF NOT EXISTS job_turns (
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, k TEXT NOT NULL, ts REAL NOT NULL, worker TEXT NOT NULL,
  model TEXT, inp INTEGER NOT NULL DEFAULT 0, cw INTEGER NOT NULL DEFAULT 0, cr INTEGER NOT NULL DEFAULT 0,
  out INTEGER NOT NULL DEFAULT 0, n INTEGER NOT NULL DEFAULT 1, sub INTEGER NOT NULL DEFAULT 0, tools TEXT,
  compact TEXT, ctx INTEGER, usd REAL, fix INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS job_turns_k ON job_turns(job_id, k);
CREATE INDEX IF NOT EXISTS job_turns_created ON job_turns(created);
CREATE TABLE IF NOT EXISTS job_ctx (
  job_id INTEGER PRIMARY KEY, worker TEXT, model TEXT, win INTEGER, win_src TEXT,
  turns INTEGER NOT NULL DEFAULT 0, tin INTEGER NOT NULL DEFAULT 0, tcw INTEGER NOT NULL DEFAULT 0,
  tcr INTEGER NOT NULL DEFAULT 0, tout INTEGER NOT NULL DEFAULT 0, usd REAL,
  ctx INTEGER, ctx_ts REAL, peak INTEGER NOT NULL DEFAULT 0,
  cross_compact INTEGER NOT NULL DEFAULT 0, cross_critical INTEGER NOT NULL DEFAULT 0, compact_at REAL, critical_at REAL,
  compactions TEXT, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS job_ctx_updated ON job_ctx(updated);
CREATE TABLE IF NOT EXISTS job_turn_keys (
  job_id INTEGER NOT NULL, k TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY (job_id, k));
CREATE INDEX IF NOT EXISTS job_turn_keys_created ON job_turn_keys(created);
CREATE TABLE IF NOT EXISTS token_days (
  day TEXT NOT NULL, worker TEXT NOT NULL, inp INTEGER NOT NULL DEFAULT 0, cw INTEGER NOT NULL DEFAULT 0,
  cr INTEGER NOT NULL DEFAULT 0, out INTEGER NOT NULL DEFAULT 0, turns INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, worker));
"""
_LAST_PRUNE = {}


def migrate(c):
    c.executescript(SCHEMA)


def window_for(model):
    """The context window of a model id, from CONTEXT_WINDOWS (see the note above it)."""
    m = str(model or '').strip().lower()
    if m.endswith(ONE_M_SUFFIX):
        return 1_000_000
    best = max((k for k in CONTEXT_WINDOWS if m.startswith(k)), key=len, default=None)
    return CONTEXT_WINDOWS[best] if best else DEFAULT_WINDOW


def limits_payload(compact_pct, critical_pct):
    """What a worker needs to act on the thresholds (the claim carries it): the two settings and the window table."""
    return {'compact_pct': compact_pct, 'critical_pct': critical_pct, 'windows': dict(CONTEXT_WINDOWS),
            'default_window': DEFAULT_WINDOW, 'one_m_suffix': ONE_M_SUFFIX}


def _int(v):
    if isinstance(v, bool):
        return 0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    if f != f or f < 0:  # noqa: PLR0124  NaN guard: NaN is the only float not equal to itself
        return 0
    return int(min(f, MAX_TOKENS))


def clean_rec(x, t_now):
    """One record as stored, or None when it is not one. Only numbers, a model id and tool names get through."""
    if not isinstance(x, dict):
        return None
    k = str(x.get('k') or '')
    if not K_RE.fullmatch(k):
        return None
    try:
        ts = float(x.get('ts'))
    except (TypeError, ValueError):
        return None
    if ts != ts or not (t_now - (KEEP_DAYS + 10) * 86400 < ts <= t_now + 300):  # noqa: PLR0124  NaN guard
        return None
    model = str(x.get('model') or '')
    model = model if MODEL_RE.fullmatch(model) else None
    tools = []
    for name in (x.get('tools') or [])[:12] if isinstance(x.get('tools'), list) else []:
        name = str(name)[:64]
        if TOOL_RE.fullmatch(name) and name not in tools:
            tools.append(name)
    cp = None
    if isinstance(x.get('compact'), dict):
        y = x['compact']
        cp = {'trigger': y.get('trigger') if y.get('trigger') in TRIGGERS else 'auto',
              'pre': _int(y.get('pre')) or None, 'post': _int(y.get('post')) or None}
    ctx = x.get('ctx')
    usd = x.get('usd')
    try:
        usd = round(float(usd), 6) if usd is not None and 0 <= float(usd) < 1000 else None
    except (TypeError, ValueError):
        usd = None
    fix = 1 if x.get('fix') and not cp else 0
    tok = [_int(x.get(a)) for a in ('in', 'cw', 'cr', 'out')]
    marker = bool(cp) and not any(tok)       # a compaction point with no call of its own (Claude Code's): not a turn
    return {'k': k, 'ts': ts, 'model': model, 'inp': tok[0], 'cw': tok[1], 'cr': tok[2],
            'out': tok[3], 'n': 0 if (fix or marker) else max(1, min(100000, _int(x.get('n')) or 1)),
            'sub': 1 if (x.get('sub') or fix) else 0, 'tools': [] if fix else tools, 'compact': cp,
            'ctx': _int(ctx) if ctx is not None and not fix else None, 'usd': usd, 'fix': fix}


def _rollup_row(c, jid):
    r = c.execute('SELECT * FROM job_ctx WHERE job_id = ?', (jid,)).fetchone()
    if not r:
        return {'job_id': jid, 'worker': None, 'model': None, 'win': None, 'win_src': None, 'turns': 0, 'tin': 0, 'tcw': 0,
                'tcr': 0, 'tout': 0, 'usd': None, 'ctx': None, 'ctx_ts': None, 'peak': 0, 'cross_compact': 0,
                'cross_critical': 0, 'compact_at': None, 'critical_at': None, 'compactions': [], 'updated': 0}
    R = dict(r)
    try:
        R['compactions'] = json.loads(R['compactions'] or '[]')
    except ValueError:
        R['compactions'] = []
    return R


def _save(c, R):
    cols = ('job_id', 'worker', 'model', 'win', 'win_src', 'turns', 'tin', 'tcw', 'tcr', 'tout', 'usd', 'ctx', 'ctx_ts',
            'peak', 'cross_compact', 'cross_critical', 'compact_at', 'critical_at', 'compactions', 'updated')
    vals = [json.dumps(R['compactions'][-MAX_COMPACTIONS:], separators=(',', ':')) if k == 'compactions' else R[k]
            for k in cols]
    c.execute(f"INSERT OR REPLACE INTO job_ctx({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)


def _set_window(R, window=None):
    if window:
        R['win'], R['win_src'] = window, 'worker'
    elif R.get('win_src') != 'worker':
        R['win'], R['win_src'] = window_for(R.get('model')), 'table'


def pick_window(windows, model):
    """The reported window ({model: tokens}, Claude Code's own) of the job's MAIN model, never another model's (a
    sub-agent on a smaller model must not set the job's window). None when that model is not in it."""
    if not isinstance(windows, dict) or not model:
        return None
    w = windows.get(model)
    try:
        w = int(w)
    except (TypeError, ValueError):
        return None
    return w if 1000 <= w <= 10_000_000 else None


def _apply(c, R, rec, worker, day_of, compact_pct, critical_pct):
    R['turns'] += rec['n']
    R['tin'] += rec['inp']
    R['tcw'] += rec['cw']
    R['tcr'] += rec['cr']
    R['tout'] += rec['out']
    if rec['usd'] is not None:
        R['usd'] = round((R['usd'] or 0) + rec['usd'], 6)
    tok = rec['inp'] + rec['cw'] + rec['cr'] + rec['out']
    if tok or rec['n']:
        c.execute('''INSERT INTO token_days(day, worker, inp, cw, cr, out, turns) VALUES(?,?,?,?,?,?,?)
                     ON CONFLICT(day, worker) DO UPDATE SET inp=inp+excluded.inp, cw=cw+excluded.cw, cr=cr+excluded.cr,
                     out=out+excluded.out, turns=turns+excluded.turns''',
                  (day_of(rec['ts']), worker, rec['inp'], rec['cw'], rec['cr'], rec['out'], rec['n']))
    if rec['compact']:
        cp = rec['compact']
        # whose context it was: a sub-agent's compaction (Claude Code, in a sub-agent transcript) or the job's own; the
        # hub's own condense (the console agent) is a side call (sub) that compacts the job's main conversation
        of_sub = rec['sub'] if cp['trigger'] != 'hub' else 0
        R['compactions'].append({'at': rec['ts'], 'trigger': cp['trigger'], 'sub': of_sub,
                                 'pre': cp['pre'] if cp['pre'] else (None if of_sub else R['ctx']), 'post': cp['post']})
        R['compactions'] = R['compactions'][-MAX_COMPACTIONS:]
        return
    if rec['sub']:
        return
    val = rec['ctx'] if rec['ctx'] is not None else rec['inp'] + rec['cw'] + rec['cr']
    if rec['model'] and (R['ctx_ts'] is None or rec['ts'] >= R['ctx_ts']):
        if R['model'] and rec['model'] != R['model'] and R.get('win_src') == 'worker':
            R['win_src'] = None              # the reported window was the old model's
        R['model'] = rec['model']
        _set_window(R)
    win = R['win'] or window_for(R['model'])
    if R['ctx_ts'] is None or rec['ts'] >= R['ctx_ts']:
        before = (R['ctx'] or 0) * 100.0 / win
        after = val * 100.0 / win
        if before < compact_pct <= after:
            R['cross_compact'] += 1
            R['compact_at'] = rec['ts']
        if before < critical_pct <= after:
            R['cross_critical'] += 1
            R['critical_at'] = rec['ts']
        R['ctx'], R['ctx_ts'] = val, rec['ts']
    R['peak'] = max(R['peak'] or 0, val)
    for cp in R['compactions']:              # the first main turn after a compaction is its "after"
        if not cp.get('sub') and cp.get('post') is None and cp['at'] <= rec['ts']:
            cp['post'] = val


def _taken(c, jid, k):
    """True when the job already has the record `k`: as a row, or folded into another (job_turn_keys)."""
    return bool(c.execute('SELECT 1 FROM job_turns WHERE job_id = ? AND k = ?', (jid, k)).fetchone()
                or c.execute('SELECT 1 FROM job_turn_keys WHERE job_id = ? AND k = ?', (jid, k)).fetchone())


def _fold_one(recs):
    """One stored-shape record summing cleaned records (the part of one call past MAX_PER_CALL). Its context is the
    latest main-thread turn's among them; with none it is a side record (sub). Compaction points in it count no
    tokens and are not kept as points. The key stands for the keys it took, so the same part resent is the same key."""
    import hashlib
    main = [y for y in recs if not y['sub'] and not y['fix'] and not y['compact']]
    last = max(main, key=lambda y: y['ts']) if main else None
    usd = [y['usd'] for y in recs if y['usd'] is not None]
    keys = ','.join(sorted(y['k'] for y in recs))
    return {'k': 'x:' + hashlib.sha1(keys.encode()).hexdigest()[:20], 'ts': max(y['ts'] for y in recs),
            'model': (last or max(recs, key=lambda y: y['ts']))['model'],
            'inp': sum(y['inp'] for y in recs), 'cw': sum(y['cw'] for y in recs), 'cr': sum(y['cr'] for y in recs),
            'out': sum(y['out'] for y in recs), 'n': min(100000, sum(y['n'] for y in recs)),
            'sub': 0 if last else 1, 'tools': [], 'compact': None,
            'ctx': (last['ctx'] if last['ctx'] is not None else last['inp'] + last['cw'] + last['cr']) if last else None,
            'usd': round(sum(usd), 6) if usd else None, 'fix': 0}


def ingest(c, jid, worker, recs, day_of, compact_pct=DEFAULT_COMPACT_PCT, critical_pct=DEFAULT_CRITICAL_PCT,
           windows=None, main_model=None, t_now=None):
    """Store a job's records (duplicates by key are ignored: a worker resends after a failed beat) and update its
    rollup and the day totals. `windows`: Claude Code's own reported windows {model: tokens}; only the job's main model's
    is used (`main_model` as the worker saw it, else the rollup's). Returns counts."""
    t_now = t_now or time.time()
    recs = recs or []
    got = [y for y in (clean_rec(x, t_now) for x in recs[:MAX_PER_CALL]) if y]
    bad = min(len(recs), MAX_PER_CALL) - len(got)
    if len(recs) > MAX_PER_CALL:               # never sliced away unseen: the rest folds into one record (its keys kept)
        more = [y for y in (clean_rec(x, t_now) for x in recs[MAX_PER_CALL:MAX_PER_CALL + MAX_FOLD]) if y]
        bad += min(len(recs) - MAX_PER_CALL, MAX_FOLD) - len(more) + max(0, len(recs) - MAX_PER_CALL - MAX_FOLD)
        seen, fresh = {y['k'] for y in got}, []
        for y in more:
            if y['k'] not in seen and not _taken(c, jid, y['k']):
                seen.add(y['k'])
                fresh.append(y)
        if fresh:
            g = _fold_one(fresh)
            if g['n'] or g['inp'] or g['cw'] or g['cr'] or g['out']:
                got.append(g)
            c.executemany('INSERT OR IGNORE INTO job_turn_keys(job_id, k, created) VALUES(?,?,?)',
                          [(jid, y['k'], t_now) for y in fresh])
    R = _rollup_row(c, jid)
    R['worker'] = worker
    if main_model and MODEL_RE.fullmatch(str(main_model)) and not R['model']:
        R['model'] = str(main_model)
    w = pick_window(windows, R['model'])
    if w:
        _set_window(R, w)
    stored = dup = 0
    rows = c.execute('SELECT COUNT(*) n FROM job_turns WHERE job_id = ?', (jid,)).fetchone()[0]
    cps = c.execute('SELECT COUNT(*) n FROM job_turns WHERE job_id = ? AND compact IS NOT NULL', (jid,)).fetchone()[0]
    for rec in sorted(got, key=lambda y: y['ts']):
        if _taken(c, jid, rec['k']):
            dup += 1
            continue
        if rec['compact'] and cps >= MAX_COMPACT_ROWS and not (rec['inp'] or rec['cw'] or rec['cr'] or rec['out']):
            _apply(c, R, rec, worker, day_of, compact_pct, critical_pct)     # the rollup still sees it, no row
            c.execute('INSERT OR IGNORE INTO job_turn_keys(job_id, k, created) VALUES(?,?,?)', (jid, rec['k'], t_now))
            stored += 1
            continue
        if rows < MAX_ROWS_PER_JOB - 1 or (rec['compact'] and cps < MAX_COMPACT_ROWS) or rec['fix']:
            c.execute('''INSERT INTO job_turns(job_id, k, ts, worker, model, inp, cw, cr, out, n, sub, tools, compact, ctx,
                         usd, fix, created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (jid, rec['k'], rec['ts'], worker, rec['model'], rec['inp'], rec['cw'], rec['cr'], rec['out'], rec['n'],
                       rec['sub'], json.dumps(rec['tools']) if rec['tools'] else None,
                       json.dumps(rec['compact'], separators=(',', ':')) if rec['compact'] else None, rec['ctx'], rec['usd'],
                       rec['fix'], t_now))
            rows += 1
            cps += 1 if rec['compact'] else 0
        else:
            # past the per-job cap: one `overflow` row (fix = OVERFLOW: the waterfall counts it in the total, never draws
            # it as a turn) carries the rest; each record's key goes to job_turn_keys, so a resent one is a duplicate
            c.execute('INSERT OR IGNORE INTO job_turn_keys(job_id, k, created) VALUES(?,?,?)', (jid, rec['k'], t_now))
            c.execute('''INSERT INTO job_turns(job_id, k, ts, worker, model, inp, cw, cr, out, n, sub, fix, created)
                         VALUES(?, 'overflow', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                         ON CONFLICT(job_id, k) DO UPDATE SET ts=MAX(ts, excluded.ts), inp=inp+excluded.inp,
                         cw=cw+excluded.cw, cr=cr+excluded.cr, out=out+excluded.out, n=n+excluded.n''',
                      (jid, rec['ts'], worker, rec['model'], rec['inp'], rec['cw'], rec['cr'], rec['out'], rec['n'], OVERFLOW,
                       t_now))
        _apply(c, R, rec, worker, day_of, compact_pct, critical_pct)
        stored += 1
    if not w:                                # the first records named the main model: its window now
        w = pick_window(windows, R['model'])
        if w:
            _set_window(R, w)
    if stored or w:
        R['updated'] = t_now
        _save(c, R)
    prune(c, t_now)
    return {'stored': stored, 'dup': dup, 'refused': bad}


def prune(c, t_now=None, force=False):
    """Records, rollups and day totals older than KEEP_DAYS go (at most hourly per database file)."""
    t_now = t_now or time.time()
    try:
        key = c.execute('PRAGMA database_list').fetchone()[2] or ':memory:'
    except Exception:                          # noqa: BLE001 - a connection that can't say: one shared throttle
        key = '?'

    if not force and t_now - _LAST_PRUNE.get(key, 0) < PRUNE_EVERY_S:
        return None
    _LAST_PRUNE[key] = t_now
    cut = t_now - KEEP_DAYS * 86400
    a = c.execute('DELETE FROM job_turns WHERE created < ?', (cut,)).rowcount
    c.execute('DELETE FROM job_turn_keys WHERE created < ?', (cut,))
    b = c.execute('DELETE FROM job_ctx WHERE updated < ?', (cut,)).rowcount
    d = c.execute('DELETE FROM token_days WHERE day < ?', (time.strftime('%Y-%m-%d', time.gmtime(cut - 2 * 86400)),)).rowcount
    return {'turns': a, 'rollups': b, 'days': d}


def state_of(pct, compact_pct, critical_pct):
    if pct is None:
        return None
    return 'critical' if pct >= critical_pct else 'compact' if pct >= compact_pct else 'ok'


def _pct(tok, win):
    return None if tok is None or not win else round(tok * 100.0 / win, 1)


def view(R, compact_pct, critical_pct, iso):
    """The light rollup on a job (job lists, the summary, job_status): no per-turn data."""
    win = R['win'] or window_for(R['model'])
    pct = _pct(R['ctx'], win)
    cps = []
    for cp in (R['compactions'] if isinstance(R['compactions'], list) else [])[-MAX_COMPACTIONS:]:
        cps.append({'at': iso(cp.get('at')), 'trigger': cp.get('trigger'), 'sub': bool(cp.get('sub')),
                    'pre': cp.get('pre'), 'post': cp.get('post'),
                    'pre_pct': None if cp.get('sub') else _pct(cp.get('pre'), win),
                    'post_pct': None if cp.get('sub') else _pct(cp.get('post'), win)})
    total = R['tin'] + R['tcw'] + R['tcr'] + R['tout']
    return {'model': R['model'], 'window': win, 'window_src': R['win_src'] or 'table', 'ctx': R['ctx'], 'pct': pct,
            'peak_pct': _pct(R['peak'] or None, win), 'state': state_of(pct, compact_pct, critical_pct),
            'turns': R['turns'], 'in': R['tin'], 'cw': R['tcw'], 'cr': R['tcr'], 'out': R['tout'], 'total': total,
            'usd': R['usd'], 'crossed': {'compact': R['cross_compact'], 'critical': R['cross_critical']},
            'compactions': cps, 'updated': iso(R['updated'])}


def views_for(c, ids, compact_pct, critical_pct, iso):
    """{job_id: view} for the jobs that have a rollup (one query)."""
    ids = sorted({int(i) for i in ids if i is not None})
    out = {}
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for r in c.execute(f"SELECT * FROM job_ctx WHERE job_id IN ({','.join('?' * len(part))})", part):
            R = dict(r)
            try:
                R['compactions'] = json.loads(R['compactions'] or '[]')
            except ValueError:
                R['compactions'] = []
            out[R['job_id']] = view(R, compact_pct, critical_pct, iso)
    return out


COLS = ['ts', 'model', 'in', 'cw', 'cr', 'out', 'n', 'sub', 'tools', 'compact', 'ctx', 'usd', 'fix']


def turns_of(c, jid, limit=1500):
    """A job's newest `limit` records, oldest first, as compact rows (COLS); `model` is an index into `models`.
    `base` / `base_usd`: the tokens and dollars of the older records left out, where a running total starts."""
    rows = c.execute('SELECT * FROM job_turns WHERE job_id = ? ORDER BY ts, id', (jid,)).fetchall()
    total = len(rows)
    cut = rows[:max(0, total - limit)]
    rows = rows[-limit:]
    base = sum(r['inp'] + r['cw'] + r['cr'] + r['out'] for r in cut)      # the omitted (older) rows: a running total
    base_usd = round(sum(r['usd'] or 0 for r in cut), 6)                  # starts from them
    models, out = [], []
    for r in rows:
        m = r['model'] or ''
        if m not in models:
            models.append(m)
        try:
            tools = json.loads(r['tools']) if r['tools'] else []
            cp = json.loads(r['compact']) if r['compact'] else None
        except ValueError:
            tools, cp = [], None
        out.append([round(r['ts'], 1), models.index(m), r['inp'], r['cw'], r['cr'], r['out'], r['n'], r['sub'],
                    tools, cp, r['ctx'], r['usd'], r['fix']])
    return {'cols': COLS, 'models': models, 'rows': out, 'total_rows': total, 'shown': len(out),
            'overflow': any(r['k'] == 'overflow' for r in rows), 'base': base, 'base_usd': base_usd}


def fmt_k(n):
    n = n or 0
    return f'{n / 1e6:.2f}M' if n >= 1e6 else f'{n / 1e3:.1f}k' if n >= 1000 else str(n)


def waterfall_text(v, turns, hhmm, last=40):
    """job_status's plain-text waterfall: one line per record (the last `last`), then the totals."""
    if not v:
        return 'no token records for this job'
    lines = [(f"context {v['pct']}% of {fmt_k(v['window'])} ({v['state']}) · peak {v['peak_pct']}%" if v['pct'] is not None
              else f"no main-thread turn yet (window {fmt_k(v['window'])})") + f" · {v['turns']} turns · "
             f"{fmt_k(v['total'])} tokens (in {fmt_k(v['in'])} · cache write {fmt_k(v['cw'])} · cache read {fmt_k(v['cr'])} · "
             f"out {fmt_k(v['out'])})" + (f" · ${v['usd']:.4f}" if v.get('usd') else '')]
    for cp in v['compactions']:
        if not cp['sub']:
            lines.append(f"compaction ({cp['trigger']}) at {cp['at']}: {cp['pre_pct']}% -> {cp['post_pct']}%")
    rows = turns['rows'][-last:]
    if len(turns['rows']) > last or turns['total_rows'] > len(turns['rows']):
        lines.append(f"last {len(rows)} of {turns['total_rows']} records:")
    run = turns.get('base') or 0             # the records turns_of left out (older than its newest `limit`)
    for r in turns['rows'][:len(turns['rows']) - len(rows)]:
        run += r[2] + r[3] + r[4] + r[5]
    for r in rows:
        ts, mi, i, cw, cr, o, n, sub, tools, cp, ctx = r[:11]
        run += i + cw + cr + o
        model = turns['models'][mi] if mi < len(turns['models']) else ''
        if r[12] == OVERFLOW:
            lines.append(f"{hhmm(ts)} + {n} turns past the {MAX_ROWS_PER_JOB}-record cap: in {fmt_k(i)} cw {fmt_k(cw)} "
                         f"cr {fmt_k(cr)} out {fmt_k(o)} · total {fmt_k(run)}")
            continue
        if r[12]:
            lines.append(f"{hhmm(ts)} + {fmt_k(o)} output tokens in Claude Code's end-of-run totals (not in its transcript) "
                         f"· total {fmt_k(run)}")
            continue
        if cp:
            lines.append(f"{hhmm(ts)} -- compaction ({cp.get('trigger')}){' in a sub-agent' if sub else ''} --")
            continue
        lines.append(f"{hhmm(ts)} {model.replace('claude-', '')}{' sub' if sub else ''}{f' x{n}' if n > 1 else ''} "
                     f"in {fmt_k(i)} cw {fmt_k(cw)} cr {fmt_k(cr)} out {fmt_k(o)} · total {fmt_k(run)}"
                     + (f" [{', '.join(tools)}]" if tools else ''))
    return '\n'.join(lines)


def days_view(c, keys):
    """Tokens per worker per day for the given day keys (oldest first): {worker: [[fresh (in + cache write), cache
    read, out], ...]} aligned with `keys`."""
    if not keys:
        return {}
    out = {}
    for r in c.execute(f"SELECT * FROM token_days WHERE day IN ({','.join('?' * len(keys))})", list(keys)):
        row = out.setdefault(r['worker'], [[0, 0, 0] for _ in keys])
        row[keys.index(r['day'])] = [r['inp'] + r['cw'], r['cr'], r['out']]
    return out


def crossed_since(c, t0, compact_pct=DEFAULT_COMPACT_PCT, critical_pct=DEFAULT_CRITICAL_PCT):
    """Jobs past each threshold since t0: a crossing since then (past critical is past compact too), or a main turn
    since then with the context at or over it (a job already over it before t0 that still is)."""
    pct = f'CAST(ctx AS REAL) * 100.0 / COALESCE(NULLIF(win, 0), {DEFAULT_WINDOW})'
    a = c.execute('SELECT COUNT(*) FROM job_ctx WHERE compact_at >= ? OR critical_at >= ? OR (ctx_ts >= ? AND '
                  + pct + ' >= ?)', (t0, t0, t0, compact_pct)).fetchone()[0]
    b = c.execute('SELECT COUNT(*) FROM job_ctx WHERE critical_at >= ? OR (ctx_ts >= ? AND ' + pct + ' >= ?)',
                  (t0, t0, critical_pct)).fetchone()[0]
    return {'compact': a, 'critical': b}
