# PW Hub: the auto-advisor (clarifying questions, options, never-lists) and the settings table (get_setting, set_setting).
# Part of hub.py, split by concern so a job can lock the file it touches. Not a module of its
# own: hub.py runs this file inside its own namespace, in order (see the loader after the configuration), so every
# name here is hub.<name> and every other part's names are in scope. Import hub, never this file.
# ruff: noqa: F821  the other parts' names are defined at run time, in the one namespace

# ---------------------------------------------------------------- auto-advisor (1.6)
# When a job on the worker PC stops with NEEDS_HUMAN on a clarifying question (pick an option, confirm an
# approach, which of two designs), the worker runs an advisor (`claude -p` with no tools at all) on
# the job's goal, question, output and thread, plus the owner's standing preferences. A high-confidence
# answer to a plain clarifying question becomes the job's answer ("Auto-answer (advisor): …"), the
# job goes back in the queue and the owner gets an ntfy push with an Override link. Everything else waits
# for them exactly as before: gates (the pre-run approval, binding skills, infra-gate, rate-limit
# parks), anything that spends, deletes, touches credentials, cuts over production, contacts people
# or touches someone else's systems, low-confidence answers, a third question in a row on one job,
# more than ADVISOR_DAILY_CAP answers in 24 h, or the kill switch (setting auto_advisor = off).
ADVISOR_PREFIX = 'Auto-answer (advisor):'
ADVISOR_DAILY_CAP = 20
ADVISOR_MAX_STREAK = 2          # advisor answers in a row on one job; the next question goes to the owner
ADVISOR_TIMEOUT_S = 20 * 60     # a question nobody advised within this goes to the owner
# The owner's standing preferences the advisor answers by: advisor.preferences in hub-config.json (a list of lines, or
# one text; {OWNER} / {WORKER_PC} / {INFRA_HOST} placeholders are filled). Without it, a short neutral set.
ADVISOR_PREFERENCES_DEFAULT = [
    "Take the option the job itself recommends, when it names one, and proceed.",
    'Never pick an option that sends messages to people, spends money, deletes data or changes infrastructure: '
    'those go to {OWNER}.',
    "Keep the work inside the job's locks and its approved goal.",
]


def _advisor_preferences(v):
    if isinstance(v, str):
        v = [v]
    lines = [str(x) for x in v if str(x).strip()] if isinstance(v, (list, tuple)) else []
    return [hubconf.owner_text(x) for x in (lines or ADVISOR_PREFERENCES_DEFAULT)]


ADVISOR_PREFERENCES = _advisor_preferences(hubconf.get('advisor.preferences'))
# what advise_claim tells the advisor it never decides (filled once here, from the modules that are on)
ADVISOR_NEVER_TOPICS = [
    (f'infra-gate jobs ({GATE_SHORT}) and any pre-run "approve the goal" gate' if GATE_ON else
     'any pre-run "approve the goal" gate'),
    'anything that spends money, deletes data, rotates or shares credentials, cuts over a production service '
    + ('beyond their standing auto-merge rule, ' if GH_AUTOMERGE else '') + 'contacts other people (email'
    + ((', message desk proposals' + (f' to {PEOPLE_EXAMPLE}' if PEOPLE_EXAMPLE else '')) if EXCHANGE_ON else '') + ') or touches '
    "someone else's systems",
    'a new change to a server, a service or production (beyond opening a PR' + (' the auto-merger merges' if GH_AUTOMERGE else '') + ')',
    'anything you are not confident about']
# Topics the advisor never decides, matched on the question (and on the advisor's answer). Broad on
# the allowlist below is how this job narrowed it).
# Names in the never-lists come from config (people.names, infra.provider_words), compiled once here.
_PEOPLE = [re.escape(str(x).strip().lower()) for x in (hubconf.get('people.names') or []) if str(x).strip()]
_PROVIDERS = [re.escape(str(x).strip().lower()) for x in (hubconf.get('infra.provider_words') or []) if str(x).strip()]
_P_BAR = ''.join(x + '|' for x in _PEOPLE)                    # name|name|
_P_B = ''.join(x + r'\b|' for x in _PEOPLE)                   # one "name" + word boundary per name
_P_POSS = ''.join(x + r"\b|" + x + "'s|" for x in _PEOPLE)    # the name, or the name + possessive
_PV_BAR = ''.join(x + '|' for x in _PROVIDERS)
_PV_SP = ''.join(x + r'\s+|' for x in _PROVIDERS)
_OWNER_RX = re.escape(OWNER.lower())
_HOST_ALT = (re.escape(INFRA_HOST.lower()) + '|') if INFRA_HOST.lower() != 'server' else ''
# advisor.never_path_extra: ' | /path' alternatives); none by default
_VAULT_ALT = str(hubconf.get('advisor.never_vault_extra') or '')
_VAULT_PATH = str(hubconf.get('advisor.never_path_extra') or '')
ADVISOR_NEVER = re.compile(r'''(?ix)
    \b(spend\w*|pay\w*|purchas\w*|buy\w*|bought|billing|bill(s|ed)?|invoic\w*|subscri\w*|refund\w*|charg\w*|budget\w*|pric\w*|cost\w*|paid|licen[cs]\w*|plan\s+upgrade|upgrade\s+(the\s+)?plan)\b | [$€£]\s?\d
  | \b(delet\w*|drop\w*|truncat\w*|purg\w*|wip(e|es|ed|ing)|eras\w*|destroy\w*|rm\s+-r\w*|remov\w*\s+(the\s+)?(old\s+)?(data|database|db|records?|rows?|backups?|users?|accounts?|tables?|files?|branch(es)?))\b
  | \b(credential\w*|password\w*|passphrase\w*|secrets?|api[\s_-]?keys?|keys?|tokens?|private\s+keys?|ssh\s+keys?|rotat\w*|2fa|mfa|oauth|\.env|cert(s|ificates?)?)\b
  | \b(@@VAULT@@(private|personal|media|@@OWNER@@'?s|their|my|your|our)\s+(media\s+)?vault
        |vault'?s?\s+(passphrase|password|passcode)|unlock\w*\s+(the\s+|your\s+|their\s+)?(\w+\s+){0,2}vault)\b
  | /vault(?![\w-])@@VAULT_PATH@@
  | \b(cut\s?overs?|go(es|ing)?[\s-]live|switch\w*\s+production|downtime|maintenance\s+window|merg\w*\s+(it\s+)?(myself|manually|to\s+main|into\s+main)|force[\s-]push\w*|push\w*\s+(-f\b|--force|to\s+main|directly|straight)|main\s+branch|deploy\w*|releas\w*|publish\w*|ship\s+it|migrat\w*|live\s+(db|database|site|server)|ssh|@@HOST@@server)\b
  | \b(email\w*|e-mail\w*|mail\w*\s+(them|her|them|the)|messag\w*|contact\w*|reach\w*\s+out|call\w*\s+(them|her|them)|text\w*\s+(them|her|them)|exchange\s+proposal\w*|propos\w*\s+to|@@PEOPLE@@customers?|clients?|invit\w*|announc\w*|post\w*\s+(to|on)|notify\w*|newsletter\w*|slack|whatsapp|sms|tweet\w*)\b
  | \b(dns|@@PROVIDERS@@nameservers?|firewall\w*|ufw|infra-gate|port\s+forward\w*|open\w*\s+(a\s+)?ports?)\b
  | \b(caddy|vhosts?|systemd|systemctl|docker|containers?|restart\w*|reload\w*|reboot\w*|production|prod|crontab|services?\s+(down|off|stop))\b
  | \b(main|origin|reset\s+--hard|rewrit\w*\s+(the\s+)?history|branch\s+-D|unlink\w*|kill\w*|chmod|chown|sudo|apt|apt-get|winget|upgrad\w*|uninstall\w*|comment\w*\s+on|permissions?)\b
  | \b(someone\s+else'?s|third[\s-]party|(their|their|her)\s+(\w+\s+)?(servers?|systems?|accounts?|repos?|repositor\w+|issues?|prs?|pull\s+requests?|projects?|sites?)|github\s+issues?|other\s+people'?s|not\s+(@@OWNER@@'?s|ours)|upstream|vendor\w*|fork\w*)\b
'''.replace('@@VAULT@@', _VAULT_ALT).replace('@@VAULT_PATH@@', _VAULT_PATH).replace('@@OWNER@@', _OWNER_RX)
    .replace('@@HOST@@', _HOST_ALT).replace('@@PEOPLE@@', _P_BAR).replace('@@PROVIDERS@@', _PV_BAR))


