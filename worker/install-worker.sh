#!/usr/bin/env bash
# PW Hub worker installer for Linux and macOS.
#   bash worker/install-worker.sh --hub http://127.0.0.1:8789 --token-file data/secrets/worker.token \
#     --name workstation --owner "Sam" --repo ~/code/my-repo
# Checks python3 >= 3.10, git and the claude CLI, writes ~/.pw-hub/worker.json (0600) and installs a pass every
# 60 s: a systemd --user timer on Linux, a launchd agent on macOS. --uninstall removes it.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
DEST="$HOME/.pw-hub"
CONF="$DEST/worker.json"
UNIT=pw-hub-worker
LABEL=local.pw-hub.worker
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

HUB='' TOKEN="${PWH_WORKER_TOKEN:-}" REPO='' OWNER='' NAME='' SLOTS='' UNINSTALL=0

die() { printf 'install-worker: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --hub) [ $# -ge 2 ] || die "--hub needs a value"; HUB=$2; shift 2 ;;
    --hub=*) HUB=${1#*=}; shift ;;
    --token) [ $# -ge 2 ] || die "--token needs a value"; TOKEN=$2; shift 2 ;;
    --token=*) TOKEN=${1#*=}; shift ;;
    --token-file) TOKEN=$(tr -d '[:space:]' < "${2:?--token-file needs a path}"); shift 2 ;;
    --token-file=*) TOKEN=$(tr -d '[:space:]' < "${1#*=}"); shift ;;
    --repo) [ $# -ge 2 ] || die "--repo needs a value"; REPO=$2; shift 2 ;;
    --repo=*) REPO=${1#*=}; shift ;;
    --owner) [ $# -ge 2 ] || die "--owner needs a value"; OWNER=$2; shift 2 ;;
    --owner=*) OWNER=${1#*=}; shift ;;
    --name) [ $# -ge 2 ] || die "--name needs a value"; NAME=$2; shift 2 ;;
    --name=*) NAME=${1#*=}; shift ;;
    --slots) [ $# -ge 2 ] || die "--slots needs a value"; SLOTS=$2; shift 2 ;;
    --slots=*) SLOTS=${1#*=}; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

case "$(uname -s)" in
  Linux) OS=linux ;;
  Darwin) OS=macos ;;
  *) die "Linux or macOS only (Windows: install-worker.ps1)" ;;
esac

# ------------------------------------------------------------------ uninstall
if [ "$UNINSTALL" = 1 ]; then
  if [ "$OS" = linux ]; then
    systemctl --user disable --now "$UNIT.timer" 2>/dev/null || true
    rm -f "$UNIT_DIR/$UNIT.timer" "$UNIT_DIR/$UNIT.service"
    systemctl --user daemon-reload 2>/dev/null || true
  else
    launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
    rm -f "$PLIST"
  fi
  printf 'PW Hub worker timer removed. Jobs already running finish on their own.\n'
  printf '%s (worker.json with the token, logs, job state) is kept: delete it yourself if you want it gone.\n' "$DEST"
  exit 0
fi

# ------------------------------------------------------------------ checks
PY=$(command -v python3 || true)
[ -n "$PY" ] || die "python3 not found (3.10 or newer)"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "python3 is $("$PY" -c 'import platform; print(platform.python_version())'); 3.10 or newer is needed"
command -v git >/dev/null 2>&1 || die "git not found"
CLAUDE=$(command -v claude || true)
[ -n "$CLAUDE" ] || die "the claude CLI (Claude Code) is not on PATH: install it, run \`claude\` once and /login"
CC_VERSION=$("$CLAUDE" --version 2>/dev/null | head -n 1 || true)
[ -n "$CC_VERSION" ] || die "\`claude --version\` failed: is Claude Code installed correctly?"
if ! command -v gh >/dev/null 2>&1; then
  printf 'note: gh (GitHub CLI) not found: finished worktrees are kept until it can check their PRs\n'
fi
[ -z "$SLOTS" ] || case "$SLOTS" in *[!0-9]*) die "--slots: a number from 1 to 8" ;; esac
[ -z "$NAME" ] || case "$NAME" in *[!A-Za-z0-9._-]*) die "--name: letters, digits, . _ -" ;; esac

if [ -z "$REPO" ] && ! [ -f "$CONF" ]; then
  die "--repo <the checkout jobs branch from> is needed the first time"
fi
if [ -n "$REPO" ]; then
  REPO=$(cd "$REPO" 2>/dev/null && pwd) || die "--repo: no such directory"
  git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || die "--repo: $REPO is not a git checkout"
  # jobs run with your rights: never point them at the hub's own checkout (its data/ holds the panel token)
  [ ! -f "$REPO/pwhub.py" ] || die "--repo: give the repository jobs should work in, not the PW Hub checkout"
fi

mkdir -p "$DEST"
chmod 700 "$DEST"

HAVE_TOKEN=$("$PY" - "$CONF" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding='utf-8-sig'))
except (OSError, ValueError):
    d = {}
