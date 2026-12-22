# PW Hub: skills and roles (sync_skills, role metadata), locks and declared effects, the role router (route_role) and lock matching (locks_overlap, lock_conflict).
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- skills & jobs


def parse_skill_md(path):
    """Markdown with optional YAML-ish frontmatter: name, description, worker, binding, kind."""
    # skill and role files may be written with {OWNER} / {OWNER_POSS} / {WORKER_PC} (and hubconf's other vars):
    # filled once here, over the whole file, so every field (worker: included) gets them
    raw = hubconf.owner_text(open(path, encoding='utf-8').read())
    meta, body = {}, raw
    if raw.startswith('---'):
        end = raw.find('\n---', 3)
        if end > 0:
            for line in raw[3:end].splitlines():
                if ':' in line:
                    k, v = line.split(':', 1)
                    meta[k.strip()] = v.strip().strip('"\'')
            body = raw[end + 4:].lstrip()
    name = meta.get('name') or os.path.splitext(os.path.basename(path))[0]
    # which loaded as kind 'skill' before, so the worker never handed those jobs to the real subagent
    p = path.replace('\\', '/')
    role = ('/.claude/agents/' in p or '/skills/roles/' in p
            or os.path.basename(os.path.dirname(os.path.abspath(path))) == 'roles')     # hub/roles/ (public tree)
    return {'name': name, 'description': meta.get('description', '')[:600], 'body': body,
            'worker': meta.get('worker', WORKER_PC if role else 'hub'),
            'kind': meta.get('kind', 'role' if role else 'skill'),
            'binding': 1 if meta.get('binding', '').lower() in ('true', 'yes', '1') else 0}


def role_meta_from(o):
    """1.16: the hub's metadata for a role, from its skill-overrides.json entry (the .claude/agents files stay
    plain Claude Code subagents). locks: default locks for a job of this role that names none; areas: thread
    areas it owns (the role router's first rule); model: optional Claude Code model; max_parallel: at most this
    many of its jobs running at once; checker: a read-only reviewer (verifier, security-reviewer) that the slot
    reserve keeps room for. Malformed values are dropped, never guessed."""
    m = {}
    if 'locks' in o:
        try:
            m['locks'] = norm_locks(o['locks'])
        except Refused:
            pass
    areas = o.get('areas')
    if isinstance(areas, list):
        m['areas'] = sorted({str(a).strip().lower() for a in areas if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,40}', str(a).strip().lower())})
    if isinstance(o.get('model'), str) and re.fullmatch(r'[A-Za-z0-9._\[\]-]{1,80}', o['model']):
        # 1.25: a role's model below the floor is refused (dropped, and said so on stderr at sync), never used
        why = hubconf.floor_refusal(o['model'], None)
        if why:
            print(f'[pw-hub] REFUSED role model: {why} (the role runs at its job tier)', file=sys.stderr)
        else:
            m['model'] = o['model']
    mp = o.get('max_parallel')
    if isinstance(mp, int) and not isinstance(mp, bool) and 1 <= mp <= 16:
        m['max_parallel'] = mp
    if o.get('checker'):
        m['checker'] = True
    return m


def _fill_strings(v):
    """hubconf.owner_text() over every string in a parsed JSON value (keys included)."""
    if isinstance(v, str):
        return hubconf.owner_text(v)
    if isinstance(v, list):
        return [_fill_strings(x) for x in v]
    if isinstance(v, dict):
        return {_fill_strings(k): _fill_strings(x) for k, x in v.items()}
    return v


def sync_skills(dirs):
    """Load skills from markdown. A skill-overrides.json in any dir can force worker/binding for
    roles whose files belong to Claude Code (e.g. make server-ops binding), and (1.16) carries each
    role's hub metadata: default locks, owned thread areas, model, max_parallel, checker."""
    n = 0
    overrides = {}
    for d in dirs:
        p = os.path.join(d, 'skill-overrides.json')
        if os.path.isfile(p):
            # its strings may use {WORKER_PC} / {OWNER} etc. too: filled per string after parsing, so a value with a
            # quote or a backslash can never break the JSON
            overrides.update(_fill_strings(json.load(open(p, encoding='utf-8'))))
    with db() as c:
        for d in dirs:
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d)):
                if f.endswith('.md') and not f.upper().startswith('README'):
                    s = parse_skill_md(os.path.join(d, f))
                    o = overrides.get(s['name'], {})
                    if 'worker' in o:
                        s['worker'] = hubconf.owner_text(str(o['worker']))
                    if 'binding' in o:
                        s['binding'] = 1 if o['binding'] else 0
                    if s['worker'] not in WORKERS:
                        s['worker'] = 'hub'
                    s['meta'] = json.dumps(role_meta_from(o) if isinstance(o, dict) else {})
                    c.execute('''INSERT INTO skills (name, kind, description, body, worker, binding, updated, meta)
                                 VALUES (:name,:kind,:description,:body,:worker,:binding,:updated,:meta)
                                 ON CONFLICT(name) DO UPDATE SET kind=excluded.kind, description=excluded.description,
                                   body=excluded.body, worker=excluded.worker, binding=excluded.binding,
                                   updated=excluded.updated, meta=excluded.meta''', dict(s, updated=now()))
                    n += 1
        emit(c, 'hub', 'skills.synced', None, {'count': n})
    _ROLE_VECS.clear()
    return n