# known public collection: an allowlist, today only one public collection (no name is guessed from capitals or
# The allowlist comes from config (advisor.public_vaults: regexes, one per collection name); none by default.
_PUBLIC_VAULTS = [str(x) for x in (hubconf.get('advisor.public_vaults') or []) if str(x).strip()]
PUBLIC_VAULTS = re.compile(r'(?i)(?<![a-z0-9])' + (_PUBLIC_VAULTS[0] if len(_PUBLIC_VAULTS) == 1 else
                                                   '(?:' + '|'.join(_PUBLIC_VAULTS) + ')') + r'\b'
                           if _PUBLIC_VAULTS else r'(?!x)x')


def vault_hit(t):
    """"""
    m = re.search(r'(?i)\bvaults?\b', PUBLIC_VAULTS.sub(' public-collection ', t))
    return m.group(0) if m else None


def never_hit(text):
    """The never-list over NFKC-normalised text. Any non-ASCII character other than plain punctuation, symbols and
    spaces counts as a hit: look-alike letters (a Cyrillic е) and invisible ones (zero-width space, soft hyphen,
    word joiner, BOM: categories Cf/Mn/Co/Cn) could otherwise slip a word past it. A false hit only means the owner
    answers it themselves."""
    t = unicodedata.normalize('NFKC', text or '')
    st = t.replace('\u2019', "'").replace('\u2018', "'")
    m = ADVISOR_NEVER.search(st)
    if m:
        return m.group(0).strip()[:40]
    v = vault_hit(st)
    if v:
        return v
    for ch in t:
        if ord(ch) > 127 and unicodedata.category(ch)[0] not in 'PSZ':
            return f'non-ASCII character U+{ord(ch):04X}'
    return None
FUSE_MARK = '[token fuse]'      # 1.37: the worker starts a fuse question with it; the advisor leaves those to the owner
ADVISOR_NOT_QUESTIONS = re.compile(r'(?i)signed out|/login|not merged|hasn.t merged|haven.t merged|wait(ing)? (for|until)|blocked on|depends on job')


def get_setting(c, k, default=None):
    r = c.execute('SELECT v FROM settings WHERE k = ?', (k,)).fetchone()
    return r['v'] if r else default


