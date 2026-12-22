# PW Hub: jobs: dispatch, create, cancel, resolve, claim, job views, worker heartbeat and finish.
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

def clamp_priority(p, lo=-100, hi=100):
    try:
        return max(lo, min(hi, int(p or 0)))
    except (TypeError, ValueError):
        raise Refused('priority: an integer')


def gate_reason(sk, w):
    """Why a new job on skill row `sk` running on `w` waits for the owner before it runs, or None."""
    if sk['binding']:
        return f"skill {sk['name']!r} is binding: approve before it runs"
    # Anything that executes on the owner's PC (Claude Code with their shell, ssh and gh) waits for their
    # approval, whoever asked for it — a connector token or text in a goal is never enough.
    if w == WORKER_PC:
        return PC_GATE
    return None


PC_GATE = f'runs Claude Code on {WORKER_PC}: approve the goal before it runs'
# What a top-level dispatch with no skill and no worker falls back to when the role router has no pick (hubconf
# dispatch.default_skill): orchestrate, claude-code, or auto (orchestrate only when the planner has an API key).
DISPATCH_DEFAULT = str(hubconf.get('dispatch.default_skill') or 'auto').strip() or 'auto'
RUNNER_ENV = os.path.join(hubconf.DATA_DIR, 'runner.env')


def planner_key_seen():
    """True when runner.py's planner would have an Anthropic API key: ANTHROPIC_API_KEY in this process's
    environment, or a non-empty ANTHROPIC_API_KEY= line in <data_dir>/runner.env (the file the runner loads)."""
    if os.environ.get('ANTHROPIC_API_KEY', '').strip():
        return True
    try:
        with open(RUNNER_ENV, encoding='utf-8') as f:
            for line in f:
                k, _, v = line.strip().partition('=')
                if k.strip().removeprefix('export ').strip() == 'ANTHROPIC_API_KEY' and v.strip().strip('"\''):
                    return True
    except OSError:
        pass
    return False


def dispatch_default():
    """The skill a dispatch with no skill and no worker runs as when nothing better is picked."""
    if DISPATCH_DEFAULT != 'auto':
        return DISPATCH_DEFAULT
    return 'orchestrate' if planner_key_seen() else 'claude-code'


def dispatch_job(c, actor, goal, skill='', worker=None, thread_id=None, locks=None, priority=0, effects=None,
                 supersedes=None, report=None, via=None, model=None, source=None):
    """A top-level dispatch (connector, control panel, a home dashboard). Hub 1.9: a job queued on a thread with no
    explicit worker is handed to the console agent, which plans it and dispatches the machine work to the
    skill asked for (or any other) as its own sub-jobs. Jobs with no thread, an explicit worker, or while
    the handoff is unavailable (switched off, the day's budget spent, no console worker) route as before.
    1.16: a skill left unset ('') or generic (claude-code) goes through route_role; the role it picks is what the
    job runs as, or (thread jobs) what the console agent is told the hub picked. Unset with no pick keeps the old
    default, orchestrate (claude-code when the worker named is the worker PC); hubconf dispatch.default_skill can
    change that default (auto: claude-code while the planner has no API key).
    1.24: `effects` (EFFECTS, closed list) is what the dispatcher declares the job does; stored on the job (and on a
    console handoff, for the sub-jobs it plans) and read by the auto-approver before any goal-text rule.
    `supersedes` (1.20 settled outcome): earlier job ids this job replaces or finishes (create_job checks them; a
    thread job handed to the console agent carries them on its console job). Only ids in the dispatch's reach are
    kept (reconcile.dispatch_supersedes: on its thread; a person's dispatch also a job its goal names as 'job N',
    an agent's never); the rest are dropped and listed in `report` (a dict: report['supersedes_dropped']) for the
    caller's reply. via='mcp' (the connector's dispatch tool): an agent's dispatch whatever the client's scopes: no
    goal-named ids, its links recorded as an agent's, its job.created event marked via 'mcp'.
    1.28: while the API credit is exhausted (credit_exhausted) a dispatch with no worker goes straight to the worker PC (its
    Claude Code subscription) as a dispatch to that worker would: a hub skill is routed again (route_role), and the
    job's api records the subscription and why.
    1.40: `model` (norm_model: auto/'' the tier, claude-opus-5-5, fable, selfhosted) and `source` (closed list,
    JOB_SOURCES). After route_role the router's model step (route_model) picks the job's model: selfhosted when the
    dispatch names it (a: the Selfhosted Console names it too) or its role is in selfhosted_auto_roles and the goal
    selfhosted job runs on the worker PC (its Ollama), never through the console agent, under the same role, locks,
    gate and auto-approver as any job."""
    skill = (skill or '').strip()
    want_model, source = norm_model(model), norm_source(source)       # refused now, before any job exists
    local = want_model == SELFHOSTED
    if local and selfhosted_parked(c):     # 1.43: refused now, before any job exists
        raise Refused(SELFHOSTED_PARKED_NOTE + ': dispatch it without model selfhosted')
    if local and worker not in (None, WORKER_PC):
        raise Refused(f'model selfhosted runs on {WORKER_PC} (its Ollama), not on {worker}')
    effects = norm_effects(effects)                       # refused now if unknown, before any job exists
    # refused now if malformed, before anything is created; out of reach: dropped, reported
    supersedes, dropped = reconcile.dispatch_supersedes(c, supersedes, thread_id, goal, actor, via=via)
    if report is not None:
        report['supersedes_dropped'] = dropped
    if dropped:
        emit(c, actor, 'dispatch.supersedes_dropped', None, {'dropped': dropped, 'thread_id': thread_id})
    sk0 = c.execute('SELECT worker FROM skills WHERE name = ?', (skill,)).fetchone() if skill else None
    if skill and not sk0:
        raise Refused(f'no skill named {skill!r} — call skills() for the list')
    rt, sub, asked = None, worker is None and skill != 'infra-gate' and bool(credit_stopped(c)), skill
    if sub:     # 1.28: no API credit: the worker PC's subscription, whatever would have called the API (console, hub skills)
        worker, skill = WORKER_PC, skill if sk0 and sk0['worker'] == WORKER_PC else ''
    if (not skill or skill in GENERIC_SKILLS) and worker in (None, WORKER_PC):
        rt = route_role(c, goal, thread_id, asked=skill or asked, who=actor,
                        fallback=skill or ('claude-code' if worker == WORKER_PC or local else dispatch_default()))
        skill = rt['role']
    skill = skill or ('claude-code' if local else 'orchestrate')
    # 1.40, the router's model step: (c) only where the job could run on the worker PC (no other worker named)
    jm, jm_why = route_model(c, skill, goal, want_model, source) if worker in (None, WORKER_PC) else (want_model, '')
    if jm and not jm_why:
        jm_why = f'(a) the dispatch named {jm}'
    if rt is not None and jm_why:
        # route['model'] is already the scorer's model id (cosine picks): the step's pick is route['job_model']
        rt['job_model'], rt['model_why'] = jm or 'tier', jm_why
    if jm == SELFHOSTED:
        worker = WORKER_PC                                 # local: the worker PC's Ollama, never the console agent
    # an explicitly named model (fable / claude-opus-5-5) skips the console agent, as selfhosted does: its handoff
    # gap a): so does any model the router's model step picked (jm), and a redispatch passes the original's model on
    if CONSOLE_ON and thread_id and not worker and not (want_model or jm) and skill not in (CONSOLE_SKILL, 'infra-gate'):
        want = norm_locks(locks)                         # refused now if malformed, not when it goes back
        why = console_block(c)
        if why is None:
            if rt and isinstance(rt.get('subscription'), dict) and rt['subscription'].get('state') == 'wanted':
                # kept (area, owner, fallback): console_unroute asks the subscription again if it comes back to the worker PC
                rt['subscription'] = dict(rt['subscription'], state='not queued',
                                          why='handed to the console agent, which routes its sub-jobs')
            jid = create_job(c, actor, goal, skill=CONSOLE_SKILL, thread_id=thread_id, priority=priority, effects=effects,
                             supersedes=supersedes, via=via, source=source)
            c.execute('UPDATE jobs SET handoff = ?, route = ? WHERE id = ?',
                      (json.dumps({'skill': skill, 'locks': want, **({'route': rt} if rt else {}),
                                   **({'effects': effects} if effects is not None else {})}),
                       json.dumps(rt) if rt else None, jid))
            emit(c, actor, 'job.handoff', jid, {'to': CONSOLE_SKILL, 'asked': skill, 'thread_id': thread_id,
                                                **({'route': route_note(rt)} if rt else {})})
            return jid
        emit(c, actor, 'console.fallback', None, {'skill': skill, 'thread_id': thread_id, 'why': why})
    jid = create_job(c, actor, goal, skill=skill, worker=worker, thread_id=thread_id, locks=locks, priority=priority,
                     route=rt or False, effects=effects, supersedes=supersedes, via=via, model=jm, model_why=jm_why,
                     source=source)
    if sub:
        c.execute('UPDATE jobs SET api = ? WHERE id = ?', (json.dumps({'path': 'subscription', 'why': credit_why(c)}), jid))
    return jid


INHERITED_EFFECTS = ('server-change', 'db-write', 'message')


