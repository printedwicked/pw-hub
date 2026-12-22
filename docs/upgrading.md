# Upgrading

PW Hub keeps its state in `data/` (the SQLite database, your config, the panel settings and the secrets). The code is everything else, so an upgrade replaces code and keeps `data/`.

1. **Back up `data/`**, for example `tar czf pw-hub-data-$(date +%F).tgz data/`. The hub can stay running while you do this: SQLite in WAL mode takes a consistent copy.
2. **Get the new code.** Run `git pull` and check `CHANGELOG.md` for notes on the version.
3. **Restart.** The hub migrates its database on start: new tables and columns are added, and nothing is dropped.
   - Docker: `docker compose build && docker compose up -d`
   - Plain: `python3 pwhub.py stop && python3 pwhub.py start`
4. **Reload skills and roles** if they changed: `python3 pwhub.py hub sync-skills hub/skills hub/roles` (Docker: `docker compose exec hub python pwhub.py hub sync-skills hub/skills hub/roles`).
5. **Update the worker:** on the worker PC, run the same install command as before. It keeps worker.json and replaces hub_worker.py. An older worker keeps working against a newer hub, but it does not answer route requests, send token records or stop a cancelled session: those need the matching worker.
6. **Check:** `python3 pwhub.py doctor`.

**From 1.18.0 to 1.33.0.** Nothing to migrate by hand: the hub adds its new tables (check records, route requests, token records) and columns on start. Settings new in this release take their defaults until you set them (`reconcile` is `report`, `credit_first` is `on` but does nothing without a key file on the worker, the router has no key until you give it one). See `CHANGELOG.md`.

**From 1.33.0 to 1.41.0.** Nothing to migrate by hand: the hub adds its new columns (CI checks on PR heads, the job's model, source and fuse) on start. New settings take their defaults (the token fuse at 2M / 5M tokens, compaction at 120k, `selfhosted_auto_roles` is `analyze,write` but does nothing until a worker reports a local model). Reinstall the worker for the CI hand-off, the fuse and the local model. See `CHANGELOG.md`.

**Your edits.** Your own roles and skill overrides live in `hub/roles/` and `hub/skills/skill-overrides.json`. Keep them in your own branch or fork, and merge the upstream changes into it.

**Rolling back.** Stop the hub, put the old code back (`git checkout <tag>`), restore `data/` from the backup, and start the hub again.