# a tuple lists the allowed values; a (lo, hi) range of floats is a number (US dollars for console_daily_usd)
SETTINGS = {'auto_advisor': ('on', 'off'), 'auto_approve': ('on', 'off'), 'console_handoff': ('on', 'off'),
            'console_daily_usd': (0.0, 500.0), 'auto_approve_cap': (0.0, 200.0),   # 1.12: approvals per 24 h
            'role_router': ('on', 'off'), 'checker_reserve': (0.0, 4.0),      # 1.16: role routing; slots kept for checkers
            # 1.17, downtime evals: the switch, the day's eval budget, what must be left at eval_after, and when (HH:MM)
            'eval_on': ('on', 'off'), 'eval_daily_usd': (0.0, 50.0), 'eval_min_left_usd': (0.0, 500.0),
            'eval_after': evals.AFTER_RE,
            # 1.20, the reconciler: off / report / continue, and its thresholds (minutes, a count, hours)
            'reconcile': reconcile.MODES, **reconcile.RANGES,
            # 1.22, the credit ledger: the monthly grant, a Console reading (balance, when, expiry, next grant; post one
            # with credit_reading), the reserve never planned, and credit_first (the worker's hub-side switch)
            # tier's monthly limit and what it had used at the reading are kept apart from it (credit_status)
            'credit_monthly_usd': (0.0, 10000.0), 'credit_balance_usd': (-10000.0, 10000.0), 'credit_reserve_usd': (0.0, 100.0),
            'credit_tier_limit_usd': (0.0, 100000.0), 'credit_tier_used_usd': (0.0, 100000.0),
            'credit_first': ('on', 'off'), **dict.fromkeys(('credit_balance_at', 'credit_expires_at', 'credit_next_grant_at'),
                                                           lambda v: _credit_time_setting(v)),
            'credit_models': lambda v: _credit_models_setting(v),      # the credit's model allowlist (as api_models)
            # 1.26: context % (of the model's window) at which a job needs compaction (amber) / is critical (red)
            'context_compact_pct': (1.0, 99.0), 'context_critical_pct': (2.0, 100.0),
            # 1.37, the token fuse (tokens a job's session may use: wrap-up request, then stop and ask) and the absolute
            # context at which Claude Code compacts a job (0: Claude Code's own point); whole numbers of tokens
            'token_fuse_soft': (100000.0, 1e9), 'token_fuse_hard': (100000.0, 1e9), 'autocompact_tokens': (0.0, 1000000.0),
            # the fuse stops of one job the hub approves itself before the owner is asked (fuse_auto; 0: always ask)
            'token_fuse_auto': (0.0, 10.0),
            # 1.25, the model floor and the deciders: a model or effort below the floor is refused here, never stored
            'router_llm': ('on', 'off'), 'router_model': lambda v: _model_setting(v), 'router_daily_usd': (0.0, 50.0),
            'router_subscription': ('on', 'off'),     # 1.30: the router's reasoning on the worker PC's subscription
            'decider_model': lambda v: _model_setting(v), 'model_floor': lambda v: _model_setting(v),
            'model_floor_effort': lambda v: _floor_effort_setting(v),
            # 1.40, the local model (Selfhosted on the worker PC's Ollama): the roles trigger (c) may move to it (never
            # an editing role), the tag, the context, the wall clock (seconds) and the step cap a claimed job carries
            'selfhosted_auto_roles': lambda v: _auto_roles_setting(v), 'selfhosted_tag': lambda v: _tag_setting(v),
            'selfhosted_num_ctx': (2048.0, 1048576.0), 'selfhosted_wall_s': (60.0, 86400.0),
            'selfhosted_max_steps': (1.0, 5000.0),
            'selfhosted_parked': ('on', 'off')}
SETTING_LABELS = {'credit_models': 'model ids, x-* a prefix', 'router_model': 'a model id at or above the floor',
                  'decider_model': 'a model id at or above the floor', 'model_floor': 'a model id at or above the floor',
                  'model_floor_effort': 'medium|high|xhigh|max', 'selfhosted_auto_roles': 'role names, comma list',
                  'selfhosted_tag': 'an Ollama model tag', 'selfhosted_parked': 'on|off'}
FUSE_DEFAULTS = {'token_fuse_soft': 2_000_000, 'token_fuse_hard': 5_000_000, 'autocompact_tokens': 120_000}   # 1.37
CHECKER_RESERVE = 1        # default: with 4+ slots, one slot waits for a verifier / security-reviewer job


def checker_reserve(c):
    try:
        return max(0, min(4, int(float(get_setting(c, 'checker_reserve', CHECKER_RESERVE)))))
    except (TypeError, ValueError):
        return CHECKER_RESERVE


def ctx_thresholds(c):
    """(context_compact_pct, context_critical_pct) as numbers, the defaults when unset or unreadable (1.26)."""
    out = []
    for k, d in (('context_compact_pct', tokens.DEFAULT_COMPACT_PCT), ('context_critical_pct', tokens.DEFAULT_CRITICAL_PCT)):
        try:
            v = float(get_setting(c, k, d))
            out.append(v if v == v and 0 < v <= 100 else d)  # noqa: PLR0124  NaN guard
        except (TypeError, ValueError):
            out.append(d)
    return (out[0], out[1]) if out[0] < out[1] else (tokens.DEFAULT_COMPACT_PCT, tokens.DEFAULT_CRITICAL_PCT)


def fuse_limits(c):
    """1.37 (the owner, "2M and 5M are more sensible"): {soft, hard, autocompact} in tokens. soft: the worker
    asks the job once to wrap up, write its hand-off and ask how to go on; hard: the worker stops the session and the
    job waits for the owner; autocompact: the context at which Claude Code compacts a job (0: Claude Code's own point).
    The fuse never passes, approves or merges anything. Defaults when unset or unreadable; soft stays below hard."""
    out = {}
    for k, d in FUSE_DEFAULTS.items():
        try:
            v = int(float(get_setting(c, k, d)))
        except (TypeError, ValueError, OverflowError):
            v = d
        out[k] = v if SETTINGS[k][0] <= v <= SETTINGS[k][1] else d
    if out['token_fuse_soft'] >= out['token_fuse_hard']:
        out['token_fuse_soft'], out['token_fuse_hard'] = FUSE_DEFAULTS['token_fuse_soft'], FUSE_DEFAULTS['token_fuse_hard']
    if 0 < out['autocompact_tokens'] < 100_000:        # Claude Code's --autocompact takes 100k-1M
        out['autocompact_tokens'] = 100_000
    return {'soft': out['token_fuse_soft'], 'hard': out['token_fuse_hard'], 'autocompact': out['autocompact_tokens']}


def fuse_order(c, body):
    """The order a settings/set body is applied in: a raised hard line first, else the soft line first, so moving both
    lines in one save (up or down) never meets the soft < hard check halfway."""
    try:
        up = float(body.get('token_fuse_hard')) > fuse_limits(c)['hard']
    except (TypeError, ValueError):
        up = False
    first = 'token_fuse_hard' if up else 'token_fuse_soft'
    return sorted(body, key=lambda k: 0 if k == first else 1)


def ctx_status(c):
    """The thresholds as the panel, the settings endpoint and the claims show them."""
    lo, hi = ctx_thresholds(c)
    return {'compact_pct': lo, 'critical_pct': hi, 'default_window': tokens.DEFAULT_WINDOW,
            'changed': {'compact': get_setting_row(c, 'context_compact_pct'),
                        'critical': get_setting_row(c, 'context_critical_pct')},
            'fuse': dict(fuse_limits(c), changed={k: get_setting_row(c, k) for k in FUSE_DEFAULTS})}   # 1.37


