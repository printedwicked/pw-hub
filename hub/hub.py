#!/usr/bin/env python3
"""
PW Hub: the layer between your Claude chats and the work you want done on your own machines.

One process (`hub.py serve`) serves:
  - the MCP connector at /x/<client token>/mcp (route, threads, dispatch, the infra ledger, ...);
  - the REST API at /api/* for the panel, workers and other clients (bearer tokens, scoped per client);
  - the router: one model call picks a request's role, thread and worker tier, validated against the lists; the
    in-hub hashed scorer answers when it can't run (centroid + closest note), and nothing runs below the model floor;
  - the job tree: jobs, declared effects, the pre-run gate, locks and slots, roles and the role router, questions,
    retries, cancels that stop the session, check records per commit, the reconciler for unfinished jobs;
  - the auto-approver and auto-advisor (off by default; the held list always waits for the owner);
  - the credit ledger (one budget for every API spender, with a fall-back to the worker's subscription when it stops);
  - token records and context rollups per job;
  - settings, events, the old bin, and the CLI (`hub.py --help`).

Scopes: mcp (Claude connector), read, dispatch, resolve (approve / decline / answer: human-driven clients only),
worker, ingest, chats. Tokens are shown once and stored as SHA-256 hashes.

Configuration: hubconf.py (read once at start) and data/hub-config.json; see docs/configuration.md.
Commands: python3 hub.py serve | add-client NAME --scopes S | rotate NAME | clients | seed FILE |
          sync-skills DIR... | setting [KEY VALUE] | demo-seed | retry ID | rereview ID | infra-check ... |
          reconcile --report | settle ID --reason TEXT | redispatch ID... | credit-reading ... | usage --days N
"""
import argparse, contextvars, functools, hashlib, inspect, ipaddress, json, math, os, re, secrets, sqlite3, sys, time, unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hubconf  # noqa: E402  configuration, read once here (hub-config.json / PWH_CONFIG, then PWH_* env)
import infra  # noqa: E402  layer 0: the infra ledger
import chats  # noqa: E402  1.10: the chat registry
import evals  # noqa: E402  1.17: downtime evals (bound to this module below)
import reconcile  # noqa: E402  1.20: the reconciler (unfinished jobs, continuations; bound below)
import tokens  # noqa: E402  1.26: per-job token records, context rollups, the window table

# ---------------------------------------------------------------- configuration (read once, at import)
# Everything owner- or site-specific comes from hubconf: names in prompts, the worker PC's id, URLs, which optional
# modules are on. Request handlers only ever read the module-level constants below, never hubconf itself.
HERE = os.path.dirname(os.path.abspath(__file__))
OWNER = hubconf.OWNER                    # "held for <OWNER>", "<OWNER> asked on <date>"
OWNER_POSS = hubconf.OWNER_POSS
WORKER_PC = hubconf.WORKER_PC            # the worker id of the PC that runs Claude Code jobs
INFRA_HOST = hubconf.INFRA_HOST          # this machine's name in infra ledger keys
TIMEZONE = hubconf.TIMEZONE
MODULES = {m: hubconf.module(m) for m in ('infra_gate', 'inventory', 'exchange', 'fleet', 'home_builds', 'atlas',
                                          'transmitters', 'console', 'ledger', 'chat_sync', 'evals')}
GATE_ON, TX_ON, EXCHANGE_ON = MODULES['infra_gate'], MODULES['transmitters'], MODULES['exchange']
ATLAS_ON, LEDGER_ON, CONSOLE_ON = MODULES['atlas'], MODULES['ledger'], MODULES['console']
CHAT_SYNC_ON, EVALS_ON = MODULES['chat_sync'], MODULES['evals'] and MODULES['console']
GATED_KINDS = [str(k).strip().rstrip(':') for k in (hubconf.get('infra.gated_kinds') or []) if str(k).strip()] if GATE_ON else []
GATE_LABEL = str(hubconf.get('infra.gate_label') or 'cloud firewall and DNS')
GATE_SHORT = str(hubconf.get('infra.gate_short') or GATE_LABEL)      # the advisor's never-list names the gate this way
GH_REPO = str(hubconf.get('github.repo') or '')
GH_BRANCH = str(hubconf.get('github.default_branch') or 'main')
GH_AUTOMERGE = bool(hubconf.get('github.automerge', False))
HOME_NAME = str(hubconf.get('home.name') or '')                      # a home dashboard that reads /home/* ('' = none)
ATLAS_NAME = str(hubconf.get('atlas.name') or 'systems map')
PEOPLE_EXAMPLE = str(hubconf.get('people.example') or '')            # someone else the owner deals with, as an example
HOST_LOCK_EXAMPLE = str(hubconf.get('examples.host_lock') or f'host:{INFRA_HOST}')
BINDING_EXAMPLES = str(hubconf.get('examples.binding_roles') or 'ops')
DEMO = bool(hubconf.get('demo', False))
# defaults of the switchable gates until someone sets them (hubconf settings_defaults: 'off' for a new install)
AUTO_APPROVE_DEFAULT = hubconf.SETTINGS_DEFAULTS['auto_approve']
AUTO_ADVISOR_DEFAULT = hubconf.SETTINGS_DEFAULTS['auto_advisor']
CONSOLE_HANDOFF_DEFAULT = hubconf.SETTINGS_DEFAULTS['console_handoff']
EVAL_ON_DEFAULT = hubconf.SETTINGS_DEFAULTS['eval_on']
# 1.17: the binding roles the connector's instructions name as examples, and the pronouns they use for the owner
OWNER_HIS = str(hubconf.get('owner.pronoun_his') or 'their')
OWNER_HIM = str(hubconf.get('owner.pronoun_him') or 'them')
DISPATCH_WHERE = str(hubconf.get('examples.dispatch_where') or f'{WORKER_PC} (or the hub itself, for hub skills)')
PANEL_NAME = str(hubconf.get('names.panel') or 'the control panel')
ARCHIVE_WHERE = str(hubconf.get('names.archive') or '')     # '' = the panel says its own names.archive


