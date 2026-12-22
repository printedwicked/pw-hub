<?php
/*
  PW Hub control panel. Waiting on you, now running, the job ledger, threads, workers, services, events.
  Sign-in and the network gate come from includes/store/admin.php; the hub token stays server-side
  (includes/hub/hub.php). Names, links and optional modules: panel-config.php (see panel-config.example.php).
*/

declare(strict_types=1);

require_once $_SERVER['DOCUMENT_ROOT'] . '/includes/store/admin.php';

pw_require_own_network();
pw_admin_require();

header('Cache-Control: no-store');
header('X-Robots-Tag: noindex, nofollow');
// the panel holds switches and approvals: never inside another page's frame (clickjacking)
header('X-Frame-Options: DENY');
header("Content-Security-Policy: frame-ancestors 'none'");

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
$on = static fn(string $m): bool => !empty($PWC['modules'][$m]);

$h    = static fn($s) => htmlspecialchars((string) $s, ENT_QUOTES, 'UTF-8');
$csrf = pw_csrf_token();
$v    = static fn($f) => (int) @filemtime(__DIR__ . '/' . $f);
/* this folder's URL, for links and assets */
$base = rtrim(strtr(dirname((string) ($_SERVER['SCRIPT_NAME'] ?? '/index.php')), '\\', '/'), '/') . '/';
/* what the browser gets (cp.js, cp-threads.js, cp-alert.js read it from #pw-panel): names, links, modules; no secrets */
$panel = ['owner' => (string) $PWC['owner'], 'worker_name' => (string) $PWC['worker_name'], 'server_name' => (string) $PWC['server_name'],
          'brand' => (string) $PWC['brand'], 'timezone' => (string) $PWC['timezone'], 'timezone_label' => (string) $PWC['timezone_label'],
          'names' => (array) $PWC['names'], 'links' => (array) $PWC['links'], 'fleet' => (array) $PWC['fleet'],
          'modules' => array_map(static fn($x): bool => !empty($x), (array) $PWC['modules'])];
/* layout classes for the grid when an optional card is left out (none on a full install) */
$noCls = ($on('console') ? '' : ' no-con') . ($on('fleet') ? '' : ' no-fleet');
?><!doctype html>
<html lang="en" data-view="home">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#0a0a0b">
<title><?= $h($PWC['title']) ?></title>
<link rel="preload" href="<?= $h($base) ?>fonts/barlow-condensed-600.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="<?= $h($base) ?>cp.css?v=<?= $v('cp.css') ?>">
</head>
<body>
<div id="cp" class="cr" data-csrf="<?= $h($csrf) ?>" data-base="<?= $h($base) ?>">

  <header class="cr-head">
    <div class="cr-brand">
      <span class="led led-idle led-master" id="sum-led" role="img" aria-label="Overall status: loading"></span>
      <h1><?= $h($PWC['heading']) ?> <span><?= $h($PWC['heading_sub']) ?></span></h1>
    </div>
    <p class="cr-line" id="sum-txt" aria-live="polite">loading…</p>
    <nav class="cr-tabs" aria-label="Sections">
      <a href="#waiting" data-t="waiting">Waiting<span class="badge" id="n-wait" hidden></span></a>
<?php if ($on('console')): ?>
      <a href="#console" data-t="console">Console</a>
