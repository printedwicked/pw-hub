# PW Hub: embeddings (hashed vectors; bge-m3 only for the background backfill) and the thread router (route_text: the
# decider router of hub_models.py, else the hashed scorer; 1.29: route_chat, the role first and the thread through
# it), entries, new threads.
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- embeddings

_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.\-]*")
_STOP = set("""an the and or but if of to in on at for from by with as is are was were be been it its this that
these those i me my we our you your they she they them their her their not no so do does did done can could will
would should may might just also than then there here what which who how why when where all any some more
most other into over about up out new get got make made use using via per plus vs etc build builds building
live wip idea ideas parked status project projects tool tools page site app work working""".split())


def hash_embed(text: str, dim=4096):
    """Deterministic feature-hashed bag of words + bigrams. Lower quality than the GPU model, but
    it needs nothing, so routing keeps working while the worker PC is asleep."""
    toks = []
    for t in _TOKEN.findall(text.lower()):
        parts = [t] + ([x for x in re.split(r'[._\-]', t) if x] if re.search(r'[._\-]', t) else [])
        toks += [x for x in parts if x not in _STOP and len(x) > 1 and x not in ('com', 'www')]
    feats = toks + [a + ' ' + b for a, b in zip(toks, toks[1:])]
    v = [0.0] * dim
    for f in feats:
        h = hashlib.blake2b(f.encode(), digest_size=8).digest()
        i = int.from_bytes(h[:4], 'little') % dim
        v[i] += 1.0 if h[4] & 1 else -1.0
    return _norm(v)