def skill_meta(sk):
    """The parsed meta of a skills row (or {})."""
    try:
        v = json.loads(sk['meta'] or '{}') if sk is not None else {}
    except (ValueError, TypeError, IndexError, KeyError):
        return {}
    return v if isinstance(v, dict) else {}


# ---------------------------------------------------------------- conflict keys (locks)
# A job's locks say what it touches: 'repo:src/hub', 'repo:src/admin', 'host:nas', or any
# infra ledger key ('service:the hub server:pw-hub', 'container:the hub server:archive', 'file:the hub server:/srv/x'). Two
# locks conflict when they share the part before the first ':' and the rest is equal, one is a '/'-path under
# the other, or either is '*'; and a 'host:H' lock also conflicts with a key of any other namespace whose rest
# is H or starts with 'H:' (service:H:…, container:H:…, file:H:…, vhost:H:…, port:H:…), so a whole-host role
# (server-ops, binding: host:the hub server) never runs beside a job holding one of that host's services, while
# host:the worker PC:gpu and service:the worker PC:pw-hub-worker do run together. A key prefixed with '!'
# (e.g. '!repo:src/web') is an exclusion: this job does NOT hold that subtree of a broader lock it holds.
# Inside the host namespace host:H also holds host:H:sub (host:the worker PC holds host:the worker PC:gpu).
# An exclusion never conflicts by itself; a conflicting pair is skipped when the point where the two keys meet (the
# deeper of the two) lies at or under an exclusion of the side holding the broader key. claim_job never starts a job
# whose locks conflict with a running job's (compared job by job), so 'repo:*' (the default for generic Claude
# Code jobs) stays serial against every other repo job while 'repo:src' (minus its excluded subtrees) and
# 'repo:src/hub' run side by side.
LOCK_RE = re.compile(r'[a-z][a-z0-9-]{0,23}:[A-Za-z0-9._/:@+*-]{1,160}')
MAX_LOCKS = 16
# 1.16: each role's default locks live in skills/skill-overrides.json ("locks"). This is only the generic
# fallback: a the worker PC skill with no locks of its own runs like generic Claude Code, alone among repo jobs.
DEFAULT_LOCKS = {'claude-code': ['repo:*']}
LOCKS_SHAPE = f'locks: a list of keys such as "repo:src/admin" or "{HOST_LOCK_EXAMPLE}"'
LOCK_SHAPE = (f'namespace:key, e.g. repo:src/admin, {HOST_LOCK_EXAMPLE}, '
              f'port:{INFRA_HOST}:tcp/8443 or repo:* (a lone * is the only wildcard); '
              f'!repo:src/web beside repo:public leaves that subtree out')


# address the negation blind phenomenon is approved." Declare, don't infer: a dispatcher says what the job does, from
# this closed list, and the auto-approver maps it to the held list deterministically (EFFECT_HELD, with the
# declared effects and locks relax a hold) and "hold for the owner" (goal text that mentions a held item the job did not
# declare holds for them; the reviewer does not approve it).
EFFECTS = {
    'repo-edit': 'edits git-tracked files, through a PR',
    'repo-delete': 'removes git-tracked files, through a PR (recoverable from git history)',
    'server-change': 'installs, restarts or reconfigures something on a server or device (code, a service, a config file)',
    'server-data-delete': 'deletes or overwrites data on a server or device outside git (uploads, logs, volumes, '
                          f'backups, object storage, files on {OWNER_POSS} machines, mail)',
    'db-write': 'writes rows to a database (inserts, updates, a migration that adds)',
    'db-delete': 'deletes database rows or drops or truncates tables or databases',
    'history-rewrite': 'rewrites or deletes git history: force-push, branch or repo deletion, filter-repo, reset of a pushed branch',
    'firewall': 'changes a firewall rule',
    'dns': 'changes a DNS record',
    'message': 'sends a message to other people (message desk posts, email, SMS, DMs)',
    'shop-publish': f'publishes to {OWNER_POSS} own sales and social channels (posts, reels and stories on those '
                    'social accounts, publishing drafts the hub made, marketplace listings, the store and its '
                    'drops; a listing fee is money too); not messages to other people',
    'money': 'spends or moves money',
    'radio-tx': 'keys a physical transmitter',
}
EFFECTS_SHAPE = 'effects: a list from ' + ', '.join(EFFECTS)