<?php endif; ?>
      <a href="#status" data-t="status">Status<span class="badge bad" id="n-status" hidden></span></a>
      <a href="#threads" data-t="threads">Threads<span class="badge" id="n-threads" hidden></span></a>
      <a href="#map" data-t="map">Map</a>
      <a href="#net" data-t="net">Net</a>
      <a href="#links" data-t="links">Links</a>
    </nav>
    <p class="cr-snap mono">hub snapshot <time id="snap">—</time></p>
  </header>

  <main class="cr-main no-apr<?= $noCls ?>">
    <!-- 2026-11-14: the markup follows the phone order (Now running, Waiting on you, Approved, KPIs, Today, Services,
         Slots + Limits, then the bottom grid) so tab order matches the page; wider bands place cards by grid area -->
    <div class="cr-grid cr-mid">
      <section class="card hero" id="hero" aria-labelledby="hero-h">
        <h2 class="lbl" id="hero-h">Now running</h2>
        <div id="hero-body"><p class="muted">Loading…</p></div>
        <!-- hub 1.26: jobs past each context threshold today, then a fold with tokens per day by worker (cp.js
             renderLimTokens, from the Limits data). Here, under the full-width board, not in the Limits card: there it
             made the Slots + Limits column taller and left Fleet / Approved beside it more than a third blank -->
        <div class="lim-tok" id="lim-tok" hidden></div>
        <!-- hub 1.37: the token fuse lines and the absolute compaction point (cp.js renderFuse, hub settings) -->
        <div class="lim-tok" id="fuse-box" hidden></div>
      </section>

      <aside class="cr-side">
        <section class="card" id="t-waiting" aria-labelledby="wait-h">
          <h2 class="lbl" id="wait-h">Waiting on you</h2>
          <div id="needs"><p class="muted">Loading…</p></div>
          <div id="advised" class="advised" hidden></div>
          <!-- hub 1.20: jobs the reconciler found unfinished and its settings (cp.js renderUnfinished) -->
          <div id="unfinished" class="unf" hidden></div>
<?php if ($on('exchange')): ?>
          <div id="xchg" class="xchg" aria-live="polite"></div>
<?php endif; ?>
        </section>
      </aside>
    </div>

    <!-- auto-approved jobs (today and yesterday): one sideways strip under Now running / Waiting, filled by cp.js renderApproved() -->
    <section class="card cr-apr" id="t-approved" aria-labelledby="apr-h" hidden>
      <h2 class="lbl" id="apr-h">Approved for you · today and yesterday</h2>
      <ul id="approved" class="apr-strip" tabindex="0" aria-label="Auto-approved jobs, newest first: scroll sideways"></ul>
    </section>

    <section class="cr-kpis<?= $on('console') ? '' : ' k3' ?>" aria-label="Key numbers">
      <div class="card kpi" id="k-run"></div>
      <div class="card kpi" id="k-wait"></div>
      <div class="card kpi" id="k-worker"></div>
<?php if ($on('console')): ?>
      <div class="card kpi" id="k-spend"></div>
<?php endif; ?>
    </section>

    <section class="card cr-today" id="t-status" aria-labelledby="today-h">
      <div class="td-head">
        <h2 class="lbl" id="today-h">Today</h2>
        <div class="today-bar" id="today-bar" role="img" aria-label="Today's jobs: loading"></div>
        <ul class="legend" id="today-legend" aria-label="Today's jobs by status now"></ul>
      </div>
      <!-- three control tiles; cp.js builds each tile's inside once and then only updates it, so focus and the budget draft survive the 12 s refresh -->
      <div class="td-tiles" id="today-tiles" role="group" aria-label="Automation switches" tabindex="-1">
        <section class="tile" id="apr-row" aria-labelledby="apr-row-n"><h3 class="tile-n" id="apr-row-n">Auto-approver</h3><p class="muted tile-load">loading…</p></section>
        <section class="tile" id="adv-row" aria-labelledby="adv-row-n"><h3 class="tile-n" id="adv-row-n">Auto-advisor</h3><p class="muted tile-load">loading…</p></section>
<?php if ($on('console')): ?>
        <section class="tile" id="con-row" aria-labelledby="con-row-n"><h3 class="tile-n" id="con-row-n">Console agent</h3><p class="muted tile-load">loading…</p></section>
