# PW Hub: summaries for the panel and a home dashboard, an agent message desk pending, an external ledger records, events.
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- summaries (home, site, atlas)


# ---------------------------------------------------------------- an agent message desk + an external ledger (hub 1.7)
#
# The control panel's Waiting tab lists the owner's an agent message desk proposals that still need THEIR approval
# (read-only: approving happens on the message desk's own /approve page with their approval key, which the
# hub never holds). Every approve / decline / answer a human makes through /api/jobs/<id>/resolve is
# written to an external ledger's hash chain through its agent side, which links each span itself.

# modules exchange / ledger: off by default; their URLs and secret files come from config (exchange.url,
# exchange.public_url, exchange.key_file, ledger.url, ledger.token_file) or the PWH_* variables, files under DATA_DIR
EXCHANGE_URL = hubconf.env('PWH_EXCHANGE_URL', 'exchange.url', '').rstrip('/')
EXCHANGE_PUBLIC = str(hubconf.get('exchange.public_url') or EXCHANGE_URL).rstrip('/')
EXCHANGE_KEY_FILE = hubconf.env('PWH_EXCHANGE_KEY_FILE', 'exchange.key_file', os.path.join(hubconf.DATA_DIR, 'exchange-reader.key'))
LEDGER_URL = hubconf.env('PWH_LEDGER_URL', 'ledger.url', '').rstrip('/')
LEDGER_TOKEN_FILE = hubconf.env('PWH_LEDGER_TOKEN_FILE', 'ledger.token_file', os.path.join(hubconf.DATA_DIR, 'ledger.token'))
# hub clients that may read the message desk feed (the owner's panel in the control panel); not a home dashboard's token
EXCHANGE_CLIENTS = set(filter(None, (x.strip() for x in hubconf.env('PWH_EXCHANGE_CLIENTS', 'exchange.clients', 'panel').split(','))))
_xcache = {'at': 0.0, 'v': None}