def norm_effects(effects):
    """A dispatcher's effects -> a de-duplicated list in EFFECTS order, or None (none declared). A list or a
    comma-separated string; an unknown value is refused, never guessed or dropped."""
    if effects is None:
        return None
    if isinstance(effects, str):
        effects = [x for x in effects.split(',') if x.strip()]
    if not isinstance(effects, (list, tuple)):
        raise Refused(EFFECTS_SHAPE)
    got = set()
    for e in effects:
        k = str(e).strip().lower()
        if k not in EFFECTS:
            raise Refused(f'effect {str(e)[:40]!r} is not one of: ' + ', '.join(EFFECTS))
        got.add(k)
    return [k for k in EFFECTS if k in got] or None      # an empty list is none declared: stored NULL, shown as such


def norm_locks(locks, cap=MAX_LOCKS):
    """A list (or comma-separated string) of lock keys -> a sorted, de-duplicated list. Raises Refused. `cap` is
    None only where the hub itself adds binding roles' locks to a list it has already capped (held_locks)."""
    if locks is None:
        return []
    if isinstance(locks, str):
        locks = locks.split(',')
    if not isinstance(locks, (list, tuple)):
        raise Refused(LOCKS_SHAPE)
    out = set()
    for k in locks:
        k = str(k).strip()
        if not k:
            continue
        neg = k.startswith('!')
        ns, _, rest = k[1:].partition(':') if neg else k.partition(':')
        if rest.endswith('/*'):
            rest = rest[:-2]
        rest = rest.rstrip('/')
        k = ns + ':' + rest
        if not LOCK_RE.fullmatch(k) or ('*' in rest and rest != '*') or '..' in rest:
            raise Refused(f'lock {k[:60]!r}: {LOCK_SHAPE}')
        if neg and rest == '*':
            raise Refused(f"lock {('!' + k)[:60]!r}: an exclusion names one subtree, never *")
        out.add('!' + k if neg else k)
    pos = [k for k in out if not k.startswith('!')]
    for k in out:
        if k.startswith('!') and not any(_lock_covers(p, k[1:]) and p != k[1:] for p in pos):
            raise Refused(f'lock {k[:60]!r}: an exclusion must name a subtree of a lock the job holds')
    if cap is not None and len(out) > cap:
        raise Refused(f'at most {cap} locks')
    return sorted(out)


def default_locks(skill, worker, c=None):
    """Coarse locks when a dispatch names none. Hub jobs (runner.py, serial) get none; a the worker PC role uses
    the locks its skill-overrides.json entry names (1.16; [] for the read-only checkers), and any other
    the worker PC skill is treated like generic Claude Code: repo:*."""
    if worker != WORKER_PC:
        return []
    if c is not None:
        m = skill_meta(c.execute('SELECT meta FROM skills WHERE name = ?', (skill,)).fetchone())
        if 'locks' in m:
            return list(m['locks'])
    return list(DEFAULT_LOCKS.get(skill, ['repo:*']))


# ---------------------------------------------------------------- role router (1.16)
# A job left generic (dispatched with no skill, or as claude-code) goes to a specialist role. 1.29, specialist-first
# specialist only"): the goal's text decides; the thread's area only when the text gives no clear pick.
#   1. the repo paths the goal names ('paths'): the role holding most of them;
#   2. else the decider router (hub_models.decide: one model call, cached, validated against the routable roles);
#   3. else, when it can't run, the hashed scorer: the top role at or above the match threshold and clear of the
#      runner-up by the margin ('cosine'). 1.30: when the API is what can't run (credit, key, pause, cap) the pick also
#      asks for the worker PC's subscription router (route.subscription 'wanted'; create_job queues the request and
#      route_repick applies the late answer to a job that was never claimed: hub_models.py, "the router on the
#      subscription");
#   4. no clear pick (the router's generic or ambiguous answer, no score at the threshold, two within the margin, a
#      binding or checker role on top): the role that owns the thread's area ("areas" in skill-overrides.json:
#      'thread-area'; it also wins a tie on named paths), else the generic fallback (claude-code; orchestrate for a
#      dispatch with no skill and no worker).
# Never: a binding role (e.g. server-ops) or a checker (verifier, security-reviewer: read-only, they review
# finished work) — both run only when named — a skill on another worker, or a job whose dispatcher named a skill.
# On a thread whose area a binding role owns, every non-binding the worker PC job on it also takes that role's
# default locks (area_held_locks), and so does any such job whose own locks name a path a binding role's repo: locks
# hold (lock_held_locks; 1.24: locks only, a path in the goal's text is a note, lock_notes); both via held_locks in
# create_job and console_unroute, so it never runs beside the binding role on the same host or files, whichever path created it. The pick goes through create_job like any skill, so the pre-run gate
# and the auto-approver's held list apply exactly as before. Setting role_router=off turns routing off.
GENERIC_SKILLS = ('claude-code',)
HASH_MODEL = 'hash-4096-v1'
_ROLE_VECS = {}             # (model, sha of the role text) -> vector; sync_skills clears it
ROLE_TEXT_MAX = 6000