<?php endif; ?>
      </div>
      <button type="button" class="mini td-more" id="today-more" aria-expanded="false" aria-controls="today-x">More: by hour · next up · done today · health</button>
      <div class="td-x" id="today-x">
        <section class="td-blk td-tl" aria-labelledby="tl-h">
          <h3 class="sub-lbl" id="tl-h">By hour · job events today</h3>
          <div class="tl" id="today-tl" role="img" aria-label="Job events by hour: loading"></div>
          <div class="tl-x mono" id="today-tl-x" aria-hidden="true"></div>
          <ul class="legend tl-legend" id="today-tl-legend" aria-label="Today's job events, totals"></ul>
        </section>
        <section class="td-blk td-next" aria-labelledby="next-h">
          <h3 class="sub-lbl" id="next-h">Next up · in claim order</h3>
          <div id="today-next"><p class="muted">Loading…</p></div>
        </section>
        <section class="td-blk td-done" aria-labelledby="done-h">
          <h3 class="sub-lbl" id="done-h">Done today <span class="sub-note">· PR link when its report names one</span></h3>
          <div id="today-done"><p class="muted">Loading…</p></div>
        </section>
        <section class="td-blk td-health" aria-labelledby="health-h">
          <h3 class="sub-lbl" id="health-h">Health</h3>
          <div id="today-health"><p class="muted">Loading…</p></div>
        </section>
      </div>
      <details class="roles" id="roles-box">
        <summary><span class="k">Roles</span> <span id="roles-sum" class="mono">loading…</span></summary>
        <div class="roles-wrap"><table class="roles-t" aria-label="Agent roles: jobs today, running now and the locks a job gets when it names none">
          <thead><tr><th scope="col">Role</th><th scope="col" class="n">Today</th><th scope="col" class="n">Running</th><th scope="col">Default locks</th></tr></thead>
          <tbody id="roles-t"></tbody>
        </table></div>
      </details>
      <!-- hub 1.25: the model floor, the decider router and the worker tiers, filled by cp.js renderModels() -->
      <details class="roles models" id="models-box">
        <summary><span class="k">Models</span> <span id="models-sum" class="mono">loading…</span></summary>
        <ul class="ev-steps" id="models-list" aria-label="The model floor, the deciders, the router and the worker tiers"></ul>
      </details>
<?php if ($on('evals')): ?>
      <!-- hub 1.17: downtime evals scoreboard, filled by cp.js renderEvals(); recommends a model per step, never switches one -->
      <details class="roles evals" id="evals-box">
        <summary><span class="k">Model evals</span> <span id="evals-sum" class="mono">loading…</span></summary>
        <ul class="ev-steps" id="evals-steps" aria-label="Per step: the cheapest model that clears the bar"></ul>
        <div class="roles-wrap"><table class="roles-t" aria-label="Eval results per suite and model: items scored, score, cost per item and latency">
          <thead><tr><th scope="col">Suite</th><th scope="col">Model</th><th scope="col" class="n">Items</th><th scope="col" class="n">Score</th><th scope="col" class="n">$/item</th><th scope="col" class="n">Time</th></tr></thead>
          <tbody id="evals-t"></tbody>
        </table></div>
        <p class="muted ev-note" id="evals-note"></p>
      </details>
<?php endif; ?>
    </section>

    <section class="card cr-svc" id="t-services" aria-labelledby="svc-h">
      <div class="card-h">
        <h2 class="lbl" id="svc-h">Services · <?= $h($PWC['server_name']) ?></h2>
        <p class="svc-sum muted mono" id="svc-sum" aria-live="polite">loading…</p>
      </div>
      <ul class="svc-grid" id="svc" aria-label="<?= $h($PWC['server_name']) ?> services and containers from the infra ledger: green up, red down, grey unknown"></ul>
    </section>

    <!-- hub 1.18: Slots and Limits share one grid area (cp.css .slots-col), so Limits sits under Slots at every width -->
    <div class="slots-col">
    <section class="card" id="slots-card" aria-labelledby="slots-h">
      <h2 class="lbl" id="slots-h">Slots</h2>
      <div class="ring-wrap">
        <svg id="ring" viewBox="0 0 140 140" role="img" aria-label="Worker slots: loading"></svg>
        <div id="worker-info" class="ring-info"></div>
      </div>
      <div id="obl-slot" hidden></div><!-- hub 1.40: the Selfhosted lane, full width under the ring (cp.js oblLane) -->
    </section>

    <!-- hub 1.18: day / week / month against each limit, filled by cp.js renderLimits(); behind "More" on a phone -->
    <section class="card lim" id="limits-card" aria-labelledby="lim-h">
      <div class="card-h">
        <h2 class="lbl" id="lim-h">Limits</h2>
        <span class="lim-tz mono" id="lim-tz"></span>
      </div>
      <button type="button" class="mini lim-more" id="lim-more" aria-expanded="false" aria-controls="lim-x">More: limits</button>
      <div class="lim-x" id="lim-x">
        <table class="lim-t" aria-label="Usage today, this week and this month against each limit">
          <thead><tr><th scope="col">Limit</th><th scope="col" class="n">Today</th><th scope="col" class="n">Week</th><th scope="col" class="n">Month</th></tr></thead>
          <tbody id="lim-t"><tr><td colspan="4" class="muted">Loading…</td></tr></tbody>
        </table>
        <p class="lim-foot mono" id="lim-foot"></p>
      </div>
    </section>