print(1 if isinstance(d, dict) and d.get('token') else 0)
PY
)
if [ -z "$TOKEN" ] && [ "$HAVE_TOKEN" != 1 ]; then
  [ -t 0 ] || die "no token yet: pass --token or set PWH_WORKER_TOKEN (hub.py add-client <name> --scopes worker,ingest)"
  printf 'Hub client token (scopes worker,ingest; input hidden): '
  IFS= read -rs TOKEN
  printf '\n'
  [ -n "$TOKEN" ] || die "no token given"
fi

# ------------------------------------------------------------------ worker.json (0600; the token is never printed)
PWI_HUB="$HUB" PWI_TOKEN="$TOKEN" PWI_REPO="$REPO" PWI_OWNER="$OWNER" PWI_NAME="$NAME" PWI_SLOTS="$SLOTS" \
PWI_CLAUDE="$CLAUDE" PWI_HOME="$HOME" "$PY" - "$CONF" <<'PY'
import json, os, sys
conf = sys.argv[1]
try:
    cfg = json.load(open(conf, encoding='utf-8-sig'))
except (OSError, ValueError):
    cfg = {}
cfg = cfg if isinstance(cfg, dict) else {}
e = os.environ.get
if cfg.get('token') and not cfg.get('name') and not e('PWI_NAME'):
    # an install from before worker.json had a name: guessing one would stop every claim
    sys.exit('install-worker: worker.json has no name yet: pass --name with the hub's worker.name')
for key, var in (('hub', 'PWI_HUB'), ('token', 'PWI_TOKEN'), ('repo', 'PWI_REPO'), ('owner', 'PWI_OWNER'),
                 ('name', 'PWI_NAME')):
    if e(var):
        cfg[key] = e(var).rstrip('/') if key == 'hub' else e(var)
if e('PWI_SLOTS'):
    cfg['slots'] = max(1, min(8, int(e('PWI_SLOTS'))))
if not cfg.get('hub'):
    sys.exit('install-worker: --hub https://<your hub> is needed the first time')
cfg.setdefault('name', 'workstation')             # must match the hub's worker.name
cfg.setdefault('claude', e('PWI_CLAUDE'))         # full path: the timer's PATH is not your shell's
cfg.setdefault('idle_minutes', 30)
cfg.setdefault('max_minutes', 360)
cfg.setdefault('ingest_transcripts', False)
cfg.setdefault('slots', 5)
cfg.setdefault('work_root', os.path.join(e('PWI_HOME'), 'claude-work'))
tmp = conf + '.tmp'
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, 'w', encoding='utf-8') as f:
    json.dump(cfg, f, indent=2)
os.chmod(tmp, 0o600)
os.replace(tmp, conf)
print('worker.json: hub', cfg['hub'], '| name', cfg['name'], '| repo', cfg.get('repo'), '| slots', cfg['slots'],
      '| owner', cfg.get('owner') or '(not set: prompts say "the owner"; re-run with --owner)')
PY

# ------------------------------------------------------------------ the script
if [ -f "$DEST/hub_worker.py" ]; then
  cp -p "$DEST/hub_worker.py" "$DEST/hub_worker.py.bak-$(date +%Y%m%d-%H%M)"
fi
cp "$HERE/hub_worker.py" "$DEST/hub_worker.py"

# ------------------------------------------------------------------ the timer: one pass a minute
if [ "$OS" = linux ]; then
  systemctl --user show-environment >/dev/null 2>&1 \
    || die "no systemd user session here. Run the pass from cron instead: * * * * * $PY $DEST/hub_worker.py"
  mkdir -p "$UNIT_DIR"
  # systemd unit values: backslash and double quote escaped inside "...", % doubled (specifiers)
  sdq() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/%/%%/g'; }
  cat > "$UNIT_DIR/$UNIT.service" <<EOF
[Unit]
Description=PW Hub worker pass (claims jobs into slots)

[Service]
Type=oneshot
WorkingDirectory=$(printf '%s' "$DEST" | sed 's/%/%%/g')
Environment="PATH=$(sdq "$PATH")"
ExecStart="$(sdq "$PY")" "$(sdq "$DEST/hub_worker.py")"
# the slot processes a pass starts run on after it ends
KillMode=process
TimeoutStartSec=1h
EOF
  cat > "$UNIT_DIR/$UNIT.timer" <<EOF
[Unit]
Description=PW Hub worker pass every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=10s

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now "$UNIT.timer" >/dev/null
  printf 'timer: %s.timer (systemd --user, every minute)\n' "$UNIT"
  ME=${USER:-$(id -un)}
  if [ "$(loginctl show-user "$ME" -p Linger --value 2>/dev/null || true)" != yes ]; then
    printf 'note: jobs stop when you log out. To keep the worker running: sudo loginctl enable-linger %s\n' "$ME"
  fi
else
  xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
  mkdir -p "$(dirname "$PLIST")"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml "$PY")</string>
    <string>$(xml "$DEST/hub_worker.py")</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml "$DEST")</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$(xml "$PATH")</string></dict>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$(xml "$DEST/launchd.err")</string>
</dict>
</plist>
EOF
  chmod 644 "$PLIST"
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl load "$PLIST"
  printf 'LaunchAgent: %s (every 60 s)\n' "$LABEL"
fi

"$PY" "$DEST/hub_worker.py" || true
printf 'PW Hub worker installed (%s). Log: %s/worker.log\n' "$CC_VERSION" "$DEST"
