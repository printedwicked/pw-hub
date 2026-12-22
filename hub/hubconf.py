"""
PW Hub configuration: read ONCE, when a hub process imports this module. Nothing here runs per request.

Precedence, lowest to highest:
  1. DEFAULTS below: generic and safe (localhost only, every optional module off, the gates on).
  2. A JSON file: $PWH_CONFIG, else hub-config.json next to this file. Missing file = defaults only.
     Nested objects merge key by key, so a file only needs the keys it changes.
  3. The PWH_* environment variables the hub has always read (PWH_DB, PWH_PUBLIC, PWH_BIND, ...) still win,
     so an existing systemd unit keeps working unchanged. Call env('PWH_X', 'dotted.key') for those.

`python3 hubconf.py` prints the merged config (secrets are never kept here: tokens and keys stay in their own
0600 files, named by path).
"""
import copy, json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    'owner': {
        'name': 'the owner',          # used in prompts and rules: "held for <name>", "<name> asked on <date>"
        'timezone': 'UTC',            # IANA name; the evals window and day boundaries use it
    },
    'hub': {
        'public_url': 'http://127.0.0.1:8789',    # what the hub tells clients (connector URL, links in pushes)
        'bind': '127.0.0.1:8789',                 # localhost unless the installer opts in
        'data_dir': os.path.join(HERE, 'data'),   # hub.db, inventory/, purged/, inbox/
        'home_hosts': [],             # Host headers whose callers may read the summary WITHOUT a token: none by default
        'home_cidrs': [],             # same, for IP-literal Host headers inside these networks (e.g. a VPN range)
    },
    'panel': {
        'url': 'http://127.0.0.1:8790/',          # the control panel, linked from pushes and job notes
    },
    'worker': {
        'name': 'workstation',        # the worker id of the PC that runs Claude Code jobs (worker.json "name")
        'reviewers': [],              # hub clients that may review pre-run gates and answer the advisor's questions
                                      # ([] = none: the auto-approver, if switched on, never approves, and every gate
                                      # goes to the owner after its timeout). The console module's clients may advise too.
        # 1.36: an auto-merger the worker PC runs beside the hub (the hub never merges). The hub sends these to the
        # worker with every claim and pass-beat answer (`conventions`); a worker.json key of the same name wins.
        # '' = none: the worker reports no installed copy of a merger.
        'auto_merge_task': '',        # the scheduled task (Windows) whose action names the merger's folder
        'auto_merge_dir': '',         # the merger's folder when the task can't tell (relative: under the folder that
                                      # holds the worker's repo checkout)
        'auto_merge_repo_dir': '',    # where the merger's files live in the repo, e.g. 'scripts/merge'
    },
    'names': {
        'panel': 'the control panel', # how runtime text names the owner's panel ("for something <panel> should show")
        'archive': '',                # where a purged thread's history goes, as the panel's old bin says it
                                      # ('' = the panel's own names.archive)
    },
    'approver': {
        # hub clients whose top-level jobs the auto-approver may consider: the ones setup creates (the connector and
        # the panel). Add the clients of other surfaces the owner dispatches from.
        'top_requesters': ['claude', 'panel'],
        'requesters_text': '',        # how a hold names them: '' = "<owner>'s own chats or <names.panel>"
        # 1.33: a deployment's own names in the held list's goal-text rules (the rules know only the generic words).
        # [] = none. Keep each one bounded (no open-ended repeats of a group): every goal is checked in under 1 s.
        'db_names': [],               # regex alternatives (case-insensitive) for its databases' own names, held by the
                                      # deletion rules like "database" (e.g. a host's numbered names: 'site\\d{1,6}')
        'desk_prefixes': [],          # words that may stand before "exchange" when a goal names its agent message desk
                                      # ("from the <word> exchange": not-asked); plain words
        'desk_tools': [],
        # shop_text: how the prompts name those channels ('' = "the owner's own sales and social channels").
        # shop_fee: the one money exception, for a job that declares shop-publish and money: listing or renewal fees
        # on these marketplaces (plain names, e.g. 'etsy'), at most per_listing_usd a listing and per_job_usd in all.
        # markets [] (the default) = no exception: a declared money effect always holds.
        'shop_text': '',
        'shop_fee': {'markets': [], 'per_listing_usd': 0, 'per_job_usd': 0},
    },
    'exchange': {
        'clients': ['panel'],         # hub clients that may read the message desk feed (module exchange)
    },
    'ingest': {
        # reserved sources (the hub's own: job, handoff, github, ...) that named clients may still file through
        # ('claude-code') is always allowed; every other reserved source is refused.
        'source_clients': {},
    },
    # Defaults of the hub's switchable gates, used until someone sets the setting (hub.py setting <k> on|off, or the
    # panel). Off for a new install: nothing is approved or answered for the owner, and no job goes to the paid API
    # console, until the owner switches it on.
    'settings_defaults': {
        'auto_approve': 'off',        # the auto-approver reviews pre-run gates
        'auto_advisor': 'off',        # the advisor answers a stopped job's question
        'console_handoff': 'off',     # thread jobs may be handed to the API console agent
        'eval_on': 'off',             # downtime model evals
    },
    'advisor': {
        # regex fragments (verbose mode, case-insensitive) added to the advisor's never-list for a private collection
        # the owner keeps: the name of the app that holds it, and its paths. '' = none.
        'never_vault_extra': '',      # more alternatives in the never-list's private-collection group (each ending in '|')
        'never_path_extra': '',       # more path alternatives beside the built-in one (each starting with ' | ')
        'public_vaults': [],          # regexes of public collection names the private-collection words would otherwise hold
        'preferences': [],            # the owner's standing working rules the advisor answers by (lines, or one text;
                                      # {OWNER} etc. filled). [] = a short neutral set: take the job's recommended
                                      # option, never one that messages, spends, deletes or changes infrastructure
    },
    'people': {
        'names': [],                  # people the owner deals with (the advisor's never-list; "<name> asked": not-asked)
        'relations': 'partner|family|friends?',
        'relations_bare': 'partner|family',
    },
    'prompts': {
        # the owner's standing rules as the worker's prompts quote them ('' = the worker's generic wording); the
        # the worker PC worker reads the same keys from worker.json, the hub host's console agent from here
        'approver_rule': '',
        'approver_instruction': '',
        'advisor_instruction': '',
    },
    'dispatch': {
        # what a top-level dispatch with no skill and no worker runs as when the role router has no clear pick:
        # 'orchestrate' (the hub-side planner: needs an Anthropic API key for runner.py), 'claude-code' (the worker,
        # behind the pre-run gate), or 'auto': orchestrate when the hub can see a key (ANTHROPIC_API_KEY in its
        # environment, or in <data_dir>/runner.env), else claude-code. Checked per dispatch, so adding the key works
        # without a restart.
        'default_skill': 'auto',
    },
    'embedder': {
        # 1.25: no longer on the routing path (the router is a model call, else the in-hub hashed scorer). Only the
        # runner's background backfill and the model-check's baseline read bge-m3 vectors from it. '' = none
        'url': '',
    },
    # deciders and workers use. A model or effort below the floor is refused (config, settings, call time), never used
    # and never silently upgraded. The floor in a config file can only raise the built-in one (HARD_FLOOR below).
    'models': {
        'floor': 'claude-opus-5-5',
        'floor_effort': 'medium',
        'decider': 'claude-fable-5-1',        # router, console planning, the approver's reviewer, the advisor
        'decider_effort': 'medium',
        'router_api_key_file': '',            # the router's Anthropic key (a key alone, KEY=VALUE lines, or a PHP define)
        'prices': {                           # USD per million tokens, input / output (cache reads 0.1x, writes 1.25x)
            'claude-fable-5-1': [10.0, 50.0],
            'claude-opus-5-5': [4.0, 20.0],
        },
    },
    'ntfy': {
        'url': '',                    # https://ntfy.sh/<your-topic> or your own server; '' = no pushes
    },
    'github': {
        'repo': '',                   # owner/name the worker's jobs push branches to; '' = jobs don't open PRs
        'default_branch': 'main',
        'automerge': False,           # True if something outside the hub merges green PRs (the hub never merges)
        # 1.36: the repo's own conventions (sent to the worker as `conventions`, like worker.auto_merge_*)
        'trees': [],                  # repo folders whose files on the default branch the worker reads for the
                                      # reconciler's installed-copy check (blob ids; [] = none: installs are unverifiable)
        'ship_check_script': '',      # a repo script that records a passed pre-merge review on a PR's head commit
                                      # (`-Pr <n> -Verdict SHIP -Job <id>`); '' = the job prompt asks for none
    },
    'console': {                      # the API console agent (module "console")
        'data_dir': '',               # where its conversations are written as JSON
        'api_key_file': '',           # a file holding an Anthropic API key (else ANTHROPIC_API_KEY): the key alone, or a
                                      # .php file that defines it (define('<key_define>', '...'))
        'prices_file': '',            # optional PHP/JSON price table; built-in prices otherwise
        'token_file': '',             # its hub client token (scope worker)
        # 1.33: the names a .php key file and a PHP price table use (a PHP site's own console may write them)
        'key_define': 'API_KEY',      # define('API_KEY', '...') in a .php api_key_file
        'base_define': 'API_BASE',    # define('API_BASE', '...'): the API base URL, optional (else the Anthropic API)
        'prices_const': 'PRICES',     # const PRICES = ['claude-...' => [in, out], ...]; in a .php prices_file
    },
    'reconcile': {
        # 1.36: the repo layout the reconciler judges merged PRs by. [] = none (the feature it drives is skipped).
        'public_locks': [],           # lock prefixes whose work makes something public: never continued on its own
        'install_paths': [],          # path prefixes a merge alone does not put live (an install does), e.g. 'tools/';
                                      # [] = no merged file needs an install, so install_pending is never raised.
                                      # .md files (bar .claude/agents/ roles), tests and package/ folders never do
        'service_dirs': [],           # folders whose sub-folder name is the service an install record names
                                      # ('tools/' : tools/<name>/x -> service <name> or <name>-*)
        'install_scripts': [],        # more install scripts a PR body names as a step (besides the hub's own
                                      # installers, which always are), e.g. 'install-merger.bat'
        'install_copies': [],         # files whose copy / update / deploy a PR body names as a step, e.g. 'merger.ps1'
    },
    'paths': {
        'archive_inbox': '',          # where a purged thread's history page is dropped ('' = nowhere)
        'site_root': '',              # module "console" with a PHP console: that site's document root
    },
    'infra': {
        'host': 'server',             # this machine's name in infra ledger keys (port:<host>:tcp/443)
        'gated_kinds': [],            # ledger kinds whose changes wait for the owner's approval (gate module)
        'gate_label': 'cloud firewall and DNS',
        'hosts': [],                  # machine and device names a deletion may name as its target (approver_hosts)
    },
    # Optional modules: off unless configured. Turning one on without its settings only shows it as not set up.
    'modules': {
        'infra_gate': False,          # approval gate on cloud firewall / DNS ledger keys (infra.gated_kinds)
        'inventory': False,           # root timer that lists listeners, containers, services (inventory.py)
        'exchange': False,            # an agent message desk desk's pending card
        'fleet': False,            # a fleet card
        'home_builds': False,         # a builds.json feed routed into threads (pipelines.json)
        'atlas': False,               # a systems-map feed for a scheduled Claude task
        'transmitters': False,        # physical transmitters in the approver's held list (transmitters.*)
        'console': False,            # the API console agent (worker "console")
        'ledger': False,              # an external ledger: every human resolve also written to an external ledger
        'chat_sync': False,           # the browser extension's chat registry sync
        'evals': False,               # downtime model evals on idle console slots (needs console)
    },
    # The always-on hold on keying a transmitter. The hub's own code knows only the generic words (tx: locks; transmit,
    # key the transmitter, PTT, push-to-talk, on the air, tx on / power, beacon); a deployment with its own gear
    # adds its lock kinds and goal-text wordings here. The lock prefixes are held whether or not the module is on;
    # the goal-text patterns (generic and extra) only with module "transmitters" on.
    'transmitters': {
        'held_key': 'transmitters',   # the held list's key for this line (status JSON, rule labels)
        'held_text': 'anything that keys a physical transmitter',     # how the held list words it
        'extra_lock_prefixes': [],    # more lock kinds held like tx: (e.g. "pager:"), checked before tx:
        'extra_patterns': [],         # regex alternatives (case-insensitive, after \b) added to the goal-text rule
    },
    'skills': {
        # extra {NAME} placeholders for skill and role text, filled by owner_text() (values may use {OWNER} etc.)
        'vars': {
            'REPO_CHECKOUT': "{OWNER_POSS} repo checkout",
            'SERVER': 'the server',
            'HUB_SERVER': 'the hub server',
            'GATE_CHANGE': 'a cloud firewall or DNS change',
            'WRITE_FOR': '{OWNER}',
        },
    },
    'demo': False,                    # demo mode: seeded mock data, no worker needed
}