def role_rows(c):
    return c.execute("SELECT * FROM skills WHERE kind = 'role' AND worker = ? ORDER BY name", (WORKER_PC,)).fetchall()


def role_text(r):
    return (r['description'] + '\n\n' + (r['body'] or ''))[:ROLE_TEXT_MAX]


def role_scores(c, goal, rows=None):
    """(model, [(score, name)]) for every the worker PC role, best first (score desc, then name), in the hashed space.
    1.25: the role router's fallback scorer; the worker PC's embedder is never asked (the router is the model call in
    hub_models.py, decide). The roles' vectors are cached per role text."""
    rows = role_rows(c) if rows is None else rows
    if not rows:
        return None, []
    texts = [role_text(r) for r in rows]
    model, q = HASH_MODEL, hash_embed(str(goal or '')[:MAX_TEXT])
    keys = [(model, sha(t)) for t in texts]
    for k, t in zip(keys, texts):
        if k not in _ROLE_VECS:
            _ROLE_VECS[k] = hash_embed(t)
    scored = [(round(sum(a * b for a, b in zip(q, _ROLE_VECS[k])), 6), r['name']) for k, r in zip(keys, rows)]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return model, scored


def role_candidates(c, goal, k=3):
    """The router's top roles for a goal, for the planners: [{role, score, binding, checker}]."""
    rows = role_rows(c)
    by = {r['name']: r for r in rows}
    model, scored = role_scores(c, goal, rows)
    return {'model': model, 'candidates': [{'role': n, 'score': s, 'binding': bool(by[n]['binding']),
                                            **({'checker': True} if skill_meta(by[n]).get('checker') else {})}
                                           for s, n in scored[:k]]}


# Repo paths a goal names ('public/blog', 'tools/billing/billing.py', '.github/workflows', 'deploy/deploy.sh'): a
# token of at least two '/'-segments, not part of a URL, a lock key (repo:…), an absolute path or a Windows drive path
# (backslashes count as '/'), whose first segment is the first segment of some role's repo: lock (public, tools,
# deploy, .github, …). A bare top-level folder ('deploy/', '.github/') says too little: goals list those in rules
# ("PRs under .github/, deploy/ … auto-merge once checks pass"). Nor is a path the goal only mentions: one in a negated
# clause ("do not touch tools/media-app"; a clause ends at . ; ! ? or a newline, and at a ':' followed by an action
# ("...", '...', “...”, ‘...’: quoted rules, asides), or one right after a citing cue ("role in", "per", "see",
# "as in", "like", "following", "according to": "Follow the role in .claude/agents/site-builder.md"). Backtick
# spans are kept: goals write the paths they work on that way.
# it backtrack more than linearly ('a/' * 2999, 'a@' * 3000)
GOAL_PATH_RE = re.compile(r'(?<![\w./:%~@+-])(\.?[A-Za-z0-9_][\w.@+-]{0,128}(?:/[\w.@+*-]{0,128}){1,32})')
GOAL_PATH_NEG = re.compile(r"(?i)\b(not|never|don'?t|doesn'?t|won'?t|mustn'?t|shouldn'?t|without|except|avoid|besides|"
                           r"other than|outside( of)?|instead of|rather than|apart from)\b")
GOAL_PATH_ASIDE = re.compile(r"\"[^\"\n]{0,400}\"|“[^”]{0,400}”|‘[^’]{0,400}’|(?<!\w)'[^'\n]{0,400}'(?!\w)")
GOAL_PATH_CITE = re.compile(r"(?i)\b(?:role in|per|see|as in|like|following|according to)\s+`?$")
GOAL_PATH_COLON = re.compile(r"(?i):\s+(?=(?:please\s+|then\s+|just\s+)?(?:fix|add|change|update|edit|make|build|move|"
                             r"remove|delete|create|write|rename|refactor|implement|replace|rewrite|port|wire|put|"
                             r"restore|repoint|tidy|clean|split|merge|convert|use|run|test|check|look at|open)\b)")
