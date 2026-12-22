# Changelog

All notable changes to PW Hub. Versions follow the hub's own numbering: 1.18.0 is the first public release of hub 1.18.

## 1.41.0 — 2026-12-17

Everything from hub 1.34 to 1.41, in one release. Upgrading from 1.33.0: back up `data/`, pull, restart; the hub adds its new columns on start (see [docs/upgrading.md](docs/upgrading.md)). Reinstall the worker so it speaks the same protocol (an older worker keeps working, but misses the features marked *worker* below).

### Jobs end at a ready PR (1.34, 1.35)
- **Usage per path.** `limits.worker.by_path` splits the worker's jobs, job-hours and tokens per period by the path each job ran on (sign-in, credit, local); the panel's credit card gains a Subscription view of it.
- **No waiting inside a job.** *Worker:* the job prompt ends the work at a ready PR with its review recorded; a job never polls CI, checks, previews or merges, and a reply that only says it will wait no longer continues the session.
- **The hub watches CI, with no model.** *Worker:* the worker's GitHub read carries each PR head's checks. A check that failed on a PR's head starts one fix job per PR, ever, as the job's continuation through the normal gate. A check that fails on many PRs is one shared blocker: listed once, asked once.
- **Leaner job sessions.** *Worker:* every job run gets the hub's MCP server alone (`--strict-mcp-config`), so it no longer loads every connector of the account; worker.json `strict_mcp: false` restores the old behaviour.

### Conventions as config (1.36)
- **The repo's conventions are settings.** Which repo folders the worker reads, the pre-merge review script, where an auto-merger lives and which merged paths need an install are hubconf keys with neutral defaults (the feature each drives is skipped until set). The hub sends them to the worker on every claim; a worker.json key of the same name wins.

### Token fuse (1.37)
- **Compaction at an absolute size.** Setting `autocompact_tokens` (default 120000) is passed to every job run, so long sessions compact instead of re-reading a huge context each turn.
- **The token fuse.** Settings `token_fuse_soft` (default 2M) and `token_fuse_hard` (default 5M) count one job session's tokens, sub-agents included. *Worker:* past the soft line the job is asked to wrap up with a hand-off note; past the hard line it stops and asks you. The fuse never passes, approves or merges anything. The panel shows each running job's fuse line.
- **No pauses.** The job prompt rules out sleeps and poll loops longer than a minute or two.

### Compact MCP reads (1.38)
- **Compact rows.** `list_jobs`, `thread_context` and `hub_summary` return compact job rows (cut text, empty fields left out); `detail=true` returns the full shape. `job_status` is unchanged, and so are the panel's HTTP endpoints.