def _config_path():
    """$PWH_CONFIG, else hub-config.json next to this file, else ../data/hub-config.json (the public layout keeps
    it in <root>/data/, beside hub.db). Missing everywhere: the path next to this file (defaults only)."""
    if os.environ.get('PWH_CONFIG'):
        return os.environ['PWH_CONFIG']
    here = os.path.join(HERE, 'hub-config.json')
    data = os.path.join(os.path.dirname(HERE), 'data', 'hub-config.json')
    return data if not os.path.isfile(here) and os.path.isfile(data) else here


CONFIG_PATH = _config_path()


def _merge(base, over):
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        elif not k.startswith('_'):          # "_comment" keys are notes for people
            base[k] = v
    return base


# A module's earlier key still switches it, so a config written before a rename keeps working. The new key wins
# when the file sets both.
MODULE_ALIASES = {'radio': 'transmitters'}      # old key -> current key


def _load():
    conf = copy.deepcopy(DEFAULTS)
    if os.path.isfile(CONFIG_PATH):
        with open(CONFIG_PATH, encoding='utf-8') as f:
            own = json.load(f)
        _merge(conf, own)
        own_mods = own.get('modules') if isinstance(own.get('modules'), dict) else {}
        for old, new in MODULE_ALIASES.items():
            if old in own_mods and new not in own_mods:
                conf['modules'][new] = own_mods[old]
        # a config found in a data/ directory keeps its data there unless it names another place
        if (not os.environ.get('PWH_CONFIG') and os.path.basename(os.path.dirname(CONFIG_PATH)) == 'data'
                and not ((own.get('hub') or {}).get('data_dir') if isinstance(own.get('hub'), dict) else None)):
            conf['hub']['data_dir'] = os.path.dirname(os.path.abspath(CONFIG_PATH))
    return conf


