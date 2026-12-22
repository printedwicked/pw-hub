#!/usr/bin/env python3
"""
A mock worker for demos and tests: it speaks the real worker API (heartbeat, claim, finish) but never runs anything.
Every job it claims is finished with a short report that only quotes the job's id and the first words of its goal;
nothing in a goal is executed, opened or fetched.

  python3 worker/mock_worker.py --hub http://127.0.0.1:8789 --token-file data/secrets/worker.token [--once]
  python3 worker/mock_worker.py ... --loop 10        claim every 10 s until Ctrl-C

The token is a hub client with scope `worker` whose name is the hub's worker.name (pwhub.py setup makes it).
Jobs still pass the hub's pre-run gate first: approve them in the panel, then the mock worker picks them up.
"""
import argparse, json, sys, time, urllib.error, urllib.request


def call(hub, token, path, body):
    req = urllib.request.Request(hub.rstrip('/') + '/api/' + path, data=json.dumps(body).encode(), method='POST',
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        raise SystemExit(f'hub said HTTP {e.code} on {path}: {e.read()[:300].decode("utf-8", "replace")}')


def one_pass(hub, token, name, slots):
    call(hub, token, 'worker/heartbeat', {'job_id': None, 'claude_ready': None, 'slots': {'total': slots, 'limit': slots},
                                          'cc_version': 'mock'})
    got = call(hub, token, 'worker/claim', {'worker': name, 'slots': slots}).get('claim')
    if not got:
        return None
    job = got['job']
    jid = job['id']
    call(hub, token, 'worker/heartbeat', {'job_id': jid, 'step': 'mock: pretending to work', 'alive': True,
                                          'last_activity': time.time()})
    head = ' '.join(str(job.get('goal', '')).split()[:12])
    out = f'Mock worker finished job {jid} without running anything. Goal began: "{head}".'
    call(hub, token, f'worker/finish/{jid}', {'ok': True, 'output': out, 'alive': False})
    print(f'job {jid}: done (mock)')
    return jid


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--hub', default='http://127.0.0.1:8789')
    ap.add_argument('--token-file', required=True)
    ap.add_argument('--name', default=None, help="the hub's worker.name (default: read from the hub's error, or 'workstation')")
    ap.add_argument('--slots', type=int, default=1)
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--once', action='store_true', help='one heartbeat and at most one job, then exit (default)')
    g.add_argument('--loop', type=float, metavar='SECONDS', help='keep claiming every SECONDS')
    a = ap.parse_args()
    token = open(a.token_file, encoding='utf-8').read().strip()
    name = a.name or 'workstation'
    if a.loop:
        try:
            while True:
                one_pass(a.hub, token, name, a.slots)
                time.sleep(max(1.0, a.loop))
        except KeyboardInterrupt:
            return
    jid = one_pass(a.hub, token, name, a.slots)
    if jid is None:
        print('no job ready (is one approved and queued for this worker?)')


if __name__ == '__main__':
    sys.exit(main())