def fill(s):
    """Fill a prompt / rule / description template once, at import: {OWNER}, {OWNER_POSS}, {WORKER_PC} (hubconf) and
    the hub's own {INFRA_HOST}, {HOST_LOCK_EXAMPLE}, {BINDING_EXAMPLES}."""
    return hubconf.owner_text(s).replace('{INFRA_HOST}', INFRA_HOST).replace('{HOST_LOCK_EXAMPLE}', HOST_LOCK_EXAMPLE) \
        .replace('{BINDING_EXAMPLES}', BINDING_EXAMPLES)


def _cap(s):
    return s[:1].upper() + s[1:]


DB_PATH = os.environ['PWH_DB'] if 'PWH_DB' in os.environ else os.path.join(hubconf.DATA_DIR, 'hub.db')
PUBLIC = hubconf.env('PWH_PUBLIC', 'hub.public_url', 'http://127.0.0.1:8789').rstrip('/')
BIND = hubconf.env('PWH_BIND', 'hub.bind', '127.0.0.1:8789')
EMBED_URL = hubconf.env('PWH_EMBED_URL', 'embedder.url', '')
EMBED_MODEL = str(hubconf.get('embedder.model') or 'bge-m3')         # the model an Ollama endpoint (/api/embed) runs
EMBED_OLLAMA = EMBED_URL.rstrip('/').endswith('/api/embed')
SITE_URL = hubconf.env('PWH_SITE_URL', 'panel.url', 'http://127.0.0.1:8790/')
# same-machine callers of /home/*: Host headers (PWH_HOME_HOSTS or hub.home_hosts), and bare-IP Hosts in hub.home_cidrs
HOME_HOSTS = frozenset(h.strip() for h in hubconf.env('PWH_HOME_HOSTS', 'hub.home_hosts', '').split(',')
                       if h.strip())


def _nets(cidrs):
    out = []
    for x in cidrs if isinstance(cidrs, (list, tuple)) else str(cidrs or '').split(','):
        try:
            out.append(ipaddress.ip_network(str(x).strip(), strict=False))
        except ValueError:
            if str(x).strip():
                print(f'[pw-hub] hub.home_cidrs: ignoring {x!r}', file=sys.stderr)
    return tuple(out)


HOME_NETS = _nets(hubconf.get('hub.home_cidrs', []))
VERSION = 'pw-hub 1.44'
MAX_TEXT = 12000
MAX_DEPTH = 3
MAX_CHILDREN = 6
SCOPES = {'mcp', 'read', 'dispatch', 'resolve', 'worker', 'ingest', 'chats'}
WORKERS = {'hub', WORKER_PC, 'console'}   # console: the API console agent on the hub server (1.9)

# Fixed routing thresholds per embedding model. `match` = top score needed to join a thread,
# `margin` = a runner-up this close to the top makes it a judgment call.
THRESHOLDS = {
    'bge-m3': {'match': 0.55, 'margin': 0.03},
    'nomic-embed-text-v1.5': {'match': 0.60, 'margin': 0.035},
    'hash-4096-v1': {'match': 0.12, 'margin': 0.025},
}
DEFAULT_THRESHOLD = {'match': 0.55, 'margin': 0.035}
# the model key vectors from an Ollama endpoint are stored under: 'bge-m3:latest' is still 'bge-m3' (its thresholds)
EMBED_MODEL_KEY = EMBED_MODEL.split(':', 1)[0] if EMBED_MODEL.split(':', 1)[0] in THRESHOLDS else EMBED_MODEL

CLIENT = contextvars.ContextVar('client', default=None)


# The hub's code lives in hub_<part>.py beside this file, one concern each, so a job locks only the file it touches
# (repo:hub/hub_approver.py, ...). They are parts of this module, not modules: each runs here, in this
# order, inside this module's globals, exactly as when it was one file. So every name is still hub.<name> (the
# worker, runner, console agent, tests and `hub.X = ...` in them see one namespace), caches and locks stay single,
# and nothing imports in a circle. Tracebacks and inspect name the part's file and line.
# ruff: noqa: F821  the CLI below uses the parts' names, defined by this loop at run time
for _part in ('store', 'router', 'roles', 'models', 'jobs', 'checks', 'advisor', 'approver', 'credit', 'console', 'summary', 'mcp', 'http'):
    _path = os.path.join(HERE, 'hub_' + _part + '.py')
    with open(_path, encoding='utf-8') as _f:
        exec(compile(_f.read(), _path, 'exec'))   # noqa: S102  our own files, next to this one (installed with it)
del _part, _path, _f


# ---------------------------------------------------------------- CLI


def cmd_client(name, scopes, rotate=False):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_\-]{0,31}', name):
        sys.exit('client names: lowercase letters, digits, - and _, up to 32')
    tok = 'pwh_' + secrets.token_hex(24)
    with db() as c:
        have = c.execute('SELECT scopes FROM clients WHERE name = ?', (name,)).fetchone()
        if rotate:
            if not have:
                sys.exit(f'no client {name}')
            c.execute('UPDATE clients SET token_hash = ? WHERE name = ?', (sha(tok), name))
            scopes = have['scopes']
        else:
            if have:
                sys.exit(f'{name} exists — use rotate')
            bad = set(scopes.split(',')) - SCOPES
            if bad or not scopes:
                sys.exit(f'scopes must be from {sorted(SCOPES)}')
            c.execute('INSERT INTO clients (name, token_hash, scopes, created) VALUES (?,?,?,?)', (name, sha(tok), scopes, now()))
        emit(c, 'hub', 'client.rotated' if rotate else 'client.added', name, {'scopes': scopes})
    print(f'client:   {name}  ({scopes})')
    print(f'token:    {tok}')
    if 'mcp' in scopes.split(','):
        print(f'connector URL: {PUBLIC}/x/{tok}/mcp   <- Settings > Connectors > custom connector')
    print('Shown once. Only a hash is stored.')