CONF = _load()
CONFIG_FOUND = os.path.isfile(CONFIG_PATH)     # `hub.py serve` refuses to start without one (PWH_ALLOW_NO_CONFIG=1)


def get(path, default=None):
    """Dotted lookup in the merged config: get('owner.name')."""
    v = CONF
    for p in path.split('.'):
        if not isinstance(v, dict) or p not in v:
            return default
        v = v[p]
    return v


def env(var, path, default=''):
    """The PWH_* variable if set, else the config value, else `default`. Strings, as os.environ gives them."""
    if var in os.environ:
        return os.environ[var]
    v = get(path, None)
    if v is None or v == '':
        return default
    if isinstance(v, (list, tuple)):
        return ','.join(str(x) for x in v)
    return str(v)


def module(name):
    return bool(get('modules.' + name, False))


OWNER = str(get('owner.name') or 'the owner')
OWNER_POSS = OWNER + ("'" if OWNER.endswith('s') else "'s")
TIMEZONE = str(get('owner.timezone') or 'UTC')
WORKER_PC = str(get('worker.name') or 'workstation')
INFRA_HOST = str(get('infra.host') or 'server')
DATA_DIR = env('PWH_DATA_DIR', 'hub.data_dir', os.path.join(HERE, 'data'))
_SD = get('settings_defaults') or {}
SETTINGS_DEFAULTS = {k: ('on' if str(_SD.get(k, 'off')).strip().lower() == 'on' else 'off')
                     for k in ('auto_approve', 'auto_advisor', 'console_handoff', 'eval_on')}