<?php if ($on('console')): ?>

    <!-- hub 1.22: the API credit ledger (Console reading, spend since it, pace, expiry), filled by cp.js renderCredit() -->
    <section class="card cred" id="credit-card" aria-labelledby="cred-h">
      <div class="card-h">
        <h2 class="lbl" id="cred-h">API credit</h2>
        <span class="cred-st mono" id="cred-st" aria-live="polite"></span>
        <button type="button" class="mini cred-sw" id="cred-sw" hidden>Credit first</button>
        <button type="button" class="mini cred-view" id="cred-view">Subscription</button>
        <button type="button" class="mini cred-more" id="cred-more" aria-expanded="false" aria-controls="cred-x">More</button>
      </div>
      <p class="cred-num"><b id="cred-left">loading…</b> <span class="cred-of mono" id="cred-of"></span></p>
      <div class="meter" id="cred-m" role="meter" aria-valuemin="0" aria-label="API credit spent since the Console reading"><span class="meter-f" id="cred-f"></span></div>
      <p class="cred-sum mono" id="cred-sum"></p>
      <p class="cred-note" id="cred-note"></p>
      <div class="cred-x" id="cred-x">
      <dl class="cred-dl" id="cred-dl"></dl>
      <details class="cred-read" id="cred-read">
        <summary>Post a Console reading</summary>
        <div class="cred-form">
          <label>Balance $<input class="cap" id="cred-bal" type="number" min="0" max="10000" step="0.01" inputmode="decimal"></label>
          <label>Expires <input class="cap cred-d" id="cred-exp" type="text" maxlength="40" placeholder="2026-11-25T00:00Z" autocomplete="off"></label>
          <label>Next grant <input class="cap cred-d" id="cred-nxt" type="text" maxlength="40" placeholder="2026-11-23" autocomplete="off"></label>
          <button type="button" class="mini" id="cred-post">Post reading</button>
        </div>
        <p class="tile-err bad" id="cred-err" role="status"></p>
      </details>
      </div>
    </section>
<?php endif; ?>
    </div>

    <div class="cr-grid cr-bot">
      <div class="cr-col">
        <section class="card" id="lanes-card" aria-labelledby="lanes-h">
          <h2 class="lbl" id="lanes-h">Last 60 minutes</h2>
          <div class="lanes-box">
            <svg id="lanes" class="lanes" viewBox="0 0 1000 120" preserveAspectRatio="none" role="img" aria-label="Slot swimlanes: loading"></svg>
            <div class="lanes-ov mono" id="lanes-ov" aria-hidden="true"></div>
          </div>
          <div class="lanes-x mono" id="lanes-x" aria-hidden="true"></div>
          <p class="evlog mono" id="evlog" aria-label="Recent job events"></p>
        </section>

        <section class="card acc-shut" id="ledger-card" aria-labelledby="ledger-h">
          <h2 class="lbl acc-h" id="ledger-h"><button type="button" class="acc-t" id="ledger-t" aria-expanded="false" aria-controls="jobs">Job ledger<span class="acc-n" id="ledger-n"></span></button></h2>
          <!-- hub 1.40 (job 411): the model filter and Dispatch (goal + model, source=panel), shown with the ledger -->
          <div class="mdl-bar" id="mdl-bar" hidden>
            <div class="mdl-f" id="mdl-f" role="group" aria-label="Show the jobs on one model">
              <button type="button" class="mini" data-m="all" aria-pressed="true">All</button>
              <button type="button" class="mini" data-m="opus" aria-pressed="false">Opus</button>
              <button type="button" class="mini" data-m="fable" aria-pressed="false">Fable</button>
              <button type="button" class="mini mdl-f-obl" data-m="selfhosted" aria-pressed="false">Selfhosted</button>
            </div>
            <details class="dsp" id="dsp">
              <summary>Dispatch a job</summary>
              <div class="dsp-f">
                <label class="dsp-g" for="dsp-goal">Goal</label>
                <textarea id="dsp-goal" rows="3" maxlength="6000" placeholder="What the job should do (the role router picks the specialist)"></textarea>
                <label for="dsp-model">Model</label>
                <select id="dsp-model">
                  <option value="">Auto (router and worker tier)</option>
                  <option value="claude-opus-5-5">Opus</option>
                  <option value="fable">Fable</option>
                  <option value="selfhosted">Selfhosted (local, the worker PC)</option>
                </select>
                <button type="button" class="mini" id="dsp-go">Dispatch</button>
              </div>
              <p class="tile-err" id="dsp-msg" role="status"></p>
            </details>
          </div>
          <div id="jobs" class="ledger" hidden><p class="muted">Loading…</p></div>
        </section>
      </div>

      <aside class="cr-side">