GOAL_PATHS_MAX = 12


def _role_repo_locks(r):
    ls = [str(k) for k in (skill_meta(r).get('locks') or [])]
    return ([k for k in ls if k.startswith('repo:') and k != 'repo:*'], [k[1:] for k in ls if k.startswith('!repo:')])


def goal_paths(goal, rows, strict=False):
    """The repo paths a goal names, in order of first mention, de-duplicated (deterministic). strict: every path it
    names, mentions too (no negation, quotation or citing-cue filter): for locks, where wording must not drop one."""
    tops = {k[5:].split('/', 1)[0] for r in rows for k in _role_repo_locks(r)[0]}
    text = str(goal or '').replace('\\', '/')
    asides = [(a.start(), a.end()) for a in GOAL_PATH_ASIDE.finditer(text)]
    out = []
    for m in GOAL_PATH_RE.finditer(text):
        p = m.group(1).rstrip('.,;:!?)\'"`*/')
        p = '/'.join(s for s in p.split('/') if s)
        if '/' not in p or p.split('/', 1)[0] not in tops or '..' in p or p in out:
            continue
        if strict:
            out.append(p)
            if len(out) >= GOAL_PATHS_MAX:
                break
            continue
        if any(a < m.start() < b for a, b in asides):
            continue
        before = text[max(0, m.start() - 200):m.start()]
        clause = GOAL_PATH_COLON.split(re.split(r'[.;!?](?=\s)|\n', before)[-1])[-1]    # back to the clause start
        if GOAL_PATH_NEG.search(clause) or GOAL_PATH_CITE.search(before):
            continue
        out.append(p)
        if len(out) >= GOAL_PATHS_MAX:
            break
    return out


def role_covers_path(r, path):
    """Role row `r`'s default repo: locks hold `path` (at or under one of them, not under one of its exclusions)."""
    pos, neg = _role_repo_locks(r)
    k = 'repo:' + path
    return any(_lock_covers(p, k) for p in pos) and not any(_lock_covers(e, k) for e in neg)


def route_role(c, goal, thread_id=None, asked='claude-code', fallback='claude-code', who=None, decision=None):
    """Pick the role for a job left generic, from the goal's text (1.29, specialist-first; the steps are in the comment
    above). Returns {asked, role, why, model, candidates, ...}: why is 'paths' (with paths), 'router' (router_model,
    confidence, router_why), 'cosine' (score), 'thread-area' (the text gave no clear pick and the thread's area owner
    took it: area, score, detail) or 'fallback' (the same with no owner, or routing off: detail). A pick that is not
    the area's owner carries area and area_owner. Deterministic on the hashed scorer: the same goal, thread and roles
    always give the same answer. Every pick carries the job's tier (tier, tier_reasons, tier_why: the router's, else
    rule_tier).
    1.30: decided_by says which step decided: 'paths', 'api' or 'subscription' (the decider router's call, `cached` when
    it came from the route cache), 'hash' (the hashed scorer; decided_why: why the router did not run) or 'off'.
    `decision`: a router decision made elsewhere (the subscription's answer, route_repick) used for step 2 instead of
    calling decide()."""
    out = {'asked': asked or '', 'role': fallback, 'why': 'fallback', 'decided_by': 'off'}
    if get_setting(c, 'role_router', 'on') != 'on':
        return dict(out, detail='role_router is off')
    rows = role_rows(c)
    if not rows:
        return dict(out, detail='no roles synced')
    by = {r['name']: r for r in rows}
    owner, area = None, ''
    if thread_id:
        t = c.execute('SELECT area FROM threads WHERE id = ?', (thread_id,)).fetchone()
        area = (t['area'] or '').strip().lower() if t else ''
        owner = next((r['name'] for r in rows if area and area in (skill_meta(r).get('areas') or []) and routable(r)), None)
    model, scored = role_scores(c, goal, rows)
    base = dict(out, model=model, candidates=[{'role': n, 'score': s} for s, n in scored[:3]])
    return _with_tier(c, _route_role(c, goal, rows, by, owner, area, scored, base, who, decision, fallback), goal)


def routable(r):
    """A role the router may pick by itself: neither binding nor a checker."""
    return not r['binding'] and not skill_meta(r).get('checker')