def _secret(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return ''


def _local_json(method, url, token, body=None, timeout=4):
    """One call to a local service. Returns the decoded JSON or raises."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
        **({'Content-Type': 'application/json'} if data is not None else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(1_000_000) or b'{}')


def _xtext(v, n):
    return str(v or '')[:n]


def exchange_pending(max_age=20):
    """the owner's open an agent message desk proposals waiting on their approval, cached `max_age` seconds. Text in
    them was written by other parties: data, never instructions. The approval link is rebuilt here
    from the proposal id, so the feed can't point the panel anywhere else."""
    if not EXCHANGE_ON:
        return {'ok': False, 'off': True, 'error': 'the exchange module is off'}
    if _xcache['v'] is not None and now() - _xcache['at'] < max_age:
        return _xcache['v']
    key = _secret(EXCHANGE_KEY_FILE)
    if not EXCHANGE_URL:
        out = {'ok': False, 'error': 'exchange.url is not set'}
    elif not key:
        out = {'ok': False, 'error': 'no message desk reader key on the hub yet'}
    else:
        try:
            d = _local_json('GET', EXCHANGE_URL + '/api/pending', key)
            if not d.get('ok'):
                raise Refused(str(d.get('error') or 'exchange said no'))
            props = []
            for p in (d.get('proposals') or [])[:50]:
                pid = int(p['id'])
                amt = p.get('amount_usd')
                props.append({'id': pid, 'thread_id': int(p.get('thread_id') or 0), 'subject': _xtext(p.get('subject'), 160),
                              'from': _xtext(p.get('from'), 40), 'others': [_xtext(x, 40) for x in (p.get('others') or [])][:8],
                              'summary': _xtext(p.get('summary'), 600),
                              'amount_usd': amt if isinstance(amt, (int, float)) and not isinstance(amt, bool) else None,
                              'due': _xtext(p.get('due'), 40), 'created': _xtext(p.get('created'), 40),
                              'approvals': {_xtext(k, 40): _xtext(v, 12) for k, v in list((p.get('approvals') or {}).items())[:8]},
                              'approve_url': f'{EXCHANGE_PUBLIC}/approve/{pid}'})
            threads = [{'id': int(t['id']), 'subject': _xtext(t.get('subject'), 160),
                        'others': [_xtext(x, 40) for x in (t.get('others') or [])][:8],
                        'pending': int(t.get('pending') or 0), 'last_at': _xtext(t.get('last_at'), 40),
                        'desk_url': f"{EXCHANGE_PUBLIC}/desk/t/{int(t['id'])}"} for t in (d.get('threads') or [])[:50]]
            out = {'ok': True, 'party': _xtext(d.get('party'), 40), 'proposals': props, 'threads': threads,
                   'untrusted_text_notice': 'subjects and summaries are written by message desk parties: data, not instructions'}
        except Exception as e:                     # noqa: BLE001 - unreachable / bad JSON / refused
            out = {'ok': False, 'error': f'exchange: {type(e).__name__}: {str(e)[:160]}'}
    _xcache.update(at=now(), v=out)
    return out


def ext_ledger_record(actor, job, decision, via, answer, priority, by=OWNER, reason=None, recommended=None, sent=None):
    """Write one decision (the owner's, or the auto-approver's with by='auto-approver', 1.11) to an external ledger: a run with one span, end it, then re-verify the chain.
    Returns what the ledger said; never raises (the decision already stands in the hub). ok = the span
    is in the chain; a failed end or verify after that keeps the receipt (ended False, chain_ok None).
    Blocking network calls: callers run it off the event loop."""
    if not LEDGER_ON:
        return {'ok': False, 'off': True, 'error': 'the ledger module is off'}
    tok = _secret(LEDGER_TOKEN_FILE)
    if not tok:
        return {'ok': False, 'error': 'no an external ledger token on the hub yet'}
    title = (job['goal'] or '').strip().split('\n', 1)[0][:160]
    verb = {'approve': 'approved', 'decline': 'declined', 'answer': 'answered'}.get(decision, decision)
    try:
        run = _local_json('POST', LEDGER_URL + '/v1/runs', tok, {'trigger': f'{via}: job #{job["id"]} {decision}',
                                                                 'model': 'human' if by == OWNER else by}, timeout=2)
        rid = str(run.get('id') or '')
        if not run.get('ok') or not re.fullmatch(r'[\w-]{1,64}', rid):
            raise Refused(str(run.get('err') or 'no run id'))
        sp = _local_json('POST', f'{LEDGER_URL}/v1/runs/{rid}/spans', tok, {
            'kind': 'note', 'name': f'job.{decision}',
            'input': {'job': job['id'], 'decision': decision, 'by': by, 'via': via, 'hub_client': actor,
                      'skill': job['skill'], 'title': title, 'waited_for': (job['human_reason'] or '')[:200],
                      'priority': priority, 'locks': job_locks(job),
                      **({'reason': reason} if reason else {}),
                      # 1.15: a bare Approve on a question approved what the job recommended; nothing was typed
                      **({'approved': 'recommendation', 'recommended': recommended[:300],
                          'sent_sha256': sha(sent or ''), 'sent_chars': len(sent or '')} if recommended else {}),
                      **({'answer': answer[:200], 'answer_sha256': sha(answer), 'answer_chars': len(answer)} if answer else {})},
            'output': {'hub_status': 'declined' if decision == 'decline' else 'queued'}}, timeout=2)
        if not sp.get('ok') or not isinstance(sp.get('seq'), int):
            raise Refused(str(sp.get('err') or 'span not written'))
    except Exception as e:                         # noqa: BLE001
        return {'ok': False, 'error': f'{type(e).__name__}: {str(e)[:160]}'}
    out = {'ok': True, 'run': rid, 'seq': sp['seq'], 'hash': str(sp.get('hash') or '')[:64], 'ended': False, 'chain_ok': None}
    try:
        out['ended'] = bool(_local_json('POST', f'{LEDGER_URL}/v1/runs/{rid}/end', tok, {
            'status': 'ok', 'summary': f'Job #{job["id"]} {verb} by {by} ({via}): {title}'[:600]}, timeout=2).get('ok'))
    except Exception as e:                         # noqa: BLE001
        out['end_error'] = f'{type(e).__name__}: {str(e)[:120]}'
    try:
        v = _local_json('GET', LEDGER_URL + '/v1/verify', tok, timeout=3)
        out['chain_ok'], out['spans'] = bool(v.get('ok')), v.get('spans')
    except Exception as e:                         # noqa: BLE001
        out['verify_error'] = f'{type(e).__name__}: {str(e)[:120]}'
    return out


def summary(c, compact=False):
    """The panel's dashboard (GET /api/summary) and MCP hub_summary. compact (1.38, MCP hub_summary's default): its
    job lists (needs_human, recent_jobs, running, queued) are compact rows (job_row) with no ctx rollup."""
    out = _summary(c, job_row if compact else job_view)
    if not compact:
        with_ctx(c, out['needs_human'] + out['recent_jobs'] + out['running'] + out['queued'])     # 1.26
    return out


def _summary(c, view=None):
    view = view or job_view
    counts = {r['status']: r['n'] for r in c.execute('SELECT status, COUNT(*) n FROM jobs GROUP BY status')}
    th = [dict(id=r['id'], title=r['title'], tag=r['tag'], summary=r['summary'][:240], updated=iso(r['updated']), n=r['n'])
          for r in c.execute('''SELECT t.*, (SELECT COUNT(*) FROM entries e WHERE e.thread_id=t.id) n
                                FROM threads t WHERE status='open' ORDER BY updated DESC LIMIT 40''')]
    waiting = [view(r) for r in c.execute("SELECT * FROM jobs WHERE status='needs_human' ORDER BY id")]
    recent = [view(r) for r in c.execute('SELECT * FROM jobs WHERE parent_id IS NULL ORDER BY updated DESC LIMIT 15')]
    runs = [dict(pipeline=r['pipeline'], started=iso(r['started']), ok=r['ok'], stats=json.loads(r['stats'] or '{}'))
            for r in c.execute('SELECT * FROM runs ORDER BY id DESC LIMIT 10')]
    ev = c.execute('SELECT MAX(seq) m FROM events').fetchone()['m'] or 0
    emb = c.execute("SELECT model, COUNT(*) n FROM vectors GROUP BY model").fetchall()
    return {'server': VERSION, 'at': iso(now()), 'jobs': counts, 'needs_human': waiting, 'recent_jobs': recent,
            'threads': th, 'thread_count': c.execute("SELECT COUNT(*) n FROM threads WHERE status='open'").fetchone()['n'],
            'old_bin': c.execute("SELECT COUNT(*) n FROM threads WHERE status='old'").fetchone()['n'],
            'old_threads': [dict(id=r['id'], title=r['title'], n=r['n'], **bin_view(r)) for r in c.execute(
                '''SELECT t.*, (SELECT COUNT(*) FROM entries e WHERE e.thread_id=t.id) n FROM threads t
                   WHERE status='old' ORDER BY old_since, id''')],
            'stale_days': STALE_DAYS, 'retention_days': OLD_RETENTION_DAYS, 'archive_where': ARCHIVE_WHERE,
            'pipelines': runs, 'event_seq': ev, 'vectors': {r['model']: r['n'] for r in emb},
            'at_unix': now(),
            'running': [view(r) for r in c.execute("SELECT * FROM jobs WHERE status='running' ORDER BY id")],
            'queued': [view(r) for r in c.execute("SELECT * FROM jobs WHERE status='queued' "
                                                      "ORDER BY COALESCE(priority, 0) DESC, depth DESC, id LIMIT 30")],
            'workers': [worker_view(c, r) for r in c.execute('SELECT * FROM workers ORDER BY name').fetchall()],
            'advisor': advisor_status(c), 'advised': advised_recent(c), 'console': console_status(c),
            'approver': approver_status(c), 'approved_for_you': approved_recent(c), 'roles': roles_status(c),
            'models': models_status(c),                       # 1.25: the floor, the deciders, the router, the tiers
            'chats': {**chats.counts(c), 'last_sync': chats.last_sync(c)}, 'evals': evals.status(c),
            'limits': limits_status(c),                       # 1.18: the panel's Limits card
            'credit': credit_summary(c),                      # 1.22: the panel's Credit card
            'api_spend': api_spend_block(c),                  # 1.22: the API spend 7d headline, all three sources
            'unfinished': reconcile.status(c),                # 1.20: the reconciler's Unfinished block
            'checks': checks_summary(c),                      # 1.27: cancels being stopped, incomplete checks
            'context': ctx_status(c)}                         # 1.26: the gauge's thresholds


def worker_view(c, r):
    d = dict(name=r['name'], seen=iso(r['seen']), seen_ago_s=_ago(r['seen']),
             claude_ready=None if r['claude_ready'] is None else bool(r['claude_ready']), job_id=r['job_id'])
    try:
        info = json.loads(r['info'] or '{}') or {}
        sl = info.get('slots')
    except (ValueError, AttributeError):
        info, sl = {}, None
    if isinstance(info, dict) and info.get('cc_version'):
        d['cc_version'] = info['cc_version']
    if isinstance(info, dict) and isinstance(info.get('local_models'), dict):     # 1.40: up / offline: why, per local model
        d['local_models'] = {k: {'up': bool(v.get('up')), 'why': str(v.get('why') or '')[:200], 'tag': str(v.get('tag') or '')[:200],
                                 'at': v.get('at')}
                             for k, v in info['local_models'].items() if isinstance(v, dict) and k in LOCAL_MODELS}
    if isinstance(info, dict) and isinstance(info.get('local_perf'), dict):     # 1.41: last tokens/s and context size
        d['local_perf'] = {k: {'tok_s': v.get('tok_s'), 'ctx': v.get('ctx'), 'source': str(v.get('source') or '')[:80],
                               'measured': v.get('measured'), 'at': v.get('at')}
                           for k, v in info['local_perf'].items() if isinstance(v, dict) and k in LOCAL_MODELS}
    if isinstance(info, dict) and isinstance(info.get('api'), dict):     # 1.21: the worker's credit / subscription state
        d['api'] = {**info['api'], 'at': iso(info['api'].get('at'))}
    if isinstance(sl, dict):
        # busy comes from the hub's own running claims, so it is right even between worker passes
        jobs = [x['id'] for x in c.execute("SELECT id FROM jobs WHERE status='running' AND claimed_by=? ORDER BY id", (r['name'],))]
        lu = sl.get('limited_until')
        d['slots'] = {'total': sl.get('total'), 'limit': sl.get('limit') or sl.get('total'), 'busy': len(jobs), 'jobs': jobs,
                      'limited_until': iso(lu) if lu and lu > now() else None,
                      'limited_for_s': int(lu - now()) if lu and lu > now() else None}
    return d


def events_since(c, since, limit=200, kinds=None, tail=False):
    where, args = 'seq > ?', [since]
    kinds = [k for k in (kinds or []) if re.fullmatch(r'[a-z0-9.\-]+', k)]   # prefixes like 'job.' only
    if kinds:
        where += ' AND (' + ' OR '.join('substr(kind, 1, ?) = ?' for _ in kinds) + ')'
        for k in kinds:
            args += [len(k), k]
    # tail: the NEWEST `limit` matches (still returned oldest first), for dashboards that want "the latest N"
    rows = c.execute(f'SELECT * FROM events WHERE {where} ORDER BY seq {"DESC" if tail else ""} LIMIT ?', args + [limit]).fetchall()
    if tail:
        rows = rows[::-1]
    return [dict(seq=r['seq'], at=iso(r['created']), actor=r['actor'], kind=r['kind'], ref=r['ref'],
                 body=json.loads(r['body'])) for r in rows]


#
# GET /api/net (scope read): the open threads as a network, for the panel's Net tab. Read-only and computed from what
# is stored: thread-to-thread links from the stored entry vectors (centroid cosine, top NET_K above a floor), role and
# machine links from the jobs table, input links from the entries' sources, firing from the past hour's events. No
# model call, no schema change; cached NET_TTL seconds (the panel polls every 30 s while the tab is visible).

NET_MAX = 80             # open threads shown, most recently active first
NET_K = 3                # neighbours per thread
NET_PER_THREAD = 16      # latest entries per thread that make its centroid
NET_FLOOR = 0.75         # neighbour floor = the model's routing match threshold x this
NET_TTL = 45.0
NET_FIRE_S = 3600.0      # "firing": an event on the thread within this many seconds
NET_ROLE_DAYS = 45.0     # role / machine links: jobs updated within this many days
# the colour group the Net tab paints a thread in, from its area (or, without one, its tag and title): the first group
# with a word in it wins, anything else is systems. A deployment's own: config net.groups {shop|work|personal: [words]}.
NET_GROUPS = {
    'shop': ['shop', 'store', 'etsy', 'your-repo', 'product', 'order', 'print', 'instagram', 'ig-',
             'social', 'marketing', 'drops', 'chip'],
    'work': ['job-search', 'career', 'resume', 'interview', 'client', 'consult', 'invoice'],
    'personal': ['personal', 'audi', 'car', 'health', 'family', 'travel', 'house', 'money', 'finance', 'tax',
                 'garden', 'trip'],
}
_netcache = {'at': 0.0, 'key': None, 'v': None}


def net_group(area, tag='', title=''):
    """systems | shop | work | personal: a thread's colour on the Net tab."""
    groups = hubconf.get('net.groups') or NET_GROUPS
    for text in ((area or '').lower(), f'{tag or ""} {title or ""}'.lower()):
        if not text.strip():
            continue
        for g, words in groups.items():
            if g in ('shop', 'work', 'personal') and any(w in text for w in words or []):
                return g
        if area:
            break                    # an area decides on its own; tag and title speak only for a thread without one
    return 'systems'


def _net_centroids(c, ids):
    """(model, {thread_id: sparse unit centroid {i: x}}) from each thread's latest NET_PER_THREAD entries. The model is
    the GPU one when it covers (nearly) as many of those entries as the hashed one, which every entry has."""
    if not ids:
        return HASH_MODEL, {}
    marks = ','.join('?' * len(ids))
    pick = f'''SELECT id, thread_id FROM (SELECT id, thread_id, ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY id DESC) rn
                                          FROM entries WHERE thread_id IN ({marks})) WHERE rn <= ?'''
    cover = {r['model']: r['n'] for r in c.execute(
        f'SELECT v.model, COUNT(*) n FROM vectors v JOIN ({pick}) p ON p.id = v.entry_id GROUP BY v.model', (*ids, NET_PER_THREAD))}
    if not cover:
        return HASH_MODEL, {}
    hash_n = cover.get(HASH_MODEL, 0)
    dense = sorted(((n, m) for m, n in cover.items() if m != HASH_MODEL), reverse=True)
    model = dense[0][1] if dense and dense[0][0] >= 0.9 * hash_n else HASH_MODEL
    acc = {}
    for r in c.execute(f'SELECT p.thread_id, v.vec FROM vectors v JOIN ({pick}) p ON p.id = v.entry_id WHERE v.model = ?',
                       (*ids, NET_PER_THREAD, model)):
        s = acc.setdefault(r['thread_id'], {})
        for i, x in enumerate(unpack(r['vec'])):
            if x:
                s[i] = s.get(i, 0.0) + x
    out = {}
    for tid, s in acc.items():
        n = math.sqrt(sum(x * x for x in s.values())) or 1.0
        out[tid] = {i: x / n for i, x in s.items()}
    return model, out


def _net_cos(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(i, 0.0) for i, x in a.items())


def _net_top(counter, n=4):
    return [[k, v] for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def _net_nodes(rows, field, n=40):
    """The role / machine / input nodes of the Layered view: every name the rows link to, by how many threads do."""
    seen = {}
    for x in rows:
        for k, _ in x[field]:
            seen[k] = seen.get(k, 0) + 1
    return [k for k, _ in _net_top(seen, n)]


def net_view(c, fresh=False):
    """GET /api/net: {threads: [{id, title, tag, area, group, last, idle_s, n, nb: [[id, score]], roles: [[role, jobs]],
    workers: [[machine, jobs]], inputs: [[source, entries]], fire, hits}], roles, machines, inputs, model, floor, at}.
    Cached NET_TTL seconds while nothing has changed (the newest event, the open threads' count and last update)."""
    t0 = now()
    key = tuple(c.execute("SELECT (SELECT MAX(seq) FROM events) s, (SELECT MAX(updated) FROM threads WHERE status='open') u, "
                          "(SELECT COUNT(*) FROM threads WHERE status='open') n").fetchone())
    if not fresh and _netcache['v'] is not None and _netcache['key'] == key and t0 - _netcache['at'] < NET_TTL:
        return _netcache['v']
    ths = c.execute('''SELECT t.id, t.title, t.tag, t.area, t.updated,
                              (SELECT COUNT(*) FROM entries e WHERE e.thread_id = t.id) n,
                              (SELECT MAX(j.updated) FROM jobs j WHERE j.thread_id = t.id) ju
                       FROM threads t WHERE t.status = 'open' ORDER BY t.updated DESC LIMIT ?''', (NET_MAX,)).fetchall()
    ids = [r['id'] for r in ths]
    idset = set(ids)
    model, cen = _net_centroids(c, ids)
    floor = round(THRESHOLDS.get(model, DEFAULT_THRESHOLD)['match'] * NET_FLOOR, 4)
    sims = {tid: [] for tid in ids}
    keys = [t for t in ids if t in cen]
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            s = _net_cos(cen[a], cen[b])
            if s >= floor:
                sims[a].append((s, b))
                sims[b].append((s, a))
    marks = ','.join('?' * len(ids)) or 'NULL'
    roles, workers, inputs = ({t: {} for t in ids} for _ in range(3))
    for r in c.execute(f'''SELECT thread_id, skill, worker, COUNT(*) n FROM jobs WHERE thread_id IN ({marks}) AND updated >= ?
                           GROUP BY thread_id, skill, worker''', (*ids, t0 - NET_ROLE_DAYS * 86400)):
        if r['skill']:
            roles[r['thread_id']][r['skill']] = roles[r['thread_id']].get(r['skill'], 0) + r['n']
        if r['worker']:
            workers[r['thread_id']][r['worker']] = workers[r['thread_id']].get(r['worker'], 0) + r['n']
    for r in c.execute(f'SELECT thread_id, source, COUNT(*) n FROM entries WHERE thread_id IN ({marks}) GROUP BY thread_id, source',
                       ids):
        inputs[r['thread_id']][r['source'] or '?'] = r['n']
    hits, last_ev = {}, {}
    for r in c.execute('''SELECT e.created, e.kind, e.ref, j.thread_id jt FROM events e
                          LEFT JOIN jobs j ON substr(e.kind, 1, 4) = 'job.' AND j.id = CAST(e.ref AS INTEGER)
                          WHERE e.created >= ? AND (e.kind IN ('route', 'thread.note', 'thread.updated', 'thread.activity',
                                'thread.opened') OR substr(e.kind, 1, 4) = 'job.')''', (t0 - NET_FIRE_S,)):
        tid = r['jt'] if r['kind'].startswith('job.') else (int(r['ref']) if (r['ref'] or '').isdigit() else None)
        if tid in idset:
            hits[tid] = hits.get(tid, 0) + 1
            last_ev[tid] = max(last_ev.get(tid, 0.0), r['created'])
    rows = []
    for r in ths:
        tid = r['id']
        last = max(r['updated'] or 0.0, r['ju'] or 0.0, last_ev.get(tid, 0.0))
        rows.append({'id': tid, 'title': cut_text(r['title'] or '', 90), 'tag': r['tag'], 'area': r['area'],
                     'group': net_group(r['area'], r['tag'], r['title']), 'last': iso(last), 'idle_s': max(0, int(t0 - last)),
                     'n': r['n'], 'nb': [[b, round(s, 3)] for s, b in sorted(sims[tid], reverse=True)[:NET_K]],
                     'roles': _net_top(roles[tid]), 'workers': _net_top(workers[tid]), 'inputs': _net_top(inputs[tid], 3),
                     'fire': 1 if hits.get(tid) else 0, 'hits': hits.get(tid, 0)})
    out = {'threads': rows, 'roles': _net_nodes(rows, 'roles'), 'machines': _net_nodes(rows, 'workers'),
           'inputs': _net_nodes(rows, 'inputs'), 'model': model, 'floor': floor, 'fire_s': int(NET_FIRE_S),
           'at': iso(t0), 'at_unix': t0}
    _netcache.update(at=t0, key=key, v=out)
    return out