### Map and Net tabs (1.39)
- **Map tab.** A read-only site plan of the open threads and the chats filed under them: a centre plaza with ring roads, one plaza per thread (most recently active innermost), one lot per chat; pan, zoom and pick.
- **Net tab.** `GET /api/net` and a canvas view of the threads as a network: Net (a force layout over the router's nearest neighbours) or Layered (sources, roles, threads, machines). No model calls; nothing writes.
- **Fixes.** *Worker:* finds the Claude CLI where the package manager left it and reports when it is gone. The fallback scorer matches a thread whose name the request spells out. Stale-claim messages count claims plainly.

### A self-hosted model as a job model (1.40, 1.41)
- **A local model next to Claude.** `jobs.model` is `''` (the tier, as before), `claude-opus-5-5`, `fable` or `selfhosted`: a local model on the worker's Ollama. A job runs on it only when its dispatch names it, or its role is in the setting `selfhosted_auto_roles` (default `analyze,write`) and the goal is plain text work; never for an editing role by default. It is a job model only: never a tier, a decider or the router's model.
- **Fail closed.** A local run gets no credentials and no shell on text roles; on editing roles it runs read-only for now. Its PRs get one Claude check each. A local run is never counted against the API budget.
- **Offline is handled.** *Worker:* reports whether the local model is up; a job waits as `blocked: model offline` instead of failing, and the count resets on the next real finish. A local run past `selfhosted_wall_s` is stale.
- **Surfaces.** MCP `dispatch(model, source)`, `list_jobs(source, model)`; the panel's model badge, filter and picker, and a Selfhosted lane under Slots with the model's tokens/s and context size. Settings `selfhosted_auto_roles`, `selfhosted_tag`, `selfhosted_num_ctx`, `selfhosted_wall_s`, `selfhosted_max_steps`.
- **Gaps closed (1.41).** A redispatch keeps the job's model; each local run gets its own gh config directory; a PR that already exists counts as published; a publish failure fails the job.

### Approvals
- **Messages to other people are no longer held.** The auto-approver's held list drops messages (email, SMS, DMs, social posts, posts to an agent message desk): such a job goes to the reviewer like any other. `message` stays a declarable effect (not held by itself) and is kept on sub-jobs. `approver.desk_tools`, `people.relations` and `people.relations_bare` are no longer read. Every other held item is unchanged.
- **A `shop-publish` effect for the owner's own sales and social channels.** Not held: publishing posts, reels, stories, hub-made drafts, marketplace listings, the store and its drops goes to the reviewer. Money stays held, except marketplace listing or renewal fees within the caps in `approver.shop_fee` (off by default) when the job declares both `shop-publish` and `money`; the reviewer prompt, the MCP instructions, the dispatch description and the run's held text say so.

## 1.33.0

Everything from hub 1.19 to 1.33, in one release. Upgrading from 1.18.0: back up `data/`, pull, restart; the hub adds its new tables and columns on start (see [docs/upgrading.md](docs/upgrading.md)). Reinstall the worker so it speaks the same protocol (an older worker keeps working, but misses the features marked *worker* below).

### A model floor, and one router call
- **Model floor.** Nothing the hub drives runs below `claude-opus-5-5` at `medium` effort: not the router, not the console agent, not the runner, not a worker job. A model or effort below the floor is refused where it is set (config, a setting, a role's metadata, a worker claim), never used and never silently upgraded. `models.floor` / `models.floor_effort` and the settings `model_floor` / `model_floor_effort` can only raise it.
- **Deciders and worker tiers.** The hub's deciders (the router, console planning, the auto-approver's reviewer, the advisor) run on one configurable model (`models.decider`). Worker jobs get a tier (`opus-medium` by default, `opus-high` for security-sensitive or large work, `fable` for both or after two failed review rounds), sent to the worker as model and effort on the claim. *Worker:* runs the claim's model and effort, and refuses one below its own copy of the floor.
- **The router is one model call.** Thread routing, role routing and the tier come from a single cached call over the open threads and routable roles; its reply is validated against the lists before it is used. When it can't run (switched off, no key, over its budget, the API down), the built-in hashed scorer answers at once. `route()` says who decided (`decided_by`: `paths`, `api`, `subscription`, `hash`, `cached`) and, for a hash pick, why the model did not answer. Settings `router_llm`, `router_model`, `router_daily_usd`, `decider_model`; config `models.router_api_key_file`. The optional bge-m3 embedder is no longer on the routing path: it only serves the background backfill of vectors.
- **Specialist first.** The role is read from the request first (the paths it names, then the router, then the hashed scorer); the thread's area only breaks a tie. The thread then comes through the role: the best-matching open thread in the role's areas, else the role's default thread. Binding and checker roles still run only when named.
- **The router on the worker's subscription.** *Worker:* when the hub's own router call can't run, the hashed scorer picks at once and, if the worker is online, the same question is queued for it; the worker answers it with a no-tools Claude Code run on its own sign-in (on the decider model and effort), and a job not yet claimed is re-picked when the answer clears the gate's rules. Setting `router_subscription`.
- **Model check and usage.** `hub.py model-check start|run|report|stop` runs the router's test set through two models, once, and reports; `hub.py usage --days N` lists job-hours, rate-limit hits and spend per day.

### Credit and fall-back
- **Credit first.** *Worker:* every Claude Code run (a job, a resume, a top-up, the advisor and reviewer side runs) can use a prepaid API key, kept in a file the worker alone reads and placed only in that run's environment. A local ledger reserves and charges each run; the run goes to the subscription instead when the key is missing, the stop is reached, the API refused the key or credit, or the ledger can't be read. The job and the worker's line in the panel say which path and why. worker.json: `credit_first`, `api_key_file`, `api_stop_usd`, `api_run_max_usd`, `api_side_max_usd`, `api_models`, `api_effort`, `api_cooloff_hours`, `api_env_scrub`.
- **Credit ledger.** One budget for the console agent, evals and the worker's credit runs, counted from a Console reading you post (`hub.py credit-reading`, the `credit_reading` tool, `POST /api/credit/reading`): what is left, the room above a reserve, the pace to the expiry, and the console's cap derived from it. Settings `credit_monthly_usd`, `credit_balance_usd`, `credit_balance_at`, `credit_expires_at`, `credit_next_grant_at`, `credit_reserve_usd`, `credit_first`, `credit_models`. The panel shows a Credit card and an API spend tile.
- **Hub tools on a credit run.** *Worker:* a credit run gets the hub's own MCP endpoint through a per-run config file (a hub client with scope `mcp` alone, worker.json `mcp_token_file`), so the job can route, attach notes and use the infra ledger; a subscription run does not.
- **Every API path falls back when the credit stops.** The API's refusal (a 400 "credit balance is too low", a 402, a billing error) or the hub's own stop (the ledger at the reserve, or expired) is one trigger. On it, console jobs and hub-skill jobs go to the worker's subscription through the normal gate instead of failing, a console job's clarifying question goes to the worker's advisor, the router uses the hashed scorer (and the subscription router), and the runner, evals and the model check make no call. The panel's Credit card shows the stop and its reason. `hub.py redispatch ID...` dispatches failed top-level jobs again as new jobs that supersede them.

### Jobs: finished means verified
- **Reconciler.** A job that ended is not finished until facts say so: its last reply is not a hand-off, every PR it opened is merged or closed with a passed review on its current head, nothing is unpushed and no worktree is left on the worker, its infra ledger claims are recorded or released, and the install steps a merged PR lists are in place. Each false fact is a reason code on the job; the panel's Unfinished block lists them. Setting `reconcile`: `off`, `report` (default) or `continue` (one bounded continuation job per unfinished job, through the normal gate; you are asked once instead when the rules would hold the original). A job is settled by facts, by a successor (`supersedes`), or by you (`settle_job`, the panel's Settle form, `hub.py settle`). `hub.py reconcile --report` lists findings without changing anything. *Worker:* supplies the git and GitHub facts on its heartbeat, so the hub server needs no GitHub credential.
- **Declared effects.** `dispatch(effects=[...])` names what a job does, from a closed list (`repo-edit`, `repo-delete`, `server-change`, `db-write`, `firewall`, `dns`, `message`, `money`, ... an unknown value is refused). A hold at the gate is relaxed only by declared effects and locks, never by reading the goal's words; goal text that mentions a held item the job did not declare waits for you, and no reviewer answer can approve it. Sub-jobs inherit their parent's held effects. Locks come from a job's structure only: a path that appears only in the goal's text is a lock note for the reviewer, not a lock.
- **Cancel means stop.** *Worker:* cancelling a running job ends its whole process tree on the worker, keeps the worktree and reports what was left (branch, head, unpushed commits); the hub refuses the job's writes from the cancel on. Its locks stay held until the stop is confirmed.
- **Check records per commit.** Reviews, verifier and security runs record their result against the exact commit they checked (`check_record` / `check_status`, `GET /api/checks?sha=`); a passed check of the same or wider scope is not re-run on that commit, and a new commit has no record.
- **Context and tokens.** Per-turn token counts per job (counts, model ids and tool names only, never text) from the worker's heartbeats and the console agent's spend reports. Every job view carries its context % against the model's window, its peak, compactions, and a state (`ok`, `compact`, `critical`) at the thresholds `context_compact_pct` (40) and `context_critical_pct` (80); `GET /api/jobs/<id>/tokens` returns the waterfall, and the panel shows a gauge per running job and a token waterfall per opened job. The Limits card adds tokens per worker per day. *Worker:* reads the records from the job's Claude Code transcripts and compacts past the threshold.
- **Narrower default locks.** Roles lock the services and files they install, not a whole host; a `host:H` lock covers every key on H, and a `!key` excludes a subtree of a broader lock. Builder roles run beside each other; a binding ops role still never runs beside an install on its host.