def _with_tier(c, rt, goal):
    """1.25: the job's tier on the pick: the router's when it decided (closed set, reasons), else rule_tier."""
    d = rt.pop('_decision', None)
    if d and d.get('tier') in TIERS:
        rs = d.get('tier_reasons') or []
        why = ('router: ' + ', '.join(TIER_REASONS[r] for r in rs) + (f" ({d.get('why')})" if d.get('why') else '')
               if rs else 'default tier (router)')
        return dict(rt, tier=d['tier'], tier_reasons=rs, tier_why=why[:200], tier_by='router')
    t, rs, why = rule_tier(goal)        # no locks here: create_job redoes it with the dispatcher's explicit locks
    return dict(rt, tier=t, tier_reasons=rs, tier_why=why[:200], tier_by='rules')


def _router_pick(c, goal, area, owner, by, who=None, decision=None):
    """The router's role pick: (decision dict or None, a role it may run as or None). `decision` (1.30): one made
    elsewhere (the subscription's answer), validated already, used instead of a decide() call."""
    _DECIDE_NOTE.why, _DECIDE_NOTE.sub = None, False      # a stubbed decide() leaves no stale reason behind
    d = decision if isinstance(decision, dict) else decide(c, 'job', goal, area=area or None, owner=owner, who=who)
    if not d:
        return None, None
    role = d.get('role') if d.get('decision') == 'match' else None
    if role and role != 'claude-code' and (role not in by or not routable(by[role])):
        role = None                 # validated already; the lists may have changed since a cached pick
    return d, role


def _route_role(c, goal, rows, by, owner, area, scored, base, who=None, decision=None, fallback='claude-code'):
    sc = {n: s for s, n in scored}
    th = THRESHOLDS.get(base['model'], DEFAULT_THRESHOLD)

    def pick(role, why, **kw):          # a pick other than the area's owner says which area it went past
        return dict(base, role=role, why=why, **({'area': area, 'area_owner': owner} if owner and role != owner else {}), **kw)

    def unclear(detail, **kw):          # the text gave no clear pick: the thread area's owner, else the fallback
        return dict(base, **({'role': owner, 'why': 'thread-area', 'area': area, 'score': sc.get(owner, 0.0)} if owner
                             else {}), detail=detail, **kw)
    paths = goal_paths(goal, rows)
    hits = sorted((-sum(1 for p in paths if role_covers_path(r, p)), r['name'] != owner, r['name'])
                  for r in rows if paths and routable(r))
    if hits and hits[0][0] < 0:         # most named paths; as many: the area's owner, then the name
        return pick(hits[0][2], 'paths', paths=paths, score=sc.get(hits[0][2], 0.0), decided_by='paths')
    d, rp = _router_pick(c, goal, area, owner, by, who, decision)
    if d is not None:
        rn = {'router_model': d.get('model'), 'confidence': d.get('confidence'), 'router_why': d.get('why'), '_decision': d,
              'decided_by': d.get('decided_by') or ('subscription' if decision is not None else 'api'),
              **({'cached': True} if d.get('cached') else {})}
        if rp and rp != 'claude-code':
            return pick(rp, 'router', **rn)
        return unclear('router: ' + ('generic claude-code' if rp == 'claude-code' else
                                     (d.get('invalid') or d.get('decision') or 'no pick')), **rn)
    # 1.30: the hashed scorer decides now; when the API was what could not run, the worker PC's subscription router is
    # asked too (create_job queues it for a job on the worker PC; its answer may re-pick the job before any claim)
    why, sub = decide_note() if decision is None else ('the decision given was empty', False)
    base.update(decided_by='hash', decided_why=str(why or 'the router could not run')[:200])
    if sub:
        base['subscription'] = {'state': 'wanted', 'area': area or None, 'owner': owner, 'fallback': fallback,
                                'who': str(who or '')[:40]}
    if not scored or scored[0][0] < th['match']:
        return unclear(f"no role scored {th['match']} or more")
    top_s, top = scored[0]
    near = [n for s, n in scored[1:] if top_s - s < th['margin'] and (s >= th['match'] or n == owner)]
    if near:                            # a runner-up (or the area's owner) within the margin: a tie
        return unclear(f"{top} and {owner if owner in near else near[0]} are within {th['margin']}")
    if not routable(by[top]):
        return unclear(f"{top} fits best but is {'binding' if by[top]['binding'] else 'a read-only checker'}: "
                       'a dispatcher has to name it')
    return pick(top, 'cosine', score=top_s)


def area_held_locks(c, thread_id):
    """Default locks of the binding roles that own the thread's area (e.g. the host: lock of the role that owns it)."""
    if not thread_id:
        return []
    t = c.execute('SELECT area FROM threads WHERE id = ?', (thread_id,)).fetchone()
    area = (t['area'] or '').strip().lower() if t else ''
    if not area:
        return []
    return sorted({k for r in role_rows(c) if r['binding'] and area in (skill_meta(r).get('areas') or [])
                   for k in (skill_meta(r).get('locks') or [])})


