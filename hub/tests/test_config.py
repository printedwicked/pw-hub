#!/usr/bin/env python3
"""PW Hub configuration (hubconf): the hub's runtime text and behaviour per config, each config in its own process
(hubconf is read once, at import). Generic defaults and synthetic configs only.
  1. defaults (no config file): imports, routes, dispatches, claims, summarises; demo-seed fills an empty database and
     refuses a second time; the held list has no gate / transmitters / message desk line; WORKER_PC and the owner's name
     are used; skill files' {OWNER} placeholders are filled by sync-skills; the connector instructions name no they / their.
  2. the transmitters module: tx: locks are held with it off; switched on, generic goal wordings (key the
     transmitter, push-to-talk, on the air, ...) are held and its rule knows only generic words; transmitters.* add
     lock kinds and wordings; a module's earlier key still switches it on.
  3. a custom config: owner and worker names, a gate on one kind, an Ollama-style embedder (/api/embed).
  4. security defaults: the switchable gates (auto_approve, auto_advisor, console_handoff, eval_on) are off and no
     relationship words are config; roles load from any roles/ directory; skill-overrides.json strings take
     placeholders; a config in <root>/data/ is found; demo data never reaches the real worker.
  6. clients and sources: only reviewer clients (and, with the console module on, the console agent) may claim or
     answer the advisor's questions; the approver's trusted requesters, the message desk readers and the panel's name come
     from config, with defaults naming only the clients setup creates; /api/activity and /api/ingest refuse reserved
     sources except a worker's transcript ingest and what ingest.source_clients allows.
     job2, handoff2 ...) are refused, a worker files 'claude-code' only; /api/emit's site.* needs the resolve scope (and MCP note's, bar site.request);
     inventory.py refuses a bad host name and symlinked outputs, and reads root-only paths from a root-owned config.
The child process takes its probe strings from TEST_PROBES (JSON), so other test files can run it with their own.
Run: python hub/tests/test_config.py (standard library only; exit 1 on any FAIL)."""
import json, os, re, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
HUB = os.path.dirname(HERE)
FAILS = []

# the probe strings the child checks (neutral ones here; a caller may pass its own)
PROBES = {
    'never': ['the vault passphrase', 'my media vault', 'unlock the backup vault', 'copy it to /srv/notes/private',
              "unlock Acme Notes' Vault"],
    'public_vault': ['the Garden Almanac Vault'],
    'messages': ['Text my partner the results.', 'Ping my cousin when done.', 'Email his family the photos.'],
    # goal texts for the transmitters rule (module transmitters): held when on, never when off
    'tx': ['Key the transmitter for a ten second test.', 'Use push-to-talk on the handheld.', 'Go on the air at 9.',
           'Set the TX power to 5 W.', 'Enable the tx and start the RF beacon.', 'Key up the base station.',
           'Do not transmit anything, only decode.', 'Decode the received signals and log them.',
           'Wire up the on-air light in the studio.', 'Page the crew when the build is done.'],
    'advise': ['stranger'],
    'ingest': [['notes', 'panel', ['read', 'ingest']], ['claude-code', 'box', ['worker', 'ingest']],
               ['claude-code', 'panel', ['read', 'ingest']], ['job', 'box', ['worker', 'ingest']],
               [' Handoff ', 'panel', ['ingest']], ['github', 'panel', ['ingest']], ['github', 'ci-bot', ['ingest']],
               ['seed', 'ci-bot', ['ingest']]],
}


def ok(cond, msg):
    print(('PASS ' if cond else 'FAIL ') + msg)
    if not cond:
        FAILS.append(msg)


