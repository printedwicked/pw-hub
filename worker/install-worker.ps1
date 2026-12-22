<#
  PW Hub worker installer for Windows. Run once from the checkout in a normal PowerShell:
    powershell -ExecutionPolicy Bypass -File worker\install-worker.ps1 -Hub http://127.0.0.1:8789 `
      -TokenFile data\secrets\worker.token -Name workstation -Owner "Sam" -Repo C:\code\my-repo
  Writes %USERPROFILE%\.pw-hub\worker.json (readable by you only) and a scheduled task that runs a pass every
  minute. Optional: -Embedder [-EmbedBind 127.0.0.1:8798] [-EmbedAllow CIDR] for the bge-m3 embedder
  (served by Ollama; add -EmbedTorch for the PyTorch version).
  Re-running keeps settings you don't pass. The token is never printed.
#>
param(
  [string]$Token = '',
  [string]$TokenFile = '',
  [string]$Hub = '',
  [string]$Repo = '',
  [string]$Owner = '',
  [string]$Name = '',
  [int]$Slots = 0,
  [switch]$Embedder,
  [Alias('Bind')][string]$EmbedBind = '127.0.0.1:8798',
  [string]$EmbedAllow = '',
  [switch]$EmbedTorch,
  [switch]$NoEmbedder
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dst  = Join-Path $env:USERPROFILE '.pw-hub'
$withEmbedder = $Embedder -and -not $NoEmbedder
New-Item -ItemType Directory -Force -Path $dst | Out-Null
# keep the running worker's script before replacing it (slot processes started from it keep running)
$cur = Join-Path $dst 'hub_worker.py'
if (Test-Path $cur) { Copy-Item $cur (Join-Path $dst ("hub_worker.py.bak-" + (Get-Date -Format 'yyyyMMdd-HHmm'))) -Force }
Copy-Item (Join-Path $here 'hub_worker.py') $dst -Force
# only with -Embedder: a running embedder's task keeps its own script and arguments otherwise
# (-EmbedTorch: the PyTorch fallback under the same name, so the task and its arguments stay the same)
if ($withEmbedder) {
  $esrc = if ($EmbedTorch) { 'embedder_torch.py' } else { 'embedder.py' }
  Copy-Item (Join-Path $here $esrc) (Join-Path $dst 'embedder.py') -Force
}

# --- config (token never leaves this file; ACL'd to the current user)
$conf = Join-Path $dst 'worker.json'
$cfg = @{}
if (Test-Path $conf) { (Get-Content $conf -Raw -Encoding UTF8 | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $cfg[$_.Name] = $_.Value } }  # PS 5.1-safe
if (-not $Token -and $TokenFile) { $Token = (Get-Content -Raw -LiteralPath $TokenFile).Trim() }   # keeps it out of shell history
$hadToken = [bool]$cfg['token']          # an existing install, not a first run
if ($Token) { $cfg['token'] = $Token }
if (-not $cfg['token']) { throw 'Pass -Token pwh_... the first time (hub.py add-client <name> --scopes worker,ingest)' }
if ($Hub) { $cfg['hub'] = $Hub.TrimEnd('/') }
if (-not $cfg['hub']) { throw 'Pass -Hub https://<your hub> the first time' }
if ($Repo) { $cfg['repo'] = $Repo }
if (-not $cfg['repo']) {
  $ErrorActionPreference = 'Continue'          # PS 5.1: a native stderr line is a terminating error under 'Stop'
  $top = (& git -C $here rev-parse --show-toplevel 2>$null)
  $ErrorActionPreference = 'Stop'
  if ($LASTEXITCODE -ne 0 -or -not $top) { throw 'Pass -Repo <path of the checkout jobs branch from>' }
  $cfg['repo'] = [IO.Path]::GetFullPath("$top".Trim())
}
if (Test-Path -LiteralPath (Join-Path $cfg['repo'] 'pwhub.py')) {
  # jobs run with your rights: never point them at the hub's own checkout (its data/ holds the panel token)
  throw 'Pass -Repo with the repository jobs should work in, not the PW Hub checkout'
}
if ($Owner) { $cfg['owner'] = $Owner }
if ($Name) { $cfg['name'] = $Name }
if (-not $cfg['name'] -and $hadToken -and -not $Name) {
  # an existing install from before worker.json had a name: guessing one would stop every claim
  throw "worker.json has no name yet: pass -Name with this worker's hub client name (the hub's worker.name)"
}
if (-not $cfg['name']) { $cfg['name'] = 'workstation' }          # must match the hub's worker.name
if ($Slots -gt 0) { $cfg['slots'] = $Slots }
if (-not $cfg['claude']) {
  $c = (Get-Command claude -ErrorAction SilentlyContinue)
  $cfg['claude'] = if ($c) { $c.Source } else { 'claude' }
}
if (-not $cfg.ContainsKey('idle_minutes')) { $cfg['idle_minutes'] = 30 }   # end a job after this long with no activity
if (-not $cfg.ContainsKey('max_minutes')) { $cfg['max_minutes'] = 360 }   # hard cap, busy or not
if (-not $cfg.ContainsKey('ingest_transcripts')) { $cfg['ingest_transcripts'] = $false }  # opt-in: sends session prompts to the hub
if (-not $cfg.ContainsKey('slots')) { $cfg['slots'] = 5 }                         # jobs at once (the hub keeps overlapping locks apart)
if (-not $cfg['work_root']) { $cfg['work_root'] = Join-Path $env:USERPROFILE 'claude-work' }   # one git worktree per job
# no BOM: PS 5.1's -Encoding UTF8 adds one, and the worker would read the config as missing
[IO.File]::WriteAllText($conf, ($cfg | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))
icacls $conf /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
# hub 1.21, credit first: the Anthropic API key the job runs use, a key value ALONE (best a dedicated worker key with
# its own Console spend limit: a job's tools can read it from their env; never the console's
# whole config.php: it also holds PWHUB_MCP_URL with a hub token), put here by hand, never by this script and never
# printed. ACL'd like worker.json; no file = jobs on the subscription.
$apiKey = if ($cfg['api_key_file']) { [Environment]::ExpandEnvironmentVariables([string]$cfg['api_key_file']) } else { Join-Path $dst 'anthropic.key' }
if (Test-Path $apiKey) { icacls $apiKey /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null }
else { Write-Host "note: no $apiKey - jobs run on the Claude subscription (README: Credit first, 1.21; after creating it, re-run this script to ACL it)" }
if (-not $cfg['owner']) { Write-Host 'note: no owner set - the job prompts say "the owner". Re-run with -Owner "<your name>".' }

# --- venv
$py = Join-Path $dst 'venv\Scripts\python.exe'
if (-not (Test-Path $py)) { python -m venv (Join-Path $dst 'venv') }
if ($withEmbedder -and $EmbedTorch) {
  # Windows PowerShell 5.1 turns any native stderr line into a terminating error under 'Stop',
  # and pip writes warnings there, so the native steps run under 'Continue' and are checked by exit code.
  $ErrorActionPreference = 'Continue'
  & $py -m pip install -q --upgrade pip 2>&1 | Out-Null
  $hasTorch = (& $py -c "import importlib.util as u; print(1 if u.find_spec('torch') else 0)" 2>$null)
  if ("$hasTorch".Trim() -ne '1') {
    Write-Host 'installing torch (CUDA 12.8) - a few GB, takes a while'
    & $py -m pip install -q torch --index-url https://download.pytorch.org/whl/cu128 2>&1 | Out-Null
  }
  & $py -m pip install -q "sentence-transformers>=3" 2>&1 | Out-Null
  & $py -c "import torch, sentence_transformers; print('torch', torch.__version__, 'cuda', torch.cuda.is_available())"
  if ($LASTEXITCODE -ne 0) { throw 'torch / sentence-transformers did not install - see pip output by re-running without -q' }
  $ErrorActionPreference = 'Stop'
}
if ($withEmbedder -and -not $EmbedTorch) {
  # the Ollama embedder needs Ollama and bge-m3: warn only (pull and configure nothing; -EmbedTorch for the fallback)
  $ollama = Get-Command ollama -ErrorAction SilentlyContinue
  if (-not $ollama) {
    Write-Warning 'ollama is not on PATH: install Ollama, then run `ollama pull bge-m3` (or re-run with -EmbedTorch). Until then the hub uses hashed vectors.'
  } else {
    $ErrorActionPreference = 'Continue'
    $models = (& $ollama.Source list 2>$null) -join "`n"
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -ne 0 -or $models -notmatch '(?m)^bge-m3(:\S+)?\s') {
      Write-Warning 'ollama list shows no bge-m3 (or Ollama is not running): run `ollama pull bge-m3`. Until then the hub uses hashed vectors.'
    }
  }
}
$pyw = Join-Path $dst 'venv\Scripts\pythonw.exe'