def cmd_seed(path):
    data = json.load(open(path, encoding='utf-8'))
    n = 0
    with db() as c:
        for t in data.get('threads', []):
            if c.execute('SELECT 1 FROM threads WHERE area = ?', (t['area'],)).fetchone():
                continue
            tid = new_thread_row(c, t['title'], t.get('summary', ''), area=t['area'])
            add_entry(c, tid, t['title'] + '. ' + t.get('summary', '') + (' Also called: ' + ', '.join(t.get('aliases', [])) if t.get('aliases') else ''),
                      'seed', 'seed:' + t['area'])
            n += 1
        emit(c, 'hub', 'seeded', None, {'threads': n})
    print(f'seeded {n} threads')


# ---------------------------------------------------------------- demo mode
# `hub.py demo-seed [--force]` (and `serve` with "demo": true in the config, on an empty database) fills the hub
# with made-up data for a demo or screenshots: threads with notes, jobs in every state, a worker that was just
# seen, ledger entries and events. Generic topics only; nothing in it is anyone's real data.
DEMO_THREADS = [
    ('Home lab', 'homelab', 'The rack in the closet: a small server, a NAS and the network around them.',
     ['Moved the NAS backups to a weekly schedule; the first run took 41 minutes.',
      'Decided to keep the reverse proxy on the server, not the router.',
      'Fan on the switch is loud again: order a quieter one later, not urgent.',
      'Snapshot retention is 14 days for now.']),
    ('Blog', 'blog', 'A static blog: posts in markdown, built and published on push.',
     ['Draft: "What I learned running my own mail server" (not published).',
      'The RSS feed was missing dates; fixed in the template.',
      'Comments stay off. A contact link instead.']),
    ('Garden sensors', 'garden', 'Soil moisture and temperature sensors in the raised beds, reporting over Wi-Fi.',
     ['Sensor 3 reads 0% after rain: probably the probe cable.',
      'Batteries last about five weeks at one reading every 10 minutes.',
      'Want a weekly chart of moisture per bed.',
      'Calibrated the probes in dry and wet soil.',
      'Idea: water only when two sensors agree.']),
    ('Recipe site', 'recipes', 'A small recipe collection site with search and printable cards.',
     ['Search should ignore plurals ("tomatoes" finds "tomato").',
      'Print stylesheet done: one recipe per page.',
      'Need a unit converter for cups and grams.']),
    ('CLI tool', 'cli', 'A command-line tool that renames photos by the date they were taken.',
     ['Dry-run mode is the default; --apply renames.',
      'Edge case: photos without EXIF fall back to the file date.',
      'Packaging: a single binary per platform.',
      'Tests cover leap days and time zones.']),
    ('Docs', 'docs', 'The documentation site for the CLI tool and the recipe site.',
     ['Getting-started page rewritten in five steps.',
      'Screenshots are out of date after the theme change.',
      'Add a FAQ section from the common questions.']),
    ('Budget sheet', 'budget', 'A monthly budgeting spreadsheet with categories and a yearly summary.',
     ['Added a category for subscriptions.',
      'The yearly tab sums the wrong column for March: fixed.',
      'Want a chart of spending by category.']),
    ('Misc', 'misc', 'Small things that fit no other thread.',
     ['Renewed the domain for another year.',
      'Try a new terminal font.',
      'Clean up old browser bookmarks.']),
]


DEMO_WORKER = 'demo-worker' if WORKER_PC != 'demo-worker' else 'demo-worker-2'   # never the configured worker