def _norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def embed(texts, timeout=20):
    """Returns (model, [vectors]). GPU model on the worker PC first, hashed fallback second."""
    if EMBED_URL:
        try:
            # embedder.py speaks {texts} -> {model, vectors}; Ollama's /api/embed {model, input} -> {embeddings}
            payload = {'model': EMBED_MODEL, 'input': texts} if EMBED_OLLAMA else {'texts': texts}
            req = urllib.request.Request(EMBED_URL, data=json.dumps(payload).encode(),
                                         headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
            vecs = [_norm(v) for v in out['embeddings' if EMBED_OLLAMA else 'vectors']]
            if len(vecs) == len(texts):
                return (EMBED_MODEL_KEY if EMBED_OLLAMA else out['model']), vecs
        except Exception as e:  # asleep, offline, model loading — fall through
            print(f'[pw-hub] embedder unavailable ({e.__class__.__name__}); using hashed fallback', file=sys.stderr)
    return 'hash-4096-v1', [hash_embed(t) for t in texts]


def pack(v):
    import array
    return array.array('f', v).tobytes()


def unpack(b):
    import array
    a = array.array('f'); a.frombytes(b)
    return a


def store_vectors(c, entry_ids, texts):
    """1.25: every entry gets its hashed vector, now: the router's fallback scorer reads only those, so filing a note
    never waits on another machine (before 1.25 this called the worker PC's embedder while holding the writer). Vectors in
    the GPU model are filled in later, off the request path, by the runner's backfill_vectors (the model-check's
    baseline reads them)."""
    for eid, t in zip(entry_ids, texts):
        hv = hash_embed(t)
        c.execute('INSERT OR REPLACE INTO vectors (entry_id, model, dim, vec) VALUES (?,?,?,?)',
                  (eid, HASH_MODEL, len(hv), pack(hv)))
    return HASH_MODEL


def backfill_vectors(c, model, limit=500):
    """Entries without a vector in `model` (written while the GPU slept) get one now."""
    rows = c.execute('''SELECT e.id, e.text FROM entries e
                        LEFT JOIN vectors v ON v.entry_id = e.id AND v.model = ?
                        WHERE v.entry_id IS NULL LIMIT ?''', (model, limit)).fetchall()
    if not rows or model == 'hash-4096-v1':
        return 0
    m, vecs = embed([r['text'] for r in rows])
    if m != model:
        return 0
    for r, v in zip(rows, vecs):
        c.execute('INSERT OR REPLACE INTO vectors (entry_id, model, dim, vec) VALUES (?,?,?,?)',
                  (r['id'], m, len(v), pack(v)))
    return len(rows)

# ---------------------------------------------------------------- router


def thread_scores(c, model, q, status='open'):
    """{thread_id: score} for threads of one status in one model's space. Score blends the thread's centroid
    with its single closest entry (half each): the centroid keeps a thread's overall drift, the
    nearest entry stops a big thread whose centroid has gone generic from swallowing everything."""
    acc, best = {}, {}
    for r in c.execute('''SELECT e.thread_id, v.vec FROM vectors v JOIN entries e ON e.id = v.entry_id
                          JOIN threads t ON t.id = e.thread_id
                          WHERE v.model = ? AND t.status = ? ''', (model, status)):
        v = unpack(r['vec'])
        tid = r['thread_id']
        d = sum(a * b for a, b in zip(q, v))
        if d > best.get(tid, -2.0):
            best[tid] = d
        s = acc.get(tid)
        if s is None:
            acc[tid] = list(v)
        else:
            for i, x in enumerate(v):
                s[i] += x
    out = {}
    for tid, s in acc.items():
        cen = sum(a * b for a, b in zip(q, _norm(s)))
        out[tid] = 0.5 * cen + 0.5 * best[tid]
    return out


def name_route(c, text):
    """The one open thread the text names, or None. A name is the thread's title or its chat tag: a name of several
    words anywhere in the text ("tax filing", "kitchen remodel"), a one-word name only after "the" ("review the hub"), so
    "network" or "business" in passing names nothing. Two threads named: None. Free and deterministic; hash_route asks
    while the router was at its daily cap, and came back as a new topic)."""
    low = ' ' + re.sub(r'\s+', ' ', str(text or '').lower()) + ' '
    hits = []
    for r in c.execute("SELECT id, title FROM threads WHERE status = 'open'").fetchall():
        for n in {str(r['title'] or '').strip().lower(), str(chats.thread_tag(c, r['id']) or '').strip().lower()}:
            if len(n) < 3:
                continue
            pat = r'(?<![\w-])' + ('' if ' ' in n else 'the ') + re.escape(n) + r'(?![\w-])'
            if re.search(pat, low):
                hits.append(r['id'])
                break
    return hits[0] if len(hits) == 1 else None


def hash_route(c, text, k=5):
    """The in-hub scorer: cosine on the hashed vectors (hash-4096-v1), deterministic, needs nothing outside the hub.
    1.25: the router's fallback (and its only scorer while the router is off); the worker PC's embedder is never asked."""
    model, q = HASH_MODEL, hash_embed(text)
    sc = thread_scores(c, model, q)
    meta = {r['id']: r for r in c.execute("SELECT id, title, summary, updated FROM threads WHERE status = 'open'")}
    scored = [(round(s, 6), meta[tid]['updated'], tid) for tid, s in sc.items() if tid in meta]
    # deterministic: score desc, then most recently active, then lowest id
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    th = THRESHOLDS.get(model, DEFAULT_THRESHOLD)
    cands = [{'thread_id': tid, 'title': meta[tid]['title'], 'summary': meta[tid]['summary'][:400],
              'score': s, 'last_active': iso(u)} for s, u, tid in scored[:k]]
    if not cands or cands[0]['score'] < th['match']:
        decision = 'new'
    elif len(cands) > 1 and cands[0]['score'] - cands[1]['score'] < th['margin'] and cands[1]['score'] >= th['match']:
        decision = 'ambiguous'
    else:
        decision = 'match'
    if decision == 'new':                               # the text names one open thread outright
        tid = name_route(c, text)
        if tid in meta:
            named = {'thread_id': tid, 'title': meta[tid]['title'], 'summary': meta[tid]['summary'][:400],
                     'score': round(sc.get(tid, 0.0), 6), 'last_active': iso(meta[tid]['updated']), 'named': True}
            cands = [named] + [x for x in cands if x['thread_id'] != tid][:k - 1]
            decision = 'match'
    if decision == 'new':                               # maybe it's a topic sitting in the old bin
        old = old_bin_match(c, q, model, th)
        if old:
            cands = [old] + cands[:k - 1]
            decision = 'match'
    return {'decision': decision, 'needs_judgment': decision == 'ambiguous', 'model': model,
            'thresholds': th, 'candidates': cands}


def old_bin_match(c, q, model, th):
    old = thread_scores(c, model, q, 'old')
    if not old:
        return None
    tid, s = max(old.items(), key=lambda kv: (kv[1], -kv[0]))
    if s < th['match']:
        return None
    r = c.execute('SELECT id, title, summary, updated FROM threads WHERE id = ?', (tid,)).fetchone()
    return {'thread_id': tid, 'title': r['title'], 'summary': r['summary'][:400], 'score': round(s, 6),
            'last_active': iso(r['updated']), 'status': 'old', 'note': 'in the old bin; using it brings it back'}


def route_text(c, text, k=5, who=None):
    """1.25: the router's decision (decide: one model call, cached per text) when it can run, else the hashed scorer.
    Same shape either way: decision, needs_judgment, model, candidates (the router's thread first, then the hashed
    scorer's others, so a caller that takes candidates[0] gets the router's pick), plus `router` {why, confidence,
    cached, fallback}. A `new` from the router still finds a topic in the old bin by the hashed scorer."""
    h = hash_route(c, text, k)
    d = decide(c, 'thread', text, who=who)      # who: the hub client asking (the router's rate limit)
    if d is None:                               # 1.31: and why the model did not answer (router_reason)
        return dict(h, router={'fallback': HASH_MODEL, 'reason': router_reason(decide_note()[0])})
    meta = {r['id']: r for r in c.execute("SELECT id, title, summary, updated FROM threads WHERE status = 'open'")}
    rest = [x for x in h['candidates'] if x['thread_id'] != d.get('thread_id') and x.get('status') != 'old']
    top = []
    if d.get('thread_id') in meta:
        m = meta[d['thread_id']]
        top = [{'thread_id': m['id'], 'title': m['title'], 'summary': m['summary'][:400], 'score': d['confidence'],
                'last_active': iso(m['updated']), 'note': "the router's pick: " + (d.get('why') or '')[:160]}]
    decision = d['decision']
    cands = (top + rest)[:k]
    if decision == 'new':
        old = next((x for x in h['candidates'] if x.get('status') == 'old'), None)
        if old:
            decision, cands = 'match', ([old] + rest)[:k]
    if decision in ('match', 'ambiguous') and not cands:
        decision = 'new'
    return {'decision': decision, 'needs_judgment': decision == 'ambiguous', 'model': d.get('model') or router_model(c),
            'thresholds': h['thresholds'], 'candidates': cands,
            'router': {k2: d.get(k2) for k2 in ('why', 'confidence', 'cached', 'invalid', 'latency_ms') if d.get(k2) is not None}}


def role_thread(c, text, role, k=5):
    """1.29: the thread a role's work goes to (threads stay keyed by project, never by role): the best-matching open
    thread in the role's areas (hashed scorer, at or above the match threshold), else the role's default thread (the
    first open one in its first area that has one). None when no open thread is in its areas."""
    r = c.execute('SELECT meta FROM skills WHERE name = ?', (role,)).fetchone()
    areas = (skill_meta(r).get('areas') or []) if r else []
    ts = [t for t in c.execute("SELECT id, title, summary, area, updated FROM threads WHERE status = 'open' ORDER BY id")
          if (t['area'] or '').strip().lower() in areas]
    if not ts:
        return None
    sc = thread_scores(c, HASH_MODEL, hash_embed(text))
    ts.sort(key=lambda t: (-round(sc.get(t['id'], 0.0), 6), -t['updated'], t['id']))
    th = THRESHOLDS[HASH_MODEL]
    dflt = sc.get(ts[0]['id'], 0.0) < th['match']
    best = min(ts, key=lambda t: (areas.index((t['area'] or '').strip().lower()), t['id'])) if dflt else ts[0]
    cands = [{'thread_id': t['id'], 'title': t['title'], 'summary': t['summary'][:400],
              'score': round(sc.get(t['id'], 0.0), 6), 'last_active': iso(t['updated'])}
             for t in [best] + [t for t in ts if t is not best]][:k]
    return {'thread_id': best['id'], 'default': dflt,
            'thresholds': th, 'candidates': cands}


def _role_router_field(rt):
    """route_chat's `router` for a thread found through the role: the router's why and confidence when the model
    answered (as before); 1.31: else {fallback, reason}, the short reason it did not (router_reason), or 'paths: no
    model call' when the goal's paths picked the role."""
    by = rt.get('decided_by')
    if by == 'hash':
        return {'fallback': HASH_MODEL, 'reason': router_reason(rt.get('decided_why'))}
    if by == 'paths':
        return {'reason': 'paths: no model call'}
    return {k2: rt[k2] for k2 in ('router_why', 'confidence') if rt.get(k2) is not None}


def route_chat(c, text, k=5, who=None):
    """1.29, specialist-first: one call gives the role and the thread. The role comes from the text (route_role, no
    thread), the thread through the role (role_thread). A text no specialist takes, or whose role has no matching thread,
    gets the thread router (route_text) as before, so nothing is unrouted. route_text's fields (decision, candidates,
    model, ...) plus role, why (route_note) and thread_id (None when the decision is not a match). When none of the
    role's threads matches, its default thread is no match: route_text decides, so a new topic still comes back new."""
    rt = route_role(c, text, None, asked='', fallback=dispatch_default(), who=who)
    rth = role_thread(c, text, rt['role']) if rt['why'] != 'fallback' else None
    if rth is None or rth['default']:
        r = route_text(c, text, k, who=who)
    else:
        r = {'decision': 'match', 'needs_judgment': False, 'model': rt.get('router_model') or rt.get('model'),
             'thresholds': rth['thresholds'], 'candidates': rth['candidates'],
             'router': _role_router_field(rt)}
    # 1.30: decided_by / decided_why: which path picked the role (paths | api | subscription | hash | off). A chat's
    # route() is answered now, so a hash pick here never waits for the subscription router (no job to re-pick)
    return dict(r, role=rt['role'], why=route_note(rt), decided_by=rt.get('decided_by'),
                **({'decided_why': rt['decided_why']} if rt.get('decided_why') else {}),
                thread_id=r['candidates'][0]['thread_id'] if r['decision'] == 'match' and r['candidates'] else None)


def add_entry(c, thread_id, text, source, ref=None):
    if ref is not None:
        have = c.execute('SELECT id, thread_id FROM entries WHERE source = ? AND ref = ?', (source, ref)).fetchone()
        if have:
            return have['id'], False
    cur = c.execute('INSERT INTO entries (thread_id, source, ref, text, created) VALUES (?,?,?,?,?)',
                    (thread_id, source, ref, text, now()))
    eid = cur.lastrowid
    store_vectors(c, [eid], [text])
    c.execute('UPDATE threads SET updated = ? WHERE id = ?', (now(), thread_id))
    if source not in QUIET_SOURCES:
        touch(c, thread_id)
    return eid, True


def new_thread_row(c, title, summary='', area=None):
    t = now()
    cur = c.execute('INSERT INTO threads (title, summary, area, created, updated) VALUES (?,?,?,?,?)',
                    (title[:160], summary[:4000], area, t, t))
    chats.tag_thread(c, cur.lastrowid, title)          # 1.10: every thread has a [Tag]
    return cur.lastrowid


def ingest_item(c, actor, source, text, ref=None, title=None):
    """Route one item and file it: join the matching thread, or open one. Ambiguous items join
    the top candidate but are flagged on the bus so a Claude session can re-file them."""
    if ref is not None:
        have = c.execute('SELECT thread_id FROM entries WHERE source = ? AND ref = ?', (source, ref)).fetchone()
        if have:
            return {'thread_id': have['thread_id'], 'decision': 'duplicate'}
    r = route_text(c, text, who=actor)
    same = c.execute("SELECT id FROM threads WHERE status='open' AND lower(title) = lower(?) ORDER BY id LIMIT 1",
                     ((title or '').strip(),)).fetchone() if title else None
    if r['decision'] == 'new' and same:                 # same name, different words: it's that thread
        r['decision'], r['candidates'] = 'match', [{'thread_id': same['id']}]
    if r['decision'] == 'new':
        tid = new_thread_row(c, title or text.split('\n', 1)[0][:80], summary=text[:600])
        emit(c, actor, 'thread.opened', tid, {'title': title, 'source': source})
    else:
        tid = r['candidates'][0]['thread_id']
        if r['decision'] == 'ambiguous':
            emit(c, actor, 'route.ambiguous', tid, {'source': source, 'ref': ref,
                                                    'candidates': [x['thread_id'] for x in r['candidates'][:3]]})
    add_entry(c, tid, text, source, ref)
    return {'thread_id': tid, 'decision': r['decision']}
