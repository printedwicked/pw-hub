# PW Hub

A self-hosted hub between your Claude chats and the work you want done on your own machines.

- **Routes every chat into a thread.** Your chats call the hub's MCP connector. It matches each request to an ongoing thread, so the next chat picks up where the last one stopped.
- **Runs agent jobs on your PC, behind a gate.** A chat can queue a job. A worker on your PC runs it with Claude Code, in its own git worktree, with a role you define. Nothing runs until you approve it in the control panel.
- **Keeps a ledger of infrastructure changes.** Ports, services, containers and firewall rules: what each session claimed, changed and why. Two chats never change the same thing without knowing about each other.
- **Gives you one control panel.** Waiting approvals, running jobs with their live step, threads, workers, the ledger and the event stream, on a page that only listens on your machine.

![The control panel in demo mode](docs/screenshots/panel-today.png)

> PW Hub runs code on your machine on behalf of AI agents. Read [SECURITY.md](SECURITY.md) before you expose anything beyond localhost.

## Quickstart (about ten minutes)

You need either:

- **Docker** with the compose plugin, or
- for the plain install: **Python 3.10+** with venv, plus **PHP 8.1+** with the mbstring extension. On Debian or Ubuntu:

  ```sh
  sudo apt update && sudo apt install -y git python3 python3-venv php-cli php-mbstring php-curl
  ```

```sh
git clone https://github.com/printedwicked/pw-hub.git
cd pw-hub
```

### With Docker

```sh
export PWHUB_UID=$(id -u) PWHUB_GID=$(id -g)      # so ./data stays yours (Linux/macOS)
docker compose run --rm hub python pwhub.py setup # a few questions; prints tokens and the panel password once
docker compose up -d
docker compose exec hub python pwhub.py doctor
```

### Without Docker

```sh
python3 pwhub.py setup     # makes .venv when the packages (mcp, uvicorn) are missing, then asks a few questions
python3 pwhub.py start     # hub on 127.0.0.1:8789, panel on 127.0.0.1:8790
python3 pwhub.py doctor
```

Those are the defaults. `setup --hub-bind HOST:PORT` and `--panel-port PORT` move the two listeners; `start`, `doctor`, `dispatch` and `show` read the addresses back from `data/hub-config.json` (`hub.bind`, `panel.url`), so every command agrees on them.

On Windows, use `py pwhub.py …` instead of `python3 pwhub.py …`. PHP on Windows ships with mbstring turned off: in your `php.ini` (`php --ini` shows which file; copy `php.ini-development` to `php.ini` if there is none) uncomment `extension_dir = "ext"` and `extension=mbstring` (and `extension=curl`). `start` does not start the panel without it, and `doctor` says so.

### The API key (optional)

Jobs on your PC need no API key: the worker uses Claude Code with your own sign-in. One job type runs on the hub itself: `orchestrate`, which plans a goal into sub-jobs with the Anthropic Messages API, through `hub/runner.py`. It reads its key from **`data/runner.env`** (create it yourself; keep it private, `chmod 600` on Linux/macOS):

```sh
ANTHROPIC_API_KEY=sk-ant-...
```

Without that file, a dispatch that names no skill (and that no role matches) goes to the worker as `claude-code` and waits for your approval, like `pwhub.py dispatch`. With the key, it goes to `orchestrate`. The runner reads the file on every pass, so there is nothing to restart. `dispatch.default_skill` in [docs/configuration.md](docs/configuration.md) changes this.

### What setup asks

1. **Your name.** Prompts and rules use it, for example "held for Sam".
2. **Your timezone.**
3. **Local only, or a public HTTPS URL.** Local is the default. claude.ai can only reach the hub through your own HTTPS URL; [SECURITY.md](SECURITY.md) shows a safe way to set one up.
4. **The worker's name, and how it reaches Claude.** Either Claude Code signed in with your own plan, or your own API key.

Then it writes `data/hub-config.json`, makes three tokens (connector, panel and worker) and a panel password, and prints:

- the **connector URL**, for claude.ai under Settings > Connectors, or `claude mcp add` for Claude Code;
- **lines to paste** into your Claude project or custom instructions;
- the **worker install command** for Windows, Linux or macOS.

`python3 pwhub.py show` prints the connector URL and the paste lines again. It never makes new tokens.

