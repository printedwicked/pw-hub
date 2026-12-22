# PW Hub: the console agent's constants, the credit ledger, the console's daily cap and the limits card.
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- console agent (1.9)
# (worker `console`): console_agent.py on the hub server claims it here, opens a conversation in the owner's Claude
# console (that conversation is the job's working log; they can watch it and type into it), answers text work
# itself and dispatches machine work as sub-jobs under the job. Sub-jobs go through create_job like any
# other: the worker PC ones wait for the owner's approval, binding ones too, and the agent can never approve
# anything. A sub-job's clarifying question goes through the same advisor gates (advise_claim/advise_answer).
# The agent's API spend is reported per call; once the day's spend reaches console_daily_usd it gets no new
# claims, new thread jobs route the old way, and jobs it never started go back to their own routing.
CONSOLE_SKILL = 'console-agent'
CONSOLE_CLIENTS = set(filter(None, os.environ.get('PWH_CONSOLE_CLIENTS', 'console-agent').split(',')))
# the clients whose advisor runs may claim and answer a stopped job's question: the reviewer workers and, with the
# console module on, the console agent (it answers its own sub-jobs' questions). No reviewer and no console = nobody,
# and every question goes to the owner after ADVISOR_TIMEOUT_S.
ADVISOR_CLIENTS = frozenset(APPROVER_REVIEWERS | (CONSOLE_CLIENTS if CONSOLE_ON else set()))
CONSOLE_DEFAULT_USD = 10.0
CONSOLE_SEEN_S = 10 * 60          # no beat from the console worker in this long: thread jobs route the old way
CONSOLE_UNROUTE_S = 15 * 60       # a handed-off job nobody claimed in this long goes back to its own routing
CONSOLE_ADVISE_GRACE_S = 5 * 60   # a console sub-job's question the worker PC's advisor may take after this
CONSOLE_MAX_CHILDREN = 12         # sub-jobs per console job, over all its rounds
CONSOLE_NO_CHILD = {CONSOLE_SKILL, 'orchestrate', 'infra-gate'}
CONSOLE_CALL_MAX_USD = 25.0       # one model call reported above this is refused as a typo


def day_start(t=None):
    """Midnight in the owner's time zone (owner.timezone; the panel's console spend uses the same day). Falls back
    to the server's local midnight when the zone can't be loaded (no tz database)."""
    if _TZ is None:
        lt = time.localtime(t or now())
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    d = datetime.fromtimestamp(t or now(), _TZ)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _load_tz(name):
    if name.upper() in ('UTC', 'ETC/UTC', 'Z'):
        return timezone.utc
    try:
        import zoneinfo
        return zoneinfo.ZoneInfo(name)
    except Exception:                          # noqa: BLE001 - no tzdata (Windows) or a bad name: local time
        return None


_TZ = _load_tz(TIMEZONE)


# at $0 every call fails). Use it fully before it lapses, never go past it. The hub keeps ONE ledger for the three
# spenders of that credit: the console agent and downtime evals (console.spend, evals tagged eval) and the worker PC's
# Claude Code jobs (worker.api_spend, part A). It counts from a Console reading the owner posts (credit_reading / hub.py
# credit-reading): balance and when it was read, the expiry and the next grant.
#   spent_since = every console.spend + worker.api_spend created after credit_balance_at
#   left        = max(0, balance - spent_since); 0 once credit_expires_at has passed (expired: no API plan until a
#                 new reading). A next grant that passed without a reading keeps counting the old balance (low, safe)
#   room        = max(0, left - credit_reserve_usd)                  what may still be spent at all
#   pace        = (room + spent today since the reading) / max(CREDIT_MIN_DAYS, days from the later of today's start
#                 and the reading to the expiry). Fixed for the day; the last day may spend all that is left.
#   console cap = min(max(console_daily_usd, pace - eval share), console spent today + room): the console follows the
#                 pace, never below its own setting, never past the credit (evals sit inside it: console_cap)
#   worker room = room (the claim's / pass beat's `credit`); the worker takes min(its local stop, this)
# No reading on file: nothing changes (console_daily_usd as before, the worker's local stop only).
# may be negative (the room under the tier's monthly limit is a different, larger figure and is not spendable
# money). The tier is kept apart: credit_tier_limit_usd (the monthly limit) and credit_tier_used_usd (what the Console
# showed used at the reading), both optional on a reading.
#   prepaid     = balance - spent_since (may be negative); left_usd = max(0, prepaid), the spendable figure
#   tier used   = tier_used + spent_since; from the first of a later calendar month (UTC) only that month's spend
#   headroom    = max(0, tier limit - tier used)
#   room        = max(0, min(left, headroom) - credit_reserve_usd)  every gate (the stop, the console cap, the worker's
#                 claims and pass beats) reads room, so it gates on min(prepaid, tier headroom)
CREDIT_MIN_DAYS = 1.0            # pace divides by at least one day: no explosion in the last hours
CREDIT_DEFAULTS = {'credit_monthly_usd': 200.0, 'credit_reserve_usd': 3.0, 'credit_first': 'on'}
# the models the credit may run (the owner: claude-opus-5-5 at medium effort), the same idea as the worker's worker.json
# api_models: exact ids, an entry ending in * is a prefix ("claude-fable-*" lets the Fable models in once allowed).
# The setting credit_models (comma / space separated) changes it; the default is the floor alone.
# 1.25: and the decider model (claude-fable-5-1: the router, the planner, the reviewer and the advisor, and the
# model-check eval on it), nothing below the floor
CREDIT_MODELS = ('claude-opus-5-5', 'claude-fable-5-1')
CREDIT_MODEL_ID = re.compile(r'[A-Za-z0-9._\[\]-]{1,80}')
_CREDIT_CACHE = {}


def credit_time(v):
    """An ISO 8601 date or date-time as unix seconds (Z or an offset; none = the owner's time zone, so a Console
    seconds are taken as they are."""
    s = str(v or '').strip()
    if not s:
        return None
    try:
        f = float(s)
        return f if 1e9 < f < 1e10 else None
    except ValueError:
        pass
    try:
        d = datetime.fromisoformat(s[:-1] + '+00:00' if s[-1:] in 'Zz' else s)
    except ValueError:
        return None
    if d.tzinfo is None:             # the owner's zone; without a tz database the server's local time (as day_start)
        d = d.replace(tzinfo=_TZ) if _TZ is not None else d.astimezone()
    return d.timestamp()


def _credit_time_setting(v):
    t = credit_time(v)
    if t is None:
        raise Refused('a date or time as ISO 8601 (2026-11-25T00:00Z, 2026-11-23)')
    return iso_exact(t)


def _credit_num(c, k):
    try:
        v = float(get_setting(c, k, CREDIT_DEFAULTS.get(k)))
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


# cost is charged an estimate on the worker PC; one found wrong later is corrected there by a correction line in its
# api-ledger.jsonl, and the pass beat sends the corrections it has (api.fixes: [{job, run_at, was, usd}]). The hub keeps
# each as a worker.api_fix event and moves its worker-api spend by usd - was, dated where the run's spend is: the job's
# first worker.api_spend event from the same client at or after the run (its finish). A correction is taken only once
# that event exists (until then the worker keeps sending it): a client can't correct a job it never reported spend for,
# and a correction is never dated where it would cut other jobs' spend. Its delta is clamped so the job's counted total
# from that client (its spend events plus its other runs' corrections) never goes below 0, a run keeps at most
# API_FIX_PER_RUN corrections, and only events from the last API_FIX_SCAN_S are read. credit_spend and the 7/30-day
# spend card (api_spend_block) count them; a day or a total never goes below 0.
API_FIX_KEEP_S = 40 * 86400       # a correction of a run older than this is not taken (the worker sends 35 days)
API_FIX_SCAN_S = API_FIX_KEEP_S + 30 * 86400    # worker.api_fix events older than this are never read
API_FIX_PER_BEAT = 50
API_FIX_PER_RUN = 5               # a run already corrected this many times takes no more