# --- scheduled tasks (run as you, so Claude Code uses your login and settings.json)
$user = "$env:USERDOMAIN\$env:USERNAME"
$set  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
          -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
$wa = New-ScheduledTaskAction -Execute $pyw -Argument "`"$dst\hub_worker.py`"" -WorkingDirectory $dst
$wt = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
Register-ScheduledTask -TaskName 'PW Hub Worker' -Action $wa -Trigger $wt -Settings $set -User $user -Force | Out-Null
Write-Host 'task: PW Hub Worker (every 2 min)'

if ($withEmbedder) {
  if ($EmbedBind -notmatch '^\[?[0-9A-Fa-f.:]+\]?:\d+$') { throw "-EmbedBind: HOST:PORT with an IP address, not '$EmbedBind'" }
  $allow = (($EmbedAllow -split ',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) -join ','
  if ($allow -and $allow -notmatch '^[0-9A-Fa-f.:/,]+$') { throw "-EmbedAllow: CIDRs separated by commas, not '$EmbedAllow'" }
  $eargs = "`"$dst\embedder.py`" --bind $EmbedBind" + $(if ($allow) { " --allow $allow" } else { '' })
  $ea = New-ScheduledTaskAction -Execute $pyw -Argument $eargs -WorkingDirectory $dst
  $et = New-ScheduledTaskTrigger -AtLogOn -User $user
  $es = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 `
          -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
  # the flags above are what the task uses; the variables are for running embedder.py by hand
  [Environment]::SetEnvironmentVariable('PWH_EMBED_BIND', $EmbedBind, 'User')
  [Environment]::SetEnvironmentVariable('PWH_EMBED_ALLOW', $allow, 'User')
  Register-ScheduledTask -TaskName 'PW Hub Embedder' -Action $ea -Trigger $et -Settings $es -User $user -Force | Out-Null
  Start-ScheduledTask -TaskName 'PW Hub Embedder'
  Write-Host "task: PW Hub Embedder (at logon) on $EmbedBind, callers: loopback$(if ($allow) { ", $allow" })"
  # inbound only from the allowed peers, and only when it listens beyond this PC
  if ($allow -and $EmbedBind -notmatch '^(127\.|\[?::1\]?:|localhost:)') {
    $port = $EmbedBind.Split(':')[-1]
    $rule = "PW Hub embedder $port (allowed peers)"
    $legacy = "PW Hub embedder $port (the VPN)"          # the name earlier installs used
    if (-not (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue) -and
        -not (Get-NetFirewallRule -DisplayName $legacy -ErrorAction SilentlyContinue)) {
      $ra = ($allow -split ',' | ForEach-Object { "'$_'" }) -join ','
      $cmd = "New-NetFirewallRule -DisplayName '$rule' -Direction Inbound -Protocol TCP -LocalPort $port -RemoteAddress $ra -Action Allow | Out-Null"
      try { Invoke-Expression $cmd } catch { Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -Command $cmd" -Wait }
    }
  }
}
& $py (Join-Path $dst 'hub_worker.py')
Write-Host "PW Hub worker '$($cfg['name'])' installed. Log: $dst\worker.log"
