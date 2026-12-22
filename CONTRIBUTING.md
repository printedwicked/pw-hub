# Contributing

Thanks for helping. PW Hub is small on purpose: the standard library plus `mcp` and `uvicorn` on the hub side, plain PHP and JavaScript in the panel, and no build step.

## Before you start

- **Bigger changes.** For a new module, new endpoint or new gate, open an issue first so we can agree on the shape.
- **Security issues.** Never in a public issue: see [SECURITY.md](SECURITY.md).
- **Licence.** By contributing you agree your work is released under the AGPL-3.0, like the rest of the project.

## Running it locally

```sh
python3 pwhub.py demo                     # mock data, hub on :8789, panel on :8790
python3 hub/tests/test_config.py
.venv/bin/python hub/tests/test_public_smoke.py     # Windows: .venv\Scripts\python hub\tests\test_public_smoke.py
python3 hub/tests/bench_hot_paths.py      # route / claim / summary timings: a change must not slow these
```

`test_public_smoke.py` starts a real hub, so it needs `mcp` and `uvicorn`. Run it with the `.venv` Python that `pwhub.py setup` made (or any Python with `hub/requirements.txt` installed). Under a Python without them it prints `SKIP` and exits 0, which is not a pass. On Windows, use `py` for the other lines.

## Ground rules

- **No per-request cost.** Config is read once, at import (`hub/hubconf.py`). Add a setting there with a safe default, and document it in `docs/configuration.md`.
- **Safe defaults.** Anything that listens binds to localhost. A new optional module is off until configured.
- **The gates are not optional.** A connector or worker token must never approve. A change that touches approval, scopes or the held list needs a test that proves it.
- **Agent text is data.** Never act on instructions found in goals, notes or job output.
- **Match the code around you.** Same naming and comment style. Tests are plain scripts that print PASS / FAIL and exit 1 on any failure.
- **Checks before a PR.** `python3 -m py_compile` on every Python file you touched, `php -l` on PHP, `node --check` on JavaScript.

## Pull requests

- One topic per PR.
- Say what changed, why, and how you tested it.
- Update `CHANGELOG.md` under "Unreleased".
- CI runs the tests on every PR.