def _api_fix_latest(c, since, who=None, job=None):
    """{(actor, ref, run_at): (delta_usd, n events)} of worker.api_fix events created after `since` (the latest per
    run wins), optionally only those from `who` about `job`."""
    q, args = "SELECT actor, ref, body FROM events WHERE kind = 'worker.api_fix' AND created > ?", [since]
    if who is not None:
        q, args = q + ' AND actor = ? AND ref = ?', args + [who, str(job)]
    latest = {}
    for e in c.execute(q + ' ORDER BY seq', args):
        try:
            b = json.loads(e['body'])
            key = (str(e['actor']), str(e['ref']), round(float(b['run_at']), 3))
            d = float(b['delta_usd'])
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        if math.isfinite(d):
            n = latest[key][1] + 1 if key in latest else 1
            latest[key] = (d, n, b)
    return latest


def _api_fix_spend_at(c, who, ref, run_at):
    """When the hub counted a run's spend: the first worker.api_spend event from `who` for job `ref` at or after the
    run, or None (no such event yet)."""
    r = c.execute("SELECT MIN(created) m FROM events WHERE kind = 'worker.api_spend' AND actor = ? AND ref = ? "
                  "AND created >= ?", (who, ref, run_at - 1)).fetchone()
    return r['m'] if r and r['m'] is not None else None


def worker_api_fixes(c, who, fixes):
    """A pass beat's api.fixes: each well-formed correction the hub doesn't have yet (or has with another usd) becomes
    a worker.api_fix event, for a run whose spend `who` reported (see above). Returns how many were new. Malformed or
    unmatched entries are skipped; never raises Refused."""
    if not isinstance(fixes, list):
        return 0
    t, new = now(), 0
    for f in fixes[:API_FIX_PER_BEAT]:
        if not isinstance(f, dict):
            continue
        try:
            job = f.get('job')
            if isinstance(job, bool) or not isinstance(job, int) or job <= 0:
                continue
            run_at, was, usd = float(f.get('run_at')), float(f.get('was')), float(f.get('usd'))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(run_at) and t - API_FIX_KEEP_S < run_at <= t + 60):
            continue
        if not all(math.isfinite(x) and 0 <= x <= 10000 for x in (was, usd)):
            continue
        run_at, was, usd = round(run_at, 3), round(was, 6), round(usd, 6)
        if _api_fix_spend_at(c, who, str(job), run_at) is None:
            continue                     # no spend from this client for the run (yet): nothing to correct
        mine = _api_fix_latest(c, t - API_FIX_SCAN_S, who, job)
        cur = mine.get((str(who), str(job), run_at))
        if cur and cur[1] >= API_FIX_PER_RUN:
            continue
        counted = 0.0
        for e in c.execute("SELECT body FROM events WHERE kind = 'worker.api_spend' AND actor = ? AND ref = ?",
                           (who, str(job))):
            try:
                u = float(json.loads(e['body']).get('usd') or 0)
            except (ValueError, TypeError, AttributeError):
                continue
            if math.isfinite(u) and u > 0:
                counted += u
        counted += sum(d for k, (d, _n, _b) in mine.items() if k[2] != run_at)
        delta = round(max(usd - was, -max(0.0, counted)), 6)
        last = cur[2] if cur else None
        if last and last.get('usd') == usd and last.get('was_usd') == was and last.get('delta_usd') == delta:
            continue
        emit(c, who, 'worker.api_fix', job, {'job': job, 'run_at': run_at, 'was_usd': was, 'usd': usd,
                                             'delta_usd': delta})
        new += 1
    return new


def api_fix_rows(c, first=None):
    """[(at, delta_usd)] of the worker's estimate corrections (the latest per client and run), each dated where the
    hub counted the run's spend from that client (see above); only those dated after `first` when given. A correction
    whose run has no spend event from its client is left out."""
    since = now() - API_FIX_SCAN_S
    if first is not None:
        since = max(since, first)    # a correction is taken only after its spend event: one created before `first`
                                     # is dated before it too
    out = []
    for (who, ref, run_at), (d, _n, _b) in _api_fix_latest(c, since).items():
        at = _api_fix_spend_at(c, who, ref, run_at)
        if at is None:
            continue
        if first is None or at > first:
            out.append((at, d))
    return out


def credit_spend(c, since, until=None):
    """{console, evals, worker_api} US dollars of API credit the hub saw spent after `since` (and before `until`):
    console.spend (evals are the ones tagged eval) and worker.api_spend, with the worker's estimate corrections
    (worker.api_fix) dated in that span. Estimates included, negatives ignored."""
    out = {'console': 0.0, 'evals': 0.0, 'worker_api': 0.0}
    q, args = ("SELECT kind, body FROM events WHERE kind IN ('console.spend','worker.api_spend') AND created > ?", [since])
    if until is not None:
        q, args = q + ' AND created <= ?', args + [until]
    for r in c.execute(q, args):
        try:
            b = json.loads(r['body'])
            u = float(b.get('usd') or 0)
        except (ValueError, TypeError, AttributeError):
            continue
        if not math.isfinite(u) or u <= 0:
            continue
        k = 'worker_api' if r['kind'] == 'worker.api_spend' else 'evals' if b.get('eval') == 1 else 'console'
        out[k] += u
    for at, d in api_fix_rows(c, since):
        if until is None or at <= until:
            out['worker_api'] += d
    out['worker_api'] = max(0.0, out['worker_api'])
    return {k: round(v, 4) for k, v in out.items()}


# the worker's api_since default (hub_worker.API_SINCE), for a worker that reports spent_usd without window_at
# a release constant (the day the worker's credit ledger started counting), not a deployment's value
WORKER_WINDOW_DEFAULT = '2026-11-14T00:00Z'
WORKER_WINDOW_SLACK_S = 2 * 86400      # a window that opened up to this long before the reading still floors it
                                       # (an over-count, never an under-count: the credit is prepaid)


def worker_reported(c):
    """the worker PC's last pass-beat `api` report (workers.info.api: path, spent_usd since window_at, since_usd since
    since_at, day_usd since day_at, at), or None."""
    r = c.execute('SELECT info FROM workers WHERE name = ?', (WORKER_PC,)).fetchone()
    try:
        a = (json.loads(r['info'] or '{}') or {}).get('api') if r else None
    except (ValueError, TypeError, AttributeError):
        return None
    return a if isinstance(a, dict) else None