<?php if ($on('fleet')): ?>
        <section class="card" id="fleet-card" aria-labelledby="fleet-h">
          <h2 class="lbl" id="fleet-h">Fleet</h2>
          <svg id="fleet" class="fleet" viewBox="0 0 420 250" role="img" aria-label="Fleet map: loading"></svg>
        </section>

<?php endif; ?>
<?php if ($on('console')): ?>
        <section class="card console" id="t-console" aria-labelledby="console-h">
          <div class="card-h">
            <h2 class="lbl" id="console-h">Console</h2>
            <button type="button" class="mini" id="cs-new">New chat</button>
            <a class="mini" href="<?= $h($PWC['links']['console'] ?? '') ?>">Full console ↗</a>
          </div>
          <div class="chips" id="cs-chips">
            <label class="chip">model <select id="cs-model" aria-label="Model"></select></label>
            <label class="chip">effort <select id="cs-effort" aria-label="Effort"></select></label>
            <label class="chip">thinking <select id="cs-thinking" aria-label="Thinking">
              <option value="omitted">off</option><option value="summarized">summarized</option></select></label>
          </div>
          <div class="cs-log" id="cs-log" aria-live="polite"><p class="muted">The console loads when you scroll here.</p></div>
          <form class="cs-form" id="cs-form">
            <textarea id="cs-in" rows="2" aria-label="Prompt" placeholder="Ask Claude…"></textarea>
            <button type="submit" id="cs-send">Send</button>
          </form>
          <p class="cs-status mono" id="cs-status" role="status"></p>
        </section>

<?php endif; ?>
        <section class="card" id="t-links" aria-labelledby="links-h">
          <h2 class="lbl" id="links-h">Links</h2>
          <div class="links">
            <a href="#threads"><b>Hub threads</b><span>open · old bin · route tester</span></a>
<?php foreach ((array) $PWC['link_cards'] as $lc): if (!empty($lc['module']) && !$on((string) $lc['module'])) continue; ?>
            <a href="<?= $h($lc['href'] ?? '') ?>"<?= !empty($lc['new_tab']) ? ' target="_blank" rel="noopener"' : '' ?>><b><?= $h($lc['title'] ?? '') ?></b><span><?= $h($lc['sub'] ?? '') ?></span></a>
<?php endforeach; ?>
          </div>
        </section>
      </aside>
    </div>

    <section class="card th" id="t-threads" aria-labelledby="threads-h">
      <div class="card-h">
        <h2 class="lbl" id="threads-h">Threads <span class="th-n mono" id="th-n"></span></h2>
        <form class="th-route" id="th-route">
          <input name="text" required aria-label="Route tester" placeholder="Route tester: type a request, see which thread it lands in">
          <button type="submit" class="mini">Route</button>
        </form>
      </div>
<?php if ($on('chat_sync')): ?>
      <p id="ch-line" class="mono th-meta ch-line"></p>
      <div id="ch-review" class="ch-review" hidden></div>