def _setting_check(k, v):
    """The value set_setting would store for k, or Refused."""
    allowed = SETTINGS.get(k)
    if callable(allowed) and not isinstance(allowed, re.Pattern):      # 1.22: a parser (credit times) that may refuse
        v = allowed(v)
    elif isinstance(allowed, re.Pattern):
        if not allowed.fullmatch(str(v)):
            raise Refused(f'{k}: a time of day as HH:MM (24 h)')
    elif allowed and isinstance(allowed[0], float):
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = None
        if f is None or not (allowed[0] <= f <= allowed[1]) or f != f:  # noqa: PLR0124  NaN guard: NaN is the only float not equal to itself
            raise Refused(f'{k}: a number from {allowed[0]:g} to {allowed[1]:g}')
        whole = (k in reconcile.INTEGER or k in FUSE_DEFAULTS or k == 'token_fuse_auto'     # 1.37: tokens are whole numbers too
                 or k in ('selfhosted_num_ctx', 'selfhosted_wall_s', 'selfhosted_max_steps'))   # 1.40
        if whole and f != int(f):      # a count (1.20): 1.5 continuations is no setting
            raise Refused(f'{k}: a whole number from {allowed[0]:g} to {allowed[1]:g}')
        if k == 'autocompact_tokens' and 0 < f < 100000:
            raise Refused('autocompact_tokens: 0 (Claude Code decides) or 100000 to 1000000 (the range of Claude Code --autocompact)')
        v = str(int(f)) if whole else f'{f:g}'
    elif not allowed or v not in allowed:
        raise Refused('settings: ' + ', '.join(f"{a} ({'HH:MM' if isinstance(b, re.Pattern) else SETTING_LABELS.get(a, 'ISO time') if callable(b) else '/'.join(b) if isinstance(b[0], str) else f'{b[0]:g}..{b[1]:g}'})"
                                               for a, b in SETTINGS.items()))
    return v


def set_setting(c, actor, k, v, sweep=True):
    """sweep=False (credit_reading): write without the console sweep; the caller sweeps once when it is done."""
    v = _setting_check(k, v)
    if k in ('context_compact_pct', 'context_critical_pct'):     # 1.26: compact stays below critical
        lo, hi = ctx_thresholds(c)
        lo, hi = (float(v), hi) if k == 'context_compact_pct' else (lo, float(v))
        if lo >= hi:
            raise Refused('context_compact_pct must stay below context_critical_pct '
                          f'(they would be {lo:g} and {hi:g})')
    if k in ('token_fuse_soft', 'token_fuse_hard'):     # 1.37: the wrap-up line stays below the stop line
        fl = fuse_limits(c)
        lo, hi = (int(v), fl['hard']) if k == 'token_fuse_soft' else (fl['soft'], int(v))
        if lo >= hi:
            raise Refused(f'token_fuse_soft must stay below token_fuse_hard (they would be {lo} and {hi})')
    if k == 'selfhosted_auto_roles':
        for n in [x for x in v.split(',') if x and x != 'none']:
            okl, why = local_ok(c, n)
            if not okl:
                raise Refused(f'selfhosted_auto_roles: {why}')
    c.execute('INSERT INTO settings(k, v, updated, by) VALUES(?,?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, '
              'updated=excluded.updated, by=excluded.by', (k, v, now(), actor))
    emit(c, actor, 'setting.changed', k, {'value': v})
    if k == 'auto_advisor' and v == 'off':
        advisor_sweep(c)           # anything still with the advisor goes to the owner now
    if k == 'auto_approve' and v == 'off':
        approver_sweep(c)          # gates still with the reviewer go to the owner now
    if sweep and k.startswith(('console_', 'credit_')):
        console_sweep(c)           # handoff off or a lower cap: jobs the console hasn't started go back to their own routing


def advisor_on(c):
    return get_setting(c, 'auto_advisor', AUTO_ADVISOR_DEFAULT) == 'on'   # until switched: hubconf settings_defaults


def advisor_today(c):
    return c.execute("SELECT COUNT(*) n FROM events WHERE kind='job.auto_answered' AND created > ?",
                     (now() - 86400,)).fetchone()['n']


def advisor_status(c):
    pend = c.execute("SELECT COUNT(*) n FROM jobs WHERE status='needs_human' AND advice_state IN ('pending','advising')").fetchone()['n']
    return {'on': advisor_on(c), 'today': advisor_today(c), 'cap': ADVISOR_DAILY_CAP, 'pending': pend,
            'max_streak': ADVISOR_MAX_STREAK, 'changed': get_setting_row(c, 'auto_advisor')}


def get_setting_row(c, k):
    r = c.execute('SELECT * FROM settings WHERE k = ?', (k,)).fetchone()
    return {'value': r['v'], 'at': iso(r['updated']), 'by': r['by']} if r else None


def question_text(first_line, output):
    """The question a job stopped on: its NEEDS_HUMAN line plus the rest of its reply (options, context)."""
    out = (output or '').strip()
    if out.startswith('NEEDS_HUMAN:'):
        rest = out.split('\n', 1)[1].strip() if '\n' in out else ''
        out = (first_line or '').strip() + ('\n' + rest if rest else '')
    elif first_line and first_line.strip() not in out:
        out = first_line.strip() + ('\n' + out if out else '')
    if len(out) > 6000:      # 1.15: head and tail: the options and RECOMMENDED: line come last
        out = out[:3900] + '\n[…]\n' + out[-2000:]
    return out or None


_OPT_LINE = re.compile(r'^\s*(?:[-*•]\s*)?(?:\*\*)?(?:option\s+)?\(?([A-Fa-f]|[1-6])[).:\]]\s*(?:\*\*)?\s*(.{2,300})$', re.I)
_OPT_NAMED = re.compile(r'^\s*(?:[-*•]\s*)?(?:\*\*)?option\s+([A-Fa-f1-6])\b\s*(?:\*\*)?\s*[-–—:.)]?\s*(?:\*\*)?\s*(.{2,300})$', re.I)
_OPT_INLINE = re.compile(r'\(([a-fA-F1-6])\)\s*(.+?)(?=\s*(?:[,;]\s*)?(?:\bor\s+)?\([a-fA-F1-6]\)|[?.]?\s*$)')
_LABELS = ('abcdef', '123456')


_LINE_MAX = 400                 # 1.15: every line is cut to this before any pattern runs (no slow-regex stalls)


def _plain(line):
    """A line without markdown emphasis or heading marks, spaces collapsed: what the markers are matched on."""
    return ' '.join(re.sub(r'[*_`#]+', ' ', line[:_LINE_MAX]).split())