### Harness
- **Generic held-rules.** The database-name pattern, the message-desk name and tool names and the console's PHP define names now come from config keys (`approver.db_names`, `approver.desk_prefixes`, `approver.desk_tools`, `console.key_define` / `console.base_define` / `console.prices_const`); the built-in rules know only the generic words.
- `pwhub.py setup --hub-bind HOST:PORT` and `--panel-port PORT` move the two listeners (defaults `127.0.0.1:8789` and `8790`); `start`, `doctor`, `dispatch` and `show` read them from the written config (and Docker's environment) instead of fixed ports, and the panel's allowed hosts follow the panel port.

## 1.18.0 — 2026-11-14

First public release.

- **Works without an API key.** A dispatch with no skill runs on the worker as `claude-code` (behind the pre-run gate) unless `data/runner.env` holds an `ANTHROPIC_API_KEY` for the hub-side planner (`dispatch.default_skill`, default `auto`).

- **Thread router.** Each request is scored against the open threads: half the score is the similarity to the thread's centroid, half to its closest note. Thresholds are fixed per model. Embeddings use built-in hashed vectors (no GPU), or optionally bge-m3 through `worker/embedder.py` or Ollama.
- **Job tree.** Jobs run on a worker PC through Claude Code, with:
  - a pre-run gate: every job waits for approval;
  - binding roles that always wait for you;
  - locks and parallel slots;
  - roles with a role router;
  - retries that resume where an attempt stopped;
  - questions answered in the panel.
- **Auto-approver and auto-advisor.** Both are off by default, and both respect a held list.
- **Physical transmitters on the held list.** A `tx:` lock is always held. The optional `transmitters` module also holds goals that ask to key a transmitter (generic wordings only). Add your own lock kinds and wordings under `transmitters.*`.
- **Infra ledger.** Check, claim and record changes, with drift and handoffs. An approval gate for chosen ledger kinds is an optional module.
- **Chat registry** for a browser extension that syncs chat titles.
- **Control panel** (PHP): Waiting on you, Now running, the job ledger, threads, workers, the infra ledger and events. It has a sign-in with a generated password, a login lockout and CSRF protection. A Limits card shows jobs and worker hours per day, week and month against each limit, and the layout holds from phone to 4K.
- **Optional modules:** API console agent, downtime evals, inventory, an external ledger, and feeds.
- **Harness:** `pwhub.py setup | start | stop | doctor | demo | show`, Docker Compose, worker installers for Windows, Linux and macOS, a mock worker and demo mode.
