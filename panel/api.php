<?php
/*
  JSON for the control panel. GET ?a=state (hub summary), ?a=history, ...; POST actions (approve, decline,
  answer, settings, ...) need the session and the X-CSRF header. Modules that are off answer "module off".
*/

declare(strict_types=1);

/* panel-config.php on top of panel-config.example.php: key by key, one level deep; a list (link_cards) is replaced whole */
$PWC = (static function (): array {
    $c = require __DIR__ . '/panel-config.example.php';
    if (is_file(__DIR__ . '/panel-config.php')) {
        foreach ((array) require __DIR__ . '/panel-config.php' as $k => $x) {
            $c[$k] = is_array($x) && is_array($c[$k] ?? null) && !array_is_list($x) ? array_replace($c[$k], $x) : $x;
        }
    }
    return $c;
})();
$on    = static fn(string $m): bool => !empty($PWC['modules'][$m]);
$OWNER = (string) $PWC['owner'];
$LEDGER = (string) ($PWC['names']['ledger'] ?? 'the ledger');

require_once $_SERVER['DOCUMENT_ROOT'] . '/includes/store/admin.php';
require_once $_SERVER['DOCUMENT_ROOT'] . '/includes/hub/hub.php';
if ($on('console')) {
    require_once $_SERVER['DOCUMENT_ROOT'] . '/includes/claude/claude.php';
}

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Robots-Tag: noindex, nofollow');

