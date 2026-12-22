# Configuration reference

The hub reads **`data/hub-config.json`** once, when it starts. `pwhub.py setup` writes the file, and you can edit it by hand. Every key is optional: a key you leave out takes the default from `hub/hubconf.py`. To see the merged result, run `python3 hub/hubconf.py` (with `PWH_CONFIG=data/hub-config.json` when you run it from the plain install).

Values are resolved in this order, where later wins:

1. the defaults;
2. the JSON file (`$PWH_CONFIG`, else `hub/hub-config.json`);
3. the `PWH_*` environment variables listed in the last column.

Restart the hub after any change.

## Keys

| Key | Default | What it does | Env |
|---|---|---|---|
| `owner.name` | `the owner` | Your name in prompts and rules ("held for Sam", "Sam asked on …") | |
| `owner.full_name`, `owner.org` | name, empty | Used in a few longer prompts (writing skill, console agent) | |
| `owner.timezone` | `UTC` | IANA zone for day boundaries and the evals window | |
| `hub.public_url` | `http://127.0.0.1:8789` | The base URL the hub uses for the connector URL and links. Use https:// for anything that isn't this machine. | `PWH_PUBLIC` |
| `hub.bind` | `127.0.0.1:8789` | Where the hub listens | `PWH_BIND` |
| `hub.data_dir` | `data/` next to `hub/` | Database, inventory, purged threads, the export inbox | `PWH_DATA_DIR` (`PWH_DB` for the database file) |
| `hub.home_hosts`, `hub.home_cidrs` | empty | Host names or IP ranges that may read `/home/*` **without a token**: the summary, any thread with its notes, and the route tester. Leave empty unless only a trusted VPN can reach the hub. | `PWH_HOME_HOSTS` |
| `panel.url` | `http://127.0.0.1:8790/` | Linked from push notifications | `PWH_SITE_URL` |
| `worker.name` | `workstation` | The worker's id. It must match the worker's hub client name and `"name"` in its worker.json. | |
| `worker.reviewers` | `[]` | Hub clients that may run the auto-approver's reviews. Their token can approve gates that pass the hub's rules, so add one only when you turn the auto-approver on. | `PWH_APPROVER_REVIEWERS` |
| `dispatch.default_skill` | `auto` | What a dispatch with no skill and no worker runs as when the role router has no clear pick (the REST API, a chat's `dispatch()` with no skill). `orchestrate` plans the goal into sub-jobs on the hub (needs an Anthropic API key, see below); `claude-code` sends it to the worker, behind the pre-run gate; `auto` uses `orchestrate` when the hub can see a key and `claude-code` when it can't. `pwhub.py doctor` warns when this is `orchestrate` and there is no key. | |
| `embedder.url` | empty | Optional bge-m3 vectors: `http://host:8798/embed` (`worker/embedder.py`) or `http://host:11434/api/embed` (Ollama with `bge-m3`). Not on the routing path: the runner's background backfill and the model check's baseline read it. Empty leaves the built-in hashed vectors alone. | `PWH_EMBED_URL` |
| `models.floor`, `models.floor_effort` | `claude-opus-5-5`, `medium` | The model floor: nothing the hub drives (the router, the reviewer and advisor, the console agent, the runner, worker jobs) runs below it. A config can only raise the built-in floor; a lower value is refused at start and the built-in one stays. | |
| `models.decider`, `models.decider_effort` | `claude-fable-5-1`, `medium` | The model the deciders use (the router, console planning, the auto-approver's reviewer, the advisor). Refused below the floor: the hub then makes no decider call and says why. | |
| `models.router_api_key_file` | empty | A file holding the router's Anthropic API key (the key alone, a `KEY=value` line, or a PHP `define`). Empty: the router makes no model call and the hashed scorer decides. | `PWH_ROUTER_KEY_FILE`; `PWH_ROUTER_API=off` turns the calls off |
| `models.prices` | two entries | `{model id: [input $/Mtok, output $/Mtok]}` for the router's and the console's spend records | |
| `settings_defaults` | all `off` | `auto_approve`, `auto_advisor`, `console_handoff`, `eval_on`: what each gate is until someone sets the setting | |
| `approver.top_requesters` | `["claude", "panel"]` | Hub clients whose top-level jobs the auto-approver may consider (the connector and the panel setup makes). Add the clients of other surfaces you dispatch from. | `PWH_APPROVER_TOP_REQUESTERS` |
| `approver.db_names` | `[]` | Regex alternatives (case-insensitive) for your databases' own names, so the deletion rules hold them like the word "database" (a host's numbered names, say `site\\d{1,6}`). Keep each one bounded: every goal is checked in under 1 s. | |
| `approver.desk_prefixes` | `[]` | Plain words that may stand before "exchange" when a goal names your agent message desk; work a goal takes "from the <word> exchange" is held as work you did not ask for. | |
| `approver.desk_tools` | `[]` | Not read: messages to other people are not held. Kept so older config files still load. | |
| `people.names` | `[]` | People you deal with: a goal that says one of them asked for the work is held as work you did not ask for, and the advisor never answers a question about them | |
| `ntfy.url` | empty | `https://ntfy.sh/<a-topic-nobody-can-guess>`, or your own server. Pushes go out when a job needs you and when something is auto-approved. | `PWH_NTFY` |
| `github.repo`, `github.default_branch`, `github.automerge` | empty, `main`, false | Which repository the worker's jobs open pull requests on, and whether something outside the hub merges green PRs. The hub itself never merges. | |
| `skills.vars` | see hubconf | Extra `{NAME}` placeholders filled into skill and role text when they load | |
| `demo` | false | Seeds mock data into an empty database at start | |

### The runner's API key (`data/runner.env`)

`hub/runner.py` does the hub's own background work: planning and synthesising `orchestrate` jobs on the Anthropic Messages API, pipelines and pushes. Its settings are environment variables, which `pwhub.py start` (and Docker's `runner` service) load from `data/runner.env` on every pass, one `KEY=value` per line:

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic API key. Without it, `orchestrate` jobs fail at once ("no ANTHROPIC_API_KEY in runner.env"), so `dispatch.default_skill: auto` sends generic work to the worker instead. |
| `PWH_PLAN_MODEL`, `PWH_PLAN_EFFORT` | The model and effort for planning and synthesis (optional; default `models.decider`) |
| `PWH_MODEL` | The model for the leaf hub skills (optional; default the floor's model). Below the floor it is refused. |
| `PWH_MAX_CALLS_PER_DAY` | A daily cap on the runner's API calls (optional, default 300) |
| `PWH_ROUTER_SUB` | `on` or `off`: whether the router's question goes to the worker's subscription when the hub's own call can't run (default on for the configured database) |

Keep the file private (`chmod 600 data/runner.env`; on Windows only your user should have access). Jobs on the worker never need it: they use Claude Code with the worker PC's own sign-in or key. The hub only checks whether a non-empty `ANTHROPIC_API_KEY` is there; it never reads or logs the value elsewhere.

### Infra ledger

| Key | Default | What it does |
|---|---|---|
| `infra.host` | `server` | This machine's name in ledger keys, e.g. `port:server:tcp/443` |
| `infra.gated_kinds` | `[]` | Ledger kinds whose changes wait for your approval (module `infra_gate`), e.g. `["fw", "dns"]` |
| `infra.gate_label` | `cloud firewall and DNS` | How the held list names those changes |
| `infra.hosts` | `[]` | Machine and device names besides `infra.host`, the worker and the hosts in the roles' locks; a deletion that names one is held as data outside git |
| `infra.firewall_name`, `infra.dns_name` | `cloud`, `DNS` | Words used in ledger rules; `fw:<firewall_name>-<host>:tcp/22` keys |
| `infra.caddy_sites_dir` | empty | Module `inventory`: a Caddy sites folder to list vhosts from |
| `infra.cloudflare_token_file` | empty | Module `inventory`: a file holding a DNS API token (`CF_API_TOKEN=…`) to list DNS records |

### Console agent (module `console`)

| Key | What it does |
|---|---|
| `console.data_dir` | Where it writes one JSON conversation per job (default `data/console`) |
| `console.api_key_file` | A file holding your Anthropic API key. Without it, `ANTHROPIC_API_KEY` from the environment is used. |
| `console.prices_file` | Optional `{model: [input $/Mtok, output $/Mtok]}` JSON for its spend tracking |
| `console.token_file` | Its hub client token (scope `worker`, client name `console-agent`) |
| `console.key_define` | `API_KEY`: the name a `.php` `api_key_file` defines (`define('API_KEY', '...')`) |
| `console.base_define` | `API_BASE`: the define holding the API base URL in that file, optional (else the Anthropic API) |
| `console.prices_const` | `PRICES`: the constant a PHP `prices_file` sets (`const PRICES = ['claude-...' => [in, out], ...]`) |

## Optional modules

Every module is off until you set it to `true` under `modules`. A module that is on but missing its settings shows as not set up.

| Module | What it adds |
|---|---|
| `chat_sync` (on) | Chat registry endpoints for a browser extension that syncs your chat titles |
| `infra_gate` | Approval gate on `infra.gated_kinds`; these changes are also on the held list |
| `inventory` | `hub/inventory.py` as a root timer (from a root-owned copy, see SECURITY.md): listeners, firewall, containers, services, vhosts and DNS, for the drift view |
| `console` | The API console agent: works thread jobs as conversations on your API key, within a daily budget |
| `evals` | Downtime model evals on idle console slots (needs `console`) |
| `ledger` | Writes every human decision to an external ledger service |
| `transmitters` | Puts "anything that keys a physical transmitter" on the held list, with goal-text rules for generic wordings: transmit, key up / key the transmitter, PTT, push-to-talk, on the air, tx on / power, beacon. Receive-only work is not held. See `transmitters.*` below. |
| `exchange`, `fleet`, `home_builds`, `atlas` | Integrations with other systems. Each needs its own service; most installs leave them off. |

### Physical transmitters (`transmitters.*`)

A job with a `tx:` lock is held for you whether or not the module is on. With the module on, goals that ask to key a transmitter are held too. Add your own gear's words here; the hub compiles them once, at start.

| Key | What it does |
|---|---|
| `transmitters.extra_lock_prefixes` | More lock kinds held like `tx:`, e.g. `["pager:"]`. Held with the module on or off. |
| `transmitters.extra_patterns` | Regular expressions (case-insensitive, after a word boundary) added to the goal-text rule, e.g. `["page\\s+the\\s+crew"]` (JSON doubles the backslashes). An invalid one stops the hub at start. |
| `transmitters.held_text` | How the held list words it. Default "anything that keys a physical transmitter". |
| `transmitters.held_key` | The held list's key for this line (status JSON, rule labels). Default `transmitters`. |

## Hub settings (change while running)

Run `python3 pwhub.py setting <key> <value>`, or `docker compose exec hub python pwhub.py setting …`.

| Setting | Default after setup | |
|---|---|---|
| `auto_approve` | `off` | The reviewer approves worker jobs that are tied to your request, except the held list |
| `auto_approve_cap` | `40` | Most auto-approvals per day |
| `auto_advisor` | `off` | Answers a job's clarifying question with its own recommendation, within the same rules |
| `role_router` | `on` | Generic jobs go to the role the goal names or matches; the thread's area breaks a tie |
| `checker_reserve` | `1` | With 4+ slots, slots kept free for checker roles |
| `console_handoff` | `off` | Thread jobs go to the console agent (module `console`) |
| `console_daily_usd` | `10` | The console agent's daily budget on your API key (module `console`); the credit ledger may raise the cap it derives |
| `router_llm` | `on` | The router may make its model call (`off`: the hashed scorer alone) |
| `router_model`, `decider_model` | `models.decider` | The models for the router and the other deciders; refused below the floor |
| `router_daily_usd` | `2` | The router's own daily budget, inside the console cap |
| `router_subscription` | `on` | When the hub's router call can't run, the worker answers the same question on your Claude Code sign-in and a job not yet claimed may be re-picked |
| `model_floor`, `model_floor_effort` | `claude-opus-5-5`, `medium` | Raise the floor at run time; a lower value is refused |
| `reconcile` | `report` | `off`, `report` (flag unfinished jobs and note their threads) or `continue` (also queue one continuation per unfinished job, through the gate) |
| `reconcile_idle_min`, `reconcile_stale_min` | `30`, `60` | Minutes an ended job is idle before it is checked; minutes a running job is silent before it is flagged stale |
| `reconcile_max_cont`, `reconcile_backoff_min` | `2`, `30` | Continuations per original job before you are asked instead, and the pause between them |
| `credit_monthly_usd`, `credit_reserve_usd` | `200`, `3` | Your monthly API credit grant and the amount never planned |
| `credit_balance_usd`, `credit_balance_at`, `credit_expires_at`, `credit_next_grant_at` | unset | A Console reading: the balance, when it was read, its expiry and the next grant date (set all four with `hub.py credit-reading`) |
| `credit_first` | `on` | The hub-side switch the worker obeys: use the API credit for Claude Code runs while there is room, else your sign-in |
| `credit_models` | `claude-opus-5-5` | Models evals may run on the credit (comma separated; an entry ending in `*` is a prefix) |
| `context_compact_pct`, `context_critical_pct` | `40`, `80` | Context % of the model's window at which a job needs compaction (amber) and is critical (red) |
| `eval_on`, `eval_daily_usd`, `eval_min_left_usd`, `eval_after` | `off`, `2`, `8`, `17:00` | Downtime evals (module `evals`): the switch, the day's budget, what must be left of the console budget at `eval_after` (HH:MM) |

## Panel settings

`data/panel/panel.json` (0600) is written by setup. It is separate from the hub config because the panel can run on another machine.

| Key | What it does |
|---|---|
| `admin_hash` | The admin password hash. Run `pwhub.py setup --reset-password` to make a new password. |
| `hub_url`, `hub_token` | How the panel reaches the hub. The token never reaches the browser. |
| `allow_networks` | Address ranges the panel answers at all (default: loopback; with Docker also the compose network's gateway, the one address your browser arrives from) |
| `allowed_hosts` | Host headers the panel answers (default: `127.0.0.1` and `localhost` at the panel port, plus the host in `panel.url` when it is not loopback); add your proxy's or VPN name. `setup --panel-port` rewrites it. |
| `trusted_proxies` | Reverse proxies allowed to say the browser used HTTPS |
| `console_data_dir` | Module `console`: the folder to total API spend from |

`panel/panel-config.php` holds the panel's display names and module switches. Setup writes it from `hub-config.json`.

## Worker settings

`~/.pw-hub/worker.json` lives on the worker PC (`%USERPROFILE%\.pw-hub\worker.json` on Windows), and the installers write it.

| Key | What it is |
|---|---|
| `hub` | The hub's URL |
| `token` | The worker's hub token |
| `name` | The worker's name |
| `owner` | Your name |
| `repo` | The checkout that jobs make worktrees from |
| `work_root` | Where the job worktrees go |
| `slots` | Parallel jobs (default 5) |
| `claude` | Path to the Claude Code CLI |
| `model` | Optional default model |
| `job_timeouts` | Idle and maximum time per job |
| `repo_name` | The repository's name, as prompts call it |
| `repo_rules` | The line telling jobs which rules to follow |
| `branch` | The default branch |
| `effort` | Optional default effort for the sign-in path (the claim's tier wins; below the floor is refused) |
| `autocompact` | `false` turns off the worker's own compaction at the hub's `context_compact_pct` |
| `waiting_resumes` | Continuations of a run that ended still waiting (default 2) |
| `ingest_transcripts` | `true` files each job's Claude Code session into its thread |

### Credit first (the worker's API key)

With these, the worker runs jobs on a prepaid Anthropic API key while there is room, and on your Claude Code sign-in otherwise. Make a dedicated key for the worker with its own spend limit in the Console: a job's tools can read the key from the run's environment, so that limit is the hard cap.

| Key | Default | What it is |
|---|---|---|
| `credit_first` | `true` | Use the key when the hub's `credit_first` is on too and the local ledger has room |
| `api_key_file` | `~/.pw-hub/anthropic.key` | The key alone, on the first non-empty line; readable to your user only |
| `api_stop_usd` | `170` | No new credit run once the local ledger reaches this |
| `api_run_max_usd`, `api_side_max_usd` | `25`, `2` | One job run's (and one top-up's) reservation; an advisor or reviewer run's |
| `api_models` | `["claude-opus-5-5"]` | Models allowed on the credit (an entry ending in `*` is a prefix) |
| `api_effort` | `medium` | Effort on the credit path when the claim names none |
| `api_since` | a date | The UTC date the local ledger counts from |
| `api_cooloff_hours` | `6` | After the API refuses the key or the credit, runs use the sign-in this long |
| `api_env_scrub` | `false` | Ask Claude Code to strip the key from tool subprocesses (also forces its default permission mode; turn it on only with explicit tool rules) |
| `mcp_token_file`, `mcp_url` | `~/.pw-hub/mcp-client.token`, `<hub>/mcp` | A hub client token with scope `mcp` alone: a credit run gets the hub's own tools through a per-run config file; without it the run goes on without them |