### Try it with mock data first

```sh
python3 pwhub.py demo                         # Docker: docker compose run --rm hub python pwhub.py setup --demo --yes && docker compose up -d
```

Run it in a fresh clone (or before `setup`). `demo` runs `setup --demo` and then starts the hub itself, so there is no
`start` to run after it (with Docker it only seeds: `docker compose up -d` starts the containers). It loads mock
threads and jobs in every state into an empty hub; on a hub that already has data it loads nothing. Open http://127.0.0.1:8790/ and sign in with the printed password. To see a job go through the gate without Claude:

1. Queue a harmless job. It waits under **Waiting on you** in the panel:

   ```sh
   python3 pwhub.py dispatch "Write hello to a file named hello.txt" --skill builder
   ```

2. Approve it in the panel.
3. Run the mock worker. It claims the job and finishes it without executing anything:

   ```sh
   python3 worker/mock_worker.py --hub http://127.0.0.1:8789 --token-file data/secrets/worker.token --name workstation --once
   ```
   (`workstation` is the demo's worker; after your own `setup`, use the worker name you picked: setup prints the exact line.)

## Install the worker

The worker runs on the PC where Claude Code is installed. It pulls jobs from the hub and never listens on the network. Each job runs headless (`claude -p`) in its own git worktree of the repository you name, and gets a role from `hub/roles/`.

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File worker\install-worker.ps1 -Hub http://127.0.0.1:8789 -TokenFile data\secrets\worker.token -Name workstation -Owner "Sam" -Repo C:\code\my-repo
```

```sh
# Linux / macOS
bash worker/install-worker.sh --hub http://127.0.0.1:8789 --token-file data/secrets/worker.token --name workstation --owner "Sam" --repo ~/code/my-repo
python3 pwhub.py doctor --worker
```

**Your Claude access is your own.** PW Hub ships no credentials. The worker uses either your Claude Code sign-in or an API key in its own environment. You are responsible for using your Claude subscription or API key within Anthropic's current terms for automated use. Read them yourself: the [Consumer Terms](https://www.anthropic.com/legal/consumer-terms), the [Commercial Terms](https://www.anthropic.com/legal/commercial-terms) and the [Usage Policy](https://www.anthropic.com/legal/aup).

## How a job runs

```
chat ──MCP──► hub ──► job (needs_human: the pre-run gate) ──you approve in the panel──► queued
                                                                                          │
worker on your PC ◄── claim (locks, slots, roles) ◄───────────────────────────────────────┘
   └─ claude -p in a fresh worktree ─► branch, PR, report ─► hub ─► done / NEEDS_HUMAN question / failed
```

- **Gates.** Every worker job waits for your approval (the pre-run gate). A role marked `binding` always waits. The optional auto-approver (off by default) may approve a job, but never one on the **held list**: spending money, permanent deletes, gated infrastructure, or work that can't be tied to something you asked for.
- **Questions.** A job that needs a decision stops with `NEEDS_HUMAN: <question>` and offers options. You answer it in the panel.
- **Locks and slots.** Jobs declare what they touch, for example `repo:src` or `host:server`. Two jobs whose locks overlap never run at the same time. The worker runs up to five jobs at once.
- **Roles.** `hub/roles/*.md` are ordinary Claude Code subagents. `hub/skills/skill-overrides.json` gives each one its default locks, the thread areas it owns, and its flags. A job left generic goes to the role that owns its thread, or to the closest match by embedding.

## Routing

One request, one decision: the role that should do the work, the thread it belongs to, and (for a job) the worker tier. The role is read from the request first: the paths it names, then the router, then the hashed scorer; the thread's area only breaks a tie. The thread then comes through the role: the best-matching open thread in that role's areas.

- **The router (optional).** With an Anthropic API key in `models.router_api_key_file`, the hub makes one cached model call over the open threads and routable roles and validates the reply against those lists before it uses it. It has a daily budget (`router_daily_usd`) and a per-client rate; `route()` reports who decided (`decided_by`) and, when the model did not answer, why.
- **The hashed scorer.** This is the default and the fall-back: built-in hashed vectors scored against each thread's centroid and closest note, with fixed thresholds, no GPU and no key. Whenever the router can't run (no key, over budget, the API down, your credit stopped), it answers at once, so a dispatch never waits.
- **The worker's subscription.** When the hub's own call can't run and the worker is online, the hub also queues the question for the worker, which answers it with a no-tools Claude Code run on your own sign-in; a job not yet claimed is re-picked if the answer clears the gate's rules (setting `router_subscription`).
- **The model floor.** Nothing the hub drives runs below `claude-opus-5-5` at `medium` effort: the router, the reviewer and advisor, the console agent, worker jobs. A lower model or effort is refused, never used, never silently upgraded ([docs/configuration.md](docs/configuration.md), `models.*`).
- **bge-m3 (optional).** `worker/embedder.py` (Ollama) or `worker/embedder_torch.py` (PyTorch, GPU) serve bge-m3 vectors; set `embedder.url` to use them. Since 1.32 they are not on the routing path: the runner backfills thread vectors with them in the background, and the one-time model check uses them as a baseline.

## Talking to the hub without Claude

The panel and `pwhub.py` cover the common actions:

```sh
python3 pwhub.py dispatch "GOAL"            # queue a job for the worker
python3 pwhub.py setting auto_approve off   # show or change a hub setting
python3 pwhub.py hub clients                # any hub.py command, with this install's config
python3 pwhub.py hub reconcile --report     # what the reconciler finds unfinished (writes nothing)
python3 pwhub.py hub settle 12 --reason "merged by hand"   # mark a job settled
python3 pwhub.py hub redispatch 12          # a failed top-level job again, as a new job that supersedes it
python3 pwhub.py hub credit-reading --balance 80 --expires 2027-01-01   # start the API credit ledger from a Console reading
python3 pwhub.py hub usage --days 14        # job-hours, rate-limit hits and spend per day
```

With Docker, prefix them with `docker compose exec hub python`.

The REST API (`/api/*`, bearer token) is what the panel uses. The calls below need the **panel's** token (in `data/panel/panel.json`); the connector token only works for MCP, and the worker token only for the worker's own calls. The main calls are:

- `POST /api/route {"text": …}` routes a request to a thread (scope `read`).
- `POST /api/dispatch {"goal": …, "skill"?: …, "worker"?: …}` queues a job (scope `dispatch`). With no skill, the role router picks one; with no clear pick it falls back to `dispatch.default_skill` (see [The API key](#the-api-key-optional)).
- `POST /api/jobs/<id>/resolve {"decision": "approve"|"decline", "answer"?: …}` approves or declines a job (scope `resolve`, panel only).
- `GET /api/summary` and `GET /api/jobs/<id>` return the hub summary and one job (scope `read`).

`hub/hub_http.py` lists every route in `build_app()`.

## Tests

Standard-library scripts; each exits 1 on any failure. From the repository root: `for t in hub/tests/test_*.py; do python3 "$t"; done` (Windows: `Get-ChildItem hub\tests\test_*.py | ForEach-Object { python $_.FullName }`). `test_public_smoke.py` needs the hub's dependencies (`pip install -r hub/requirements.txt`, or the `.venv` setup makes); `python3 hub/tests/bench_hot_paths.py` times route / claim / summary. CI runs the same on every PR.

## Documentation

- [Architecture](docs/architecture.md): the pieces and how a request flows through them.
- [Configuration reference](docs/configuration.md): every key in `hub-config.json`, the optional modules, and the hub settings.
- [Upgrading](docs/upgrading.md)
- [Security](SECURITY.md): what a worker can do, the gates, and how to expose the connector safely.
- [Contributing](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Changelog](CHANGELOG.md)

## Screenshots

All screenshots use the demo's mock data.

| Waiting | Threads |
|---|---|
| ![The Waiting view: now running, with each job's heartbeat, and what waits on you](docs/screenshots/panel-today.png) | ![Threads and the job ledger](docs/screenshots/panel-threads.png) |

| Map | Net |
|---|---|
| ![The Map view: each thread a plaza around the hub, newest first in the list](docs/screenshots/panel-map.png) | ![The Net view: the router's threads as neurons, read-only](docs/screenshots/panel-net.png) |

## License

Copyright © 2026 Printed Wicked.

PW Hub is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License, version 3 ([LICENSE](LICENSE)). If you run a modified version for other people over a network, you must offer them its source.

The bundled fonts (Barlow and IBM Plex Mono) are under the SIL Open Font License 1.1; see `panel/fonts/`.