def locks_hold(locks, key):
    """The job's lock list holds `key`: a positive lock at or above it, and no exclusion of the job's over it."""
    ls = [str(k) for k in locks or []]
    return (any(_lock_covers(k, key) for k in ls if not k.startswith('!'))
            and not any(_lock_covers(k[1:], key) for k in ls if k.startswith('!')))


def lock_held_locks(c, locks, rows=None):
    """Default locks of every binding role whose repo: locks hold one of the job's own repo: locks (the job's key at
    already conflicts with the role's own repo: lock, so it adds nothing. Positive keys only (a binding role's
    exclusions are about its own locks, not the job's)."""
    rows = role_rows(c) if rows is None else rows
    mine = [str(k)[5:] for k in locks or [] if str(k).startswith('repo:') and str(k) != 'repo:*']
    if not mine:
        return []
    return sorted({str(k) for r in rows if r['binding'] and any(role_covers_path(r, p) for p in mine)
                   for k in (skill_meta(r).get('locks') or []) if not str(k).startswith('!')})


LOCK_NOTE = 'goal mentions {path}; not locked — declare it if the job touches it'


def unlocked_binding_paths(c, locks, goal, rows=None):
    """1.24: the paths of a binding role's that the goal names (every mention, negated, quoted or cited too:
    goal_paths strict) and that none of the job's locks hold."""
    rows = role_rows(c) if rows is None else rows
    return [p for p in goal_paths(goal, rows, strict=True)
            if any(r['binding'] and role_covers_path(r, p) for r in rows) and not locks_hold(locks, 'repo:' + p)]


def lock_notes(c, locks, goal, rows=None):
    """1.24: a note for each unlocked_binding_paths path. Text never adds a lock and never holds a job: the
    note says where a dispatcher should have declared one, on the card, in job_status and in what the auto-approver's
    reviewer reads (approver_payload)."""
    return [LOCK_NOTE.format(path=p) for p in unlocked_binding_paths(c, locks, goal, rows)]


_LOCK_NOTE_RX = re.compile(r'goal mentions (\S{1,300}); not locked')


def lock_note_roles(c, notes, rows=None):
    """The binding roles whose paths the lock notes name, in note order (each once). The worker's reviewer prompt
    shows only these names outside its data blocks; the notes themselves (paths from the goal) stay inside one."""
    rows = role_rows(c) if rows is None else rows
    out = []
    for n in notes or []:
        m = _LOCK_NOTE_RX.match(str(n))
        for r in (rows if m else []):
            if r['binding'] and role_covers_path(r, m.group(1)) and r['name'] not in out:
                out.append(r['name'])
    return out


def held_locks(c, locks, thread_id):
    """A non-binding the worker PC job's locks plus what binding roles hold for it: the owners of its thread's area
    (area_held_locks) and of the repo paths its own locks name (lock_held_locks; 1.24: never the goal's text). Not
    capped at MAX_LOCKS: the job's own list was capped already, and the hub's additions must never make a dispatch fail."""
    added = area_held_locks(c, thread_id) + lock_held_locks(c, locks)
    # the job's own exclusions never cancel what the hub adds: ['host:*', '!host:the hub server'] still holds host:the hub server
    own = [str(k) for k in locks if not (str(k).startswith('!') and any(
        _lock_covers(str(k)[1:], a) or _lock_covers(a, str(k)[1:]) for a in added))]
    return norm_locks(own + added, cap=None)


def pre_route(c, skill, goal, thread_id):
    """route_role for a sub-job about to be created, run before any write (planners create several in one
    transaction; the embedder must not be called while this connection holds the writer). None when the skill
    is not generic, so create_job leaves it as named."""
    if skill not in GENERIC_SKILLS or not isinstance(goal, str):
        return None
    return route_role(c, goal, thread_id, asked=skill, fallback=skill)


def route_note(rt):
    """One line for job_status and the panel: 'backend-builder (router ...: ...)', 'web-builder (the goal names ...)'.
    1.30: which path decided rides along (the subscription router, the hashed scorer and why, a re-pick)."""
    if not rt:
        return None
    line = _route_note(rt)
    by, rp = rt.get('decided_by'), rt.get('repick') if isinstance(rt.get('repick'), dict) else None
    if by == 'subscription':
        line += ' [subscription router' + (', cached' if rt.get('cached') else '') + ']'
    elif by == 'hash':
        s = rt.get('subscription') if isinstance(rt.get('subscription'), dict) else {}
        line += (f" [hashed scorer: {str(rt.get('decided_why') or '')[:90]}"
                 + ('; subscription router asked' if s.get('state') == 'pending' else '')
                 + (f"; kept after the subscription router: {str(s.get('kept'))[:90]}" if s.get('kept') else '') + ']')
    if rp:
        line = (f"re-picked from {rp.get('from')}: " if rp.get('changed') else 'kept after the subscription router: ') + line
    return line