def demo_seed(force=False, quiet=False):
    """Fill an empty database with mock data. Refuses (returns None) when it already has threads, unless force."""
    import random
    rnd = random.Random(7)
    with db() as c:
        if not force and c.execute('SELECT COUNT(*) FROM threads').fetchone()[0]:
            if not quiet:
                print('the database already has threads: nothing seeded (use --force to add the demo data anyway)')
            return None
    sk_dir = os.path.join(HERE, 'skills')
    with db() as c:
        have_skills = c.execute('SELECT COUNT(*) FROM skills').fetchone()[0]
    if not have_skills and os.path.isdir(sk_dir):
        sync_skills([sk_dir])
    t0 = now()
    out = {'threads': 0, 'jobs': 0}
    with db() as c:
        def skill_row(name, kind, desc, worker, binding=0, meta=None):
            c.execute('INSERT OR IGNORE INTO skills (name, kind, description, body, worker, binding, updated, meta) '
                      'VALUES (?,?,?,?,?,?,?,?)', (name, kind, desc, desc, worker, binding, t0, json.dumps(meta or {})))
        skill_row('orchestrate', 'skill', 'Plans a goal into sub-jobs across the skill roster.', 'hub')
        skill_row('write', 'skill', 'Writes or edits text: notes, summaries, drafts.', 'hub')
        skill_row('claude-code', 'skill', 'Runs Claude Code on the worker PC in a fresh worktree.', WORKER_PC)
        skill_row('docs-writer', 'role', 'Writes and updates documentation pages.', WORKER_PC,
                  meta={'locks': ['repo:docs'], 'areas': ['docs']})
        skill_row('web-builder', 'role', 'Builds and fixes the web sites (blog, recipe site).', WORKER_PC,
                  meta={'locks': ['repo:sites'], 'areas': ['blog', 'recipes']})
        skill_row('verifier', 'role', 'Checks finished work against the request. Read-only.', WORKER_PC,
                  meta={'locks': [], 'checker': True})
        tids = {}
        for i, (title, area, summ, notes) in enumerate(DEMO_THREADS):
            tid = new_thread_row(c, title, summ, area=area)
            tids[area] = tid
            for j, n in enumerate(notes):
                add_entry(c, tid, n, 'chat' if j % 2 == 0 else 'job', f'demo:{area}:{j}')
            age = (len(DEMO_THREADS) - i) * 9000 + rnd.randint(0, 3000)
            c.execute('UPDATE threads SET created = ?, updated = ?, last_seen = ? WHERE id = ?',
                      (t0 - age - 5 * 86400, t0 - age, t0 - age, tid))
            emit(c, 'demo', 'thread.opened', tid, {'title': title, 'source': 'demo'})
            out['threads'] += 1

        def job(skill, goal, status, area=None, worker=None, ago=3600, **cols):
            w = worker or c.execute('SELECT worker FROM skills WHERE name = ?', (skill,)).fetchone()['worker']
            w = DEMO_WORKER if w == WORKER_PC else w      # mock jobs never reach a real worker, even once approved
            t = t0 - ago
            cur = c.execute('INSERT INTO jobs (skill, goal, thread_id, worker, status, requested_by, created, updated, locks, '
                            'priority, attempts) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                            (skill, goal, tids.get(area), w, status, cols.pop('requested_by', 'claude'), t, t,
                             json.dumps(cols.pop('locks', [])), 0, cols.pop('attempts', 0)))
            jid = cur.lastrowid
            c.execute('UPDATE jobs SET root_id = COALESCE(?, ?) WHERE id = ?', (cols.pop('root', None), jid, jid))
            for k, v in cols.items():
                c.execute(f'UPDATE jobs SET {k} = ? WHERE id = ?', (v, jid))
            emit(c, 'demo', 'job.created', jid, {'skill': skill, 'worker': w, 'status': status})
            out['jobs'] += 1
            return jid

        job('docs-writer', 'Rewrite the getting-started page in five short steps.', 'queued', 'docs', locks=['repo:docs'], ago=600)
        job('write', 'Summarise this week in the garden sensor thread.', 'queued', 'garden', ago=300)
        # every seeded worker job belongs to DEMO_WORKER, not WORKER_PC, and the running ones hold no repo: locks: a
        # real (or mock) worker's slots stay free, its own approved jobs (a generic job locks repo:*) are never
        # blocked or overtaken by them, and the stale-claim sweep never hands them to WORKER_PC
        r1 = job('web-builder', 'Make recipe search ignore plurals ("tomatoes" finds "tomato").', 'running', 'recipes',
                 worker=DEMO_WORKER, locks=['host:demo-recipes'], ago=1500, attempts=1, claimed_by=DEMO_WORKER,
                 claimed_at=t0 - 1400, heartbeat_at=t0 - 40, last_activity=t0 - 25, step='running the test suite', proc_alive=1)
        job('claude-code', 'Add a --dry-run summary line to the photo renamer.', 'running', 'cli', worker=DEMO_WORKER,
            locks=['host:demo-cli'], ago=900, attempts=1, claimed_by=DEMO_WORKER, claimed_at=t0 - 800, heartbeat_at=t0 - 30,
            last_activity=t0 - 90, step='editing src/rename.py', proc_alive=1)
        p = job('orchestrate', 'Publish the "own mail server" blog post with fresh screenshots.', 'waiting', 'blog',
                worker='hub', ago=7200, step='waiting on 2 sub-jobs')
        job('write', 'Proof-read the draft post.', 'done', 'blog', worker='hub', ago=7000, parent_id=p, root=p, depth=1,
            output='Fixed 6 typos and one broken link. The intro is long; consider cutting the first paragraph.')
        job('web-builder', 'Retake the three screenshots in the post with the new theme.', 'queued', 'blog',
            locks=['repo:sites'], ago=6900, parent_id=p, root=p, depth=1)
        q = ('NEEDS_HUMAN: Which chart should the weekly report use?\nOPTIONS:\nA) one line per bed\n'
             'B) a bar per bed, averaged over the week\nRECOMMENDED: A')
        job('claude-code', 'Add a weekly moisture chart per raised bed.', 'needs_human', 'garden', locks=['repo:garden'],
            ago=5400, attempts=1, human_reason='Which chart should the weekly report use?', question=q,
            options=json.dumps(['A: one line per bed', 'B: a bar per bed, averaged over the week']),
            recommended='A: one line per bed', output=q, advice_state='escalated')
        job('claude-code', 'Delete the old photo backups on the NAS older than a year.', 'needs_human', 'homelab',
            locks=['host:nas'], ago=4000, human_reason=PC_GATE, approve_state='skipped',
            approve_note=f"held for {OWNER}: {HELD['delete']} ('Delete the old photo backups')")
        job('write', 'Draft a FAQ from the common questions in the docs thread.', 'done', 'docs', worker='hub', ago=86400,
            output='FAQ draft with 8 questions, grouped into install, usage and troubleshooting.')
        job('claude-code', 'Fix the yearly tab summing the wrong column for March.', 'done', 'budget', locks=['repo:budget'],
            ago=2 * 86400, attempts=1, output='Fixed the SUM range on the yearly tab and added a check row. PR opened.')
        job('claude-code', 'Package the CLI as one binary per platform.', 'failed', 'cli', locks=['repo:cli'], ago=3 * 86400,
            attempts=2, error='timed out: no activity for 30 minutes', prev_error='build cache full')
        a = job('docs-writer', 'Update the outdated screenshots on the docs site.', 'queued', 'docs', locks=['repo:docs'],
                ago=1200, approve_state='approved', approve_note='Docs-only change tied to the thread\'s request; no held item.',
                human_answer=f'{APPROVER_PREFIX} Docs-only change tied to the thread\'s request; no held item.')
        emit(c, WORKER_PC, 'job.auto_approved', a, {'goal': 'Update the outdated screenshots on the docs site.',
                                                    'reason': 'Docs-only change tied to the thread\'s request; no held item.',
                                                    'skill': 'docs-writer', 'requested_by': 'claude', 'locks': ['repo:docs'],
                                                    'by': 'auto-approver', 'thread_id': tids['docs'],
                                                    'off': secrets.token_urlsafe(18)})
        job('write', 'Tidy the misc thread into a to-do list.', 'cancelled', 'misc', worker='hub', ago=4 * 86400)

        c.execute('INSERT OR REPLACE INTO workers (name, seen, claude_ready, job_id, info) VALUES (?,?,?,?,?)',
                  (DEMO_WORKER, t0 - 20, 1, r1, json.dumps({'slots': {'total': 3, 'limit': 3, 'limited_until': None},
                                                              'cc_version': '2.3.1'})))
        for k in range(30):
            c.execute('INSERT INTO beats (at, worker, job_id, activity) VALUES (?,?,?,?)',
                      (t0 - 1200 + k * 40, DEMO_WORKER, r1, t0 - 1210 + k * 40))
        h = INFRA_HOST
        for key, kind, name, purpose in ((f'port:{h}:tcp/8789', 'port', 'tcp/8789', 'the hub (localhost)'),
                                         (f'service:{h}:pw-hub', 'service', 'pw-hub', 'the hub server'),
                                         (f'port:{h}:tcp/443', 'port', 'tcp/443', 'the reverse proxy'),
                                         (f'container:{h}:garden-db', 'container', 'garden-db', 'sensor readings database')):
            c.execute('INSERT OR IGNORE INTO infra_resources (key, kind, host, name, purpose, owner, status, spec, created, updated) '
                      "VALUES (?,?,?,?,?,?,'live','{}',?,?)", (key, kind, h, name, purpose, 'demo', t0 - 86400, t0 - 86400))
            c.execute('INSERT INTO infra_changes (at, actor, session, key, action, summary, thread_id) VALUES (?,?,?,?,?,?,?)',
                      (t0 - 86400, 'demo', 'demo setup', key, 'add', purpose, tids.get('homelab')))
        for kind, ref, body in (('route', None, {'decision': 'match', 'model': 'hash-4096-v1'}),
                                ('note.site.request', None, {'text': 'Show the garden chart on the dashboard.'}),
                                ('skills.synced', None, {'count': 6})):
            emit(c, 'demo', kind, ref, body)
        emit(c, 'demo', 'demo.seeded', None, out)
    if not quiet:
        print(json.dumps(out))
    return out