_OPT_MARK = re.compile(r'(?i)^(?:[-•] )?options(?: to (?:choose|pick) from)?(?: ?\([^)]{0,40}\))? ?(?::(.*))?$')
_REC_LINE = re.compile(r'^(?:[-•] )?RECOMMENDED ?: ?(.{1,300})$')
_REC_ANY = re.compile(r'(?i)^(?:[-•] )?recommend(?:ed|ation) ?:')


def _seq(items):
    if not 2 <= len(items) <= 6:
        return None
    labs = ''.join(k.lower() for k, _ in items)
    return items if any(L.startswith(labs) for L in _LABELS) else None


def _indent(line):
    return len(line) - len(line.lstrip())


def parse_options(text):
    """Options a question offers, as ['A: use X', 'B: use Y']. 1.15: only a list the job MARKED: a line `OPTIONS:`
    (`**Options:**`, `## Options`, `Options (pick one):`) with labelled lines A) / 1. / Option B: … starting right under
    it, or an inline '(a) … or (b) …' on or right under the marker line. Lines indented under an option belong to it;
    the list ends at the first unindented line that is not an option, a second list, or the RECOMMENDED: line. Needs
    I'd do" steps showed as five buttons. [] when it offers none."""
    if not text:
        return []
    lines = [x[:_LINE_MAX] for x in text.splitlines()]
    marks = [i for i, x in enumerate(lines) if _OPT_MARK.match(_plain(x))]
    if not marks:
        return []
    start = marks[-1]                    # the last marked list in the reply is the question's
    rest = (_OPT_MARK.match(_plain(lines[start])).group(1) or '').strip()
    after = lines[start + 1:]
    nxt = next((x for x in after if x.strip()), '')
    if rest and (_OPT_NAMED.match(rest) or _OPT_LINE.match(rest)) and not _OPT_INLINE.search(rest):
        after = [rest] + after           # "OPTIONS: A) use X" with B) on the next line
    for cand in (rest, nxt):
        items = _seq([(g.group(1), g.group(2).strip()) for g in _OPT_INLINE.finditer(cand)]) if cand else None
        if items:
            return [f'{k.upper()}: {v[:200]}' for k, v in items]
    found, ind0 = [], None
    for line in after:
        if not line.strip():
            continue                     # blank lines between options are fine
        if _REC_ANY.match(_plain(line)):
            break
        m = _OPT_NAMED.match(line) or _OPT_LINE.match(line)
        if ind0 is None:
            if not m:
                return []                # the list must start right under OPTIONS:
            ind0 = _indent(line)
        if m and _indent(line) <= ind0:
            k, v = m.group(1), m.group(2).strip().strip('*').strip()
            if k.lower() in ('a', '1') and found:
                break                    # a second list after the options is not one of them
            found.append((k, v))
        elif _indent(line) > ind0:
            k, v = found[-1]             # a wrapped line or a sub-step of this option
            found[-1] = (k, f'{v} {line.strip()}'[:300])
        else:
            break                        # "Plan:", "Which do you prefer?": unindented text ends the options
    items = _seq(found)
    return [f'{k.upper()}: {v[:200]}' for k, v in items] if items else []


def legacy_choices(text):
    """The pre-1.15 guess at options (any labelled list under a question that reads like a choice). Not shown as
    buttons any more; only used so a bare Approve with no recommendation is still refused where 1.14 refused it."""
    lines = [x[:_LINE_MAX] for x in (text or '').splitlines()]
    nb = [x for x in lines if x.strip()]
    head = nb[0] + '\n' + nb[-1] if nb else ''
    if not re.search(r'(?i)\b(which|or|options?|choose|pick|prefer|either)\b|\([a-f1-6]\)', head):
        return False
    found = []
    for line in lines:
        m = _OPT_NAMED.match(line) or _OPT_LINE.match(line)
        if m:
            if m.group(1).lower() in ('a', '1'):
                found = []
            found.append((m.group(1), m.group(2)))
    if any(_OPT_MARK.match(_plain(x)) for x in lines):
        return True              # 1.15: the job marked OPTIONS: but they didn't parse: still a choice, never a bare "approved"
    return bool(_seq(found)) or any(_seq([(g.group(1), g.group(2)) for g in _OPT_INLINE.finditer(x)]) for x in lines)


def parse_recommended(text, opts):
    """1.15: what the job said it recommends: its last `RECOMMENDED:` line (in capitals, as the worker's prompt asks).
    With options, only a label naming one of them counts and the stored value is that option's own text. Without
    options, a one-line answer, unless it is a bare label (its options didn't parse) or touches the never-list: a
    free-text recommendation is one click from being approved. None when there is no usable one: a bare Approve then
    works as before 1.15."""
    rec = None
    for line in (text or '').splitlines():
        if _REC_LINE.match(_plain(line)):
            # the value as the job wrote it (snake_case, file names): only the bullet, emphasis and prefix come off
            raw = line[:_LINE_MAX].strip()
            if len(raw) > 1 and raw[0] == raw[-1] == '`' and raw.count('`') == 2:
                raw = raw[1:-1].strip()          # the whole line in backticks, as the prompt shows it
            raw = re.sub(r'^[-•*_#`\s]*RECOMMENDED[*_`]*\s?:', '', raw).strip().strip('*').strip()
            if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in '`_' and raw.count(raw[0]) == 2:
                raw = raw[1:-1].strip()          # `B` or _B_, wrapped once
            if raw:
                rec = raw
    if not rec:
        return None
    if not opts:
        if re.fullmatch(r'(?i)(option )?\(?[a-f1-6]\)?[.:]?', rec) or never_hit(rec):
            return None
        return rec[:300]
    # "B", "(b)", "B: …", "B — …", "Option B because …", "B because …"; not "a rclone mount" (a word, not a label)
    m = re.match(r'(?i)^option \(?([a-f1-6])(?!\w)', rec) or \
        re.match(r'(?i)^\(?([a-f1-6])\)?(?=$|[:),\-–—]|\.(?!\d)| [:\-–—(]| \()', rec) or \
        re.match(r'^([A-F]) (?=(?:because|since|as|so|for|it|which)\b)', rec)
    if not m:
        return None
    return next((o for o in opts if o.split(':', 1)[0].upper() == m.group(1).upper()), None)


