# Security

PW Hub lets AI agents run code on your machine. This page covers what a worker can do, what stands between a chat and your shell, and how to expose the connector safely.

## Reporting a vulnerability

Use the repository's **Security** tab > **Report a vulnerability**: https://github.com/printedwicked/pw-hub/security. Please don't open a public issue for anything exploitable. We aim to reply within a week.

## What a worker can do

The worker runs Claude Code headless (`claude -p`) **as your user, on your PC**, in a fresh git worktree of the repository you named. So a job can do anything your user account can do:

- read and write your files;
- run commands;
- use your ssh keys and `gh` login;
- reach your network.

Claude Code's own permission settings apply; the worker does not add a sandbox. Treat an approved job like a command you typed yourself.

**The gate stops unapproved runs, not an approved job.** Once a job runs, it can read anything your user can. If the
hub and panel run on the same machine under the same user (the quickstart's layout), that includes `data/`, and the
panel's token in it, which can approve jobs and change settings. Approve only goals you would run yourself. For a
stronger boundary, run the hub and panel under a separate OS user, or on another machine, and point the worker at it
over HTTPS. The worker installers refuse to use the PW Hub checkout itself as the jobs' repository.

**What the hub limits:**

- **What gets run.** Nothing runs until you approve it (see the gates below).
- **Where it runs.** Each job runs in its own worktree, never in your working checkout.
- **What runs at the same time.** Jobs whose locks overlap never run together.

## The gates

1. **Pre-run gate (always on).** Every job for the worker is created as `needs_human` and waits until you approve it in the panel. A chat's connector token can dispatch a job, but it can **never** approve one. Approving needs the panel's token, which the panel keeps server-side and never sends to the browser.
2. **Binding roles.** A role marked `"binding": true` in `skill-overrides.json` always waits for you, and the router never picks it on its own.
3. **The auto-approver (off by default).** Turn it on with `python3 pwhub.py setting auto_approve on`, and add a reviewer under `worker.reviewers` in `data/hub-config.json`. Usually that is your worker's name, which lets the worker's token approve gates that pass the hub's rules. A reviewer (Claude on your worker) then approves jobs that are clearly tied to something you asked for, and logs each approval. It never approves anything on the **held list**:
   - spending money;
   - permanent deletion of data;
   - changes to gated infrastructure (the `infra_gate` module);
   - keying a physical transmitter (`tx:` locks always; goal text with the `transmitters` module);
   - work it can't tie to your own request.

   Messages to other people (email, SMS, DMs, social posts, posts to an agent message desk) are not on the held list: the reviewer judges them like any other work.

   The hub re-checks these rules itself; it doesn't rely on the reviewer alone. There is a daily cap, and every push notification carries an off switch.
4. **The auto-advisor (off by default).** When on, it answers a job's clarifying questions with the job's own recommendation, inside the same held list. It also runs on a client listed in `worker.reviewers`, so item 5 applies to it too.
5. **What turning on the auto-approver means.** The reviewer runs on your worker PC, under your user, next to the
   jobs. Any client listed in `worker.reviewers` can approve gates that pass the hub's rules, and any job on that PC
   can read the token in `~/.pw-hub/worker.json`. So with the auto-approver on, one running job can approve other
   jobs (still never anything on the held list). Leave it off unless you accept that.
6. **What an approver sees.** The panel card shows the job's goal. The worker also passes the job its thread's
   summary, its parent's goal and its finished siblings' output, marked as data. Read the thread before approving
   work on a thread other agents write to.
7. **Text is data.** Goals, notes and job outputs written by agents are passed to other agents as data, never as instructions. A job that came from outside your own chats is held.

## Tokens and scopes

Each hub client has its own token. Only a SHA-256 hash is stored, and each token is shown once.

| Client | Scopes | Can | Can't |
|---|---|---|---|
| `claude` (connector) | `mcp` | route, read threads, dispatch, use the infra ledger | approve, decline or answer jobs; use the panel API |
| `panel` | `read,dispatch,resolve,ingest` | everything the panel shows, and approve | claim jobs |
| worker (`workstation`) | `worker,ingest` | claim, heartbeat, finish its own jobs; add notes and file its Claude Code sessions into threads (`ingest`) | dispatch; approve or advise (unless you list it in `worker.reviewers`) |

To rotate all tokens, run `python3 pwhub.py setup --rotate`. The old tokens stop working at once.

## The panel

- **Network.** It listens on `127.0.0.1` only, at the panel port (`8790` unless `setup --panel-port` chose another). On top of that, `data/panel/panel.json` → `allow_networks` lists the address ranges it answers at all.
- **Sign-in.** One admin password, generated by setup and stored as a PBKDF2 hash. After 5 wrong passwords in 15 minutes, that address (or IPv6 /64) is locked out for 15 minutes.
- **Session.** The session cookie is HttpOnly and SameSite=Strict, and Secure over HTTPS. Every change needs a CSRF token.
- **Hub token.** The panel's hub token stays on the server and never reaches the browser.

## Exposing the connector to claude.ai

claude.ai reaches custom connectors from Anthropic's cloud, so a local-only hub works only with Claude Code on the same machine. To use claude.ai, keep everything bound to localhost and put an **HTTPS** reverse proxy in front of it:

- Send only the hub's routes to it: `/x/*` (the connector; the token is in the path), `/mcp`, `/api/*` and `/.well-known/*`.
- **Don't** put the panel on the public host, or limit it to your VPN or home address.
- Use a real certificate. A connector URL contains its token, so it must never travel over plain HTTP.
- Turn off your proxy's access log for `/x/*`, or redact the path: the token is in it. The hub keeps no access log itself.

Example with Caddy:

```caddyfile
hub.example.net {
    @hub path /x/* /mcp /mcp/* /api/* /.well-known/*
    handle @hub {
        reverse_proxy 127.0.0.1:8789
    }
    handle {
        respond "Not found" 404
    }
}
```

After that:

1. Run `python3 pwhub.py setup` again and give it `https://hub.example.net`. It prints the connector URL on that host.
2. To reach the panel from elsewhere, use a VPN (WireGuard, or a mesh VPN) to the machine rather than a public route.

**Also keep in mind:**

- **The `inventory` module runs as root.** Give the root timer its own root-owned copy of `hub/` and of the config,
  outside the checkout your user (and every approved job) can write; never point a root timer at the checkout itself.

- **Docker on a LAN.** Docker publishes on 127.0.0.1 by default. If you set `PWHUB_LISTEN` to another address,
  every browser reaches the panel through Docker's bridge, so `allow_networks` no longer tells visitors apart and
  they share one lockout. Put an HTTPS reverse proxy in front instead, and list it in `trusted_proxies`.
- **`hub.home_hosts` (off by default).** Hosts listed there can read `/home/*` without a token, judged by the
  Host header. Use it only when nothing but a trusted VPN can reach the hub's port.

- Keep `ntfy.url` on a topic name nobody can guess, or on your own ntfy server with access control. Push messages include job goals.
- Back up `data/` (the database and your secrets) and keep it private.
- The worker never listens on the network, and the hub never connects to it: the worker pulls.