# ---------------------------------------------------------------- 1.25: the model floor (shared by every hub process)
# hub.py, runner.py, evals.py and console_agent.py read these (console_agent.py is installed with this file only).
# The the worker PC worker keeps its own copy (hub_worker.py MODEL_FLOOR) and gets the job's model and effort per claim.
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')     # Claude Code --effort / the API's output_config.effort, in order
FAMILIES = ('haiku', 'sonnet', 'opus', 'fable')          # in order: a family later in this list is above every earlier one
HARD_FLOOR = ('claude-opus-5-5', 'medium')               # no config can go below this
_MODEL_ID = re.compile(r'claude-(haiku|sonnet|opus|fable)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?(?:\[[a-z0-9]{1,8}\])?')


def model_rank(m):
    """(family, major, minor) of a Claude model id ('claude-opus-5-5' -> (2, 5, 5)), None for anything else (an alias
    like 'opus', a typo, another vendor): an id the floor can't place is refused, never guessed."""
    mm = _MODEL_ID.fullmatch(str(m or '').strip())
    if not mm:
        return None
    return FAMILIES.index(mm.group(1)), int(mm.group(2)), int(mm.group(3) or 0)


def floor_refusal(model, effort=None, floor=None):
    """Why `model` (and `effort`, when given) may not run under the floor ((model, effort), default FLOOR), or None.
    A model is at the floor when its family is above the floor's, or the same family at the same or a later version.
    Effort: at or above the floor's effort in EFFORTS; an unknown effort is refused."""
    fm, fe = floor or FLOOR
    r, fr = model_rank(model), model_rank(fm)
    if r is None:
        return f'model {str(model)[:80]!r} is not a Claude model id the floor knows (it is {fm} at {fe} effort)'
    if r[0] < fr[0] or (r[0] == fr[0] and r[1:] < fr[1:]):
        return f'model {model} is below the floor {fm} at {fe} effort'
    if effort is not None:
        e = str(effort or '').strip().lower()
        if e not in EFFORTS:
            return f'effort {str(effort)[:20]!r} is not one of {", ".join(EFFORTS)} (the floor is {fe})'
        if EFFORTS.index(e) < EFFORTS.index(fe):
            return f'effort {e} is below the floor ({fm} at {fe} effort)'
    return None