def job_options(r):
    try:
        v = json.loads(r['options'] or '[]')
        return [str(x) for x in v][:6] if isinstance(v, list) else []
    except (ValueError, TypeError, IndexError, KeyError):
        return []


def is_question(r):
    """needs_human because the job ASKED something (finish_job stored a question), not a gate."""
    return bool(r['question']) and not (r['human_reason'] or '').startswith(RATE_PARK)


def advisor_gate(c, r):
    """None if the advisor may answer this job's question now, else why not (logged on the event)."""
    if r['status'] != 'needs_human' or not is_question(r):
        return 'not a question a job asked'
    if r['worker'] != WORKER_PC:
        return f'only {WORKER_PC} jobs'
    if r['skill'] == 'infra-gate':
        return f'infra gates are {OWNER_POSS}'
    sk = c.execute('SELECT binding FROM skills WHERE name = ?', (r['skill'],)).fetchone()
    if not sk or sk['binding']:
        return f"skill {r['skill']} is binding (server or station work)"
    if not advisor_on(c):
        return 'auto_advisor is off'
    if advisor_today(c) >= ADVISOR_DAILY_CAP:
        return f'daily cap of {ADVISOR_DAILY_CAP} auto-answers reached'
    if (r['advisor_streak'] or 0) >= ADVISOR_MAX_STREAK:
        return f'{ADVISOR_MAX_STREAK} advisor answers in a row on this job'
    if ADVISOR_NOT_QUESTIONS.search(r['human_reason'] or ''):
        return 'waits on something, not a choice'
    if FUSE_MARK in (r['human_reason'] or ''):
        # 1.37: never the advisor's (no model answers it). The hub's own rule, fuse_auto, goes on first.
        return f'the token fuse asks {OWNER} how to go on'
    m = never_hit(advisor_scan_text(c, r))
    if m:
        return f'touches something only {OWNER} decides ({m!r})'
    return None


# ---------------------------------------------------------------- token fuse: the hub goes on twice by itself
# (the wrap-up question at the soft line, the worker's stop at the hard line) is answered by the hub with the option
# the question itself recommends, FUSE_AUTO times per job; the next stop of that job waits for the owner as before.
# A rule, not a model: no advisor run, no API call. Setting token_fuse_auto (0-10, default 2; 0: always ask).
FUSE_AUTO = 2
FUSE_AUTO_PREFIX = 'Auto-approved (token fuse):'
FUSE_AUTO_WAIT_S = 120      # before the job can be claimed again (see fuse_auto)
# The never-list reads "budget" as money and "tokens" as credentials, and every fuse option is made of those words
# ("a further budget of 2,000,000 tokens"). Only the fuse's own phrase is taken out before the scan, "budget of <N>
# tokens" and "<N> tokens": "rotate the API token" or "raise the Console budget" reach the never-list whole.
FUSE_OWN_WORDS = re.compile(r'(?i)(?:\bbudget\s+of\s+)?\b\d[\d,.]*\s*(?:m|k|million|thousand)?\s*tokens?\b')
# recommends narrowing its goal, or names a budget above the hard line ("continue with 900,000,000 tokens"), asks them.
FUSE_CONTINUE = re.compile(r'(?i)^\s*(?:[A-F][).:]\s*)?continue\b')
FUSE_BUDGETS = re.compile(r'(?i)(\d[\d,]*(?:\.\d+)?)\s*(m|million|k|thousand)?\s*tokens?\b')


def fuse_named_budget(text):
    """The largest token budget the text names (read the way the worker's fuse_budget reads one), or 0."""
    top = 0
    for m in FUSE_BUDGETS.finditer(str(text or '')):
        try:
            v = float(m.group(1).replace(',', ''))
        except ValueError:
            continue
        top = max(top, v * {'m': 1e6, 'million': 1e6, 'k': 1e3, 'thousand': 1e3}.get((m.group(2) or '').lower(), 1))
    return top


def fuse_auto_max(c):
    try:
        v = int(float(get_setting(c, 'token_fuse_auto', FUSE_AUTO)))
    except (TypeError, ValueError, OverflowError):
        return FUSE_AUTO
    return v if 0 <= v <= 10 else FUSE_AUTO


def fuse_auto_count(c, jid):
    """Fuse stops of this job the hub has approved itself (its job.fuse_auto events)."""
    return c.execute("SELECT COUNT(*) AS n FROM events WHERE kind = 'job.fuse_auto' AND ref = ?", (str(jid),)).fetchone()['n']


def fuse_auto(c, actor, r, fz):
    """The job just stopped on a fuse question (finish_job stored it): approve its recommended option and queue the job
    again, when the job has had fewer than token_fuse_auto such approvals. True when it did. It stays with the owner
    when the cap is reached, when the pick is not a "continue" option (a recommended narrowed goal or stop, or no
    "continue" at all), when it names a budget above token_fuse_hard, or when the question or an option touches the never-list (a narrowed goal can name anything).
    `fz` is the worker's own fuse report on this finish (job_fuse_report): the "[token fuse]" mark is text a job's
    session can write itself, so without the worker's report it is never taken for a fuse stop."""
    if r['status'] != 'needs_human' or FUSE_MARK not in (r['human_reason'] or ''):
        return False
    if actor == 'runner' or not fz or fz.get('state') not in ('wrapping', 'stopped'):
        return False
    cap, n = fuse_auto_max(c), fuse_auto_count(c, r['id'])
    if n >= cap:
        return False
    pick = r['recommended'] or next((o for o in job_options(r) if FUSE_CONTINUE.search(o)), None)
    # only a "continue" option, never a narrowed goal; and no budget above the hard line (the worker would take it)
    if not pick or not FUSE_CONTINUE.search(pick) or fuse_named_budget(pick) > fuse_limits(c)['hard']:
        return False
    # the question's line and every option are read too, not only the pick: one can say what another means. Not the
    # hand-off under them: it names the branch, main and the PR by its nature and would send every stop to the owner.
    if not pick or never_hit(FUSE_OWN_WORDS.sub(' ', '\n'.join([(r['human_reason'] or '').replace(FUSE_MARK, ' '),
                                                                 *job_options(r), pick]))):
        return False
    # the option's own words go back: the worker reads a fresh session's budget from them ("... 2,000,000 tokens")
    text = (f'{FUSE_AUTO_PREFIX} go on with the option you recommended: {pick[:300]} '
            f"(the hub's approval {n + 1} of {cap} for this job; after {cap}, {OWNER} decides)")
    # not_before: the worker reports the stop first and only then files the fresh session's resume record and keeps the
    # worktree; an owner's answer was always minutes later, this one is instant, so the job waits FUSE_AUTO_WAIT_S
    c.execute("UPDATE jobs SET status='queued', human_answer=?, human_reason=NULL, recommended=NULL, rate_requeues=0, "
              "not_before=?, updated=? WHERE id=?", (text, now() + FUSE_AUTO_WAIT_S, now(), r['id']))
    emit(c, actor, 'job.fuse_auto', r['id'], {'n': n + 1, 'of': cap, 'option': pick[:300],
                                             'question': (r['human_reason'] or '')[:300]})
    if r['thread_id']:
        add_entry(c, r['thread_id'], f"PW Hub job #{r['id']}: token fuse stop approved by the hub ({n + 1} of {cap}), not by "
                                     f"{OWNER}: {pick[:300]}", 'fuse-auto', f"fuse-auto:{r['id']}:{n + 1}")
    return True