infra.bind(sys.modules[__name__])
chats.bind(sys.modules[__name__])


def main():
    ap = argparse.ArgumentParser(description='PW Hub')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('serve')
    a = sub.add_parser('add-client'); a.add_argument('name'); a.add_argument('--scopes', required=True)
    r = sub.add_parser('rotate'); r.add_argument('name')
    sub.add_parser('clients')
    s = sub.add_parser('seed'); s.add_argument('file')
    k = sub.add_parser('sync-skills'); k.add_argument('dirs', nargs='+')
    b = sub.add_parser('infra-bootstrap'); b.add_argument('seed', nargs='?')
    # the same ledger for Claude Code sessions that reach the hub server over ssh instead of the connector
    ic = sub.add_parser('infra-check'); ic.add_argument('keys', nargs='*'); ic.add_argument('--query', default='')
    ic.add_argument('--session', default='')
    il = sub.add_parser('infra-claim'); il.add_argument('key'); il.add_argument('--purpose', required=True)
    il.add_argument('--session', required=True); il.add_argument('--minutes', type=int, default=60)
    ir = sub.add_parser('infra-record'); ir.add_argument('key'); ir.add_argument('action', choices=infra.ACTIONS)
    ir.add_argument('--summary', required=True); ir.add_argument('--session', required=True)
    ir.add_argument('--purpose', default=''); ir.add_argument('--spec', default='')
    ix = sub.add_parser('infra-release'); ix.add_argument('key'); ix.add_argument('--session', required=True)
    sub.add_parser('infra-map')
    sg = sub.add_parser('set-tag', help="change a thread's [Tag] (1.10): the old one stays as an alias, its chats are retagged")
    sg.add_argument('thread_id', type=int); sg.add_argument('tag')
    al = sub.add_parser('alias', help='add (or --remove) a [Tag] alias that files chats into a thread; titles unchanged')
    al.add_argument('thread_id', type=int); al.add_argument('alias', nargs='?'); al.add_argument('--remove', action='store_true')
    tn = sub.add_parser('thread-new', help='open a thread with a chosen [Tag]; --old puts it straight in the old bin')
    tn.add_argument('title'); tn.add_argument('--tag', required=True); tn.add_argument('--summary', default='')
    tn.add_argument('--alias', action='append', default=[]); tn.add_argument('--old', action='store_true')
    ts = sub.add_parser('thread-set', help="retitle a thread or change its status (open / closed / old)")
    ts.add_argument('thread_id', type=int); ts.add_argument('--title', default='')
    ts.add_argument('--status', choices=('open', 'closed', 'old'))
    fc = sub.add_parser('file-chat', help='file one chat into a thread (sticks); its title and an old thread stay as they are')
    fc.add_argument('uuid'); fc.add_argument('thread_id', type=int)
    sub.add_parser('refile', help='re-file registry chats by their [Tag], as the next sync would (no router, no renames)')
    rt = sub.add_parser('retry', help=f"a failed job back in the queue as the same job, attempts reset, {OWNER_POSS} approval kept "
                                      "(an auto-approval goes back to the reviewer; refused for a gated job whose gate was "
                                      "never cleared; jobs with no gate need none)")
    rt.add_argument('job_id', type=int)
    rd = sub.add_parser('redispatch', help='1.28: failed top-level jobs dispatched again as new jobs that supersede them '
                                           "(goal under --prefix, effects and locks kept, today's routing, the pre-run gate)")
    rd.add_argument('job_ids', type=int, nargs='+'); rd.add_argument('--prefix', default=REDISPATCH_PREFIX)
    rr = sub.add_parser('rereview', help='a job waiting at the pre-run gate back through the auto-approver under '
                                         "today's rules (same job; the held list and the cap apply). --all-skipped: "
                                         'every job the approver skipped by a rule that no longer holds')
    rr.add_argument('job_id', type=int, nargs='?'); rr.add_argument('--all-skipped', action='store_true')
    st = sub.add_parser('setting', help='show or change a hub setting: auto_advisor on|off, auto_approve on|off, auto_approve_cap 40, '
                                        'console_handoff on|off, console_daily_usd 10, role_router on|off, '
                                        'checker_reserve 1, eval_on on|off, eval_daily_usd 2, eval_min_left_usd 8, '
                                        'eval_after 17:00, reconcile off|report|continue, reconcile_idle_min 30, '
                                        'reconcile_stale_min 60, reconcile_max_cont 2, reconcile_backoff_min 30, '
                                        'credit_first on|off, credit_reserve_usd 3, '
                                        'credit_models claude-opus-5-5,claude-fable-5-1, '
                                        'credit_monthly_usd 200 (a Console reading: credit-reading), 1.25: router_llm on|off, '
                                        'router_model claude-fable-5-1, decider_model claude-fable-5-1, model_floor claude-opus-5-5, '
                                        'model_floor_effort medium (a model or effort below the floor is refused), '
                                        'context_compact_pct 40, context_critical_pct 80, '
                                        '1.37: token_fuse_soft 2000000, token_fuse_hard 5000000, autocompact_tokens 120000, '
                                        '1.30: router_subscription on|off (the router on the worker PC\'s subscription), '
                                        '1.40: selfhosted_auto_roles analyze,write (none: off), selfhosted_tag, '
                                        'selfhosted_num_ctx 131072, selfhosted_wall_s 5400, selfhosted_max_steps 400, '
                                        '1.43: selfhosted_parked on|off (on: no hub job on the local model, read-only)')
    st.add_argument('key', nargs='?'); st.add_argument('value', nargs='?')
    rc = sub.add_parser('reconcile', help='1.20: unfinished jobs. --report lists what the reconciler finds and changes '
                                          'nothing; --sweep runs one sweep now under the reconcile setting')
    rc.add_argument('--report', action='store_true'); rc.add_argument('--sweep', action='store_true')
    rc.add_argument('--days', type=float, default=reconcile.WINDOW_DAYS); rc.add_argument('--json', action='store_true')
    sb = sub.add_parser('supersedes-backfill', help='1.20: write the successor links (jobs.supersedes) that are '
                                                    'missing: every continuation\'s own, then supersedes-seed.json\'s '
                                                    '(by job id AND goal fingerprint). Idempotent; install.sh runs it')
    sb.add_argument('--dry-run', action='store_true'); sb.add_argument('--seed', default=None)
    sl = sub.add_parser('settle', help='1.20: mark a job settled (or --superseded-by N) with a reason; the reconciler '
                                       'never flags or continues it again unless new evidence appears. --clear undoes')
    sl.add_argument('job_id', type=int); sl.add_argument('--reason', default='')
    sl.add_argument('--superseded-by', type=int, default=None); sl.add_argument('--clear', action='store_true')
    sl.add_argument('--confirm', action='store_true', help="record an agent's settlement as a person's, unchanged")
    cr = sub.add_parser('credit-reading', help='1.22: post a Claude Console credit reading (replaces the one on file; the '
                                               'ledger counts API spend from --at). No --balance: show the credit ledger')
    cr.add_argument('--balance'); cr.add_argument('--expires', default=''); cr.add_argument('--next-grant', default='')
    cr.add_argument('--at', default='', help='when it was read (ISO 8601; no zone = owner.timezone); default now')
    cr.add_argument('--monthly', default=''); cr.add_argument('--reserve', default='')
    cr.add_argument('--tier-limit', default='', help="1.43: the tier's monthly spend limit (e.g. 500), kept apart from the "
                                                     'prepaid --balance (which may be negative: --balance=-1.00)')
    cr.add_argument('--tier-used', default='', help="1.43: what the Console shows used this month at --at (e.g. 150.00)")
    mc = sub.add_parser('model-check', help='1.25: the one-time router model check: start (arms it and scores the free '
                                            'baselines), run (works it now, inside the eval gates; one paid arm per evening), '
                                            'report (the table), stop')
    mc.add_argument('action', choices=('start', 'run', 'report', 'stop'))
    mc.add_argument('--arm', action='append', choices=evals.MC_ARMS, help='start: only these paid arms (default both)')
    mc.add_argument('--max', type=int, default=200, help='run: at most this many paid items now')
    mc.add_argument('--both', action='store_true', help='run: go on to the next arm the same evening')
    mc.add_argument('--json', action='store_true')
    us = sub.add_parser('usage', help='1.25: per day: Claude Code job-hours, rate-limit hits, jobs, tier hours, router / '
                                      'eval / console spend (read only)')
    us.add_argument('--days', type=int, default=14); us.add_argument('--json', action='store_true')
    dm = sub.add_parser('demo-seed', help='fill an EMPTY database with made-up threads, jobs, a worker and ledger entries '
                                          'for a demo or screenshots (--force: add them to one that has threads)')
    dm.add_argument('--force', action='store_true')
    args = ap.parse_args()
    if args.cmd == 'demo-seed':
        sys.exit(0 if demo_seed(force=args.force) is not None else 1)
    if args.cmd == 'serve':
        # fail closed: no config file means every default (the bind, the URLs, the switches) is a guess
        if not hubconf.CONFIG_FOUND and not DEMO and os.environ.get('PWH_ALLOW_NO_CONFIG') != '1':
            sys.exit(f'pw-hub: no config file at {hubconf.CONFIG_PATH} (set PWH_CONFIG, or create it from the example; '
                     'PWH_ALLOW_NO_CONFIG=1 starts on the built-in defaults)')
        import uvicorn
        host, port = BIND.rsplit(':', 1)
        if DEMO:
            demo_seed(force=False, quiet=True)     # demo mode: an empty database gets the mock data
        uvicorn.run(build_app(), host=host, port=int(port), proxy_headers=True, log_level='info', access_log=False)
    elif args.cmd == 'add-client':
        cmd_client(args.name, args.scopes)
    elif args.cmd == 'rotate':
        cmd_client(args.name, None, rotate=True)
    elif args.cmd == 'clients':
        with db() as c:
            for r in c.execute('SELECT name, scopes, created FROM clients ORDER BY name'):
                print(r['name'], r['scopes'], iso(r['created']))
    elif args.cmd == 'seed':
        cmd_seed(args.file)
    elif args.cmd == 'setting':
        try:
            with db() as c:
                if args.key and args.value:
                    set_setting(c, 'cli', args.key, args.value)
                print(json.dumps({'advisor': advisor_status(c), 'approver': approver_status(c), 'console': console_status(c),
                                  'roles': roles_status(c), 'evals': evals.status(c), 'models': models_status(c),
                                  'reconcile': reconcile.settings(c), 'credit': credit_summary(c),
                                  'context': ctx_status(c)}, indent=1))
        except Refused as e:
            sys.exit(f'refused: {e}')
    elif args.cmd == 'model-check':
        with db() as c:
            if args.action == 'start':
                out = evals.model_check_start(c, 'cli', args.arm)
            elif args.action == 'stop':
                out = evals.model_check_stop(c, 'cli')
            elif args.action == 'run':
                out = evals.model_check_tick(c, max_items=args.max, both=args.both) or {'why': 'no model check is running '
                                                                                               '(hub.py model-check start)'}
            if args.action == 'report' or not args.json:
                rep_ = evals.model_check_report(c)
            if args.json:
                print(json.dumps(rep_ if args.action == 'report' else out, indent=1))
            else:
                if args.action != 'report':
                    print(json.dumps(out, indent=1))
                print(evals.model_check_table(rep_))
    elif args.cmd == 'usage':
        with db() as c:
            rows = usage_by_day(c, args.days)
        print(json.dumps(rows, indent=1) if args.json else usage_table(rows))
    elif args.cmd == 'credit-reading':
        try:
            with db() as c:
                if args.balance is None:
                    out = credit_summary(c)
                else:
                    out = credit_reading(c, 'cli', args.balance, args.expires or None, args.next_grant or None,
                                         args.at or None, args.monthly or None, args.reserve or None,
                                         tier_limit=args.tier_limit or None, tier_used=args.tier_used or None)
                print(json.dumps(out, indent=1))
        except Refused as e:
            sys.exit(f'refused: {e}')
    elif args.cmd == 'reconcile':
        if args.report == args.sweep:
            sys.exit('reconcile: --report (read only) or --sweep (acts under the reconcile setting)')
        with db() as c:
            out = reconcile.sweep(c, mode=None if args.sweep else 'continue', act=args.sweep, days=args.days)
        if args.report:
            out['note'] = 'report only: nothing was flagged, noted or queued (plan = what continue mode would do)'
        print(json.dumps(out, indent=1) if args.json else reconcile.report_text(out))
    elif args.cmd == 'supersedes-backfill':
        with db() as c:
            res = reconcile.backfill_supersedes(c, reconcile.load_seed(args.seed), actor='install', dry=args.dry_run)
        for x in res:
            if x['result'] != 'present':
                print(f"supersedes: job #{x['successor']} -> #{x['job']}: {x['result']} ({x['why']})")
        n = sum(1 for x in res if x['result'] in ('inserted', 'would insert'))
        print(f"supersedes-backfill: {n} link(s) {'would be ' if args.dry_run else ''}inserted, "
              f"{sum(1 for x in res if x['result'] == 'present')} already present, "
              f"{sum(1 for x in res if x['result'].startswith('skipped'))} skipped")
    elif args.cmd == 'settle':
        try:
            with db() as c:
                print(json.dumps(reconcile.settle(c, 'cli', args.job_id, args.reason, superseded_by=args.superseded_by,
                                                  clear=args.clear, confirm=args.confirm), indent=1))
        except Refused as e:
            sys.exit(f'settle: {e}')
    elif args.cmd == 'retry':
        try:
            with db() as c:
                print(json.dumps(retry_job(c, 'cli', args.job_id), indent=1))
        except Refused as e:
            sys.exit(f'refused: {e}')
    elif args.cmd == 'redispatch':
        for jid in args.job_ids:          # one transaction each: a refused one leaves the others done
            try:
                with db() as c:
                    print(json.dumps(redispatch_job(c, 'cli', jid, args.prefix)))
            except Refused as e:
                print(json.dumps({'id': jid, 'refused': str(e)}))
    elif args.cmd == 'rereview':
        if (args.job_id is None) == (not args.all_skipped):
            sys.exit('rereview: give a job id or --all-skipped')
        try:
            with db() as c:
                out = rereview_skipped(c, 'cli') if args.all_skipped else rereview_job(c, 'cli', args.job_id)
                print(json.dumps(out, indent=1))
        except Refused as e:
            sys.exit(f'refused: {e}')
    elif args.cmd == 'set-tag':
        try:
            with db() as c:
                if not c.execute("SELECT 1 FROM threads WHERE id = ? AND status != 'merged'", (args.thread_id,)).fetchone():
                    raise Refused('no such thread')
                chats.set_tag(c, 'cli', args.thread_id, args.tag)
                print(json.dumps({'thread_id': args.thread_id, 'tag': chats.thread_tag(c, args.thread_id)}))
        except Refused as e:
            sys.exit(f'refused: {e}')
    elif args.cmd in ('alias', 'thread-new', 'thread-set', 'file-chat', 'refile'):
        try:
            with db() as c:
                def ensure_thread(tid):
                    if not c.execute("SELECT 1 FROM threads WHERE id = ? AND status != 'merged'", (tid,)).fetchone():
                        raise Refused('no such thread')
                if args.cmd == 'alias':
                    ensure_thread(args.thread_id)
                    if args.alias:
                        (chats.drop_alias if args.remove else chats.add_alias)(c, 'cli', args.thread_id, args.alias)
                    out = {'thread_id': args.thread_id, 'tag': chats.thread_tag(c, args.thread_id),
                           'aliases': chats.aliases(c, args.thread_id)}
                elif args.cmd == 'thread-new':
                    tag = chats.valid_tag(args.tag)
                    if chats.tag_owner(c, tag) or chats._taken(c, tag):
                        raise Refused(f'tag [{tag}] belongs to another thread')
                    tid = new_thread_row(c, clean(args.title, 'title', 160), clean(args.summary, 'summary', 4000) if args.summary else '')
                    c.execute('UPDATE threads SET tag = ? WHERE id = ?', (tag, tid))
                    c.execute('DELETE FROM thread_tags WHERE thread_id = ?', (tid,))   # no seed aliases: only --alias
                    for a in args.alias:
                        chats.add_alias(c, 'cli', tid, a)
                    if args.old:
                        c.execute("UPDATE threads SET status = 'old', old_since = ? WHERE id = ?", (now(), tid))
                    emit(c, 'cli', 'thread.opened', tid, {'title': args.title, 'old': args.old})
                    out = {'thread_id': tid, 'tag': tag, 'aliases': chats.aliases(c, tid)}
                elif args.cmd == 'thread-set':
                    ensure_thread(args.thread_id)
                    if args.title:
                        c.execute('UPDATE threads SET title = ? WHERE id = ?', (clean(args.title, 'title', 160), args.thread_id))
                    if args.status == 'old':           # already binned: keep its old_since (retention clock)
                        c.execute("UPDATE threads SET status = 'old', old_since = COALESCE(old_since, ?) WHERE id = ?",
                                  (now(), args.thread_id))
                    elif args.status == 'open':
                        touch(c, args.thread_id)
                        c.execute("UPDATE threads SET status = 'open', old_since = NULL WHERE id = ?", (args.thread_id,))
                    elif args.status:
                        c.execute("UPDATE threads SET status = 'closed', old_since = NULL WHERE id = ?", (args.thread_id,))
                    c.execute('UPDATE threads SET updated = ? WHERE id = ?', (now(), args.thread_id))
                    emit(c, 'cli', 'thread.updated', args.thread_id, {})
                    r = c.execute('SELECT id, title, tag, status FROM threads WHERE id = ?', (args.thread_id,)).fetchone()
                    out = dict(r)
                elif args.cmd == 'file-chat':
                    out = chats.file_chat(c, 'cli', args.uuid, args.thread_id)
                else:
                    out = chats.refile(c, 'cli')
                print(json.dumps(out, indent=1))
        except Refused as e:
            sys.exit(f'refused: {e}')
    elif args.cmd == 'sync-skills':
        print(f'synced {sync_skills(args.dirs)} skills')
    elif args.cmd == 'infra-bootstrap':
        with db() as c:
            print(infra.bootstrap(c, args.seed))
    elif args.cmd.startswith('infra-'):
        try:
            with db() as c:
                infra.import_inventory(c)
                if args.cmd == 'infra-check':
                    out = {'checks': [infra.check_key(c, k, args.session) for k in args.keys]}
                    if args.query:
                        out['search'] = infra.search(c, args.query)
                elif args.cmd == 'infra-claim':
                    out = infra.claim(c, 'cli', args.key, args.purpose, args.session, None, args.minutes)
                elif args.cmd == 'infra-record':
                    out = infra.record(c, 'cli', args.key, args.action, args.summary, args.session, args.purpose,
                                       json.loads(args.spec) if args.spec else None)
                elif args.cmd == 'infra-release':
                    out = {'released': infra.release(c, 'cli', args.key, args.session)}
                else:
                    out = infra.overview(c)
            print(json.dumps(out, indent=1))
        except Refused as e:
            sys.exit(f'refused: {e}')


evals.H = sys.modules[__name__]     # 1.17: evals.py reads settings, the spend ledger and the clock from here
reconcile.H = sys.modules[__name__]  # 1.20: the reconciler reads jobs and settings and creates continuations through here

if __name__ == '__main__':
    main()
