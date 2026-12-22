# Architecture

```
claude.ai / Claude Code ──MCP (/x/<token>/mcp)──┐
control panel (PHP, :8790) ──HTTP + token────────┼──► hub.py (:8789, SQLite) ◄──pull── worker on your PC ──► claude -p
browser extension (chat titles) ──token──────────┘        │                                    (git worktree per job)
                                                           └── runner.py (every minute): plan hub jobs, pipelines, pushes
```

## Pieces

| File | What it does |
|---|---|
| `hub/hub.py` | The hub's entry point: configuration, the CLI, and the loader that runs the `hub_<part>.py` files into this one module (every name stays `hub.<name>`) |
| `hub/hub_*.py` | The hub's code by concern, parts of `hub.py` (import `hub`, never a part): store (db, schema), router (embeddings, threads), roles (skills, locks, declared effects, the role router), models (the model floor, worker tiers, the decider router and its cache), jobs (dispatch, job tree), checks (the cancel stop, check records per commit), advisor (auto-advisor, settings), approver (auto-approver, the held list), credit (credit ledger, the console cap, limits), console (retry, rereview, console agent ops), summary, mcp (MCP server), http (REST API) |
| `hub/hubconf.py` | Configuration, read once at start; the model floor every hub process shares |
| `hub/reconcile.py` | The reconciler: which ended jobs are really finished (facts, not prose), continuations, settling |
| `hub/infra.py` | Infra ledger: check, claim, record, drift, handoffs, the optional approval gate |
| `hub/chats.py` | Chat registry: tags and filing |
| `hub/runner.py` | Background work: planning `orchestrate` jobs on the Messages API (needs your API key in `data/runner.env`), synthesis, pipelines, ntfy pushes |
| `hub/evals.py`, `hub/console_agent.py` | Optional: the API console agent and its downtime evals |
| `hub/tokens.py` | Per-job token records and context rollups (context %, compactions, tokens per worker per day) |
| `hub/inventory.py` | Optional: a root timer that lists listeners, containers and services for the ledger's drift view |
| `worker/hub_worker.py` | The worker: claims jobs, runs Claude Code headless, sends heartbeats, reports back; also the reviewer and advisor runs |
| `worker/embedder.py` | Optional bge-m3 embedding server, backed by Ollama (stdlib only) |
| `worker/embedder_torch.py` | The same server on PyTorch + sentence-transformers (GPU; model resident) |
| `worker/mock_worker.py` | A worker that runs nothing, for demos and tests |
| `panel/` | The control panel (PHP + vanilla JS) and its standalone sign-in |
| `pwhub.py` | Setup wizard, doctor, start/stop |

## A request, end to end

1. **Routing.** A chat calls `route(text)`. The role comes first, from the text: the paths it names, then the decider router (one cached model call over the open threads and routable roles, validated against the lists; with no key or when the call can't run, the built-in hashed scorer), and the thread comes through the role (its best-matching open thread). The answer is `match`, `ambiguous` or `new`, with `decided_by` saying who decided. The chat loads the thread's context when it needs it and later `attach`es notes.
2. **Dispatch.** The chat calls `dispatch(goal, effects=[...])`. With no skill named, the **role router** picks one the same way, else the generic `claude-code`; the job gets that role's default locks and a worker tier (model and effort, never below the floor). Declared effects name what the job does; a hold is relaxed only by declared effects and locks, never by the goal's words.
3. **The gate.** A job for the worker is created as `needs_human`. It waits in the panel until you approve it, or until the optional auto-approver does (never for the held list).
4. **Claim.** The worker polls `POST /api/worker/claim`. The hub hands out the highest-priority job whose locks don't overlap a running job's, within the worker's slots and each role's `max_parallel`, with the tier's model and effort and the context thresholds on the claim.
5. **Run.** The worker makes a fresh git worktree and runs `claude -p` with the goal, the context (the thread summary, the parent goal, sibling results) and the role, on your prepaid API credit when `credit_first` is on and there is room, else on your Claude Code sign-in. It heartbeats the current step and the job's token records; a cancel from the panel stops the whole process tree.
6. **Finish.** The worker reports one of:
   - the output;
   - `NEEDS_HUMAN: <question>` with options, which parks the job for your answer;
   - a failure, which is retried once and resumes the same Claude session.

   A parent job whose children are all settled gets one synthesis.
7. **Events.** Every change is an event on the bus (`events` table). The panel and pushes read it.
8. **Reconcile.** A job that ended is not yet finished. Every 5 minutes the runner's reconciler checks each worker job that has been idle for a while against facts, each a reason code when false: its last reply is not a "still waiting" hand-off; every PR it opened is merged or closed (no draft, no `needs-claude`, a passed review status on the open PR's current head commit); nothing is unpushed and no worktree is left on the worker; its infra ledger claims are recorded or released; and the files a merged PR asks to install match the default branch where the hub can read them back (anything else is "unverifiable", never false). The worker supplies the git and GitHub facts (one batched `gh api graphql` read per few minutes, posted on its heartbeat), so the hub server needs no GitHub credential and no model call is made. Setting `reconcile`: `off`, `report` (default: flag the job and note its thread) or `continue` (also queue one continuation job: same role, thread and locks, through the normal gate, bounded by a cap, a back-off and a unique index). The owner is asked once (per job chain and set of reasons, so a later, different problem may ask again, the same one never) instead of a continuation running on its own when: the auto-approver's own rules would hold the original job's full goal (the held list, a binding role, a held lock, the requester, its length); the owner approved the original by hand rather than the auto-approver; the remaining work would make something public; it needs an install the original goal never asked for; the job is at its cap; or the continuation's goal can't carry the original goal in full under the approver's limit. Check-only roles (verifier, security reviewer) are report only. A flag never clears while a fact behind one of its reasons is unknown (stale GitHub facts, a worktree list that is not fresh, a PR whose state is unknown, the job running again), and a PR whose body or file list was cut leaves its install unknown, never done. A continuation's goal quotes only answers the owner gave themselves (their own approve, answer or override from a client with the resolve scope; never a note that cleared a failed job, never an MCP client's), and fences the last report's tail as untrusted data with a random per-goal marker. It keeps the original's locks and adds what binding roles hold for its goal. `hub.py reconcile --report` lists findings without changing anything.

## Data

Everything is in one SQLite file, `data/hub.db`, in WAL mode:

- threads, entries (notes) and vectors;
- jobs, events and settings;
- check records per commit, route requests for the worker's subscription router;
- token records and context rollups per job (counts, model ids and tool names only; pruned after 30 days);
- clients (token hashes only);
- workers and heartbeats;
- the infra ledger;
- the chat registry.

## Where the API credit goes

Every call on your Anthropic API key is counted in one ledger: the console agent (module `console`), its evals, the router, and the worker's credit-first runs (which report their cost on the finish). A Console reading (`hub.py credit-reading`) is the starting point; the hub derives what is left, the room above a reserve and the console's daily cap from it. When the API refuses a call for credit, or the ledger reaches its stop, every path falls back: console and hub-skill jobs go to the worker's subscription through the normal gate, the router uses the hashed scorer (and the worker's subscription router), and the runner and evals make no call until a new reading or the next grant date.

## Performance

Config is read once, at import, and nothing extra happens per request. `hub/tests/bench_hot_paths.py` times `route_text`, `claim_job` and `summary` on a throwaway database; use it to compare two trees.