def _fnum_or_none(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f >= 0 else None


def worker_floor(rep, since_t):
    """(usd, basis) of worker-api credit spent after `since_t` by the worker's OWN ledger, or (None, None) when its
    report doesn't cover that moment. The hub's worker.api_spend events lag it (a running job's runs, a finish not yet
    taken, runs from before the hub counted them), so the ledger takes max(events, this). basis: 'since_reading' (the
    worker counted from exactly this reading) or 'window' (its cumulative total since window_at, its api_since, used
    when that window opened at most WORKER_WINDOW_SLACK_S before the reading: never less than the truth)."""
    if not rep or since_t is None:
        return None, None
    su, sa = _fnum_or_none(rep.get('since_usd')), _fnum_or_none(rep.get('since_at'))
    if su is not None and sa is not None and abs(sa - since_t) < 1.0:
        return round(su, 4), 'since_reading'
    if su is not None:               # a worker that counts from readings, but from another one (not yet the new answer):
        return None, None            # the window total is only for workers that send no since_usd at all
    sp = _fnum_or_none(rep.get('spent_usd'))
    wa = _fnum_or_none(rep.get('window_at')) or credit_time(WORKER_WINDOW_DEFAULT)
    if sp is not None and wa is not None and wa >= since_t - WORKER_WINDOW_SLACK_S:
        return round(sp, 4), 'window'
    return None, None


def worker_day_floor(rep, ds):
    """US dollars of worker-api credit spent since `ds` (today's start) by the worker's own ledger, or None."""
    if not rep:
        return None
    du, da = _fnum_or_none(rep.get('day_usd')), _fnum_or_none(rep.get('day_at'))
    if du is not None and da is not None and abs(da - ds) < 120:
        return round(du, 4)
    if du is not None and da is not None and da not in _DAY_AT_WARNED:     # once per worker midnight, not per poll
        _DAY_AT_WARNED.add(da)
        print(f'[pw-hub] worker day_at {iso(da)} is not the hub day start {iso(ds)} (owner.timezone {TIMEZONE}): '
              f"is {WORKER_PC}'s clock or time zone different? its day_usd is ignored", file=sys.stderr)
    return None


_DAY_AT_WARNED = set()

# tokens to continue completing tasks"). The API's own refusal ("400 Your credit balance is too low") proves the credit is
# 'exhausted' (left and room 0) until a new Console reading is recorded or the next grant date passes. The console agent,
# the router, the console's advisor and evals stop calling the API (the console cap drops to today's spend), the worker PC
# runs every job on the subscription (its `credit` room is 0), and API-only jobs go to the worker PC (console_unroute pc).
# 1.32: also the API's billing refusal (HTTP 402, type billing_error) and the hub's own stop (credit_stopped)
CREDIT_LOW = re.compile(r'credit balance is too low|API credit (?:is exhausted|stop is reached)|billing_error|'
                        r'(?:^|ApiError: |RuntimeError: )402 ', re.I)


def credit_error(text):
    """True when an error text is the API refusing a call for credit or billing (the one shared detector; 1.32: 400
    "credit balance is too low", 402 / billing_error), or a caller that checked credit_stopped."""
    return bool(CREDIT_LOW.search(str(text or '')))


# what a failed API-only job's error must BE (not contain) to count as the credit refusal: the console agent's
# `console agent: ApiError: 400 ...` (call_api), runner.py's `RuntimeError: 400 ...` (llm) or its exhausted refusal.
# Anchored and short: a plan or a reply quoting the phrase ("plan named no usable skills: ...") never matches
# 1.32: also a 402 (billing) and runner.py's refusal at the hub's own stop ("the API credit stop is reached")
CREDIT_FAILURE = {'console': re.compile(r'console agent: ApiError: (?:400 [^\n]{0,300}?credit balance is too low|402 )[^\n]*'),
                  'hub': re.compile(r'RuntimeError: (?:400 [^\n]{0,300}?credit balance is too low|402 |'
                                    r'the API credit (?:is exhausted|stop is reached))[^\n]*')}


def credit_failure(worker, error):
    """True when `error` (a console / hub job's finish) is exactly the API's credit refusal (CREDIT_FAILURE)."""
    rx, e = CREDIT_FAILURE.get(worker), str(error or '')
    return bool(rx and len(e) <= 400 and rx.fullmatch(e))


def api_error_text(e):
    """An API call's exception as '<code> <the API's own message>' (an HTTPError's JSON body), for credit_error."""
    msg = None
    try:
        msg = (json.loads(e.read() or b'{}').get('error') or {}).get('message') if hasattr(e, 'read') else None
    except Exception:              # noqa: BLE001 - a body that won't read or parse: the exception's own text
        pass
    return f"{getattr(e, 'code', '') or ''} {msg or e}".strip()[:400]


def credit_exhausted(c):
    """{at, why} while the credit is marked exhausted (credit_exhausted_mark), else None."""
    r = c.execute("SELECT v, updated FROM settings WHERE k = 'credit_exhausted'").fetchone()
    if not r:
        return None
    rd = c.execute("SELECT updated FROM settings WHERE k = 'credit_balance_usd'").fetchone()
    nxt = credit_time(get_setting(c, 'credit_next_grant_at'))
    if (rd and rd['updated'] > r['updated']) or (nxt is not None and r['updated'] < nxt <= now()):
        return None
    return {'at': r['updated'], 'why': r['v']}


def credit_exhausted_mark(c, actor, why):
    """The API refused a call for credit: exhausted from now (event credit.exhausted, once until it clears)."""
    if credit_exhausted(c):
        return
    why = STEP_SECRETISH.sub('[redacted]', ' '.join(str(why or '').split()))[:200]
    c.execute("INSERT INTO settings(k, v, updated, by) VALUES('credit_exhausted',?,?,?) ON CONFLICT(k) DO UPDATE SET "
              "v=excluded.v, updated=excluded.updated, by=excluded.by", (why, now(), actor))
    _CREDIT_CACHE.clear()
    emit(c, actor, 'credit.exhausted', None, {'why': why})
    console_sweep(c)           # thread jobs the console agent hasn't started go to the worker PC now


def credit_stop_row(c):
    """1.32: when the hub's own stop (the ledger at or under the reserve, or expired) was first seen since the latest
    Console reading (credit_stop_record), else None."""
    r = c.execute("SELECT updated FROM settings WHERE k = 'credit_stop_at'").fetchone()
    rd = c.execute("SELECT updated FROM settings WHERE k = 'credit_balance_usd'").fetchone()
    return r['updated'] if r and (not rd or r['updated'] >= rd['updated']) else None


def credit_stopped(c, record=False):
    """1.32: {by: api | ledger, at, why} while API-only work must not call the API (the fall-back trigger), else None:
    `api` the API refused a call for credit (credit_exhausted), `ledger` the hub's own stop (credit_status state spent
    or expired). record=True (write paths: the console sweep, the runner's tick) stamps the first time the ledger stop
    is seen (credit_stop_record), so the panel can say since when."""
    st = credit_status(c).get('stop')
    if st and record and st['by'] == 'ledger' and not st['at']:
        credit_stop_record(c, st['why'])
        st = credit_status(c).get('stop')
    return st


def credit_stop_record(c, why):
    """The hub's own credit stop is reached: stamped once per Console reading (setting credit_stop_at, event
    credit.stopped)."""
    if credit_stop_row(c) is not None:
        return
    c.execute("INSERT INTO settings(k, v, updated, by) VALUES('credit_stop_at',?,?,'hub') ON CONFLICT(k) DO UPDATE SET "
              "v=excluded.v, updated=excluded.updated, by=excluded.by", (str(why)[:200], now()))
    _CREDIT_CACHE.clear()
    emit(c, 'hub', 'credit.stopped', None, {'why': str(why)[:200]})


def credit_why(c):
    """The `why` a job handed to the subscription carries (api.why), naming the credit reason."""
    ex = credit_exhausted(c)
    if not ex:
        st = credit_status(c).get('stop')
        if st and st['by'] == 'ledger':        # 1.32: the hub's own stop
            return ('the API credit stop is reached: ' + st['why'] + (f" (since {st['at']})" if st['at'] else ''))[:200]
    return ('the API credit is exhausted: the API refused a call at ' + iso(ex['at']) + f" ({ex['why'][:100]})"
            if ex else 'the API credit is exhausted')[:200]


def credit_status(c):
    """The credit ledger as the panel, the console cap and the worker read it (see the block comment above). Cached on
    the newest event (every spend and setting change is one), the worker PC's last report and the minute."""
    t = now()
    rep = worker_reported(c)
    key = (c.execute('SELECT MAX(seq) m FROM events').fetchone()['m'], int(t // 60), day_start(t),
           json.dumps(rep, sort_keys=True) if rep else None)
    hit = _CREDIT_CACHE.get('v')
    if hit and hit[0] == key:
        return hit[1]
    bal, at = _credit_num(c, 'credit_balance_usd'), credit_time(get_setting(c, 'credit_balance_at'))
    exp, nxt = credit_time(get_setting(c, 'credit_expires_at')), credit_time(get_setting(c, 'credit_next_grant_at'))
    reserve = max(0.0, _credit_num(c, 'credit_reserve_usd') or 0.0)
    ds = day_start(t)
    today = credit_spend(c, ds)
    dfl = worker_day_floor(rep, ds)
    if dfl is not None and dfl > today['worker_api']:
        today['worker_api'] = dfl
    out = {'monthly_usd': _credit_num(c, 'credit_monthly_usd'), 'balance_usd': bal, 'balance_at': iso_exact(at),
           'expires_at': iso(exp), 'next_grant_at': iso(nxt), 'reserve_usd': reserve,
           'credit_first': get_setting(c, 'credit_first', CREDIT_DEFAULTS['credit_first']) == 'on',
           'today': {**today, 'total': round(sum(today.values()), 4)},
           'spent_since_usd': None, 'since': None, 'left_usd': None, 'room_usd': None, 'days_left': None,
           'pace_usd_day': None, 'pace_left_today_usd': None, 'state': 'no_reading', 'note': None,
           'min_days': CREDIT_MIN_DAYS, 'reading': get_setting_row(c, 'credit_balance_usd'),
           'worker_unseen_usd': 0.0, 'worker_basis': None,
           # 1.43: the prepaid credit (may be negative) and the tier's monthly limit, kept apart; limited_by names
           # which of the two the room comes from; line is the display text
           'prepaid_usd': None, 'tier_limit_usd': None, 'tier_used_usd': None, 'tier_headroom_usd': None,
           'limited_by': None, 'line': None}
    if bal is None or at is None:
        out['note'] = 'no Console reading on file: post one (credit_reading) to put the API credit in the ledger'
    else:
        since = credit_spend(c, at)
        wfl, basis = worker_floor(rep, at)
        if wfl is not None and wfl > since['worker_api']:     # the worker's own ledger is ahead of the events
            out['worker_unseen_usd'] = round(wfl - since['worker_api'], 4)
            since['worker_api'] = wfl
        out['worker_basis'] = basis
        spent = round(sum(since.values()), 4)
        prepaid = round(bal - spent, 4)
        left = max(0.0, prepaid)
        out.update(spent_since_usd=spent, since=since, prepaid_usd=prepaid)
        tier = credit_tier(c, at, spent, t)
        if tier:
            out.update(tier_limit_usd=tier['limit'], tier_used_usd=tier['used'], tier_headroom_usd=tier['headroom'])
        if exp is not None and t >= exp:
            left, out['state'] = 0.0, 'expired'
            out['note'] = f'the credit expired {iso(exp)}: post a new Console reading'
        spendable = min(left, tier['headroom']) if tier else left
        out['limited_by'] = 'tier' if tier and tier['headroom'] < left else 'prepaid'
        if out['state'] != 'expired':
            out['state'] = 'ok' if spendable > reserve else 'spent'
            if nxt is not None and t >= nxt and at < nxt:
                out['note'] = 'the next grant date has passed: post a new Console reading to count it'
        room = max(0.0, round(spendable - reserve, 4))
        out.update(left_usd=left, room_usd=room)
        if exp is not None:
            out['days_left'] = round(max(0.0, (exp - t) / 86400), 3)
            if out['state'] != 'expired':
                from_t = max(ds, at)
                spent_day = sum(since.values()) if from_t > ds else sum(today.values())
                base = room + spent_day
                pace = base / max(CREDIT_MIN_DAYS, (exp - from_t) / 86400)
                out['pace_usd_day'] = round(min(pace, base), 4)
                out['pace_left_today_usd'] = round(max(0.0, min(room, pace - spent_day)), 4)
            else:
                out['pace_usd_day'] = out['pace_left_today_usd'] = 0.0
    ex = credit_exhausted(c)
    if ex:                           # 1.28: the API said so, whatever the numbers say
        out.update(state='exhausted', left_usd=0.0, room_usd=0.0, pace_left_today_usd=0.0, exhausted_at=iso(ex['at']),
                   note=f"the API credit is exhausted (the API refused a call at {iso(ex['at'])}): jobs run on {WORKER_PC}'s "
                        'subscription until a new Console reading or the next grant')
        out['stop'] = {'by': 'api', 'at': iso(ex['at']), 'why': ex['why'][:200]}
    elif out['state'] in ('spent', 'expired'):     # 1.32: the hub's own stop: the same fall-back as the API's refusal
        at = credit_stop_row(c)
        why = ('the credit expired' if out['state'] == 'expired' else
               f"the tier's monthly limit: ${out['tier_headroom_usd']:.2f} of ${out['tier_limit_usd']:g} left, "
               f"${reserve:.2f} kept in reserve" if out['limited_by'] == 'tier' else
               f"${out['left_usd']:.2f} left, ${reserve:.2f} kept in reserve")
        out['stop'] = {'by': 'ledger', 'at': iso(at) if at else None, 'why': why}
        out['note'] = ((out['note'] + '; ') if out['note'] else '') + (
            f"the hub's credit stop is reached{' at ' + iso(at) if at else ''}: API-only jobs run on {WORKER_PC}'s "
            'subscription until a new Console reading')
    else:
        out['stop'] = None
    out['line'] = credit_line(out)
    _CREDIT_CACHE['v'] = (key, out)
    return out


def credit_tier(c, at, spent, t):
    """The tier's monthly limit as of now (1.43): {limit, used, headroom}, or None when no limit is on file. `used` is
    what the Console showed used at the reading (`at`) plus the `spent` counted since; once a later calendar month (UTC)
    has begun, only the spend since its first day (the Console's limit resets monthly)."""
    lim = _credit_num(c, 'credit_tier_limit_usd')
    if lim is None:
        return None
    used0 = max(0.0, _credit_num(c, 'credit_tier_used_usd') or 0.0)
    d = datetime.fromtimestamp(t, timezone.utc)
    month = datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp()
    used = round(sum(credit_spend(c, month).values()), 4) if at < month else round(used0 + spent, 4)
    return {'limit': lim, 'used': used, 'headroom': round(max(0.0, lim - used), 4)}


def credit_line(cr):
    """The reading as one line (1.43): the prepaid credit first (the money a call can spend), the tier apart, e.g.
    "credit $-1.00 · tier cap $500/mo, $150.00 used"."""
    if cr.get('prepaid_usd') is None:
        return None
    s = f"credit ${cr['prepaid_usd']:.2f}"
    if cr.get('tier_limit_usd') is not None:
        s += f" · tier cap ${cr['tier_limit_usd']:g}/mo, ${cr['tier_used_usd']:.2f} used"
    return s


def credit_on(c):
    """True when a Console reading is on file: the ledger, its ceilings and the model floor apply."""
    return credit_status(c)['left_usd'] is not None


def credit_models(c=None):
    """The credit's model allowlist: the setting credit_models, else CREDIT_MODELS."""
    v = get_setting(c, 'credit_models') if c is not None else None
    allow = [x for x in re.split(r'[\s,]+', str(v or '')) if x]
    return allow or list(CREDIT_MODELS)


def credit_model_ok(m, allow=None):
    """True when model id `m` may run on the API credit: an exact entry of `allow` (default CREDIT_MODELS, the floor
    claude-opus-5-5 and claude-fable-5-1) or a prefix entry ending in * (claude-fable-*), and never below the model
    floor (1.25). The worker's api_model_ok, hub-side."""
    m = str(m or '').strip()
    if not CREDIT_MODEL_ID.fullmatch(m):
        return False
    allow = list(CREDIT_MODELS) if allow is None else allow
    if hubconf.floor_refusal(m, None):          # 1.25: never below the floor, whatever the list says
        return False
    return any(m.startswith(a[:-1]) if a.endswith('*') and len(a) > 1 else m == a for a in allow)


def _credit_models_setting(v):
    allow = [x for x in re.split(r'[\s,]+', str(v or '')) if x]
    if not allow or len(allow) > 20 or not all(CREDIT_MODEL_ID.fullmatch(x[:-1] if x.endswith('*') else x) for x in allow):
        raise Refused('credit_models: model ids (an entry ending in * is a prefix), comma separated')
    for x in allow:     # 1.25: nothing below the floor; a prefix only for a family above the floor's (claude-fable-*)
        if x.endswith('*'):
            fam = re.match(r'claude-(haiku|sonnet|opus|fable)-?$', x[:-1])
            if not fam or hubconf.FAMILIES.index(fam.group(1)) <= (hubconf.model_rank(hubconf.FLOOR[0]) or (2,))[0]:
                raise Refused(f'credit_models prefix {x} could allow a model below the floor {hubconf.FLOOR[0]} (refused)')
        elif hubconf.floor_refusal(x, None):
            raise Refused('credit_models: ' + hubconf.floor_refusal(x, None) + ' (refused by the model floor)')
    return ','.join(allow)


def credit_worker(c):
    """What a the worker PC claim and pass beat carry (1.22): {first, room_usd, since, worker_usd, why}. room_usd None =
    no reading (the worker keeps its local stop only). The worker subtracts its own runs the hub hasn't seen yet
    (its local ledger since `since`, minus worker_usd) and its live reservations."""
    cr = credit_status(c)
    d = {'first': cr['credit_first'], 'room_usd': cr['room_usd'], 'since': credit_time(cr['balance_at']),
         'worker_usd': (cr['since'] or {}).get('worker_api', 0.0) if cr['since'] else 0.0, 'why': None,
         'expires_at': cr['expires_at']}
    if not d['first']:
        d['why'] = 'credit_first is off at the hub'
    elif cr['state'] in ('expired', 'exhausted'):
        d['why'] = cr['note']
    elif cr['room_usd'] is not None and cr['room_usd'] <= 0:
        d['why'] = (f"the hub's credit ledger is down to its ${cr['reserve_usd']:g} reserve "
                    + (f"(the tier's monthly limit: ${cr['tier_headroom_usd']:.2f} of ${cr['tier_limit_usd']:g} left)"
                       if cr.get('limited_by') == 'tier' else
                       f"(${cr['left_usd']:.2f} left of the ${cr['balance_usd']:.2f} reading)"))
    return d


def credit_reading(c, actor, balance, expires=None, next_grant=None, at=None, monthly=None, reserve=None,
                   tier_limit=None, tier_used=None):
    """A Console reading replaces the one on file: balance, when it was read (default now), the expiry, the next grant.
    The ledger counts spend from `at`. A reading with a later expiry than the last starts a new period (recorded on the
    event). Refused: a reading older than the one on file, one read in the future, one that has already expired.
    1.43: `balance` is the PREPAID credit the Console shows (Billing: credit balance), never the room under the tier's
    limit, and may be negative. `tier_limit` (the monthly spend limit, e.g. 500) and `tier_used` (what the Console shows
    used this month at `at`) are optional and kept apart; a reading without tier_used carries the last one forward (plus
    the spend counted between the two readings)."""
    t = now()
    try:
        bal = float(balance)
    except (TypeError, ValueError):
        raise Refused('balance: a number of US dollars')
    if not (-10000 <= bal <= 10000) or not math.isfinite(bal):
        raise Refused('balance: -10000 to 10000 US dollars (the prepaid credit; negative when the Console shows it so)')
    at_t = t if at in (None, '') else credit_time(at)
    if at_t is None or at_t > t + 300:
        raise Refused('at: when the reading was taken (ISO 8601, not in the future)')
    old = credit_status(c)
    old_at, old_exp = credit_time(old['balance_at']), credit_time(old['expires_at'])
    if old_at is not None and at_t < old_at:
        raise Refused(f"at: older than the reading on file ({old['balance_at']})")
    exp_t = old_exp if expires in (None, '') else credit_time(expires)
    if exp_t is None:
        raise Refused('expires: when this credit expires (ISO 8601), e.g. 2026-11-25T00:00Z')
    if exp_t <= at_t:
        raise Refused('expires: that credit had already expired when it was read')
    nxt_t = credit_time(old['next_grant_at']) if next_grant in (None, '') else credit_time(next_grant)
    if next_grant not in (None, '') and nxt_t is None:
        raise Refused('next_grant: a date (ISO 8601), e.g. 2026-11-23')
    at_iso = iso_exact(at_t)
    sets = [('credit_balance_usd', f'{bal:g}'), ('credit_balance_at', at_iso), ('credit_expires_at', iso(exp_t))]
    if nxt_t is not None:
        sets.append(('credit_next_grant_at', iso(nxt_t)))
    if monthly not in (None, ''):
        sets.append(('credit_monthly_usd', monthly))
    if reserve not in (None, ''):
        sets.append(('credit_reserve_usd', reserve))
    if tier_limit not in (None, ''):
        sets.append(('credit_tier_limit_usd', tier_limit))
    if tier_used not in (None, ''):
        sets.append(('credit_tier_used_usd', tier_used))
    elif old_at is not None and _credit_num(c, 'credit_tier_used_usd') is not None:
        # carried forward to the new reading's time: the last reading's used plus the spend counted between the two;
        # when the new reading is in a later calendar month (UTC), only that month's spend (the Console's limit resets)
        d = datetime.fromtimestamp(at_t, timezone.utc)
        ms = datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp()
        if old_at < ms:
            carry = sum(credit_spend(c, ms, at_t).values())
        else:
            carry = _credit_num(c, 'credit_tier_used_usd') + sum(credit_spend(c, old_at, at_t).values())
        sets.append(('credit_tier_used_usd', f'{max(0.0, carry):.4f}'))
    for k, v in sets:                # validate every value before the first write: a refused one writes nothing
        _setting_check(k, str(v))
    try:
        for k, v in sets:            # no sweep per setting: a half-written reading can read as room 0
            set_setting(c, actor, k, str(v), sweep=False)
    finally:
        _CREDIT_CACHE.clear()
    new_period = old_exp is None or exp_t > old_exp
    emit(c, actor, 'credit.reading', None, {'balance_usd': bal, 'at': at_iso, 'expires_at': iso(exp_t),
                                            'next_grant_at': iso(nxt_t), 'new_period': new_period,
                                            'tier_limit_usd': _credit_num(c, 'credit_tier_limit_usd'),
                                            'tier_used_usd': _credit_num(c, 'credit_tier_used_usd'),
                                            'replaces': {'balance_usd': old['balance_usd'], 'at': old['balance_at'],
                                                         'left_usd': old['left_usd']} if old_at is not None else None})
    console_sweep(c)
    return {'credit': credit_summary(c), 'new_period': new_period}


def worker_claim(c, worker, who, slots=None, local_models=None):
    """A the worker PC claim (claim_job) with the hub's credit room at claim time (1.22; an old worker ignores the key).
    1.40: `local_models`, the worker's report of its local models (claim_job: selfhosted jobs only when up)."""
    got = claim_job(c, worker, who, slots, local_models=local_models)
    if got:
        got['credit'] = credit_worker(c)
    return got


post_credit_reading = credit_reading     # the MCP tool of the same name calls it by this one


def console_cap_setting(c):
    try:
        return max(0.0, float(get_setting(c, 'console_daily_usd', CONSOLE_DEFAULT_USD)))
    except (TypeError, ValueError):
        return CONSOLE_DEFAULT_USD


WORKER_RESERVED_FRESH_S = 600


def worker_reserved_usd(c):
    """the worker PC's live API reservations (reserved_usd) from its last pass beat when that beat is under
    WORKER_RESERVED_FRESH_S old, else 0."""
    r = c.execute('SELECT info FROM workers WHERE name = ?', (WORKER_PC,)).fetchone()
    try:
        a = (json.loads(r['info'] or '{}') or {}).get('api') if r else None
        if not isinstance(a, dict) or now() - float(a.get('at') or 0) > WORKER_RESERVED_FRESH_S:
            return 0.0
        v = float(a.get('reserved_usd') or 0)
    except (ValueError, TypeError, AttributeError):
        return 0.0
    return round(v, 4) if math.isfinite(v) and v > 0 else 0.0


def console_cap_info(c):
    """The console's effective daily cap (1.22) and how it was reached: {cap_usd, setting_usd, pace_usd, eval_share_usd,
    eval_spent_usd, worker_reserved_usd, ceiling_usd, why}. ceiling_usd = console spend today + the room less
    the worker PC's live reservations. No reading on file: the setting as before."""
    base = console_cap_setting(c)
    cr = credit_status(c)
    d = {'cap_usd': base, 'setting_usd': base, 'pace_usd': None, 'eval_share_usd': None, 'ceiling_usd': None,
         'why': 'console_daily_usd'}
    if cr['room_usd'] is None:
        return d
    share = ev = 0.0
    if EVALS_ON:
        s = evals.settings(c)
        share = s['daily'] if s['on'] else 0.0
        ev = min(share, evals.eval_spent_today(c)) if share else 0.0
    pace = cr['pace_usd_day'] or 0.0
    # the worker PC plans against the same room: its live reservations (last pass beat, if recent) are not the console's
    wres = worker_reserved_usd(c)
    ceiling = round(console_spent_today(c) + max(0.0, cr['room_usd'] - wres), 4)
    # The eval share is set aside once: the console's own spend (evals excluded) is held to pace - share and evals keep
    # their eval_daily_usd ceiling. Callers compare the cap with console_spent_today (evals included), so the eval
    # spend already inside the share is added back: console spend excluding evals <= pace - share.
    paced = pace - share + ev
    cap = max(base, paced)
    d.update(pace_usd=pace, eval_share_usd=share, eval_spent_usd=round(ev, 4), worker_reserved_usd=wres,
             ceiling_usd=ceiling, why='the credit pace less the eval share' if paced > base else 'console_daily_usd')
    if cap > ceiling:
        cap, d['why'] = ceiling, {'expired': 'the API credit expired', 'exhausted': 'the API credit is exhausted'}.get(
            cr['state'], 'what is left of the API credit')
    d['cap_usd'] = round(max(0.0, cap), 4)
    return d


def console_cap(c):
    """The console's daily cap: console_daily_usd, raised to the credit's pace (less the eval share) and never above
    what is left of the credit (1.22, console_cap_info)."""
    return console_cap_info(c)['cap_usd']


def credit_summary(c):
    """The summary's `credit` block (1.22, the panel's Credit card): the ledger, the console's effective cap, and the
    path the worker PC's jobs take now, from its latest pass beat (`api`: credit | subscription, why)."""
    out = dict(credit_status(c))
    out['console_cap'] = console_cap_info(c) if CONSOLE_ON else None
    r = c.execute('SELECT seen, info FROM workers WHERE name = ?', (WORKER_PC,)).fetchone()
    try:
        a = (json.loads(r['info'] or '{}') or {}).get('api') if r else None
    except (ValueError, AttributeError):
        a = None
    out['worker'] = ({'path': a.get('path'), 'why': a.get('why'), 'spent_usd': a.get('spent_usd'),
                      'reserved_usd': a.get('reserved_usd'), 'stop_usd': a.get('stop_usd'),
                      'window_at': iso(a.get('window_at') or credit_time(WORKER_WINDOW_DEFAULT)) if a.get('spent_usd') is not None else None,
                      'at': iso(a.get('at')) if a.get('at') else None} if isinstance(a, dict) else None)
    return out


API_SPEND_SOURCES = ('console', 'evals', 'worker_api')


def api_spend_block(c):
    """The summary's `api_spend` (1.22, the panel's "API spend 7d" headline card): ALL the API credit the hub knows
    was spent, per source (console agent, evals, the worker PC's worker-api runs), for today, the last 7 days (today and
    the 6 before, owner time zone, the bars) and 30 days. From console.spend and worker.api_spend events, with the
    worker's own ledger as a floor (its pass beat: day_usd for today, spent_usd since window_at for the week and month)
    so runs the hub has no event for yet (a running job, a finish not yet taken, runs from before 1.21 reported them)
    still count. `unitemised_usd` is that part of worker-api spend no day bar can show. Cached like credit_status."""
    t = now()
    rep = worker_reported(c)
    key = (c.execute('SELECT MAX(seq) m FROM events').fetchone()['m'], int(t // 60), day_start(t),
           json.dumps(rep, sort_keys=True) if rep else None)
    hit = _CREDIT_CACHE.get('spend')
    if hit and hit[0] == key:
        return hit[1]
    out = _api_spend_block(c, t, rep)
    _CREDIT_CACHE['spend'] = (key, out)
    return out


def _api_spend_block(c, t, rep):
    starts = [day_start(t)]
    for _ in range(6):
        starts.append(day_start(starts[-1] - 3600))         # the previous day's start (DST-safe)
    t30 = t - 30 * 86400
    days = [{k: 0.0 for k in API_SPEND_SOURCES} for _ in range(7)]     # oldest first
    d30 = {k: 0.0 for k in API_SPEND_SOURCES}
    first = min(starts[-1], t30)
    rows = c.execute("SELECT kind, body, created FROM events WHERE kind IN ('console.spend','worker.api_spend') "
                     "AND created > ?", (first,)).fetchall()
    win = _fnum_or_none(rep.get('window_at')) if rep else None
    if rep and win is None and rep.get('spent_usd') is not None:
        win = credit_time(WORKER_WINDOW_DEFAULT)
    seen_win = 0.0
    for r in rows:
        try:
            b = json.loads(r['body'])
            u = float(b.get('usd') or 0)
        except (ValueError, TypeError, AttributeError):
            continue
        if not math.isfinite(u) or u <= 0:
            continue
        k = 'worker_api' if r['kind'] == 'worker.api_spend' else 'evals' if b.get('eval') == 1 else 'console'
        at = r['created']
        if at > t30:
            d30[k] += u
        for i, st in enumerate(starts):
            if at >= st:
                days[6 - i][k] += u
                break
        if k == 'worker_api' and win is not None and at >= win:
            seen_win += u
    for at, u in api_fix_rows(c, first):        # the worker's estimate corrections, where the runs were counted
        if at > t30:
            d30['worker_api'] += u
        for i, st in enumerate(starts):
            if at >= st:
                days[6 - i]['worker_api'] += u
                break
        if win is not None and at >= win:
            seen_win += u
    for d in days + [d30]:
        d['worker_api'] = max(0.0, d['worker_api'])
    seen_win = max(0.0, seen_win)
    # the worker's own ledger, where it is ahead of the events
    dfl = worker_day_floor(rep, starts[0])
    top_today = max(0.0, dfl - days[6]['worker_api']) if dfl is not None else 0.0
    days[6]['worker_api'] += top_today
    wk = round(sum(d['worker_api'] for d in days), 4)
    unseen_win = 0.0
    sp = _fnum_or_none(rep.get('spent_usd')) if rep else None
    if sp is not None and win is not None:
        unseen_win = max(0.0, sp - seen_win)
    # unseen spend in the window that today's top-up hasn't shown: in the 7 days / 30 days when the window opened there
    extra = max(0.0, unseen_win - top_today)
    extra30 = extra                                # the month keeps it when the window opened inside 30 days
    d7 = {k: round(sum(d[k] for d in days), 4) for k in API_SPEND_SOURCES}
    if win is not None and win >= starts[-1]:
        d7['worker_api'] = round(wk + extra, 4)
    else:
        extra = 0.0                                # an older window: can't say how much of it fell in the week
    d30['worker_api'] += top_today + (extra30 if win is None or win >= t30 else 0.0)
    total = lambda d: round(sum(d[k] for k in API_SPEND_SOURCES), 4)
    out_days = [{**{k: round(v, 4) for k, v in d.items()}, 'total': total(d), 'start': iso(st)}
                for d, st in zip(days, starts[::-1])]
    return {'today': out_days[-1], 'd7': {**d7, 'total': total(d7)},
            'd30': {**{k: round(v, 4) for k, v in d30.items()}, 'total': total(d30)}, 'days': out_days,
            'unitemised_usd': round(extra, 4),
            'worker': ({'spent_usd': sp, 'window_at': iso(win) if win else None, 'seen_usd': round(seen_win, 4),
                        'day_usd': dfl, 'at': iso(rep.get('at')) if rep.get('at') else None} if rep else None),
            'note': 'console agent + evals + the worker PC worker-api; the panel console chats are counted by the panel'}


def console_spent_today(c):
    total = 0.0
    for r in c.execute("SELECT body FROM events WHERE kind='console.spend' AND created >= ?", (day_start(),)):
        try:
            total += float(json.loads(r['body']).get('usd') or 0)
        except (ValueError, TypeError, AttributeError):
            pass
    return round(total, 4)


def console_seen(c):
    if not CONSOLE_CLIENTS:
        return None
    return c.execute(f"SELECT MAX(seen) m FROM workers WHERE name IN ({','.join('?' * len(CONSOLE_CLIENTS))})",
                     sorted(CONSOLE_CLIENTS)).fetchone()['m']


def console_block(c, resume=False):
    """None if the console agent may take thread jobs now, else why not. resume=True asks only whether it may go
    on with jobs it already holds (switching the handoff off stops new ones, not those)."""
    if not CONSOLE_ON:
        return 'the console module is off'
    if not resume and get_setting(c, 'console_handoff', CONSOLE_HANDOFF_DEFAULT) != 'on':
        return 'console_handoff is off'
    if credit_stopped(c):          # 1.32: the API's refusal or the hub's own stop
        return credit_why(c)
    spent, cap = console_spent_today(c), console_cap(c)
    if spent >= cap:
        return f'console agent budget for today is spent (${spent:.2f} of ${cap:.2f})'
    seen = console_seen(c)
    if not seen or seen < now() - CONSOLE_SEEN_S:
        return 'the console worker is not running'
    if not c.execute(f"SELECT 1 FROM workers WHERE claude_ready = 1 AND seen > ? AND name IN "
                     f"({','.join('?' * len(CONSOLE_CLIENTS))})", (now() - CONSOLE_SEEN_S, *sorted(CONSOLE_CLIENTS))).fetchone():
        return 'the console worker has no API key (the console has none on file)'
    if not c.execute('SELECT 1 FROM skills WHERE name = ?', (CONSOLE_SKILL,)).fetchone():
        return 'no console-agent skill (run sync-skills)'
    return None


def console_status(c):
    n = {r['status']: r['n'] for r in c.execute("SELECT status, COUNT(*) n FROM jobs WHERE skill=? AND status NOT IN "
                                               "('done','failed','declined','cancelled','resolved') GROUP BY status", (CONSOLE_SKILL,))}
    seen = console_seen(c)
    return {'on': get_setting(c, 'console_handoff', CONSOLE_HANDOFF_DEFAULT) == 'on', 'today_usd': console_spent_today(c),
            'eval_today_usd': evals.eval_spent_today(c),       # 1.17: the part of today_usd that was downtime evals
            'cap_usd': console_cap(c), 'block': console_block(c), 'worker_seen_ago_s': _ago(seen), 'jobs': n,
            'cap': console_cap_info(c),                        # 1.22: the effective cap and how it was reached
            'changed': get_setting_row(c, 'console_handoff'), 'cap_changed': get_setting_row(c, 'console_daily_usd')}

# ---------------------------------------------------------------- limits card (1.18)
# `limits` field: day / week / month totals against each cap the hub enforces, in the owner's time zone (the same day
# as day_start: the console budget day, owner.timezone), weeks from Monday. One read of the events table, cached for
# the panel's 12 s refresh. Claude subscription usage is not reported by Claude Code to a headless worker, so it is
# never estimated: only what the hub sees (rate-limit hits, the worker's 1-slot back-off, job-hours).
LIMITS_CACHE_S = 12
LIMITS_ONE_SLOT_S = 1800          # hub_worker.py RATE_ONE_SLOT_S: 1 slot for 30 minutes after each rate-limit hit
LIMITS_RUN_CAP_S = 6 * 3600       # hub_worker.py MAX_MINUTES: a claim with no end event counts at most this long
LIMITS_SUBSCRIPTION = 'not reported by Claude Code'
LIMITS_END_KINDS = ('job.done', 'job.failed', 'job.queued', 'job.needs_human', 'job.rate_limited', 'job.cancelled',
                    'job.waiting')
_LIMITS_CACHE = {}


def period_bounds(t, tz):
    """Pure: the owner's day, Monday-start week and month around unix time t, as {'day': (start, next reset), 'week':
    (...), 'month': (...)} in unix seconds. tz: a tzinfo (zoneinfo, so DST-correct: a day is 23 or 25 hours on the
    switch days), or None for the machine's local time (day_start's fallback). Midnight is never skipped or doubled
    in a US zone (the switch is at 02:00), so each boundary is one instant."""
    def midnight(d):
        if tz is None:
            return time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))
        return datetime(d.year, d.month, d.day, tzinfo=tz).timestamp()
    if tz is None:
        lt = time.localtime(t)
        today = datetime(lt.tm_year, lt.tm_mon, lt.tm_mday).date()  # noqa: DTZ001  tz=None branch: the local calendar date from time.localtime() on purpose; the tz branch passes tz
    else:
        today = datetime.fromtimestamp(t, tz).date()
    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    nxt_month = (first + timedelta(days=32)).replace(day=1)
    return {'day': (midnight(today), midnight(today + timedelta(days=1))),
            'week': (midnight(monday), midnight(monday + timedelta(days=7))),
            'month': (midnight(first), midnight(nxt_month))}


def limits_status(c, fresh=False):
    """The Limits card: cached LIMITS_CACHE_S per database (the summary is polled every 12 s)."""
    t = now()
    hit = _LIMITS_CACHE.get(DB_PATH)
    if not fresh and hit and 0 <= t - hit[0] < LIMITS_CACHE_S:
        return hit[1]
    val = _limits_compute(c, t)
    _LIMITS_CACHE[DB_PATH] = (t, val)
    return val


def _limits_compute(c, t):
    pb = period_bounds(t, _TZ)
    per = ('day', 'week', 'month')
    h24 = t - 86400
    lo = min(pb['week'][0], pb['month'][0], h24) - LIMITS_RUN_CAP_S
    zero = lambda: {p: 0 for p in per}                                  # noqa: E731
    usd, ev_usd = {p: 0.0 for p in per}, {p: 0.0 for p in per}
    apr, adv, hits = zero(), zero(), zero()
    apr24, adv24 = [], []
    started = {p: set() for p in per}
    done, failed = zero(), zero()
    hours = {p: 0.0 for p in per}
    ref_hours = {}                                    # job ref -> its hours per period (1.34: split by path below)
    open_run, last_hit = {}, None

    def inp(p, x):
        return pb[p][0] <= x < pb[p][1]

    def add_run(ref, a, b):
        for p in per:
            s, e = max(a, pb[p][0]), min(b, pb[p][1], t)
            if e > s:
                hours[p] += (e - s) / 3600.0
                ref_hours.setdefault(ref, {q: 0.0 for q in per})[p] += (e - s) / 3600.0
    kinds = ('console.spend', 'job.auto_approved', 'job.auto_answered', 'job.claimed') + LIMITS_END_KINDS
    for r in c.execute(f"SELECT created, kind, ref, body FROM events WHERE created >= ? AND kind IN "
                       f"({','.join('?' * len(kinds))}) ORDER BY seq", (lo, *kinds)):
        x, k, ref = r['created'], r['kind'], r['ref']
        if k == 'console.spend':
            try:
                b = json.loads(r['body'])
                v = float(b.get('usd') or 0)
            except (ValueError, TypeError, AttributeError):
                continue
            for p in per:
                if inp(p, x):
                    usd[p] += v
                    if b.get('eval') == 1:
                        ev_usd[p] += v
            continue
        if k in ('job.auto_approved', 'job.auto_answered'):
            n, l24 = (apr, apr24) if k == 'job.auto_approved' else (adv, adv24)
            for p in per:
                n[p] += inp(p, x)
            if x > h24:
                l24.append(x)
            continue
        if k == 'job.claimed':
            for p in per:
                if inp(p, x):
                    started[p].add(ref)
            if ref in open_run:                       # claimed again with no end event (a stale claim went back)
                a = open_run.pop(ref)
                add_run(ref, a, min(x, a + LIMITS_RUN_CAP_S))
            try:
                w = json.loads(r['body']).get('worker')
            except (ValueError, TypeError, AttributeError):
                w = None
            if w == WORKER_PC:
                open_run[ref] = x
            continue
        # an end event: the running stretch since the claim is over
        if ref in open_run:
            a = open_run.pop(ref)
            add_run(ref, a, min(x, a + LIMITS_RUN_CAP_S))
        if k == 'job.done':
            for p in per:
                done[p] += inp(p, x)
        elif k == 'job.failed':
            for p in per:
                failed[p] += inp(p, x)
        elif k == 'job.rate_limited':
            for p in per:
                hits[p] += inp(p, x)
            last_hit = x
    for ref, a in open_run.items():                   # still running (or a claim that ended without an event)
        add_run(ref, a, min(t, a + LIMITS_RUN_CAP_S))
    w = c.execute('SELECT * FROM workers WHERE name = ?', (WORKER_PC,)).fetchone()
    sl = (worker_view(c, w).get('slots') or {}) if w else {}
    limited = sl.get('limited_until')
    back_off_end = last_hit + LIMITS_ONE_SLOT_S if last_hit else None

    def rolling(xs, cap):
        xs.sort()
        return {'rolling_24h': len(xs), 'cap': cap,
                # the oldest one in the window drops out then, so one more is allowed again (only shown at the cap)
                'frees_at': iso(xs[0] + 86400) if xs and len(xs) >= cap else None}
    out = {'tz': TIMEZONE if _TZ is not None else 'server local time', 'week_starts': 'monday', 'at': iso(t),
           'cache_s': LIMITS_CACHE_S,
           'periods': {p: {'start': iso(pb[p][0]), 'resets': iso(pb[p][1])} for p in per},
           'approver': {**rolling(apr24, approver_cap(c)), **apr},
           'advisor': {**rolling(adv24, ADVISOR_DAILY_CAP), **adv},
           'jobs': {p: {'started': len(started[p]), 'done': done[p], 'failed': failed[p]} for p in per},
           'worker': {'name': WORKER_PC, 'job_hours': {p: round(hours[p], 2) for p in per}, 'rate_limit_hits': hits,
                      'last_hit': iso(last_hit) if last_hit else None, 'limited_until': limited,
                      'slots_total': sl.get('total'),
                      'back_off_cleared': iso(back_off_end) if back_off_end and back_off_end <= t and not limited else None,
                      'subscription': None, 'subscription_note': LIMITS_SUBSCRIPTION,
                      'by_path': _limits_by_path(c, ref_hours, per)},
           'console': None}
    # 1.26: tokens per worker per day (the owner's days, oldest first; 30 of them, the card shows the last 7 and all
    # 30) and the jobs whose context crossed each threshold today. From the rollup tables, kept as records arrive.
    keys = [day_key(pb['day'][0] - k * 86400 + 43200) for k in range(29, -1, -1)]
    lo, hi = ctx_thresholds(c)
    out['tokens'] = {'days': keys, 'by_worker': tokens.days_view(c, keys), 'split': ['fresh', 'cache_read', 'out'],
                     'crossed_today': tokens.crossed_since(c, pb['day'][0], lo, hi), 'compact_pct': lo, 'critical_pct': hi,
                     'keep_days': tokens.KEEP_DAYS}
    if CONSOLE_ON:
        out['console'] = {'usd': {p: round(usd[p], 4) for p in per}, 'eval_usd': {p: round(ev_usd[p], 4) for p in per},
                          'cap_day_usd': console_cap(c), 'cap_setting_usd': console_cap_setting(c)}
        if EVALS_ON:
            try:
                out['console']['eval_cap_day_usd'] = float(get_setting(c, 'eval_daily_usd', evals.DEFAULTS['eval_daily_usd']))
            except (TypeError, ValueError):
                pass
    return out


def _limits_by_path(c, ref_hours, per):
    """1.34, the panel's Subscription view: the worker PC's jobs, job-hours and tokens per period, split by the path of
    each job's latest run (jobs.api: credit | subscription; 'unknown' = no report, a job from before 1.21). A job
    counts whole under its latest path, and its tokens are the job's whole total (job_ctx), in every period it ran
    in. What the plan itself has left is not reported by Claude Code and is not estimated here."""
    out = {k: {'jobs': {p: 0 for p in per}, 'hours': {p: 0.0 for p in per}, 'tokens': {p: [0, 0, 0] for p in per}}
           for k in ('subscription', 'credit', 'local', 'unknown')}       # 1.40: local, the selfhosted runs (free)
    ids, seen = [int(r) for r in ref_hours if str(r).isdigit()], set()
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        q = ','.join('?' * len(part))
        tok = {r['job_id']: (r['tin'] + r['tcw'], r['tcr'], r['tout'])
               for r in c.execute(f'SELECT job_id, tin, tcw, tcr, tout FROM job_ctx WHERE job_id IN ({q})', part)}
        for r in c.execute(f'SELECT * FROM jobs WHERE id IN ({q})', part):
            seen.add(str(r['id']))
            a = job_api(r)
            o = out[a['path'] if a and a.get('path') in ('subscription', 'credit', 'local') else 'unknown']
            h = ref_hours.get(str(r['id'])) or {}
            for p in per:
                if h.get(p):
                    o['jobs'][p] += 1
                    o['hours'][p] += h[p]
                    for n, v in enumerate(tok.get(r['id'], (0, 0, 0))):
                        o['tokens'][p][n] += v
    for ref, h in ref_hours.items():                 # a ref with no jobs row (or not a job id): no path known
        if str(ref) not in seen:
            for p in per:
                if h.get(p):
                    out['unknown']['jobs'][p] += 1
                    out['unknown']['hours'][p] += h[p]
    for o in out.values():
        o['hours'] = {p: round(v, 2) for p, v in o['hours'].items()}
    return out


def usage_by_day(c, days=14):
    """1.25, before / after numbers for the model floor and the tiers: per day in the owner's zone (oldest first),
    the worker PC's Claude Code job-hours (claim to end event, as the Limits card counts them, capped per run), its
    rate-limit hits (job.rate_limited), jobs started / done / failed, job-hours per tier (from the claim event; '-' =
    claimed before 1.25), and the console key's spend split into router, evals and the rest (1.43: batch_usd, the part
    of it that ran on the Message Batches API). Read only."""
    days = max(1, min(90, int(days)))
    t = now()
    starts = []
    d0 = day_start(t)
    for i in range(days - 1, -1, -1):
        s = day_start(d0 - i * 86400 + 3600)            # DST-safe: an hour into the day, back to its midnight
        starts.append(s)
    ends = starts[1:] + [d0 + 86400 + 7200]
    ends[-1] = day_start(ends[-1])
    out = [{'day': datetime.fromtimestamp(s, _TZ).strftime('%Y-%m-%d') if _TZ is not None else time.strftime('%Y-%m-%d', time.localtime(s)),
            'job_hours': 0.0, 'rate_limit_hits': 0, 'started': 0, 'done': 0, 'failed': 0, 'tier_hours': {},
            'router_usd': 0.0, 'eval_usd': 0.0, 'console_usd': 0.0, 'batch_usd': 0.0} for s in starts]

    def idx(x):
        for i, (a, b) in enumerate(zip(starts, ends)):
            if a <= x < b:
                return i
        return None

    def add_run(a, b, tier):
        for i, (s, e) in enumerate(zip(starts, ends)):
            lo, hi = max(a, s), min(b, e, t)
            if hi > lo:
                h = (hi - lo) / 3600.0
                out[i]['job_hours'] += h
                out[i]['tier_hours'][tier] = out[i]['tier_hours'].get(tier, 0.0) + h
    open_run = {}
    kinds = ('console.spend', 'job.claimed') + LIMITS_END_KINDS
    for r in c.execute(f"SELECT created, kind, ref, body FROM events WHERE created >= ? AND kind IN "
                       f"({','.join('?' * len(kinds))}) ORDER BY seq", (starts[0] - LIMITS_RUN_CAP_S, *kinds)):
        x, k, ref = r['created'], r['kind'], r['ref']
        try:
            b = json.loads(r['body'] or '{}')
        except ValueError:
            b = {}
        b = b if isinstance(b, dict) else {}
        i = idx(x)
        if k == 'console.spend':
            if i is not None:
                v = float(b.get('usd') or 0) if isinstance(b.get('usd'), (int, float)) else 0.0
                out[i]['router_usd' if b.get('router') == 1 else 'eval_usd' if b.get('eval') == 1 else 'console_usd'] += v
                if b.get('batch') == 1:                 # 1.43: of which on the Message Batches API (already at 50%)
                    out[i]['batch_usd'] += v
            continue
        if k == 'job.claimed':
            if ref in open_run:
                a, tier = open_run.pop(ref)
                add_run(a, min(x, a + LIMITS_RUN_CAP_S), tier)
            if b.get('worker') == WORKER_PC:
                open_run[ref] = (x, str(b.get('tier') or '-'))
                if i is not None:
                    out[i]['started'] += 1
            continue
        if ref in open_run:
            a, tier = open_run.pop(ref)
            add_run(a, min(x, a + LIMITS_RUN_CAP_S), tier)
        if i is None:
            continue
        if k == 'job.done':
            out[i]['done'] += 1
        elif k == 'job.failed':
            out[i]['failed'] += 1
        elif k == 'job.rate_limited':
            out[i]['rate_limit_hits'] += 1
    for a, tier in open_run.values():
        add_run(a, min(t, a + LIMITS_RUN_CAP_S), tier)
    for d in out:
        d['job_hours'] = round(d['job_hours'], 2)
        d['tier_hours'] = {k: round(v, 2) for k, v in sorted(d['tier_hours'].items())}
        for k in ('router_usd', 'eval_usd', 'console_usd', 'batch_usd'):
            d[k] = round(d[k], 4)
    return out


def usage_table(rows):
    lines = ['day        | job-hours | rate-limit hits | started/done/failed | tier hours | router $ | evals $ | console $ | of which batch $']
    for d in rows:
        th = ', '.join(f'{k} {v:g}' for k, v in d['tier_hours'].items()) or '-'
        lines.append(f"{d['day']} | {d['job_hours']:9.2f} | {d['rate_limit_hits']:15d} | "
                     f"{d['started']}/{d['done']}/{d['failed']:<13} | {th} | {d['router_usd']:.2f} | {d['eval_usd']:.2f} | "
                     f"{d['console_usd']:.2f} | {d.get('batch_usd', 0.0):.2f}")
    return '\n'.join(lines)