function cp_out(array $a, int $code = 200): never
{
    http_response_code($code);
    echo json_encode($a, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

/**
 * The caller's address for the logs: the admin session's own pw_admin_client_ip() (includes/store/admin.php, loaded
 * above). Logged and escaped as before; never an access check.
 */
function cp_client_ip(): string
{
    return pw_admin_client_ip();
}

pw_require_own_network(true);
if (!pw_admin_logged_in()) {
    cp_out(['ok' => false, 'error' => 'Signed out — reload the page to sign in.'], 401);
}

/**
 * Sum of the console's per-turn cost estimates (USD) for today, 7 and 30 days, plus the last
 * 7 calendar days one by one (oldest first) for the spend sparkline. Days are the server's.
 */
function cp_spend(): array
{
    $out = ['today' => 0.0, 'd7' => 0.0, 'd30' => 0.0, 'turns30' => 0, 'days' => array_fill(0, 7, 0.0)];
    $t0 = strtotime('today');
    $now = time();
    foreach (glob(CL_DATA_DIR . '/c*.json') ?: [] as $f) {
        if (@filemtime($f) < $now - 31 * 86400) {
            continue;
        }
        $j = json_decode((string) @file_get_contents($f), true);
        foreach ((array) ($j['messages'] ?? []) as $m) {
            $ts = (int) ($m['ts'] ?? 0);
            $c  = $m['cost'] ?? null;
            if (($m['role'] ?? '') !== 'assistant' || !is_numeric($c) || $ts < $now - 30 * 86400) {
                continue;
            }
            $out['d30'] += (float) $c;
            $out['turns30']++;
            if ($ts >= $now - 7 * 86400) $out['d7'] += (float) $c;
            if ($ts >= $t0) $out['today'] += (float) $c;
            $back = (int) floor(($t0 + 86400 - 1 - $ts) / 86400);      // 0 = today … 6 = six days ago
            if ($back >= 0 && $back < 7) $out['days'][6 - $back] += (float) $c;
        }
    }
    $out['days'] = array_map(static fn($v) => round($v, 4), $out['days']);
    return array_map(static fn($v) => is_float($v) ? round($v, 4) : $v, $out);
}

/**
 * Fleet nodes from a fleet monitor's device table: name, platform and last check-in only (no keys,
 * no IPs, no locations). null when fleet monitor's database isn't configured or reachable.
 */
function cp_fleet(): ?array
{
    return null;      // no fleet integration in this release
}

$a = (string) ($_GET['a'] ?? '');

if ($a === 'state' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $s = hub_call('GET', 'summary');
    // hub 1.7: an older hub 404s these (plain text, so hub_call reports "HTTP 404 … not JSON")
    $older = static fn(array $r): array => !$r['ok'] && str_contains((string) ($r['error'] ?? ''), 'HTTP 404')
        ? ['ok' => false, 'error' => 'not on this hub yet (hub older than 1.7)'] : $r;
    $x  = !$on('exchange') ? null : ($s['ok'] ? $older(hub_call('GET', 'exchange/pending', null, 6.0)) : ['ok' => false, 'error' => 'hub unreachable']);
    $sv = $s['ok'] ? $older(hub_call('GET', 'services', null, 4.0)) : ['ok' => false, 'error' => 'hub unreachable'];
    cp_out([
        'ok'       => true,
        'hub'      => $s['ok'] ? $s : null,
        'hub_err'  => $s['ok'] ? null : ($s['error'] ?? 'hub unreachable'),
        'exchange' => $x === null ? null : ($x['ok'] ? ($x['exchange'] ?? null) : ['ok' => false, 'error' => (string) ($x['error'] ?? '?')]),
        'services' => $sv['ok'] ? $sv : ['ok' => false, 'error' => (string) ($sv['error'] ?? '?')],
        'spend'    => $on('console') ? cp_spend() : null,
        'at'       => time(),
    ]);
}

/*
 * History for the desktop control room, polled less often than state: the hub's job events
 * (swimlanes, KPI sparklines, event log), its job list (today strip, ledger), heartbeat history
 * (ECG trace, worker sparkline; hub 1.5+, null before) and the fleet.
 */
if ($a === 'history' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $seq = max(0, (int) ($_GET['seq'] ?? 0));
    // hub 1.5: the newest 500 job events. An older hub ignores kinds/tail (no 'tail' echo): then the
    // last 500 events of any kind, of which only the job ones are kept.
    $ev = $seq > 0 ? hub_call('GET', 'events?kinds=job.&tail=1&since=0&limit=500') : ['ok' => false];
    if ($ev['ok'] && empty($ev['tail'])) {
        $ev = hub_call('GET', 'events?since=' . max(0, $seq - 500) . '&limit=500');
        $ev['partial'] = $seq > 500;
    } else {
        $ev['partial'] = count((array) ($ev['events'] ?? [])) >= 500;
    }
    $raw = (array) ($ev['events'] ?? []);
    $events = [];
    foreach ($raw as $e) {
        if (!str_starts_with((string) ($e['kind'] ?? ''), 'job.')) {
            continue;
        }
        $events[] = ['seq' => (int) $e['seq'], 'at' => (string) $e['at'], 'kind' => (string) $e['kind'],
                     'ref' => is_numeric($e['ref'] ?? null) ? (int) $e['ref'] : null];
    }
    $jobs  = hub_call('GET', 'jobs');
    $beats = hub_call('GET', 'beats?since=' . (time() - 6 * 3600));
    cp_out([
        'ok'        => true,
        'events'    => $ev['ok'] ? $events : null,
        // when the window begins: 'start' = the whole history; otherwise the first fetched event's time
        'ev_from'   => !$ev['partial'] ? 'start' : (string) ($raw[0]['at'] ?? ''),
        'jobs'      => $jobs['ok'] ? ($jobs['jobs'] ?? []) : null,
        'beats'     => $beats['ok'] ? ($beats['beats'] ?? []) : null,           // null = hub older than 1.5
        'fleet'     => $on('fleet') ? cp_fleet() : null,
        'at'        => time(),
    ]);
}

/*
 * Hub 1.26: one job's token records (the waterfall in an opened running row or ledger row). A hub before 1.26 404s it.
 */
if ($a === 'tokens' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $jid = (int) ($_GET['job'] ?? 0);
    if ($jid <= 0) {
        cp_out(['ok' => false, 'error' => 'job is required'], 400);
    }
    $r = hub_call('GET', "jobs/$jid/tokens?limit=1500", null, 8.0);
    if (!$r['ok']) {
        $e = (string) ($r['error'] ?? 'hub unreachable');
        cp_out(['ok' => false, 'error' => str_contains($e, 'HTTP 404') ? 'not on this hub yet (hub older than 1.26)' : $e]);
    }
    cp_out(['ok' => true, 'job_id' => $jid, 'ctx' => $r['ctx'] ?? null, 'turns' => $r['turns'] ?? null,
            'thresholds' => $r['thresholds'] ?? null]);
}

if ($a === 'resolve' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in  = json_decode((string) file_get_contents('php://input'), true);
    $jid = (int) ($in['job'] ?? 0);
    $dec = (string) ($in['decision'] ?? '');
    $ans = trim(mb_substr((string) ($in['answer'] ?? ''), 0, 4000));
    if ($jid <= 0 || !in_array($dec, ['approve', 'decline'], true)) {
        cp_out(['ok' => false, 'error' => 'job and decision (approve or decline) are required'], 400);
    }
    if ($dec === 'approve' && $ans !== '') {
        $dec = 'answer';
    }
    $first = $dec !== 'decline' && !empty($in['first']);
    $req = ['decision' => $dec, 'answer' => $ans, 'via' => 'claude-panel'];
    if ($dec === 'approve' && isset($in['recommended']) && is_string($in['recommended'])) {
        $req['recommended'] = mb_substr($in['recommended'], 0, 300);   // hub 1.15: the recommendation the card showed
        if (isset($in['question_sha']) && is_string($in['question_sha']) && preg_match('/^[0-9a-f]{16}$/', $in['question_sha'])) {
            $req['question_sha'] = $in['question_sha'];                    // ... and the question it showed it for
        }
    }
    if ($first) {
        $req['priority'] = 50;
    }
    $r = hub_call('POST', "jobs/$jid/resolve", $req, 15.0);    // the hub also writes an external ledger (<= 9 s)
    $logd = ['job' => $jid, 'decision' => $dec, 'first' => $first, 'via' => 'claude-panel', 'ip' => cp_client_ip()];
    if ($ans !== '') {
        $logd['answer'] = mb_substr($ans, 0, 200);
        $logd['answer_sha256'] = hash('sha256', $ans);
    }
    if (!$r['ok']) {
        pw_admin_log(null, 'hub.resolve.failed', $logd + ['error' => (string) ($r['error'] ?? '')]);
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not resolve'], 502);
    }
    // the hub has written it to an external ledger (hub 1.7): keep the ledger's receipt beside the admin log entry
    $led = is_array($r['ext_ledger'] ?? null) ? $r['ext_ledger'] : ['ok' => false, 'error' => "hub older than 1.7: not written to $LEDGER"];
    $ledOff = !empty($led['off']);          // the hub's ledger module is off: nothing was meant to be written
    $logd['ext_ledger'] = !empty($led['ok'])
        ? ['run' => (string) ($led['run'] ?? ''), 'seq' => (int) ($led['seq'] ?? 0), 'hash' => (string) ($led['hash'] ?? ''),
           'ended' => !empty($led['ended']), 'chain_ok' => isset($led['chain_ok']) ? (bool) $led['chain_ok'] : null]
        : ($ledOff ? ['off' => true] : ['error' => mb_substr((string) ($led['error'] ?? '?'), 0, 200)]);
    $rec = isset($r['recommended']) && is_string($r['recommended']) ? $r['recommended'] : null;
    if ($rec !== null) {                    // hub 1.15: a bare Approve approved the job's recommendation
        $logd['approved'] = 'recommendation';
        $logd['recommended'] = mb_substr($rec, 0, 300);
    }
    pw_admin_log(null, 'hub.resolve', $logd);
    hub_emit('resolve', "Job #$jid " . ($rec !== null ? "recommendation approved" : $dec) . " by $OWNER on the control panel" . (!empty($led['ok'])
        ? " · $LEDGER span #" . (int) ($led['seq'] ?? 0) . (!isset($led['chain_ok']) ? ', chain not re-checked' : (!empty($led['chain_ok']) ? ', chain intact' : ', CHAIN BROKEN'))
        : ($ledOff ? '' : " · NOT in $LEDGER: " . mb_substr((string) ($led['error'] ?? '?'), 0, 120))), "job:$jid");
    // hub 1.15: a bare Approve on a question approved the job's recommendation: the receipt says so from the hub's answer
    cp_out(['ok' => true, 'job' => $jid, 'decision' => $dec, 'ext_ledger' => $logd['ext_ledger']]
        + ($rec !== null ? ['recommended' => $rec] : []));
}

/*
 * validates the goal and the model's closed list again and answers with the job, its role and its model.
 */
if ($a === 'dispatch' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $goal  = trim(mb_substr((string) ($in['goal'] ?? ''), 0, 6000));
    $model = (string) ($in['model'] ?? '');
    if ($goal === '') {
        cp_out(['ok' => false, 'error' => 'a goal is required'], 400);
    }
    if (!in_array($model, ['', 'claude-opus-5-5', 'fable', 'selfhosted'], true)) {
        cp_out(['ok' => false, 'error' => 'model: auto, claude-opus-5-5, fable or selfhosted'], 400);
    }
    $req = ['goal' => $goal, 'source' => 'panel'] + ($model !== '' ? ['model' => $model] : []);
    $r = hub_call('POST', 'dispatch', $req, 15.0);
    $logd = ['model' => $model !== '' ? $model : 'auto', 'goal' => mb_substr($goal, 0, 200), 'goal_sha256' => hash('sha256', $goal),
             'via' => 'claude-panel', 'ip' => cp_client_ip()];
    if (!$r['ok'] || empty($r['job_id'])) {
        pw_admin_log(null, 'hub.dispatch.failed', $logd + ['error' => mb_substr((string) ($r['error'] ?? ''), 0, 300)]);
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not dispatch'], 502);
    }
    $jid = (int) $r['job_id'];
    pw_admin_log(null, 'hub.dispatch', $logd + ['job' => $jid]);
    $out = ['ok' => true, 'job_id' => $jid];
    foreach (['skill', 'model', 'model_why', 'blocked', 'tier'] as $k) {
        if (isset($r[$k]) && is_string($r[$k])) {
            $out[$k] = mb_substr($r[$k], 0, 300);
        }
    }
    cp_out($out);
}

/*
 * Auto-advisor (hub 1.6) and auto-approver (hub 1.11): their kill switches on the Status block, and Override on an advisor answer
 * (replaces it while the job hasn't run again, otherwise posts a correction into the job's context).
 */
if (($a === 'advisor' || $a === 'approver' || $a === 'override') && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $ip = cp_client_ip();
    if ($a === 'advisor') {
        if (!array_key_exists('on', $in)) {
            cp_out(['ok' => false, 'error' => 'on is required'], 400);
        }
        $v = !empty($in['on']) ? 'on' : 'off';
        $r = hub_call('POST', 'settings/set', ['auto_advisor' => $v]);
        pw_admin_log(null, $r['ok'] ? 'hub.advisor' : 'hub.advisor.failed', ['auto_advisor' => $v, 'via' => 'claude-panel', 'ip' => $ip]
            + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
        if (!$r['ok']) {
            cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change the setting'], 502);
        }
        hub_emit('resolve', "Auto-advisor switched $v by $OWNER on the control panel", 'setting:auto_advisor');
        cp_out(['ok' => true, 'advisor' => $r['advisor'] ?? null]);
    }
    if ($a === 'approver') {
        if (!array_key_exists('on', $in)) {
            cp_out(['ok' => false, 'error' => 'on is required'], 400);
        }
        $v = !empty($in['on']) ? 'on' : 'off';
        $r = hub_call('POST', 'settings/set', ['auto_approve' => $v]);
        pw_admin_log(null, $r['ok'] ? 'hub.approver' : 'hub.approver.failed', ['auto_approve' => $v, 'via' => 'claude-panel', 'ip' => $ip]
            + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
        if (!$r['ok']) {
            cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change the setting'], 502);
        }
        hub_emit('resolve', "Auto-approver switched $v by $OWNER on the control panel", 'setting:auto_approve');
        cp_out(['ok' => true, 'approver' => $r['approver'] ?? null]);
    }
    $jid = (int) ($in['job'] ?? 0);
    $ans = trim(mb_substr((string) ($in['answer'] ?? ''), 0, 4000));
    if ($jid <= 0 || $ans === '') {
        cp_out(['ok' => false, 'error' => 'job and answer are required'], 400);
    }
    $r = hub_call('POST', "jobs/$jid/override", ['answer' => $ans]);
    pw_admin_log(null, $r['ok'] ? 'hub.override' : 'hub.override.failed', ['job' => $jid, 'answer' => mb_substr($ans, 0, 200),
        'answer_sha256' => hash('sha256', $ans), 'via' => 'claude-panel', 'ip' => $ip] + ($r['ok'] ? ['how' => (string) ($r['how'] ?? '')] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not override'], 502);
    }
    hub_emit('resolve', "Job #$jid: $OWNER overrode the advisor's answer (" . ($r['how'] ?? '?') . ')', "job:$jid");
    cp_out(['ok' => true, 'job' => $jid, 'how' => $r['how'] ?? null]);
}

/*
 * Console agent (hub 1.9): thread jobs go to the API console agent unless this is off; its daily budget.
 */
if ($a === 'console' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $ip = cp_client_ip();
    if (array_key_exists('cap', $in)) {
        $cap = is_numeric($in['cap']) ? round((float) $in['cap'], 2) : -1.0;
        if ($cap < 0 || $cap > 500) {
            cp_out(['ok' => false, 'error' => 'the daily budget is a number of dollars from 0 to 500'], 400);
        }
        $set = ['console_daily_usd' => (string) $cap];
        $say = 'Console agent daily budget set to $' . number_format($cap, 2);
    } else {
        if (!array_key_exists('on', $in)) {
            cp_out(['ok' => false, 'error' => 'on or cap is required'], 400);
        }
        $v = !empty($in['on']) ? 'on' : 'off';
        $set = ['console_handoff' => $v];
        $say = "Console agent handoff switched $v";
    }
    $r = hub_call('POST', 'settings/set', $set);
    pw_admin_log(null, $r['ok'] ? 'hub.console' : 'hub.console.failed', $set + ['via' => 'claude-panel', 'ip' => $ip]
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change the setting'], 502);
    }
    hub_emit('resolve', "$say by $OWNER on the control panel", 'setting:' . array_key_first($set));
    cp_out(['ok' => true, 'console' => $r['console'] ?? null]);
}

/*
 * API credit ledger (hub 1.22): the credit_first switch and a Console reading, from the panel's API credit card.
 * The hub validates again (set_setting / credit_reading); the checks here only give a readable error first.
 */
if ($a === 'credit' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!$on('console')) {
        cp_out(['ok' => false, 'error' => 'module off'], 404);
    }
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $ip = cp_client_ip();
    if (array_key_exists('first', $in)) {
        $set = ['credit_first' => !empty($in['first']) ? 'on' : 'off'];
        $r = hub_call('POST', 'settings/set', $set);
        $say = 'Credit first switched ' . $set['credit_first'];
        $log = $set;
    } else {
        $bal = is_numeric($in['balance'] ?? null) ? round((float) $in['balance'], 2) : -1.0;
        if ($bal < 0 || $bal > 10000) {
            cp_out(['ok' => false, 'error' => 'the balance is 0 to 10000 dollars'], 400);
        }
        $iso = '/^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$/i';
        $body = ['balance' => $bal];
        foreach (['expires' => 'the expiry', 'next_grant' => 'the next grant'] as $k => $what) {
            $v = trim((string) ($in[$k] ?? ''));
            if ($v === '') {
                continue;
            }
            if (strlen($v) > 40 || !preg_match($iso, $v)) {
                cp_out(['ok' => false, 'error' => "$what is a date as 2026-11-25 or 2026-11-25T00:00Z"], 400);
            }
            $body[$k] = $v;
        }
        $r = hub_call('POST', 'credit/reading', $body);
        $say = 'Console credit reading posted: $' . number_format($bal, 2);
        $log = ['credit_reading' => $body];
    }
    pw_admin_log(null, $r['ok'] ? 'hub.credit' : 'hub.credit.failed', $log + ['via' => 'claude-panel', 'ip' => $ip]
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change it'], 502);
    }
    hub_emit('resolve', "$say by $OWNER on the control panel", array_key_exists('first', $in) ? 'setting:credit_first' : 'credit:reading');
    cp_out(['ok' => true, 'credit' => $r['credit'] ?? null, 'console' => $r['console'] ?? null]);
}

/*
 * Reconciler (hub 1.20): Off / Report / Continue and its thresholds, from the Unfinished block under Waiting on you.
 * The hub validates again (set_setting); the ranges here only give a readable error first.
 */
if ($a === 'reconcile' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $ip = cp_client_ip();
    $mode = (string) ($in['mode'] ?? '');
    if (!in_array($mode, ['off', 'report', 'continue'], true)) {
        cp_out(['ok' => false, 'error' => 'the mode is off, report or continue'], 400);
    }
    $set = ['reconcile' => $mode];
    foreach ([['idle', 'reconcile_idle_min', 5, 1440, 'idle minutes'], ['stale', 'reconcile_stale_min', 10, 1440, 'no-activity minutes'],
              ['max', 'reconcile_max_cont', 0, 5, 'continuations per job'], ['backoff', 'reconcile_backoff_min', 0, 1440, 'back-off minutes']] as [$k, $hk, $lo, $hi, $what]) {
        $v = is_numeric($in[$k] ?? null) ? (float) $in[$k] : -1.0;
        if ($v < $lo || $v > $hi) {
            cp_out(['ok' => false, 'error' => "$what: a number from $lo to $hi"], 400);
        }
        if ($k === 'max' && floor($v) !== $v) {     // a count: 1.5 continuations is no setting
            cp_out(['ok' => false, 'error' => "$what: a whole number from $lo to $hi"], 400);
        }
        $set[$hk] = (string) $v;
    }
    $r = hub_call('POST', 'settings/set', $set);
    pw_admin_log(null, $r['ok'] ? 'hub.reconcile' : 'hub.reconcile.failed', $set + ['via' => 'claude-panel', 'ip' => $ip]
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change the setting'], 502);
    }
    hub_emit('resolve', "Reconciler set to $mode by $OWNER on the control panel", 'setting:reconcile');
    cp_out(['ok' => true, 'unfinished' => $r['unfinished'] ?? null, 'reconcile' => $r['reconcile'] ?? null]);
}

/*
 * Token fuse (hub 1.37): the two lines and the compaction point, from the fold under Now running. The hub validates
 * again (set_setting: whole numbers, soft below hard, compact 0 or 100k-1M); these checks only give a readable error.
 */
if ($a === 'fuse' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $set = [];
    foreach ([['hard', 'token_fuse_hard', 100000, 1000000000, 'the stop line'], ['soft', 'token_fuse_soft', 100000, 1000000000, 'the wrap-up line'],
              ['compact', 'autocompact_tokens', 0, 1000000, 'the compaction point']] as [$k, $hk, $lo, $hi, $what]) {
        $v = is_numeric($in[$k] ?? null) ? (float) $in[$k] : -1.0;
        if ($v < $lo || $v > $hi || floor($v) !== $v) {
            cp_out(['ok' => false, 'error' => "$what: a whole number of tokens from $lo to $hi"], 400);
        }
        if ($k === 'compact' && $v > 0 && $v < 100000) {
            cp_out(['ok' => false, 'error' => 'the compaction point: 0 (Claude Code decides) or 100000 to 1000000'], 400);
        }
        $set[$hk] = (string) (int) $v;
    }
    if ((int) $set['token_fuse_soft'] >= (int) $set['token_fuse_hard']) {
        cp_out(['ok' => false, 'error' => 'the wrap-up line must stay below the stop line'], 400);
    }
    $r = hub_call('POST', 'settings/set', $set);
    pw_admin_log(null, $r['ok'] ? 'hub.fuse' : 'hub.fuse.failed', $set + ['via' => 'claude-panel', 'ip' => cp_client_ip()]
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change the setting'], 502);
    }
    hub_emit('resolve', "Token fuse set to {$set['token_fuse_soft']} / {$set['token_fuse_hard']} tokens, compaction at "
        . "{$set['autocompact_tokens']}, by $OWNER on the control panel", 'setting:token_fuse');
    cp_out(['ok' => true, 'context' => $r['context'] ?? null]);
}

/** Secret-looking text out of a reason before it is logged: the hub's STEP_SECRETISH (hub.py), the same patterns. */
function cp_redact(string $s): string
{
    $rx = '/(bearer\s+\S+|\b(?:pwh|sk-ant|ghp|gho|ghs|github_pat|xox[a-z])[_-]\S+'
        . '|\b(?:token|secret|password|passwd|api[_-]?key|key)\s*[=:]\s*\S+|[A-Za-z0-9+_-]{32,}={0,2})/i';
    $out = preg_replace($rx, '[redacted]', $s);
    return is_string($out) ? $out : '[redacted]';
}

/*
 * Settled outcome (hub 1.20): the owner marks a job on the Unfinished block settled (its work is done or no longer wanted)
 * or superseded by another job, with a reason. It only stops the reconciler's follow-up; it never cancels or
 * approves a job. Confirm (confirm: true) records an agent's settlement as the owner's and changes nothing else (its
 * reason, time and evidence snapshot stay). Logged to the admin log; the hub records it (event job.settled or
 * job.settle_confirmed, a thread note).
 */
if ($a === 'settle' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $jid = filter_var($in['job'] ?? null, FILTER_VALIDATE_INT, ['options' => ['min_range' => 1]]);
    if ($jid === false) {
        cp_out(['ok' => false, 'error' => 'job: a job id'], 400);
    }
    $clear = !empty($in['clear']);
    $confirm = !$clear && ($in['confirm'] ?? false) === true;
    $reason = trim(preg_replace('/\s+/u', ' ', (string) ($in['reason'] ?? '')) ?? '');
    $sb = $in['superseded_by'] ?? null;
    $sb = ($sb === null || $sb === '' || $sb === 0 || $sb === '0') ? null
        : filter_var($sb, FILTER_VALIDATE_INT, ['options' => ['min_range' => 1]]);
    if ($sb === false) {
        cp_out(['ok' => false, 'error' => 'superseded by: a job id, or leave it empty'], 400);
    }
    if (!$clear && !$confirm && mb_strlen($reason) < 3) {
        cp_out(['ok' => false, 'error' => 'say in a few words why it is settled'], 400);
    }
    $reason = mb_substr($reason, 0, 500);
    $ip = cp_client_ip();
    $body = $clear ? ['clear' => true] : ($confirm ? ['confirm' => true]
        : ['reason' => $reason, 'kind' => $sb ? 'superseded' : 'settled'] + ($sb ? ['superseded_by' => $sb] : []));
    $r = hub_call('POST', "jobs/$jid/settle", $body);
    pw_admin_log(null, $r['ok'] ? 'hub.settle' : 'hub.settle.failed', ['job' => $jid, 'clear' => $clear, 'confirm' => $confirm,
        'reason' => mb_substr(cp_redact($reason), 0, 200), 'superseded_by' => $sb, 'via' => 'claude-panel', 'ip' => $ip]
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not settle the job'], 502);
    }
    cp_out(['ok' => true, 'kind' => $r['kind'] ?? null, 'cleared' => $r['cleared'] ?? null, 'confirmed' => $r['confirmed'] ?? null,
            'unfinished' => $r['unfinished'] ?? null]);
}

/*
 * Downtime evals (hub 1.17): benchmarks on idle console slots, inside the console budget. Settings only: the
 * scoreboard comes with ?a=state (hub summary `evals`) and recommends, it never switches a model.
 */
if ($a === 'evals' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!$on('evals')) {
        cp_out(['ok' => false, 'error' => 'module off'], 404);
    }
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($in)) {
        cp_out(['ok' => false, 'error' => 'a JSON object body is required'], 400);
    }
    $ip = cp_client_ip();
    if (array_key_exists('on', $in)) {
        $set = ['eval_on' => !empty($in['on']) ? 'on' : 'off'];
        $say = 'Downtime evals switched ' . $set['eval_on'];
    } else {
        $daily = is_numeric($in['daily'] ?? null) ? round((float) $in['daily'], 2) : -1.0;
        $min   = is_numeric($in['min_left'] ?? null) ? round((float) $in['min_left'], 2) : -1.0;
        $after = (string) ($in['after'] ?? '');
        if ($daily < 0 || $daily > 50) {
            cp_out(['ok' => false, 'error' => 'the eval budget is 0 to 50 dollars a day'], 400);
        }
        if ($min < 0 || $min > 500) {
            cp_out(['ok' => false, 'error' => 'the amount that must be left is 0 to 500 dollars'], 400);
        }
        if (!preg_match('/^([01]\d|2[0-3]):[0-5]\d$/', $after)) {
            cp_out(['ok' => false, 'error' => 'the start time is HH:MM (24 h)'], 400);
        }
        $set = ['eval_daily_usd' => (string) $daily, 'eval_min_left_usd' => (string) $min, 'eval_after' => $after];
        $say = 'Downtime evals set to $' . number_format($daily, 2) . ' a day if $' . number_format($min, 2) . " is left at $after";
    }
    $r = hub_call('POST', 'settings/set', $set);
    pw_admin_log(null, $r['ok'] ? 'hub.evals' : 'hub.evals.failed', $set + ['via' => 'claude-panel', 'ip' => $ip]
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    if (!$r['ok']) {
        cp_out(['ok' => false, 'error' => $r['error'] ?? 'could not change the setting'], 502);
    }
    hub_emit('resolve', "$say by $OWNER on the control panel", 'setting:' . array_key_first($set));
    cp_out(['ok' => true, 'evals' => $r['evals'] ?? null, 'console' => $r['console'] ?? null]);
}

/*
 * route tester, and old-bin actions (restore / move to the bin / delete now: the hub saves the
 * thread to an archive app before it deletes anything).
 */
if ($a === 'threads' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $s = hub_call('GET', 'summary');
    if (!$s['ok']) {
        cp_out(['ok' => false, 'error' => $s['error'] ?? 'hub unreachable'], 502);
    }
    // hub 1.10: the chat registry. An older hub 404s it; the tab then shows threads only. Module chat_sync off: not asked.
    $ch = $on('chat_sync') ? hub_call('GET', 'chats', null, 8.0) : null;
    cp_out(['ok' => true, 'threads' => $s['threads'] ?? [], 'thread_count' => $s['thread_count'] ?? 0,
            'old' => $s['old_threads'] ?? [], 'stale_days' => $s['stale_days'] ?? 14, 'retention_days' => $s['retention_days'] ?? 183,
            'archive_where' => (string) ($s['archive_where'] ?? ''),   // hub names.archive ('' = the panel's names.archive)
            'chats' => $ch && $ch['ok'] ? ['chats' => $ch['chats'] ?? [], 'threads' => $ch['threads'] ?? [], 'counts' => $ch['counts'] ?? null,
                                           'unmapped_tags' => $ch['unmapped_tags'] ?? [], 'last_sync' => $ch['last_sync'] ?? null] : null,
            'chats_err' => !$ch || $ch['ok'] ? null : (str_contains((string) ($ch['error'] ?? ''), 'HTTP 404')
                ? 'the chat registry is not on this hub yet (hub older than 1.10)' : (string) ($ch['error'] ?? 'hub unreachable'))]);
}
if ($a === 'chat_move' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!$on('chat_sync')) {
        cp_out(['ok' => false, 'error' => 'module off'], 404);
    }
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in   = json_decode((string) file_get_contents('php://input'), true);
    $uuid = strtolower((string) (is_array($in) ? ($in['uuid'] ?? '') : ''));
    $tid  = (int) (is_array($in) ? ($in['thread'] ?? 0) : 0);
    if (!preg_match('/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/', $uuid) || $tid <= 0) {
        cp_out(['ok' => false, 'error' => 'uuid and thread are required'], 400);
    }
    $r = hub_call('POST', 'chats/move', ['uuid' => $uuid, 'thread_id' => $tid]);
    pw_admin_log(null, $r['ok'] ? 'hub.chat_move' : 'hub.chat_move.failed', ['chat' => $uuid, 'thread' => $tid, 'via' => 'claude-panel']
        + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    cp_out($r, $r['ok'] ? 200 : 502);
}
if ($a === 'net' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $r = hub_call('GET', 'net', null, 8.0);
    if (!$r['ok'] && str_contains((string) ($r['error'] ?? ''), 'HTTP 404')) {
        cp_out(['ok' => false, 'error' => 'the Net view is not on this hub yet (hub older than 1.39)'], 502);
    }
    cp_out($r, $r['ok'] ? 200 : 502);
}
if ($a === 'thread' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $r = hub_call('GET', 'threads/' . max(0, (int) ($_GET['id'] ?? 0)));
    cp_out($r, $r['ok'] ? 200 : 404);
}
if (($a === 'bin' || $a === 'route') && $_SERVER['REQUEST_METHOD'] === 'POST') {
    if (!hash_equals(pw_csrf_token(), (string) ($_SERVER['HTTP_X_CSRF'] ?? ''))) {
        cp_out(['ok' => false, 'error' => 'Bad form token — reload the page.'], 400);
    }
    $in = json_decode((string) file_get_contents('php://input'), true);
    if ($a === 'route') {
        $r = hub_call('POST', 'route', ['text' => mb_substr((string) ($in['text'] ?? ''), 0, 4000)]);
        cp_out($r, $r['ok'] ? 200 : 502);
    }
    $tid = (int) ($in['thread'] ?? 0);
    $act = (string) ($in['action'] ?? '');
    if ($tid <= 0 || !in_array($act, ['restore', 'old', 'purge'], true)) {
        cp_out(['ok' => false, 'error' => 'thread and action (restore, old or purge) are required'], 400);
    }
    $r = hub_call('POST', "threads/$tid/bin", ['action' => $act]);
    pw_admin_log(null, $r['ok'] ? 'hub.bin' : 'hub.bin.failed', ['thread' => $tid, 'action' => $act, 'via' => 'claude-panel'] + ($r['ok'] ? [] : ['error' => (string) ($r['error'] ?? '')]));
    cp_out($r, $r['ok'] ? 200 : 502);
}

cp_out(['ok' => false, 'error' => 'unknown action'], 404);
