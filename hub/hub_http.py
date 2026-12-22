# PW Hub: the HTTP API and the pages (build_app).
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- HTTP API (control panel, a home dashboard, worker)


def build_app():
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, PlainTextResponse
    from starlette.routing import Route
    from starlette.concurrency import run_in_threadpool
    mcp = build_mcp()
    inner = mcp.streamable_http_app()

    def api(scope_needed):
        def deco(fn):
            @functools.wraps(fn)
            async def wrapped(request: Request):
                auth = request.headers.get('authorization', '')
                cl = client_by_token(auth[7:].strip()) if auth.lower().startswith('bearer ') else None
                if not cl:
                    return JSONResponse({'ok': False, 'error': 'unauthorized'}, status_code=401)
                if scope_needed not in cl['scopes']:
                    return JSONResponse({'ok': False, 'error': f'needs scope {scope_needed}'}, status_code=403)
                try:
                    body = await request.json() if request.method == 'POST' else {}
                    if not isinstance(body, dict):
                        raise Refused('body must be a JSON object')
                    request.scope['pwh_scopes'] = cl['scopes']       # handlers that check a client's scopes
                    res = fn(request, cl['name'], body)
                    if inspect.isawaitable(res):        # handlers that wait on the network (hub 1.7)
                        res = await res
                    return JSONResponse({'ok': True, **(res or {})})
                except Refused as e:
                    return JSONResponse({'ok': False, 'error': str(e)}, status_code=400)
                except json.JSONDecodeError:
                    return JSONResponse({'ok': False, 'error': 'bad JSON'}, status_code=400)
            return wrapped
        return deco

    def qint(request, k, d=0):
        try:
            return int(request.query_params.get(k, d))
        except ValueError:
            return d

    @api('read')
    def r_summary(request, who, body):
        with db() as c:
            return summary(c)

    @api('read')
    def r_net(request, who, body):
        # 1.39: the panel's Net tab (net_view in hub_summary.py): read-only, cached, no model call
        def go():
            with db() as c:
                return net_view(c)
        return run_in_threadpool(go)

    @api('read')
    def r_threads(request, who, body):
        with db() as c:
            q = '%' + request.query_params.get('q', '') + '%'
            st = request.query_params.get('status', 'open')
            if st not in ('open', 'old', 'closed'):
                raise Refused('status: open, old or closed')
            order = 'old_since ASC' if st == 'old' else 'updated DESC'
            rows = c.execute(f'''SELECT t.*, (SELECT COUNT(*) FROM entries e WHERE e.thread_id=t.id) n FROM threads t
                                WHERE status=? AND (title LIKE ? OR summary LIKE ?) ORDER BY {order} LIMIT 200''', (st, q, q))
            return {'threads': [dict(id=r['id'], title=r['title'], summary=r['summary'][:300], area=r['area'],
                                     n=r['n'], updated=iso(r['updated']), **bin_view(r)) for r in rows],
                    'retention_days': OLD_RETENTION_DAYS, 'stale_days': STALE_DAYS}

    @api('read')
    def r_thread(request, who, body):
        tid = int(request.path_params['tid'])
        with db() as c:
            t = c.execute('SELECT * FROM threads WHERE id = ?', (tid,)).fetchone()
            if not t:
                raise Refused('no such thread')
            ents = [dict(at=iso(r['created']), source=r['source'], text=r['text'][:2000]) for r in c.execute(
                'SELECT * FROM entries WHERE thread_id = ? ORDER BY id DESC LIMIT 40', (tid,))]
            return {'thread': dict(id=t['id'], title=t['title'], summary=t['summary'], status=t['status'], **bin_view(t)),
                    'entries': ents}

    @api('resolve')
    def r_bin(request, who, body):
        """control panel old-bin actions: restore (back to open), purge (export, then delete now), old (bin it)."""
        tid = int(request.path_params['tid'])
        act = body.get('action', '')
        with db() as c:
            t = c.execute('SELECT status FROM threads WHERE id = ?', (tid,)).fetchone()
            if not t:
                raise Refused('no such thread')
            if act == 'restore':
                touch(c, tid)
                c.execute("UPDATE threads SET status = 'open' WHERE id = ? AND status IN ('old','closed')", (tid,))
            elif act == 'old':
                c.execute("UPDATE threads SET status = 'old', old_since = ? WHERE id = ? AND status = 'open'", (now(), tid))
            elif act == 'purge':
                if t['status'] != 'old':
                    raise Refused('only a thread in the old bin can be deleted')
                if not purge_thread(c, tid, f'manual by {who}'):
                    raise Refused('export failed, so nothing was deleted (see the event bus)')
            else:
                raise Refused('action: restore, old or purge')
            emit(c, who, 'thread.bin', tid, {'action': act})
        return {'thread_id': tid, 'action': act}

    @api('ingest')
    def r_activity(request, who, body):
        """Outside activity (a merged PR, a deploy): file it in the thread it belongs to, which counts as
        discussion and brings an old thread back. Never opens a thread; no match = not filed."""
        text = clean(body.get('text'), 'text', 4000)
        ref = (str(body.get('ref') or '')[:200]) or None
        source = re.sub(r'[^a-z0-9.\-]', '', str(body.get('source') or 'github').lower())[:32] or 'github'
        ingest_source(source, who, request.scope.get('pwh_scopes'))

        def go():           # 1.25: off the event loop (the router may make a model call)
            with db() as c:
                if ref and c.execute('SELECT 1 FROM entries WHERE source = ? AND ref = ?', (source, ref)).fetchone():
                    return {'filed_in': None, 'decision': 'duplicate'}
                # route on what it's about: a shared "PR #N merged:" lead-in otherwise pairs every PR with
                r = route_text(c, re.sub(r'^(PR|Pull request) #\d+ merged:\s*', '', text, flags=re.I), who=who)
                top = r['candidates'][0] if r['candidates'] else None
                if not top or r['decision'] == 'new' or top['score'] < r['thresholds']['match']:
                    return {'filed_in': None, 'decision': 'no thread'}
                add_entry(c, top['thread_id'], text, source, ref)
                emit(c, who, 'thread.activity', top['thread_id'], {'source': source, 'ref': ref})
                return {'filed_in': top['thread_id'], 'title': top['title'], 'decision': r['decision']}
        return run_in_threadpool(go)

    @api('read')
    def r_jobs(request, who, body):
        with db() as c:
            st = request.query_params.get('status')
            if st:
                rows = c.execute('SELECT * FROM jobs WHERE status=? ORDER BY id DESC LIMIT 100', (st,))
            else:
                rows = c.execute('SELECT * FROM jobs WHERE parent_id IS NULL ORDER BY id DESC LIMIT 50')
            return {'jobs': with_ctx(c, [job_view(r, c=c) for r in rows])}

    @api('read')
    def r_job(request, who, body):
        with db() as c:
            return {'tree': job_tree(c, int(request.path_params['jid']))}

    @api('read')
    def r_job_tokens(request, who, body):
        with db() as c:          # 1.26: the waterfall's rows (the panel asks only for an opened job, when it changed)
            return job_tokens(c, int(request.path_params['jid']), qint(request, 'limit', 1500))

    @api('read')
    def r_events(request, who, body):
        with db() as c:
            kinds = [k for k in request.query_params.get('kinds', '').split(',') if k]
            tail = request.query_params.get('tail') == '1'
            return {'events': events_since(c, qint(request, 'since'), min(qint(request, 'limit', 200), 500), kinds, tail),
                    'tail': tail}      # echoed so a client can tell a 1.5 hub (filters honoured) from an older one

    @api('read')
    def r_beats(request, who, body):
        try:
            since = float(request.query_params.get('since', 0))
        except ValueError:
            since = 0
        with db() as c:
            return {'beats': beats_since(c, since), 'at_unix': now()}

    @api('read')
    def r_skills(request, who, body):
        with db() as c:
            return {'skills': [dict(r) for r in c.execute('SELECT name, kind, description, worker, binding FROM skills ORDER BY kind, name')]}

    @api('read')
    def r_infra(request, who, body):
        with db() as c:
            infra.import_inventory(c)
            return infra.overview(c, request.query_params.get('kind', ''), request.query_params.get('host', ''))

    @api('read')
    def r_route(request, who, body):
        text = clean(body.get('text'), 'text', 4000)

        def go():           # 1.25: off the event loop (the router may make a model call)
            with db() as c:
                return route_chat(c, text, who=who)
        return run_in_threadpool(go)

    @api('dispatch')
    def r_dispatch(request, who, body):
        goal = clean(body.get('goal'), 'goal', 6000)
        rep = {}
        # an int, as the MCP tool's: '4' must reach dispatch_supersedes' thread match as 4; a negative number, a
        # bool, a float or anything else is refused
        t = body.get('thread_id')
        if t is None or t == '' or (isinstance(t, int) and not isinstance(t, bool) and t >= 0):
            tid = t or None
        elif isinstance(t, str) and t.strip().isdigit() and t.strip().isascii():
            tid = int(t.strip()) or None
        else:
            raise Refused('thread_id: a thread id (a whole number)')

        def go():           # 1.25: off the event loop (the role router may make a model call)
            with db() as c:
                jid = dispatch_job(c, who, goal, skill=str(body.get('skill') or ''),
                                   worker=body.get('worker') or None, thread_id=tid,
                                   locks=body.get('locks'), priority=body.get('priority') or 0, effects=body.get('effects'),
                                   supersedes=body.get('supersedes'), report=rep,
                                   model=str(body.get('model') or '')[:40] or None,      # 1.40: '' auto, a closed list
                                   source=str(body.get('source') or '')[:40] or None)
                r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
                rt = job_route(r)
                return {'job_id': jid, 'skill': r['skill'], 'effects': job_effects(r),
                        **({'tier': r['tier'], 'tier_why': r['tier_why']} if r['tier'] else {}),
                        'model': job_model(r), **({'model_why': r['model_why']} if r['model_why'] else {}),
                        **({'blocked': r['blocked']} if r['blocked'] and r['status'] == 'queued' else {}),
                        **({'handed_to': CONSOLE_SKILL} if r['skill'] == CONSOLE_SKILL else {}),
                        **({'supersedes_dropped': rep['supersedes_dropped']} if rep.get('supersedes_dropped') else {}),
                        **({'role': rt['role'], 'routed': route_note(rt)} if rt else {})}
        return run_in_threadpool(go)

    @api('resolve')
    async def r_resolve(request, who, body):
        jid = int(request.path_params['jid'])
        ans = (body.get('answer') or '')[:4000] or None
        via = str(body.get('via') or who)
        via = via if re.fullmatch(r'[a-z0-9][a-z0-9.\-]{0,31}', via) else who
        with db() as c:
            job = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
            shown = body.get('recommended')
            res = resolve_job(c, who, jid, body.get('decision', ''), ans, body.get('priority'),
                              shown_rec=shown if isinstance(shown, str) else None,
                              shown_q=body.get('question_sha') if isinstance(body.get('question_sha'), str) else None) or {}
            pr = c.execute('SELECT priority FROM jobs WHERE id = ?', (jid,)).fetchone()['priority']
        # committed: now the flight recorder (an external ledger). A ledger outage never undoes the decision;
        # it is reported back (the panel logs it) and lands on the event bus.
        led = await run_in_threadpool(ext_ledger_record, who, job, body.get('decision', ''), via, ans or '', pr,
                                      recommended=res.get('recommended'), sent=res.get('sent'))
        if not led.get('off'):                     # the ledger module is off: nothing was meant to be written
            with db() as c:
                emit(c, who, 'ext_ledger.recorded' if led.get('ok') else 'ext_ledger.failed', jid,
                     {k: led.get(k) for k in ('run', 'seq', 'hash', 'chain_ok', 'error') if led.get(k) is not None})
        return {'ext_ledger': led, **({'recommended': res['recommended']} if res.get('recommended') else {})}

    @api('read')
    def r_services(request, who, body):
        with db() as c:
            infra.import_inventory(c)
            return infra.services_status(c, request.query_params.get('host', INFRA_HOST)[:80].lower())

    @api('read')
    async def r_exchange(request, who, body):
        if not EXCHANGE_ON:
            return {'exchange': {'ok': False, 'off': True, 'error': 'the exchange module is off'}}
        if who not in EXCHANGE_CLIENTS:
            raise Refused(f'the message desk feed is for {PANEL_NAME} client only')
        return {'exchange': await run_in_threadpool(exchange_pending)}

    @api('resolve')
    def r_settle(request, who, body):
        # 1.20 settled outcome: the panel's Settled / Superseded button on an Unfinished card (and Unsettle, and
        # Confirm on an agent's settlement: confirm=true changes only who it is by)
        with db() as c:
            res = reconcile.settle(c, who, int(request.path_params['jid']), body.get('reason'),
                                   kind=str(body.get('kind') or 'settled'), superseded_by=body.get('superseded_by'),
                                   clear=bool(body.get('clear')), confirm=body.get('confirm') is True)
            return {**res, 'unfinished': reconcile.status(c)}

    @api('resolve')
    def r_override(request, who, body):
        with db() as c:
            return override_job(c, who, int(request.path_params['jid']), body.get('answer'))

    @api('read')
    def r_settings(request, who, body):
        with db() as c:
            return {'advisor': advisor_status(c), 'approver': approver_status(c), 'console': console_status(c),
                    'roles': roles_status(c), 'evals': evals.status(c), 'reconcile': reconcile.settings(c),
                    'credit': credit_summary(c), 'context': ctx_status(c)}

    @api('resolve')
    def r_settings_set(request, who, body):
        # the kill switch: only human-driven clients (resolve scope), never a worker or a connector
        with db() as c:
            for k in fuse_order(c, body):       # 1.37: a raised hard fuse line before the soft one
                set_setting(c, who, str(k), str(body[k]))
            return {'advisor': advisor_status(c), 'approver': approver_status(c), 'console': console_status(c),
                    'evals': evals.status(c), 'reconcile': reconcile.settings(c), 'unfinished': reconcile.status(c),
                    'credit': credit_summary(c), 'context': ctx_status(c)}

    @api('resolve')
    def r_credit_reading(request, who, body):
        # 1.22: a Console reading, from a human-driven client only (the panel), like every setting
        with db() as c:
            out = credit_reading(c, who, body.get('balance'), body.get('expires'), body.get('next_grant'), body.get('at'),
                                 tier_limit=body.get('tier_limit'), tier_used=body.get('tier_used'))     # 1.43, optional
            return dict(out, console=console_status(c))

    @api('worker')
    def r_advise_claim(request, who, body):
        with db() as c:
            return {'advise': advise_claim(c, who)}

    @api('worker')
    def r_advise_answer(request, who, body):
        return side_verdict(who, int(request.path_params['jid']), 'advisor', body)     # 1.21: spend kept if refused

    @api('worker')
    def r_route_claim(request, who, body):
        # 1.30: route requests for the subscription router (the worker PC answers them with claude -p before it claims jobs)
        with db() as c:
            return {'routes': route_sub_claim(c, who, body.get('max'))}

    @api('worker')
    def r_route_answer(request, who, body):
        with db() as c:
            return route_sub_answer(c, who, int(request.path_params['rid']), body)

    @api('worker')
    def r_approve_claim(request, who, body):
        with db() as c:
            return {'review': approve_claim(c, who)}

    @api('worker')
    async def r_approve_answer(request, who, body):
        jid = int(request.path_params['jid'])
        res = side_verdict(who, jid, 'reviewer', body)      # 1.21: the side run's spend, kept even if the verdict is refused
        if not res['applied']:
            return res
        # committed: the approval goes on an external ledger's hash chain like the owner's own (an outage never undoes it)
        job = res['job']
        led = await run_in_threadpool(ext_ledger_record, who, job, 'approve', 'auto-approver',
                                      APPROVER_PREFIX + ' ' + res['reason'], job['priority'] or 0,
                                      'auto-approver', res['reason'])
        if not led.get('off'):                     # the ledger module is off: nothing was meant to be written
            with db() as c:
                emit(c, who, 'ext_ledger.recorded' if led.get('ok') else 'ext_ledger.failed', jid,
                     {k: led.get(k) for k in ('run', 'seq', 'hash', 'chain_ok', 'error') if led.get(k) is not None})
        # 1.12: and a note on the job's thread (its embedding is a network call: off the event loop)
        note = await run_in_threadpool(_approver_note_tx, job, res['reason'], led)
        return {'applied': True, 'ext_ledger': led, 'thread_note': note}

    def _approver_note_tx(job, reason, led):
        try:
            with db() as c:
                return approver_note(c, job, reason, led)
        except Exception as e:                     # noqa: BLE001  (the approval already stands)
            return {'error': f'{type(e).__name__}: {str(e)[:120]}'}

    async def r_approver_off(request):
        # no bearer: the phone's ntfy app posts the nonce from an auto-approval push; it can only switch the approver off
        try:
            with db() as c:
                st = approver_off_by_nonce(c, request.path_params['nonce'])
            return JSONResponse({'ok': True, 'approver': st})
        except Refused as e:
            return JSONResponse({'ok': False, 'error': str(e)}, status_code=404)

    @api('dispatch')
    def r_cancel(request, who, body):
        with db() as c:
            return {'cancelled': cancel_tree(c, who, int(request.path_params['jid']))}

    @api('dispatch')
    def r_resolve_failed(request, who, body):
        with db() as c:
            return {'resolved': resolve_failed_rows(c, who, int(request.path_params['jid']), str(body.get('note') or ''))}

    @api('ingest')
    def r_ingest(request, who, body):
        src = ingest_source(clean(body.get('source'), 'source', 32), who, request.scope.get('pwh_scopes'))
        items = body.get('items') or []
        if not isinstance(items, list) or len(items) > 500:
            raise Refused('items: a list of up to 500')
        out = {'filed': 0, 'duplicate': 0, 'new_threads': 0}
        with db() as c:
            for it in items:
                if not isinstance(it, dict) or not (it.get('text') or '').strip():
                    continue
                r = ingest_item(c, who, src, it['text'][:MAX_TEXT], ref=(str(it['ref'])[:200] if it.get('ref') else None),
                                title=(it.get('title') or None))
                if r['decision'] == 'duplicate':
                    out['duplicate'] += 1
                else:
                    out['filed'] += 1
                    out['new_threads'] += r['decision'] == 'new'
            emit(c, who, 'ingest', src, out)
        return out

    @api('chats')
    def r_chats_sync(request, who, body):
        """the chat sync extension (1.10): the browser's claude.ai chat list in, uuid -> thread + tag and renames out.
        Off the event loop: routing waits on the worker PC's embedder, which must not stall MCP or the panel."""
        if not CHAT_SYNC_ON:
            raise Refused('the chat_sync module is off')

        def work():
            if not chats.SYNC_LOCK.acquire(blocking=False):      # one sync at a time holds a worker thread
                raise Refused('a chat sync is already running; try again in a minute')
            try:
                with db() as c:
                    return chats.sync(c, who, body.get('chats'), complete=bool(body.get('complete')))
            finally:
                chats.SYNC_LOCK.release()
        return run_in_threadpool(work)

    @api('read')
    def r_chats(request, who, body):
        with db() as c:
            return chats.panel(c)

    @api('resolve')
    def r_chats_move(request, who, body):
        """The control panel's one-tap move (a human drives it): the extension retags the chat next sync."""
        try:
            tid = int(body.get('thread_id') or 0)
        except (TypeError, ValueError):
            tid = 0
        with db() as c:
            return chats.move(c, who, body.get('uuid'), tid)

    @api('ingest')
    def r_emit(request, who, body):
        kind = clean(body.get('kind'), 'kind', 48)
        if not re.fullmatch(r'[a-z][a-z0-9_.\-]*', kind):
            raise Refused('kind: lowercase letters, digits, . _ -')
        emit_kind(kind, request.scope.get('pwh_scopes'))
        with db() as c:
            emit(c, who, 'note.' + kind, str(body.get('ref') or '')[:200] or None, {'text': str(body.get('text', ''))[:4000]})
        return {}

    @api('worker')
    def r_claim(request, who, body):
        w = body.get('worker', '')
        # hub jobs are run by runner.py on the hub server, never handed out. The console client claims console
        # jobs only, and nothing else may claim them (1.9)
        if who in CONSOLE_CLIENTS:
            if w != 'console':
                raise Refused('the console client claims console jobs only')
        elif w != WORKER_PC:
            raise Refused(f'workers can claim {WORKER_PC} jobs only')
        slots = body.get('slots')
        try:
            slots = None if slots is None else max(1, min(16, int(slots)))
        except (TypeError, ValueError):
            raise Refused('slots: an integer')
        nudge = body.get('nudge') if isinstance(body.get('nudge'), list) else []
        with db() as c:
            if w == 'console':
                return {'claim': console_claim(c, who, slots, nudge)}
            return {'claim': worker_claim(c, w, who, slots, local_models=body.get('local_models'))}

    def console_only(who):
        if who not in CONSOLE_CLIENTS:
            raise Refused('for the console client only')

    @api('worker')
    def r_console_op(request, who, body):
        console_only(who)
        with db() as c:
            return console_op(c, who, int(request.path_params['jid']), body)

    @api('worker')
    def r_console_mine(request, who, body):
        console_only(who)
        with db() as c:
            if EVALS_ON:
                evals.day_state(c, record=True)     # 1.17: the 17:00 decision lands on this 30 s scan even when the slots are busy
            return {'jobs': console_mine(c, who), 'console': console_status(c)}

    @api('worker')
    def r_console_spend(request, who, body):
        console_only(who)
        with db() as c:
            return console_spend(c, who, body)

    # 1.17, downtime evals: the console worker asks for an item only when it is idle; the hub gates it
    @api('worker')
    def r_eval_claim(request, who, body):
        console_only(who)
        if not EVALS_ON:
            return {'eval': None, 'why': 'the evals module is off'}
        with db() as c:
            e, why = evals.claim(c, who, body)
            return {'eval': e, 'why': why}

    @api('worker')
    def r_eval_result(request, who, body):
        console_only(who)
        with db() as c:
            return evals.result(c, who, body)

    @api('worker')
    def r_eval_judge(request, who, body):
        console_only(who)
        with db() as c:
            return evals.judge(c, who, body)

    @api('worker')
    def r_inventory(request, who, body):
        # a worker reports its OWN machine: the host is the client's name, never taken from the body
        items = body.get('items')
        if not isinstance(items, list) or len(items) > 3000:
            raise Refused('items: a list of up to 3000')
        with db() as c:
            known = c.execute('SELECT 1 FROM infra_meta WHERE k = ?', ('inv_collected:' + who,)).fetchone()
            n = infra.apply_snapshot(c, {'items': items, 'kinds': body.get('kinds') or [], 'collected': now()},
                                     first=not known, host=who)
            infra.sweep(c)
        return {'items': n, 'host': who}

    @api('worker')
    def r_heartbeat(request, who, body):
        with db() as c:
            return heartbeat(c, who, body)

    @api('worker')
    def r_finish(request, who, body):
        with db() as c:
            jid = int(request.path_params['jid'])
            r = c.execute('SELECT status, claimed_by FROM jobs WHERE id = ?', (jid,)).fetchone()
            if r and r['status'] == 'running' and r['claimed_by'] == who and (body.get('tokens') or body.get('ctx_window')):
                ingest_tokens(c, jid, who, body.get('tokens'), body)   # 1.26: the last records
            res = finish_job(c, who, jid, bool(body.get('ok')), body.get('output'),
                             body.get('error'), body.get('needs_human'), body.get('retry_after'), bool(body.get('no_retry')),
                             None if body.get('alive') is None else bool(body.get('alive')), body.get('work'), body.get('api'),
                             body.get('ship_check'), body.get('cancel_nonce'), body.get('fuse'))
            return res if isinstance(res, dict) else {}       # 1.27: a stop report answers its cancel_state

    # 1.27: the cancel stop and check records per commit
    @api('worker')
    def r_jobs_state(request, who, body):
        with db() as c:
            return cancel_jobs_state(c, who, body.get('jobs') if isinstance(body.get('jobs'), list) else [])

    @api('worker')
    def r_cancelled(request, who, body):
        with db() as c:
            return cancel_report(c, who, int(request.path_params['jid']), body)

    @api('worker')
    def r_check_record(request, who, body):
        with db() as c:
            return check_add(c, who, body, via='worker')

    @api('read')
    def r_checks(request, who, body):
        with db() as c:
            return check_status_of(c, request.query_params.get('sha', ''), request.query_params.get('scope') or None)

    home_hosts = HOME_HOSTS

    def home_ok(request):
        # original Host, so a request that came in as hub.example.com never matches. A bare IP Host (no port)
        # inside hub.home_cidrs (e.g. a VPN's 100.64.0.0/10) counts too.
        host = request.headers.get('host', '')
        if host in home_hosts:
            return True
        if not HOME_NETS or not host[:1].isdigit():
            return False
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        return any(ip in n for n in HOME_NETS)

    async def home_summary(request):
        if not home_ok(request):
            return PlainTextResponse('not found', status_code=404)
        with db() as c:
            s = summary(c)
        return JSONResponse(s)

    async def home_thread(request):
        """a home dashboard's thread view: read-only, same VPN gate as the summary."""
        if not home_ok(request):
            return PlainTextResponse('not found', status_code=404)
        tid = int(request.path_params['tid'])
        with db() as c:
            t = c.execute('SELECT * FROM threads WHERE id = ?', (tid,)).fetchone()
            if not t:
                return JSONResponse({'ok': False, 'error': 'no such thread'}, status_code=404)
            ents = [dict(at=iso(r['created']), source=r['source'], text=r['text'][:2000]) for r in c.execute(
                'SELECT * FROM entries WHERE thread_id = ? ORDER BY id DESC LIMIT 40', (tid,))]
            n = c.execute('SELECT COUNT(*) FROM entries WHERE thread_id = ?', (tid,)).fetchone()[0]
            last = c.execute(f"""SELECT MAX(created) FROM entries WHERE thread_id = ?
                                 AND source NOT IN ({','.join('?' * len(QUIET_SOURCES))})""", (tid, *QUIET_SOURCES)).fetchone()[0]
            disc = max(t['last_seen'] or 0, last or 0) or None
        return JSONResponse({'ok': True, 'thread': dict(id=t['id'], title=t['title'], summary=t['summary'], status=t['status'],
                                                         n=n, created=iso(t['created']), last_discussed=iso(disc) if disc else None,
                                                         **bin_view(t)),
                             'entries': ents})

    async def home_route(request):
        """a home dashboard's route tester: where a request would land. Never files anything."""
        if not home_ok(request):
            return PlainTextResponse('not found', status_code=404)
        try:
            body = await request.json()
            text = clean((body or {}).get('text'), 'text', 4000)
        except Refused as e:
            return JSONResponse({'ok': False, 'error': str(e)}, status_code=400)
        except Exception:                                   # noqa: BLE001 - bad JSON
            return JSONResponse({'ok': False, 'error': 'bad JSON'}, status_code=400)

        def go():           # 1.25: off the event loop (the router may make a model call)
            with db() as c:
                return route_chat(c, text, who='home')
        return JSONResponse({'ok': True, **(await run_in_threadpool(go))})

    pages = Starlette(routes=[
        Route('/api/summary', r_summary), Route('/api/threads', r_threads), Route('/api/net', r_net), Route('/api/threads/{tid:int}', r_thread),
        Route('/api/jobs', r_jobs), Route('/api/jobs/{jid:int}', r_job), Route('/api/events', r_events), Route('/api/beats', r_beats),
        Route('/api/skills', r_skills), Route('/api/infra', r_infra), Route('/api/services', r_services),
        Route('/api/exchange/pending', r_exchange), Route('/api/route', r_route, methods=['POST']),
        Route('/api/dispatch', r_dispatch, methods=['POST']),
        Route('/api/jobs/{jid:int}/tokens', r_job_tokens),          # 1.26: the token waterfall's rows
        Route('/api/jobs/{jid:int}/resolve', r_resolve, methods=['POST']),
        Route('/api/jobs/{jid:int}/cancel', r_cancel, methods=['POST']),
        Route('/api/jobs/{jid:int}/resolve-failed', r_resolve_failed, methods=['POST']),
        Route('/api/jobs/{jid:int}/override', r_override, methods=['POST']),
        Route('/api/jobs/{jid:int}/settle', r_settle, methods=['POST']),
        Route('/api/settings', r_settings), Route('/api/settings/set', r_settings_set, methods=['POST']),
        Route('/api/worker/advise/claim', r_advise_claim, methods=['POST']),
        Route('/api/worker/advise/{jid:int}', r_advise_answer, methods=['POST']),
        Route('/api/worker/approve/claim', r_approve_claim, methods=['POST']),
        Route('/api/worker/route/claim', r_route_claim, methods=['POST']),            # 1.30
        Route('/api/worker/route/{rid:int}', r_route_answer, methods=['POST']),
        Route('/api/worker/approve/{jid:int}', r_approve_answer, methods=['POST']),
        Route('/api/approver/off/{nonce}', r_approver_off, methods=['POST']),
        Route('/api/ingest', r_ingest, methods=['POST']), Route('/api/emit', r_emit, methods=['POST']),
        Route('/api/threads/{tid:int}/bin', r_bin, methods=['POST']),
        Route('/api/activity', r_activity, methods=['POST']),
        Route('/api/chats', r_chats), Route('/api/chats/sync', r_chats_sync, methods=['POST']),
        Route('/api/chats/move', r_chats_move, methods=['POST']),
        Route('/api/worker/claim', r_claim, methods=['POST']),
        Route('/api/credit/reading', r_credit_reading, methods=['POST']),
        Route('/api/worker/console/mine', r_console_mine, methods=['POST']),
        Route('/api/worker/console/spend', r_console_spend, methods=['POST']),
        Route('/api/worker/eval/claim', r_eval_claim, methods=['POST']),
        Route('/api/worker/eval/result', r_eval_result, methods=['POST']),
        Route('/api/worker/eval/judge', r_eval_judge, methods=['POST']),
        Route('/api/worker/console/{jid:int}', r_console_op, methods=['POST']),
        Route('/api/worker/finish/{jid:int}', r_finish, methods=['POST']),
        Route('/api/worker/inventory', r_inventory, methods=['POST']),
        Route('/api/worker/heartbeat', r_heartbeat, methods=['POST']),
        Route('/api/worker/jobs-state', r_jobs_state, methods=['POST']),            # 1.27
        Route('/api/worker/cancelled/{jid:int}', r_cancelled, methods=['POST']),
        Route('/api/worker/check', r_check_record, methods=['POST']),
        Route('/api/checks', r_checks),
        Route('/home/summary', home_summary),
        Route('/home/threads/{tid:int}', home_thread), Route('/home/route', home_route, methods=['POST']),
        Route('/', lambda r: PlainTextResponse(VERSION + ' — Claude connects at /x/<client token>/mcp')),
    ])

    async def app(scope, receive, send):
        if scope['type'] == 'lifespan':
            return await inner(scope, receive, send)
        if scope['type'] != 'http':
            return
        path = scope.get('path', '')
        tok = None
        if path.startswith('/x/'):
            parts = path.split('/', 3)
            if len(parts) >= 3:
                tok = parts[2]
                scope = dict(scope, path='/' + (parts[3] if len(parts) > 3 else 'mcp'), raw_path=None)
            if not scope['path'].startswith('/mcp'):     # /x/<anything>/… reaches MCP and nothing else
                await send({'type': 'http.response.start', 'status': 404, 'headers': [(b'content-type', b'text/plain')]})
                await send({'type': 'http.response.body', 'body': b'not found'})
                return
        elif scope['path'].startswith('/mcp'):
            for k, v in scope.get('headers', []):
                if k == b'authorization' and v.lower().startswith(b'bearer '):
                    tok = v[7:].decode('latin-1').strip()
        if scope['path'].startswith('/mcp'):
            cl = client_by_token(tok) if tok else None
            if not cl or 'mcp' not in cl['scopes']:
                await send({'type': 'http.response.start', 'status': 404, 'headers': [(b'content-type', b'text/plain')]})
                await send({'type': 'http.response.body', 'body': b'not found'})
                return
            reset = CLIENT.set(cl)
            try:
                return await inner(scope, receive, send)
            finally:
                CLIENT.reset(reset)
        return await pages(scope, receive, send)

    return app