def advisor_payload(c, r):
    """Exactly what the advisor run is given about the job (advise_claim sends this; the gate scans it)."""
    ctx = job_context(c, r)
    if ctx.get('thread'):
        # the thread's title only: its summary and notes are written by any connector client and cover the whole
        # sending them unscanned would let an option like "the first plan" point at something the gate never saw
        ctx['thread'] = {'title': ctx['thread'].get('title')}
    return {'id': r['id'], 'skill': r['skill'], 'goal': r['goal'][:8000], 'question': r['question'],
            'options': job_options(r), 'output': (r['output'] or '')[-8000:], 'streak': r['advisor_streak'] or 0}, ctx


def advisor_scan_text(c, r):
    """What the never-list must see: everything the advisor is given. Option text can point anywhere ("the first
    plan in the goal"), so the goal and the context are scanned even when the question offers options."""
    j, ctx = advisor_payload(c, r)
    return '\n'.join([r['human_reason'] or '', j['question'] or '', j['output'], '\n'.join(j['options']), j['goal'],
                      json.dumps(ctx, ensure_ascii=False)])


def advisor_escalate(c, actor, r, why):
    """Hand the question to the owner: the normal needs_human push goes out now."""
    c.execute("UPDATE jobs SET advice_state='escalated', advice_at=?, updated=? WHERE id=?", (now(), now(), r['id']))
    emit(c, actor, 'job.needs_human', r['id'], {'reason': (r['human_reason'] or '')[:300], 'advisor': 'escalated',
                                                'why': str(why)[:300]})


def advisor_sweep(c):
    """Questions the advisor didn't finish in time, or any still with it once the switch is off, go to the owner."""
    off = not advisor_on(c)
    for r in c.execute("SELECT * FROM jobs WHERE status='needs_human' AND advice_state IN ('pending','advising')").fetchall():
        if off:
            advisor_escalate(c, 'hub', r, 'auto_advisor switched off')
        elif (r['advice_at'] or 0) < now() - ADVISOR_TIMEOUT_S:
            advisor_escalate(c, 'hub', r, f'no advisor answer within {ADVISOR_TIMEOUT_S // 60} minutes')


def advise_claim(c, who):
    """The oldest question waiting for the advisor, marked 'advising' for this client, with what the advisor needs.
    1.9: a question from a console agent's sub-job goes to the console worker (it logs the answer in the parent's
    conversation); the worker PC's advisor takes those only if the console hasn't within CONSOLE_ADVISE_GRACE_S."""
    if who not in ADVISOR_CLIENTS:
        raise Refused('only the reviewer worker or the console agent answers questions for the advisor')
    advisor_sweep(c)
    console = who in CONSOLE_CLIENTS
    if console and (credit_stopped(c) or console_spent_today(c) >= console_cap(c)):
        return None                   # the budget is spent: the worker PC's advisor takes them after the grace period
    mine = "p.skill = 'console-agent'" if console else '1 = 1' if credit_stopped(c) else \
        f"(p.skill IS NULL OR p.skill != 'console-agent' OR j.advice_at < {now() - CONSOLE_ADVISE_GRACE_S!r})"
    # 1.32: with the credit stopped the worker PC's advisor (its subscription) takes the console's sub-jobs' questions at once
    r = c.execute(f"""SELECT j.* FROM jobs j LEFT JOIN jobs p ON p.id = j.parent_id WHERE j.status='needs_human'
                      AND j.advice_state='pending' AND j.worker=? AND {mine}
                      ORDER BY j.advice_at, j.id LIMIT 1""", (WORKER_PC,)).fetchone()
    if not r:
        return None
    why = advisor_gate(c, r)          # the switch, the cap or the streak may have changed since it was parked
    if why:
        advisor_escalate(c, who, r, why)
        return None
    if not c.execute("UPDATE jobs SET advice_state='advising', advice_at=?, advised_by=? WHERE id=? AND advice_state='pending'",
                     (now(), who, r['id'])).rowcount:
        return None
    emit(c, who, 'job.advising', r['id'], {})
    job, ctx = advisor_payload(c, r)
    return {'job': job, 'context': ctx, 'preferences': ADVISOR_PREFERENCES, 'never': ADVISOR_NEVER_TOPICS,
            'prefix': ADVISOR_PREFIX, 'decider': decider_spec(c, 'advisor'),     # 1.25: the decider model (or refused)
            # 1.9: where the console agent logs the answer (its sub-job's parent and that job's conversation)
            **({'parent': {'id': r['parent_id'], 'convo': (c.execute('SELECT convo FROM jobs WHERE id = ?', (r['parent_id'],))
                                                          .fetchone() or {'convo': None})['convo']}} if console else {})}


ADVISOR_FREE_MAX = 240          # a free-text answer (no options to pick from) is short and scanned