<?php endif; ?>
      <div id="th-routed" class="th-routed" aria-live="polite"></div>
      <div id="th-view" class="th-view" hidden></div>
      <div id="th-grid" class="th-grid"><p class="muted">Loading…</p></div>
      <h3 class="lbl th-old-h">Old bin <span class="th-n mono" id="ob-n"></span></h3>
      <p class="muted th-rule" id="ob-rule"></p>
      <div id="ob-list" class="th-old"></div>
    </section>
  </main>
  <!-- 2026-12-07: the Map tab, the selfhosted console's site plan of the same threads and chats (map.js). Outside
       .cr-main so its grid areas stay as they are; it runs full width under every band. -->
  <div class="mp-band">
    <section class="card mp" id="t-map" aria-labelledby="map-h">
      <div class="card-h">
        <h2 class="lbl" id="map-h">Map</h2>
        <p class="mono mp-meta" id="mp-meta"></p>
      </div>
      <p class="mp-note" id="mp-note" hidden></p>
      <div class="mp-body">
        <div class="mp-view">
          <svg id="mp-plan" class="mp-plan" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Site plan: the centre is the hub, a plaza per open thread (most recent on the inner ring), a lot per chat"></svg>
          <div class="mp-tools" id="mp-tools"><button type="button" class="mini" data-a="in" aria-label="Zoom in">+</button><button type="button" class="mini" data-a="out" aria-label="Zoom out">&minus;</button><button type="button" class="mini" data-a="fit">Fit</button><button type="button" class="mini" data-a="fresh" aria-label="Read the threads again">Refresh</button></div>
          <div class="mp-compass" aria-hidden="true"><svg viewBox="-20 -24 40 48" width="34" height="41"><path d="M0-20 7 12 0 6-7 12Z"/><text y="-21">N</text></svg></div>
          <div class="mp-legend mono" aria-hidden="true"><div><i class="mp-k-plaza hot"></i>thread, active today</div><div><i class="mp-k-plaza"></i>thread, this week / older</div><div><i class="mp-k-lot"></i>chat</div></div>
        </div>
        <aside class="mp-side">
          <section class="mp-card" aria-labelledby="mp-rec-h">
            <h3 class="lbl" id="mp-rec-h">Record</h3>
            <div id="mp-rec" aria-live="polite"></div>
          </section>
          <h3 class="lbl mp-idx-h">Threads, newest first</h3>
          <div class="mp-idx" id="mp-idx"></div>
        </aside>
      </div>
    </section>
  </div>
  <!-- 2026-12-11: the Net tab (net.js): the router's threads as a neural net, Net or Layered. Outside .cr-main like the
       Map band; its canvas fills the view. -->
  <div class="nt-band">
    <section class="card nt" id="t-net" aria-labelledby="net-h">
      <div class="card-h">
        <h2 class="lbl" id="net-h">Net</h2>
        <p class="mono nt-meta" id="nt-meta"></p>
      </div>
      <p class="nt-note" id="nt-note" hidden></p>
      <div class="nt-view" id="nt-view">
        <canvas id="nt-cv" class="nt-cv" tabindex="0" role="img" aria-label="Router net: the open hub threads as neurons, linked by their embedding neighbours"></canvas>
        <div class="nt-mode" role="group" aria-label="Net layout"><button type="button" data-m="net">Net</button><button type="button" data-m="layer">Layered</button></div>
        <p class="nt-read" id="nt-read" aria-live="polite"></p>
      </div>
    </section>
  </div>
</div>
<link rel="stylesheet" href="<?= $h($base) ?>cp-threads.css?v=<?= $v('cp-threads.css') ?>">
<link rel="stylesheet" href="<?= $h($base) ?>net.css?v=<?= $v('net.css') ?>">
<script type="application/json" id="pw-panel"><?= json_encode($panel, JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE) ?></script>
<script src="<?= $h($base) ?>cp.js?v=<?= $v('cp.js') ?>"></script>
<script src="<?= $h($base) ?>cp-threads.js?v=<?= $v('cp-threads.js') ?>"></script>
<script src="<?= $h($base) ?>map.js?v=<?= $v('map.js') ?>"></script>
<script src="<?= $h($base) ?>net.js?v=<?= $v('net.js') ?>"></script>
<link rel="stylesheet" href="<?= $h($base) ?>cp-alert.css?v=<?= $v('cp-alert.css') ?>">
<script src="<?= $h($base) ?>cp-alert.js?v=<?= $v('cp-alert.js') ?>"></script>
</body>
</html>