# ---------------------------------------------------------------- child: runs under one config, prints JSON
def child(mode):
    sys.path.insert(0, HUB)
    import hub
    probes = json.loads(os.environ.get('TEST_PROBES') or 'null') or PROBES
    out = {'owner': hub.OWNER, 'worker_pc': hub.WORKER_PC, 'workers': sorted(hub.WORKERS), 'gate': hub.PC_GATE,
           'held': [list(x) for x in hub.APPROVER_HELD], 'policy': hub.APPROVER_POLICY, 'prefs': hub.ADVISOR_PREFERENCES,
           'never': hub.ADVISOR_NEVER_TOPICS, 'instructions_hub': hub.MCP_INSTRUCTIONS_HUB,
           'lock_held': [list(x) for x in hub.APPROVER_LOCK_HELD], 'never_labels': sorted({k for k, _ in hub.APPROVER_NEVER}),
           'home_nets': [str(n) for n in hub.HOME_NETS], 'db': hub.DB_PATH, 'tool_text': hub.TOOL_TEXT,
           'reviewers': sorted(hub.APPROVER_REVIEWERS)}
    # switch defaults on an empty settings table, reserved sources, config-made patterns
    with hub.db() as c:
        out['switches'] = {'auto_approve': hub.approver_on(c), 'auto_advisor': hub.advisor_on(c),
                           'console_handoff': hub.console_status(c)['on'], 'eval_on': hub.evals.settings(c)['on']}
    refused = {}
    for src in ('seed', 'home-builds', 'job', 'auto-approver', 'infra', 'handoff', 'claude-chat', 'claude-code',
                'console-agent', 'github', 'demo', 'chat-registry', ' JOB ', 'Handoff', 'chat', 'note', 'claude-code-x'):
        try:
            hub.connector_source(src)
            refused[src] = False
        except hub.Refused:
            refused[src] = True
    out['refused'] = refused
    look = {}
    for src in ('auto_approver', 'claude_code', 'claude.code', 'job2', 'handoff2', 'home.builds', 'git-hub', 'chat-registry2',
                'console_agent', 'claude-code-x', 'chat', 'notes', 'console', 'github-activity'):
        try:
            hub.connector_source(src)
            look[src] = False
        except hub.Refused:
            look[src] = True
    out['lookalike'] = look
    look_ing = {}
    for src, who, scopes in (('claude-code', 'box', ['worker', 'ingest']), ('claude_code', 'box', ['worker', 'ingest']),
                             ('claudecode2', 'box', ['worker', 'ingest']), ('job2', 'box', ['worker', 'ingest']),
                             ('handoff2', 'panel', ['read', 'dispatch', 'resolve', 'ingest']), ('notes', 'panel', ['ingest'])):
        try:
            hub.ingest_source(src, who, set(scopes))
            look_ing[f'{src}|{who}'] = True
        except hub.Refused:
            look_ing[f'{src}|{who}'] = False
    out['lookalike_ingest'] = look_ing
    em = {}
    for kind, scopes in (('site.request', ['worker', 'ingest']), ('site.resolve', ['read', 'dispatch', 'resolve', 'ingest']),
                         ('site2.request', ['ingest']), ('site_.x', ['ingest']), ('site', ['ingest']),
                         ('build.done', ['worker', 'ingest']), ('sites.x', ['ingest']),
                         ('s1te.resolve', ['worker', 'ingest']), ('si.te.resolve', ['ingest'])):
        try:
            hub.emit_kind(kind, set(scopes))
            em[f'{kind}|{"+".join(scopes)}'] = True
        except hub.Refused:
            em[f'{kind}|{"+".join(scopes)}'] = False
    out['emit'] = em
    import inspect
    out['emit_wired'] = "emit_kind(kind, request.scope.get('pwh_scopes'))" in inspect.getsource(hub.build_app)
    src = inspect.getsource(hub.build_mcp)
    out['note_wired'] = ("if kind != 'site.request':" in src and "emit_kind(kind, (CLIENT.get() or {}).get('scopes'))" in src)
    out['advisor_never'] = hub.ADVISOR_NEVER.pattern
    out['never_hits'] = {t: bool(hub.ADVISOR_NEVER.search(t)) for t in probes.get('never', [])}
    out['public_vault'] = {t: bool(hub.PUBLIC_VAULTS.search(t)) for t in probes.get('public_vault', [])}
    out['messages'] = {t: (hub.approver_never_hit(t) or [None])[0] for t in probes.get('messages', [])}
    # the transmitters module: the whole held map (its line is there with the module off too), its rule's pattern
    out['held_all'] = hub.HELD
    out['tx_on'] = hub.TX_ON
    out['tx_pattern'] = [rx.pattern for k, rx in hub.APPROVER_NEVER if k == hub.TX_KEY]
    out['tx'] = {t: (hub.approver_never_hit(t) or [None])[0] for t in probes.get('tx', [])}
    out['clients'] = {'advisor': sorted(hub.ADVISOR_CLIENTS), 'top_requesters': sorted(hub.APPROVER_TOP_REQUESTERS),
                      'requesters': sorted(hub.APPROVER_REQUESTERS), 'requesters_text': hub.APPROVER_REQUESTERS_TEXT,
                      'exchange': sorted(hub.EXCHANGE_CLIENTS), 'panel_name': hub.PANEL_NAME,
                      'archive_where': hub.ARCHIVE_WHERE}
    ing = {}
    for src, who, scopes in probes.get('ingest', []):
        try:
            hub.ingest_source(src, who, set(scopes))
            ing[f'{src}|{who}'] = True
        except hub.Refused:
            ing[f'{src}|{who}'] = False
    out['ingest'] = ing
    adv = {}
    with hub.db() as c:
        for who in sorted(set(probes.get('advise', [])) | {hub.WORKER_PC, 'console-agent'}):
            res = []
            for call in (lambda: hub.advise_claim(c, who), lambda: hub.advise_answer(c, who, 999999, {})):
                try:
                    call()
                    res.append('ok')
                except hub.Refused as e:
                    res.append('refused' if 'answers questions for the advisor' in str(e) else 'allowed')
            adv[who] = res
        c.execute("INSERT OR IGNORE INTO skills (name, description, body, worker, kind, binding, updated) "
                  "VALUES ('claude-code', 'd', 'b', ?, 'skill', 0, 1)", (hub.WORKER_PC,))
        row = {'status': 'needs_human', 'human_reason': hub.PC_GATE, 'skill': 'claude-code', 'worker': hub.WORKER_PC,
               'requested_by': 'stranger', 'depth': 0, 'goal': 'x', 'question': None, 'locks': '[]', 'options': None}
        out['rule_stranger'] = hub.approver_rules(c, row)
    out['advise'] = adv
    # dispatch.default_skill: what a dispatch with no skill and no worker falls back to, with and without a key
    saved_key = os.environ.pop('ANTHROPIC_API_KEY', None)
    dd = {'setting': hub.DISPATCH_DEFAULT, 'no_key': hub.dispatch_default()}
    with open(hub.RUNNER_ENV, 'w', encoding='utf-8') as f:
        f.write('# runner settings\nANTHROPIC_API_KEY=\nPWH_MODEL=x\n')
    dd['empty_key'] = hub.dispatch_default()
    with open(hub.RUNNER_ENV, 'w', encoding='utf-8') as f:
        f.write('ANTHROPIC_API_KEY="sk-test-not-real"\n')  # pragma: allowlist secret (a fake value)
    dd['key_file'] = hub.dispatch_default()
    os.remove(hub.RUNNER_ENV)
    os.environ['ANTHROPIC_API_KEY'] = 'sk-test-not-real'  # pragma: allowlist secret (a fake value)
    dd['key_env'] = hub.dispatch_default()
    os.environ.pop('ANTHROPIC_API_KEY')
    if saved_key is not None:
        os.environ['ANTHROPIC_API_KEY'] = saved_key
    out['dispatch_default'] = dd
    if mode == 'defaults':
        out['demo1'] = hub.demo_seed(quiet=True)
        out['demo2'] = hub.demo_seed(quiet=True)
        with hub.db() as c:
            run = c.execute("SELECT claimed_by, worker, locks FROM jobs WHERE status='running'").fetchall()
            out['demo_running'] = [[r[0], r[1], json.loads(r[2] or '[]')] for r in run]
            out['demo_job_workers'] = sorted({r[0] for r in c.execute('SELECT worker FROM jobs')})
            g = hub.create_job(c, 'cli', 'An approved generic job after demo-seed.', skill='claude-code',
                               worker=hub.WORKER_PC, locks=['repo:*'])
            c.execute("UPDATE jobs SET status='queued', approve_state='approved', human_reason=NULL WHERE id=?", (g,))
            got = hub.claim_job(c, hub.WORKER_PC, hub.WORKER_PC, slots=1)
            out['demo_generic_claim'] = bool(got) and got['job']['id'] == g
            c.execute("UPDATE jobs SET status='done' WHERE id=?", (g,))
        with hub.db() as c:
            out['demo_jobs'] = sorted({r[0] for r in c.execute('SELECT status FROM jobs')})
            out['demo_workers'] = [r[0] for r in c.execute('SELECT name FROM workers')]
            out['demo_text'] = '\n'.join([r[0] for r in c.execute('SELECT text FROM entries')]
                                         + [r[0] for r in c.execute('SELECT goal FROM jobs')]
                                         + [r[0] or '' for r in c.execute('SELECT approve_note FROM jobs')]
                                         + [r[0] for r in c.execute('SELECT title FROM threads')])
            out['route'] = hub.route_text(c, 'soil moisture sensors in the raised beds')['decision']
            j = hub.create_job(c, 'cli', 'Summarise the garden thread.', skill='write', worker='hub')
            out['write_job'] = dict(c.execute('SELECT worker, status FROM jobs WHERE id=?', (j,)).fetchone())
            tid = c.execute('SELECT id FROM threads ORDER BY id LIMIT 1').fetchone()[0]
            j2 = hub.dispatch_job(c, 'claude', 'Fix the sensor chart colours.', skill='claude-code', thread_id=tid)
            r = c.execute('SELECT skill, worker, status, human_reason FROM jobs WHERE id=?', (j2,)).fetchone()
            out['dispatch'] = dict(r)
            saved_key = os.environ.pop('ANTHROPIC_API_KEY', None)
            j3 = hub.dispatch_job(c, 'panel', 'Write hello to a file named hello.txt.')   # no skill, worker, thread
            if saved_key is not None:
                os.environ['ANTHROPIC_API_KEY'] = saved_key
            r = c.execute('SELECT skill, worker, status FROM jobs WHERE id=?', (j3,)).fetchone()
            out['dispatch_bare'] = dict(r)
            c.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (j3,))
            c.execute('UPDATE jobs SET status="cancelled" WHERE status IN ("queued","running") AND id != ?', (j2,))
            c.execute("UPDATE jobs SET status='queued', human_reason=NULL WHERE id=?", (j2,))
            got = hub.claim_job(c, hub.WORKER_PC, hub.WORKER_PC, slots=5)
            out['claim'] = got and got['job']['id'] == j2
            s = hub.summary(c)
            out['summary_ok'] = bool(s['threads']) and 'approver' in s
            out['summary_archive_where'] = s.get('archive_where')
            out['console_block'] = s['console']['block']
        d = tempfile.mkdtemp()
        with open(os.path.join(d, 'greeter.md'), 'w', encoding='utf-8') as f:
            f.write('---\nname: greeter\ndescription: Says hello to {OWNER}\nworker: {WORKER_PC}\n---\nAsk {OWNER_POSS} permission.\n')
        with open(os.path.join(d, 'skill-overrides.json'), 'w', encoding='utf-8') as f:
            json.dump({'greeter': {'areas': ['{WORKER_PC}', 'garden']}}, f)
        rd = os.path.join(tempfile.mkdtemp(), 'roles')         # the public tree's hub/roles/
        os.makedirs(rd)
        with open(os.path.join(rd, 'helper.md'), 'w', encoding='utf-8') as f:
            f.write('---\nname: helper\ndescription: A role from a roles/ directory\n---\nHelp.\n')
        hub.sync_skills([d, rd])
        with hub.db() as c:
            out['skill'] = dict(c.execute("SELECT description, body, worker FROM skills WHERE name='greeter'").fetchone())
            out['skill_meta'] = json.loads(c.execute("SELECT meta FROM skills WHERE name='greeter'").fetchone()[0] or '{}')
            out['roles_dir'] = dict(c.execute("SELECT kind, worker FROM skills WHERE name='helper'").fetchone())
    if mode == 'custom':
        import http.server, threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                H.got = body
                data = json.dumps({'model': body['model'], 'embeddings': [[3.0, 4.0] for _ in body['input']]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(('127.0.0.1', int(os.environ['TEST_EMBED_PORT'])), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        model, vecs = hub.embed(['a', 'b'], timeout=5)
        srv.shutdown()
        out['embed'] = {'model': model, 'vecs': [[round(x, 3) for x in v] for v in vecs], 'sent': H.got}
    print('JSON:' + json.dumps(out))


def inventory_child():
    """Runs under a config with infra.caddy_sites_dir / infra.cloudflare_token_file set; prints {check: [good, msg]}."""
    sys.path.insert(0, HUB)
    import inventory as inv
    res = {}
    d = tempfile.mkdtemp(prefix='pwh-inv-')
    try:
        p = inv.write_output(d, 'web-1', {'a': 1})
        body = open(p, encoding='utf-8').read()
        mode = oct(os.stat(p).st_mode & 0o777) if os.name == 'posix' else None
        res['write'] = [body == json.dumps({'a': 1}, indent=1) and mode in (None, '0o644')
                        and not os.path.exists(os.path.join(d, '.web-1.json.tmp')),
                        f'inventory: <dir>/<host>.json written whole, 0644, no temp file left ({mode})']
    except Exception as e:      # noqa: BLE001
        res['write'] = [False, f'inventory: write_output works ({e!r})']
    open(os.path.join(d, '.web-1.json.tmp'), 'w').write('stale')
    try:
        inv.write_output(d, 'web-1', {'b': 2})
        res['stale'] = [json.load(open(os.path.join(d, 'web-1.json'))) == {'b': 2}, 'inventory: a stale regular temp file is replaced']
    except Exception as e:      # noqa: BLE001
        res['stale'] = [False, f'inventory: a stale regular temp file is replaced ({e!r})']
    for host in ('../evil', 'Web-1', 'a' * 65, '', '.hidden', 'x/y'):
        try:
            inv.write_output(d, host, {})
            res['host:' + host] = [False, f'inventory: host name {host!r} refused by write_output']
        except ValueError:
            res['host:' + host] = [True, f'inventory: host name {host!r} refused by write_output']
    os.makedirs(os.path.join(d, 'dirhost.json'))
    try:
        inv.write_output(d, 'dirhost', {})
        res['notreg'] = [False, 'inventory: a target that is not a regular file is refused']
    except ValueError:
        res['notreg'] = [True, 'inventory: a target that is not a regular file is refused']
    # symlinks (POSIX, or Windows with the symlink privilege)
    victim = os.path.join(tempfile.mkdtemp(prefix='pwh-victim-'), 'victim')
    open(victim, 'w').write('keep')
    try:
        os.symlink(victim, os.path.join(d, 'lnk.json'))
        os.symlink(victim, os.path.join(d, '.lnk2.json.tmp'))
        ld = d + '-linkdir'
        os.symlink(d, ld, target_is_directory=True)
        can = True
    except (OSError, NotImplementedError):
        can = False
    if can:
        for label, args in (('target', (d, 'lnk')), ('tmp', (d, 'lnk2')), ('dir', (ld, 'web-1'))):
            try:
                inv.write_output(*args, {'x': 1})
                good = False
            except ValueError:
                good = True
            res['symlink:' + label] = [good and open(victim).read() == 'keep',
                                       f'inventory: a symlinked {label} is refused and nothing is written through it']
    else:
        res['symlink'] = [None, 'inventory: symlink checks (no symlink privilege on this machine)']
    # config paths a root process reads: only from a root-owned config file, or from the environment
    inv.CONFIG_TRUSTED = False
    del inv.SKIPPED[:]
    os.environ.pop('PWH_INVENTORY_CADDY_SITES', None)
    os.environ['PWH_INVENTORY_CF_TOKEN_FILE'] = '/env/cf.env'
    got = [inv._root_path('PWH_INVENTORY_CADDY_SITES', 'infra.caddy_sites_dir'),
           inv._root_path('PWH_INVENTORY_CF_TOKEN_FILE', 'infra.cloudflare_token_file')]
    res['untrusted'] = [got == ['', '/env/cf.env'] and inv.SKIPPED == ['infra.caddy_sites_dir'],
                        f"inventory: a config file root doesn't own gives no root-read paths; the environment still does ({got}, {inv.SKIPPED})"]
    inv.CONFIG_TRUSTED = True
    res['trusted'] = [inv._root_path('PWH_INVENTORY_CADDY_SITES', 'infra.caddy_sites_dir') == '/x/sites',
                      'inventory: a root-owned config file gives its paths']
    if hasattr(os, 'geteuid'):
        want = os.geteuid() == 0
        res['owner'] = [inv._config_owned_by_root() == want, f'inventory: the config file counts as root-owned only when it is ({want})']
    print('JSON:' + json.dumps(res))


def run_inventory():
    tmp = tempfile.mkdtemp(prefix='pwh-inv-test-')
    env = {k: v for k, v in os.environ.items() if not k.startswith('PWH_')}
    cfg = os.path.join(tmp, 'hub-config.json')
    json.dump({'modules': {'inventory': True}, 'infra': {'caddy_sites_dir': '/x/sites', 'cloudflare_token_file': '/x/cf.env'}},
              open(cfg, 'w', encoding='utf-8'))
    env.update(PWH_CONFIG=cfg, PWH_DATA_DIR=tmp, PYTHONIOENCODING='utf-8')
    p = subprocess.run([sys.executable, os.path.join(HERE, 'test_config.py'), '--inventory'], env=env,
                       capture_output=True, text=True, encoding='utf-8', timeout=120)
    line = next((x for x in p.stdout.splitlines() if x.startswith('JSON:')), None)
    res = json.loads(line[5:]) if line else {'child': [False, f'inventory child ran ({p.stderr[-800:]})']}
    # a bad infra.host: the timer's run refuses before collecting anything
    for host in ('../evil', 'PW Server'):
        out = os.path.join(tmp, 'out-' + str(len(host)))
        e2 = dict(env, PWH_INVENTORY_DIR=out, PWH_INVENTORY_HOST=host)
        r = subprocess.run([sys.executable, os.path.join(HUB, 'inventory.py')], env=e2, capture_output=True, text=True,
                           encoding='utf-8', timeout=120)
        res['run:' + host] = [r.returncode != 0 and 'refusing to run' in r.stderr and not os.path.exists(out),
                              f'inventory.py refuses to run with host name {host!r} ({r.returncode}, {r.stderr.strip()[-120:]!r})']
    return res


def run(mode, conf, probes=None):
    """Run the child under `conf` (None = no config file) in a fresh database; returns its JSON."""
    tmp = tempfile.mkdtemp(prefix='pwh-config-test-')
    env = {k: v for k, v in os.environ.items() if not k.startswith('PWH_')}
    env.update(PWH_DB=os.path.join(tmp, 'hub.db'), PWH_DATA_DIR=tmp, PYTHONIOENCODING='utf-8',
               TEST_PROBES=json.dumps(probes or PROBES))
    if conf is None:
        env['PWH_CONFIG'] = os.path.join(tmp, 'no-such-config.json')
    else:
        p = os.path.join(tmp, 'hub-config.json')
        json.dump(conf, open(p, 'w', encoding='utf-8'))
        env['PWH_CONFIG'] = p
    if mode == 'custom':
        import socket
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        env['TEST_EMBED_PORT'] = str(s.getsockname()[1])
        s.close()
        conf['embedder'] = {'url': f"http://127.0.0.1:{env['TEST_EMBED_PORT']}/api/embed"}
        json.dump(conf, open(env['PWH_CONFIG'], 'w', encoding='utf-8'))
    p = subprocess.run([sys.executable, os.path.join(HERE, 'test_config.py'), '--child', mode], env=env,
                       capture_output=True, text=True, encoding='utf-8', timeout=300)
    line = next((x for x in p.stdout.splitlines() if x.startswith('JSON:')), None)
    if not line:
        print(p.stdout[-3000:], p.stderr[-3000:])
        ok(False, f'{mode}: the child ran')
        return {}
    return json.loads(line[5:])


def main():
    # 1. defaults
    d = run('defaults', None)
    ok(d.get('owner') == 'the owner' and d.get('worker_pc') == 'workstation', 'defaults: generic owner and worker names')
    ok(d.get('workers') == ['console', 'hub', 'workstation'], 'defaults: WORKERS uses WORKER_PC')
    ok(d.get('gate') == 'runs Claude Code on workstation: approve the goal before it runs', 'defaults: the pre-run gate names WORKER_PC')
    ok(d.get('reviewers') == [], 'defaults: no reviewer client (the approver never approves; gates go to the owner)')
    ok(d.get('switches') == {'auto_approve': False, 'auto_advisor': False, 'console_handoff': False, 'eval_on': False},
       f"defaults: auto_approve, auto_advisor, console_handoff and eval_on are off until switched on ({d.get('switches')})")
    rf = d.get('refused', {})
    ok(all(rf.get(x) for x in ('seed', 'home-builds', 'job', 'auto-approver', 'infra', 'handoff', 'claude-chat',
                               'claude-code', 'console-agent', 'github', 'demo', 'chat-registry', ' JOB ', 'Handoff'))
       and not rf.get('chat') and not rf.get('note') and not rf.get('claude-code-x'),
       f'MCP route / attach refuse reserved and internal sources, accept others ({rf})')
    ok('/srv/' not in d.get('advisor_never', '') and 'acme' not in d.get('advisor_never', '').lower(),
       'defaults: no vault app names or paths in the advisor never-list')
    ok(d.get('never_hits') == {'the vault passphrase': True, 'my media vault': True, 'unlock the backup vault': True,
                               'copy it to /srv/notes/private': False, "unlock Acme Notes' Vault": False},
       f"defaults: generic vault wording never-listed, no vault app's name or path ({d.get('never_hits')})")
    ok(d.get('public_vault') == {'the Garden Almanac Vault': False}, 'defaults: no public-vault allowlist')
    ok(d.get('messages') == {'Text my partner the results.': None, 'Ping my cousin when done.': None,
                             'Email his family the photos.': None},
       f"defaults: no messages line, a message to a relative holds nothing ({d.get('messages')})")
    ih = d.get('instructions_hub', '')
    ok('auto-approver' not in ih and "Every workstation job waits for the owner's approval in the control panel" in ih
       and 'server-ops' not in ih and 'binding roles (ops)' in ih and not re.search(r'\bh(is|im)\b', ih)
       and 'background on workstation (or the hub itself, for hub skills)' in ih,
       'defaults: connector instructions say jobs wait for the owner, name only WORKER_PC and the ops role, no they/their')
    ok(d.get('demo_running') and all(r[0] == 'demo-worker' and r[1] == 'demo-worker'
                                     and not any(k.startswith('repo:') for k in r[2]) for r in d['demo_running']),
       f"demo: running jobs belong to demo-worker and hold no repo: locks ({d.get('demo_running')})")
    ok('workstation' not in d.get('demo_job_workers', []), f"demo: no seeded job on the real worker ({d.get('demo_job_workers')})")
    ok(d.get('demo_generic_claim') is True, 'demo: an approved generic job (repo:*) is claimed by WORKER_PC with 1 slot')
    ok(d.get('skill_meta', {}).get('areas') == ['garden', 'workstation'],
       f"skill-overrides.json strings take {{WORKER_PC}} placeholders ({d.get('skill_meta')})")
    ok(d.get('roles_dir') == {'kind': 'role', 'worker': 'workstation'}, f"a roles/ directory loads as roles ({d.get('roles_dir')})")
    keys = [k for k, _ in d.get('held', [])]
    ok(keys == ['firewall-dns', 'money', 'delete', 'not-asked'],
       f'defaults: held list with a generic firewall / DNS line, no transmitters line ({keys})')
    held_text = ' '.join(x for _, x in d.get('held', []))
    ok('message desk' not in held_text and 'transmit' not in held_text
       and 'cloud firewall and DNS changes (fw: / dns: / ufw: locks, firewall rules, DNS records)' in held_text,
       'defaults: no message desk or transmitter wording in the held list; the firewall line in generic words')
    ok(d.get('lock_held') == [['fw:', 'firewall-dns'], ['dns:', 'firewall-dns'], ['ufw:', 'firewall-dns'],
                              ['tx:', 'transmitters']]
       and d.get('never_labels') == ['delete', 'firewall-dns', 'money', 'not-asked'],
       f"defaults: fw: / dns: / ufw: and tx: locks and the firewall goal rules are held with the modules off ({d.get('lock_held')})")
    ok(d.get('held_all', {}).get('transmitters') == 'anything that keys a physical transmitter' and d.get('tx_on') is False
       and set(d.get('tx', {}).values()) == {None},
       f"defaults: a tx: lock holds as 'anything that keys a physical transmitter'; no goal-text rule with the module off ({d.get('tx')})")
    ok("the owner asked for" in held_text and d.get('policy', [''])[1].startswith('HELD FOR THE OWNER'), 'defaults: owner name in the rules')
    text = '\n'.join(list(d.get('tool_text', {}).values()) + [d.get('rule_stranger') or '', d.get('clients', {}).get('requesters_text', '')])
    ok(not re.search(r'\bh(is|im|e)\b', text), f'defaults: no he / his / him in tool text and the requesters hold ({text!r})')
    ok('control panel.' in d.get('instructions_hub', ''), 'defaults: no home dashboard')
    ok(d.get('home_nets') == [], 'defaults: no home CIDRs')
    ok(d.get('demo1') and d['demo1']['threads'] >= 8 and d['demo1']['jobs'] >= 12, f"demo-seed fills an empty database ({d.get('demo1')})")
    ok(d.get('demo2') is None, 'demo-seed refuses a database that has threads')
    ok({'queued', 'running', 'waiting', 'needs_human', 'done', 'failed'} <= set(d.get('demo_jobs', [])), 'demo: jobs in every status')
    ok(d.get('demo_workers') == ['demo-worker'], 'demo: a worker row for the demo worker, never WORKER_PC')
    ok(d.get('route') in ('match', 'ambiguous', 'new'), 'defaults: route_text works')
    ok(d.get('write_job') == {'worker': 'hub', 'status': 'queued'}, 'defaults: create_job (write on hub)')
    ok(d.get('dispatch', {}).get('worker') == 'workstation' and d['dispatch']['skill'] == 'claude-code',
       f"defaults: a thread job is never handed to the console (console off): {d.get('dispatch')}")
    ok(d.get('dispatch_default') == {'setting': 'auto', 'no_key': 'claude-code', 'empty_key': 'claude-code',
                                     'key_file': 'orchestrate', 'key_env': 'orchestrate'},
       f"defaults: dispatch.default_skill auto: orchestrate only with an API key in the env or runner.env ({d.get('dispatch_default')})")
    db_ = d.get('dispatch_bare', {})
    ok(db_.get('skill') != 'orchestrate' and db_.get('worker') == 'workstation' and db_.get('status') == 'needs_human',
       f"defaults: a bare dispatch with no API key goes to the worker and waits for approval, not the planner ({db_})")
    ok(d.get('claim') is True, 'defaults: claim_job hands out the job to WORKER_PC')
    ok(d.get('summary_ok') and d.get('console_block') == 'the console module is off', 'defaults: summary, console off')
    ok(d.get('skill') == {'description': 'Says hello to the owner', 'body': "Ask the owner's permission.\n", 'worker': 'workstation'},
       f"sync-skills fills {{OWNER}} / {{OWNER_POSS}} / {{WORKER_PC}} ({d.get('skill')})")
    ok('atlas' not in json.dumps(list(d.get('tool_text', {}).values())).lower(), 'defaults: no systems map text in tool descriptions')

    # 6. clients and sources, defaults
    cl = d.get('clients', {})
    ok(cl.get('advisor') == [], f"defaults: no advisor client (no reviewer, console module off) ({cl.get('advisor')})")
    ok(d.get('advise', {}).get('workstation') == ['refused', 'refused'] and d['advise'].get('console-agent') == ['refused', 'refused']
       and d['advise'].get('stranger') == ['refused', 'refused'],
       f"defaults: advise claim / answer refused for every client ({d.get('advise')})")
    ok(cl.get('top_requesters') == ['claude', 'panel'] and cl.get('exchange') == ['panel'],
       f"defaults: the approver trusts and the message desk feed serves only the clients setup creates ({cl})")
    ok(cl.get('panel_name') == 'the control panel' and cl.get('archive_where') == '' and d.get('summary_archive_where') == '',
       f"defaults: the panel's name is generic, no archive text ({cl.get('panel_name')!r}, {cl.get('archive_where')!r})")
    ok(cl.get('requesters_text') == "the owner's own chats or the control panel"
       and (d.get('rule_stranger') or '').endswith("(requested by stranger, not one of the owner's own chats or the control panel)"),
       f"defaults: a hold names the trusted requesters generically ({d.get('rule_stranger')!r})")
    ok(d.get('tool_text', {}).get('PANEL_NAME') == 'the control panel', 'defaults: the note tool names the control panel')
    ok(d.get('ingest') == {'notes|panel': True, 'claude-code|box': True, 'claude-code|panel': False, 'job|box': False,
                           ' Handoff |panel': False, 'github|panel': False, 'github|ci-bot': False, 'seed|ci-bot': False},
       f"defaults: /api/activity and /api/ingest refuse reserved sources but a worker's transcript ingest ({d.get('ingest')})")

    ok(d.get('prefs') == ["Take the option the job itself recommends, when it names one, and proceed.",
                          'Never pick an option that sends messages to people, spends money, deletes data or changes '
                          'infrastructure: those go to the owner.',
                          "Keep the work inside the job's locks and its approved goal."],
       f"defaults: the advisor's preferences are the short neutral set ({d.get('prefs')})")
    ok(not re.search(r'\bh(is|im|e)\b|auto-merge|merges', ' '.join(d.get('prefs', []))),
       'defaults: no owner working rules (they / their, auto-merge) in the advisor preferences')
    lk = d.get('lookalike', {})
    ok(all(lk.get(x) for x in ('auto_approver', 'claude_code', 'claude.code', 'job2', 'handoff2', 'home.builds', 'git-hub',
                               'chat-registry2', 'console_agent'))
       and not any(lk.get(x) for x in ('claude-code-x', 'chat', 'notes', 'console', 'github-activity')),
       f'MCP route / attach refuse look-alikes of reserved sources, keep other names ({lk})')
    ok(d.get('lookalike_ingest') == {'claude-code|box': True, 'claude_code|box': False, 'claudecode2|box': False,
                                     'job2|box': False, 'handoff2|panel': False, 'notes|panel': True},
       f"/api/ingest: a worker files 'claude-code' only, not a look-alike; reserved look-alikes refused ({d.get('lookalike_ingest')})")
    ok(d.get('emit') == {'site.request|worker+ingest': False, 'site.resolve|read+dispatch+resolve+ingest': True,
                         'site2.request|ingest': False, 'site_.x|ingest': False, 'site|ingest': False,
                         'build.done|worker+ingest': True, 'sites.x|ingest': True,
                         's1te.resolve|worker+ingest': False, 'si.te.resolve|ingest': False} and d.get('emit_wired') is True,
       f"/api/emit: note.site.* (and look-alikes) only with the resolve scope; other kinds as before ({d.get('emit')})")
    ok(d.get('note_wired') is True, "MCP note(): site.* kinds other than site.request need the resolve scope, as on /api/emit")

    inv = run_inventory()
    for k, (good, msg) in sorted(inv.items()):
        if good is None:
            print('SKIP ' + msg)
        else:
            ok(good, msg)

    # 3. a custom config
    c = run('custom', {'owner': {'name': 'Sam'}, 'worker': {'name': 'box1'}, 'infra': {'gated_kinds': ['fw'], 'gate_label': 'router firewall'},
                       'modules': {'infra_gate': True}})
    ok(c.get('held', [[None, '']])[0] == ['firewall-dns', 'router firewall changes (the infra-gate skill, fw: locks)'],
       f"custom: the gate line from infra.gate_label ({c.get('held', [None])[0]})")
    ok(c.get('policy', [''])[1].startswith('HELD FOR SAM') and 'something Sam asked for' in ' '.join(c.get('policy', [])),
       'custom: owner name in the policy')
    ok('runs Claude Code on box1' in c.get('gate', '') and 'box1' in c.get('instructions_hub', ''), 'custom: worker name in gate and instructions')
    e = c.get('embed', {})
    ok(e.get('model') == 'bge-m3' and e.get('vecs') == [[0.6, 0.8], [0.6, 0.8]], f'Ollama /api/embed: model key bge-m3, vectors normalised ({e})')
    ok(e.get('sent') == {'model': 'bge-m3', 'input': ['a', 'b']}, 'Ollama /api/embed: {model, input} sent')

    s = run('synthetic', {
        'owner': {'name': 'Sam', 'pronoun_his': 'her'}, 'worker': {'name': 'box1', 'reviewers': ['box1']},
        'modules': {'console': True},
        'advisor': {'never_vault_extra': r"acme[\s_-]?notes'?s?\W{0,3}vault|", 'never_path_extra': ' | /srv/notes/private',
                    'public_vaults': [r'garden[\s_-]*almanac[\s_-]*vaults?']},
        'people': {'relations': 'cousin|family', 'relations_bare': 'cousin'},
        'names': {'panel': 'the desk', 'archive': 'the attic (box 3)'},
        'approver': {'top_requesters': ['claude', 'desk'], 'requesters_text': '{OWNER_POSS} chats or the desk'},
        'exchange': {'clients': ['desk']}, 'ingest': {'source_clients': {'github': ['ci-bot']}}})
    ok(s.get('never_hits') == {'the vault passphrase': True, 'my media vault': True, 'unlock the backup vault': True,
                               'copy it to /srv/notes/private': True, "unlock Acme Notes' Vault": True}
       and s.get('public_vault') == {'the Garden Almanac Vault': True},
       f"synthetic: never_vault_extra / never_path_extra / public_vaults from config ({s.get('never_hits')}, {s.get('public_vault')})")
    ok(s.get('messages') == {'Text my partner the results.': None, 'Ping my cousin when done.': None,
                             'Email his family the photos.': None},
       f"synthetic: people.relations is no longer read (2026-12-15), so nothing holds ({s.get('messages')})")
    sc = s.get('clients', {})
    ok(sc.get('advisor') == ['box1', 'console-agent'], f"synthetic: reviewers plus the console agent may advise ({sc.get('advisor')})")
    ok(s.get('advise', {}).get('box1') == ['ok', 'allowed'] and s['advise'].get('console-agent') == ['ok', 'allowed']
       and s['advise'].get('stranger') == ['refused', 'refused'],
       f"synthetic: advise claim / answer open to the reviewer and the console agent only ({s.get('advise')})")
    ok(sc.get('top_requesters') == ['claude', 'desk'] and 'console-agent' in sc.get('requesters', [])
       and sc.get('exchange') == ['desk'] and sc.get('panel_name') == 'the desk' and sc.get('archive_where') == 'the attic (box 3)',
       f'synthetic: requesters, message desk readers, panel and archive names from config ({sc})')
    ok((s.get('rule_stranger') or '').endswith("(requested by stranger, not one of Sam's chats or the desk)"),
       f"synthetic: approver.requesters_text with placeholders ({s.get('rule_stranger')!r})")
    ok(s.get('ingest', {}).get('github|ci-bot') is True and s['ingest'].get('github|panel') is False
       and s['ingest'].get('seed|ci-bot') is False and s['ingest'].get('claude-code|box') is True,
       f"synthetic: ingest.source_clients opens one reserved source to one client ({s.get('ingest')})")

    # 2. the transmitters module: a generic physical-transmitters hold, no list of modes or protocols
    t = run('transmitters', {'modules': {'transmitters': True}})
    TX = {'Key the transmitter for a ten second test.': 'transmitters', 'Use push-to-talk on the handheld.': 'transmitters',
          'Go on the air at 9.': 'transmitters', 'Set the TX power to 5 W.': 'transmitters',
          'Enable the tx and start the RF beacon.': 'transmitters', 'Key up the base station.': 'transmitters',
          'Do not transmit anything, only decode.': 'transmitters', 'Decode the received signals and log them.': None,
          'Wire up the on-air light in the studio.': None, 'Page the crew when the build is done.': None}
    ok(t.get('tx_on') is True and t.get('tx') == TX,
       f"transmitters on: key the transmitter / push-to-talk / on the air / tx power / beacon held, receive-only work not, a ruled-out transmit too ({t.get('tx')})")
    ok([k for k, _ in t.get('held', [])] == ['firewall-dns', 'transmitters', 'money', 'delete', 'not-asked']
       and ['transmitters', 'anything that keys a physical transmitter'] in t.get('held', [])
       and 'anything that keys a physical transmitter' in t.get('instructions_hub', '')
       and 'binding roles (ops)' in t.get('instructions_hub', ''),
       f"transmitters on: the held list and the connector instructions name it generically, no extra binding role ({t.get('held')})")
    ok(t.get('lock_held', [])[3:] == [['tx:', 'transmitters']], f"transmitters on: only the generic tx: lock kind ({t.get('lock_held')})")
    # the public rule knows generic transmitter words only: every word in its pattern is on this list
    GENERIC = {'transmit', 'key', 'keys', 'up', 'to', 'the', 'mic', 'transmitter', 'keying', 'ptt', 'push', 'talk', 'tx', 'on',
               'enabl', 'test', 'power', 'tune', 'rf', 'station', 'beacon', 'air', 'indicator', 'light', 'sign'}
    pat = ' '.join(t.get('tx_pattern', []))
    words = set(re.findall(r'[a-z]{2,}', re.sub(r'\\[a-zA-Z]', ' ', pat).lower()))
    ok(len(t.get('tx_pattern', [])) == 1 and 'transmit' in words and words <= GENERIC,
       f'transmitters: the default rule has no mode, protocol or jargon words ({sorted(words - GENERIC)})')
    # transmitters.*: a deployment's own lock kinds, wordings, held text and key
    x = run('transmitters-extra', {'modules': {'transmitters': True}, 'transmitters': {
        'held_key': 'pager', 'held_text': 'anything that pages the crew', 'extra_lock_prefixes': ['pager', 'TX:'],
        'extra_patterns': [r'page\s+the\s+crew']}})
    ok(x.get('lock_held', [])[3:] == [['pager:', 'pager'], ['tx:', 'pager']]
       and ['pager', 'anything that pages the crew'] in x.get('held', [])
       and x.get('tx', {}).get('Page the crew when the build is done.') == 'pager'
       and x.get('tx', {}).get('Key the transmitter for a ten second test.') == 'pager',
       f"transmitters.*: extra lock kinds before tx:, extra wordings after the generic ones, own held text and key ({x.get('lock_held')}, {x.get('tx')})")
    # a module's earlier key (hubconf.MODULE_ALIASES) still switches it on; the new key wins when both are set
    sys.path.insert(0, HUB)
    import hubconf
    old = next(k for k, v in hubconf.MODULE_ALIASES.items() if v == 'transmitters')
    a1 = run('transmitters-alias', {'modules': {old: True}})
    a2 = run('transmitters-alias2', {'modules': {old: True, 'transmitters': False}})
    ok(a1.get('tx_on') is True and a2.get('tx_on') is False,
       f"modules: the earlier key switches transmitters on; the new key wins ({a1.get('tx_on')}, {a2.get('tx_on')})")
    # a broken extra pattern stops the hub at import instead of silently dropping the hold
    tmp = tempfile.mkdtemp(prefix='pwh-txbad-')
    cfg = os.path.join(tmp, 'hub-config.json')
    json.dump({'transmitters': {'extra_patterns': ['(unclosed']}}, open(cfg, 'w', encoding='utf-8'))
    env = {k: v for k, v in os.environ.items() if not k.startswith('PWH_')}
    env.update(PWH_CONFIG=cfg, PWH_DB=os.path.join(tmp, 'hub.db'), PWH_DATA_DIR=tmp, PYTHONIOENCODING='utf-8')
    r = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import hub', HUB], env=env,
                       capture_output=True, text=True, timeout=120)
    ok(r.returncode != 0 and 'transmitters.extra_patterns' in (r.stderr + r.stdout),
       f'transmitters.extra_patterns: a broken pattern stops the hub at start ({r.returncode}, {r.stderr.strip()[-160:]!r})')

    # 4b. `serve` fails closed without a config file; PWH_DB alone keeps purged/ next to the database
    tmp = tempfile.mkdtemp(prefix='pwh-serve-')
    env = {k: v for k, v in os.environ.items() if not k.startswith('PWH_')}
    missing = os.path.join(tmp, 'no-such-config.json')
    env.update(PWH_CONFIG=missing, PWH_DB=os.path.join(tmp, 'hub.db'), PYTHONIOENCODING='utf-8')
    r = subprocess.run([sys.executable, os.path.join(HUB, 'hub.py'), 'serve'], env=env, capture_output=True, text=True,
                       encoding='utf-8', timeout=120)
    ok(r.returncode != 0 and 'no config file at' in r.stderr and missing in r.stderr,
       f'serve refuses to start without a config file and names the path ({r.returncode}, {r.stderr.strip()[-160:]!r})')
    r = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import hub; print(hub.PURGED_DIR)', HUB],
                       env=env, capture_output=True, text=True, encoding='utf-8', timeout=120)
    ok(os.path.normcase(r.stdout.strip()) == os.path.normcase(os.path.join(tmp, 'purged')),
       f'PWH_DB without PWH_DATA_DIR: purged/ beside the database ({r.stdout.strip()!r})')

    # 5. a config in <root>/data/ (the public layout), found with no PWH_CONFIG
    import shutil
    root = tempfile.mkdtemp(prefix='pwh-layout-')
    os.makedirs(os.path.join(root, 'hub'))
    os.makedirs(os.path.join(root, 'data'))
    shutil.copy(os.path.join(HUB, 'hubconf.py'), os.path.join(root, 'hub', 'hubconf.py'))
    env = {k: v for k, v in os.environ.items() if not k.startswith('PWH_')}
    code = 'import json, hubconf; print(json.dumps([hubconf.CONFIG_PATH, hubconf.OWNER, hubconf.DATA_DIR]))'
    for conf, want_dir in (({'owner': {'name': 'Pat'}}, os.path.join(root, 'data')),
                           ({'owner': {'name': 'Pat'}, 'hub': {'data_dir': os.path.join(root, 'elsewhere')}}, os.path.join(root, 'elsewhere'))):
        json.dump(conf, open(os.path.join(root, 'data', 'hub-config.json'), 'w', encoding='utf-8'))
        r = subprocess.run([sys.executable, '-c', code], cwd=os.path.join(root, 'hub'), env=env, capture_output=True, text=True)
        got = json.loads(r.stdout or 'null') or ['', '', '']
        ok(os.path.normcase(got[0]) == os.path.normcase(os.path.join(root, 'hub', '..', 'data', 'hub-config.json'))
           or os.path.normcase(os.path.abspath(got[0])) == os.path.normcase(os.path.join(root, 'data', 'hub-config.json')),
           f'<root>/data/hub-config.json is found without PWH_CONFIG ({got[0]})')
        ok(got[1] == 'Pat' and os.path.normcase(os.path.abspath(got[2])) == os.path.normcase(want_dir),
           f'... and its data dir is {want_dir} ({got[1:]})')

    print('\nALL PASS' if not FAILS else f'\n{len(FAILS)} FAIL')
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--child':
        child(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == '--inventory':
        inventory_child()
    else:
        main()