def _floor():
    fm = str(get('models.floor') or HARD_FLOOR[0]).strip()
    fe = str(get('models.floor_effort') or HARD_FLOOR[1]).strip().lower()
    why = floor_refusal(fm, fe, HARD_FLOOR)
    if why:          # a config may raise the floor, never lower it: refused loudly, the built-in floor stays
        import sys
        print(f'[pw-hub] models.floor refused: {why}; using {HARD_FLOOR[0]} at {HARD_FLOOR[1]}', file=sys.stderr)
        return HARD_FLOOR
    return fm, fe


FLOOR = _floor()
DECIDER = (str(get('models.decider') or 'claude-fable-5-1').strip(), str(get('models.decider_effort') or 'medium').strip().lower())
DECIDER_REFUSED = floor_refusal(*DECIDER)       # the hub refuses decider calls (and says why) while this is set
MODEL_PRICES = {str(k): (float(v[0]), float(v[1])) for k, v in (get('models.prices') or {}).items()
                if isinstance(v, (list, tuple)) and len(v) == 2}


SKILL_VARS = {str(k): str(v) for k, v in (get('skills.vars') or {}).items() if re.fullmatch(r'[A-Z][A-Z0-9_]*', str(k))}


def owner_text(s):
    """Prompt, rule and skill text is written with {OWNER} / {OWNER_POSS} / {WORKER_PC} / {INFRA_HOST} and the
    skills.vars names; fill them in once (at import, or when skills are synced). Never per request."""
    for k, v in SKILL_VARS.items():
        s = s.replace('{' + k + '}', v)
    return (s.replace('{OWNER_POSS}', OWNER_POSS).replace('{OWNER}', OWNER).replace('{WORKER_PC}', WORKER_PC)
            .replace('{INFRA_HOST}', INFRA_HOST))


if __name__ == '__main__':
    print(json.dumps({'config_file': CONFIG_PATH if os.path.isfile(CONFIG_PATH) else None, **CONF}, indent=2))