def advise_answer(c, who, jid, body):
    """The advisor's verdict on a question it claimed. Only a confident answer to a clarifying question that
    still passes every gate is applied; anything else (including an advisor error) escalates to the owner. With
    options, the advisor only picks a label: the answer the job gets is the hub's own stored option text."""
    if who not in ADVISOR_CLIENTS:
        raise Refused('only the reviewer worker or the console agent answers questions for the advisor')
    if not c.in_transaction:
        c.execute('BEGIN IMMEDIATE')          # the cap is count-then-write: no second answer in between
    r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
    if not r or r['status'] != 'needs_human' or r['advice_state'] != 'advising' or r['advised_by'] != who:
        raise Refused(f'that job is not with your advisor run ({OWNER} may have answered it already)')
    opts = job_options(r)
    pick = str(body.get('option') or '').strip().upper().strip('()').rstrip('.:)')[:2]
    ans = ' '.join(str(body.get('answer') or '').split())
    reason = ' '.join(str(body.get('reason') or '').split())[:300]
    conf, kind = str(body.get('confidence') or '').lower(), str(body.get('category') or '').lower()
    chosen = next((o for o in opts if o.split(':', 1)[0].upper() == pick), None) if pick else None
    why = None
    if body.get('error') and who in CONSOLE_CLIENTS and credit_error(body['error']):
        # 1.32: the console's advisor call was refused for credit: the credit is exhausted and the question goes back to
        # the queue for the worker PC's advisor (on the subscription), never to the owner for that reason
        credit_exhausted_mark(c, who, body['error'])
        c.execute("UPDATE jobs SET advice_state='pending', advised_by=NULL, updated=? WHERE id=?", (now(), jid))
        emit(c, who, 'job.advice_requeued', jid, {'why': credit_why(c)})
        return {'applied': False, 'requeued': credit_why(c)}
    if body.get('error'):
        why = 'advisor failed: ' + str(body['error'])[:200]
    elif kind != 'clarifying':
        why = f"advisor: not a clarifying question ({kind or 'unrated'})" + (f' — {reason}' if reason else '')
    elif conf != 'high':
        why = f"advisor confidence {conf or 'unrated'}" + (f' — {reason}' if reason else '')
    elif opts and not chosen:
        why = f'advisor did not pick one of the options ({pick or "none"})'
    elif not opts and not ans:
        why = 'advisor gave no answer'
    elif not opts and len(ans) > ADVISOR_FREE_MAX:
        why = f'advisor answer longer than {ADVISOR_FREE_MAX} characters'
    if why is None:
        ans = f'Option {chosen}' if chosen else ans
        m = never_hit(ans + '\n' + reason)
        why = f"the advisor's answer touches something only {OWNER} decides ({m!r})" if m else advisor_gate(c, r)
    if why:
        advisor_escalate(c, who, r, why)
        return {'applied': False, 'escalated': why}
    text = f'{ADVISOR_PREFIX} {ans}' + (f'\nReason: {reason}' if reason else '')
    advice = {'question': (r['question'] or '')[:2000], 'reason_line': r['human_reason'], 'answer': ans, 'reason': reason,
              'at': now(), 'by': who, 'options': opts, 'overridden': None}
    c.execute("UPDATE jobs SET status='queued', human_answer=?, human_reason=NULL, advice_state='answered', advice_at=?, recommended=NULL, "
              "advisor_streak=COALESCE(advisor_streak,0)+1, advice=?, rate_requeues=0, updated=? WHERE id=?",
              (text, now(), json.dumps(advice), now(), jid))
    emit(c, who, 'job.auto_answered', jid, {'question': (r['human_reason'] or '')[:300], 'answer': ans[:300],
                                           'reason': reason[:200], 'streak': (r['advisor_streak'] or 0) + 1})
    return {'applied': True}


def override_job(c, actor, jid, answer):
    """the owner overrides an auto-answer. Not reclaimed yet (still queued): their answer replaces the advisor's.
    Already running or finished: their note goes into the job's context (and its thread) as a correction."""
    answer = clean(answer, 'answer', 4000)
    r = c.execute('SELECT * FROM jobs WHERE id = ?', (jid,)).fetchone()
    if not r or not r['advice']:
        raise Refused('that job has no advisor answer to override')
    try:
        adv = json.loads(r['advice'])
    except ValueError:
        adv = {}
    if r['status'] == 'needs_human':
        raise Refused('the job is waiting on you again: answer it on its card')
    if r['status'] == 'queued' and (r['human_answer'] or '').startswith(ADVISOR_PREFIX):
        adv['overridden'] = {'at': now(), 'by': actor, 'how': 'replaced', 'answer': answer[:1000]}
        c.execute("UPDATE jobs SET human_answer=?, advisor_streak=0, advice=?, updated=? WHERE id=?",
                  (f'{_cap(OWNER)} (overriding the advisor\'s answer): {answer}', json.dumps(adv), now(), jid))
        emit(c, actor, 'job.override', jid, {'how': 'replaced'})
        return {'how': 'replaced'}
    if r['status'] in ('cancelled', 'declined'):
        raise Refused(f"the job is {r['status']}")
    note = f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC] {_cap(OWNER)} overrides the advisor's answer " \
           f"({(adv.get('answer') or '')[:200]!r}): {answer}"
    adv['overridden'] = {'at': now(), 'by': actor, 'how': 'correction', 'answer': answer[:1000]}
    c.execute("UPDATE jobs SET correction=TRIM(COALESCE(correction,'') || char(10) || ?), advisor_streak=0, advice=?, "
              "updated=? WHERE id=?", (note[:4000], json.dumps(adv), now(), jid))
    if r['thread_id']:
        add_entry(c, r['thread_id'], f"[job {jid} correction] {note}"[:MAX_TEXT], 'job', f'job:{jid}:correction:{int(now())}')
    emit(c, actor, 'job.correction', jid, {'status': r['status']})
    return {'how': 'correction', 'status': r['status']}


def advised_recent(c, hours=48, limit=12):
    out = []
    for r in c.execute("SELECT * FROM jobs WHERE advice IS NOT NULL AND updated > ? ORDER BY updated DESC LIMIT ?",
                       (now() - hours * 3600, limit)):
        try:
            a = json.loads(r['advice'])
        except ValueError:
            continue
        a['at'] = iso(a.get('at'))
        if a.get('overridden'):
            a['overridden'] = dict(a['overridden'], at=iso(a['overridden'].get('at')))
        out.append({'id': r['id'], 'skill': r['skill'], 'goal': r['goal'][:300], 'status': r['status'],
                    'reclaimed': r['status'] != 'queued', **a})
    return out