def _route_note(rt):
    w = rt.get('why')
    over = f"; over thread area {rt.get('area')}'s {rt.get('area_owner')}" if rt.get('area_owner') else ''
    if w == 'thread-area':
        return f"{rt['role']} (thread area {rt.get('area')}: {rt.get('detail') or 'a tie'})"
    if w == 'paths':
        ps = list(rt.get('paths') or [])
        return f"{rt['role']} (the goal names {', '.join(ps[:3]) + (f' +{len(ps) - 3}' if len(ps) > 3 else '')}{over})"
    if w == 'cosine':
        return f"{rt['role']} (cosine {rt.get('score', 0):.3f} on {rt.get('model')}{over})"
    if w == 'router':
        return (f"{rt['role']} (router {rt.get('router_model')}, confidence {float(rt.get('confidence') or 0):.2f}{over}: "
                f"{str(rt.get('router_why') or '')[:120]})")
    return f"no role matched, runs as {rt['role']} ({rt.get('detail') or 'no clear pick'})"


def job_route(r):
    try:
        v = json.loads(r['route'] or 'null')
    except (ValueError, TypeError, IndexError, KeyError):
        return None
    return v if isinstance(v, dict) else None


def _host_holds(h, rest):
    """A 'host:h' lock holds the other-namespace key whose part after the namespace is `rest`:
    the host itself or any key on it (service:h:…, container:h:…, file:h:…); host:* any key naming a host.
    Not 'repo:*' and the like: a namespace-wide '*' is about that namespace, not about a host."""
    return rest == h or rest.startswith(h + ':') or (h == '*' and ':' in rest)


def _lock_covers(a, b):
    """Lock key `a` holds all of key `b`: b equals a or lies under it (same namespace, a is '*' or b a '/'-path
    under a; in the host namespace also host:H over host:H:sub), or a is host:H and b is a key on host H."""
    na, _, ra = a.partition(':')
    nb, _, rb = b.partition(':')
    if na != nb:
        return na == 'host' and _host_holds(ra, rb)
    return ra == '*' or ra == rb or rb.startswith(ra + '/') or (na == 'host' and rb.startswith(ra + ':'))


def lock_conflict(a, b):
    """Two (positive) lock keys conflict. An exclusion ('!…') never conflicts by itself."""
    if a.startswith('!') or b.startswith('!'):
        return False
    na, _, ra = a.partition(':')
    nb, _, rb = b.partition(':')
    if na != nb:
        return (na == 'host' and _host_holds(ra, rb)) or (nb == 'host' and _host_holds(rb, ra))
    return (ra == '*' or rb == '*' or ra == rb or ra.startswith(rb + '/') or rb.startswith(ra + '/')
            or (na == 'host' and (ra.startswith(rb + ':') or rb.startswith(ra + ':'))))


def locks_overlap(xs, ys):
    """One job's locks against another job's (never a list merged from several jobs: exclusions are per job).
    A conflicting pair is skipped when the narrower key lies at or under an exclusion of the side holding the
    broader one; equal keys always conflict."""
    xs, ys = [str(k) for k in xs or []], [str(k) for k in ys or []]
    ex = [k[1:] for k in xs if k.startswith('!')]
    ey = [k[1:] for k in ys if k.startswith('!')]
    for a in xs:
        for b in ys:
            if not lock_conflict(a, b):
                continue
            ab, ba = _lock_covers(a, b), _lock_covers(b, a)
            if ab == ba:                    # the same key (or both '*'): no exclusion can apply
                return True
            deep, exc = (b, ex) if ab else (a, ey)
            if not any(_lock_covers(e, deep) for e in exc):
                return True
    return False


def job_locks(r):
    try:
        v = json.loads(r['locks'] or '[]')
        return [str(x) for x in v] if isinstance(v, list) else []
    except (ValueError, TypeError, IndexError, KeyError):
        return []


def _json_col(r, col):
    try:
        return json.loads(r[col]) if r[col] else None
    except (ValueError, TypeError, IndexError, KeyError):
        return None


def job_effects(r):
    """1.24: the job's declared effects (a list from EFFECTS), or None when none were declared."""
    v = _json_col(r, 'effects')
    return ([str(x) for x in v if str(x) in EFFECTS] or None) if isinstance(v, list) else None


def job_lock_notes(r):
    v = _json_col(r, 'lock_notes')
    return [str(x) for x in v] if isinstance(v, list) else []
