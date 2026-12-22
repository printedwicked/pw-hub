#!/usr/bin/env python3
"""End to end on a throwaway hub with the generic defaults: start `hub.py serve`, make the three clients setup makes,
route a message, dispatch a job to the worker, see it wait at the pre-run gate, approve it with the panel's token,
let worker/mock_worker.py claim and finish it, and read it back as done. Also: tokens are scoped (the connector
token can't approve, the worker token can't dispatch), and with no token nothing is readable.
Needs the hub's packages (mcp, uvicorn). Run: python3 hub/tests/test_public_smoke.py   (exit 1 on any FAIL)"""
import json, os, re, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HUB = os.path.dirname(HERE)
ROOT = os.path.dirname(HUB)
TMP = tempfile.mkdtemp(prefix='pwh-smoke-')
FAILS = []
try:
    import mcp, uvicorn  # noqa: F401
except ImportError:
    print('SKIP: the hub packages (mcp, uvicorn) are not installed here')
    sys.exit(1 if os.environ.get('PWHUB_RELEASE') == '1' else 0)     # an export must really run it


def ok(cond, msg):
    print(('PASS ' if cond else 'FAIL ') + msg)
    if not cond:
        FAILS.append(msg)


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
BASE = f'http://127.0.0.1:{PORT}'
CONF = os.path.join(TMP, 'hub-config.json')
with open(CONF, 'w', encoding='utf-8') as f:
    json.dump({'owner': {'name': 'Sam', 'timezone': 'UTC'}, 'hub': {'public_url': BASE, 'bind': f'127.0.0.1:{PORT}',
               'data_dir': TMP}, 'worker': {'name': 'workstation'}}, f)
ENV = {k: v for k, v in os.environ.items() if not k.startswith('PWH_')}
ENV.update(PWH_CONFIG=CONF, PWH_DB=os.path.join(TMP, 'hub.db'), PWH_DATA_DIR=TMP)


def cli(*args):
    r = subprocess.run([sys.executable, os.path.join(HUB, 'hub.py'), *args], env=ENV, capture_output=True, text=True)
    if r.returncode:
        print(r.stdout, r.stderr)
    return r


def token(name, scopes):
    out = cli('add-client', name, '--scopes', scopes).stdout
    return re.search(r'^token:\s*(\S+)', out, re.M).group(1), out


def api(method, path, tok=None, body=None):
    h = {'Content-Type': 'application/json'}
    if tok:
        h['Authorization'] = 'Bearer ' + tok
    req = urllib.request.Request(BASE + '/api/' + path, method=method, headers=h,
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b'{}')
        except ValueError:
            return e.code, {}


ok(cli('sync-skills', os.path.join(HUB, 'skills'), os.path.join(HUB, 'roles')).returncode == 0, 'sync-skills loads the example skills and roles')
ok(cli('seed', os.path.join(HUB, 'threads-seed.json')).returncode == 0, 'seed loads the starter threads')
for k, v in (('auto_approve', 'off'), ('auto_advisor', 'off')):
    cli('setting', k, v)
mcp_tok, out = token('claude', 'mcp')
ok(f'{BASE}/x/{mcp_tok}/mcp' in out, 'add-client prints the connector URL on the configured public URL')
panel_tok, _ = token('panel', 'read,dispatch,resolve,ingest')
worker_tok, _ = token('workstation', 'worker,ingest')
tf = os.path.join(TMP, 'worker.token')
with open(tf, 'w', encoding='utf-8') as f:
    f.write(worker_tok)

proc = subprocess.Popen([sys.executable, os.path.join(HUB, 'hub.py'), 'serve'], env=ENV, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT)
try:
    for _ in range(80):
        try:
            urllib.request.urlopen(BASE + '/', timeout=1)
            break
        except OSError:
            time.sleep(0.25)
    st, _ = api('GET', 'summary')
    ok(st in (401, 403), f'no token: the summary is refused ({st})')
    st, _ = api('GET', 'summary', mcp_tok)
    ok(st in (401, 403), f'the connector token cannot use the panel API ({st})')
    st, s = api('GET', 'summary', panel_tok)
    ok(st == 200, 'the panel token reads the summary')
    st, r = api('POST', 'route', panel_tok, {'text': 'my home lab server needs a backup schedule for its containers'})
    ok(st == 200 and r.get('decision') in ('match', 'ambiguous', 'new'), f'route answers ({r.get("decision")})')
    st, r = api('POST', 'dispatch', worker_tok, {'goal': 'x'})
    ok(st in (401, 403), f'the worker token cannot dispatch ({st})')
    goal = 'Write scripts/hello.sh that prints hello (Sam asked for a hello-world script).'
    st, r = api('POST', 'dispatch', panel_tok, {'goal': goal, 'skill': 'builder', 'worker': 'workstation'})
    jid = r.get('job_id')
    ok(st == 200 and jid, f'dispatch to the worker makes job {jid}')
    st, j = api('GET', f'jobs/{jid}', panel_tok)
    jj = j.get('tree') or j.get('job') or j
    ok(jj.get('status') == 'needs_human', f'the job waits at the pre-run gate ({jj.get("status")})')
    mock = [sys.executable, os.path.join(ROOT, 'worker', 'mock_worker.py'), '--hub', BASE, '--token-file', tf,
            '--name', 'workstation', '--once']
    r = subprocess.run(mock, capture_output=True, text=True)
    ok('no job ready' in r.stdout, 'the mock worker gets nothing while the job waits for approval')
    st, r = api('POST', f'jobs/{jid}/resolve', mcp_tok, {'decision': 'approve'})
    ok(st in (401, 403), f'the connector token cannot approve ({st})')
    st, r = api('POST', f'jobs/{jid}/resolve', panel_tok, {'decision': 'approve'})
    ok(st == 200, f'the panel token approves it ({st} {r.get("error", "")})')
    r = subprocess.run(mock, capture_output=True, text=True)
    ok(f'job {jid}: done' in r.stdout, f'the mock worker claims and finishes it ({r.stdout.strip() or r.stderr.strip()[:200]})')
    st, j = api('GET', f'jobs/{jid}', panel_tok)
    jj = j.get('tree') or j.get('job') or j
    ok(jj.get('status') == 'done' and 'without running anything' in (jj.get('output') or ''), f'the job is done ({jj.get("status")})')
    st, s = api('GET', 'summary', panel_tok)
    txt = json.dumps(s)
    ok(st == 200 and 'workstation' in txt, 'the summary shows the worker')
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
print(f'{len(FAILS)} failure(s)')
sys.exit(1 if FAILS else 0)