def create_job(c, actor, goal, skill='orchestrate', parent=None, worker=None, thread_id=None, human_reason=None,
               locks=None, priority=0, route=None, same_locks=None, link=None, effects=None, supersedes=None,
               via=None, model=None, model_why=None, source=None, hold=None):
    """`route` (1.16): None routes a generic skill (claude-code) through route_role here (planners' sub-jobs);
    False never routes; a dict is a pick dispatch_job already made, stored as is.
    1.20, the reconciler's continuations: `same_locks` is another job's exact lock list (kept as it is: no defaults,
    no cap, the binding roles' locks it already holds), and `link` = (continuation_of, cont_root) is stored before the
    pre-run gate looks at the job. `supersedes` (1.20 settled outcome): earlier job ids this job replaces or finishes
    (refused unless each is an existing job); the reconciler never continues a job a live or finished one supersedes.
    via='mcp': created over the MCP connector (job.created says so: an agent's job and links, whatever the scopes).
    1.24: `effects`, the job's declared effects (norm_effects: None = none declared), stored before the gate looks.
    1.40: `model` ('' the tier, claude-opus-5-5, fable, selfhosted), `model_why` (the model step's reason) and
    `source` (JOB_SOURCES). An selfhosted job runs on the worker PC (a hub skill too: its text work runs there on
    the local model), never a binding role or a planner, and takes the lock host:<worker>:gpu.
    1.44, `hold` (the reconciler's post-merge continuations): the job is created 'waiting' with `hold` as its step,
    its gate reason recorded but not raised (no approver, no push) until the reconciler releases it."""
    sk = c.execute('SELECT * FROM skills WHERE name = ?', (skill,)).fetchone()
    if not sk:
        raise Refused(f'no skill named {skill!r} — call skills() for the list')
    model, source = norm_model(model), norm_source(source)
    if link and not model:
        pm = c.execute('SELECT model, model_why FROM jobs WHERE id = ?', (link[0],)).fetchone()   # before the checks)
        if pm and pm['model'] and not (pm['model'] == SELFHOSTED and selfhosted_parked(c)):   # 1.43: not while parked
            model, model_why = pm['model'], f"kept from job {link[0]}: {pm['model_why'] or pm['model']}"
    local = model == SELFHOSTED
    if local:
        if sk['binding'] or skill in ('orchestrate', CONSOLE_SKILL, 'infra-gate'):
            raise Refused(f'skill {skill!r} never runs on the local model: dispatch it without model selfhosted')
        if (worker or WORKER_PC) != WORKER_PC or sk['worker'] not in (WORKER_PC, 'hub'):
            raise Refused(f'model selfhosted runs on {WORKER_PC} only')
        worker = WORKER_PC
        if selfhosted_read_only(skill, c) and SELFHOSTED_READ_ONLY_NOTE not in str(model_why or ''):
            why = str(model_why or '')[:300 - len(SELFHOSTED_READ_ONLY_NOTE) - 2]   # the note always fits (300)
            model_why = f'{why}; {SELFHOSTED_READ_ONLY_NOTE}' if why else SELFHOSTED_READ_ONLY_NOTE
    effects = norm_effects(effects)
    sup = reconcile.norm_supersedes(c, supersedes)
    if link and link[0] not in sup:
        sup.append(link[0])
    locks = norm_locks(locks) if same_locks is None else norm_locks(same_locks, cap=None)
    asked_locks = list(locks or [])     # 1.25: what the dispatcher gave, before any role defaults (rule_tier reads these)
    priority = clamp_priority(priority, -10, 10)     # a dispatcher can nudge; the owner's "run next" (50) is out of its reach
    depth, root = 0, None
    if parent is not None:
        p = c.execute('SELECT depth, root_id, id, thread_id, effects FROM jobs WHERE id = ?', (parent,)).fetchone()
        if not p:
            raise Refused('no such parent job')
        # 1.24 pre-merge review: a sub-job never drops what its parent declared that waits for the owner. A planner (the
        # console agent, the runner's orchestrator) narrows the effects per sub-job; the held ones are kept on every one
        # than its effects declare as a hold, so a sub-job keeps the parent's server and database scope on record).
        # Before 1.24 a sub-job's gate never depended on how its root was cleared (root_cleared_by is the reviewer's
        held = [e for e in (job_effects(p) or []) if EFFECT_HELD.get(e) or e in INHERITED_EFFECTS]
        if held:
            effects = norm_effects((effects or []) + held)
        depth = p['depth'] + 1
        root = p['root_id'] or p['id']
        thread_id = thread_id or p['thread_id']
        if depth > MAX_DEPTH:
            raise Refused(f'job tree deeper than {MAX_DEPTH}')
    if route is None and skill in GENERIC_SKILLS and worker in (None, sk['worker']):
        route = route_role(c, goal, thread_id, asked=skill, fallback=skill, who=actor)
        if route['role'] != skill:
            skill = route['role']
            sk = c.execute('SELECT * FROM skills WHERE name = ?', (skill,)).fetchone()
    route = route if isinstance(route, dict) else None
    w = worker or sk['worker']
    if w != sk['worker'] and not local:
        raise Refused(f"skill {skill!r} runs on {sk['worker']}; pick a skill that runs on {w} instead")
    if model and not local and w != WORKER_PC:
        # that isn't it is refused, never stored as one thing and run as another
        runs = DECIDER_MODEL if skill == CONSOLE_SKILL else MODEL_FLOOR
        if model != {'claude-fable-5-1': 'fable'}.get(runs, runs):
            raise Refused(f'model {model}: skill {skill!r} runs on {w}, where jobs run on {runs}; dispatch it with '
                          f'model auto or {runs}, or pick a skill that runs on {WORKER_PC}')
    status = 'queued'
    human_reason = human_reason or gate_reason(sk, w)
    if human_reason:
        status = 'needs_human'
    if hold:            # 1.44: held for a PR's merge and deploy; the gate (human_reason) is raised on release
        status = 'waiting'
    if same_locks is None:
        # omitted or empty: the role's defaults (1.16); a hub skill's text work on the local model has none of its own
        locks = locks or (default_locks(skill, w, c) if sk['worker'] == w else [])
    if local:       # 1.40: one local model run at a time on that machine's GPU (beside gpu-builder's jobs too)
        gpu = f'host:{w}:gpu'
        locks = list(locks or []) + ([gpu] if gpu not in (locks or []) else [])
    notes = []
    if w == WORKER_PC and not sk['binding']:
        # never beside a binding role on its host or its files; a continuation's exact list (same_locks) gets them
        # too, for its own thread and locks (only adds: the original's locks all stay). 1.24: from locks, not text
        locks = held_locks(c, locks, thread_id)
        notes = lock_notes(c, locks, goal)
    t = now()
    cur = c.execute('''INSERT INTO jobs (parent_id, root_id, depth, skill, goal, thread_id, worker, status,
                       human_reason, requested_by, created, updated, locks, priority, route, effects, lock_notes)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (parent, root, depth, skill, goal, thread_id, w, status, human_reason, actor, t, t,
                     json.dumps(locks), priority, json.dumps(route) if route else None,
                     json.dumps(effects) if effects is not None else None, json.dumps(notes) if notes else None))
    jid = cur.lastrowid
    if root is None:
        c.execute('UPDATE jobs SET root_id = ? WHERE id = ?', (jid, jid))
    if hold:
        c.execute('UPDATE jobs SET step = ? WHERE id = ?', (str(hold)[:300], jid))
    if link:            # 1.20: the unique index refuses a second continuation of one job here, before any gate
        c.execute('UPDATE jobs SET continuation_of = ?, cont_root = ? WHERE id = ?', (link[0], link[1], jid))
    if w == WORKER_PC and not local:
        # 1.25: the worker tier (closed set), sent on the claim as model + effort. A continuation keeps the tier of the
        # job it continues (an escalation included); else the router's pick, else rule_tier
        prev = c.execute('SELECT tier, tier_why, tier_escalated FROM jobs WHERE id = ?', (link[0],)).fetchone() if link else None
        if prev and prev['tier'] in TIERS:
            tier, tier_why, esc = prev['tier'], f"kept from job {link[0]}: {prev['tier_why'] or prev['tier']}"[:200], prev['tier_escalated'] or 0
        else:
            (tier, tier_why), esc = job_tier_fields(route, goal, asked_locks), 0
        # 1.40: a Claude model the dispatch named sets the tier (fable) or keeps it on opus (never below the floor)
        if model == 'fable':
            tier, tier_why = 'fable', ('model: ' + (model_why or 'fable named'))[:200]
        elif model == 'claude-opus-5-5' and tier == 'fable':
            tier, tier_why = 'opus-high', ('model: ' + (model_why or 'opus named') + f' ({tier_why})')[:200]
        c.execute('UPDATE jobs SET tier = ?, tier_why = ?, tier_escalated = ? WHERE id = ?', (tier, tier_why, esc, jid))
    if model or source:
        blocked = None
        if local:          # shown once queued (approved); a held job carries it to the queue
            o = (local_state(c, w) or {}).get(SELFHOSTED)
            if o and not o.get('up'):
                blocked = SELFHOSTED_BLOCKED + (f": {o.get('why')}" if o.get('why') else '')
        c.execute('UPDATE jobs SET model = ?, model_why = ?, source = ?, blocked = ? WHERE id = ?',
                  (model, str(model_why or '')[:300] or None, source, blocked, jid))
    if sup:             # 1.20 settled outcome: the earlier jobs it replaces or finishes
        c.execute('UPDATE jobs SET supersedes = ? WHERE id = ?', (json.dumps(sorted(sup)), jid))
    if route and route_sub_queue(c, jid, route, asked_locks, w) is not None:
        # 1.30: a hash pick made because the API could not run: the worker PC's subscription router is asked (or the
        # route says why not); its answer may re-pick this job before any claim (route_repick)
        c.execute('UPDATE jobs SET route = ? WHERE id = ?', (json.dumps(route), jid))
    emit(c, actor, 'job.created', jid, {'skill': skill, 'worker': w, 'status': status, 'parent': parent,
                                        'locks': locks, 'priority': priority,
                                        **({'model': model, 'model_why': str(model_why or '')[:300]} if model else {}),
                                        **({'source': source} if source else {}),
                                        **({'effects': effects} if effects is not None else {}),
                                        **({'lock_notes': notes} if notes else {}),
                                        **({'route': route_note(route)} if route else {}),
                                        **({'via': 'mcp'} if via == 'mcp' else {}),
                                        **({'supersedes': sorted(sup),
                                            'supersedes_source': 'system' if link else reconcile.link_source(c, actor, via)}
                                           if sup else {})})
    if status == 'needs_human' and human_reason == PC_GATE:
        approver_park(c, actor, jid)               # 1.11: the auto-approver's reviewer, or the owner as before
    elif status == 'needs_human':
        emit(c, actor, 'job.needs_human', jid, {'reason': human_reason})
    return jid


def cancel_tree(c, actor, jid):
    """Cancel a job and everything under it. 1.27: a RUNNING job on a worker that polls for a cancel (cancel_can_stop)
    keeps its claim with cancel_state 'stopping': the worker sees it on its next poll (worker/jobs-state, every 15 s),
    ends the session's whole process tree, reports the worktree (left on disk) and the hub marks it 'stopped'. Its
    locks stay held until then (cancel_holding). From the cancel on the hub refuses the job's writes (cancel_refusal)."""
    if not c.execute('SELECT 1 FROM jobs WHERE id = ?', (jid,)).fetchone():
        raise Refused('no such job')
    ids, frontier = [jid], [jid]
    while frontier:
        nxt = [x['id'] for x in c.execute(f"SELECT id FROM jobs WHERE parent_id IN ({','.join('?' * len(frontier))})", frontier)]
        ids += nxt
        frontier = nxt
    q, t = ','.join('?' * len(ids)), now()
    # the sessions still running on a worker that ends them on a cancel: {job id: the claiming client}
    live = {x['id']: x['claimed_by'] for x in c.execute(
        f"SELECT id, claimed_by FROM jobs WHERE id IN ({q}) AND status = 'running' AND claimed_by IS NOT NULL "
        "AND worker = ?", ids + [WORKER_PC]).fetchall() if cancel_can_stop(c, x['claimed_by'])}
    n = c.execute(f"UPDATE jobs SET status='cancelled', claimed_by=NULL, cancel_at=?, updated=? WHERE id IN ({q}) "
                  "AND status NOT IN ('done','failed','declined','cancelled','resolved')", [t, t] + ids).rowcount
    for x, who in live.items():
        # the claim stays with that worker until it reports the session stopped (cancel_report)
        c.execute("UPDATE jobs SET cancel_state='stopping', claimed_by=?, cancel_nonce=NULL, cancel_nonce_by=NULL "
                  'WHERE id=?', (who, x))
    live = sorted(live)
    emit(c, actor, 'job.cancelled', jid, {'count': n, **({'stopping': live} if live else {})})
    return n


def resolve_failed_rows(c, actor, jid, note=''):
    """1.8: clear a failed job (and its failed descendants) that was fixed some other way. Status goes
    failed -> resolved; the original output/error stay on the row, the note goes in human_answer and
    on the event bus. Only touches 'failed' rows, so it can never restart or approve anything."""
    r = c.execute('SELECT id, root_id, status FROM jobs WHERE id = ?', (jid,)).fetchone()
    if not r:
        raise Refused('no such job')
    root = r['root_id'] or r['id']
    rows = [x['id'] for x in c.execute("SELECT id FROM jobs WHERE (id = ? OR root_id = ?) AND status = 'failed'",
                                       (jid, jid if root == jid else -1))]
    if not rows:
        raise Refused(f"job {jid} is '{r['status']}', not failed: nothing to clear")
    note = (note or '').strip()[:1000] or 'resolved outside the hub'
    c.execute(f"UPDATE jobs SET status='resolved', human_answer=?, claimed_by=NULL, updated=? "
              f"WHERE id IN ({','.join('?' * len(rows))})", [note, now()] + rows)
    emit(c, actor, 'job.resolved_failed', jid, {'count': len(rows), 'note': note})
    return rows


def _ago(t):
    return None if not t else max(0, int(now() - t))


def job_alive(r):
    """proc_alive as shown: the heartbeat's value while the job runs (or a console job waits on sub-jobs); after
    that only what the worker reported when it finished (1.13), never a stale beat from before the job ended."""
    v = r['proc_alive'] if r['status'] in ('running', 'waiting') else r['ended_alive']
    return None if v is None else bool(v)


def attempt_note(r):
    """'attempt 2 of 2 · previous attempt: timed out: no activity for 30 minutes' on a job that is running (or
    queued) again after a failed attempt; None otherwise."""
    last = r['prev_error'] if r['status'] == 'running' else (r['error'] or r['prev_error'])   # queued: not moved yet
    if r['status'] not in ('running', 'queued') or not last:
        return None
    first = ' '.join(str(last).strip().split('\n', 1)[0].split())[:120]
    n = min(max(r['attempts'] or 0, 1), MAX_ATTEMPTS)     # re-runs after an answer also count claims: never "3 of 2"
    return (f'attempt {n} of {MAX_ATTEMPTS} · ' if r['status'] == 'running' else '') + f'previous attempt: {first}'


def _col(r, k):
    """r[k], None when the row has no such column (a narrow SELECT, a db from before the column)."""
    try:
        return r[k]
    except (IndexError, KeyError):
        return None


def job_view(r, full=False, c=None):
    d = {'id': r['id'], 'parent_id': r['parent_id'], 'root_id': r['root_id'], 'depth': r['depth'],
         'skill': r['skill'], 'goal': r['goal'] if full else r['goal'][:300], 'worker': r['worker'],
         'status': r['status'], 'thread_id': r['thread_id'], 'attempts': r['attempts'],
         'human_reason': r['human_reason'], 'created': iso(r['created']), 'updated': iso(r['updated']),
         'claimed_at': iso(r['claimed_at']), 'heartbeat_at': iso(r['heartbeat_at']),
         'last_activity': iso(r['last_activity']), 'step': r['step'],
         'proc_alive': job_alive(r),
         'hb_ago_s': _ago(r['heartbeat_at']), 'activity_ago_s': _ago(r['last_activity']),
         'claimed_ago_s': _ago(r['claimed_at']), 'locks': job_locks(r), 'priority': r['priority'] or 0,
         'requested_by': r['requested_by'],
         # 1.6: what the job asked (if it stopped on a question, not a gate), the options it offered and the advisor
         'question': r['question'] if r['status'] == 'needs_human' and is_question(r) else None,
         'options': job_options(r) if r['status'] == 'needs_human' and is_question(r) else [],
         'recommended': r['recommended'] if r['status'] == 'needs_human' and is_question(r) else None,   # 1.15
         'question_sha': sha(r['question'] or '')[:16] if r['status'] == 'needs_human' and is_question(r) else None,
         # 1.15: False when a bare Approve would be refused (a choice and no recommendation): the card hides it
         'bare_ok': not (r['status'] == 'needs_human' and is_question(r) and not r['recommended']
                         and (job_options(r) or legacy_choices(r['question']))),
         'advice_state': r['advice_state'], 'advisor_streak': r['advisor_streak'] or 0,
         # 1.11: the auto-approver on the pre-run gate (state, and the reason shown as "auto-approved: ..." or a hold)
         'approve_state': r['approve_state'], 'approve_note': r['approve_note'],
         # 1.9: the console conversation that is a console-agent job's working log, and what it has spent
         'convo': r['convo'], 'console_usd': round(r['console_usd'], 4) if r['console_usd'] else None}
    rt = job_route(r)          # 1.16: the role router's pick for a job left generic (None: the skill was named)
    d['role'] = r['skill']
    d['route'] = ({'asked': rt.get('asked'), 'role': rt.get('role'), 'why': rt.get('why'), 'note': route_note(rt),
                   **{k: rt[k] for k in ('area', 'score', 'model', 'detail', 'candidates', 'paths', 'area_owner',
                                       'owner_score', 'router_model', 'confidence', 'router_why',
                                       # 1.30: which path decided (paths | api | subscription | hash | off) and why,
                                       # the subscription request, the first pick and the re-pick
                                       'decided_by', 'decided_why', 'cached', 'subscription', 'first', 'repick')
                      if k in rt}} if rt else None)
    # 1.40: the effective model (selfhosted, or the tier's / decider's / floor's Claude model), what the dispatch or
    # the router's model step asked ('' the tier), why, who sent it (source) and the 'blocked: model offline' line
    d['model'] = job_model(r)
    d['model_asked'], d['model_why'] = _col(r, 'model') or '', _col(r, 'model_why')
    d['source'], d['blocked'] = _col(r, 'source') or '', _col(r, 'blocked') if r['status'] == 'queued' else None
    local = d['model'] == SELFHOSTED
    d['read_only'] = bool(local and selfhosted_read_only(r['skill'], c))
    d['tier'] = job_tier(r) if r['worker'] == WORKER_PC and not local else None       # 1.25: the worker tier and why
    d['tier_why'] = r['tier_why'] if r['worker'] == WORKER_PC and not local else None
    d['tier_escalated'] = bool(r['tier_escalated']) if r['worker'] == WORKER_PC else False
    d['effects'] = job_effects(r)            # 1.24: what the dispatcher declared (None: nothing declared)
    d['lock_notes'] = job_lock_notes(r)      # 1.24: binding roles' paths the goal names that no lock holds
    d['max_attempts'] = MAX_ATTEMPTS
    d['attempt_note'] = attempt_note(r)
    d['api'] = job_api(r)                   # 1.21: credit or subscription, and what the credit runs cost
    d['fuse'] = job_fuse(r)                 # 1.37: the session's tokens against the fuse lines (the worker's report)
    if not d['api'] and r['worker'] in ('console', 'hub') and r['skill'] != 'infra-gate':
        # 1.32: an API-only job (the console agent, runner.py) is on the API credit until it is handed to the subscription
        d['api'] = {'path': 'credit', 'usd': d['console_usd'], 'model': None, 'derived': True,
                    'why': 'the console agent on the Messages API' if r['worker'] == 'console' else "the hub's runner on the Messages API"}
    if d['api'] and r['status'] != 'running':
        d['api'].pop('running', None)       # a beat's "running" never outlives the run
    d.update(reconcile.job_fields(r))       # 1.20: continuation_of, cont_root and the reconciler's flag
    d['cancel_state'] = r['cancel_state'] if 'cancel_state' in r.keys() else None  # noqa: SIM118  1.27: stopping / stopped / stop_failed
    nb = r['not_before']
    d['not_before'] = iso(nb) if nb and nb > now() else None          # rate-limit back-off still running
    d['not_before_in_s'] = int(nb - now()) if nb and nb > now() else None
    if full:
        d.update(output=r['output'], error=r['error'], human_answer=r['human_answer'], prev_error=r['prev_error'])
    elif r['output']:
        d['output_preview'] = r['output'][:400]
    return d


def cut_text(s, n):
    """1.38: text cut to n characters, the cut marked with an ellipsis; None and short text unchanged."""
    if not isinstance(s, str) or len(s) <= n:
        return s
    return s[:n - 1] + '…'


ACTIVE_STATUSES = ('queued', 'running', 'waiting', 'needs_human')


def job_prs_worked(r):
    """The PR numbers the worker reported for the job (jobs.work.prs, reconcile.record_work), [] for none."""
    try:
        w = json.loads(r['work']) if 'work' in r.keys() and r['work'] else None     # noqa: SIM118
    except ValueError:
        return []
    return [p for p in (w.get('prs') or []) if isinstance(p, int)] if isinstance(w, dict) else []


LOCAL_CHECK_GOAL = ('Run your pre-merge review and the verifier on PR #{pr} (opened by job #{jid}, run on the local model), with '
                    'the original request from job #{jid}. Fix only what their findings name, nothing beyond them. Record '
                    'hub/review only on a SHIP verdict, then gh pr ready; on FIX FIRST fix and re-run once, then ask.')


def local_check_child(c, actor, r):
    """1.40: a local (selfhosted) job that finished with a PR gets a Claude child job per PR (claude-opus-5-5, under
    the same role router as any job: claude-code here): pre-merge review and the verifier, fixes only for their findings,
    hub/review recorded only on SHIP. The local run itself may not post it (its claim's `rules`). A text-only job
    (no PR) gets none. Returns the new job ids. Never raises: the finish matters more than the follow-up."""
    made = []
    if selfhosted_read_only(r['skill'], c):   # option A: a read-only local run opens no PR, so there is nothing to check
        return made
    try:
        r = c.execute('SELECT * FROM jobs WHERE id = ?', (r['id'],)).fetchone()      # its work, as just recorded
        locks = [x for x in job_locks(r) if not x.startswith('host:')] or None    # the PR's files; never the GPU lane
        for pr in job_prs_worked(r)[:5]:
            if c.execute("SELECT 1 FROM jobs WHERE parent_id = ? AND goal LIKE ?", (r['id'], f'%PR #{pr} %')).fetchone():
                continue
            made.append(create_job(c, 'hub', LOCAL_CHECK_GOAL.format(pr=pr, jid=r['id']), skill='claude-code',
                                   parent=r['id'], worker=WORKER_PC, thread_id=r['thread_id'], locks=locks,
                                   priority=r['priority'] or 0, route=False, model='claude-opus-5-5',
                                   model_why=f"the Claude check of local job #{r['id']}'s PR #{pr}"))
        if made:
            emit(c, actor, 'job.local_check', r['id'], {'children': made, 'prs': job_prs_worked(r)[:5]})
    except Exception as e:                  # noqa: BLE001
        emit(c, 'hub', 'job.local_check_failed', r['id'], {'error': f'{type(e).__name__}: {str(e)[:200]}'})
    return made


def job_row(r):
    """1.38: the compact job row the MCP read tools (list_jobs, thread_context, hub_summary) return by default: id,
    status, role, worker, thread_id, created, updated, goal (160 chars), and when set human_reason (200), recommended
    (120, a needs_human question's), prs (the job's PR numbers), fuse_used (its session tokens), and (1.40) model
    (when one was asked for), source and blocked (a queued local job's 'blocked: model offline' line), and (1.44)
    note (a done job whose after-merge steps are held, run or dropped). An empty field is left out. The full record
    is job_view (job_status, or detail=true on those tools)."""
    d = {'id': r['id'], 'status': r['status'], 'role': r['skill'], 'worker': r['worker'], 'thread_id': r['thread_id'],
         'goal': cut_text(r['goal'] or '', 160), 'created': iso(r['created']), 'updated': iso(r['updated'])}
    if _col(r, 'model'):            # 1.40: the model the job was asked for (selfhosted, fable, claude-opus-5-5)
        d['model'] = job_model(r)
    if _col(r, 'source'):
        d['source'] = r['source']
    if r['status'] == 'queued' and _col(r, 'blocked'):
        d['blocked'] = cut_text(r['blocked'], 240)
    if r['human_reason']:
        d['human_reason'] = cut_text(r['human_reason'], 200)
    note = reconcile.status_note(r)     # 1.44: 'done, continued: waiting on PR #N ...', never a plain done
    if note:
        d['note'] = note
    if r['recommended'] and r['status'] == 'needs_human' and is_question(r):
        d['recommended'] = cut_text(r['recommended'], 120)
    prs = job_prs_worked(r)
    if prs:
        d['prs'] = prs
    f = job_fuse(r)
    if isinstance(f, dict) and f.get('used') is not None:
        d['fuse_used'] = f['used']
    return d


def job_tree(c, jid):
    r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
    if not r:
        raise Refused('no such job')
    root = c.execute('SELECT * FROM jobs WHERE id = ?', (r['root_id'] or r['id'],)).fetchone()
    rows = c.execute('SELECT * FROM jobs WHERE root_id = ? ORDER BY depth, id', (root['id'],)).fetchall()
    by_parent = {}
    for x in rows:
        by_parent.setdefault(x['parent_id'], []).append(x)

    def build(x):
        v = job_view(x, full=True, c=c)
        v['children'] = [build(ch) for ch in by_parent.get(x['id'], []) if ch['id'] != x['id']]
        return v
    return with_ctx(c, [build(root)])[0]


def day_key(t):
    """The owner's calendar day of unix time t (owner.timezone, as day_start): 'YYYY-MM-DD'."""
    d0 = day_start(t)
    return (datetime.fromtimestamp(d0 + 3 * 3600, _TZ) if _TZ is not None
            else datetime.fromtimestamp(d0 + 3 * 3600)).strftime('%Y-%m-%d')


def ingest_tokens(c, jid, worker, recs, body=None):
    """1.26: a job's token records (heartbeat, finish or a console spend) into tokens.py's tables. `body` (a worker's
    heartbeat / finish): its ctx_window {model: tokens} and main_model; only the job's main model's window is used."""
    windows, main = reported_windows(body), (body or {}).get('main_model') if isinstance(body, dict) else None
    if not recs and not windows:
        return None
    lo, hi = ctx_thresholds(c)
    return tokens.ingest(c, jid, worker, recs if isinstance(recs, list) else [], day_key, lo, hi, windows=windows,
                         main_model=str(main) if main else None)


def reported_windows(body):
    """Claude Code's own windows from a worker body's ctx_window {model: tokens}, checked (at most 8 models)."""
    w = body.get('ctx_window') if isinstance(body, dict) else None
    if not isinstance(w, dict):
        return None
    vals = {}
    for k, v in list(w.items())[:8]:
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        if tokens.MODEL_RE.fullmatch(str(k)) and 1000 <= v <= 10_000_000:
            vals[str(k)] = v
    return vals or None


def hhmm_owner(t):
    """HH:MM of unix time t in the owner's zone (owner.timezone, as the rest of the hub), '--:--' without one."""
    if not t:
        return '--:--'
    return (datetime.fromtimestamp(t, _TZ) if _TZ is not None else datetime.fromtimestamp(t)).strftime('%H:%M')


def with_ctx(c, views):
    """Put the light context rollup (`ctx`, 1.26) on job views, one query for all of them; nested children too."""
    flat = []

    def walk(vs):
        for v in vs or []:
            flat.append(v)
            walk(v.get('children'))
    walk(views)
    if not flat:
        return views
    lo, hi = ctx_thresholds(c)
    got = tokens.views_for(c, [v['id'] for v in flat], lo, hi, iso)
    for v in flat:
        v['ctx'] = got.get(v['id'])
    return views


def job_tokens(c, jid, limit=1500):
    """GET /api/jobs/<id>/tokens and job_status: the rollup and the job's records (oldest first)."""
    if not c.execute('SELECT 1 FROM jobs WHERE id = ?', (jid,)).fetchone():
        raise Refused('no such job')
    lo, hi = ctx_thresholds(c)
    v = tokens.views_for(c, [jid], lo, hi, iso).get(jid)
    return {'job_id': jid, 'ctx': v, 'turns': tokens.turns_of(c, jid, max(1, min(4000, int(limit or 1500)))),
            'thresholds': {'compact_pct': lo, 'critical_pct': hi}}


def resolve_job(c, actor, jid, decision, answer=None, priority=None, shown_rec=None, shown_q=None):
    r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
    if not r or r['status'] != 'needs_human':
        raise Refused('that job is not waiting on a human')
    if decision not in ('approve', 'decline', 'answer'):
        raise Refused('decision: approve, decline or answer')
    pr = (r['priority'] or 0) if priority is None else clamp_priority(priority)
    bare = decision == 'approve' and not (answer or '').strip() and is_question(r)
    cur = r['recommended'] if bare else None
    if bare and shown_rec is not None and (shown_rec != (cur or '') or
                                           (shown_q is not None and shown_q != sha(r['question'] or '')[:16])):
        # 1.15: the card was drawn for another question (or none): never approve a recommendation the owner didn't see
        raise Refused(f'job {jid} has asked again since the card was drawn: reload it')
    rec = cur if bare and shown_rec is not None else None      # needs the recommendation (and question) the caller showed
    if rec:
        # 1.15: a bare Approve on a question approves the option the job recommended, and the job is told so in
        # of the recommendation (job.resolved, an external ledger), not as an answer they typed.
        answer = f'{RECOMMEND_ANSWER} (You recommended: {rec[:300]})'
    elif bare and (job_options(r) or legacy_choices(r['question'])):
        # a bare "approved" is no answer to "A or B?": the job would rerun none the wiser (1.14's rule, kept)
        raise Refused(f"job {jid} asked you to choose" + (f" ({' / '.join(o.split(':')[0] for o in job_options(r))})"
                                                          if job_options(r) else '') + ': send the option or a reply as the answer')
    # the owner (or a human-driven client) answered: the advisor's run of answers on this job starts over
    c.execute("UPDATE jobs SET recommended=NULL, advisor_streak=0, advice_state=CASE WHEN advice_state IN ('pending','advising') "
              "THEN 'human' ELSE advice_state END, approve_state=CASE WHEN approve_state IS NULL OR approve_state='approved' "
              "THEN approve_state ELSE 'human' END WHERE id=?", (jid,))     # their decision wins over the approver's
    if decision == 'decline':
        c.execute("UPDATE jobs SET status='declined', human_answer=?, updated=? WHERE id=?", (answer, now(), jid))
    else:
        # binding gate cleared: mark so the runner doesn't stop it again. Approving can also bump the
        # job's priority (the panel's "Approve, run next"): claim order is priority DESC, depth DESC, id.
        if (r['human_reason'] or '').startswith(RATE_PARK):
            # a retry after rate limits, not an approval of anything new: the job's earlier answer stands
            c.execute("UPDATE jobs SET status='queued', human_reason=NULL, rate_requeues=0, priority=?, updated=? WHERE id=?",
                      (pr, now(), jid))
        else:
            c.execute("UPDATE jobs SET status='queued', human_answer=?, human_reason=NULL, rate_requeues=0, priority=?, "
                      "updated=? WHERE id=?", ((answer or 'approved'), pr, now(), jid))
    emit(c, actor, 'job.resolved', jid, {'decision': decision, 'priority': pr,
                                         **({'approved': 'recommendation', 'recommended': rec[:300]} if rec else {})})
    return {'recommended': rec[:300], 'sent': answer} if rec else {}


STALE_S = 45 * 60


def stale_claims(c, worker):
    """Claims with no heartbeat for 45 minutes (the worker or its slot died mid-job) go back to the queue;
    handed out 21 times by a slot that died on every run): failed once the job has had MAX_ATTEMPTS claims. 1.27: a
    check that run left running did not complete (incomplete, never passed)."""
    why = 'the worker stopped reporting (45 minutes without a heartbeat)'
    for x in c.execute("SELECT id, attempts, claimed_by FROM jobs WHERE status='running' AND worker=? AND "
                       "COALESCE(heartbeat_at, claimed_at) < ?", (worker, now() - STALE_S)).fetchall():
        last = (x['attempts'] or 0) >= MAX_ATTEMPTS        # the same follow-ups as a reported failure (finish_job)
        finish_job(c, x['claimed_by'], x['id'], False, no_retry=last, error=(
            f"{why} on claim {x['attempts']} (a job gets {MAX_ATTEMPTS} attempts; every claim counts, re-runs after an answer too): failed, no attempts left"
            if last else why))
    # 1.40: a local (selfhosted) run has no token fuse: its bound is wall time. Past wall_s plus a grace it is stale
    lim = selfhosted_cfg(c)['wall_s'] + SELFHOSTED_STALE_GRACE_S
    for x in c.execute("SELECT id, attempts, claimed_by FROM jobs WHERE status='running' AND worker=? AND model=? AND "
                       "claimed_at < ?", (worker, SELFHOSTED, now() - lim)).fetchall():
        last = (x['attempts'] or 0) >= MAX_ATTEMPTS
        finish_job(c, x['claimed_by'], x['id'], False, no_retry=last,
                   error=f'the local model run passed its wall time ({lim} s with the grace)')


def claim_job(c, worker, claimer, slots=None, local_models=None):
    """Hand the next queued job for `worker` to `claimer` (marks it running): highest priority first,
    then deepest (children before their parents' synthesis), then oldest. Skips jobs still inside a
    rate-limit back-off (not_before) and jobs whose locks conflict with any running job's. With
    `slots`, refuses once `claimer` already has that many jobs running.
    1.40: `local_models` is the worker's report of its local models ({'selfhosted': {up, why, tag}}). An selfhosted
    job goes only to a claim whose report says up (absent: an old worker, never); a down report marks the queued ones
    'blocked: model offline: <why>' (they stay queued) and an up report clears that. One local run at a time (a lane of
    max_parallel 1 for the model, beside the host:<worker>:gpu lock)."""
    lm = local_models_from(claimer, local_models)
    if lm:
        local_report(c, claimer, lm)
    if lm or selfhosted_parked(c):
        local_blocked_sync(c, worker, lm)     # 1.43: while parked, the queued local jobs say so
    local_up = bool(lm and lm[SELFHOSTED]['up'])
    stale_claims(c, worker)
    cancel_stop_timeouts(c)          # 1.27: a cancel nobody confirmed in 30 minutes is stop_failed, not stopping forever
    running = c.execute("SELECT id, claimed_by, locks, skill, model FROM jobs WHERE status='running'").fetchall()
    local_busy = any(x['model'] == SELFHOSTED for x in running)
    parked = selfhosted_parked(c)
    if slots is not None and sum(1 for x in running if x['claimed_by'] == claimer) >= slots:
        return None
    held = [job_locks(x) for x in running]      # per job: one job's '!' exclusions never apply to another's locks
    # 1.27: a cancelled job whose session is not confirmed stopped (stopping, stop_failed) may still be writing: its
    # locks stay held like a running job's until the worker reports it stopped (or STOP_FAILED_HOLD_S passes)
    held += [job_locks(x) for x in cancel_holding(c)]
    # 1.16, slots by role: a role's max_parallel (the GPU role: 1) caps its running jobs, and with 4+ slots the
    # last `checker_reserve` of this claimer's slots are kept for checker roles, so a review never waits behind
    # long builds. A checker may always take a free slot.
    metas = {x['name']: skill_meta(x) for x in c.execute('SELECT name, meta FROM skills').fetchall()}
    per_role = {}
    for x in running:
        per_role[x['skill']] = per_role.get(x['skill'], 0) + 1
    reserve = min(checker_reserve(c), slots - 1) if worker == WORKER_PC and slots is not None and slots >= 4 else 0
    builds = sum(1 for x in running if x['claimed_by'] == claimer and not metas.get(x['skill'], {}).get('checker'))
    r, reserved = None, []     # (priority, locks) of higher jobs that are blocked: lower ones may not take their keys
    sub_wait = route_sub_waiting(c, worker)      # 1.30: jobs whose subscription route answer may still re-pick them
    for q in c.execute("""SELECT * FROM jobs WHERE status='queued' AND worker=? AND COALESCE(not_before, 0) <= ?
                          ORDER BY COALESCE(priority, 0) DESC, depth DESC, id LIMIT 200""", (worker, now())).fetchall():
        ql, qp, qm = job_locks(q), q['priority'] or 0, metas.get(q['skill'], {})
        if q['id'] in sub_wait:
            reserved.append((qp, ql))     # held back, not passed over: a lower job may not take its keys meanwhile
            continue           # at most ROUTE_SUB_HOLD_S: then it is claimed with its hashed pick
        if _col(q, 'model') == SELFHOSTED and (not local_up or local_busy or parked):
            continue           # 1.40: the model is down / not reported (old worker), or its one lane is busy; 1.43: parked
        if reserve and not qm.get('checker') and builds >= slots - reserve:
            continue           # the reserved slot: only a checker may take it (its locks are not reserved for later)
        if (any(locks_overlap(ql, ls) for ls in held) or any(p > qp and locks_overlap(ql, ls) for p, ls in reserved)
                or (qm.get('max_parallel') and per_role.get(q['skill'], 0) >= qm['max_parallel'])):
            reserved.append((qp, ql))
            continue
        r = q
        break
    if not r:
        return None
    # 1.13: an earlier attempt that failed (timed out, rate limited, worker error) leaves its error in prev_error,
    # not on the running job: the panel and job_status show "attempt 2 of 2 · previous attempt: timed out"
    c.execute("UPDATE jobs SET status='running', claimed_by=?, claimed_at=?, attempts=attempts+1, updated=?, "
              "heartbeat_at=NULL, last_activity=NULL, step=NULL, proc_alive=NULL, ended_alive=NULL, not_before=NULL, api=NULL, fuse=NULL, "
              "prev_error=CASE WHEN error IS NOT NULL THEN error ELSE prev_error END, "
              "output=CASE WHEN error IS NOT NULL THEN NULL ELSE output END, error=NULL "
              "WHERE id=? AND status='queued'", (claimer, now(), now(), r['id']))
    local = _col(r, 'model') == SELFHOSTED
    emit(c, claimer, 'job.claimed', r['id'], {'worker': worker, 'locks': job_locks(r),
                                             **({'model': SELFHOSTED} if local else
                                                {'tier': job_tier(r)} if worker == WORKER_PC else {})})
    r = c.execute('SELECT * FROM jobs WHERE id = ?', (r['id'],)).fetchone()
    sk = c.execute('SELECT * FROM skills WHERE name = ?', (r['skill'],)).fetchone()
    ctx = job_context(c, r)
    out = {'job': job_view(r, full=True, c=c), 'skill': dict(sk) if sk else None, 'context': ctx,
           'context_limits': tokens.limits_payload(*ctx_thresholds(c)),         # 1.26: the worker acts on these
           'token_fuse': fuse_limits(c)}         # 1.37: the wrap-up and stop lines, and the absolute compaction point
    if worker == WORKER_PC:
        out['conventions'] = reconcile.worker_conventions()     # 1.36: the repo's conventions (an old worker ignores them)
    # 1.25: every Claude Code job gets its model and effort from its tier (the role's own model, when set and at the
    # floor, wins for the model). A tier refused by the floor is never sent as something else: the claim says so and
    # the worker fails the job with that reason.
    if local:
        # 1.40: the local model: no tier, no Claude model, no token fuse (its bound is local.wall_s; stale_claims), and
        # the rules a local run keeps (a Claude job checks its PR: it never posts hub/review or runs gh pr ready)
        out.pop('token_fuse', None)
        # the worker holds it with Claude Code's tool allowlist or refuses the job
        ro = selfhosted_read_only(r['skill'], c)
        out['job'].update(model=SELFHOSTED, backend='ollama', effort='local', tier=None, local=selfhosted_cfg(c),
                          read_only=ro, rules=list(SELFHOSTED_RULES_RO if ro else SELFHOSTED_RULES))
    else:
        tier = job_tier(r)
        try:
            tm, te = tier_model(c, tier)
            rm = skill_meta(sk).get('model')
            # a role's own model may only raise the tier's (an escalation is never undone by it): the higher-ranked wins
            model = rm if rm and (hubconf.model_rank(rm) or (-1,)) > (hubconf.model_rank(tm) or (-1,)) else tm
            out['job'].update(model=model, effort=te, tier=tier)
        except Refused as e:
            out['job'].update(tier=tier, model_refused=str(e)[:300])
    if worker == WORKER_PC:
        try:
            out['checks'] = check_claim_checks(c, r)      # 1.27: checks on record for the chain's heads: not re-run
        except Exception as e:                            # noqa: BLE001 - a claim never fails on this
            emit(c, 'hub', 'checks.claim_failed', r['id'], {'error': f'{type(e).__name__}: {str(e)[:120]}'})
        out['blockers'] = reconcile.blockers_brief(c)[:8]     # 1.35: known shared blockers, never rediscovered
    if (r['human_answer'] or '').startswith(APPROVER_PREFIX):
        out['held_for_owner'] = approver_held_run(job_effects(r), r['goal'])
        out['held_for_owner'] = out['held_for_owner']             # the same, under the generic key (older workers read the first)
    return out


def job_context(c, r):
    """What a worker needs besides the goal: parent goal, finished siblings, thread summary."""
    ctx = {}
    if r['human_answer']:      # 1.15: first, so the worker's 12,000-character cut of the context keeps them
        ctx['human_answer'] = r['human_answer']
        if r['question']:
            ctx['your_question'] = r['question'][:6000]       # what this job asked last time (all of it), next to the answer
    if r['parent_id']:
        p = c.execute('SELECT goal FROM jobs WHERE id = ?', (r['parent_id'],)).fetchone()
        ctx['parent_goal'] = p['goal'] if p else None
        ctx['siblings_done'] = [{'skill': s['skill'], 'goal': s['goal'][:300], 'output': (s['output'] or '')[:3000]}
                                for s in c.execute("SELECT * FROM jobs WHERE parent_id=? AND id!=? AND status='done'",
                                                   (r['parent_id'], r['id']))]
    if r['thread_id']:
        t = c.execute('SELECT title, summary FROM threads WHERE id = ?', (r['thread_id'],)).fetchone()
        if t:
            ctx['thread'] = {'title': t['title'], 'summary': t['summary']}
        if r['human_answer']:      # 1.37: the job's own last hand-off on its thread (the token fuse resumes from it)
            h = c.execute("SELECT text FROM entries WHERE thread_id = ? AND source = 'handoff' AND text LIKE ? "
                          "ORDER BY id DESC LIMIT 1", (r['thread_id'], f"[handoff from PW Hub job #{int(r['id'])}]%")).fetchone()
            if h:
                ctx['handoff'] = h['text'][:4000]
    if r['correction']:
        ctx['owner_corrections'] = r['correction'][-4000:]
        ctx['owner_corrections'] = ctx['owner_corrections']      # generic key; the old one stays for running workers
    return ctx


STEP_SECRETISH = re.compile(r'(?i)(bearer\s+\S+|\b(?:pwh|sk-ant|ghp|gho|ghs|github_pat|xox[a-z])[_-]\S+'
                            r'|\b(?:token|secret|password|passwd|api[_-]?key|key)\s*[=:]\s*\S+|[A-Za-z0-9+_-]{32,}={0,2})')


API_PATHS = ('credit', 'subscription')
API_NUMS = ('usd', 'spent_usd', 'reserved_usd', 'stop_usd', 'since_usd', 'day_usd')
# 1.22: the pass beat's own totals from the worker's local ledger, each with the moment it counts from: window_at (its
# api_since, what spent_usd and the $170 stop count from), since_at (the hub reading's time: since_usd), day_at (local
# midnight: day_usd). The hub takes them as a floor for worker-api spend it has not seen as worker.api_spend yet.
API_TIMES = ('window_at', 'since_at', 'day_at')


def worker_api(v):
    """1.21: a worker's `api` report (finish body or heartbeat) cleaned to {path, usd, model, why, estimated, spent_usd,
    reserved_usd, stop_usd, cooloff_until} (only the keys it sent), or None when it isn't one. Numbers only for the
    money, a model id, a short why with anything credential-shaped redacted. Never raises."""
    if not isinstance(v, dict) or v.get('path') not in API_PATHS:
        return None
    d = {'path': v['path']}
    for k in API_NUMS:
        try:
            x = float(v[k]) if v.get(k) is not None else None
        except (TypeError, ValueError):
            x = None
        if x is not None and math.isfinite(x):
            d[k] = round(min(10000.0, max(0.0, x)), 4)
    m = v.get('model')
    if isinstance(m, str) and re.fullmatch(r'[A-Za-z0-9._\[\]-]{1,80}', m):
        d['model'] = m
    am = v.get('asked_model')       # 1.25: the hub's model for the job, when the credit ran another one
    if isinstance(am, str) and re.fullmatch(r'[A-Za-z0-9._\[\]-]{1,80}', am) and am != d.get('model'):
        d['asked_model'] = am
    w = v.get('why')
    if isinstance(w, str) and w.strip():
        d['why'] = STEP_SECRETISH.sub('[redacted]', ' '.join(w.split()))[:200]
    if 'estimated' in v:
        d['estimated'] = bool(v.get('estimated'))
    try:
        cu = float(v.get('cooloff_until') or 0)
    except (TypeError, ValueError):
        cu = 0.0
    if math.isfinite(cu) and now() < cu < now() + 8 * 86400:
        d['cooloff_until'] = cu
    for k in API_TIMES:
        try:
            x = float(v.get(k) or 0)
        except (TypeError, ValueError):
            x = 0.0
        if math.isfinite(x) and 1e9 < x <= now() + 86400:
            d[k] = x
    return d


def local_api(v):
    """1.40: a local model run's `api` report, {"path": "local", "usd": 0, "model": "selfhosted"} (plus a short why),
    or None. Kept on jobs.api for the card; never a worker.api_spend event, so credit, the an external ledger, the console cap
    and the token fuse never count it (worker_api refuses the path)."""
    if not isinstance(v, dict) or v.get('path') != 'local':
        return None
    d = {'path': 'local', 'usd': 0.0, 'model': SELFHOSTED}
    w = v.get('why')
    if isinstance(w, str) and w.strip():
        d['why'] = STEP_SECRETISH.sub('[redacted]', ' '.join(w.split()))[:200]
    return d


def job_api(r):
    """The job's stored `api` (1.21) for views, or None (a job from before 1.21, or a worker that sends none)."""
    try:
        v = json.loads(r['api']) if 'api' in r.keys() and r['api'] else None  # noqa: SIM118 -- a sqlite3.Row: `in row` tests values, not columns
    except (ValueError, TypeError):
        return None
    return v if isinstance(v, dict) else None


def heartbeat(c, who, body):
    """A worker's pulse: worker row keyed by the client name (never the body); the job only if it
    is running under this client's claim."""
    jid = body.get('job_id')
    try:
        jid = int(jid) if jid not in (None, '', 0) else None
    except (TypeError, ValueError):
        raise Refused('job_id: an integer')
    la = body.get('last_activity')
    try:
        la = float(la) if la is not None else None
    except (TypeError, ValueError):
        raise Refused('last_activity: unix seconds or null')
    if la is not None and not (0 < la <= now() + 300):
        la = None
    step = STEP_SECRETISH.sub('[redacted]', str(body.get('step') or ''))[:200] or None   # shown in summaries: no creds
    alive = bool(body.get('alive'))
    ready = body.get('claude_ready')
    ready = None if ready is None else int(bool(ready))
    info = {}
    sl = body.get('slots')
    if isinstance(sl, dict):         # the worker's own view of its slots: numbers only, nothing free-form
        try:
            lu = float(sl['limited_until']) if sl.get('limited_until') else None
            info['slots'] = {'total': max(0, min(16, int(sl.get('total') or 0))),
                             'limit': max(0, min(16, int(sl.get('limit') or 0))),
                             'limited_until': lu if lu and lu < now() + 86400 else None}
        except (TypeError, ValueError):
            raise Refused('slots: {total, limit, limited_until} as numbers')
    wa = worker_api(body.get('api')) if jid is None else None     # 1.21: the pass beat's credit / subscription state
    if wa:
        info['api'] = {**wa, 'at': now()}
        worker_api_fixes(c, who, body['api'].get('fixes'))
    lmr = local_models_from(who, body.get('local_models'))
    if lmr:                          # 1.40: the worker's report of its local models (the Selfhosted model's up / why)
        info['local_models'] = lmr
    lpr = local_perf_from(who, body.get('local_perf'))
    if lpr:                          # 1.41: the worker's last tokens/s and context size of the Selfhosted model
        info['local_perf'] = lpr
    if jid is None:
        # 1.27: its pass polls for cancels and ends the session (cancel_tree keeps the claim). Set on EVERY pass beat,
        # so an older worker put back (no cancel_stop) is no longer taken for one that can stop a session
        info['cancel_stop'] = body.get('cancel_stop') is True
    cv = str(body.get('cc_version') or '').strip()[:60]
    m = re.match(r'\d+\.\d+[0-9A-Za-z.+\-]*', cv)        # `claude --version`: "2.3.1 (Claude Code)" -> "2.3.1"
    if m:
        info['cc_version'] = m.group(0)[:24]
    if info:                         # merge into what the worker reported before (slots and version come apart)
        old = c.execute('SELECT info FROM workers WHERE name = ?', (who,)).fetchone()
        try:
            prev = json.loads(old['info'] or '{}') if old else {}
        except ValueError:
            prev = {}
        info = json.dumps({**(prev if isinstance(prev, dict) else {}), **info})
    else:
        info = None
    r = c.execute('SELECT status, claimed_by, proc_alive, attempts FROM jobs WHERE id = ?', (jid,)).fetchone() if jid else None
    job_ok = bool(r and r['status'] == 'running' and r['claimed_by'] == who)
    # last-seen always counts; the job id only when it really is this client's running claim
    c.execute('''INSERT INTO workers(name, seen, claude_ready, job_id, info) VALUES(?,?,?,?,?)
                 ON CONFLICT(name) DO UPDATE SET seen=excluded.seen, job_id=excluded.job_id,
                 claude_ready=COALESCE(excluded.claude_ready, workers.claude_ready),
                 info=COALESCE(excluded.info, workers.info)''',
              (who, now(), ready, jid if job_ok else None, info))
    if lmr:
        local_blocked_sync(c, WORKER_PC, lmr)
    # pulse history for the panel's traces and sparklines (1.5): one row per beat, kept BEAT_KEEP_S
    c.execute('INSERT INTO beats(at, worker, job_id, activity) VALUES(?,?,?,?)',
              (now(), who, jid if job_ok else None, la if job_ok else None))
    c.execute('DELETE FROM beats WHERE at < ?', (now() - BEAT_KEEP_S,))
    facts = reconcile.record_facts(c, who, body) if ('worktrees' in body or 'github' in body) else {}   # 1.20
    if jid is None:
        out = {'facts': facts} if facts else {}
        if wa:                       # 1.22: a worker that reports its credit path gets the hub's credit room back
            out['credit'] = credit_worker(c)
        if who == WORKER_PC:         # 1.36: and the repo's conventions it acts on (hubconf github.*, worker.auto_merge_*)
            out['conventions'] = reconcile.worker_conventions()
        return out
    if not job_ok:
        return {'job_ok': False, 'error': 'that job is not running under your claim'}
    c.execute('UPDATE jobs SET heartbeat_at=?, last_activity=COALESCE(?, last_activity), step=COALESCE(?, step), proc_alive=? WHERE id=?',
              (now(), la, step, int(alive), jid))
    rl = c.execute('SELECT model FROM jobs WHERE id = ?', (jid,)).fetchone()
    is_local = bool(rl and rl['model'] == SELFHOSTED)
    ja = (local_api(body.get('api')) if is_local else None) or worker_api(body.get('api'))
    att = body['api'].get('attempt') if ja else None
    if ja and (not isinstance(att, int) or att == r['attempts']):
        # 1.21: the path the job's current run is on, why (subscription), the credit spent so far and the model; the
        # finish report replaces it. Only what this beat says (claim_job cleared the last attempt's report and nothing
        # stored is merged in), and a beat that names another attempt (a late slot of an earlier claim) is ignored.
        c.execute('UPDATE jobs SET api=? WHERE id=?', (json.dumps(
            {**{k: ja[k] for k in ('path', 'why', 'usd', 'model') if k in ja}, 'running': True}), jid))
    fz = None if is_local else job_fuse_report(body.get('fuse'))     # 1.40: a local run has no token fuse
    if fz:                           # 1.37: the session's tokens against the fuse lines, for the running card
        c.execute('UPDATE jobs SET fuse=? WHERE id=?', (json.dumps(fz), jid))
        if fz['state'] == 'wrapping' and fz.get('at') and not c.execute(
                "SELECT 1 FROM events WHERE kind='job.fuse_soft' AND ref=? AND created >= ?", (str(jid), fz['at'] - 5)).fetchone():
            emit(c, who, 'job.fuse_soft', jid, {'used': fz['used'], 'soft': fz['soft'], 'hard': fz['hard']})
    if r['proc_alive'] and not alive:
        emit(c, who, 'job.process_gone', jid, {})
    out = {'job_ok': True}
    if body.get('tokens') or body.get('ctx_window'):     # 1.26: per-turn token records (older workers send none)
        out['tokens'] = ingest_tokens(c, jid, who, body.get('tokens'), body)
    return out


FUSE_STATES = ('ok', 'wrapping', 'stopped')


def job_fuse_report(f):
    """1.37: a worker's fuse report (numbers and a state only), or None for anything else."""
    if not isinstance(f, dict) or f.get('state') not in FUSE_STATES:
        return None
    try:
        out = {k: max(0, min(10 ** 12, int(f[k]))) for k in ('used', 'soft', 'hard')}
        at = float(f['at']) if f.get('at') is not None else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return dict(out, state=f['state'], **({'at': at} if at and 0 < at <= now() + 300 else {}))


def job_fuse(r):
    try:
        return json.loads(r['fuse']) if 'fuse' in r.keys() and r['fuse'] else None    # noqa: SIM118
    except ValueError:
        return None


SIDE_RUNS = {    # side -> (who may send it, the job's state while that side run holds it, the claim's time column)
    'advisor': ('advise', "status = 'needs_human' AND advice_state = 'advising' AND advised_by = ?", 'advice_at'),
    'reviewer': ('approve', "status = 'needs_human' AND approve_state = 'reviewing' AND approve_by = ?", 'approve_at'),
}


def side_api_spend(c, who, jid, side, api):
    """1.21: an advisor / reviewer side run's `api` report (sent with its verdict on worker/advise/<jid> or
    worker/approve/<jid>) becomes the event worker.api_spend with side=advisor|reviewer, like a job's finish report,
    so part B counts it. Only from the client that holds that side run: `who` in ADVISOR_CLIENTS (advisor) or
    APPROVER_REVIEWERS (reviewer), and the job still needs_human with advice_state 'advising' / approve_state
    'reviewing' by `who` (what advise_answer / approve_answer check). At most one event per side-run attempt (the
    claim's advice_at / approve_at, kept on the event as `run_at`), so a resent verdict is not counted twice. Never
    touches jobs.api (that is the job's own runs) and never raises: the route records it in its own transaction
    before the verdict, so a verdict the hub refuses still leaves the spend on the bus."""
    try:
        a = worker_api(api)
        rule = SIDE_RUNS.get(side)
        if not a or not rule:
            return None
        allowed = ADVISOR_CLIENTS if side == 'advisor' else APPROVER_REVIEWERS
        if who not in allowed:
            return None
        if not c.in_transaction:
            c.execute('BEGIN IMMEDIATE')          # check-then-write: no second event for the same run in between
        r = c.execute(f'SELECT skill, attempts, {rule[2]} AS run_at FROM jobs WHERE id = ? AND {rule[1]}', (jid, who)).fetchone()
        if not r:
            return None
        run_at = r['run_at']
        for e in c.execute("SELECT body FROM events WHERE kind = 'worker.api_spend' AND ref = ? ORDER BY seq DESC LIMIT 200",
                           (str(jid),)):
            try:
                b = json.loads(e['body'])
            except ValueError:
                continue
            if b.get('side') == side and b.get('run_at') == run_at:
                return None
        emit(c, who, 'worker.api_spend', jid, {**a, 'job': jid, 'skill': r['skill'], 'attempt': r['attempts'], 'side': side,
                                               'run_at': run_at})
        return a
    except Exception:              # noqa: BLE001 -- the verdict matters more than its bookkeeping
        return None


def side_verdict(who, jid, side, body):
    """worker/advise/<jid> and worker/approve/<jid>: the side run's spend (side_api_spend) in its own transaction,
    committed before the verdict, so a refused or failing verdict still keeps a real spend; then the verdict
    (advise_answer / approve_answer) in its own."""
    if body.get('api') is not None:
        with db() as c:
            side_api_spend(c, who, jid, side, body.get('api'))
    with db() as c:
        return (advise_answer if side == 'advisor' else approve_answer)(c, who, jid, body)


BEAT_KEEP_S = 26 * 3600


def beats_since(c, since, limit=6000):
    """Heartbeats after `since` (at most a day back): [at, worker, job_id, last_activity]."""
    since = max(float(since or 0), now() - 86400)
    rows = c.execute('SELECT at, worker, job_id, activity FROM beats WHERE at > ? ORDER BY at DESC LIMIT ?',
                     (since, limit)).fetchall()[::-1]      # the newest `limit`, oldest first
    return [[round(r['at'], 1), r['worker'], r['job_id'], r['activity'] and round(r['activity'], 1)] for r in rows]


def finish_job(c, actor, jid, ok, output=None, error=None, needs_human=None, retry_after=None, no_retry=False, alive=None,
               work=None, api=None, ship_check=None, cancel_nonce=None, fuse=None):
    """`alive` (1.13): whether the worker still saw any of the job's processes running after it ended them
    (None: not reported). Stored as ended_alive, which is what proc_alive shows from now on.
    `work` (1.20): the job's branch, head, unpushed commits, uncommitted changes, worktree, PRs and whether its reply
    was still waiting, as the worker saw them at the end; the reconciler checks the job against it.
    `api` (1.21): which path the job's Claude Code runs took (credit | subscription), the API credit they spent (usd,
    summed over every run of the attempt), the model and why it ran on the subscription. Stored on the job and as the
    event worker.api_spend, which console_daily_usd never counts. A report it can't use is dropped, never refused, so
    an odd worker's finish still lands; a worker from before 1.21 sends none.
    1.27: the finish of a run that crossed its cancel is the stop report (cancel_report, with `cancel_nonce`); a check
    the run left `running` becomes incomplete."""
    r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
    if r and r['status'] == 'cancelled' and r['cancel_state'] in ('stopping', 'stop_failed') and (
            r['claimed_by'] == actor or (r['cancel_state'] == 'stop_failed' and r['ended_alive'] is None
                                         and r['cancel_worker'] == actor)):
        # 1.27: the run ended (or was ended) after a cancel: its report is the stop report (with the cancel_nonce of the
        # hub's jobs-state answer), the job stays cancelled. Also late, after the hub gave up waiting
        # (cancel_stop_timeouts dropped the claim), from the worker that held it; cancel_report checks the nonce.
        # The api spend is written only once cancel_report took the report: a refusal writes its event on a
        # connection of its own, which must not wait on a write of this one.
        res = cancel_report(c, actor, jid, {'work': work, 'alive': alive, 'output': output,
                                            'cancel_nonce': cancel_nonce}, from_finish=True)
        a = worker_api(api)
        if a:
            emit(c, actor, 'worker.api_spend', jid, {**a, 'job': jid, 'skill': r['skill'], 'attempt': r['attempts']})
        return res
    if not r or r['status'] != 'running' or r['claimed_by'] != actor:
        if r and r['status'] == 'cancelled':
            cancel_note_refused(jid, 'finish')
        raise Refused('that job is not running under your claim')
    reconcile.record_work(c, jid, work, output)
    if r['worker'] == WORKER_PC and retry_after is None:
        # 1.35: a BLOCKED line is recorded once and the job attached to it. A question is always asked, as sent: on a
        # blocker the hub already had it says so, so the owner sees it is a known one
        b, known = reconcile.blocker_report(c, jid, '\n'.join(x for x in (output, needs_human) if x),
                                            (reconcile.clean_work(work) or {}).get('prs') or ())
        if b and known and needs_human:
            needs_human = f"[known blocker {b['id']}] {needs_human}"
    left = check_close_open(c, jid, 'the session ended before it completed'
                            + (f': {error.splitlines()[0][:120]}' if error and error.strip() else ''))
    if left:
        emit(c, actor, 'job.checks_incomplete', jid, {'checks': left[:10]})    # 1.27: they count for nothing
    if isinstance(ship_check, dict):        # 1.25: FIX FIRST verdicts in this run: two at a tier escalate it once
        ship_check_report(c, actor, jid, ship_check.get('fix_first'))
    is_local = _col(r, 'model') == SELFHOSTED
    la = local_api(api) if is_local else None
    if la:              # 1.40: a local run costs nothing and is never counted: its own event, never worker.api_spend
        c.execute('UPDATE jobs SET api=? WHERE id=?', (json.dumps(la), jid))
        emit(c, actor, 'worker.local_run', jid, {**la, 'job': jid, 'skill': r['skill'], 'attempt': r['attempts']})
    a = None if la else worker_api(api)
    if a:
        c.execute('UPDATE jobs SET api=? WHERE id=?', (json.dumps(a), jid))
        emit(c, actor, 'worker.api_spend', jid, {**a, 'job': jid, 'skill': r['skill'], 'attempt': r['attempts']})
        if a.get('asked_model'):        # 1.25: never a silent swap: the tier asked for one model, the credit ran another
            emit(c, actor, 'job.model_substituted', jid, {'asked': a['asked_model'], 'ran': a.get('model'),
                                                          'tier': job_tier(r), 'why': 'not in the worker\'s api_models'})
    c.execute('UPDATE jobs SET ended_alive=? WHERE id=?', (None if alive is None else int(bool(alive)), jid))
    if alive:
        emit(c, actor, 'job.process_left', jid, {'note': 'the worker could not end all of its processes'})
    if (retry_after is not None and is_local and (error or '').startswith(SELFHOSTED_BLOCKED)
            and (_col(r, 'offline_requeues') or 0) >= MAX_OFFLINE_REQUEUES):
        retry_after = None
        error = (f'{error} (requeued {MAX_OFFLINE_REQUEUES} times for the model being offline: '
                 'this one counts as a failed attempt)')
        c.execute('UPDATE jobs SET blocked=NULL WHERE id=?', (jid,))
    if is_local and not (error or '').startswith(SELFHOSTED_BLOCKED) and (_col(r, 'offline_requeues') or 0):
        # requeues start over: a later outage gets MAX_OFFLINE_REQUEUES again. Failed attempts still cap the job
        c.execute('UPDATE jobs SET offline_requeues=0 WHERE id=?', (jid,))
    if retry_after is not None and is_local and (error or '').startswith(SELFHOSTED_BLOCKED):
        # 1.40: the local model went offline under the run (or before it started): back to the queue, no attempt used,
        # not a rate limit (rate_requeues unchanged), with the blocked line on the card until the model is reported up
        try:
            wait = max(60, min(3600, int(retry_after)))
        except (TypeError, ValueError):
            raise Refused('retry_after: seconds')
        line = STEP_SECRETISH.sub('[redacted]', ' '.join(error.split()))[:300]
        c.execute("UPDATE jobs SET status='queued', claimed_by=NULL, attempts=MAX(0, attempts-1), not_before=?, "
                  "blocked=?, error=NULL, offline_requeues=COALESCE(offline_requeues, 0)+1, updated=? WHERE id=?",
                  (now() + wait, line, now(), jid))
        emit(c, actor, 'job.model_offline', jid, {'retry_in_s': wait, 'why': line[:200],
                                                  'requeues': (_col(r, 'offline_requeues') or 0) + 1})
        return
    if retry_after is not None:
        # Claude hit a usage / rate limit: not the job's fault. Back to the queue, no attempt used,
        # and nobody may claim it again before the back-off is over.
        try:
            wait = max(60, min(3600, int(retry_after)))
        except (TypeError, ValueError):
            raise Refused('retry_after: seconds')
        n = (r['rate_requeues'] or 0) + 1
        if n > MAX_RATE_REQUEUES:
            reason = f'{RATE_PARK} {n} times in a row: approve to try again (this is not approval of anything new)'
            c.execute("UPDATE jobs SET status='needs_human', human_reason=?, claimed_by=NULL, rate_requeues=0, "
                      "error=?, updated=? WHERE id=?", (reason, (error or 'rate limited')[:4000], now(), jid))
            emit(c, actor, 'job.needs_human', jid, {'reason': reason})
            return
        c.execute("UPDATE jobs SET status='queued', claimed_by=NULL, attempts=MAX(0, attempts-1), not_before=?, "
                  "rate_requeues=?, error=?, updated=? WHERE id=?",
                  (now() + wait, n, (error or 'rate limited')[:4000], now(), jid))
        emit(c, actor, 'job.rate_limited', jid, {'retry_in_s': wait, 'count': n})
        return
    fz = None if is_local else job_fuse_report(fuse)        # 1.40: no token fuse on a local run
    if fz:
        c.execute('UPDATE jobs SET fuse=? WHERE id=?', (json.dumps(fz), jid))
    if needs_human and fz and fz['state'] == 'stopped' and isinstance(fuse.get('handoff'), str) and r['thread_id']:
        # 1.37: the worker stopped the session at the hard line: its hand-off note goes on the job's thread, the way a
        # job's own handoff() does, so the fresh session (job_context's handoff) and the next chat find it
        add_entry(c, r['thread_id'], f"[handoff from PW Hub job #{jid}]\n{STEP_SECRETISH.sub('[redacted]', fuse['handoff'])[:6000]}", 'handoff',
                  f"fuse:{jid}:{r['attempts']}")
    if needs_human and fz:
        emit(c, actor, 'job.fuse_' + ('hard' if fz['state'] == 'stopped' else 'asked'), jid,
             {'used': fz['used'], 'soft': fz['soft'], 'hard': fz['hard']})
    if needs_human:
        # the job stopped on a question: keep it (and any options it offered) for the panel, the
        # advisor and the job's next run, which sees what it asked next to the answer
        question = question_text(needs_human, output)
        opts = parse_options(question)      # 1.15: from exactly what the card shows
        c.execute("UPDATE jobs SET status='needs_human', human_reason=?, output=?, claimed_by=NULL, question=?, options=?, "
                  "recommended=?, advice_state=NULL, advice_at=NULL, prev_error=NULL, updated=? WHERE id=?",
                  (needs_human[:1000], (output or '')[:200000], question, json.dumps(opts) if opts else None,
                   parse_recommended(question, opts), now(), jid))
        r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
        if fuse_auto(c, actor, r, fz):      # a fuse stop the hub approves itself (twice per job); the next one is the owner's
            return
        why = advisor_gate(c, r)
        if why is None:
            c.execute("UPDATE jobs SET advice_state='pending', advice_at=? WHERE id=?", (now(), jid))
            # no push yet: the advisor answers it, or it is escalated to the owner (and pushed) then
            emit(c, actor, 'job.needs_human', jid, {'reason': needs_human[:300], 'advisor': 'pending'})
        else:
            emit(c, actor, 'job.needs_human', jid, {'reason': needs_human[:300], 'advisor_skip': why})
        return
    refused = not ok and r['worker'] in ('console', 'hub') and credit_failure(r['worker'], error)
    if refused and r['worker'] == 'console':
        credit_exhausted_mark(c, actor, error)
    if refused and credit_stopped(c):        # 1.32: the API's refusal or the hub's own stop (runner.py's llm)
        # 1.28: the API refused an API-only job's call for credit: the job goes on on the worker PC's subscription instead
        # of failing; a console job with sub-jobs waits for them (the runner closes it). Only the exact refusal counts
        # (credit_failure): the console agent's own 400 marks the credit exhausted here; runner.py marked it already
        # (llm), so a hub job only follows a mark that exists. Free text (a plan, a reply) never matches
        if r['skill'] == CONSOLE_SKILL and c.execute('SELECT 1 FROM jobs WHERE parent_id = ?', (jid,)).fetchone():
            c.execute("UPDATE jobs SET status='waiting', step='the API credit is exhausted', updated=? WHERE id=?", (now(), jid))
        else:
            console_unroute(c, actor, r, credit_why(c), pc=True)
        return
    st = 'done' if ok else ('queued' if r['attempts'] < MAX_ATTEMPTS and not no_retry else 'failed')
    if st == 'queued':      # 1.13: another attempt follows; the failure is shown as "previous attempt: …"
        c.execute('UPDATE jobs SET status=?, output=NULL, error=NULL, prev_error=?, claimed_by=NULL, rate_requeues=0, '
                  'updated=? WHERE id=?', (st, (error or output or 'failed')[:4000], now(), jid))
    else:
        c.execute('UPDATE jobs SET status=?, output=?, error=?, claimed_by=NULL, rate_requeues=0, updated=? WHERE id=?',
                  (st, (output or '')[:200000], (error or None) and error[:4000], now(), jid))
    emit(c, actor, 'job.' + st, jid, {'skill': r['skill']})
    if st == 'done' and is_local:
        local_check_child(c, actor, r)
    if st == 'done' and r['thread_id'] and output:
        add_entry(c, r['thread_id'], f"[job {jid} · {r['skill']}] {r['goal'][:200]}\n{output[:2000]}", 'job', f'job:{jid}')
