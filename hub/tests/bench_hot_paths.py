#!/usr/bin/env python3
"""Times the hub's hot paths on a throwaway database: route_text() (the router), claim_job() (a worker's claim) and
summary() (the panel's state call). Used to show a change costs nothing per request.
Run: python3 hub/tests/bench_hot_paths.py [hub_dir] [--json]
hashed embedder (no GPU). Prints the median and p90 of each call in milliseconds."""
import contextlib, io, json, os, random, statistics, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
args = [a for a in sys.argv[1:] if not a.startswith('--')]
HUB = os.path.abspath(args[0]) if args else os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix='pwh-bench-')
os.environ.update(PWH_DB=os.path.join(TMP, 'hub.db'), PWH_WORKER_HOME=TMP, PWH_LEDGER_TOKEN_FILE=os.path.join(TMP, 'none'),
                  PWH_EMBED_URL='')
sys.path.insert(0, HUB)
import hub  # noqa: E402

random.seed(7)
WORDS = ('router thread job worker claim panel token embed vector backup deploy caddy vhost port firewall queue '
         'slot approve gate review test release docs config install upgrade schedule budget model eval console '
         'archive build image mesh relief print shop drop store page nav login session cookie lockout').split()


def sentence(n=14):
    return ' '.join(random.choice(WORDS) for _ in range(n))


with contextlib.redirect_stdout(io.StringIO()):
    hub.sync_skills([os.path.join(HUB, 'skills')])
with hub.db() as c:
    for i in range(40):
        tid = hub.new_thread_row(c, f'Thread {i} ' + sentence(3), sentence(20))
        for _ in range(30):
            hub.add_entry(c, tid, sentence(), 'bench')
    for i in range(300):
        hub.create_job(c, 'cli', 'bench job ' + sentence(), skill='write', worker='hub', route=False)
    c.commit()


def timed(fn, n):
    out = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t) * 1000)
    out.sort()
    return {'median_ms': round(statistics.median(out), 3), 'p90_ms': round(out[int(len(out) * 0.9)], 3), 'n': n}


res = {}
with hub.db() as c:
    texts = [sentence() for _ in range(200)]
    it = iter(texts)
    res['route_text'] = timed(lambda: hub.route_text(c, next(it)), 200)
    res['claim_job'] = timed(lambda: (hub.claim_job(c, 'hub', 'bench'), c.commit()), 250)
    res['summary'] = timed(lambda: json.dumps(hub.summary(c), default=str), 200)
res['hub'] = HUB
res['python'] = sys.version.split()[0]
if '--json' in sys.argv:
    print(json.dumps(res))
else:
    for k in ('route_text', 'claim_job', 'summary'):
        print(f"{k:12s} median {res[k]['median_ms']:8.3f} ms   p90 {res[k]['p90_ms']:8.3f} ms   (n={res[k]['n']})")
