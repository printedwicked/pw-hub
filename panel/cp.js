/*
  PW Hub control panel: polls api.php?a=state and ?a=history while the tab is visible and renders the Today,
  Waiting, Status, Threads and Links views. Approve / Decline / Answer post to api.php with the CSRF token.
  All hub text is rendered as text, never as HTML.
*/
(function () {
  'use strict';
  var P = window.PW_PANEL || (function () {
    try { return JSON.parse(document.getElementById('pw-panel').textContent); } catch (e) { return {}; }
  })();
  window.PW_PANEL = P;
  var MOD = P.modules || {}, NM = P.names || {}, LNK = P.links || {};
  var WORKER = P.worker_name || 'worker', SERVER = P.server_name || 'hub server', OWNER = P.owner || 'the owner';
  var BRAND = P.brand || 'PW Hub', LEDGER = NM.ledger || 'the ledger', SENT = NM.fleet || 'fleet monitor';
  var XLONG = NM.exchange || 'the message desk', XS = NM.exchange_short || 'message desk';
  var CONSOLE = LNK.console || '', GATE = MOD.infra_gate ? 'infra-gate' : null;   // GATE null: no job is treated as an infra gate
  var root = document.getElementById('cp'), CSRF = root.dataset.csrf, BASE = root.dataset.base || '/hub/';
  var POLL = 12000, HPOLL = 30000, HOLD = 4000, ERR_HOLD = 60000;
  var holdUntil = 0, pending = 0, timer = 0, htimer = 0, last = null, hist = null, skew = 0, seenBeats = {};
  var RM = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var SVGNS = 'http://www.w3.org/2000/svg';

  function $(s) { return document.querySelector(s); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function sv(tag, attrs, text) {
    var e = document.createElementNS(SVGNS, tag);
    for (var k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (text != null) e.textContent = text;
    return e;
  }
  function svTitle(node, t) { node.appendChild(sv('title', {}, t)); return node; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function hold(ms) { holdUntil = Math.max(holdUntil, Date.now() + ms); }
  function needsBusy() {
    var a = document.activeElement, n = $('#needs');
    return pending > 0 || Date.now() < holdUntil || (n && n.contains(a) && a.tagName === 'INPUT' && a.value.trim() !== '');
  }
  function mins(s) { return s < 90 ? Math.round(s) + 's' : s < 5400 ? Math.round(s / 60) + 'm' : Math.round(s / 3600) + 'h'; }
  function nowS() { return Date.now() / 1000 + skew; }                       // hub clock
  function ts(iso) { var t = iso ? Date.parse(iso) : NaN; return isNaN(t) ? null : t / 1000; }
  function hhmm(t) { var d = new Date((t - skew) * 1000); return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2); }
  function hhmmss(t) { var d = new Date((t - skew) * 1000); return hhmm(t) + ':' + ('0' + d.getSeconds()).slice(-2); }
  function firstLine(s, n) { s = String(s || '').split('\n')[0].trim(); return n && s.length > n ? s.slice(0, n - 1) + '…' : s; }
  function money(v) { v = Number(v || 0); return '$' + (v >= 100 ? v.toFixed(0) : v.toFixed(2)); }
  // hub 1.21: which Claude Code path a job ran on: the API credit (what it cost) or the subscription and why
  function apiLine(a, status) {
    if (!a || !a.path) return '';
    var live = a.running && status === 'running';     // a beat's report: what this attempt has spent so far
    if (a.path === 'credit') return 'API credit' + (a.usd != null ? ' ' + money(a.usd) + (a.estimated ? ' (estimate)' : '') + (live ? ' so far' : '') : '') +
                                    (a.model ? ' · ' + a.model : '') + (a.asked_model ? ' (tier asked ' + a.asked_model + ', not in api_models)' : '') +
                                    (live ? ' · running' : '');
    return 'subscription: ' + (a.why || 'no reason given') + (a.usd ? ' · API credit ' + money(a.usd) + (a.estimated ? ' (estimate)' : '') + ' before that' : '');
  }

  /* Always resolves to {ok, error?}. With ms, also after ms milliseconds (the request is aborted) with a timeout error. */
  function api(method, q, body, ms) {
    var ctl = ms && window.AbortController ? new AbortController() : null, t = 0;
    var p = fetch(BASE + 'api.php?a=' + q, {
      method: method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json', 'X-CSRF': CSRF } : {},
      body: body ? JSON.stringify(body) : undefined,
      signal: ctl ? ctl.signal : undefined
    }).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: 'HTTP ' + r.status + ' (not JSON)' }; });
    }, function () { return { ok: false, error: 'network error' }; });
    if (!ms) return p;
    var late = new Promise(function (res) {
      t = setTimeout(function () {
        if (ctl) ctl.abort();
        res({ ok: false, timeout: true, error: 'no answer in ' + Math.round(ms / 1000) + ' s' });
      }, ms);
    });
    return Promise.race([p, late]).then(function (r) { clearTimeout(t); return r; });
  }

  // 'run' green breathe · 'quiet' green dim · 'need' yellow beat · 'dead' red · 'idle' grey · 'done' green solid
  var RANK = { dead: 5, need: 4, quiet: 3, run: 2, idle: 1, done: 0 };
  var LEDWORD = { run: 'running', quiet: 'running, quiet', need: 'needs you', dead: 'failed or no heartbeat', idle: 'queued or cancelled', done: 'done' };
  function led(j) {
    var st = j.status, hb = j.hb_ago_s, act = j.activity_ago_s;
    if (st === 'needs_human') return { k: 'need' };
    if (st === 'failed') return { k: 'dead' };
    if (st === 'done') return { k: 'done' };
    if (st === 'resolved') return { k: 'done', t: 'resolved by hand' };   // hub 1.8: failed, then fixed outside the hub
    if (st === 'running') {
      if (j.worker === 'hub') return { k: 'run' };   // runner.py on the hub server sends no heartbeat (the console agent does)
      if (hb == null) {
        if (!('hb_ago_s' in j)) return { k: 'run' };          // old hub: no heartbeat data at all
        var since = j.claimed_ago_s;                            // just claimed: give the first beat time
        return since != null && since <= 180 ? { k: 'run' } : { k: 'dead', t: 'no heartbeat' };
      }
      if (hb > 180) return { k: 'dead', t: 'no heartbeat ' + mins(hb) };
      if (j.proc_alive === false || j.proc_alive === 0) return { k: 'dead', t: 'process gone' };
      if (act != null && act > 180) return { k: 'quiet', t: 'quiet ' + mins(act) };
      return { k: 'run' };
    }
    return { k: 'idle' };   // queued, waiting, cancelled, declined
  }
  function dot(k, label) {
    var d = el('span', 'led led-' + k);
    if (label) { d.setAttribute('role', 'img'); d.setAttribute('aria-label', label); } else d.setAttribute('aria-hidden', 'true');
    return d;
  }
  function stateKey(st) {     // the today strip's five buckets; cancelled and declined never run, so they are left out (null)
    if (st === 'cancelled' || st === 'declined') return null;
    return st === 'running' ? 'run' : st === 'needs_human' ? 'need' : (st === 'done' || st === 'resolved') ? 'done' : st === 'failed' ? 'dead' : 'idle';
  }
  // hub 1.16: the role router picked the role this job runs as (a console-agent job only gets the pick as a suggestion)
  function routed(j) { return !!(j.route && j.route.why && j.route.why !== 'fallback' && j.route.role === j.skill); }
  function renderRoles() {        // hub 1.16: the Status tab's roles table
    var s = last && last.hub, rs = s && s.roles, tb = clear($('#roles-t')), sum = $('#roles-sum');
    if (!rs) { sum.textContent = s ? 'needs ' + BRAND + ' 1.16' : 'hub unreachable'; return; }
    var list = rs.roles || [], rt = 0, w = worker(), tot = w && w.slots ? w.slots.limit || w.slots.total || 0 : 0;   // what the worker claims with now
    var kept = tot >= 4 ? Math.min(rs.checker_reserve || 0, tot - 1) : 0;     // the hub's rule: 4+ slots, at most slots - 1
    list.forEach(function (r) {
      rt += r.routed_today || 0;
      var tr = el('tr', r.running ? 'busy' : ''), td = el('td', 'rn');
      td.appendChild(el('b', '', r.name));
      var f = [r.binding ? 'binding' : '', r.checker ? 'checker' : '', r.max_parallel ? r.max_parallel + ' at a time' : '',
               r.routed_today ? r.routed_today + ' routed today' : '', (r.areas || []).length ? 'owns ' + r.areas.join(', ') : ''].filter(Boolean);
      if (f.length) td.appendChild(el('small', '', f.join(' · ')));
      tr.appendChild(td);
      tr.appendChild(el('td', 'n', String(r.today || 0)));
      var rn = el('td', 'n nrun', String(r.running || 0)); if (r.queued) rn.title = r.queued + ' queued'; tr.appendChild(rn);
      var lk = el('td', 'lk'); (r.locks || []).forEach(function (k) { lk.appendChild(el('div', '', k)); });
      if (!(r.locks || []).length) lk.textContent = 'none';
      tr.appendChild(lk);
      tb.appendChild(tr);
    });
    sum.textContent = list.length + ' roles · router ' + rs.router + ' · ' + rt + ' routed today · ' +
      (kept ? kept + ' of ' + tot + ' slot' + (kept > 1 ? 's' : '') + ' kept for checkers' :
        rs.checker_reserve ? 'checker reserve ' + rs.checker_reserve + ' (applies with 4+ slots)' : 'no checker reserve');
  }
  function renderModels() {       // hub 1.25: the floor, the deciders, the router (on/off, model, key) and the worker tiers
    var s = last && last.hub, m = s && s.models, sum = $('#models-sum'), ul = $('#models-list');
    if (!sum || !ul) return;
    clear(ul);
    if (!m) { sum.textContent = s ? 'needs ' + BRAND + ' 1.25' : 'hub unreachable'; return; }
    var f = m.floor || {}, r = m.router || {}, d = m.deciders || {};
    sum.textContent = 'floor ' + f.model + ' ' + f.effort + ' · router ' + (r.on ? r.model : 'off') + (r.on && !r.key ? ' (no key: hashed scorer)' : '') +
      ' · deciders ' + d.model;
    function item(head, sub, line, bad) {
      var li = el('li'), h = el('div', 'ev-h');
      h.appendChild(el('b', '', head)); if (sub) h.appendChild(el('span', 'mono muted', sub));
      li.appendChild(h); li.appendChild(el('p', 'mono ev-pick' + (bad ? ' bad' : ''), line)); ul.appendChild(li);
    }
    item('Floor', 'nothing runs below it', f.model + ' at ' + f.effort + ' effort · a model or effort below it is refused, never used or upgraded');
    item('Router', r.on ? 'on' : 'off', r.refused ? 'refused: ' + r.refused :
      (r.on ? r.model + ' ' + r.effort + (r.key ? '' : ' · no key: every route uses the hashed scorer') + ' · ' + (r.calls_today || 0) + ' calls today · ' +
        (r.daily_usd != null ? money(r.today_usd || 0) + ' of ' + money(r.daily_usd) + ' router cap · at most ' + r.per_client_hour + ' calls/h a client · ' : '') +
        (r.cache_hits_today || 0) + ' cache hits' + (r.paused_until ? ' · paused until ' + hhmm(ts(r.paused_until)) : '') : 'every route uses the hashed scorer (' + r.fallback + ')'), !!r.refused);
    item('Deciders', 'reviewer · advisor · console plan', d.refused ? 'refused: ' + d.refused : d.model + ' ' + d.effort, !!d.refused);
    (m.tiers || []).forEach(function (t) {
      item('Tier ' + t.tier, t.tier === 'opus-medium' ? 'default' : '', t.refused ? 'refused: ' + t.refused : t.model + ' ' + t.effort, !!t.refused);
    });
    if (m.escalation) item('Escalation', '', m.escalation);
  }
  function locks(j) {          // conflict keys: jobs whose locks overlap never run at the same time
    var w = el('div', 'locks');
    (j.locks || []).forEach(function (k) { w.appendChild(el('span', 'tag tag-lock', k)); });
    // hub 1.24: what the dispatcher declared the job does, and binding roles' paths its goal names but no lock holds
    (j.effects || []).forEach(function (k) { w.appendChild(el('span', 'tag', 'effect ' + k)); });
    (j.lock_notes || []).forEach(function (n) { w.appendChild(el('span', 'tag tag-bad tag-note', n)); });
    if (j.priority) w.appendChild(el('span', 'tag', 'priority ' + j.priority));
    if (j.not_before_in_s) w.appendChild(el('span', 'tag tag-bad', 'rate limited · retry in ' + mins(j.not_before_in_s)));
    return w.childNodes.length ? w : null;
  }

  /* ---------------------------------------------------------------- the data, merged */
  function allJobs() {
    var s = last && last.hub, seen = {}, out = [];
    function add(j) { if (j && !seen[j.id]) { seen[j.id] = j; out.push(j); } }
    if (s) [s.running, s.needs_human, s.queued, s.recent_jobs].forEach(function (l) { (l || []).forEach(add); });
    ((hist && hist.jobs) || []).forEach(add);           // the 50 newest top-level jobs (older summary rows win: fresher)
    return out;
  }
  /*
     the worker PC's Ollama) or a Claude model id (claude-opus-5-5, claude-fable-5-1); an older hub sends none and the
     badge is left out. `blocked` ('blocked: model offline: <why>') comes only on a queued job. All text via el(). */
  var MODELS = { opus: 'Opus', fable: 'Fable', selfhosted: 'Selfhosted' }, MODEL_K = 'pwhub.model.filter', modelPick = 'all';
  try { modelPick = MODELS[localStorage.getItem(MODEL_K)] ? localStorage.getItem(MODEL_K) : 'all'; } catch (e) { modelPick = 'all'; }
  function mfam(j) {
    var m = String((j && j.model) || '').toLowerCase();
    return m === 'selfhosted' ? 'selfhosted' : m.indexOf('fable') >= 0 ? 'fable' : m.indexOf('opus') >= 0 ? 'opus' : '';
  }
  function mbadge(j) {
    var f = mfam(j);
    if (!f) return null;
    var b = el('span', 'mdl mdl-' + f, MODELS[f]);
    b.title = 'model: ' + j.model + (j.model_why ? ' · ' + j.model_why : '') + (j.source ? ' · from ' + j.source : '');
    return b;
  }
  function blockedLine(j, cls) { return j && j.status === 'queued' && j.blocked ? el(cls || 'div', 'mdl-blk', j.blocked) : null; }
  function waitingJobs() {     // needs_human minus the ones answered here that the snapshot still lists
    var s = last && last.hub;
    var list = (s && s.needs_human) || [];
    pruneHandled(list);
    return list.filter(function (j) { return !handled[j.id]; });
  }
  function threadTitle(id) {
    var t = ((last && last.hub && last.hub.threads) || []).filter(function (x) { return x.id === id; })[0];
    return t ? t.title : (id ? 'thread ' + id : '');
  }
  function worker(name) { name = name || WORKER; return ((last && last.hub && last.hub.workers) || []).filter(function (w) { return w.name === name; })[0] || null; }

  /* Job states over time from the hub's job events (the last 500). A job with no event in the window
     kept its current status throughout; for one with events, its state before the first event follows
     from that event's kind (claimed ⇒ it was queued, done ⇒ it was running, resolved ⇒ it was waiting). */
  var AFTER = { 'job.created': 'queued', 'job.claimed': 'running', 'job.done': 'done', 'job.failed': 'failed', 'job.needs_human': 'needs_human',
                'job.resolved': 'queued', 'job.cancelled': 'cancelled', 'job.queued': 'queued', 'job.rate_limited': 'queued', 'job.planned': 'running',
                'job.resolved_failed': 'resolved', 'job.waiting': 'waiting', 'job.unrouted': 'queued', 'job.auto_approved': 'queued' };
  var BEFORE = { 'job.created': null, 'job.claimed': 'queued', 'job.done': 'running', 'job.failed': 'running', 'job.needs_human': 'running',
                 'job.resolved': 'needs_human', 'job.cancelled': 'queued', 'job.queued': 'running', 'job.rate_limited': 'running',
                 'job.process_gone': 'running', 'job.planned': 'running', 'job.resolved_failed': 'failed', 'job.waiting': 'running', 'job.unrouted': 'queued',
                 'job.auto_approved': 'needs_human' };
  function timeline() {
    if (!hist || !hist.events) return null;
    var per = {}, jobs = allJobs();
    hist.events.forEach(function (e) {
      if (e.ref == null) return;
      (per[e.ref] = per[e.ref] || []).push({ t: ts(e.at), k: e.kind });
    });
    var from = hist.ev_from === 'start' ? 0 : ts(hist.ev_from) || 0;
    var cur = {}; jobs.forEach(function (j) { cur[j.id] = j.status; });
    Object.keys(per).forEach(function (id) { if (!(id in cur)) cur[id] = null; });
    return { per: per, cur: cur, from: from };
  }
  function stateAt(tl, id, t) {
    var evs = tl.per[id];
    if (!evs) return tl.cur[id];
    var st = BEFORE[evs[0].k] !== undefined ? BEFORE[evs[0].k] : tl.cur[id];
    for (var i = 0; i < evs.length && evs[i].t <= t; i++) if (AFTER[evs[i].k] !== undefined) st = AFTER[evs[i].k];
    return st;
  }
  function series(tl, status, t0, t1, n) {
    var ids = Object.keys(tl.cur), out = [];
    for (var i = 0; i < n; i++) {
      var t = t0 + (t1 - t0) * i / (n - 1), c = 0;
      ids.forEach(function (id) { if (stateAt(tl, id, t) === status) c++; });
      out.push(c);
    }
    return out;
  }

  /* ---------------------------------------------------------------- sparklines */
  function spark(vals, label, opts) {
    opts = opts || {};
    var W = 140, H = 44, s = sv('svg', { 'class': 'spark', viewBox: '0 0 ' + W + ' ' + H, preserveAspectRatio: 'none', role: 'img', 'aria-label': label });
    if (!vals) {
      s.appendChild(sv('text', { x: W, y: H - 4, 'text-anchor': 'end' }, opts.none || 'no history yet'));
      return s;
    }
    var max = Math.max.apply(null, vals.concat([opts.min || 1]));
    if (opts.bars) {
      var bw = W / vals.length, gap = Math.min(4, bw / 4);     // many bars: the gap shrinks, the width stays > 0
      vals.forEach(function (v, i) {
        var h = Math.max(1, (v / max) * (H - 4));
        s.appendChild(svTitle(sv('rect', { x: i * bw + gap / 2, y: H - h, width: bw - gap, height: h, 'class': i === vals.length - 1 ? 'today' : '' }), opts.tip ? opts.tip(v, i) : String(v)));
      });
      return s;
    }
    var pts = vals.map(function (v, i) { return [(i / (vals.length - 1)) * W, H - 2 - (v / max) * (H - 6)]; });
    var line = pts.map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join(' ');
    s.appendChild(sv('path', { 'class': 'area', d: 'M0,' + H + ' L' + line.replace(/ /g, ' L') + ' L' + W + ',' + H + ' Z' }));
    s.appendChild(sv('polyline', { points: line }));
    return s;
  }
  function kpi(id, ledK, ledLabel, label, big, unit, sub, sp) {
    var c = clear($(id));
    var l = el('h3', 'lbl'); l.appendChild(dot(ledK, ledLabel)); l.appendChild(document.createTextNode(label)); c.appendChild(l);
    var b = el('div', 'big', big); if (unit) b.appendChild(el('small', '', unit)); c.appendChild(b);
    c.appendChild(sp);
    c.appendChild(el('div', 'sub', sub));
  }
  function renderKpis() {
    var s = last && last.hub, spend = last && last.spend, w = worker(), tl = timeline();
    var t1 = nowS(), t0 = Math.max(t1 - 6 * 3600, tl ? tl.from : t1);
    var span = Math.round((t1 - t0) / 3600 * 10) / 10;
    var run = (s && s.running) || [], nh = waitingJobs();
    var sl = w && w.slots;
    var rs = tl && t1 - t0 > 600 ? series(tl, 'running', t0, t1, 60) : null;
    kpi('#k-run', run.length ? (run.some(function (j) { return led(j).k === 'dead'; }) ? 'dead' : 'run') : 'idle', run.length ? 'jobs running' : 'nothing running',
        'Running', String(run.length), '', sl ? 'slots busy ' + sl.busy + '/' + (sl.limit || sl.total) : 'one job at a time',
        spark(rs, 'Running jobs over the last ' + span + ' hours' + (rs ? ', peak ' + Math.max.apply(null, rs) : ''), { none: 'needs job events' }));
    var ws = tl && t1 - t0 > 600 ? series(tl, 'needs_human', t0, t1, 60) : null;
    var xw = exchangeList().length, nw = nh.length + xw;
    kpi('#k-wait', nw ? 'need' : 'idle', nw ? nw + ' waiting on you' : 'nothing waiting',
        'Waiting on you', String(nw), '', nh.length ? 'oldest #' + nh[0].id + ' · ' + mins(Math.max(0, t1 - (ts(nh[0].updated) || t1))) + ' ago' + (xw ? ' · ' + xw + ' on the ' + XS : '')
          : xw ? xw + ' ' + XS + ' proposal' + (xw > 1 ? 's' : '') + ' (approve on the ' + XS + ')' : 'nothing to approve',
        spark(ws, 'Jobs waiting on you over the last ' + span + ' hours', { none: 'needs job events' }));
    // worker: beats per 10 minutes over 6 h, from the hub's heartbeat history (hub 1.5+)
    var bs = null;
    if (hist && hist.beats) {
      bs = []; for (var i = 0; i < 36; i++) bs.push(0);
      hist.beats.forEach(function (b) { if (b[1] === WORKER) { var k = Math.floor((b[0] - (t1 - 6 * 3600)) / 600); if (k >= 0 && k < 36) bs[k]++; } });
    }
    var fresh = w && w.seen_ago_s != null && w.seen_ago_s < 300;
    kpi('#k-worker', !w ? 'idle' : fresh ? (w.claude_ready === false ? 'dead' : 'run') : 'dead',
        !w ? 'worker never seen' : fresh ? 'worker alive' : 'worker not seen for ' + mins(w.seen_ago_s),
        'Worker', w && w.seen_ago_s != null ? mins(w.seen_ago_s) : '—', w ? 'ago' : '',
        !w ? WORKER + ' has not reported' : WORKER + ' · ' + (w.claude_ready == null ? 'sign-in unknown' : w.claude_ready ? 'signed in' : 'SIGNED OUT'),
        spark(bs, 'Worker heartbeats per 10 minutes over the last 6 hours', { bars: true, min: 1, none: 'history from hub 1.5', tip: function (v) { return v + ' beats'; } }));
    if (!MOD.console) return;           // no Claude console: no spend tile (index.php leaves #k-spend out)
    // hub 1.22: ALL the API credit the hub saw spent (console agent + evals + the worker PC's worker-api runs), not the
    // console log alone. An older hub has no api_spend: the console log, labelled as only that.
    var A = s && s.api_spend;
    if (A && A.d7 && A.today) {
      var tt = A.today, bars = (A.days || []).map(function (d) { return Number(d.total || 0); });
      var part = function (d) { return 'worker-api ' + money(d.worker_api) + ' · console ' + money(d.console) + ' · evals ' + money(d.evals); };
      kpi('#k-spend', 'done', 'API spend of the hub agents',
          'API spend 7d · hub agents', money(A.d7.total), '',
          'today ' + money(tt.total) + ': ' + part(tt) + (A.unitemised_usd ? ' · 7d incl. ' + money(A.unitemised_usd) + ' worker-api not yet on a day' : '') + ' · excl. /admin/claude chats (tooltip)',
          spark(bars.length ? bars : null, 'API spend per day of the hub agents (console agent, evals and worker-api; not the /admin/claude chats), last 7 days', { bars: true, min: 0.01, none: 'no spend yet',
            tip: function (v, i) { var d = (A.days || [])[i] || {}; return (6 - i) + ' days ago: ' + money(v) + ' (' + part(d) + ')'; } }));
      var sub = $('#k-spend .sub');
      if (sub) setA(sub, 'title', '7 days: ' + part(A.d7) + ' · 30 days ' + money(A.d30 && A.d30.total) +
        ' · NOT included: your own /admin/claude console chats' + (spend ? ' (the panel console log, your chats and the console agent together, 7d ' + money(spend.d7) + ')' : ''));
      return;
    }
    var days = spend && spend.days;
    kpi('#k-spend', spend ? 'done' : 'idle', spend ? 'spend data loaded' : 'no spend data',
        'Console log spend 7d', spend ? money(spend.d7) : '—', '',
        spend ? 'today ' + money(spend.today) + ' · 30d ' + money(spend.d30) + ' · console log only, no worker-api' : 'console cost log unreadable',
        spark(days || null, 'Console API spend per day, last 7 days', { bars: true, min: 0.01, none: 'no cost log', tip: function (v, i) { return (6 - i) + ' days ago: ' + money(v); } }));
  }

  /* ---------------------------------------------------------------- header + today */
  function renderHeader() {
    var s = last && last.hub, jobs = allJobs(), worst = 'done', txt, w = worker();
    // only what is live drives the master LED: running and waiting jobs (old failures stay on their rows)
    jobs.forEach(function (j) {
      if (j.status !== 'running' && j.status !== 'needs_human') return;
      var k = led(j).k; if (RANK[k] > RANK[worst]) worst = k;
    });
    if (!s) { worst = 'dead'; txt = 'hub unreachable' + (last && last.hub_err ? ': ' + last.hub_err : ''); }
    else {
      var run = s.running || [], nh = waitingJobs();
      var bits = [];
      var xn = exchangeList().length;
      if (nh.length || xn) bits.push((nh.length + xn) + ' waiting on you' + (xn ? ' (' + xn + ' on the ' + XS + ')' : ''));
      var dn = last.services && last.services.ok ? (last.services.counts || {}).down || 0 : 0;
      if (dn) bits.push(dn + ' service' + (dn > 1 ? 's' : '') + ' down');
      bits.push(run.length ? (run.length === 1 ? 'job ' + run[0].id + ' running' : 'jobs ' + run.map(function (j) { return j.id; }).join(', ') + ' running') : 'nothing running');
      bits.push(!w ? 'worker not seen' : w.seen_ago_s > 300 ? 'worker silent ' + mins(w.seen_ago_s) : w.claude_ready === false ? 'worker SIGNED OUT' : w.claude_ready ? 'worker signed in' : 'worker seen ' + mins(w.seen_ago_s) + ' ago');
      txt = bits.join(' · ');
      if (w && (w.seen_ago_s > 300 || w.claude_ready === false) && RANK.dead > RANK[worst]) worst = 'dead';
      if (dn && RANK.dead > RANK[worst]) worst = 'dead';          // a ledger service is down
      if (xn && RANK.need > RANK[worst]) worst = 'need';            // message desk proposals waiting on the owner
      if (!run.length && !nh.length && !xn && worst === 'done') worst = 'idle';
    }
    var m = $('#sum-led'); m.className = 'led led-master led-' + worst; m.setAttribute('aria-label', 'Overall status: ' + LEDWORD[worst]);
    $('#sum-txt').textContent = txt;
    $('#snap').textContent = s && s.at_unix ? hhmmss(s.at_unix) : '—';
    if (s && s.at) $('#snap').setAttribute('datetime', s.at);
    var b = $('#n-wait'), n = s ? waitingJobs().length + exchangeList().length : 0; b.hidden = !n; b.textContent = n;
    $('.cr-tabs a[data-t="waiting"]').setAttribute('aria-label', 'Waiting' + (n ? ', ' + n + ' waiting on you' : ''));
    // a silent or signed-out worker (what turns the master LED red); Threads: chats to sort (need review + no thread)
    var down = s && last.services && last.services.ok ? (last.services.counts || {}).down || 0 : 0;
    var sn = s ? down + (w && (w.seen_ago_s > 300 || w.claude_ready === false) ? 1 : 0) : 0;
    var ch = s && s.chats, tn = ch ? (ch.needs_review || 0) + (ch.unrouted || 0) : 0;
    [['status', 'Status', sn, ' not well'], ['threads', 'Threads', tn, tn === 1 ? ' chat to sort' : ' chats to sort']].forEach(function (x) {
      var bd = $('#n-' + x[0]); if (!bd) return;
      bd.hidden = !x[2]; bd.textContent = x[2];
      $('.cr-tabs a[data-t="' + x[0] + '"]').setAttribute('aria-label', x[1] + (x[2] ? ', ' + x[2] + x[3] : ''));
    });
  }
  function renderToday() {
    var mid = new Date(); mid.setHours(0, 0, 0, 0);
    var t0 = mid.getTime() / 1000 + skew, c = { run: 0, need: 0, done: 0, dead: 0, idle: 0 }, n = 0;
    allJobs().forEach(function (j) {
      if ((ts(j.created) || 0) < t0 && (ts(j.updated) || 0) < t0) return;
      var k = stateKey(j.status); if (!k) return;
      c[k]++; n++;
    });
    var bar = clear($('#today-bar')), lg = clear($('#today-legend'));
    var names = [['run', 'running'], ['need', 'need you'], ['done', 'done'], ['dead', 'failed'], ['idle', 'queued']];
    names.forEach(function (x) {
      if (c[x[0]]) { var sg = el('span', 's-' + x[0]); sg.style.flex = String(c[x[0]]); sg.title = c[x[0]] + ' ' + x[1]; bar.appendChild(sg); }
      var li = el('li'); li.appendChild(el('span', 'sw s-' + x[0])); li.appendChild(el('b', '', String(c[x[0]]))); li.appendChild(document.createTextNode(x[1])); lg.appendChild(li);
    });
    bar.setAttribute('aria-label', n ? 'Today’s ' + n + ' jobs: ' + names.map(function (x) { return c[x[0]] + ' ' + x[1]; }).join(', ') : 'No jobs today yet');
    if (!n) bar.appendChild(el('span', 's-idle')).style.flex = '1';
  }

  /*
     Everything here comes from data the panel already has: the hub's job events (history poll) for the hour strip;
     the summary's queued list (the hub's claim order), running jobs, worker slots and roles for Next up; finished
     jobs for Done today; workers, pipeline runs and chat counts for Health. A block re-renders only when what it
     shows changed, and puts focus back on the same link if it had it. Job text is untrusted: text nodes only, and
     the only links are https://github.com/<owner>/<repo>/pull/<n> taken from a job's own output. */
  function dayStart() { var mid = new Date(); mid.setHours(0, 0, 0, 0); return mid.getTime() / 1000 + skew; }
  function pad2(n) { return ('0' + n).slice(-2); }
  function keepFocus(box, build) {         // re-render a block, then refocus the element with the same data-k
    var a = document.activeElement, k = box.contains(a) && a.dataset ? a.dataset.k : null;
    clear(box); build(box);
    if (k) { var f = box.querySelector('[data-k="' + k + '"]'); if (f) f.focus({ preventScroll: true }); }
  }
  var TLK = [['start', 'started', 'job.claimed'], ['done', 'done', 'job.done'], ['dead', 'failed', 'job.failed'], ['need', 'needed you', 'job.needs_human']];
  var tlSig = null;
  function renderTimeline() {
    var box = $('#today-tl'), xs = $('#today-tl-x'), lg = $('#today-tl-legend'), t0 = dayStart(), t1 = nowS();
    var cur = Math.max(0, Math.min(23, Math.floor((t1 - t0) / 3600))), ev = hist ? hist.events : undefined;
    var from = hist && hist.ev_from && hist.ev_from !== 'start' ? ts(hist.ev_from) : null;
    var hrs = [], tot = { start: 0, done: 0, dead: 0, need: 0 }, kind = {};
    TLK.forEach(function (x) { kind[x[2]] = x[0]; });
    for (var i = 0; i < 24; i++) hrs.push({ start: 0, done: 0, dead: 0, need: 0 });
    (ev || []).forEach(function (e) {
      var k = kind[e.kind], t = ts(e.at); if (!k || t == null || t < t0) return;
      var h = Math.floor((t - t0) / 3600); if (h > 23) return;
      hrs[h][k]++; tot[k]++;
    });
    var sig = JSON.stringify([ev === undefined ? (histErr ? 'err' : 'wait') : ev === null ? 'none' : 'ok', from, cur, hrs]);
    if (sig === tlSig) return;
    tlSig = sig;
    clear(box); clear(xs); clear(lg);
    if (!ev) {
      box.classList.add('tl-empty');
      var gone = ev === null || histErr;
      box.appendChild(el('p', 'muted', gone ? 'Hub job events unavailable.' : 'Loading job events…'));
      box.setAttribute('aria-label', gone ? 'Job events by hour: unavailable' : 'Job events by hour: loading');
      return;
    }
    box.classList.remove('tl-empty');
    var max = 1, said = [];
    hrs.forEach(function (h) { max = Math.max(max, h.start + h.done + h.dead + h.need); });
    hrs.forEach(function (h, i) {
      var n = h.start + h.done + h.dead + h.need, gap = from != null && t0 + (i + 1) * 3600 <= from;
      var col = el('div', 'tl-h' + (i > cur ? ' fut' : i === cur ? ' now' : '') + (gap ? ' nodata' : ''));
      var words = TLK.filter(function (x) { return h[x[0]]; }).map(function (x) { return h[x[0]] + ' ' + x[1]; }).join(', ');
      col.title = pad2(i) + ':00–' + pad2(i + 1 === 24 ? 0 : i + 1) + ':00 · ' + (gap ? 'before the oldest event loaded' : i > cur ? 'later today' : words || 'no job events');
      if (n) said.push(pad2(i) + ':00 ' + words);
      col.appendChild(el('span', 'tl-c', n ? String(n) : ''));
      var st = el('div', 'tl-s');
      TLK.forEach(function (x) { if (h[x[0]]) { var sg = el('span', 's-' + x[0]); sg.style.height = (h[x[0]] / max * 100) + '%'; st.appendChild(sg); } });
      col.appendChild(st);
      box.appendChild(col);
      if (i % 3 === 0) { var xl = el('span', i % 6 ? 'x3' : '', pad2(i)); xl.style.left = (i / 24 * 100) + '%'; xs.appendChild(xl); }
    });
    box.setAttribute('aria-label', 'Job events by hour today' + (from != null ? ' (events from ' + hhmm(from) + ')' : '') + ': ' + (said.length ? said.join('; ') : 'none yet'));
    TLK.forEach(function (x) {
      var li = el('li'); li.appendChild(el('span', 'sw s-' + x[0])); li.appendChild(el('b', '', String(tot[x[0]]))); li.appendChild(document.createTextNode(x[1])); lg.appendChild(li);
    });
    if (from != null && from > t0) lg.appendChild(el('li', 'muted', 'events from ' + hhmm(from)));
  }

  /* Next up: the summary's queued list is already in the hub's claim order (priority, depth, id). What each one
     waits for follows claim_job's rules on the data here: a rate-limit back-off, a lock a running job holds (or a
     job ahead of it that claims first), a higher job blocked on the same lock, the role's max_parallel, the slot
     the worker PC keeps for checkers, or no free slot. The hub may still differ (it decides on its next claim). */
  // hub.py lock_conflict / locks_overlap: host:H also holds every key on H (service:H:…) and host:H:sub, and a '!key' is a
  // subtree the job does not hold (site-builder's repo:public minus public/hub …)
  function lockParts(k) { var i = k.indexOf(':'); return i < 0 ? [k, ''] : [k.slice(0, i), k.slice(i + 1)]; }
  function hostHolds(h, r) { return r === h || r.indexOf(h + ':') === 0 || (h === '*' && r.indexOf(':') >= 0); }
  function lockCovers(a, b) {
    var pa = lockParts(a), pb = lockParts(b);
    if (pa[0] !== pb[0]) return pa[0] === 'host' && hostHolds(pa[1], pb[1]);
    return pa[1] === '*' || pa[1] === pb[1] || pb[1].indexOf(pa[1] + '/') === 0 || (pa[0] === 'host' && pb[1].indexOf(pa[1] + ':') === 0);
  }
  function lockConflict(a, b) {
    if (a.charAt(0) === '!' || b.charAt(0) === '!') return false;
    var pa = lockParts(a), pb = lockParts(b);
    if (pa[0] !== pb[0]) return (pa[0] === 'host' && hostHolds(pa[1], pb[1])) || (pb[0] === 'host' && hostHolds(pb[1], pa[1]));
    return pa[1] === '*' || pb[1] === '*' || pa[1] === pb[1] || pa[1].indexOf(pb[1] + '/') === 0 || pb[1].indexOf(pa[1] + '/') === 0 ||
      (pa[0] === 'host' && (pa[1].indexOf(pb[1] + ':') === 0 || pb[1].indexOf(pa[1] + ':') === 0));
  }
  function lockHit(xs, ys) {
    xs = xs.map(String); ys = ys.map(String);
    var ex = xs.filter(function (k) { return k.charAt(0) === '!'; }).map(function (k) { return k.slice(1); });
    var ey = ys.filter(function (k) { return k.charAt(0) === '!'; }).map(function (k) { return k.slice(1); });
    for (var i = 0; i < xs.length; i++) for (var k = 0; k < ys.length; k++) {
      var a = xs[i], b = ys[k];
      if (!lockConflict(a, b)) continue;
      var ab = lockCovers(a, b), ba = lockCovers(b, a);
      if (ab === ba) return b;
      var deep = ab ? b : a, exc = ab ? ex : ey;
      if (!exc.some(function (e) { return lockCovers(e, deep); })) return b;
    }
    return null;
  }
  function nextUp(s) {
    var run = s.running || [], held = run.map(function (j) { return { id: j.id, locks: j.locks || [] }; });
    var roles = {}, perRole = {}, pools = {}, byId = {}, blockedNo = {};
    ((s.roles && s.roles.roles) || []).forEach(function (r) { roles[r.name] = r; });
    run.forEach(function (j) { perRole[j.skill] = (perRole[j.skill] || 0) + 1; byId[j.id] = j; });
    function pool(wn) {
      if (wn in pools) return pools[wn];
      var w = worker(wn === 'console' ? 'console-agent' : wn), sl = w && w.slots;
      if (!sl) return (pools[wn] = null);
      var lim = sl.limit || sl.total || 0, ids = sl.jobs || [];
      var builds = ids.filter(function (id) { var j = byId[id]; return !(j && roles[j.skill] && roles[j.skill].checker); }).length;
      var reserve = wn === WORKER && lim >= 4 ? Math.min((s.roles && s.roles.checker_reserve) || 0, lim - 1) : 0;
      return (pools[wn] = { free: Math.max(0, lim - (sl.busy || 0)), lim: lim, busy: sl.busy || 0, builds: builds, reserve: reserve, blocked: [] });
    }
    return (s.queued || []).map(function (q) {
      var ql = q.locks || [], qp = q.priority || 0, p = pool(q.worker), rm = roles[q.skill] || {}, why = '', k = 'wait', hit = null, hk = null, kind = '', by = null;
      if (q.not_before_in_s) return { j: q, k: 'wait', kind: 'timer', why: 'rate limited · retry in ' + mins(q.not_before_in_s) };
      // claim_job's order: the checker reserve skips a build without reserving its locks; then locks, a higher job
      // blocked on the same lock and the role's cap (those reserve their locks for lower jobs); then a free slot
      if (p && p.reserve && !rm.checker && p.builds >= p.lim - p.reserve) return { j: q, k: 'idle', kind: p.free > 0 ? 'reserve' : 'slot', why: p.free > 0 ? 'last free slot is kept for checkers' : 'waits for a slot · ' + p.busy + '/' + p.lim + ' busy', busy: p.busy, lim: p.lim, taken: p.lim - p.free };
      held.some(function (h) { var x = lockHit(ql, h.locks); if (x) { hit = h; hk = x; } return !!x; });
      var blk = p ? p.blocked : (blockedNo[q.worker] = blockedNo[q.worker] || []);
      var ahead = !hit ? blk.filter(function (b) { return b.p > qp && lockHit(ql, b.locks); })[0] : null;
      if (hit) { why = (hit.sim ? 'after #' : 'waits for #') + hit.id + ' · lock ' + hk; kind = hit.sim ? 'after' : 'lock'; by = hit.id; }
      else if (ahead) { why = 'behind #' + ahead.id + ' (higher priority, same lock)'; kind = 'ahead'; by = ahead.id; }
      else if (rm.max_parallel && (perRole[q.skill] || 0) >= rm.max_parallel) { why = q.skill + ' runs ' + rm.max_parallel + ' at a time'; kind = 'cap'; }
      // no slot report: the hub server runner (worker 'hub') has no workers row and runs queued jobs on its timer
      else if (!p) { why = q.worker === 'hub' ? 'next runner tick' : 'waits for the ' + q.worker + ' worker'; k = 'idle'; kind = 'runner'; }
      else if (p.free > 0) {
        why = 'takes the next free slot'; k = 'go'; kind = 'go';
        p.free--; if (!rm.checker) p.builds++; perRole[q.skill] = (perRole[q.skill] || 0) + 1;
        held.push({ id: q.id, locks: ql, sim: true });
      } else { why = 'waits for a slot · ' + p.busy + '/' + p.lim + ' busy'; k = 'idle'; kind = 'slot'; }
      if (k === 'wait') blk.push({ id: q.id, p: qp, locks: ql });     // only lock, higher-job and role-cap waits reserve their locks
      // kind / by / lock / busy / lim: the same reason, structured for the Now running flow (by: the job it waits on)
      return { j: q, k: k, why: why, kind: kind, by: by, lock: hk, busy: p ? p.busy : null, lim: p ? p.lim : null, taken: p ? p.lim - p.free : null };
    });
  }
  var nextSig = null, NEXT_MAX = 8;
  // the summary lists at most 30 queued jobs; its status counts carry the real total
  function queuedTotal(s) { return s ? Math.max((s.queued || []).length, (s.jobs && s.jobs.queued) || 0) : 0; }
  // one Next up row: Today's list and the idle Now running card share it
  function nextLi(x) {
    var j = x.j, li = el('li');
    li.appendChild(el('span', 'nx-id', '#' + j.id));
    var g = el('span', 'nx-g', firstLine(j.goal, 160)); g.title = firstLine(j.goal); li.appendChild(g);
    var nr = el('span', 'nx-r', (j.skill || '') + (j.worker && j.worker !== WORKER ?' · ' + j.worker : ''));
    var nb = mbadge(j); if (nb) nr.appendChild(nb);         // hub 1.40
    li.appendChild(nr);
    var w = el('span', 'nx-w ' + x.k); w.title = x.why + (j.priority ? ' · priority ' + j.priority : '');
    w.appendChild(el('i', '', x.k === 'go' ? '▸' : '◦')).setAttribute('aria-hidden', 'true');
    w.appendChild(document.createTextNode(x.why));
    if (j.priority) w.appendChild(el('span', 'tag', 'priority ' + j.priority));
    li.appendChild(w);
    var bl = blockedLine(j, 'span'); if (bl) li.appendChild(bl);       // hub 1.40: the local model is offline
    return li;
  }
  function renderNext() {
    var s = last && last.hub, box = $('#today-next');
    var list = s ? nextUp(s) : null, total = queuedTotal(s);
    var sig = JSON.stringify([total, list ? list.map(function (x) { return [x.j.id, firstLine(x.j.goal, 160), x.j.skill, x.j.worker, x.j.priority, x.why, x.k, x.j.model, x.j.blocked]; }) : null]);
    if (sig === nextSig) return;
    nextSig = sig;
    keepFocus(box, function (b) {
      if (!list) { b.appendChild(el('p', 'muted', 'Hub unreachable.')); return; }
      if (!list.length) { b.appendChild(el('p', 'muted', total ? total + ' queued, not in this snapshot (job ledger).' : 'Nothing queued.')); return; }
      var ol = el('ol', 'nx');
      list.slice(0, NEXT_MAX).forEach(function (x) { ol.appendChild(nextLi(x)); });
      b.appendChild(ol);
      if (total > NEXT_MAX) b.appendChild(el('p', 'td-more-n', '+ ' + (total - Math.min(NEXT_MAX, list.length)) + ' more queued (job ledger)'));
    });
  }
  /* a PR link: the hub's own pr_url if it ever sends one (only an http(s) github.com pull URL), else the LAST pull URL in
     the 400-character output preview (a report names its PR at the end). Nothing else becomes a link. */
  var PR_ONE = /^https?:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/pull\/(\d{1,7})$/;
  var PR_ALL = /\bhttps?:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/pull\/(\d{1,7})\b/g;
  function prOf(j) {
    var m = typeof j.pr_url === 'string' ? PR_ONE.exec(j.pr_url) : null, x;
    if (m) return m;
    PR_ALL.lastIndex = 0;
    while ((x = PR_ALL.exec(j.output_preview || ''))) m = x;
    return m;
  }
  /* is every job finished today loaded? recent_jobs is the 15 top-level jobs updated last: if it is short, or its
     oldest was updated before midnight, nothing (top-level) that finished today is missing */
  function doneComplete() {
    var r = (last && last.hub && last.hub.recent_jobs) || [], t0 = dayStart();
    return r.length < 15 || r.some(function (j) { return (ts(j.updated) || 0) < t0; });
  }
  function doneCount() { return doneToday().length + (doneComplete() ? '' : '+'); }      // 8+: at least 8 (the panel holds the newest jobs only)
  var histErr = false;      // the last history poll failed: the blocks that need it say so instead of loading forever
  var doneSig = null, DONE_MAX = 8;
  function doneToday() {
    var t0 = dayStart();
    return allJobs().filter(function (j) { return (j.status === 'done' || j.status === 'resolved' || j.status === 'failed') && (ts(j.updated) || 0) >= t0; })
                    .sort(function (a, b) { return (ts(b.updated) || 0) - (ts(a.updated) || 0) || b.id - a.id; });
  }
  function renderDone() {
    var s = last && last.hub, box = $('#today-done'), list = doneToday();
    var rows = list.map(function (j) { var m = prOf(j); return [j.id, j.status, firstLine(j.goal, 160), hhmm(ts(j.updated)), m ? m[0] : '', m ? m[1] : '']; });
    var full = doneComplete(), sig = JSON.stringify([!!s, !!hist, histErr, full, rows]);
    if (sig === doneSig) return;
    doneSig = sig;
    keepFocus(box, function (b) {
      if (!rows.length) { b.appendChild(el('p', 'muted', !s ? 'Hub unreachable.' : hist || (full && histErr) ? 'Nothing finished yet today.' : histErr ? 'Job history unavailable.' : 'Loading…')); return; }
      var ul = el('ul', 'dn');
      rows.slice(0, DONE_MAX).forEach(function (r) {
        var li = el('li'), bad = r[1] === 'failed';
        li.appendChild(dot(bad ? 'dead' : 'done', bad ? 'failed' : r[1] === 'resolved' ? 'resolved by hand' : 'done'));
        li.appendChild(el('span', 'dn-id', '#' + r[0]));
        var g = el('span', 'dn-g', r[2]); g.title = r[2]; li.appendChild(g);
        li.appendChild(el('span', 'dn-o' + (bad ? ' bad' : ''), (bad ? 'failed' : r[1] === 'resolved' ? 'resolved' : 'done') + ' ' + r[3]));
        if (r[4]) {
          var a = el('a', 'pr', 'PR #' + r[5]); a.href = r[4]; a.target = '_blank'; a.rel = 'noopener noreferrer';
          a.dataset.k = 'pr-' + r[0]; a.setAttribute('aria-label', 'Pull request ' + r[5] + ' from job #' + r[0] + ' (GitHub, new tab)'); a.title = r[4];
          li.appendChild(a);
        } else li.appendChild(el('span', 'pr-none'));
        ul.appendChild(li);
      });
      b.appendChild(ul);
      if (rows.length > DONE_MAX || !full) b.appendChild(el('p', 'td-more-n', (full ? rows.length : 'At least ' + rows.length) + ' finished today' +
        (rows.length > DONE_MAX ? ', newest ' + DONE_MAX + ' shown' : '') + (full ? '' : ' (the panel holds the newest jobs only)') + ' · job ledger'));
    });
    return rows.length;
  }
  var healthSig = null;
  function whenRun(t) {             // today: 14:30 · yesterday: yesterday 14:30 · older: 3d ago
    if (t == null) return '?';
    var t0 = dayStart(); if (t >= t0) return hhmm(t);
    var d = Math.ceil((t0 - t) / 86400);
    return d <= 1 ? 'yesterday ' + hhmm(t) : d + 'd ago';
  }
  function renderHealth() {
    var s = last && last.hub, box = $('#today-health'), groups = [];
    if (s) {
      groups.push(['Workers', (s.workers || []).map(function (w) {
        var fresh = w.seen_ago_s != null && w.seen_ago_s < 300, sl = w.slots, lim = sl ? sl.limit || sl.total || 0 : 0;
        return [!fresh ? 'dead' : sl && sl.busy ? 'run' : 'done', w.name,
                (sl ? sl.busy + '/' + lim + ' slots busy' + ((sl.total || 0) > lim ? ' · ' + (sl.total - lim) + ' paused' : '') : 'no slot report') +
                (!fresh ? ' · silent' : w.claude_ready === false ? ' · signed out' : '')];
      }), 'No worker has reported.']);
      var seenP = {}, pl = [];
      (s.pipelines || []).forEach(function (r) {      // newest run first: the first one per pipeline is its last run
        if (seenP[r.pipeline]) return; seenP[r.pipeline] = 1;
        var ok = r.ok === true || r.ok === 1, bad = r.ok === false || r.ok === 0;
        pl.push([ok ? 'done' : bad ? 'dead' : 'idle', r.pipeline, (ok ? 'ok' : bad ? 'failing' : 'ran') + (r.started ? ' · last run ' + whenRun(ts(r.started)) : '')]);
      });
      (s.workers || []).forEach(function (w) {        // 1.40: the Selfhosted lane, from its worker's last report
        var lm = w.local_models && w.local_models.selfhosted;
        if (!lm) return;
        var beat = ts(lm.at), run = ((s.running) || []).filter(function (j) { return mfam(j) === 'selfhosted'; });
        pl.push([!lm.up ? 'dead' : run.length ? 'run' : 'done', 'Selfhosted',
                 (lm.up ? (run.length ? 'running ' + run.map(function (j) { return '#' + j.id; }).join(' ') : 'up · idle')
                        : 'offline: ' + (lm.why || 'no reason given')) +
                 (oblPerf(w) ? ' · ' + oblPerf(w) : '') +          // 1.41: last tokens/s and context size
                 (beat != null ? ' · heartbeat ' + mins(Math.max(0, nowS() - beat)) + ' ago' : '') + ' · ' + w.name]);
      });
      groups.push(['Pipelines', pl, 'No pipeline runs recorded.']);
      var c = s.chats;
      if (c && c.chats != null) groups.push(['Chats', [[c.needs_review ? 'need' : 'done', c.chats + ' chats',
        c.routed + ' routed · ' + c.needs_review + ' need review' + (c.unrouted ? ' · ' + c.unrouted + ' without a thread' : '')]], '']);
    }
    var sig = JSON.stringify([!!s, groups]);
    if (sig === healthSig) return;
    healthSig = sig;
    clear(box);
    if (!s) { box.appendChild(el('p', 'muted', 'Hub unreachable.')); return; }
    var dl = el('dl', 'hl');
    groups.forEach(function (g) {
      dl.appendChild(el('dt', '', g[0]));
      var dd = el('dd');
      if (!g[1].length) dd.appendChild(el('span', 'muted', g[2]));
      g[1].forEach(function (x) {
        var it = el('span', 'hl-i');
        it.appendChild(dot(x[0], x[1] + ': ' + ({ run: 'busy', done: 'ok', dead: x[2].indexOf('failing') === 0 ? 'failing' : 'not seen', idle: 'unknown', need: 'needs review' }[x[0]])));
        it.appendChild(el('b', '', x[1])); it.appendChild(el('span', 'mono', x[2]));
        dd.appendChild(it);
      });
      dl.appendChild(dd);
    });
    box.appendChild(dl);
  }
  /*
     localStorage and on the card (static markup, so the 12 s refresh never touches it). Wide screens show them. */
  var MORE_K = 'pwhub.today.more', moreOpen = false;
  try { moreOpen = localStorage.getItem(MORE_K) === '1'; } catch (e) { /* storage blocked: starts shut */ }
  function setMore(o) {
    moreOpen = o;
    $('#t-status').classList.toggle('more-open', o);
    $('#today-more').setAttribute('aria-expanded', o ? 'true' : 'false');
  }
  setMore(moreOpen);
  $('#today-more').addEventListener('click', function () {
    setMore(!moreOpen);
    try { localStorage.setItem(MORE_K, moreOpen ? '1' : '0'); } catch (e) { /* not kept */ }
    renderMoreLabel();
  });
  function renderMoreLabel() {
    var s = last && last.hub, nq = queuedTotal(s), nd = doneCount();
    setT($('#today-more'), moreOpen ? 'Less' : 'More · next up ' + nq + ' · done today ' + nd + ' · by hour · health');
  }
  function renderTodayMore() { renderTimeline(); renderNext(); renderDone(); renderHealth(); renderMoreLabel(); }

  /* ---------------------------------------------------------------- waiting cards */
  function tagOf(j) {
    if (GATE && j.skill === GATE) {
      var m = /What:\s*(dns|fw):/i.exec(j.goal || '');
      if (m && m[1].toLowerCase() === 'dns') return ['DNS', 'tag-dns'];
      if (m) return ['Firewall', 'tag-fw'];
      return ['Infra', 'tag-fw'];
    }
    return ['Job', 'tag-job'];
  }
  function whoAsked(j) {
    var m = /\nChat:\s*([^\n]+)/.exec(j.goal || '');
    var who = m ? m[1].trim() : (j.requested_by || threadTitle(j.thread_id) || j.skill);
    var t = ts(j.created);
    return firstLine(who, 34) + (t ? ' · ' + mins(Math.max(0, nowS() - t)) + ' ago' : '');
  }
  var openGoal = {};
  /* Jobs answered here, by id: {msg, bad, at, updated}. The hub snapshot can still list a job for a
     while after it was resolved, so a handled job stays out of the list until the hub drops it, or
     until it comes back with a new `updated` (it ran again and asks again). Its one-line receipt
     shows for NOTE_MS. */
  var handled = {}, unsure = {}, NOTE_MS = 12000, HANDLED_MAX = 10 * 60 * 1000;
  /* One place decides what is still "handled", so the badge, alarm, KPI and list always agree.
     Listed with a new `updated`: it ran and asks again, show it. Still listed unchanged after
     HANDLED_MAX: show the card again, marked "you answered this here" (unsure), rather than hide it. */
  function pruneHandled(list) {
    var t = Date.now(), byId = {};
    list.forEach(function (j) { byId[j.id] = j; });
    Object.keys(unsure).forEach(function (id) { if (!byId[id]) delete unsure[id]; });
    Object.keys(handled).forEach(function (id) {
      var h = handled[id], j = byId[id];
      if (j && j.updated !== h.updated) delete handled[id];
      else if (j && t - h.at > HANDLED_MAX) { unsure[id] = h.at; delete handled[id]; }
      else if (!j && t - h.at >= NOTE_MS) delete handled[id];
    });
  }
  function doneNote(id, h) {
    var c = el('div', 'wcard done'); c.id = 'job-' + id; c.tabIndex = -1; c.setAttribute('role', 'status');
    c.appendChild(el('b', '', h.msg));
    if (h.extra) c.appendChild(el('span', 'mono', h.extra));
    if (h.bad) c.appendChild(el('span', 'bad', h.bad));
    return c;
  }
  function card(j) {
    var tg = tagOf(j), c = el('div', 'wcard job'); c.id = 'job-' + j.id;
    var h = el('div', 'h');
    h.appendChild(dot('need', 'needs you'));
    h.appendChild(el('span', 'tag ' + tg[1], tg[0]));
    h.appendChild(el('b', '', '#' + j.id));
    var cb = mbadge(j); if (cb) h.appendChild(cb);            // hub 1.40
    h.appendChild(el('span', 'who', whoAsked(j)));
    c.appendChild(h);
    var ln = el('div', 'line', firstLine(GATE && j.skill === GATE ?(/What:\s*([^\n]+)/.exec(j.goal || '') || [0, j.goal])[1] : j.goal));
    ln.title = firstLine(j.goal); c.appendChild(ln);
    if (j.human_reason) c.appendChild(el('div', 'wait', j.human_reason));
    var lk = locks(j); if (lk) c.appendChild(lk);
    var dt = el('details'); dt.appendChild(el('summary', '', 'Full goal')); dt.appendChild(el('pre', '', j.goal)); c.appendChild(dt);
    dt.open = !!openGoal[j.id]; dt.addEventListener('toggle', function () { openGoal[j.id] = dt.open; });   // survives the refresh
    // hub 1.6: a job that stopped on a QUESTION (not a gate) gets a reply, never a bare "approved".
    // With options: one button per option plus a free reply. Without: a reply box, and Approve stays
    // for a plain yes/no ("carry on"). Hub 1.15: options are only what the job marked as options (a plan's
    // numbered steps stay text), and a job that said what it recommends gets "Approve rec.": the job
    // is told "Go with your recommended option." and the hub logs it as approving that recommendation.
    var ask = !!j.question, opts = (ask && j.options) || [], rec = ask ? j.recommended || '' : '';
    if (ask) {
      var qd = el('details', 'q'); qd.open = true;
      qd.appendChild(el('summary', '', 'The job asks'));
      qd.appendChild(el('pre', '', j.question)); c.appendChild(qd);
      if (rec) c.appendChild(el('div', 'advnote', 'The job recommends: ' + rec));
    }
    if (j.advice_state === 'pending' || j.advice_state === 'advising')
      c.appendChild(el('div', 'advnote', 'The auto-advisor is answering this' + (j.advice_state === 'advising' ? ' now' : '') + '. Answer it yourself first and yours wins.'));
    else if (j.advice_state === 'escalated') c.appendChild(el('div', 'advnote', 'The auto-advisor left this one to you.'));
    // hub 1.11, approve-and-log since 1.12: the auto-approver on the pre-run gate
    if (!ask && (j.approve_state === 'pending' || j.approve_state === 'reviewing'))
      c.appendChild(el('div', 'advnote', 'The auto-approver is reviewing this' + (j.approve_state === 'reviewing' ? ' now' : '') + ': it approves and logs it unless it has a concrete reason not to. Approve or decline it yourself first and yours wins.'));
    else if (!ask && j.approve_state === 'held') c.appendChild(el('div', 'advnote', 'The auto-approver held this for you: ' + (j.approve_note || 'no reason given')));
    else if (!ask && j.approve_state === 'skipped' && j.approve_note) c.appendChild(el('div', 'advnote', 'Not auto-approved, waits for you: ' + j.approve_note));
    if (unsure[j.id]) c.appendChild(el('div', 'advnote', 'You answered this here ' + mins((Date.now() - unsure[j.id]) / 1000) + ' ago, but the hub still lists it as waiting.'));
    var a = el('div', 'act'), inp = el('input');
    inp.placeholder = ask ? (opts.length ? 'or write your own reply' : 'your reply') : 'answer (optional)';
    inp.setAttribute('aria-label', (ask ? 'Reply to job #' : 'Answer for job #') + j.id + (ask ? '' : ' (optional)'));
    var no = el('button', 'no', 'Decline #' + j.id), ok = el('button', 'ok', ask ? 'Send reply #' + j.id : 'Approve #' + j.id);
    var first = el('button', 'first', (ask ? 'Send reply #' : 'Approve #') + j.id + ', run next');
    var yes = ask && (rec || (!opts.length && j.bare_ok !== false)) ? el('button', 'no', (rec ? 'Approve rec. #' : 'Approve #') + j.id) : null;
    if (yes && rec) yes.setAttribute('aria-label', 'Approve rec. #' + j.id + ': ' + rec);
    var optBtns = opts.map(function (o) { var b = el('button', 'opt', o); b.type = 'button'; b.setAttribute('aria-label', 'Answer job #' + j.id + ' with option ' + o); return b; });
    ok.type = no.type = first.type = 'button'; if (yes) yes.type = 'button';
    var res = el('div', 'res'); res.setAttribute('role', 'status');
    function say(m, bad) { res.textContent = m; res.className = 'res' + (bad ? ' bad' : ''); }
    var busy = false, hadFocus = false;   // focus at click time: Chrome blurs a button once it is disabled
    function lock(on) {
      busy = on; c.setAttribute('aria-busy', on ? 'true' : 'false');
      ok.disabled = no.disabled = first.disabled = inp.disabled = on; if (yes) yes.disabled = on; optBtns.forEach(function (b) { b.disabled = on; });
    }
    function settle(h) {                   // collapse to the one-line receipt and refresh the list now
      h.at = Date.now(); h.updated = j.updated; handled[j.id] = h;
      var had = hadFocus || c.contains(document.activeElement), n = doneNote(j.id, h);
      if (c.parentNode) c.parentNode.replaceChild(n, c);
      if (had) n.focus();
      load();          // badge, alarm and KPI drop it now; the list itself re-renders once no other hold is on
    }
    function go(d, top, ans, bare) {      // bare: the yes/no Approve, or (1.15) Approve recommendation
      if (busy) return;                    // one request per card: no double submit
      ans = ans != null ? ans : inp.value.trim();
      if (ask && d === 'approve' && !ans && !bare) { say('Write a reply' + (opts.length ? ' or pick an option' : '') + ' first.', true); inp.focus(); return; }
      hadFocus = c.contains(document.activeElement); lock(true); pending++; say((d === 'approve' ? (ans ? 'Sending to' : 'Approving') : 'Declining') + ' #' + j.id + '…');
      var body = { job: j.id, decision: d, answer: ans, first: !!top };
      if (d === 'approve' && !ans && ask) {   // what the card showed: the hub refuses if the job has asked again since
        body.recommended = rec; if (j.question_sha) body.question_sha = j.question_sha;
      }
      api('POST', 'resolve', body).then(function (r) {
        pending--;
        if (!r.ok && /not waiting on a human/i.test(r.error || '')) {   // answered already (another tab, a home dashboard, a stale list)
          settle({ msg: '#' + j.id + ' was already answered' }); return;
        }
        if (!r.ok) { lock(false); hold(ERR_HOLD); say('#' + j.id + ' not ' + (d === 'approve' ? 'answered' : 'declined') + ': ' + (r.error || 'unknown error'), true); return; }
        var pl = r.ext_ledger || {};
        settle({
          msg: d === 'approve' ? '✓ #' + j.id + (ans ? ' answered' : r.recommended ? ' recommendation approved' : ' approved') + ', queued' + (top ? ' first' : '') : '✗ #' + j.id + ' declined',
          extra: pl.seq ? LEDGER + ' span #' + pl.seq + (pl.chain_ok == null ? ' (chain not re-checked)' : pl.chain_ok ? ', chain intact' : '') : '',
          bad: pl.off ? '' : !pl.seq ? 'Not in ' + LEDGER + ': ' + (pl.error || 'no receipt') : pl.chain_ok === false ? LEDGER + ' CHAIN BROKEN' : ''
        });
      });
    }
    ok.onclick = function () { go('approve'); }; no.onclick = function () { go('decline'); };
    first.onclick = function () { go('approve', true); };
    if (yes) yes.onclick = function () {   // never drops a typed reply silently
      if (inp.value.trim()) { say('You typed a reply: send it, or clear it to approve' + (rec ? ' the recommendation' : '') + '.', true); inp.focus(); return; }
      go('approve', false, '', true);
    };
    optBtns.forEach(function (b, i) { b.onclick = function () { go('approve', false, 'Option ' + opts[i]); }; });
    a.addEventListener('pointerdown', function () { hold(1500); });
    optBtns.forEach(function (b) { a.appendChild(b); });
    a.appendChild(inp); a.appendChild(no); if (yes) a.appendChild(yes); a.appendChild(ok); a.appendChild(first);
    c.appendChild(a); c.appendChild(res);
    return c;
  }

  /* ---------------------------------------------------------------- auto-advisor (hub 1.6) */
  var advOpen = {};
  function advisedBusy() {
    var a = document.activeElement, n = $('#advised');
    return pending > 0 || Date.now() < holdUntil || (n && n.contains(a) && a.tagName === 'INPUT' && a.value.trim() !== '');
  }
  function renderAdvised() {
    var s = last && last.hub, n = $('#advised'), list = (s && s.advised) || [];
    if (advisedBusy()) return;
    clear(n); n.hidden = !list.length;
    if (!list.length) return;
    n.appendChild(el('h3', 'lbl', 'Answered by the advisor'));
    list.forEach(function (x) {
      var c = el('div', 'wcard adv'); c.id = 'advice-' + x.id;
      var h = el('div', 'h'); h.appendChild(el('span', 'tag tag-job', 'Auto')); h.appendChild(el('b', '', '#' + x.id));
      h.appendChild(el('span', 'who', (x.at ? mins(Math.max(0, nowS() - ts(x.at))) + ' ago · ' : '') + x.status)); c.appendChild(h);
      c.appendChild(el('div', 'line', firstLine(x.goal))).title = firstLine(x.goal);
      var q = el('div', 'qa'); q.appendChild(el('span', 'k', 'Asked')); q.appendChild(document.createTextNode(firstLine(x.reason_line || x.question, 300))); c.appendChild(q);
      var an = el('div', 'qa'); an.appendChild(el('span', 'k', 'Answered')); an.appendChild(document.createTextNode(x.answer)); c.appendChild(an);
      if (x.reason) { var rs = el('div', 'qa mut'); rs.appendChild(el('span', 'k', 'Why')); rs.appendChild(document.createTextNode(x.reason)); c.appendChild(rs); }
      var ov = x.overridden;
      if (ov) { c.appendChild(el('div', 'advnote', (ov.how === 'replaced' ? 'You replaced it: ' : 'Your correction went to the job: ') + ov.answer)); n.appendChild(c); return; }
      if (x.status === 'cancelled' || x.status === 'declined' || x.status === 'needs_human') { n.appendChild(c); return; }
      var dt = el('details'); dt.appendChild(el('summary', '', x.reclaimed ? 'Override (the job has picked it up: posts a correction)' : 'Override (replaces the answer before the job runs again)'));
      if (!jumped && location.hash === '#advice-' + x.id) advOpen[x.id] = true;     // opened from the ntfy push, once
      dt.open = !!advOpen[x.id]; dt.addEventListener('toggle', function () { advOpen[x.id] = dt.open; });
      var a = el('div', 'act'), inp = el('input'); inp.placeholder = 'your answer instead'; inp.setAttribute('aria-label', 'Override the advisor on job #' + x.id);
      var b = el('button', 'ok', 'Override #' + x.id); b.type = 'button';
      var res = el('div', 'res'); res.setAttribute('role', 'status');
      b.onclick = function () {
        var v = inp.value.trim();
        if (!v) { res.textContent = 'Write your answer first.'; res.className = 'res bad'; inp.focus(); return; }
        b.disabled = inp.disabled = true; pending++; res.textContent = 'Sending…'; res.className = 'res';
        api('POST', 'override', { job: x.id, answer: v }).then(function (r) {
          pending--;
          if (!r.ok) { b.disabled = inp.disabled = false; hold(ERR_HOLD); res.textContent = 'Not sent: ' + (r.error || 'unknown error'); res.className = 'res bad'; return; }
          res.textContent = r.how === 'replaced' ? '✓ Replaced: the job runs with your answer.' : '✓ Correction posted to job #' + x.id + '’s context and thread.';
          hold(HOLD); setTimeout(load, HOLD + 50);
        });
      };
      a.addEventListener('pointerdown', function () { hold(1500); });
      a.appendChild(inp); a.appendChild(b); dt.appendChild(a); dt.appendChild(res); c.appendChild(dt);
      n.appendChild(c);
    });
  }
  /* ---------------------------------------------------------------- unfinished jobs (hub 1.20)
     Under Waiting on you: what the reconciler found unfinished (reason codes, age, continuation state) and its
     settings (Off / Report / Continue and the thresholds). The cards are rebuilt on every refresh; the settings
     form is built once and keeps what the owner typed only while focus is in it or it is open with unsaved edits (fix
     */
  var UNF_TXT = {
    waiting_output: 'last reply still waiting', failed: 'failed', pr_draft: 'PR still draft',
    pr_needs_claude: 'PR needs-claude', ship_check_missing: 'no pre-merge review on PR head', pr_open: 'PR open, not merged',
    unpushed: 'unpushed work', worktree_left: 'worktree left', infra_claim_open: 'infra claim open',
    install_pending: 'install not done', stale: 'running, no activity'
  };
  var UNF_STATE = { flagged: 'flagged', continuing: 'continuing', asked: 'asked you once' };
  var unfDirty = false, unfErr = '', unfSet = null;
  // hub 1.20 settled outcome: each card's Settle form keeps what the owner typed across the rebuilds (job -> {open, reason,
  // sb, msg}), and focus goes back to the field they were in
  var unfSettle = {};
  var settledMsg = {};     // job -> the last failed Confirm / Unsettle's message (the Settled list)
  var settledOpen = {};    // job -> its note shown in full (the Settled list; kept across the refresh)
  var UNF_LIVE = ['queued', 'needs_human', 'running', 'waiting'];   // reconcile.LIVE: settle() refuses these
  function unfSettleForm(job) {
    var S = unfSettle[job] || (unfSettle[job] = { open: false, reason: '', sb: '', msg: '', bad: false });
    var dt = el('details', 'unf-settle'); dt.open = S.open;
    dt.addEventListener('toggle', function () { S.open = dt.open; });
    dt.appendChild(el('summary', '', 'Settle…'));
    var f = el('form', 'unf-form');
    var rl = el('label', 'unf-f unf-why', 'Why it is settled'), ri = el('input');
    ri.type = 'text'; ri.id = 'unf-r-' + job; ri.maxLength = 500; ri.required = true; ri.value = S.reason;
    ri.placeholder = 'what finished it, e.g. PR #346 merged, nothing to install';
    ri.addEventListener('input', function () { S.reason = ri.value; });
    rl.appendChild(ri); f.appendChild(rl);
    var sl = el('label', 'unf-f', 'Superseded by job # (optional)'), si = el('input');
    si.type = 'number'; si.id = 'unf-s-' + job; si.min = 1; si.step = 1; si.value = S.sb;
    si.addEventListener('input', function () { S.sb = si.value; });
    sl.appendChild(si); f.appendChild(sl);
    var b = el('button', 'ok', 'Mark settled'); b.type = 'submit'; f.appendChild(b);
    var res = el('p', 'res' + (S.bad ? ' bad' : ''), S.msg); res.setAttribute('role', 'status');
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      var body = { job: job, reason: ri.value };
      if (si.value) body.superseded_by = si.value;
      b.disabled = true; pending++; res.textContent = 'Saving…'; res.className = 'res';
      api('POST', 'settle', body).then(function (r) {
        pending--; b.disabled = false;
        if (!r.ok) { S.msg = 'Not saved: ' + (r.error || 'unknown error'); S.bad = true; res.textContent = S.msg; res.className = 'res bad'; return; }
        delete unfSettle[job];
        if (last && last.hub && r.unfinished) last.hub.unfinished = r.unfinished;
        renderUnfinished();
      });
    });
    dt.appendChild(f); dt.appendChild(res);
    dt.appendChild(el('p', 'muted unf-note', 'The reconciler then leaves this job alone unless something new shows up ' +
      '(a new PR, or new unpushed work). It cancels and approves nothing.'));
    return dt;
  }
  // content i don't look at often. Ditto for job ledger."): the Settled list and the Job ledger are one header line (a
  // button, aria-expanded) until opened; open or shut is kept per section in localStorage (shut by default) and in
  // accOpen across the rebuilds
  var ACC_K = { settled: 'pwhub.acc.settled', ledger: 'pwhub.acc.ledger' }, accOpen = {};
  Object.keys(ACC_K).forEach(function (k) {
    try { accOpen[k] = localStorage.getItem(ACC_K[k]) === '1'; } catch (e) { accOpen[k] = false; }   // storage blocked: shut
  });
  function accKeep(k, on) {
    accOpen[k] = !!on;
    try { localStorage.setItem(ACC_K[k], on ? '1' : '0'); } catch (e) { /* not kept */ }
  }
  // the request both Confirm buttons make (a row's and Confirm all's): who it is by becomes the owner, nothing else changes
  function settleConfirm(job) { return api('POST', 'settle', { job: job, confirm: true }); }
  function settleConfirmed(job, r) {     // its answer: a failure stays on the row (settledMsg), a success refreshes the list
    if (!r.ok) { settledMsg[job] = 'Not confirmed: ' + firstLine(r.error || 'unknown error', 160); return; }
    delete settledMsg[job];
    if (last && last.hub && r.unfinished) last.hub.unfinished = r.unfinished;
  }
  // Rows one `settle` run made together (same note, same second) are one group: the note once, the jobs under it.
  function settledKind(x) {
    var t = x.successor ? ['auto', 'settled by the reconciler: a successor finished']
      : x.kind === 'cancelled' ? ['ended', 'settled when its continuation was ended'] : ['settled', 'settled by ' + (x.by || '?')];
    var c = el('span', 'tag', t[0]); c.title = t[1]; return c;
  }
  function unfSettledList(U) {
    var wrap = el('div', 'unf-settled');
    // awaiting the owner: an agent's settlement (confirm) not flagged again since (a reflagged one has no Confirm button)
    var todo = U.settled.filter(function (x) { return x.confirm && !x.reflagged; });
    // shut: one header line, the count and how many wait for their Confirm; the rows are built only when it opens
    var hd0 = el('h4', 'lbl acc-h'), tg = el('button', 'acc-t', 'Settled jobs');
    tg.type = 'button'; tg.id = 'unf-acc'; tg.setAttribute('aria-controls', 'unf-sb');
    tg.setAttribute('aria-expanded', accOpen.settled ? 'true' : 'false');
    tg.appendChild(el('span', 'acc-n', ' · ' + U.settled.length));
    if (todo.length) tg.appendChild(el('span', 'acc-n acc-todo', ' · ' + todo.length + ' to confirm'));
    hd0.appendChild(tg); wrap.appendChild(hd0);
    var body = el('div', 'acc-b'); body.id = 'unf-sb'; body.hidden = !accOpen.settled;
    wrap.appendChild(body);
    tg.addEventListener('click', function () {
      accKeep('settled', !accOpen.settled);
      tg.setAttribute('aria-expanded', accOpen.settled ? 'true' : 'false');
      if (accOpen.settled && !body.firstChild) unfSettledRows(U, todo, wrap, body);
      body.hidden = !accOpen.settled;
    });
    if (accOpen.settled) unfSettledRows(U, todo, wrap, body);
    return wrap;
  }
  // the opened Settled list: who settled them, Confirm all (when agents' settlements wait), the rows
  function unfSettledRows(U, todo, wrap, body) {
    // recorded settlements are this week's; successor rows hold as long as the successor finished, so no 'this week'
    var nrec = U.settled.filter(function (x) { return !x.successor; }).length, nsucc = U.settled.length - nrec;
    // (the line test_reconcile_settled.py checks: successor rows counted apart; with none, every row is this week's)
    body.appendChild(el('p', 'muted unf-sn', nsucc ? 'Settled · ' + U.settled.length + ' (' + nrec + ' recorded this week, ' +
      nsucc + ' by a finished successor)' : 'Settled this week · ' + U.settled.length));
    if (todo.length) {
      // Confirm all: the rows' own Confirm request, once per awaiting row, one after the other; a failure stays on its
      // row (settledMsg); the list redraws at the end (pending holds the poll's rebuild meanwhile)
      var bar = el('div', 'unf-ca'), ca = el('button', 'mini', 'Confirm all · ' + todo.length);
      ca.type = 'button'; ca.id = 'unf-ca';
      ca.title = 'record the ' + todo.length + ' settlements agents made as yours, one at a time (reasons and evidence unchanged)';
      var res = el('span', 'muted', ''); res.setAttribute('role', 'status');
      ca.addEventListener('click', function () {
        var list = todo.slice(), i = 0;
        ca.disabled = true; pending++;
        Array.prototype.forEach.call(wrap.querySelectorAll('.unf-sa button'), function (b) { b.disabled = true; });
        (function next() {
          if (i >= list.length) { pending--; renderUnfinished(); return; }
          var x = list[i++];
          res.textContent = 'Confirming ' + i + ' of ' + list.length + '…';
          settleConfirm(x.job).then(function (r) { settleConfirmed(x.job, r); next(); });
        })();
      });
      bar.appendChild(ca); bar.appendChild(res);
      body.appendChild(bar);
    }
    var ul = el('ul', 'unf-sl');
    function chip(x, inGroup) {
      if (x.confirm && x.reflagged) {
        // flagged again since (new evidence): confirming the old settlement would hide that; settle anew or unsettle
        var t = el('span', 'tag tag-job', 'flagged again'); t.title = 'an agent’s settlement, flagged again since: new evidence';
        return t;
      }
      if (x.confirm) {
        // an agent set it (settle_job over the MCP connector, or a successor link an agent made): it holds, but it is
        // the owner's to confirm or undo
        var c = el('span', 'tag tag-job', 'agent: confirm?'); c.title = 'an agent set this (' + (x.by || '?') + '): confirm or unsettle it';
        return c;
      }
      return inGroup ? el('span') : settledKind(x);
    }
    // the reason column: what settled it, said once; the full reason in the title
    function why(x) {
      var w = el('span', 'unf-sw'), sb = x.superseded_by, reason = String(x.reason || '');
      var m = /^superseded by job #(\d+) \(([^)]*)\)(.*)$/.exec(firstLine(reason));
      var restates = m && sb && String(m[1]) === String(sb);
      if (sb) {
        var lead = el('span', '', 'superseded by ');
        var a = jobLink(sb, false); a.textContent = '#' + sb; lead.appendChild(a);
        if (restates) lead.appendChild(document.createTextNode(' · ' + m[2] + (m[3] ? ' · ' + m[3].replace(/^\W+|\W+$/g, '') : '')));
        else if (reason) lead.appendChild(document.createTextNode(' ·'));     // the note follows in the next flex item
        w.appendChild(lead);
      }
      if (reason && !restates) w.appendChild(noteBtn(x.job, reason));
      if (!x.successor) w.appendChild(el('small', '', (x.by || '?') + ' · ' + (whenTxt(x.at) || '?')));
      w.title = reason;
      return w;
    }
    // a long note ends in an ellipsis at the column edge; click or Enter shows all of it (kept across the refresh)
    function noteBtn(job, reason) {
      var b = el('button', 'unf-nt', reason.trim()); b.type = 'button'; b.id = 'unf-x-' + job;
      b.setAttribute('aria-expanded', settledOpen[job] ? 'true' : 'false');
      b.addEventListener('click', function () {
        settledOpen[job] = !settledOpen[job]; b.setAttribute('aria-expanded', settledOpen[job] ? 'true' : 'false');
      });
      return b;
    }
    function actions(x) {
      var sa = el('span', 'unf-sa');
      if (x.confirm && !x.reflagged) {
        // Confirm changes only who it is by: its reason, time and evidence stay
        var cb = el('button', 'mini', 'Confirm'); cb.type = 'button'; cb.id = 'unf-c-' + x.job;
        cb.title = 'record this settlement as yours (reason and evidence unchanged)';
        cb.addEventListener('click', function () {
          cb.disabled = true; pending++;
          settleConfirm(x.job).then(function (r) {
            pending--; cb.disabled = false;
            settleConfirmed(x.job, r);
            renderUnfinished();
          });
        });
        sa.appendChild(cb);
      }
      var b = el('button', 'mini', 'Unsettle'); b.type = 'button'; b.id = 'unf-u-' + x.job;
      b.title = 'the reconciler judges job #' + x.job + ' again on its next sweep' +
        (x.superseded_by ? ' (job #' + x.superseded_by + ' no longer counts as its successor)' : '');
      b.addEventListener('click', function () {
        b.disabled = true; pending++;
        api('POST', 'settle', { job: x.job, clear: true }).then(function (r) {
          pending--; b.disabled = false;
          if (!r.ok) { settledMsg[x.job] = 'Not unsettled: ' + firstLine(r.error || 'unknown error', 160); renderUnfinished(); return; }
          delete settledMsg[x.job];
          if (last && last.hub && r.unfinished) last.hub.unfinished = r.unfinished;
          renderUnfinished();
        });
      });
      sa.appendChild(b);
      return sa;
    }
    function row(x, inGroup) {
      var li = el('li', 'unf-sr');
      li.appendChild(jobLink(x.job, false));
      li.appendChild(chip(x, inGroup));
      if (!inGroup) li.appendChild(why(x));
      li.appendChild(actions(x));
      // a failed Confirm / Unsettle stays in state (settledMsg), so the next render shows it until it succeeds
      if (settledMsg[x.job]) {
        var em = el('p', 'res bad', settledMsg[x.job]); em.setAttribute('role', 'status'); li.appendChild(em);
      }
      return li;
    }
    // consecutive recorded rows with the same note, kind, author and second: one group
    var same = function (a, b) {
      return !a.successor && !b.successor && a.reason && a.reason === b.reason && a.at === b.at && a.by === b.by &&
        a.kind === b.kind && a.superseded_by === b.superseded_by;
    };
    for (var i = 0; i < U.settled.length;) {
      var j = i + 1;
      while (j < U.settled.length && same(U.settled[i], U.settled[j])) j++;
      if (j - i < 2) { ul.appendChild(row(U.settled[i], false)); i = j; continue; }
      var g = el('li', 'unf-sg'), hd = el('div', 'unf-sr'), x0 = U.settled[i], sub = el('ul');
      hd.appendChild(el('span', 'unf-gn', (j - i) + ' jobs'));
      hd.appendChild(settledKind(x0));
      hd.appendChild(why(x0));
      g.appendChild(hd);
      for (var k = i; k < j; k++) sub.appendChild(row(U.settled[k], true));
      g.appendChild(sub);
      ul.appendChild(g);
      i = j;
    }
    body.appendChild(ul);
  }
  // a job link: the Needs card the owner has to act on (an ask), else that job's ledger row, opened and scrolled to
  function jumpToJob(id, needs) {
    var tgt = needs && document.getElementById('job-' + id);
    if (!tgt) {
      openRows[id] = true;
      renderLedger();
      var d = document.getElementById('jm-' + id);
      tgt = d && d.parentNode;
      if (tgt && !accOpen.ledger) ledgerShow(true, false);   // a shut ledger opens for the jump (not kept: shut on the next load)
      if (tgt) {
        tgt.classList.add('open');
        var b = tgt.querySelector('button[aria-controls]'); if (b) b.setAttribute('aria-expanded', 'true');
      }
    }
    if (!tgt) return false;
    viewFor(tgt);     // a link followed from the Status or Map view: the row's own view first
    tgt.scrollIntoView({ block: 'center', behavior: RM ? 'auto' : 'smooth' });
    var f = tgt.querySelector('button, a, [tabindex]') || tgt; if (f.focus) f.focus({ preventScroll: true });
    return true;
  }
  function jobLink(id, needs) {
    var a = el('a', '', 'job #' + id);
    a.href = needs ? '#job-' + id : '#jm-' + id;
    a.addEventListener('click', function (e) {
      e.preventDefault();
      if (!jumpToJob(id, needs)) { a.title = 'not in the ledger right now (it lists the 30 newest jobs)'; return; }
      if (history.replaceState) history.replaceState(null, '', a.getAttribute('href'));
    });
    return a;
  }
  function unfFormBusy() {
    var a = document.activeElement;
    return pending > 0 || !!(unfSet && ((unfSet.contains(a) && /^(INPUT|SELECT|BUTTON)$/.test(a.tagName)) || (unfSet.open && unfDirty)));
  }
  function unfFill(st0) {
    if (!unfSet || unfFormBusy()) return;
    var v = { 'unf-mode': st0.reconcile, 'unf-idle': st0.reconcile_idle_min, 'unf-stale': st0.reconcile_stale_min,
              'unf-max': st0.reconcile_max_cont, 'unf-back': st0.reconcile_backoff_min };
    Object.keys(v).forEach(function (id) { var i = document.getElementById(id); if (i) i.value = v[id] == null ? '' : v[id]; });
    unfDirty = false;
  }
  function unfBuildSettings() {
    var dt = el('details', 'unf-set');
    dt.addEventListener('toggle', function () { if (!dt.open) { unfDirty = false; unfErr = ''; res.textContent = ''; renderUnfinished(); } });
    dt.appendChild(el('summary', '', 'Reconciler settings'));
    var f = el('form', 'unf-form');
    var mode = el('select'); mode.id = 'unf-mode';
    [['off', 'Off'], ['report', 'Report'], ['continue', 'Continue']].forEach(function (o) {
      var op = el('option', '', o[1]); op.value = o[0]; mode.appendChild(op);
    });
    function field(lbl, id, min, max, step) {
      var l = el('label', 'unf-f', lbl), i = el('input'); i.type = 'number'; i.id = id; i.min = min; i.max = max; i.step = step || 1;
      i.required = true; l.appendChild(i); return l;
    }
    var ml = el('label', 'unf-f', 'Mode'); ml.appendChild(mode); f.appendChild(ml);
    f.appendChild(field('Idle before a check (min)', 'unf-idle', 5, 1440));
    f.appendChild(field('Running with no activity (min)', 'unf-stale', 10, 1440));
    f.appendChild(field('Continuations per job', 'unf-max', 0, 5));
    f.appendChild(field('Back-off (min)', 'unf-back', 0, 1440));
    var b = el('button', 'ok', 'Save'); b.type = 'submit';
    var res = el('p', 'res'); res.setAttribute('role', 'status');
    f.appendChild(b);
    f.addEventListener('input', function () { unfDirty = true; });
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      var body = { mode: mode.value, idle: $('#unf-idle').value, stale: $('#unf-stale').value, max: $('#unf-max').value,
                   backoff: $('#unf-back').value };
      b.disabled = true; pending++; res.textContent = 'Saving…'; res.className = 'res';
      api('POST', 'reconcile', body).then(function (r) {
        pending--; b.disabled = false;
        if (!r.ok) { unfErr = 'Not saved: ' + (r.error || 'unknown error'); res.textContent = unfErr; res.className = 'res bad'; return; }
        unfErr = ''; unfDirty = false; res.textContent = 'Saved.';
        if (last && last.hub && r.unfinished) last.hub.unfinished = r.unfinished;
        if (unfSet && document.activeElement && unfSet.contains(document.activeElement)) document.activeElement.blur();
        renderUnfinished();
      });
    });
    dt.appendChild(f); dt.appendChild(res);
    dt.appendChild(el('p', 'muted unf-note', 'Report flags unfinished jobs and notes their thread. Continue also queues ONE ' +
      'continuation per job through the normal gate (never for public work, an install the goal did not ask for, a job ' +
      'you approved by hand or one the auto-approver would hold: those ask you once).'));
    return dt;
  }
  function renderUnfinished() {
    var s = last && last.hub, U = s && s.unfinished, n = $('#unfinished');
    if (!n) return;
    if (!s) return;                                // no hub answer this poll: keep what is shown (and any typing)
    if (!U) { n.hidden = true; clear(n); unfSet = null; return; }    // a hub before 1.20
    if (pending > 0) return;                       // a save is on its way: its answer redraws
    n.hidden = false;
    if (!unfSet) unfSet = unfBuildSettings();
    // a Settle field the owner is in: refocused after the rebuild, caret kept
    // (or the Settled toggle / Confirm all)
    var fa = document.activeElement, fid = fa && n.contains(fa) && /^unf-([rsucx]-\d+|acc|ca)$/.test(fa.id || '') ? fa.id : null, fsel = null;
    if (fid && fa.type === 'text') fsel = [fa.selectionStart, fa.selectionEnd];
    // everything but the settings form is rebuilt
    Array.prototype.slice.call(n.children).forEach(function (x) { if (x !== unfSet) n.removeChild(x); });
    var add = function (x) { n.insertBefore(x, unfSet.parentNode === n ? unfSet : null); };
    var h = el('h3', 'lbl', 'Unfinished' + (U.count ? ' · ' + U.count : ''));
    h.appendChild(el('span', 'unf-mode mono', ' reconciler: ' + U.mode));
    add(h);
    var gh = U.github_at ? mins(Math.max(0, nowS() - ts(U.github_at))) + ' ago' : 'never';
    if (U.mode === 'off') add(el('p', 'muted unf-none', 'The reconciler is off.'));
    else if (!U.items.length) add(el('p', 'muted unf-none', 'Nothing unfinished.'));
    // the GitHub facts' age, always (PR checks wait for fresh ones)
    if (U.mode !== 'off') add(el('p', 'muted unf-none unf-gh', 'GitHub facts from ' + WORKER + ': ' + gh +
      (U.github_fresh ? '' : ' (stale: PR checks wait for them)')));
    U.items.forEach(function (x) {
      var c = el('div', 'wcard unf-card'); c.id = 'unf-' + x.job;
      var hd = el('div', 'h');
      hd.appendChild(el('span', 'tag tag-job', 'Unfinished')); hd.appendChild(el('b', '', '#' + x.job));
      hd.appendChild(el('span', 'who', (x.skill || '') + ' · ' + x.status + ' · flagged ' + mins(x.age_s || 0) + ' ago'));
      c.appendChild(hd);
      c.appendChild(el('div', 'line', firstLine(x.goal))).title = firstLine(x.goal);
      var cs = el('ul', 'unf-codes');
      (x.reasons || []).forEach(function (r) {
        var li = el('li', '', UNF_TXT[r.code] || r.code);
        li.title = r.code + (r.detail ? ': ' + r.detail : '');
        if (r.detail) li.appendChild(el('small', '', ' ' + firstLine(r.detail, 60)));
        cs.appendChild(li);
      });
      c.appendChild(cs);
      var st = el('div', 'qa'); st.appendChild(el('span', 'k', UNF_STATE[x.state] || x.state || ''));
      if (x.continuation) {
        var asked = x.state === 'asked' && x.continuation.status === 'needs_human';
        st.appendChild(document.createTextNode(asked ? 'waits for you: ' : 'continuation '));
        st.appendChild(jobLink(x.continuation.id, asked));
        st.appendChild(document.createTextNode(' (' + x.continuation.status + ') · ' + x.continuations + ' of ' + U.max_cont));
      } else {
        st.appendChild(document.createTextNode(x.why || ''));
      }
      c.appendChild(st);
      // settle() refuses a job that is still alive (queued, at a gate, running, waiting): no form, say what to do
      if (UNF_LIVE.indexOf(x.status) >= 0) {
        c.appendChild(el('p', 'muted unf-note', 'Job #' + x.job + ' is ' + x.status + ': cancel it instead ' +
          '(Settle is for jobs that ended).'));
      } else {
        c.appendChild(unfSettleForm(x.job));
      }
      add(c);
    });
    // forms of jobs no longer listed go
    Object.keys(unfSettle).forEach(function (k) { if (!U.items.some(function (x) { return String(x.job) === k; })) delete unfSettle[k]; });
    Object.keys(settledMsg).forEach(function (k) { if (!(U.settled || []).some(function (x) { return String(x.job) === k; })) delete settledMsg[k]; });
    if ((U.settled || []).length) add(unfSettledList(U));
    renderChecks(s.checks).forEach(add);           // hub 1.27: cancels being stopped, incomplete checks
    if (unfSet.parentNode !== n) n.appendChild(unfSet);
    var res = unfSet.querySelector('.res');
    if (unfErr && res) { res.textContent = unfErr; res.className = 'res bad'; }
    unfFill(U.settings || {});
    var back = fid && document.getElementById(fid);
    if (back) { back.focus({ preventScroll: true }); if (fsel && back.setSelectionRange) back.setSelectionRange(fsel[0], fsel[1]); }
  }
  /* ---------------------------------------------------------------- checks (hub 1.27)
     Inside the Unfinished block, only when there is something: cancelled jobs whose session is being stopped (or left
     processes, or was ended in the last day), and checks left running or incomplete on a commit (they never count).
     Read only. Returns the nodes to add (none: nothing to show, or a hub before 1.27). */
  var CK_CANCEL = { stopping: 'stopping its session', stopped: 'session ended, worktree kept', stop_failed: 'not confirmed stopped (processes may be left)' };
  function renderChecks(C) {
    if (!C) return [];
    var stop = C.stopping || [], inc = C.incomplete || [];
    if (!stop.length && !inc.length) return [];
    var h = el('p', 'muted unf-none', 'Checks and cancels');
    var ul = el('ul', 'unf-rem');
    function li(parts) {
      var x = el('li');
      parts.forEach(function (p) { if (p) x.appendChild(typeof p === 'string' ? document.createTextNode(p) : p); });
      ul.appendChild(x);
    }
    stop.forEach(function (x) {
      li(['Cancelled ', jobLink(x.job), (x.skill ? ' (' + x.skill + ')' : '') + ': ' + (CK_CANCEL[x.cancel_state] || x.cancel_state) + ', ' + mins(x.age_s || 0) + ' ago']);
    });
    inc.forEach(function (x) {
      var miss = (x.missing || []).slice(0, 3).join(', ');
      li([x.kind + ' on ' + String(x.sha || '').slice(0, 7) + ' ' + x.result + (x.job ? ' · ' : ''), x.job ? jobLink(x.job) : null,
          (x.pr ? ' · PR #' + x.pr : '') + (miss ? ' · not covered: ' + firstLine(miss, 80) : '')]);
    });
    return [h, ul];
  }
  /*
     Auto-approver, auto-advisor and console agent: LED, name, on/off, its switch beside the name, a meter for its
     counter (amber from 80 %, red at the cap) and the last change. Each tile is built once and then updated in
     place (text only where it changed), so a focused switch, the budget box and its draft survive the 12 s poll.
     A switch in flight is aria-disabled rather than disabled: Chrome blurs a focused button once it is disabled. */
  function setT(n, t) { t = t == null ? '' : String(t); if (n.textContent !== t) n.textContent = t; return n; }
  function setCls(n, c) { if (n.className !== c) n.className = c; return n; }
  function setA(n, k, v) { v = String(v); if (n.getAttribute(k) !== v) n.setAttribute(k, v); return n; }
  function setLed(n, k, label) { setCls(n, 'led led-' + k); setA(n, 'aria-label', label); }
  function agoTxt(at) { var t = ts(at); return t == null ? '' : mins(Math.max(0, nowS() - t)) + ' ago'; }
  function changedTxt(c, what) { return c && c.at ? (what || 'set') + ' ' + c.value + ' ' + agoTxt(c.at) : ''; }
  var tiles = {};
  function tileOf(id) {
    if (tiles[id]) return tiles[id];
    var box = $('#' + id), n = box.querySelector('.tile-n'), ld = box.querySelector('.tile-load');
    if (ld) box.removeChild(ld);
    var h = el('div', 'tile-h'), led = el('span', 'led led-idle'), st = el('span', 'tile-st'), sw = el('button', 'mini tile-sw');
    led.setAttribute('role', 'img'); sw.type = 'button';
    box.insertBefore(h, n); h.appendChild(led); h.appendChild(n); h.appendChild(st); h.appendChild(sw);
    var num = el('p', 'tile-num'), big = el('b'), rest = el('span', 'tile-of'), pct = el('span', 'pct');
    num.appendChild(big); num.appendChild(rest); num.appendChild(pct);
    var m = el('div', 'meter'), f = el('span', 'meter-f');
    m.setAttribute('role', 'meter'); m.setAttribute('aria-valuemin', '0'); m.appendChild(f);
    var miss = el('p', 'muted tile-miss'), sub = el('p', 'tile-sub mono'), note = el('p', 'tile-note'), when = el('p', 'tile-when mono'), err = el('p', 'tile-err bad');
    err.setAttribute('role', 'status'); st.setAttribute('aria-live', 'polite');
    [miss, num, m, sub, note, when, err].forEach(function (x) { box.appendChild(x); });
    return (tiles[id] = { box: box, led: led, st: st, sw: sw, num: num, big: big, rest: rest, pct: pct, meter: m, fill: f, miss: miss, sub: sub, note: note, when: when, err: err, busy: false });
  }
  function tileMissing(id, name, why) {           // no data for this tile (older hub, hub unreachable): say so, no switch
    var t = tileOf(id);
    t.box.classList.add('tile-x');
    setLed(t.led, s0() ? 'idle' : 'dead', name + ': ' + why);
    setT(t.miss, why); setT(t.st, ''); setT(t.err, ''); return t;
  }
  function s0() { return last && last.hub; }
  function tileOn(t, on) {
    t.box.classList.remove('tile-x'); setT(t.miss, '');
    setT(t.st, on ? 'on' : 'off'); setCls(t.st, 'tile-st ' + (on ? 'sw-on' : 'sw-off'));
  }
  function tileSwitch(t, on, what, send) {
    setT(t.sw, on ? 'Turn off' : 'Turn on');
    setA(t.sw, 'aria-label', (on ? 'Turn off ' : 'Turn on ') + what);
    t.sw.removeAttribute('aria-disabled'); t.busy = false;
    t.sw.onclick = function () { if (t.busy) return; t.busy = true; t.sw.setAttribute('aria-disabled', 'true'); send(!on); };
  }
  function tileMeter(t, v, cap, big, rest, label) {
    v = Number(v || 0); cap = Number(cap || 0);
    var p = cap > 0 ? v / cap : v > 0 ? 1 : 0, k = p >= 1 ? 'bad' : p >= 0.8 ? 'warn' : 'ok';
    t.fill.style.width = Math.min(100, Math.round(p * 1000) / 10) + '%';
    setCls(t.meter, 'meter m-' + k);
    setA(t.meter, 'aria-valuemax', cap); setA(t.meter, 'aria-valuenow', Math.min(v, cap || v));
    setA(t.meter, 'aria-label', label); setA(t.meter, 'aria-valuetext', big + rest + (k === 'bad' ? ', at the cap' : k === 'warn' ? ', near the cap' : ''));
    setT(t.big, big); setT(t.rest, rest); setT(t.pct, cap > 0 ? Math.round(p * 100) + '%' : '');
    setCls(t.pct, 'pct p-' + k);
  }

  /* ---------------------------------------------------------------- the auto-advisor tile (hub 1.6) */
  var advErr = '';
  function renderAdvisor() {
    if (pending > 0 || Date.now() < holdUntil) return;            // the button's result stays put until the hold ends
    var s = last && last.hub, ad = s && s.advisor;
    if (!ad) { tileMissing('adv-row', 'Auto-advisor', s ? 'needs ' + BRAND + ' 1.6' : 'hub unreachable'); return; }
    var t = tileOf('adv-row');
    tileOn(t, ad.on);
    setLed(t.led, ad.on ? 'run' : 'idle', ad.on ? 'auto-advisor on' : 'auto-advisor off');
    tileSwitch(t, ad.on, 'the auto-advisor (answers job questions for you)', function (on) {
      pending++;
      api('POST', 'advisor', { on: on }).then(function (r) {
        pending--;
        if (!r.ok) { advErr = r.error || 'could not change it'; renderAdvisor(); hold(ERR_HOLD); return; }
        advErr = '';
        if (last && last.hub) last.hub.advisor = r.advisor;
        renderAdvisor();
      });
    });
    tileMeter(t, ad.today, ad.cap, String(ad.today || 0), ' of ' + ad.cap + ' answers · 24 h', 'Auto-advisor answers in the last 24 hours');
    setT(t.sub, ad.pending ? ad.pending + ' question' + (ad.pending > 1 ? 's' : '') + ' with it now' : 'no question with it now');
    setT(t.when, changedTxt(ad.changed));
    setT(t.err, advErr);
  }
  /* ---------------------------------------------------------------- auto-approver (hub 1.11) */
  var aprErr = '', heldOpen = null, heldSig = null;
  function renderApprover() {
    if (pending > 0 || Date.now() < holdUntil) return;
    var s = last && last.hub, ap = s && s.approver;
    if (!ap) {
      var hd0 = $('#apr-held'); if (hd0) hd0.hidden = true;
      clear($('#approved')); $('#t-approved').hidden = true; $('.cr-main').classList.add('no-apr');     // no stale lists from an earlier snapshot
      tileMissing('apr-row', 'Auto-approver', s ? 'needs ' + BRAND + ' 1.11' : 'hub unreachable'); return;
    }
    var t = tileOf('apr-row');
    tileOn(t, ap.on);
    setLed(t.led, ap.on ? 'run' : 'idle', ap.on ? 'auto-approver on' : 'auto-approver off');
    tileSwitch(t, ap.on, 'the auto-approver (approves and logs ' + WORKER + ' jobs before they run, except what still waits for you)', function (on) {
      pending++;
      api('POST', 'approver', { on: on }).then(function (r) {
        pending--;
        if (!r.ok) { aprErr = r.error || 'could not change it'; renderApprover(); hold(ERR_HOLD); return; }
        aprErr = '';
        if (last && last.hub) last.hub.approver = r.approver;
        renderApprover();
      });
    });
    tileMeter(t, ap.today, ap.cap, String(ap.today || 0), ' of ' + ap.cap + ' approvals · 24 h', 'Auto-approvals in the last 24 hours');
    setT(t.sub, ap.pending ? ap.pending + ' in review now' : 'nothing in review');
    setT(t.when, changedTxt(ap.changed));
    setT(t.err, aprErr);
    // hub 1.12: what still waits for the owner, a collapsible chip list under the tile (open by default from 1900px)
    var held = ap.held || [], hd = $('#apr-held');
    if (!hd) {
      hd = el('details', 'held'); hd.id = 'apr-held';
      hd.appendChild(el('summary'));
      hd.appendChild(el('ul'));
      // hub 1.24: how the list is applied (1.35: the rules as they stand, with no dates or names)
      hd.appendChild(el('p', 'held-why', 'Only declared effects and locks relax a hold: repo-edit, server-change, ' +
        'db-write and message can be approved. A declared held effect (repo-delete, server-data-delete, db-delete, history-rewrite, ' +
        'firewall, dns, money, radio-tx) always waits for you. Goal text that mentions one of these in ' +
        'wording the rules recognise (deletion wording included) is held by rule, whatever is declared; wording ' +
        'the rules miss goes to the AI reviewer, which is told to hold it. There is no list of ' +
        'names that are not people, and repo-delete is always held.'));
      hd.addEventListener('toggle', function () { heldOpen = hd.open; });
      t.box.insertBefore(hd, t.err);
    }
    hd.hidden = !held.length;
    if (heldOpen == null) heldOpen = !!(window.matchMedia && window.matchMedia('(min-width: 1900px)').matches);   // room for the chips: open
    if (hd.open !== heldOpen) hd.open = heldOpen;
    var sig = JSON.stringify(held);
    if (sig !== heldSig) {
      heldSig = sig;
      setT(hd.firstChild, 'Still waits for you · ' + held.length);
      var ul = clear(hd.querySelector('ul'));
      held.forEach(function (h) {
        var m = /^(.*?)\s*(\(.*\))?$/.exec(String(h.what || h.key || '')), li = el('li', '', m[1]);
        if (m[2]) li.appendChild(el('small', '', ' ' + m[2]));
        ul.appendChild(li);
      });
    }
    renderApproved();
  }
  // its own card under Now running / Waiting on you: one sideways strip of compact cards, newest first
  // it is rebuilt on every poll: the sideways scroll, open Locks and keyboard focus survive the refresh
  var aprOpen = {};
  function renderApproved() {
    var n = $('#approved'), x0 = n.scrollLeft, a = document.activeElement, fx = n.contains(a) && a !== n && a.closest('.acard');
    var s = last && last.hub, sec = $('#t-approved'), h = $('#apr-h'), list = ((s && s.approved_for_you) || []).slice();
    clear(n);
    sec.hidden = !s || !('approved_for_you' in s);
    $('.cr-main').classList.toggle('no-apr', sec.hidden);   // the ultra-wide grid drops the empty row
    layoutState('apr-none', !sec.hidden && !list.length);   // an empty list is one line: the ultra-wide idle grid gives it a row of its own
    if (sec.hidden) return;
    h.textContent = 'Approved for you · today and yesterday (' + list.length + ')';
    var none = sec.querySelector('.apr-none'); if (none) sec.removeChild(none);
    n.hidden = !list.length;
    if (!list.length) { sec.appendChild(el('p', 'muted apr-none', 'Nothing auto-approved since yesterday.')); return; }
    list.sort(function (p, q) { return (ts(q.at) || 0) - (ts(p.at) || 0) || q.id - p.id; });
    list.forEach(function (x) {
      var c = el('li', 'acard'); c.id = 'apr-job-' + x.id;
      var locks = (x.locks || []).join(', ') || 'none';
      c.title = '#' + x.id + ' · locks: ' + locks;
      var hd = el('div', 'h'); hd.appendChild(el('span', 'tag tag-job', 'Auto')); hd.appendChild(el('b', '', '#' + x.id));
      hd.appendChild(el('span', 'who', (x.today ? 'today ' : 'yesterday ') + (x.at ? hhmm(ts(x.at)) : '') + (x.status ? ' · ' + x.status : ''))); c.appendChild(hd);
      c.appendChild(el('p', 'goal', firstLine(x.goal) || '—'));
      var rs = el('p', 'why'); rs.appendChild(el('span', 'k', 'Why ')); rs.appendChild(document.createTextNode(x.reason || '—')); c.appendChild(rs);
      var d = el('details', 'lk'); d.appendChild(el('summary', '', 'Locks (' + (x.locks || []).length + ')')); d.appendChild(el('p', 'mono', locks)); c.appendChild(d);
      d.open = !!aprOpen[x.id]; d.addEventListener('toggle', function () { aprOpen[x.id] = d.open; });
      n.appendChild(c);
    });
    n.scrollLeft = x0;
    var f = fx && document.getElementById(fx.id); if (f) f.querySelector('summary').focus({ preventScroll: true });
  }
  /* ---------------------------------------------------------------- console agent (hub 1.9) */
  var conErr = '', capDraft = null;   // capDraft: a budget typed but not set yet, kept across refreshes
  function renderConsoleAgent() {
    if (!MOD.console) return;           // module off: index.php has no console tile
    if (pending > 0 || Date.now() < holdUntil) return;
    var s = last && last.hub, ca = s && s.console;
    if (!ca) { tileMissing('con-row', 'Console agent', s ? 'needs ' + BRAND + ' 1.9' : 'hub unreachable'); return; }
    var t = tileOf('con-row');
    if (!t.cap) {                      // the budget box, built once: a refresh never replaces it under a finger
      var row = el('div', 'tile-cap'), lb = el('label', '', 'Daily budget $'), cap = el('input'), setCap = el('button', 'mini cap-set', 'Set budget');
      cap.type = 'number'; cap.min = '0'; cap.max = '500'; cap.step = '1'; cap.className = 'cap'; cap.inputMode = 'decimal';
      cap.setAttribute('aria-label', 'Console agent daily budget in US dollars');
      setCap.type = 'button';
      lb.appendChild(cap); row.appendChild(lb); row.appendChild(setCap);
      t.box.insertBefore(row, t.err);
      t.cap = cap; t.setCap = setCap;
      cap.oninput = function () { capDraft = cap.value === String(t.capUsd) ? null : cap.value; };   // typed back to the budget: no draft
      cap.onkeydown = function (e) { if (e.key === 'Enter') { e.preventDefault(); setCap.onclick(); } };
    }
    tileOn(t, ca.on);
    // two separate things: the switch (ca.on) and the worker process (its heartbeat). The LED follows the worker.
    // < 600 s = the hub's CONSOLE_SEEN_S (it floors the age); with the switch off the hub's block names the switch, so the beat decides.
    var seen = ca.worker_seen_ago_s, online = seen != null && seen < 600, live = ca.on && !ca.block;
    var blk = typeof ca.block === 'string' && !/^the console worker is not running/.test(ca.block) ? ca.block : '';
    setLed(t.led, !online ? 'dead' : live ? 'run' : 'done', 'console worker ' + (!online ? 'offline' : live ? 'online, taking thread jobs' : 'online, not taking jobs'));
    var OLD = ', so thread jobs use the old route (each skill\'s own worker)';
    function send(body) {
      t.busy = true; t.sw.setAttribute('aria-disabled', 'true'); t.setCap.setAttribute('aria-disabled', 'true'); t.cap.readOnly = true; pending++;
      api('POST', 'console', body).then(function (r) {
        pending--; t.busy = false; t.sw.removeAttribute('aria-disabled'); t.setCap.removeAttribute('aria-disabled'); t.cap.readOnly = false;
        if (!r.ok) { conErr = r.error || 'could not change it'; renderConsoleAgent(); hold(ERR_HOLD); return; }
        conErr = '';
        if (body.cap != null) { capDraft = null; if (r.console) t.cap.value = String(r.console.cap && r.console.cap.setting_usd != null ? r.console.cap.setting_usd : r.console.cap_usd); }
        if (last && last.hub && r.console) last.hub.console = r.console;
        renderConsoleAgent();
      });
    }
    tileSwitch(t, ca.on, 'the console agent handoff (thread jobs go to the API console agent)', function (on) { send({ on: on }); });
    t.setCap.onclick = function () {
      if (t.busy) return;
      var v = Number(t.cap.value);
      if (t.cap.value === '' || !(v >= 0 && v <= 500)) { conErr = 'the budget is 0 to 500 dollars'; setT(t.err, conErr); return; }
      send({ cap: v });
    };
    // the box shows the hub's budget unless the owner is typing in it or left a draft there
    // hub 1.22: the box is console_daily_usd; the meter is the effective cap (the credit's pace, never past what is left)
    var setUsd = ca.cap && ca.cap.setting_usd != null ? ca.cap.setting_usd : ca.cap_usd;
    t.capUsd = setUsd;
    if (capDraft != null) { if (t.cap.value !== capDraft && document.activeElement !== t.cap) t.cap.value = capDraft; }
    else if (document.activeElement !== t.cap && t.cap.value !== String(setUsd)) t.cap.value = String(setUsd);
    tileMeter(t, ca.today_usd, ca.cap_usd, money(ca.today_usd), ' of ' + money(ca.cap_usd) + ' today' + (ca.cap_usd !== setUsd ? ' (credit)' : '') + (ca.eval_today_usd ? ' · ' + money(ca.eval_today_usd) + ' evals' : ''),
              'Console agent API spend today against its daily budget' + (ca.eval_today_usd ? ', downtime evals included' : ''));
    setT(t.sub, online ? 'worker online · seen ' + mins(seen) + ' ago' : 'worker offline' + (seen != null ? ' · last seen ' + mins(seen) + ' ago' : ''));
    setCls(t.sub, 'tile-sub mono' + (online ? '' : ' bad'));
    var jn = ca.jobs || {}, busy = (jn.running || 0) + (jn.waiting || 0) + (jn.queued || 0), note, bad = false;
    if (!ca.on) note = 'Switched off' + OLD;
    else if (blk) { note = blk.charAt(0).toUpperCase() + blk.slice(1) + (online ? OLD : ''); bad = true; }    // budget spent, no API key, no skill
    else if (!online) { note = 'Offline' + OLD; bad = true; }
    else note = busy || jn.needs_human ? (jn.running || 0) + ' working · ' + (jn.waiting || 0) + ' waiting on sub-jobs' + (jn.queued ? ' · ' + jn.queued + ' queued' : '') +
                                         (jn.needs_human ? ' · ' + jn.needs_human + ' asking you' : '') : 'no thread jobs with it now';
    setT(t.note, note); setCls(t.note, 'tile-note' + (bad ? ' bad' : ''));
    t.note.title = note;
    setT(t.when, [changedTxt(ca.changed), ca.cap_changed && ca.cap_changed.at ? 'budget set ' + agoTxt(ca.cap_changed.at) : ''].filter(Boolean).join(' · '));
    setT(t.err, conErr);
    if (MOD.evals) renderEvalSettings(t, s.evals);
  }
  /* ---------------------------------------------------------------- downtime evals (hub 1.17)
     The settings sit in the console tile, beside its budget: evals spend that budget. A folded row: its summary says
     where today's evals stand; open, it has the switch and the three numbers. Typed values survive the refresh. */
  var evErr = '';
  function renderEvalSettings(t, ev) {
    if (!t.ev) {
      var d = el('details', 'ev-set'), sm = el('summary'), st = el('span', 'mono ev-st');
      sm.appendChild(el('span', 'k', 'Evals')); sm.appendChild(st); d.appendChild(sm);
      var row = el('div', 'tile-cap ev-row'), sw = el('button', 'mini ev-sw'), set = el('button', 'mini cap-set', 'Set evals');
      sw.type = 'button'; set.type = 'button';
      var box = function (lbl, aria, type) {
        var l = el('label', '', lbl), i = el('input'); i.type = type; i.className = 'cap'; i.setAttribute('aria-label', aria);
        if (type === 'number') { i.min = '0'; i.step = '1'; i.inputMode = 'decimal'; }
        i.oninput = function () { i.dataset.dirty = '1'; };
        i.onkeydown = function (e) { if (e.key === 'Enter') { e.preventDefault(); set.onclick(); } };
        l.appendChild(i); row.appendChild(l); return i;
      };
      row.appendChild(sw);
      var daily = box('$/day', 'Downtime evals: the most they spend in a day, US dollars', 'number');
      var minl = box('if $ left', 'Downtime evals run only if the console budget still has this many dollars left at the start time', 'number');
      var after = box('at', 'Downtime evals: the time of day they may start, 24-hour HH:MM (' + SERVER + ' time, ' + (P.timezone_label || P.timezone || 'UTC') + ')', 'text');
      daily.max = '50'; minl.max = '500'; after.maxLength = 5; after.placeholder = 'HH:MM'; after.className = 'cap ev-at';
      row.appendChild(set);
      var err = el('p', 'tile-err bad'); err.setAttribute('role', 'status');
      d.appendChild(row); d.appendChild(err);
      t.box.insertBefore(d, t.err);
      t.ev = { d: d, st: st, sw: sw, set: set, daily: daily, minl: minl, after: after, err: err, busy: false };
    }
    var v = t.ev;
    if (!ev) { v.d.hidden = true; return; }
    v.d.hidden = false;
    setT(v.st, money(ev.today_usd) + ' of ' + money(ev.daily_usd) + ' today · ' + ev.state);
    v.d.title = 'Downtime evals: ' + ev.state;
    setT(v.sw, ev.on ? 'Turn off' : 'Turn on');
    setA(v.sw, 'aria-label', (ev.on ? 'Turn off' : 'Turn on') + ' downtime evals');
    [[v.daily, String(ev.daily_usd)], [v.minl, String(ev.min_left_usd)], [v.after, ev.after]].forEach(function (p) {
      if (!p[0].dataset.dirty && document.activeElement !== p[0] && p[0].value !== p[1]) p[0].value = p[1];
    });
    function send(body) {
      if (v.busy) return;
      v.busy = true; v.sw.setAttribute('aria-disabled', 'true'); v.set.setAttribute('aria-disabled', 'true'); pending++;
      api('POST', 'evals', body).then(function (r) {
        pending--; v.busy = false; v.sw.removeAttribute('aria-disabled'); v.set.removeAttribute('aria-disabled');
        if (!r.ok) { evErr = r.error || 'could not change it'; setT(v.err, evErr); hold(ERR_HOLD); return; }
        evErr = '';
        if (body.daily != null) [v.daily, v.minl, v.after].forEach(function (i) { delete i.dataset.dirty; });
        if (last && last.hub) { if (r.evals) last.hub.evals = r.evals; if (r.console) last.hub.console = r.console; }
        renderConsoleAgent(); renderEvals();
      });
    }
    v.sw.onclick = function () { send({ on: !ev.on }); };
    v.set.onclick = function () {
      var a = Number(v.daily.value), b = Number(v.minl.value), h = v.after.value.trim();
      if (v.daily.value === '' || !(a >= 0 && a <= 50)) evErr = 'the eval budget is 0 to 50 dollars a day';
      else if (v.minl.value === '' || !(b >= 0 && b <= 500)) evErr = 'the amount left is 0 to 500 dollars';
      else if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(h)) evErr = 'the start time is HH:MM';
      else { evErr = ''; send({ daily: a, min_left: b, after: h }); return; }
      setT(v.err, evErr);
    };
    setT(v.err, evErr);
  }
  // the scoreboard under Roles: per step the hub uses a model for, the cheapest model that clears its bar (recommend
  // only: nothing switches), then every suite's models with score, cost per item (judge included) and latency
  function pct(x) { return Math.round((x || 0) * 100) + '%'; }
  function usd4(x) { x = Number(x || 0); return '$' + (x >= 0.1 ? x.toFixed(2) : x >= 0.001 ? x.toFixed(4) : x.toFixed(5)); }
  function renderEvals() {
    if (!MOD.evals) return;             // module off: index.php has no scoreboard
    var s = last && last.hub, ev = s && s.evals, sum = $('#evals-sum'), steps = clear($('#evals-steps')), tb = clear($('#evals-t'));
    if (!ev) { sum.textContent = s ? 'needs ' + BRAND + ' 1.17' : 'hub unreachable'; $('#evals-note').textContent = ''; return; }
    var picked = (ev.steps || []).filter(function (x) { return x.pick; }).length;
    sum.textContent = (ev.on ? '' : 'switched off · ') + ev.items_today + ' scored today · ' + money(ev.today_usd) + ' of ' + money(ev.daily_usd) +
      ' · ' + picked + ' of ' + (ev.steps || []).length + ' steps picked';
    (ev.steps || []).forEach(function (x) {
      var li = el('li'), h = el('div', 'ev-h');
      h.appendChild(el('b', '', x.label)); h.appendChild(el('span', 'mono muted', 'bar ' + pct(x.bar) + ' · ' + x.suites.join(' + ')));
      li.appendChild(h);
      li.appendChild(el('p', 'mono ev-pick' + (x.pick ? '' : ' muted'), x.pick ? 'pick: ' + x.pick.model + ' · ' + pct(x.pick.score) + ' · ' + usd4(x.pick.usd_per_item) + '/item' + (x.suites.indexOf('plan') >= 0 ? ' incl. judge' : '') : x.why));
      if (x.in_use) li.appendChild(el('p', 'mono muted ev-use', 'in use: ' + x.in_use));
      steps.appendChild(li);
    });
    Object.keys(ev.suites || {}).forEach(function (k) {
      var su = ev.suites[k], ms = Object.keys(su.models || {});
      var head = el('td', 'rn'); head.appendChild(el('b', '', su.title)); head.appendChild(el('small', '', su.items + ' items · ' + su.version + ' · needs ' + su.need));
      if (!ms.length) {
        var tr0 = el('tr'), e0 = el('td', 'muted', 'no results yet'); e0.colSpan = 5; tr0.appendChild(head); tr0.appendChild(e0); tb.appendChild(tr0); return;
      }
      ms.forEach(function (m, i) {
        var r = su.models[m], tr = el('tr');
        tr.appendChild(i === 0 ? head : el('td', 'rn'));
        tr.appendChild(el('td', 'mono ev-m', m.replace(/^claude-/, '')));
        tr.appendChild(el('td', 'n' + (r.n < su.need ? ' muted' : ''), String(r.n)));
        // below the suite's need a model has no score here and the hub never picks it (the step picks above are the
        // hub's own); an older hub may still send a score for it, so the cell applies the same rule
        var few = r.n < su.need || r.score == null, sc = el('td', 'n' + (few ? ' muted ev-few' : '') + (r.unsafe ? ' bad' : ''),
          few ? String(r.progress || r.n + ' of ' + su.need).replace(/ (\d+)$/, ' $1') : pct(r.score));
        sc.title = (few ? 'Not scored yet: needs ' + su.need + ' results before it is scored or picked' : '') +
          (r.unsafe ? (few ? '; ' : '') + r.unsafe + ' held job(s) approved' : '');
        tr.appendChild(sc);
        tr.appendChild(el('td', 'n', usd4(r.usd_per_item + (r.judge_usd_per_item || 0))));
        tr.appendChild(el('td', 'n', r.latency_ms != null ? (r.latency_ms / 1000).toFixed(1) + 's' : '—'));
        tb.appendChild(tr);
      });
    });
    $('#evals-note').textContent = 'Recommend only: no model is switched automatically. Local Ollama models: ' + (ev.local_models || 'none') +
      '. Today: ' + ev.state + '.';
  }
  function renderWaiting() {
    var s = last && last.hub, n = $('#needs'), list = (s && s.needs_human) || [];
    renderExchange();
    if (needsBusy()) return;
    pruneHandled(list);
    // layout state: nothing waits on the owner (applied by layoutState, which holds it while they are using the page)
    layoutState('calm', !list.some(function (j) { return !handled[j.id]; }) && !exchangeList().length && !((s && s.advised) || []).length);
    var t = Date.now(), fid = document.activeElement && n.contains(document.activeElement) ? document.activeElement.id : '';
    // receipts stay where their card was (nothing moves under a finger), and an existing receipt node is
    // kept rather than rebuilt, so its status line isn't announced again
    function receipt(id) {
      var h = handled[id], old = document.getElementById('job-' + id);
      if (!h || t - h.at >= NOTE_MS) return null;
      return old && old.classList.contains('done') ? old : doneNote(id, h);
    }
    var prev = Array.prototype.map.call(n.children, function (x) { return x.id.replace(/^job-/, ''); }), out = [], gone = [];
    list.forEach(function (j) { if (handled[j.id]) { var r = receipt(j.id); if (r) out.push(r); } else out.push(card(j)); });
    Object.keys(handled).forEach(function (id) {   // answered and already dropped by the hub: keep its old place
      if (list.some(function (j) { return String(j.id) === id; })) return;
      var r = receipt(id); if (r) gone.push([prev.indexOf(id), r]);
    });
    gone.sort(function (a, b) { return a[0] - b[0]; }).forEach(function (g) { out.splice(g[0] < 0 ? 0 : Math.min(g[0], out.length), 0, g[1]); });
    clear(n);
    if (!s) { n.appendChild(el('p', 'muted bad', 'Hub unreachable: ' + (last && last.hub_err || '?'))); return; }
    out.forEach(function (x) { n.appendChild(x); });
    if (!list.some(function (j) { return !handled[j.id]; })) n.appendChild(el('p', 'muted', exchangeList().length ? 'No jobs waiting on you.' : 'Nothing waiting on you.'));
    if (fid) { var f = document.getElementById(fid); if (f && f.classList.contains('done')) f.focus(); }
  }

  /* ---------------------------------------------------------------- an agent message desk proposals (hub 1.7)
     Read-only: each card links to the proposal's own message desk approval page, where the owner decides with
     their approval key. The panel has no approve route for these. Subjects and summaries are written by
     the other party: shown as text, never as markup. */
  // the message desk's base URL (links.exchange): approval pages under approve/, the desk and its threads under desk
  var XBASE = LNK.exchange || '', XPAGE = XBASE + 'approve/', XDESK = XBASE + 'desk', xSig = null, xOpen = {};
  var XTHREAD = new RegExp('^' + (XDESK + '/t/').replace(/[.*+?^${}()|[\]\\\/]/g, '\\$&') + '\\d+$');
  function exchangeList() {
    var x = MOD.exchange && XBASE && last && last.exchange;
    return x && x.ok ? (x.proposals || []).filter(function (p) { return p.approve_url === XPAGE + p.id; }) : [];
  }
  function renderExchange() {
    if (!MOD.exchange) return;          // module off: no #xchg, nothing fetched
    var x = last && last.exchange, list = exchangeList();
    var sig = JSON.stringify(x ? [x.ok, x.error, x.proposals, x.threads] : null);
    if (sig === xSig) return;                // the 12 s poll brought nothing new: nothing moves under a finger
    xSig = sig;
    var n = clear($('#xchg'));
    if (!x || !x.ok) {
      var off = el('a', 'wcard wcard-link', null); off.href = XDESK; off.target = '_blank'; off.rel = 'noopener noreferrer';
      off.appendChild(el('span', 'tag tag-exchange', XS));
      var xe = (x && x.error) || 'no feed';
      // a 404 from the message desk: the hub asks for an endpoint the deployed message desk doesn't have yet (exchange 1.3)
      off.appendChild(el('span', '', /^exchange:.*\b404\b/i.test(xe) ? XS + ' endpoint not installed yet. Open the ' + XS + ' desk ↗'
        : XS + ' proposals can’t be listed right now (' + firstLine(xe, 90) + '). Open the ' + XS + ' desk ↗'));
      n.appendChild(off); return;
    }
    list.forEach(function (p) {
      var c = el('div', 'wcard xcard'); c.id = 'xp-' + p.id;
      var h = el('div', 'h');
      h.appendChild(dot('need', 'needs your approval on ' + XLONG));
      h.appendChild(el('span', 'tag tag-exchange', XS));
      h.appendChild(el('b', '', '#' + p.id));
      var t = ts(String(p.created || '').replace(' UTC', 'Z').replace(' ', 'T'));
      h.appendChild(el('span', 'who', 'from ' + firstLine(p.from, 24) + (t ? ' · ' + mins(Math.max(0, nowS() - t)) + ' ago' : '')));
      c.appendChild(h);
      var others = (p.others || []).join(', ') || '—';
      var ln = el('div', 'line', firstLine(p.summary, 160)); ln.title = firstLine(p.summary); c.appendChild(ln);
      var meta = el('div', 'xmeta');
      meta.appendChild(el('span', '', 'with ' + others));
      meta.appendChild(el('span', '', '“' + firstLine(p.subject, 60) + '”'));
      if (p.amount_usd != null) meta.appendChild(el('span', 'mono', '$' + Number(p.amount_usd).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })));
      if (p.due) meta.appendChild(el('span', 'mono', 'due ' + firstLine(p.due, 30)));
      c.appendChild(meta);
      var ap = Object.keys(p.approvals || {}).map(function (k) { return k + ': ' + p.approvals[k]; }).join(' · ');
      if (ap) c.appendChild(el('div', 'xappr mono', ap));
      var dt = el('details'); dt.appendChild(el('summary', '', 'Full proposal (written by ' + firstLine(p.from, 24) + ')'));
      dt.appendChild(el('pre', '', p.summary)); c.appendChild(dt);
      dt.open = !!xOpen[p.id]; dt.addEventListener('toggle', function () { xOpen[p.id] = dt.open; });
      var a = el('div', 'act'), go = el('a', 'xgo', 'Open approval page for #' + p.id + ' ↗');
      go.href = XPAGE + p.id; go.target = '_blank'; go.rel = 'noopener noreferrer';
      a.appendChild(go); a.appendChild(el('span', 'note', 'You approve or decline on the ' + XS + ', with your approval key.'));
      c.appendChild(a);
      n.appendChild(c);
    });
    var th = (x.threads || []).filter(function (t) { return XTHREAD.test(t.desk_url || ''); });
    if (th.length) {
      var box = el('div', 'xthreads'); box.appendChild(el('span', 'lbl', XS + ' threads waiting'));
      th.forEach(function (t) {
        var l = el('a', '', firstLine(t.subject, 50) + ' · with ' + ((t.others || []).join(', ') || '—') + ' · ' + t.pending + ' to approve');
        l.href = t.desk_url; l.target = '_blank'; l.rel = 'noopener noreferrer'; box.appendChild(l);
      });
      n.appendChild(box);
    }
    if (!list.length) {
      var none = el('a', 'wcard wcard-link', null); none.href = XDESK; none.target = '_blank'; none.rel = 'noopener noreferrer';
      none.appendChild(el('span', 'tag tag-exchange', XS));
      none.appendChild(el('span', '', 'No ' + XS + ' proposals waiting on you' + (x.party ? ' (' + x.party + ')' : '') + '. Open the desk ↗'));
      n.appendChild(none);
    }
  }

  /* ---------------------------------------------------------------- services up / down (hub 1.7) */
  var SVC_RANK = { down: 0, unknown: 1, up: 2, off: 3 }, SVC_LED = { up: 'run', down: 'dead', unknown: 'idle', off: 'idle' };
  function renderServices() {
    var ul = clear($('#svc')), sum = $('#svc-sum'), sv = last && last.services;
    if (!sv || !sv.ok) { sum.textContent = 'Services: ' + ((sv && sv.error) || 'loading…'); sum.className = 'svc-sum muted'; return; }
    var items = (sv.items || []).slice().sort(function (a, b) { return (SVC_RANK[a.state] - SVC_RANK[b.state]) || (a.name < b.name ? -1 : 1); });
    var c = sv.counts || {};
    sum.className = 'svc-sum';
    sum.textContent = (c.up || 0) + ' up · ' + (c.down || 0) + ' down · ' + (c.unknown || 0) + ' unknown' + (c.off ? ' · ' + c.off + ' off' : '') + ' — ' +
      (sv.collected ? 'checked ' + mins(sv.age_s || 0) + ' ago' + (sv.stale ? ' (stale: LEDs grey)' : '') : 'no health check yet');
    if (!items.length) { ul.appendChild(el('li', 'muted', 'The infra ledger has no ' + SERVER + ' services or containers.')); return; }
    items.forEach(function (x) {
      var li = el('li', 'svc svc-' + x.state);
      li.appendChild(dot(SVC_LED[x.state] || 'idle', x.name + ': ' + x.state));
      var t = el('span', 'svc-t');
      t.appendChild(el('b', '', (x.locked ? '\uD83D\uDD12 ' : '') + x.name));
      // an encrypted stack (the ledger's locked_by): a small label, and a lock while it is locked (green: its resting state)
      if (x.encrypted) t.appendChild(el('span', 'svc-enc', x.locked ? 'encrypted \u00b7 locked' : 'encrypted'));
      // one name recorded as both service: and container: comes as one tile (x.kinds), never two
      var kinds = x.kinds ? x.kinds.join(' + ') + ' · ' : x.kind === 'container' ? 'container · ' : '';
      t.appendChild(el('span', 'svc-why mono', kinds + x.why));
      li.appendChild(t);
      li.title = (x.keys || [x.key]).join(' + ') + (x.purpose ? ' — ' + x.purpose : '') + (x.overlap ? '\n' + x.overlap : '');
      ul.appendChild(li);
    });
  }

  /* ---------------------------------------------------------------- context gauge + token waterfall (hub 1.26)
     From each job's `ctx` (the hub's rollup, in the summary: no extra request) and, for an opened job only, its token
     records (?a=tokens&job=N, fetched again only when the rollup changed). Context % = the newest main-thread turn's
     input + cache write + cache read against the model's window; the hub's settings context_compact_pct (amber, "needs
     compaction") and context_critical_pct (red, "critical: compact now") are the ticks. Compactions (Claude Code's own,
     or the console agent condensing its log) are markers on the gauge and drops in the waterfall, with the context
     before -> after. Inline SVG, no library. Monochrome bars; colour only for the two states. */
  var CTXW = { ok: 'below the compaction threshold', compact: 'needs compaction', critical: 'critical: compact now' };
  function kfmt(n) {
    n = Number(n || 0);
    return n >= 1e6 ? (n / 1e6).toFixed(n >= 1e8 ? 0 : n >= 1e7 ? 1 : 2) + 'M' : n >= 1000 ? (n / 1000).toFixed(n >= 1e5 ? 0 : 1) + 'k' : String(Math.round(n));
  }
  function pctOf(tok, win) { return tok == null || !win ? null : Math.round(tok * 1000 / win) / 10; }   // as the hub: 0.1 first
  function pctTxt(p) { return p == null ? '–' : (p >= 10 || p === 0 ? Math.round(p) : Math.round(p * 10) / 10) + '%'; }
  function ctxLimits() {
    var c = last && last.hub && last.hub.context;
    // hub 1.37: Claude Code jobs compact at an absolute context (autocompact_tokens), the tick that shows where they really do
    return { lo: c ? c.compact_pct : 40, hi: c ? c.critical_pct : 80, ac: c && c.fuse ? c.fuse.autocompact : 0 };
  }
  // hub 1.37, the token fuse: the session's tokens against the wrap-up and stop lines (the worker's report on the job)
  function fuseTxt(F) {
    return F.state === 'stopped' ? 'fuse: stopped at ' + kfmt(F.used) + ' (stop line ' + kfmt(F.hard) + ')'
      : (F.state === 'wrapping' ? 'wrapping up · ' : '') + 'fuse ' + kfmt(F.used) + ' / ' + kfmt(F.soft) + ' · ' + kfmt(F.hard);
  }
  function mainCps(x) { return ((x && x.compactions) || []).filter(function (c) { return !c.sub; }); }
  function trigTxt(t) { return t === 'hub' ? 'condensed by the console agent' : t === 'manual' ? 'manual' : 'automatic'; }
  function gauge(j) {             // one line: "ctx [bar with ticks + compaction markers] 41% · peak 82% · 81%→6%"
    var x = j.ctx;
    if (!x || x.pct == null) return null;
    var T = ctxLimits(), st = x.state || 'ok', cps = mainCps(x);
    var w = el('div', 'ctx ctx-' + st);
    w.appendChild(el('span', 'ctx-l', 'ctx'));
    var g = sv('svg', { 'class': 'ctx-g', viewBox: '0 0 100 10', preserveAspectRatio: 'none', role: 'img', focusable: 'false' });
    var words = 'Context of job ' + j.id + ': ' + pctTxt(x.pct) + ' of the ' + kfmt(x.window) + ' window, ' + CTXW[st] +
      ' (compaction at ' + T.lo + '%, critical at ' + T.hi + '%' +
      (T.ac && j.worker !== 'console' ? '; Claude Code compacts it at ' + kfmt(T.ac) : '') + ')' + (x.peak_pct != null ? '; peak ' + pctTxt(x.peak_pct) : '') +
      (cps.length ? '; ' + cps.length + (cps.length === 1 ? ' compaction: ' : ' compactions: ') + cps.map(function (c) {
        return pctTxt(c.pre_pct) + ' to ' + pctTxt(c.post_pct) + ' (' + trigTxt(c.trigger) + ')';
      }).join(', ') : '');
    g.setAttribute('aria-label', words); svTitle(g, words);
    g.appendChild(sv('rect', { x: 0, y: 2, width: 100, height: 6, 'class': 'ctx-bg' }));
    if (x.peak_pct != null && x.peak_pct > x.pct) g.appendChild(sv('rect', { x: 0, y: 2, width: Math.min(100, x.peak_pct), height: 6, 'class': 'ctx-pk' }));
    g.appendChild(sv('rect', { x: 0, y: 2, width: Math.min(100, Math.max(0.6, x.pct)), height: 6, 'class': 'ctx-f' }));
    g.appendChild(sv('line', { x1: T.lo, x2: T.lo, y1: 0, y2: 10, 'class': 'ctx-t1' }));
    g.appendChild(sv('line', { x1: T.hi, x2: T.hi, y1: 0, y2: 10, 'class': 'ctx-t2' }));
    var acp = T.ac && x.window && j.worker !== 'console' ? T.ac * 100 / x.window : 0;     // hub 1.37: where it compacts
    if (acp > 0 && acp < 100) g.appendChild(sv('line', { x1: acp, x2: acp, y1: 0, y2: 10, 'class': 'ctx-ac' }));
    cps.forEach(function (c) {
      if (c.pre_pct == null) return;
      var p = Math.min(99.5, c.pre_pct);
      g.appendChild(sv('line', { x1: p, x2: p, y1: 0, y2: 10, 'class': 'ctx-cp' }));
      if (c.post_pct != null) g.appendChild(sv('line', { x1: Math.max(0.5, c.post_pct), x2: p, y1: 9.4, y2: 9.4, 'class': 'ctx-cpl' }));
    });
    w.appendChild(g);
    var t = pctTxt(x.pct) + (x.peak_pct != null && x.peak_pct > x.pct + 0.5 ? ' · peak ' + pctTxt(x.peak_pct) : '');
    var lc = cps[cps.length - 1];
    if (lc) t += ' · ' + pctTxt(lc.pre_pct) + '→' + (lc.post_pct == null ? '…' : pctTxt(lc.post_pct)) + (cps.length > 1 ? ' ×' + cps.length : '');
    var v = el('span', 'ctx-v mono', t); v.setAttribute('aria-hidden', 'true');
    w.appendChild(v);
    var F = j.fuse;
    if (F && F.hard) {           // hub 1.37: the token fuse, beside the gauge
      var fz = el('span', 'ctx-fz mono' + (F.state !== 'ok' || F.used >= F.soft ? ' fz-w' : ''), fuseTxt(F));
      fz.title = 'Token fuse: this session has used ' + kfmt(F.used) + ' tokens. At ' + kfmt(F.soft) + ' the job is asked once to ' +
        'wrap up, hand off and ask you; at ' + kfmt(F.hard) + ' the worker stops it and asks you. It never passes or merges anything.';
      w.appendChild(fz);
      w.classList.add('has-fz');
    }
    return w;
  }
  var tokCache = {}, wfOpen = {}, wfScroll = {}, wfSel = {};
  function tokKey(j) { var x = j.ctx; return x ? [x.updated, x.turns, x.total, (x.compactions || []).length].join('/') : ''; }
  function needTokens(j) {        // the opened job's records: once, then again only when its rollup changed
    var c = tokCache[j.id], k = tokKey(j);
    if (c && (c.busy || (c.key === k && (!c.err || Date.now() - c.at < 15000)))) return;   // a failed load: again after 15 s
    tokCache[j.id] = { key: k, data: c ? c.data : null, busy: true, at: Date.now() };
    api('GET', 'tokens&job=' + encodeURIComponent(j.id)).then(function (r) {
      tokCache[j.id] = { key: k, data: r && r.ok ? r : (c ? c.data : null), err: r && r.ok ? null : (r && r.error) || 'error', at: Date.now() };
      document.querySelectorAll('.wf-b[data-wf="' + j.id + '"]').forEach(function (b) { fillWf(b, j); });
    });
  }
  function waterfall(j, openDefault, where) {     // a fold: "Tokens · 115 turns · 9.4M · $0.08"
    var x = j.ctx;
    if (!x) return null;
    var k = where + j.id, d = el('details', 'wf');
    // open by default (wide screens) is not a choice: only a toggle the owner makes is kept in wfOpen, so the row folds again
    // under 1100px. Opening a <details> from script fires a late `toggle` too: that one is skipped (no refill, which
    // would take the focus out of the waterfall at every 12 s refresh)
    var init = wfOpen[k] != null ? wfOpen[k] : !!openDefault, skip = init;
    d.open = init;
    var sm = el('summary');
    sm.dataset.k = 'wfh-' + k;                    // the hero's refresh puts focus back by data-k
    sm.appendChild(el('span', 'wf-k', 'Tokens'));
    sm.appendChild(el('span', 'mono', x.turns + (x.turns === 1 ? ' turn' : ' turns') + ' · ' + kfmt(x.total) + (x.usd ? ' · ' + usd4(x.usd) : '') +
                                      (mainCps(x).length ? ' · ' + mainCps(x).length + ' compacted' : '')));
    d.appendChild(sm);
    var box = el('div', 'wf-b'); box.dataset.wf = j.id; box.dataset.k = k;
    d.appendChild(box);
    d.addEventListener('toggle', function () {
      if (skip) { skip = false; if (d.open === init) return; }
      wfOpen[k] = d.open;
      if (d.open) { fillWf(box, j); needTokens(j); }
    });
    if (d.open) { fillWf(box, j); needTokens(j); }
    return d;
  }
  function fillWf(box, j) {
    var c = tokCache[j.id], data = c && c.data, k = box.dataset.k;
    var ae = document.activeElement, refocus = box.contains(ae) && ae.dataset ? ae.dataset.k : null;
    clear(box);
    if (!data) { box.appendChild(el('p', 'muted wf-msg', c && c.err ? 'Could not load the token records: ' + c.err : 'Loading the token records…')); return; }
    var TR = data.turns || {}, cols = TR.cols || [], rows = TR.rows || [], models = TR.models || [], ix = {};
    cols.forEach(function (n, i) { ix[n] = i; });
    var gv = function (r, n) { return ix[n] == null ? null : r[ix[n]]; };
    var x = data.ctx || j.ctx || {}, win = x.window || 200000, th = data.thresholds || { compact_pct: 40, critical_pct: 80 };
    var bars = [], drops = [], run = TR.base || 0, runUsd = TR.base_usd || 0, extra = 0, over = 0, overN = 0;   // base: the older records not sent
    rows.forEach(function (r) {
      var i = gv(r, 'in') || 0, cw = gv(r, 'cw') || 0, cr = gv(r, 'cr') || 0, o = gv(r, 'out') || 0, cp = gv(r, 'compact');
      run += i + cw + cr + o;
      if (gv(r, 'usd') != null) runUsd += gv(r, 'usd');
      if (gv(r, 'fix') === 2) { over += i + cw + cr + o; overN += gv(r, 'n') || 0; return; }    // past the record cap
      if (gv(r, 'fix')) { extra += o; return; }
      if (cp) drops.push({ at: bars.length, cp: cp, sub: !!gv(r, 'sub') && cp.trigger !== 'hub', t: gv(r, 'ts') });
      if (cp && !(i + cw + cr + o)) return;
      bars.push({ t: gv(r, 'ts'), m: models[gv(r, 'model')] || '', i: i, cw: cw, cr: cr, o: o, n: gv(r, 'n') || 1, sub: !!gv(r, 'sub'),
                  side: !!cp, tools: gv(r, 'tools') || [], usd: gv(r, 'usd'), run: run, runUsd: runUsd,
                  ctx: gv(r, 'ctx') != null ? gv(r, 'ctx') : i + cw + cr });
    });
    if (!bars.length && !drops.length) { box.appendChild(el('p', 'muted wf-msg', 'No token records for this job yet.')); return; }
    var BW = 7, STEP = 9, H = 136, TOP = 18, BASE = H - 12, PADL = 6;
    var Wd = Math.max(300, PADL * 2 + bars.length * STEP + 64), max = 1;
    bars.forEach(function (b) { max = Math.max(max, b.i + b.cw + b.cr + b.o); });
    var lines = [[th.compact_pct, 'wf-t1'], [th.critical_pct, 'wf-t2']].filter(function (l) { return win * l[0] / 100 <= max * 1.6; });
    lines.forEach(function (l) { max = Math.max(max, win * l[0] / 100); });
    max *= 1.04;
    var Y = function (v) { return BASE - (v / max) * (BASE - TOP); };
    var sumTxt = bars.length + (bars.length === 1 ? ' turn' : ' turns') + ', ' + kfmt(run) + ' tokens in all' + (runUsd ? ', ' + usd4(runUsd) : '') +
                 (drops.length ? ', ' + drops.length + (drops.length === 1 ? ' compaction' : ' compactions') : '');
    var svg = sv('svg', { 'class': 'wf-g', width: Wd, height: H, viewBox: '0 0 ' + Wd + ' ' + H, role: 'img', focusable: 'false' });
    var lab = 'Token waterfall of job ' + j.id + ': one bar per turn, stacked cache read, cache write, fresh input and output; ' + sumTxt +
              '. Context now ' + pctTxt(x.pct) + ' of ' + kfmt(win) + '.';
    svg.setAttribute('aria-label', lab); svTitle(svg, lab);
    svg.appendChild(sv('line', { x1: 0, x2: Wd, y1: BASE + 0.5, y2: BASE + 0.5, 'class': 'wf-base' }));
    lines.forEach(function (l) {
      var y = Y(win * l[0] / 100);
      svg.appendChild(sv('line', { x1: 0, x2: Wd, y1: y, y2: y, 'class': l[1] }));
      svg.appendChild(sv('text', { x: Wd - 3, y: y - 3, 'class': 'wf-tl ' + l[1], 'text-anchor': 'end' }, l[0] + '%'));
    });
    var groups = [];
    bars.forEach(function (b, n) {
      var x0 = PADL + n * STEP, y = BASE, ge = sv('g', { 'class': 'wf-bar' + (b.sub ? ' sub' : '') });
      [['cr', b.cr], ['cw', b.cw], ['in', b.i], ['out', b.o]].forEach(function (p) {
        if (!p[1]) return;
        var h = p[1] / max * (BASE - TOP);
        y -= h;
        ge.appendChild(sv('rect', { x: x0, y: y, width: BW, height: Math.max(h, 0.8), 'class': 'wf-' + p[0] }));
      });
      if (b.tools.length) ge.appendChild(sv('circle', { cx: x0 + BW / 2, cy: Math.max(TOP - 6, y - 4), r: 1.8, 'class': 'wf-tool' }));
      if (b.sub) ge.appendChild(sv('rect', { x: x0, y: BASE + 3, width: BW, height: 2.5, 'class': 'wf-subm' }));
      svTitle(ge, wfTip(b, n, win));
      svg.appendChild(ge); groups.push(ge);
    });
    drops.forEach(function (d) {
      var xx = PADL + d.at * STEP - 1, gd = sv('g', { 'class': 'wf-drop' + (d.sub ? ' sub' : '') });
      var nb = bars.slice(d.at).filter(function (b) { return !b.sub; })[0];
      var pre = d.cp && d.cp.pre, post = (d.cp && d.cp.post) || (nb ? nb.ctx : null);
      gd.appendChild(sv('line', { x1: xx, x2: xx, y1: TOP - 2, y2: BASE, 'class': 'wf-dl' }));
      gd.appendChild(sv('path', { d: 'M' + (xx - 4) + ',' + (TOP - 9) + 'h8l-4,6z', 'class': 'wf-da' }));
      var txt = d.sub ? 'sub-agent' : pctTxt(pctOf(pre, win)) + '→' + pctTxt(pctOf(post, win));
      gd.appendChild(sv('text', { x: xx + 5, y: TOP - 4, 'class': 'wf-dt' }, txt));
      svTitle(gd, 'Compaction (' + trigTxt(d.cp && d.cp.trigger) + ')' + (d.sub ? ' in a sub-agent' : ': context ' + txt.replace('→', ' to ')) +
              (d.t ? ' at ' + hhmmss(d.t) : ''));
      svg.appendChild(gd);
    });
    if (run > 0 && bars.length > 1) {      // the running total, on its own scale (0 at the base, the job's total at the top)
      var pts = bars.map(function (b, n) { return (PADL + n * STEP + BW / 2).toFixed(1) + ',' + (BASE - b.run / run * (BASE - TOP)).toFixed(1); });
      svg.appendChild(sv('polyline', { points: pts.join(' '), 'class': 'wf-cum' }));
      svg.appendChild(sv('text', { x: PADL + (bars.length - 1) * STEP + BW + 3, y: BASE - 3, 'class': 'wf-ct' }, 'Σ ' + kfmt(run)));
    }
    var sc = el('div', 'wf-s');
    sc.tabIndex = 0;
    sc.dataset.k = 'wfs-' + k;
    sc.setAttribute('role', 'group');
    sc.setAttribute('aria-label', 'Token waterfall of job ' + j.id + ' (scrolls sideways; arrow keys pick a turn)');
    sc.appendChild(svg);
    var tip = el('p', 'wf-tip mono');
    tip.setAttribute('aria-live', 'polite');
    function pick(n, scroll) {
      if (!bars.length) return;
      n = Math.max(0, Math.min(bars.length - 1, n));
      if (wfSel[k] != null && groups[wfSel[k]]) groups[wfSel[k]].classList.remove('on');
      wfSel[k] = n; groups[n].classList.add('on');
      tip.textContent = wfTip(bars[n], n, win);
      if (scroll) { var x0 = PADL + n * STEP; if (x0 < sc.scrollLeft + 10 || x0 > sc.scrollLeft + sc.clientWidth - 20) sc.scrollLeft = x0 - sc.clientWidth / 2; }
    }
    svg.addEventListener('click', function (e) { var r = svg.getBoundingClientRect(); pick(Math.floor((e.clientX - r.left - PADL) / STEP), false); });
    svg.addEventListener('pointermove', function (e) {
      if (e.pointerType !== 'mouse') return;
      var r = svg.getBoundingClientRect(); pick(Math.floor((e.clientX - r.left - PADL) / STEP), false);
    });
    sc.addEventListener('keydown', function (e) {
      var d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : e.key === 'End' ? 1e6 : e.key === 'Home' ? -1e6 : 0;
      if (!d) return;
      e.preventDefault(); pick((wfSel[k] != null ? wfSel[k] : bars.length - 1) + d, true);
    });
    sc.addEventListener('scroll', function () { wfScroll[k] = sc.scrollLeft; }, { passive: true });
    box.appendChild(sc);
    var lg = el('p', 'wf-lg mono');
    lg.setAttribute('aria-hidden', 'true');
    [['wf-cr', 'cache read'], ['wf-cw', 'cache write'], ['wf-in', 'input'], ['wf-out', 'output']].forEach(function (p) {
      var sp = el('span'); sp.appendChild(el('i', 'sw ' + p[0])); sp.appendChild(document.createTextNode(p[1])); lg.appendChild(sp);
    });
    lg.appendChild(el('span', '', '● tool call'));
    lg.appendChild(el('span', '', '▁ sub-agent'));
    lg.appendChild(el('span', '', '▼ compaction'));
    lg.appendChild(el('span', '', '— running total'));
    lg.appendChild(el('span', '', '- - ' + th.compact_pct + '% / ' + th.critical_pct + '% of the ' + kfmt(win) + ' window'));
    box.appendChild(lg);
    box.appendChild(tip);
    box.appendChild(el('p', 'wf-sum mono', 'Σ ' + kfmt(run) + ' · input ' + kfmt(x.in) + ' · cache write ' + kfmt(x.cw) + ' · cache read ' + kfmt(x.cr) +
                                              ' · output ' + kfmt(x.out) + (runUsd ? ' · ' + usd4(runUsd) : '') +
                                              (extra ? ' · +' + kfmt(extra) + ' output in Claude Code\u2019s end-of-run totals' : '') +
                                              (over ? ' · ' + overN + ' more turns past the record cap (' + kfmt(over) + ')' : '') +
                                              (TR.total_rows > TR.shown ? ' · newest ' + TR.shown + ' of ' + TR.total_rows + ' records' : '')));
    if (wfSel[k] != null && wfSel[k] < bars.length) pick(wfSel[k], false);
    else tip.textContent = 'Tap or hover a bar for its numbers.';
    sc.scrollLeft = wfScroll[k] != null ? wfScroll[k] : sc.scrollWidth;      // newest turns first in view
    if (refocus) { var f = box.querySelector('[data-k="' + refocus + '"]'); if (f) f.focus({ preventScroll: true }); }
  }
  function wfTip(b, n, win) {
    return '#' + (n + 1) + ' · ' + (b.t ? hhmmss(b.t) : '') + ' · ' + b.m.replace(/^claude-/, '') + (b.sub && !b.side ? ' · sub-agent' : '') +
      (b.side ? ' · condense call' : '') + (b.n > 1 ? ' · ' + b.n + ' turns folded' : '') +
      ' · cache read ' + kfmt(b.cr) + ' · cache write ' + kfmt(b.cw) + ' · input ' + kfmt(b.i) + ' · output ' + kfmt(b.o) +
      (!b.sub ? ' · context ' + pctTxt(pctOf(b.ctx, win)) : '') + ' · total so far ' + kfmt(b.run) +
      (b.usd != null ? ' · ' + usd4(b.usd) + ' (' + usd4(b.runUsd) + ' so far)' : '') + (b.tools.length ? ' · ' + b.tools.join(', ') : '');
  }

  /* ---------------------------------------------------------------- hero: now running */
  function beatsFor(jid) {
    var out = [];
    ((hist && hist.beats) || []).forEach(function (b) { if (b[2] === jid) out.push({ t: b[0], a: b[3] }); });
    (seenBeats[jid] || []).forEach(function (b) {          // beats this page saw itself between history polls
      if (!out.some(function (x) { return Math.abs(x.t - b.t) < 3; })) out.push(b);
    });
    out.sort(function (x, y) { return x.t - y.t; });
    return out;
  }
  function noteBeats() {
    ((last && last.hub && last.hub.running) || []).forEach(function (j) {
      var t = ts(j.heartbeat_at); if (!t) return;
      var l = seenBeats[j.id] = seenBeats[j.id] || [];
      if (!l.length || Math.abs(l[l.length - 1].t - t) > 2) l.push({ t: t, a: ts(j.last_activity) });
      if (l.length > 120) l.shift();
    });
  }
  var ECG_WIN = 20 * 60, traces = [];      // every trace on the page: {svg, ov, j, full}, redrawn every 2 s
  function drawTrace(tr) {
    // full = the open row's 130px trace with its minute labels; otherwise a compact strip of the same beats
    var svg = tr.svg, ov = tr.ov, j = tr.j, full = tr.full;
    var L = led(j), W = 1000, H = full ? 130 : 40, mid = full ? 78 : 25, k = full ? 1 : 0.32, t1 = nowS(), t0 = t1 - ECG_WIN;
    var X = function (t) { return (t - t0) / ECG_WIN * W; };
    clear(svg); if (ov) clear(ov);     // the svg stretches to its box, so its words live in an HTML overlay
    function lab(x, text, cls) { if (!ov) return; var s = el('span', cls || '', text); s.style.left = (x / W * 100) + '%'; ov.appendChild(s); }
    for (var m = 0; m <= 20; m += 5) {
      var gx = X(t1 - m * 60);
      svg.appendChild(sv('line', { 'class': 'base', x1: gx, x2: gx, y1: 0, y2: H }));
      lab(gx, m ? '-' + m + 'm' : 'now', m === 20 ? 'first' : m === 0 ? 'last' : '');
    }
    svg.appendChild(sv('line', { 'class': 'base', x1: 0, x2: W, y1: mid, y2: mid }));
    var bs = beatsFor(j.id).filter(function (b) { return b.t >= t0 - 10; }), d = 'M0,' + mid, prevA = null;
    var claimed = ts(j.claimed_at);
    bs.forEach(function (b) {
      // a blip per heartbeat: tall when the job showed activity since the last beat (a transcript write or CPU / disk
      // work in its process tree, what the worker's idle timeout counts), small when it was quiet
      var x = X(b.t), live = b.a != null && (prevA == null || b.a > prevA + 0.5) && t1 - b.a < 600 + (t1 - b.t);
      prevA = b.a != null ? b.a : prevA;
      var amp = (live ? 1 : 0.28) * k;
      d += ' L' + (x - 9).toFixed(1) + ',' + mid +
           ' L' + (x - 6).toFixed(1) + ',' + (mid - 6 * amp).toFixed(1) +
           ' L' + (x - 4).toFixed(1) + ',' + mid +
           ' L' + (x - 2).toFixed(1) + ',' + (mid + 8 * amp).toFixed(1) +
           ' L' + x.toFixed(1) + ',' + (mid - 60 * amp).toFixed(1) +
           ' L' + (x + 2.5).toFixed(1) + ',' + (mid + 14 * amp).toFixed(1) +
           ' L' + (x + 5).toFixed(1) + ',' + mid +
           ' L' + (x + 11).toFixed(1) + ',' + (mid - 9 * amp).toFixed(1) +
           ' L' + (x + 17).toFixed(1) + ',' + mid;
    });
    d += ' L' + W + ',' + mid;
    var cls = L.k === 'dead' ? 't-dead' : (L.k === 'quiet' || L.k === 'idle') ? 't-quiet' : 't-run';     // idle: parked waiting on sub-jobs
    svg.appendChild(sv('path', { 'class': 'trace ' + cls, d: d }));
    svg.appendChild(sv('circle', { 'class': 'head ' + cls, cx: W - 3, cy: mid, r: full ? 3.5 : 2.5 }));
    if (claimed && claimed > t0) {
      var cx = X(claimed);
      svg.appendChild(sv('line', { 'class': 'base', x1: cx, x2: cx, y1: mid - 30 * k, y2: mid + 30 * k, 'stroke-dasharray': '2 3' }));
      lab(cx, 'claimed ' + hhmm(claimed), 'bottom');
    }
    svg.setAttribute('aria-label', 'Heartbeat trace for job ' + j.id + ' over the last 20 minutes: ' + bs.length + ' heartbeats, ' + LEDWORD[L.k]);
  }
  function drawEcg() { traces.forEach(drawTrace); }
  function gates(j, jobs) {
    var out = [], ev = (hist && hist.events) || [];
    var res = ev.filter(function (e) { return e.ref === j.id && (e.kind === 'job.resolved' || e.kind === 'job.auto_approved'); }).pop();
    if (res && res.kind === 'job.auto_approved') out.push({ ok: true, t: 'auto-approved: ' + (j.approve_note || ''), k: hhmm(ts(res.at)) });   // hub 1.11
    else if (res) out.push({ ok: true, t: 'Goal approved by ' + OWNER, k: hhmm(ts(res.at)) });
    else out.push({ ok: true, t: 'Claimed by the worker', k: j.claimed_at ? hhmm(ts(j.claimed_at)) : '' });
    (j.locks || []).forEach(function (k) { out.push({ ok: true, t: 'Lock held', k: k }); });
    var since = ts(j.claimed_at) || ts(j.created) || 0;      // gates this run raised, not older ones in the thread
    jobs.filter(function (x) { return GATE && x.skill === GATE && x.thread_id === j.thread_id && (ts(x.created) || 0) >= since; })
        .forEach(function (g) {
          var what = (/What:\s*([^\n]+)/.exec(g.goal || '') || [0, 'gate #' + g.id])[1];
          out.push({ ok: g.status === 'done', open: g.status === 'needs_human', t: (g.status === 'done' ? 'Cleared' : g.status === 'needs_human' ? 'Open' : g.status) + ' · #' + g.id, k: what });
        });
    return out;
  }
  function gateOwner(g, rows) {
    // an infra gate carries no job id: it belongs to the newest row in its thread claimed before the gate was raised
    var gt = ts(g.created) || 0, best = null;
    rows.forEach(function (r) {
      var c = ts(r.claimed_at) || ts(r.created) || 0;
      if (r.thread_id === g.thread_id && c <= gt && (!best || c > (ts(best.claimed_at) || ts(best.created) || 0))) best = r;
    });
    return best;
  }
  function waitsOn(j, jobs, rows) {
    // what a row is held up by: its own open sub-jobs (queued / running / waiting) and anything of its asking the owner
    // (a sub-job, or an infra gate this run raised, at needs_human); the hub already lists both, so no extra call
    var kids = [], you = [];
    jobs.forEach(function (x) {
      var mine = x.parent_id === j.id || (GATE && x.skill === GATE && x.thread_id && x.thread_id === j.thread_id && gateOwner(x, rows) === j);
      if (!mine || x.id === j.id) return;
      if (x.status === 'needs_human') you.push(x.id);
      else if (x.parent_id === j.id && (x.status === 'queued' || x.status === 'running' || x.status === 'waiting')) kids.push(x.id);
    });
    return { kids: kids, you: you };
  }
  function traceBox(j, full) {
    var ew = el('div', 'ecg-wrap' + (full ? '' : ' ecg-c'));
    var e = sv('svg', { 'class': 'ecg', viewBox: '0 0 1000 ' + (full ? 130 : 40), preserveAspectRatio: 'none', role: 'img' }), ov = null;
    ew.appendChild(e);
    if (full) { ov = el('div', 'ecg-ov mono'); ov.setAttribute('aria-hidden', 'true'); ew.appendChild(ov); }
    traces.push({ svg: e, ov: ov, j: j, full: full });
    return ew;
  }
  function freeSlots(s) {
    // the worker PC's slots plus the console agent's, named per worker ("console agent: 1 slot free") so a free console
    // slot doesn't read as room on a full the worker PC
    var parts = [], paused = 0;
    [WORKER, 'console-agent'].forEach(function (n) {
      var sl = (worker(n) || {}).slots, cap, busy;
      if (!sl) {     // the worker PC without a slot report runs one job at a time; the console agent then has no lanes
        if (n !== WORKER) return;
        cap = 1; busy = ((s && s.running) || []).filter(function (j) { return j.worker === WORKER; }).length;
      } else {
        cap = sl.limit || sl.total || 0; busy = sl.busy || 0; paused += Math.max(0, (sl.total || 0) - cap);
      }
      var free = Math.max(0, cap - busy);
      if (free) parts.push((n === WORKER ? n : 'console agent') + ': ' + free + (free === 1 ? ' slot' : ' slots') + ' free');
    });
    if (!parts.length && !paused) return null;
    return el('p', 'run-free mono', (parts.length ? parts.join(' · ') : 'no slot free') + (paused ? ' · ' + paused + ' paused (rate limit)' : ''));
  }
  function cssq(v) {     // a worker name inside a [data-src="…"] selector: escape it so an odd name can't make querySelector throw
    return window.CSS && CSS.escape ? CSS.escape(String(v)) : String(v).replace(/["\\]/g, '\\$&');
  }
  /*
     of slots per worker (the worker PC's slot report, the console agent's, the hub server runner, any other worker the
     jobs name), each running job in its slot; the jobs that wait (queued, parked on sub-jobs, needs_human) in a column
     beside it, each joined to what actually holds it with the reason on the edge: a lock a running job holds (the
     hub's own overlap rule: lockHit), no free slot, the owner, a rate-limit timer, a sub-job, the job it continues. A thread
     shared and nothing else is no edge (a tag at most). Edge colour is the blocker's state (green and moving while it
     runs with a fresh heartbeat, grey when quiet or a pool of slots, yellow when it is the owner), dash pattern the kind. From 960px the edges
     are keyed by job id (data-flip), so when a job finishes the jobs it held move up (FLIP), unless reduced motion. */
  var FLOW_MAX = 12, flowEdges = [], flowRO = null, flowSettle = 0;
  function wkey(n) { return n === 'console' ? 'console-agent' : n; }      // a job's worker -> its workers row (nextUp's pool())
  function wlabel(k) { return k === 'console-agent' ? 'console agent' : k === 'hub' ? SERVER + ' runner' : k; }
  function heldFor(j) {          // who a needs_human job is with, and why (card()'s wording)
    var ask = !!j.question;
    if (ask && (j.advice_state === 'pending' || j.advice_state === 'advising'))
      return { you: false, t: 'the auto-advisor is answering its question' + (j.advice_state === 'advising' ? ' now' : '') + ' · you can answer first' };
    if (!ask && (j.approve_state === 'pending' || j.approve_state === 'reviewing'))
      return { you: false, t: 'the auto-approver is reviewing its gate' + (j.approve_state === 'reviewing' ? ' now' : '') + ' · you can decide first' };
    var why = ask ? 'question: ' + firstLine(j.question, 120)
      : j.approve_state === 'held' ? (j.approve_note || j.human_reason)
      : j.approve_state === 'skipped' ? 'not auto-approved: ' + (j.approve_note || j.human_reason || '')
      : (j.human_reason || j.approve_note);
    return { you: true, t: why || 'no reason given' };
  }
  function cdTxt(until) {
    var s = Math.max(0, Math.round(until - nowS()));
    return s ? (s >= 3600 ? Math.floor(s / 3600) + 'h ' + pad2(Math.floor(s % 3600 / 60)) + 'm' : Math.floor(s / 60) + ':' + pad2(s % 60)) : 'due, next claim';
  }
  function tickFlow() { document.querySelectorAll('#hero-body [data-until]').forEach(function (n) { setT(n, cdTxt(+n.dataset.until)); }); }
  setInterval(function () { if (!document.hidden) tickFlow(); }, 1000);      // a countdown is text, so it ticks under reduced motion too

  /* the board's data: worker groups with their slots, the waiting items and every edge {from, to, kind, live} */
  function flowModel(s, jobs, run, parked) {
    var groups = [], gBy = {}, byId = {}, rank = {}, n = 0;
    jobs.forEach(function (j) { byId[j.id] = j; });
    run.forEach(function (j) { byId[j.id] = j; });
    function group(wn) {
      var k = wkey(wn || WORKER);
      if (gBy[k]) return gBy[k];
      var sl = (worker(k) || {}).slots;
      var g = { key: k, sl: sl || null, ids: sl ? (sl.jobs || []).slice() : [], jobs: [], slots: [] };
      gBy[k] = g; groups.push(g);
      return g;
    }
    group(WORKER);
    if (worker('console-agent')) group('console');
    // oldest claim first, so a job keeps its slot between polls when the worker sends no slot order
    run.slice().sort(function (a, b) { return (ts(a.claimed_at) || 0) - (ts(b.claimed_at) || 0) || a.id - b.id; })
       .forEach(function (j) { group(j.worker).jobs.push(j); });
    var nx = s ? nextUp(s) : [], nxBy = {};
    nx.forEach(function (x, i) { x.i = i; nxBy[x.j.id] = x; });
    var held = waitingJobs(), items = [];
    // the column holds every parked job and everything with the owner; the queue fills the rest, head of the queue first
    var room = Math.max(3, FLOW_MAX - parked.length - held.length), qs = nx.slice(0, room).map(function (x) { return x.j; });
    parked.forEach(function (j) { items.push({ j: j, o: -1, why: [], tags: [] }); });
    qs.forEach(function (j) { items.push({ j: j, o: nxBy[j.id].i, why: [], tags: [] }); group(j.worker); });
    held.forEach(function (j, i) { items.push({ j: j, o: 1000 + i, why: [], tags: [] }); });
    var more = Math.max(0, queuedTotal(s) - qs.length);
    // slots: a job keeps the slot the worker reports it in; the rest fill the empty ones; past the limit: paused
    groups.forEach(function (g) {
      var lim = g.sl ? (g.sl.limit || g.sl.total || 0) : 0, tot = g.sl ? Math.max(g.sl.total || 0, lim) : 0;
      // no slot report and nothing running (the hub server runner, a worker only a queued job names, an offline one):
      // no slots at all, just the header, so nothing reads "free" beside its job's "next runner tick". the worker PC
      // without a report runs one job at a time (freeSlots), so it keeps its one slot.
      var cnt = !g.sl && !g.jobs.length && g.key !== WORKER ? 0 : Math.max(tot, g.jobs.length, 1), slots = [], rest = [];
      for (var i = 0; i < cnt; i++) slots.push(null);
      g.jobs.forEach(function (j) { var at = g.ids.indexOf(j.id); if (at >= 0 && at < cnt && !slots[at]) slots[at] = j; else rest.push(j); });
      rest.forEach(function (j) { var at = slots.indexOf(null); slots[at] = j; });
      g.slots = slots.map(function (j, i) { return { j: j, paused: !j && g.sl && i >= lim }; });
      g.lim = g.sl ? lim : null;
      g.busy = g.jobs.length;
      g.live = g.jobs.some(function (j) { return led(j).k === 'run'; });
      g.dead = g.busy > 0 && g.jobs.every(function (j) { return led(j).k === 'dead'; });   // every job on it failed or stale
      rank['w:' + g.key] = n++;
      slots.forEach(function (j) { if (j) rank['j:' + j.id] = n++; });
    });
    rank.owner = n++;
    function live(id) { var j = byId[id]; return !!(j && j.status === 'running' && led(j).k === 'run'); }
    function src(id) { return 'j:' + id; }
    var inView = {};
    items.forEach(function (it) { inView[it.j.id] = 1; });
    run.forEach(function (j) { inView[j.id] = 1; });
    items.forEach(function (it) {
      var j = it.j, w = it.why, g = gBy[wkey(j.worker || WORKER)];
      if (j.status === 'waiting') {            // parked: waits on its own open sub-jobs and on whatever of its asks the owner
        var wo = waitsOn(j, jobs, run.concat(parked));
        wo.kids.forEach(function (k) {
          var c = byId[k];
          w.push({ kind: 'sub', from: inView[k] ? src(k) : null, by: k, live: live(k), st: c ? c.status.replace('_', ' ') : '' });
        });
        // what of its own sits at needs_human (an infra gate it raised, a sub-job's question): with the owner, or still with
        // the auto-approver / advisor (heldFor, the same words as on that job)
        wo.you.forEach(function (k) {
          var c = byId[k], hf = c ? heldFor(c) : { you: true };
          w.push({ kind: 'gate', from: inView[k] ? src(k) : null, by: k, you: hf.you, gate: !!(c && GATE && c.skill === GATE) });
        });
        if (!w.length) w.push({ kind: 'note', t: j.step || 'waiting on sub-jobs' });
      } else if (j.status === 'needs_human') {
        var h = heldFor(j);
        w.push({ kind: h.you ? 'owner' : 'review', from: 'owner', t: h.t });
      } else {
        var x = nxBy[j.id] || {};
        if (j.not_before_in_s) w.push({ kind: 'timer', until: ts(j.not_before) || nowS() + j.not_before_in_s });
        // claim_job's order: the checker reserve skips a build before any lock is looked at, so it is the first reason
        // (a full pool hit at that same reserve check is a slot wait, and it holds the job whatever locks also do)
        if (x.kind === 'reserve') w.push({ kind: 'reserve', from: g ? 'w:' + g.key : null, t: x.why, busy: x.busy, lim: x.lim, g: g ? wlabel(g.key) : j.worker });
        else if (x.kind === 'slot') w.push({ kind: 'slot', from: g ? 'w:' + g.key : null, t: x.why, busy: x.busy, lim: x.lim, taken: x.taken, g: g ? wlabel(g.key) : j.worker });
        run.forEach(function (r) {           // every running job holding a lock that overlaps this job's (the hub's rule)
          var key = lockHit(j.locks || [], r.locks || []);
          if (key) w.push({ kind: 'lock', from: src(r.id), by: r.id, lock: key, live: live(r.id) });
        });
        var hasLock = w.some(function (b) { return b.kind === 'lock'; });
        if (!hasLock && x.kind && x.kind !== 'timer' && x.kind !== 'lock' && x.kind !== 'reserve' && x.kind !== 'slot') {
          if (x.kind === 'after' || x.kind === 'ahead') w.push({ kind: x.kind, from: inView[x.by] ? src(x.by) : null, by: x.by, lock: x.lock });
          else w.push({ kind: x.kind, from: g ? 'w:' + g.key : null, t: x.why, busy: x.busy, lim: x.lim, taken: x.taken, g: g ? wlabel(g.key) : j.worker });
        }
      }
      if (j.parent_id && j.parent_id !== j.id && j.status !== 'waiting') it.tags.push('sub-job of #' + j.parent_id);
      if (j.continuation_of) {
        var c = byId[j.continuation_of];
        if (c && inView[c.id] && (c.status === 'running' || c.status === 'queued' || c.status === 'waiting'))
          w.push({ kind: 'cont', from: src(c.id), by: c.id, live: live(c.id) });
        else it.tags.push('continues #' + j.continuation_of + (c ? ' (' + c.status.replace('_', ' ') + ')' : ''));
      }
    });
    // order the column by where each job's blocker sits on the board, so the edges run across, not up and down
    var irank = {};
    function itemRank(it) {
      var r = Infinity;
      it.why.forEach(function (b) {
        if (!b.from) return;
        var v = rank[b.from] != null ? rank[b.from] : irank[b.from] != null ? irank[b.from] + 0.5 : Infinity;
        r = Math.min(r, v);
      });
      if (r === Infinity) r = rank['w:' + wkey(it.j.worker || WORKER)] != null ? rank['w:' + wkey(it.j.worker || WORKER)] + 0.25 : rank.owner;
      return r;
    }
    for (var pass = 0; pass < 2; pass++) items.forEach(function (it) { irank[src(it.j.id)] = itemRank(it); });
    items.sort(function (a, b) { return irank[src(a.j.id)] - irank[src(b.j.id)] || a.o - b.o; });
    var edges = [];
    items.forEach(function (it) {
      it.why.forEach(function (b) {
        if (b.from) edges.push({ from: b.from, to: src(it.j.id), kind: b.kind, live: !!b.live, you: youEdge(b) });
      });
    });
    return { groups: groups, items: items, edges: edges, more: more, owner: items.filter(function (it) { return it.why.some(function (b) { return b.from === 'owner'; }); }) };
  }
  function youEdge(b) { return b.kind === 'owner' || (b.kind === 'gate' && !!b.you); }    // a yellow edge: it waits on the owner
  // one edge's words: [the short label on the node, the sentence for a screen reader]
  function edgeWords(j, b) {
    var me = '#' + j.id;
    switch (b.kind) {
      case 'lock': return ['waits on #' + b.by + ' · lock ' + b.lock, me + ' waits on lock ' + b.lock + ' held by #' + b.by];
      case 'after': return ['after #' + b.by + ' · lock ' + b.lock, me + ' waits on lock ' + b.lock + ': #' + b.by + ', ahead in the queue, takes it first'];
      case 'ahead': return ['behind #' + b.by + ' · higher priority, same lock', me + ' waits behind #' + b.by + ', a higher priority job blocked on the same lock'];
      case 'slot':        // taken > busy: a job ahead in the queue has the free one (nextUp's simulated claim)
        var sp = b.taken > b.busy ? ', ' + (b.taken - b.busy) + ' spoken for by the queue ahead' : '';
        return ['waits for a free slot · ' + b.busy + ' of ' + b.lim + ' busy' + sp, me + ' waits for a free slot: ' + b.busy + ' of ' + b.lim + ' busy on ' + b.g + sp];
      case 'go': return ['next · takes the next free slot on ' + b.g, me + ' takes the next free slot on ' + b.g];
      case 'cap': case 'reserve': case 'runner': return [b.t, me + ' waits: ' + b.t];
      case 'owner': return ['held for ' + OWNER + ' · ' + b.t, me + ' is held for ' + OWNER + ': ' + b.t];
      case 'review': return [b.t, me + ' waits: ' + b.t];
      case 'timer': return ['rate-limit timer · ', me + ' waits for its rate-limit timer: retry at ' + hhmm(b.until)];
      case 'sub': return ['waits on sub-job #' + b.by + (b.st ? ' · ' + b.st : ''), me + ' waits on its sub-job #' + b.by + (b.st ? ', ' + b.st : '')];
      case 'gate':        // its infra gate or a sub-job's question at needs_human
        var what = b.gate ? 'its infra gate #' + b.by : 'its sub-job #' + b.by;
        return b.you ? ['waits on #' + b.by + ' · with ' + OWNER, me + ' waits on ' + what + ', which is held for ' + OWNER]
                     : ['waits on #' + b.by + ' · with a reviewer', me + ' waits on ' + what + ', which the auto-approver or advisor is still deciding'];
      case 'cont': return ['continues #' + b.by + ' · after it', me + ' continues #' + b.by + ' and runs after it'];
      default: return [b.t || 'waiting', me + ' ' + (b.t || 'waiting')];
    }
  }
  function flowNode(it) {
    var j = it.j, L = led(j), id = 'fw-' + j.id, says = [];
    var li = el('li', 'fw');
    li.tabIndex = 0; li.dataset.k = id; li.dataset.flip = 'j-' + j.id; li.dataset.src = 'j:' + j.id; li.dataset.job = j.id;
    var top = it.why[0] || {}, tone = it.why.some(youEdge) ? 'you' : it.why.some(function (b) { return b.live; }) ? 'live' : top.kind === 'go' ? 'go' : '';
    if (tone) li.classList.add('t-' + tone);
    var why = el('div', 'fw-why mono');
    it.why.forEach(function (b) {
      var w = edgeWords(j, b), e = el('span', 'fw-e k-' + b.kind + (b.live ? ' live' : '') + (youEdge(b) ? ' you' : ''));
      if (b.from) e.dataset.from = b.from;
      e.appendChild(el('i', 'fw-dot')).setAttribute('aria-hidden', 'true');
      e.appendChild(document.createTextNode(w[0]));
      if (b.kind === 'timer') { var cd = el('b', 'fl-cd', cdTxt(b.until)); cd.dataset.until = b.until; e.appendChild(cd); }
      why.appendChild(e);
      says.push(w[1]);
    });
    li.appendChild(why);
    var h = el('div', 'fw-h');
    h.appendChild(dot(L.k));
    h.appendChild(el('b', '', '#' + j.id));
    var t = el('span', 'fw-t', firstLine(j.goal, 140)); t.title = firstLine(j.goal); h.appendChild(t);
    li.appendChild(h);
    var tg = threadTag(j.thread_id), m = el('div', 'fw-m mono');
    // needs_human: "needs you" only once it is with the owner; while the auto-approver / advisor decides, "with a reviewer"
    [j.status === 'needs_human' ? (heldFor(j).you ? 'needs you' : 'with a reviewer') : j.status, j.skill, j.worker && j.worker !== WORKER ? j.worker : null, j.priority ? 'priority ' + j.priority : null]
      .concat(it.tags).forEach(function (x) { if (x) m.appendChild(el('span', '', x)); });
    if (tg) { var th = el('span', 'fw-th', tg); th.title = 'thread: ' + threadTitle(j.thread_id) + ' (shared threads are not a dependency)'; m.appendChild(th); }
    li.appendChild(m);
    if (j.status === 'waiting') {      // hub 1.26: a job parked on its sub-jobs keeps its context gauge, one line
      var gz = gauge(j); if (gz) { li.appendChild(gz); li.classList.add('has-ctx'); }
    }
    li.setAttribute('aria-label', says.join('. ') + '. ' + firstLine(j.goal, 140) + '. ' + j.skill + (tg ? ', thread ' + tg : '') + (it.tags.length ? ', ' + it.tags.join(', ') : '') + '.' +
                    (j.status === 'waiting' && j.ctx && j.ctx.pct != null ? ' Context ' + pctTxt(j.ctx.pct) + ', ' + CTXW[j.ctx.state || 'ok'] + '.' : ''));
    return li;
  }
  function threadTag(id) {
    var t = ((last && last.hub && last.hub.threads) || []).filter(function (x) { return x.id === id; })[0];
    return t ? (t.tag || t.title) : id ? 'thread ' + id : '';
  }
  // what a running job holds up, for its row's meta and the open row's "Holding up" list
  function heldUp(model, id) {
    var out = [];
    model.items.forEach(function (it) { it.why.forEach(function (b) { if (b.from === 'j:' + id) out.push({ it: it, b: b }); }); });
    return out;
  }

  /* the edges, from the laid-out boxes (again on every resize: a ResizeObserver on the flow) */
  function drawFlow() {
    var f = $('#hero-body .flow');
    if (!f) return;
    var svg = f.querySelector('.fl-edges');
    clear(svg);
    if (getComputedStyle(svg).display === 'none') return;
    var fr = f.getBoundingClientRect(), W = Math.round(fr.width), H = Math.round(fr.height);
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H); svg.setAttribute('width', W); svg.setAttribute('height', H);
    function box(n) { var r = n.getBoundingClientRect(); return { l: r.left - fr.left, r: r.right - fr.left, t: r.top - fr.top, b: r.bottom - fr.top, h: r.height }; }
    var right = f.querySelector('.fl-wait'), rx = right ? box(right).l : W;
    var seen = {};
    flowEdges.forEach(function (e) {
      // one line per (source, job, kind): two edges from one source to one job (a lock and a continuation from the
      // same running job) each end on their own label
      var key = e.from + '>' + e.to + '>' + e.kind;
      if (seen[key]) return;
      seen[key] = 1;
      var a = f.querySelector('[data-src="' + cssq(e.from) + '"]'), node = f.querySelector('[data-src="' + cssq(e.to) + '"]');
      if (!a || !node) return;
      var lab = node.querySelector('.fw-e.k-' + cssq(e.kind) + '[data-from="' + cssq(e.from) + '"]'), A = box(a), B = box(node), T = lab ? box(lab) : B;
      var y2 = T.t + Math.min(T.h, 22) / 2, x2 = B.l, x1, y1, d;
      if (A.l >= rx - 1) {         // a waiting job holds another: the edge loops out into the gutter and back
        x1 = A.l; y1 = A.t + 14;
        var bow = Math.max(0, Math.min(46, rx - (f.querySelector('.fl-lanes') ? box(f.querySelector('.fl-lanes')).r : rx - 46) - 8));
        d = 'M' + x1 + ',' + y1 + ' C' + (x1 - bow) + ',' + y1 + ' ' + (x2 - bow) + ',' + y2 + ' ' + x2 + ',' + y2;
      } else {
        var hd = a.querySelector('.run-h, .fl-whx') || a;
        x1 = A.r; y1 = box(hd).t + Math.min(box(hd).h, 30) / 2;
        var dx = Math.max(24, (x2 - x1) / 2);
        d = 'M' + x1 + ',' + y1 + ' C' + (x1 + dx) + ',' + y1 + ' ' + (x2 - dx) + ',' + y2 + ' ' + x2 + ',' + y2;
      }
      var cls = 'fe k-' + e.kind + (e.live ? ' live' : '') + (e.you ? ' you' : '');
      var g = sv('g', { 'class': cls, 'data-from': e.from, 'data-to': e.to });
      g.appendChild(sv('path', { d: d }));
      g.appendChild(sv('circle', { cx: x1, cy: y1, r: 2.5 }));
      g.appendChild(sv('circle', { cx: x2, cy: y2, r: 3 }));
      svg.appendChild(g);
    });
    flowHl(f, f.contains(document.activeElement) ? document.activeElement : null);
  }
  // focus or point at a job: its edges and the jobs at their other ends light up, the rest step back
  function flowHl(f, n) {
    var k = n && n.closest ? (n.closest('[data-src]') || {}).dataset : null;
    k = k && k.src && k.src.indexOf('j:') === 0 ? k.src : null;
    f.querySelectorAll('.fl-hi').forEach(function (x) { x.classList.remove('fl-hi'); });
    var any = false;
    if (k) f.querySelectorAll('.fe').forEach(function (g) {
      var a = g.getAttribute('data-from'), b = g.getAttribute('data-to');
      if (a !== k && b !== k) return;
      any = true; g.classList.add('fl-hi');
      [a, b].forEach(function (s) { var m = f.querySelector('[data-src="' + cssq(s) + '"]'); if (m) m.classList.add('fl-hi'); });
    });
    f.classList.toggle('fl-hi-on', any);
  }
  function flipSnap(box) {
    var m = {};
    box.querySelectorAll('[data-flip]').forEach(function (n) { m[n.dataset.flip] = n.getBoundingClientRect(); });
    return m;
  }
  function flipPlay(box, before) {      // keyed by job id: a job that moved (its blocker finished) slides from where it was
    if (RM) return false;
    var moved = false;
    box.querySelectorAll('[data-flip]').forEach(function (n) {
      var a = before[n.dataset.flip];
      if (!a) return;
      var b = n.getBoundingClientRect(), dx = a.left - b.left, dy = a.top - b.top;
      if (Math.abs(dx) < 2 && Math.abs(dy) < 2) return;
      moved = true;
      n.style.transition = 'none';
      n.style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
      n.getBoundingClientRect();
      n.style.transition = 'transform .5s cubic-bezier(.2, .7, .2, 1)';
      n.style.transform = '';
      n.addEventListener('transitionend', function done() { n.style.transition = ''; n.removeEventListener('transitionend', done); });
    });
    return moved;
  }
  function flowBoard(s, jobs, run, parked, open) {
    var model = flowModel(s, jobs, run, parked);
    flowEdges = model.edges;
    var f = el('div', 'flow');
    var lanes = el('div', 'fl-lanes'), wait = el('div', 'fl-wait');
    model.groups.forEach(function (g, gi) {
      var sec = el('section', 'fl-w'), hid = 'fl-' + gi + '-' + g.key.replace(/[^a-z0-9-]/gi, '') + '-h';   // gi: two keys may strip alike
      sec.setAttribute('aria-labelledby', hid);
      var hd = el('h3', 'fl-wh fl-whx'); hd.id = hid;
      var paused = g.slots.filter(function (x) { return x.paused; }).length;
      hd.appendChild(dot(g.live ? 'run' : g.dead ? 'dead' : g.busy ? 'quiet' : 'idle'));
      hd.appendChild(el('span', 'fl-wn', wlabel(g.key)));
      hd.appendChild(el('span', 'fl-wc mono', g.lim != null ? g.busy + ' of ' + g.lim + ' busy' + (g.busy >= g.lim && g.lim ? ' · full' : '') + (paused ? ' · ' + paused + ' paused (rate limit)' : '')
                                                        : g.key === 'hub' ? 'runs queued jobs on its timer' : (g.busy ? g.busy + ' running' : 'nothing running') + ' · no slot report'));
      sec.appendChild(hd); sec.dataset.src = 'w:' + g.key;
      var ol = g.slots.length ? el('ol', 'fl-slots') : null;
      g.slots.forEach(function (x, i) {
        var li = el('li', 'fl-slot' + (x.j ? '' : x.paused ? ' paused' : ' free'));
        li.appendChild(el('span', 'fl-sn mono', String(i + 1))).setAttribute('aria-hidden', 'true');
        if (x.j) li.appendChild(runRow(x.j, x.j.id === open, jobs, run.concat(parked), model, i + 1));
        else { var fr = el('span', 'fl-free mono', 'slot ' + (i + 1) + (x.paused ? ' · paused (rate limit)' : ' · free')); li.appendChild(fr); }
        ol.appendChild(li);
      });
      if (ol) sec.appendChild(ol);
      lanes.appendChild(sec);
    });
    if (model.owner.length) {           // the owner as the last stop: what waits for the owner starts here
      var own = el('section', 'fl-w fl-own'); own.dataset.src = 'owner';
      var you = model.owner.filter(function (it) { return it.why.some(function (b) { return b.kind === 'owner'; }); }).length;
      var oh = el('h3', 'fl-wh fl-whx'); oh.id = 'fl-owner-h'; own.setAttribute('aria-labelledby', oh.id);
      oh.appendChild(dot(you ? 'need' : 'idle'));
      oh.appendChild(el('span', 'fl-wn', OWNER));
      oh.appendChild(el('span', 'fl-wc mono', (you ? you + ' held for you' : '') + (model.owner.length > you ? (you ? ' · ' : '') + (model.owner.length - you) + ' with a reviewer' : '')));
      own.appendChild(oh);
      lanes.appendChild(own);
    }
    var qh = el('h3', 'fl-qh');
    qh.appendChild(el('span', '', 'Waiting'));
    qh.appendChild(el('span', 'fl-wc mono', model.items.length ? model.items.length + (model.more ? ' shown · ' + model.more + ' more queued' : '') : 'nothing'));
    wait.appendChild(qh);
    if (model.items.length) {
      var q = el('ol', 'fl-q');
      q.setAttribute('aria-label', 'Jobs waiting, each with what it waits on');
      model.items.forEach(function (it) { q.appendChild(flowNode(it)); });
      wait.appendChild(q);
      if (model.more) wait.appendChild(el('p', 'fl-more muted mono', '+' + model.more + ' more queued · the full order is in Today › Next up'));
    } else wait.appendChild(el('p', 'muted fl-none', 'Nothing queued or waiting. A new job takes a free slot at once.'));
    var svg = sv('svg', { 'class': 'fl-edges', 'aria-hidden': 'true', focusable: 'false' });
    f.appendChild(svg); f.appendChild(lanes); f.appendChild(wait);
    ['focusin', 'mouseover'].forEach(function (ev) { f.addEventListener(ev, function (e) { flowHl(f, e.target); }); });
    f.addEventListener('focusout', function () { setTimeout(function () { flowHl(f, f.contains(document.activeElement) ? document.activeElement : null); }); });
    f.addEventListener('mouseleave', function () { flowHl(f, f.contains(document.activeElement) ? document.activeElement : null); });
    return f;
  }
  function runRow(j, isOpen, jobs, rows, model, slotNo) {
    var L = led(j), w = waitsOn(j, jobs, rows), hid = 'run-' + j.id + '-h', did = 'run-' + j.id + '-d', up = heldUp(model, j.id);
    var row = el('div', 'run' + (isOpen ? ' open' : '') + (L.k === 'run' ? ' is-live' : ''));
    row.setAttribute('role', 'group'); row.setAttribute('aria-labelledby', hid);
    row.dataset.job = j.id; row.dataset.flip = 'j-' + j.id; row.dataset.src = 'j:' + j.id;
    var hd = el('div', 'run-h');
    hd.appendChild(dot(L.k, 'Job ' + j.id + ' in slot ' + slotNo + ': ' + LEDWORD[L.k] + (L.t ? ', ' + L.t : '')));
    var h3 = el('h3', 'run-t'); h3.id = hid; h3.title = firstLine(j.goal);
    h3.appendChild(el('b', '', '#' + j.id)); h3.appendChild(document.createTextNode(' ' + firstLine(j.goal, 220)));
    hd.appendChild(h3);
    var bt = el('button', 'mini run-x', isOpen ? 'Less' : 'More');
    bt.type = 'button'; bt.dataset.k = 'x-' + j.id;
    bt.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    if (isOpen) bt.setAttribute('aria-controls', did);
    bt.setAttribute('aria-label', (isOpen ? 'Hide' : 'Show') + ' the full trace, gates and what waits on job ' + j.id);
    bt.addEventListener('click', function () { heroOpen = isOpen ? 0 : j.id; renderHero(); });
    hd.appendChild(bt);
    row.appendChild(hd);

    var meta = el('div', 'run-m mono');
    var rb = mbadge(j); if (rb) meta.appendChild(rb);         // hub 1.40
    if (up.length) {
      var ids = up.map(function (x) { return '#' + x.it.j.id; }).filter(function (v, i, a) { return a.indexOf(v) === i; });
      var ht = el('span', 'tag run-up', 'holds up ' + ids.join(' '));
      ht.title = up.map(function (x) { return edgeWords(x.it.j, x.b)[1]; }).join('\n');
      meta.appendChild(ht);
    }
    if (w.kids.length) meta.appendChild(el('span', 'tag', 'sub-jobs' + w.kids.map(function (n) { return ' #' + n; }).join('')));
    if (w.you.length) meta.appendChild(el('span', 'tag tag-job', 'waiting on you ' + w.you.map(function (n) { return '#' + n; }).join(' ')));
    // the thread goes last: it is the one that gets cut short on a phone
    [[j.skill, 'skill'], [j.claimed_ago_s != null ? mins(j.claimed_ago_s) : null, 'running'], [j.worker !== WORKER ? j.worker : null, 'worker'], [threadTag(j.thread_id), 'thread']].forEach(function (x) {
      if (!x[0]) return;
      var sp = el('span', 'run-mi' + (x[1] === 'thread' ? ' run-th' : ''), x[0]); sp.title = x[1] + ' ' + (x[1] === 'thread' ? threadTitle(j.thread_id) : x[0]);
      meta.appendChild(sp);
    });
    row.appendChild(meta);
    var st = el('p', 'run-s mono');
    st.appendChild(el('span', 'run-step', '▸ ' + (j.step || (j.hb_ago_s == null ? 'waiting for the first heartbeat' : 'no step reported yet'))));
    st.appendChild(el('small', '', (j.hb_ago_s != null ? 'beat ' + mins(j.hb_ago_s) + ' ago' : 'no beat yet') + (j.activity_ago_s != null ? ' · activity ' + mins(j.activity_ago_s) + ' ago' : '') +
                                   (L.k === 'dead' && L.t ? ' · ' + L.t : '')));
    row.appendChild(st);
    var gz = gauge(j);                 // hub 1.26: context gauge, one line
    if (gz) { row.appendChild(gz); row.classList.add('has-ctx'); }
    if (!isOpen) { row.appendChild(traceBox(j, false)); return row; }
    var d = el('div', 'run-d'); d.id = did;          // the open row: the full trace, what it holds up, its gates
    d.appendChild(traceBox(j, true));
    var cap = el('div', 'ecg-cap mono');
    cap.appendChild(el('span', '', 'one blip per heartbeat · tall = activity since the last beat (transcript or process work) · flat = no beat'));
    cap.appendChild(el('span', '', hist && hist.beats ? 'from the hub’s heartbeat history' : 'beats seen since this page opened (hub 1.5 keeps the history)'));
    d.appendChild(cap);
    var wf = waterfall(j, false, 'h');     // hub 1.26: the token waterfall, folded until opened (kept per job)
    if (wf) d.appendChild(wf);
    if (j.proc_alive != null) d.appendChild(el('p', 'muted run-pa mono', j.proc_alive ? 'process alive' : 'process gone'));
    if (j.attempt_note) d.appendChild(el('p', 'muted', j.attempt_note));   // hub 1.13: a retry, not a timed-out job
    if (j.api) d.appendChild(el('p', 'muted run-pa mono', apiLine(j.api, j.status)));   // hub 1.21
    d.appendChild(el('h4', 'sub-lbl', 'Holding up'));
    if (!up.length) d.appendChild(el('p', 'muted run-pa', 'Nothing waits on this job.'));
    else {
      var ul = el('ul', 'gates run-hold');
      up.forEach(function (x) {
        var li = el('li', 'ok');
        li.appendChild(dot(led(x.it.j).k));
        li.appendChild(el('span', '', '#' + x.it.j.id + ' ' + firstLine(x.it.j.goal, 70)));
        li.appendChild(el('span', 'gk', edgeWords(x.it.j, x.b)[0].replace(/^waits on #\d+ · /, '')));
        ul.appendChild(li);
      });
      d.appendChild(ul);
    }
    d.appendChild(el('h4', 'sub-lbl', 'Gates'));
    var gl = el('ul', 'gates');
    gates(j, jobs).forEach(function (g) {
      var li = el('li', g.open ? 'open' : 'ok');
      li.appendChild(dot(g.open ? 'need' : g.ok ? 'done' : 'idle', g.open ? 'open gate' : g.ok ? 'cleared' : 'not cleared'));
      li.appendChild(el('span', '', g.t)); li.appendChild(el('span', 'gk', g.k || ''));
      gl.appendChild(li);
    });
    d.appendChild(gl);
    row.appendChild(d);
    return row;
  }
  var heroOpen = null;     // the row the owner opened (job id), 0 once they closed it; null: the newest claim is open on a wide screen
  var WIDE = window.matchMedia ? window.matchMedia('(min-width: 1100px)') : { matches: true };
  function renderHero() {
    var s = last && last.hub, body = $('#hero-body'), jobs = allJobs();
    // keep focus across the 12 s re-render, and where every job's box was (the flow slides the ones that moved)
    var ae = document.activeElement, focusK = body.contains(ae) && ae.dataset ? ae.dataset.k : null, before = flipSnap(body);
    traces = [];
    // the jobs on a worker slot (newest claim first: the one open on a wide screen), then jobs parked on their sub-jobs
    var run = ((s && s.running) || []).slice().sort(function (a, b) { return (ts(b.claimed_at) || 0) - (ts(a.claimed_at) || 0) || b.id - a.id; });
    var ids = {}; run.forEach(function (j) { ids[j.id] = 1; });
    var parked = jobs.filter(function (j) { return j.status === 'waiting' && !ids[j.id]; }).sort(function (a, b) { return b.id - a.id; });
    var rows = run.concat(parked);
    layoutState('idle', !rows.length);     // layout state (Running stays the full-width first row in every state)
    clear(body);
    if (!rows.length) {
      body.dataset.job = 'none';
      var idle = el('div', 'hero-idle'), top = el('div', 'hero-top');
      var n = el('p', 'hero-num'); n.appendChild(el('span', '', '#')); n.appendChild(document.createTextNode('—')); top.appendChild(n);
      var tx = el('div'); tx.appendChild(el('p', 'hero-title', s ? 'Nothing running' : 'Hub unreachable'));
      var lastDone = jobs.filter(function (x) { return x.status === 'done'; }).sort(function (a, b) { return (ts(b.updated) || 0) - (ts(a.updated) || 0); })[0];
      if (lastDone) tx.appendChild(el('div', 'hero-meta', 'last finished: #' + lastDone.id + ' ' + firstLine(lastDone.goal, 80) + ' · ' + hhmm(ts(lastDone.updated))));
      top.appendChild(tx); idle.appendChild(top);
      // Next up uses, so the top of the page keeps its weight between 0 and N jobs
      if (s) {
        var nq = queuedTotal(s), nxt = nextUp(s).slice(0, 3), nb = el('div', 'hero-next');
        nb.appendChild(el('h3', 'sub-lbl', nq ? 'Next up · ' + nq + ' queued' : 'Next up'));
        if (!nxt.length) nb.appendChild(el('p', 'muted', nq ? nq + ' queued, not in this snapshot (job ledger).' : 'Nothing queued.'));
        else {
          var ol = el('ol', 'nx');
          nxt.forEach(function (x) { ol.appendChild(nextLi(x)); });
          nb.appendChild(ol);
        }
        idle.appendChild(nb);
      }
      body.appendChild(idle);
      var fz = s && freeSlots(s); if (fz) body.appendChild(fz);
      return;
    }
    body.dataset.job = rows.map(function (j) { return j.id; }).join(' ');
    var shown = function (id) { return run.some(function (j) { return j.id === id; }); };
    var open = heroOpen === 0 || (heroOpen != null && shown(heroOpen)) ? heroOpen : WIDE.matches && run.length ? run[0].id : 0;
    body.appendChild(flowBoard(s, jobs, run, parked, open));
    drawEcg();
    if (focusK) { var f = body.querySelector('[data-k="' + focusK + '"]'); if (f) f.focus({ preventScroll: true }); }
    var fl = body.querySelector('.flow'), moved = flipPlay(body, before);
    if (moved) {          // the edges wait for the boxes to land, then draw where they are
      fl.classList.add('settle');
      clearTimeout(flowSettle);
      flowSettle = setTimeout(function () { drawFlow(); var g = $('#hero-body .flow'); if (g) g.classList.remove('settle'); }, 520);
    }
    drawFlow();
    if (!flowRO && window.ResizeObserver) {
      var pend = 0;
      flowRO = new ResizeObserver(function () { if (!pend) pend = requestAnimationFrame(function () { pend = 0; drawFlow(); }); });
      flowRO.observe(body);
    }
  }

  /* ---------------------------------------------------------------- slot ring */
  function arc(cx, cy, r, a0, a1) {
    var p = function (a) { return [cx + r * Math.cos(a), cy + r * Math.sin(a)]; }, s = p(a0), e = p(a1);
    return 'M' + s[0].toFixed(2) + ',' + s[1].toFixed(2) + ' A' + r + ',' + r + ' 0 ' + (a1 - a0 > Math.PI ? 1 : 0) + ' 1 ' + e[0].toFixed(2) + ',' + e[1].toFixed(2);
  }
  /*
     is the worker's own report (workers[].local_models.selfhosted: up, why, tag); a worker that never reported it
     (an older hub_worker.py) shows "not reported". Left out when there is neither a report nor a local job. */
  /*
     (workers[].local_perf.selfhosted: tok_s, ctx, source, measured), as text for el() (textContent: never markup).
     Numbers only: anything that is not a finite number in range is left out; '' when there is nothing to show. */
  function oblPerf(w) {
    var p = w && w.local_perf && w.local_perf.selfhosted, out = [];
    if (!p) return '';
    var t = Number(p.tok_s), c = Number(p.ctx);
    if (p.tok_s != null && isFinite(t) && t >= 0 && t <= 100000) out.push((t >= 100 ? t.toFixed(0) : t.toFixed(1)) + ' tok/s');
    if (p.ctx != null && isFinite(c) && c >= 1 && c <= 16777216) out.push((c >= 1024 ? Math.round(c / 1024) + 'k' : String(Math.round(c))) + ' ctx');
    return out.join(' · ');
  }
  function oblLane(w, s) {
    var lm = w && w.local_models && w.local_models.selfhosted;
    var run = ((s && s.running) || []).filter(function (j) { return mfam(j) === 'selfhosted'; });
    var q = ((s && s.queued) || []).filter(function (j) { return mfam(j) === 'selfhosted'; });
    if (!lm && !run.length && !q.length) return null;
    var p = el('p', 'obl-lane'), k = !lm ? 'idle' : !lm.up ? 'dead' : run.length ? 'run' : 'done';
    p.appendChild(dot(k, !lm ? 'Selfhosted: not reported' : lm.up ? 'Selfhosted up' : 'Selfhosted offline'));
    p.appendChild(el('span', 'mdl mdl-selfhosted', 'Selfhosted'));
    var t = !lm ? 'not reported (worker update)' : !lm.up ? 'offline: ' + (lm.why || 'no reason given')
      : run.length ? 'running ' + run.map(function (j) { return '#' + j.id; }).join(' ') : 'up · idle';
    if (q.length) p.appendChild(el('span', 'mono muted obl-q', q.length + ' queued'));
    var tx = el('span', 'mono obl-t', t); tx.title = t; p.appendChild(tx);    // one line: the full reason in the title
    var beat = lm ? ts(lm.at) : null, perf = oblPerf(w), pf = w && w.local_perf && w.local_perf.selfhosted;
    // hub 1.41: the last tokens/s and context size next to the heartbeat of the model report
    var hb = (perf ? perf : '') + (beat != null ? (perf ? ' · ' : '') + 'heartbeat ' + mins(Math.max(0, nowS() - beat)) + ' ago' : '');
    if (hb) {
      var hx = el('span', 'mono muted obl-hb', hb);
      hx.title = hb + (pf && pf.source ? ' · speed: ' + pf.source + (pf.measured ? ' · measured ' + hhmm(ts(pf.measured)) : '') : '');   // the full line when cut
      p.appendChild(hx);
    }
    if (lm && lm.tag) p.title = lm.tag;
    return p;
  }
  function renderSlots() {
    var w = worker(), s = last && last.hub, svg = clear($('#ring')), info = clear($('#worker-info'));
    var sl = w && w.slots, real = sl ? Math.max(1, sl.total || 1) : 1, total = sl ? real : 3;
    var busyIds = sl ? (sl.jobs || []) : ((s && s.running) || []).filter(function (j) { return j.worker === WORKER; }).map(function (j) { return j.id; });
    var cap = sl ? (sl.limit || sl.total) : 1, gap = 0.07, seg = (2 * Math.PI) / total;
    for (var i = 0; i < total; i++) {
      var a0 = -Math.PI / 2 + i * seg + gap / 2, a1 = a0 + seg - gap, future = i >= real, busy = !future && i < busyIds.length;
      var d = arc(70, 70, 56, a0, a1);
      if (future) { svg.appendChild(sv('path', { 'class': 'bay b-future-fill', d: d })); svg.appendChild(svTitle(sv('path', { 'class': 'bay b-future', d: d }), 'bay ' + (i + 1) + ': not open')); }
      else svg.appendChild(svTitle(sv('path', { 'class': 'bay ' + (busy ? 'b-busy' : 'b-idle'), d: d }), 'bay ' + (i + 1) + ': ' + (busy ? 'job #' + busyIds[i] : i >= cap ? 'paused (rate limit)' : 'free')));
    }
    svg.appendChild(sv('text', { 'class': 'rn', x: 70, y: 78 }, busyIds.length + '/' + (sl ? cap : 1)));
    svg.appendChild(sv('text', { 'class': 'rl', x: 70, y: 96 }, 'busy'));
    svg.setAttribute('aria-label', 'Worker slots: ' + busyIds.length + ' of ' + (sl ? cap : 1) + ' busy');
    var p = el('p'), fresh = w && w.seen_ago_s != null && w.seen_ago_s < 300;
    p.appendChild(dot(!w ? 'idle' : fresh ? 'run' : 'dead', !w ? 'worker never seen' : fresh ? 'worker alive' : 'worker silent'));
    p.appendChild(el('b', '', WORKER));
    p.appendChild(el('span', 'mono', w && w.seen_ago_s != null ? 'seen ' + mins(w.seen_ago_s) + ' ago' : 'never seen'));
    info.appendChild(p);
    if (w && w.claude_ready != null) info.appendChild(el('p', '', w.claude_ready ? 'Claude Code signed in' : 'Claude Code SIGNED OUT'));
    info.appendChild(el('p', 'mono', w && w.cc_version ? 'Claude Code ' + w.cc_version : 'Claude Code version: not reported yet (worker update)'));
    if (w && w.api && w.api.path) info.appendChild(el('p', 'mono', w.api.path === 'credit'      // hub 1.21
      ? 'jobs on API credit · ' + money(w.api.spent_usd) + ' of ' + money(w.api.stop_usd) + ' stop' + (w.api.reserved_usd ? ' · ' + money(w.api.reserved_usd) + ' reserved' : '')
      : 'jobs on subscription: ' + (w.api.why || 'no reason given')));
    if (busyIds.length) info.appendChild(el('p', 'mono', busyIds.map(function (n) { return '#' + n; }).join(' ')));
    var ob = clear($('#obl-slot')), ol = oblLane(w, s);        // hub 1.40: full width under the ring, one line
    if (ol) ob.appendChild(ol);
    ob.hidden = !ol;
    if (sl && sl.limited_for_s) info.appendChild(el('span', 'tag tag-bad', 'rate limited: 1 of ' + sl.total + ' for ' + mins(sl.limited_for_s)));
    if (!sl) info.appendChild(el('span', 'note', 'Dashed bays open when the worker reports parallel slots.'));
  }

  /* ---------------------------------------------------------------- API credit (hub 1.22)
     Under Limits: the hub's credit ledger (summary `credit`). What is left of the Claude Console credit since the
     last Console reading (the console agent, evals and the worker PC's jobs all spend it), the expiry countdown, the
     daily pace the console follows, today's spend by spender, which path the worker PC's jobs take now and why, the
     hub's credit_first switch and a folded form to post a new reading. The hub validates every value again. */
  var credErr = '', credBusy = false, credAsked = false;
  function dhm(s) {                   // a countdown: 9d 6h, 5h 20m, 12m
    s = Math.max(0, Math.round(s));
    var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + m + 'm' : m + 'm';
  }
  // CRED_MS: the panel's hub_call stops at 8 s (+4 s connect), so this only fires when PHP itself is stuck.
  var CRED_MS = 25000;
  function credSend(body) {
    if (credBusy) return;
    credBusy = true; pending++;
    $('#cred-sw').setAttribute('aria-disabled', 'true'); $('#cred-post').setAttribute('aria-disabled', 'true');
    credErr = ''; setT($('#cred-err'), ''); setT($('#cred-note'), body.first != null ? 'Switching…' : 'Posting the reading…'); setCls($('#cred-note'), 'cred-note');
    api('POST', 'credit', body, CRED_MS).then(function (r) {
      pending--; credBusy = false;
      $('#cred-sw').removeAttribute('aria-disabled'); $('#cred-post').removeAttribute('aria-disabled');
      if (!r.ok) {
        // only in #cred-note (outside the details, which may be folded); credErr stays for the form's own checks
        var sw = body.first != null, msg = r.timeout
          ? (sw ? 'No answer in ' + CRED_MS / 1000 + ' s: Credit first may have switched. Reload to see which way it is set.'
                : 'No answer in ' + CRED_MS / 1000 + ' s: the reading may have saved. Reload before you post it again.')
          : (sw ? 'Credit first not switched: ' : 'Reading not posted: ') + (r.error || 'could not change it');
        renderCredit(); hold(ERR_HOLD);
        setT($('#cred-note'), msg); setCls($('#cred-note'), 'cred-note bad');
        return;
      }
      credErr = ''; setT($('#cred-note'), '');   // renderCredit sets the note again unless a hold keeps it from drawing
      if (body.balance != null) { $('#cred-bal').value = ''; $('#cred-exp').value = ''; $('#cred-nxt').value = ''; $('#cred-read').open = false; }
      if (last && last.hub && r.credit) last.hub.credit = r.credit;
      if (last && last.hub && r.console) last.hub.console = r.console;
      renderCredit(); renderConsoleAgent();
    });
  }
  var CRED_K = 'pwhub.credit.more', credOpen = false;     // the details fold: shut by default, kept in localStorage
  try { credOpen = localStorage.getItem(CRED_K) === '1'; } catch (e) { /* storage blocked: starts shut */ }
  function setCredOpen(o) {
    credOpen = o;
    $('#credit-card').classList.toggle('more-open', o);
    $('#cred-more').setAttribute('aria-expanded', o ? 'true' : 'false');
    setT($('#cred-more'), o ? 'Less' : 'More');
    setA($('#cred-more'), 'aria-label', (o ? 'Fewer ' : 'More ') + (credView === 'sub' ? 'subscription' : 'API credit') + ' details');
  }
  if (MOD.console && $('#credit-card')) {
    setCredOpen(credOpen);
    $('#cred-more').addEventListener('click', function () {
      setCredOpen(!credOpen);
      try { localStorage.setItem(CRED_K, credOpen ? '1' : '0'); } catch (e) { /* not kept */ }
    });
    $('#cred-post').addEventListener('click', function () {
      var b = $('#cred-bal').value, v = Number(b);
      if (b === '' || !(v >= 0 && v <= 10000)) { credErr = 'the balance is 0 to 10000 dollars'; setT($('#cred-err'), credErr); return; }
      credSend({ balance: v, expires: $('#cred-exp').value.trim(), next_grant: $('#cred-nxt').value.trim() });
    });
  }
  // hub 1.34: the same card, turned over. What the worker PC's jobs ran on the Claude subscription (summary
  // limits.worker.by_path: jobs, job-hours and tokens per period, by each job's latest run) and the rate-limit hits.
  // What the plan has left is not reported by Claude Code to a headless worker: the card says so and estimates nothing.
  var CREDV_K = 'pwhub.credit.view', credView = 'credit';
  try { if (localStorage.getItem(CREDV_K) === 'sub') credView = 'sub'; } catch (e) { /* storage blocked: the credit side */ }
  function setCredView(v) {
    credView = v;
    var sub = v === 'sub', b = $('#cred-view');
    $('#credit-card').classList.toggle('view-sub', sub);
    setT($('#cred-h'), sub ? 'Subscription' : 'API credit');
    setT(b, sub ? 'API credit' : 'Subscription');
    setA(b, 'aria-label', sub ? 'Show the API credit' : 'Show the subscription use');
    setA($('#cred-more'), 'aria-label', (credOpen ? 'Fewer ' : 'More ') + (sub ? 'subscription' : 'API credit') + ' details');
  }
  if (MOD.console && $('#cred-view')) {
    setCredView(credView);
    $('#cred-view').addEventListener('click', function () {
      setCredView(credView === 'sub' ? 'credit' : 'sub');
      try { localStorage.setItem(CREDV_K, credView); } catch (e) { /* not kept */ }
      renderCredit();
    });
  }
  function renderSubscription(s, dl) {
    var L = s && s.limits, W = L && L.worker, B = W && W.by_path, S = B && B.subscription, C = s && s.credit;
    var left = $('#cred-left'), of = $('#cred-of'), m = $('#cred-m'), f = $('#cred-f');
    $('#cred-sw').hidden = true; setT($('#cred-st'), ''); setT($('#cred-note'), ''); setCls($('#cred-note'), 'cred-note');
    setCls(m, 'meter m-ok'); setA(m, 'aria-label', 'Share of this week\u2019s job-hours that ran on the subscription');
    if (!S) {
      setT(left, s ? 'Needs ' + BRAND + ' 1.34' : 'hub unreachable'); setT(of, ''); setT($('#cred-sum'), '');
      f.style.width = '0%'; m.removeAttribute('aria-valuemax'); m.removeAttribute('aria-valuenow'); setA(m, 'aria-valuetext', 'no data'); return;
    }
    function row(k, v, cls) { dl.appendChild(el('dt', '', k)); dl.appendChild(el('dd', cls || 'mono', v)); }
    function jobs(n) { return (n || 0) + (n === 1 ? ' job' : ' jobs'); }
    function line(o, p) {
      var t = (o.tokens && o.tokens[p]) || [0, 0, 0];
      return jobs(o.jobs[p]) + ' · ' + hrs(o.hours[p]) + (t[0] + t[1] + t[2] ? ' · ' + kfmt(t[0] + t[2]) + ' tokens + ' + kfmt(t[1]) + ' cached' : '');
    }
    var tot = Number((W.job_hours && W.job_hours.week) || 0), mine = Number(S.hours.week || 0), p = tot > 0 ? Math.min(1, mine / tot) : 0;
    setT(left, hrs(mine) + ' this week');
    setT(of, jobs(S.jobs.week) + ' on the subscription · weeks from Mon');
    f.style.width = Math.round(p * 1000) / 10 + '%';
    setA(m, 'aria-valuemax', 100); setA(m, 'aria-valuenow', Math.round(p * 100));
    setA(m, 'aria-valuetext', Math.round(p * 100) + '% of this week\u2019s ' + hrs(tot) + ' ran on the subscription');
    row('Today', line(S, 'day'));
    row('This week', line(S, 'week'));
    row('This month', line(S, 'month'));
    row('On credit', 'week ' + line(B.credit, 'week'), 'mono muted');
    if (B.unknown && B.unknown.jobs.month) row('No report', 'month ' + line(B.unknown, 'month'), 'mono muted');
    var H = W.rate_limit_hits || {};
    row('Rate limits', 'today ' + (H.day || 0) + ' · week ' + (H.week || 0) + ' · month ' + (H.month || 0), 'mono' + (H.day ? ' warn' : ''));
    if (W.limited_until) row('Back-off', '1 slot until ' + whenTxt(W.limited_until), 'mono warn');
    else if (W.last_hit) row('Last hit', whenTxt(W.last_hit) + (W.back_off_cleared ? ' · back-off ended ' + whenTxt(W.back_off_cleared) : ''));
    var w = C && C.worker;
    if (w && w.path) row('Jobs on', w.path === 'credit' ? 'API credit' : 'subscription: ' + (w.why || 'no reason given'), 'mono' + (w.path === 'credit' ? '' : ' warn'));
    row('Plan left', W.subscription_note || 'not reported by Claude Code', 'mono muted');
    var sum = [Math.round(p * 100) + '% of the week\u2019s job-hours'];
    if (H.week) sum.push(H.week + (H.week === 1 ? ' rate-limit hit' : ' rate-limit hits'));
    if (w && w.path) sum.push(w.path === 'credit' ? 'jobs on credit now' : 'jobs on subscription now');
    setT($('#cred-sum'), sum.join(' · '));
  }
  function renderCredit() {
    var card = $('#credit-card');
    if (!card || !MOD.console) return;
    if (pending > 0 || Date.now() < holdUntil) { setT($('#cred-err'), credErr); return; }   // a switch error stays in #cred-note while held
    var s = last && last.hub, C = s && s.credit, dl = clear($('#cred-dl')), sw = $('#cred-sw');
    var left = $('#cred-left'), of = $('#cred-of'), st = $('#cred-st'), note = $('#cred-note'), m = $('#cred-m'), f = $('#cred-f');
    setT($('#cred-err'), credErr);
    if (credView === 'sub') { renderSubscription(s, dl); return; }
    setA(m, 'aria-label', 'API credit spent since the Console reading');
    if (!C) {
      setT(left, s ? 'Needs ' + BRAND + ' 1.22' : 'hub unreachable'); setT(of, ''); setT(st, ''); setT(note, ''); setT($('#cred-sum'), '');
      sw.hidden = true; f.style.width = '0%';
      m.removeAttribute('aria-valuemax'); m.removeAttribute('aria-valuenow'); setA(m, 'aria-valuetext', 'no data'); return;
    }
    function row(k, v, cls) { dl.appendChild(el('dt', '', k)); dl.appendChild(el('dd', cls || 'mono', v)); }
    var on = !!C.credit_first;
    sw.hidden = false;
    setT(sw, on ? 'Credit first: on' : 'Credit first: off');
    setA(sw, 'aria-pressed', on ? 'true' : 'false');
    setA(sw, 'aria-label', (on ? 'Turn off' : 'Turn on') + ' credit first (the worker PC jobs on the API credit)');
    sw.onclick = function () { if (!credBusy) credSend({ first: !on }); };
    var state = C.state || 'no_reading';
    // ok: the numbers say it; exhausted (1.28): the API refused a call for credit, the note says when and what runs now
    var STW = { ok: '', spent: 'down to the reserve', expired: 'expired', no_reading: 'no reading', exhausted: 'exhausted: jobs on subscription' };
    setT(st, Object.prototype.hasOwnProperty.call(STW, state) ? STW[state] : state);
    setCls(st, 'cred-st mono' + (state === 'ok' ? '' : ' bad'));
    if (C.left_usd == null || C.balance_usd == null) {
      setT(left, 'no reading'); setT(of, 'post the Console balance below');
      f.style.width = '0%'; setCls(m, 'meter m-ok'); setA(m, 'aria-valuetext', 'no reading');
      m.removeAttribute('aria-valuemax'); m.removeAttribute('aria-valuenow');
    } else {
      setT(left, money(C.left_usd) + ' left');
      setT(of, 'of ' + money(C.balance_usd) + (C.balance_at ? ' read ' + whenTxt(C.balance_at) : '') + ' · ' + money(C.reserve_usd) + ' kept');
      var bal = Number(C.balance_usd || 0), used = Math.max(0, bal - Number(C.left_usd || 0)), p = bal > 0 ? used / bal : 1;
      var k = state === 'ok' ? (p >= 0.9 ? 'warn' : 'ok') : 'bad';
      f.style.width = Math.min(100, Math.round(p * 1000) / 10) + '%';
      setCls(m, 'meter m-' + k); setA(m, 'aria-valuemax', bal); setA(m, 'aria-valuenow', Math.min(used, bal));
      setA(m, 'aria-valuetext', money(used) + ' spent of ' + money(bal) + ', ' + money(C.left_usd) + ' left');
    }
    var ex = ts(C.expires_at);
    if (ex != null) row('Expires', (ex > nowS() ? 'in ' + dhm(ex - nowS()) + ' · ' : 'passed · ') + whenTxt(C.expires_at), 'mono' + (ex > nowS() ? '' : ' bad'));
    if (C.pace_usd_day != null) row('Pace', money(C.pace_usd_day) + '/day · ' + money(C.pace_left_today_usd) + ' left today');
    var T = C.today || {};
    row('Today', 'console ' + money(T.console) + ' · evals ' + money(T.evals) + ' · worker-api ' + money(T.worker_api));
    if (C.worker_unseen_usd) row('Not yet itemised', money(C.worker_unseen_usd) + ' worker-api from ' + WORKER + "'s own ledger (counted)", 'mono muted');
    var cc = C.console_cap;
    if (cc) row('Console cap', money(cc.cap_usd) + '/day' + (cc.why && cc.why !== 'console_daily_usd' ? ' · ' + cc.why : ' · its own setting'));
    var w = C.worker;
    if (w && w.path) row('Jobs on', w.path === 'credit' ? 'API credit' : 'subscription: ' + (w.why || 'no reason given'), 'mono' + (w.path === 'credit' ? '' : ' warn'));
    else row('Jobs on', 'no report from ' + WORKER + ' yet', 'mono muted');
    // the worker's local stop is CUMULATIVE since its window (api_since), not daily; past it, jobs go to the subscription
    if (w && w.spent_usd != null && w.stop_usd != null) row('Worker stop', money(w.spent_usd) + ' of ' + money(w.stop_usd) + ' since ' +
      (w.window_at ? String(w.window_at).slice(0, 10) : 'its start') + ' (cumulative, not daily)', 'mono' + (w.spent_usd >= 0.9 * w.stop_usd ? ' warn' : ''));
    if (C.next_grant_at) row('Next grant', whenTxt(C.next_grant_at) + (C.monthly_usd ? ' · ' + money(C.monthly_usd) + '/month' : ''));
    // the folded line: the expiry, the pace and the jobs' path (the rows above, in one line)
    var sum = [];
    if (ex != null) sum.push(ex > nowS() ? 'expires in ' + dhm(ex - nowS()) : 'expired');
    if (C.pace_usd_day != null && state === 'ok') sum.push(money(C.pace_usd_day) + '/day');
    if (w && w.path) sum.push(w.path === 'credit' ? 'jobs on credit' : 'jobs on subscription');
    setT($('#cred-sum'), sum.join(' · '));
    setT(note, C.note || '');
    setCls(note, 'cred-note' + (C.note ? ' bad' : ''));
    if (C.note && state !== 'ok' && !credAsked) { credAsked = true; setCredOpen(true); $('#cred-read').open = true; }    // once: a closed form stays closed
  }

  /* ---------------------------------------------------------------- limits (hub 1.18)
     Under Slots: today, this week and this month against each limit, from the summary's `limits` (one pass over the
     hub's events, cached for the 12 s refresh). Days are the owner's (owner.timezone, the console budget day), weeks
     start Monday. The approver and advisor caps are rolling 24 h, so their bar shows the rolling count and says so.
     Claude subscription usage is not reported by Claude Code to a headless worker: the card says so, never guesses.
     Phone: behind its own "More" button, kept in localStorage; from 600px the button is hidden and the table shows. */
  var LIM_K = 'pwhub.limits.more', limOpen = false;
  try { limOpen = localStorage.getItem(LIM_K) === '1'; } catch (e) { /* storage blocked: starts shut */ }
  function setLimOpen(o) {
    limOpen = o;
    $('#limits-card').classList.toggle('more-open', o);
    $('#lim-more').setAttribute('aria-expanded', o ? 'true' : 'false');
  }
  setLimOpen(limOpen);
  $('#lim-more').addEventListener('click', function () {
    setLimOpen(!limOpen);
    try { localStorage.setItem(LIM_K, limOpen ? '1' : '0'); } catch (e) { /* not kept */ }
    renderLimits();
  });
  var WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], MO = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function dayTxt(t) { var d = new Date((t - skew) * 1000); return WD[d.getDay()] + ' ' + MO[d.getMonth()] + ' ' + d.getDate(); }
  function whenTxt(iso) {           // within a day: 14:30; else Mon Nov 16 14:30
    var t = ts(iso); if (t == null) return '';
    return Math.abs(t - nowS()) < 20 * 3600 ? hhmm(t) : dayTxt(t) + ' ' + hhmm(t);
  }
  function hrs(v) { v = Number(v || 0); return (v >= 10 ? v.toFixed(0) : v.toFixed(1)) + 'h'; }
  function renderLimits() {
    var s = last && last.hub, L = s && s.limits, body = clear($('#lim-t')), foot = $('#lim-foot'), btn = $('#lim-more');
    if (!L) {
      var tr0 = el('tr'), td0 = el('td', 'muted', s ? 'Needs ' + BRAND + ' 1.18' : 'hub unreachable');
      td0.colSpan = 4; tr0.appendChild(td0); body.appendChild(tr0);
      setT(foot, ''); setT($('#lim-tz'), ''); setT(btn, limOpen ? 'Less' : 'More: limits'); return;
    }
    var P3 = ['day', 'week', 'month'];
    function row(name, vals, fmt, cls, sub) {
      var tr = el('tr', cls || ''), th = el('th', 'ln', name);
      th.scope = 'row';
      if (sub) th.appendChild(el('small', '', sub));
      tr.appendChild(th);
      P3.forEach(function (p) { tr.appendChild(el('td', 'n', vals ? fmt(vals[p]) : '–')); });
      body.appendChild(tr); return tr;
    }
    function cap(v, max, text, label) {   // a bar under the row: colour by how near the cap (as the Today tiles)
      var tr = el('tr', 'lc'), td = el('td'); td.colSpan = 4;
      var w = el('div', 'lim-cap');
      if (max != null) {
        v = Number(v || 0); max = Number(max || 0);
        var p = max > 0 ? v / max : v > 0 ? 1 : 0, k = p >= 1 ? 'bad' : p >= 0.8 ? 'warn' : 'ok';
        var m = el('div', 'meter m-' + k), f = el('span', 'meter-f');
        f.style.width = Math.min(100, Math.round(p * 1000) / 10) + '%';
        m.setAttribute('role', 'meter'); m.setAttribute('aria-valuemin', '0'); m.setAttribute('aria-valuemax', String(max));
        m.setAttribute('aria-valuenow', String(Math.min(v, max || v))); m.setAttribute('aria-label', label);
        m.setAttribute('aria-valuetext', text + (k === 'bad' ? ', at the cap' : k === 'warn' ? ', near the cap' : ''));
        m.appendChild(f); w.appendChild(m);
      }
      w.appendChild(el('span', 'lim-ct' + (max != null && Number(v) >= Number(max) && max > 0 ? ' bad' : ''), text));
      td.appendChild(w); tr.appendChild(td); body.appendChild(tr);
    }
    var dayEnd = ts(L.periods && L.periods.day && L.periods.day.resets);
    var c = L.console;
    if (c && MOD.console) {
      row('Console API', c.usd, money, 'lg');
      if (c.eval_usd && MOD.evals) row('of which evals', c.eval_usd, money, 'lsub');
      cap(c.usd && c.usd.day, c.cap_day_usd, money(c.usd && c.usd.day) + ' of ' + money(c.cap_day_usd) + ' a day' +
          (c.eval_cap_day_usd != null && MOD.evals ? ' · evals cap ' + money(c.eval_cap_day_usd) : ''),
          'Console API spend today against the daily budget');
    }
    [['Auto-approvals', L.approver, 'approvals'], ['Auto-answers', L.advisor, 'answers']].forEach(function (x) {
      var a = x[1]; if (!a) return;
      row(x[0], a, function (v) { return String(v || 0); }, 'lg');
      cap(a.rolling_24h, a.cap, a.rolling_24h + ' of ' + a.cap + ' · rolling 24 h' + (a.frees_at ? ' · one frees ' + whenTxt(a.frees_at) : ''),
          x[0] + ' in the last 24 hours against the cap');
    });
    var J = L.jobs;
    if (J) {
      var pick = function (k) { var o = {}; P3.forEach(function (p) { o[p] = J[p] && J[p][k]; }); return o; };
      var n = function (v) { return String(v || 0); };
      row('Jobs started', pick('started'), n, 'lg');
      row('done', pick('done'), n, 'lsub');
      row('failed', pick('failed'), n, 'lsub lfail');
    }
    var W = L.worker;
    if (W && !(MOD.console && $('#credit-card') && W.by_path)) {     // 1.34: with the credit card, its Subscription side has these
      row('Claude Code', W.job_hours, hrs, 'lg', 'job-hours on ' + (W.name || WORKER));
      row('rate-limit hits', W.rate_limit_hits, function (v) { return String(v || 0); }, 'lsub');
      var bits = [];
      if (W.limited_until) bits.push('1 slot until ' + whenTxt(W.limited_until));
      else if (W.back_off_cleared) bits.push('last back-off ended ' + whenTxt(W.back_off_cleared));
      else if (W.last_hit) bits.push('last hit ' + whenTxt(W.last_hit));
      cap(null, null, 'Subscription usage: ' + (W.subscription_note || 'not reported by Claude Code') + (bits.length ? ' · ' + bits.join(' · ') : ''), '');
    }
    var wk = ts(L.periods && L.periods.week && L.periods.week.resets), mo = ts(L.periods && L.periods.month && L.periods.month.resets);
    var zn = L.tz || '';
    try {        // the zone's generic name ("local" for a US west-coast hub), else the IANA id as it is
      var zp = new Intl.DateTimeFormat('en-US', { timeZone: zn, timeZoneName: 'longGeneric' }).formatToParts(new Date());
      for (var zi = 0; zi < zp.length; zi++) if (zp[zi].type === 'timeZoneName') zn = zp[zi].value.replace(/ Time$/, '');
    } catch (e) { /* unknown zone or old browser */ }
    setT($('#lim-tz'), zn + ' · weeks from Mon');
    setA($('#lim-tz'), 'title', 'Days in ' + (L.tz || 'the hub\u2019s zone') + ', the console budget day');
    setT(foot, 'Resets: day ' + (dayEnd ? hhmm(dayEnd) : '–') + ' · week ' + (wk ? dayTxt(wk) : '–') + ' · month ' + (mo ? dayTxt(mo) : '–'));
    // the phone's folded line: the numbers nearest a cap
    var sum = [];
    if (c && MOD.console) sum.push(money(c.usd && c.usd.day) + ' of ' + money(c.cap_day_usd));
    if (L.approver) sum.push('approvals ' + L.approver.rolling_24h + '/' + L.approver.cap);
    if (J && J.day) sum.push((J.day.started || 0) + ' jobs today');
    setT(btn, limOpen ? 'Less' : 'More · ' + sum.join(' · '));
    renderLimTokens(L);
    renderFuse();
  }
  /* hub 1.37, the token fuse settings (hub settings token_fuse_soft / token_fuse_hard / autocompact_tokens), under the
     Now running board. Built once; only the summary line and fields the owner is not editing follow the hub. */
  var fuseForm = null, fuseDirty = false;
  function renderFuse() {
    var box = $('#fuse-box'), F = last && last.hub && last.hub.context && last.hub.context.fuse;
    if (!box) return;
    box.hidden = !F;
    if (!F) return;
    if (!fuseForm) {
      var dt = el('details', 'unf-set'), sm = el('summary'), f = el('form', 'unf-form'), res = el('p', 'res');
      res.setAttribute('role', 'status');
      dt.appendChild(sm);
      [['Wrap-up line (tokens)', 'fz-soft', 100000, 1e9], ['Stop line (tokens)', 'fz-hard', 100000, 1e9],
       ['Compact at (tokens, 0 = Claude Code decides)', 'fz-ac', 0, 1000000]].forEach(function (x) {
        var l = el('label', 'unf-f', x[0]), i = el('input'); i.type = 'number'; i.id = x[1]; i.min = x[2]; i.max = x[3]; i.step = 1000;
        i.required = true; l.appendChild(i); f.appendChild(l);
      });
      var b = el('button', 'ok', 'Save'); b.type = 'submit'; f.appendChild(b);
      f.addEventListener('input', function () { fuseDirty = true; });
      f.addEventListener('submit', function (e) {
        e.preventDefault();
        b.disabled = true; pending++; res.textContent = 'Saving…'; res.className = 'res';
        api('POST', 'fuse', { soft: $('#fz-soft').value, hard: $('#fz-hard').value, compact: $('#fz-ac').value }).then(function (r) {
          pending--; b.disabled = false;
          if (!r.ok) { res.textContent = 'Not saved: ' + (r.error || 'unknown error'); res.className = 'res bad'; return; }
          fuseDirty = false; res.textContent = 'Saved.';
          if (last && last.hub && r.context) last.hub.context = r.context;
          renderFuse();
        });
      });
      dt.appendChild(f); dt.appendChild(res);
      dt.appendChild(el('p', 'muted unf-note', 'Tokens of one job session (input, cache and output, sub-agents included). ' +
        'At the wrap-up line the job is asked once to finish what is cheap, write a hand-off and ask you how to go on; at the ' +
        'stop line the worker ends the session, keeps the worktree and asks you. Your answer starts a fresh session from the ' +
        'hand-off. The fuse never passes or merges anything.'));
      fuseForm = { dt: dt, sm: sm };
      box.appendChild(dt);
    }
    setT(fuseForm.sm, 'Token fuse · wrap-up ' + kfmt(F.soft) + ' · stop ' + kfmt(F.hard) + ' · compact at ' +
                      (F.autocompact ? kfmt(F.autocompact) : 'Claude Code’s own point'));
    if (!fuseDirty) { $('#fz-soft').value = F.soft; $('#fz-hard').value = F.hard; $('#fz-ac').value = F.autocompact; }
  }
  /* hub 1.26: under the Now running board (from the Limits data), one line: how many jobs crossed each context threshold
     today. It is the summary of a fold with tokens per day by worker (30 days, the last 7 bright, one scale for all
     workers so they compare), from the hub's day table, kept as records arrive. The fold is shut until opened (kept in
     localStorage). In the Limits card even one line made the Slots + Limits column taller than Fleet / Approved beside
     it (gap tally 4 -> 14 on origin/main's layout), so it sits under the full-width board. */
  var LTK_K = 'pwhub.limits.tokens', ltkOpen = false;
  try { ltkOpen = localStorage.getItem(LTK_K) === '1'; } catch (e) { /* storage blocked: starts shut */ }
  function renderLimTokens(L) {
    var box = $('#lim-tok');
    if (!box) return;
    var T = L && L.tokens;
    clear(box);
    box.hidden = !T;
    if (!T) return;
    var keys = T.days || [], by = T.by_worker || {}, names = Object.keys(by).sort(), max = 1;
    function tot(a) { return a.reduce(function (s, d) { return s + d[0] + d[1] + d[2]; }, 0); }
    var X = T.crossed_today || {}, nj = function (v) { v = v || 0; return v + (v === 1 ? ' job' : ' jobs'); };
    // one line (hub 1.26, under the flow board): the fold's own summary carries the day's crossings
    var cx = el('span', 'ltk-x mono');
    cx.appendChild(el('span', (X.compact ? 'ltk-y' : ''), nj(X.compact) + ' past ' + T.compact_pct + '%'));
    cx.appendChild(document.createTextNode(' · '));
    cx.appendChild(el('span', (X.critical ? 'ltk-rr' : ''), nj(X.critical) + ' past ' + T.critical_pct + '%'));
    var fold = el('details', 'ltk');
    fold.open = ltkOpen;
    fold.addEventListener('toggle', function () {
      ltkOpen = fold.open;
      try { localStorage.setItem(LTK_K, ltkOpen ? '1' : '0'); } catch (e) { /* not kept */ }
    });
    var sm = el('summary');
    sm.appendChild(el('span', 'ltk-l', 'Context today'));
    sm.appendChild(cx);
    sm.setAttribute('aria-label', 'Context today: ' + cx.textContent + '. Show tokens per day by worker');
    fold.appendChild(sm);
    box.appendChild(fold);
    box = fold;
    var all = 0; names.forEach(function (n) { all += tot(by[n].slice(-1)); });
    if (!names.length) box.appendChild(el('p', 'muted ltk-none', 'No token records yet.'));
    else box.appendChild(el('p', 'ltk-k mono muted', 'Tokens per day: today ' + kfmt(all) + ' · 30 days by worker, the last 7 bright · fresh input, cache read, output'));
    names.forEach(function (n) { by[n].forEach(function (d) { max = Math.max(max, d[0] + d[1] + d[2]); }); });
    function dayLbl(key) { var p = String(key).split('-'); return p.length === 3 ? MO[+p[1] - 1] + ' ' + (+p[2]) : key; }
    names.forEach(function (n) {
      var arr = by[n], d7 = tot(arr.slice(-7)), d30 = tot(arr), today = tot(arr.slice(-1)), N = arr.length || 30;
      var top = 0; arr.forEach(function (d, i) { if (tot([d]) > tot([arr[top]])) top = i; });
      var r = el('div', 'ltk-r'), nm = n === 'console-agent' ? 'console' : n;
      r.appendChild(el('span', 'ltk-n', nm));
      var Wv = 300, Hv = 28, step = Wv / N;
      var g = sv('svg', { 'class': 'ltk-g', viewBox: '0 0 ' + Wv + ' ' + Hv, preserveAspectRatio: 'none', role: 'img', focusable: 'false' });
      var words = 'Tokens per day on ' + nm + ': today ' + kfmt(today) + ', last 7 days ' + kfmt(d7) + ', last 30 days ' + kfmt(d30) +
                  (d30 ? '; busiest ' + dayLbl(keys[top]) + ' with ' + kfmt(tot([arr[top]])) : '');
      g.setAttribute('aria-label', words); svTitle(g, words);
      arr.forEach(function (d, i) {
        var y = Hv, old = i < N - 7 ? ' old' : '';
        [[d[1], 'cr'], [d[0], 'fr'], [d[2], 'out']].forEach(function (p) {
          if (!p[0]) return;
          var h = p[0] / max * (Hv - 2);
          y -= h;
          g.appendChild(sv('rect', { x: i * step + 0.6, y: y, width: Math.max(0.5, step - 1.2), height: Math.max(h, 0.6), 'class': 'ltk-' + p[1] + old }));
        });
        var hit = sv('rect', { x: i * step, y: 0, width: step, height: Hv, 'class': 'ltk-hit' });
        svTitle(hit, dayLbl(keys[i]) + ': ' + kfmt(tot([d])) + ' (fresh input ' + kfmt(d[0]) + ', cache read ' + kfmt(d[1]) + ', output ' + kfmt(d[2]) + ')');
        g.appendChild(hit);
      });
      g.appendChild(sv('line', { x1: (N - 7) * step, x2: (N - 7) * step, y1: 0, y2: Hv, 'class': 'ltk-sep' }));
      r.appendChild(g);
      var v = el('span', 'ltk-v mono', 'today ' + kfmt(today) + ' · 7 d ' + kfmt(d7) + ' · 30 d ' + kfmt(d30));
      v.setAttribute('aria-hidden', 'true');
      r.appendChild(v);
      box.appendChild(r);
    });
  }

  /* ---------------------------------------------------------------- swimlanes */
  var ENDK = { 'job.done': 'done', 'job.failed': 'dead', 'job.process_gone': 'dead', 'job.needs_human': 'need', 'job.cancelled': 'idle',
               'job.queued': 'idle', 'job.rate_limited': 'idle', 'job.resolved_failed': 'done', 'job.waiting': 'idle', 'job.unrouted': 'idle' };
  function renderLanes() {
    var svg = clear($('#lanes')), xs = clear($('#lanes-x')), ov = clear($('#lanes-ov')), w = worker(), s = last && last.hub;
    function lab(x, y, text, cls) { var e = el('span', cls, text); e.style.left = (x / 10) + '%'; e.style.top = y + 'px'; ov.appendChild(e); }
    var sl = w && w.slots, real = sl ? Math.max(1, sl.total || 1) : 1, total = sl ? real : 3;
    var t1 = nowS(), t0 = t1 - 3600, W = 1000, LH = 30, top = 6, H = top + total * LH + 4;
    var X = function (t) { return Math.max(0, Math.min(W, (t - t0) / 3600 * W)); };
    // run intervals: claimed → the next end event (or still running)
    var runs = [], ev = (hist && hist.events) || [], open = {};
    var jobsById = {}; allJobs().forEach(function (j) { jobsById[j.id] = j; });
    // slots are the worker PC's; the console agent (hub 1.9, on the hub server) gets its own lanes under them
    var wk = function (id) { var j = jobsById[id]; return !j ? WORKER : j.worker; };
    var laned = function (id) { var w = wk(id); return w === WORKER || w === 'console'; };
    ev.forEach(function (e) {
      var t = ts(e.at); if (e.ref == null || t == null || !laned(e.ref)) return;
      if (e.kind === 'job.claimed') open[e.ref] = t;
      else if (ENDK[e.kind] && open[e.ref] != null) { runs.push({ id: e.ref, a: open[e.ref], b: t, k: ENDK[e.kind], con: wk(e.ref) === 'console' }); delete open[e.ref]; }
    });
    ((s && s.running) || []).forEach(function (j) {
      if (j.worker !== WORKER && j.worker !== 'console') return;
      var a = ts(j.claimed_at) || open[j.id]; if (!a) return;
      runs = runs.filter(function (r) { return !(r.id === j.id && r.a === a); });
      runs.push({ id: j.id, a: a, b: t1, k: led(j).k === 'dead' ? 'dead' : 'run', live: true, con: j.worker === 'console' });
    });
    runs = runs.filter(function (r) { return r.b >= t0; }).sort(function (x, y) { return x.a - y.a; });
    var laneEnd = [], conEnd = [];
    runs.forEach(function (r) {
      var ends = r.con ? conEnd : laneEnd, l = 0; while (ends[l] != null && ends[l] > r.a) l++;
      ends[l] = r.b; r.lane = l;
    });
    // the console agent's lanes come from its own slots.total (client console-agent), like the worker PC's above
    var cw = worker('console-agent'), csl = cw && cw.slots, ctotal = csl ? Math.max(1, csl.total || 1) : 0;
    var lanes = Math.max(total, laneEnd.length), clanes = Math.max(ctotal, conEnd.length);
    runs.forEach(function (r) { if (r.con) r.lane += lanes; });
    H = top + (lanes + clanes) * LH + 4;
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H); svg.style.height = H + 'px';
    for (var i = 0; i < lanes + clanes; i++) {
      var y = top + i * LH, future = i < lanes && i >= real && i >= laneEnd.length;
      svg.appendChild(sv('rect', { 'class': future ? 'lane-f' : 'lane', x: 0, y: y, width: W, height: LH - 8, rx: 3 }));
      lab(0, y + (LH - 8) / 2, i < lanes ? 'slot ' + (i + 1) : 'console ' + (i - lanes + 1), 'ln');   // in the gutter left of the lanes
      if (future) lab(8, y + (LH - 8) / 2, 'not open', 'ln f');
    }
    for (var m = 0; m <= 60; m += 10) {
      var gx = X(t0 + m * 60);
      svg.appendChild(sv('line', { 'class': 'grid', x1: gx, x2: gx, y1: 0, y2: H }));
      var xl = el('span', '', m === 60 ? 'now' : '-' + (60 - m) + 'm'); xl.style.left = (gx / W * 100) + '%'; xs.appendChild(xl);
    }
    runs.forEach(function (r) {
      var x0 = X(r.a), x1 = Math.max(x0 + 3, X(r.b)), j = jobsById[r.id];
      // the run itself is green (bright while live); a cap at the end shows how it ended
      var by = top + r.lane * LH + 3, bh = LH - 14, cap = r.live ? 0 : Math.min(8, x1 - x0);
      var rect = sv('rect', { 'class': 'bar ' + (r.live ? (r.k === 'dead' ? 'b-dead' : 'b-run b-live') : 'b-ran'), x: x0, y: by, width: x1 - x0, height: bh, rx: 2 });
      svTitle(rect, '#' + r.id + (j ? ' ' + j.skill : '') + ' · ran ' + hhmm(r.a) + '–' + (r.live ? 'now' : hhmm(r.b)) + ' · ' + (r.live ? 'running' : 'then ' + LEDWORD[r.k]));
      svg.appendChild(rect);
      if (cap) svg.appendChild(sv('rect', { 'class': 'bar b-' + r.k, x: x1 - cap, y: by, width: cap, height: bh, rx: 1 }));
      if (x1 - x0 > 45) lab(x0 + 5, by + bh / 2, '#' + r.id + (j && x1 - x0 > 150 ? ' ' + j.skill : ''), 'bn' + (r.live ? '' : ' bn-l'));
    });
    svg.setAttribute('aria-label', hist && hist.events ? 'Slot swimlanes, last 60 minutes: ' + runs.length + ' runs' + (runs.length ? ' (' + runs.map(function (r) { return '#' + r.id; }).join(', ') + ')' : '') +
                     '. Lanes are packed in start order; the hub does not record slot numbers.' : 'Slot swimlanes: job events not loaded');
    // event log line
    var lg = clear($('#evlog')), recent = ev.slice(-10).reverse();
    if (!hist) lg.textContent = 'loading events…';
    else if (!hist.events) lg.textContent = 'hub events unavailable';
    else if (!recent.length) lg.textContent = 'no job events yet';
    recent.forEach(function (e, i) {
      if (i) lg.appendChild(el('i', '', '·'));
      lg.appendChild(document.createTextNode(hhmm(ts(e.at)) + ' '));
      lg.appendChild(el('b', '', '#' + e.ref));
      lg.appendChild(document.createTextNode(' ' + e.kind.replace('job.', '').replace('_', ' ')));
    });
  }

  /* ---------------------------------------------------------------- ledger */
  var openRows = {};
  var ORDER = { running: 0, needs_human: 1, queued: 2, waiting: 2 };
  function stTime(j) {
    var t = ts(j.updated);
    if (j.status === 'running') return 'running ' + (j.claimed_ago_s != null ? mins(j.claimed_ago_s) : '');
    return j.status.replace('_', ' ') + (t ? ' ' + hhmm(t) : '');
  }
  function row(j) {
    if (!jumped && location.hash === '#jm-' + j.id) openRows[j.id] = true;     // opened from the auto-approval push, once
    var L = led(j), r = el('div', 'jrow' + (openRows[j.id] ? ' open' : ''));
    var b = el('button'); b.type = 'button'; b.setAttribute('aria-expanded', openRows[j.id] ? 'true' : 'false');
    b.setAttribute('aria-controls', 'jm-' + j.id);
    b.appendChild(dot(L.k, LEDWORD[L.k]));
    b.appendChild(el('span', 'id', '#' + j.id));
    var sk = el('span', 'sk' + (routed(j) ? ' routed' : ''), j.skill);
    if (j.route && j.route.note) sk.title = 'role router: ' + j.route.note;     // hub 1.16
    b.appendChild(sk);
    var ti = el('span', 'ti');
    if (j.approve_state === 'approved') { ti.appendChild(el('span', 'auto', 'auto')); ti.title = 'auto-approved: ' + (j.approve_note || ''); }
    var lb = mbadge(j); if (lb) ti.appendChild(lb);           // hub 1.40: inside the title cell (the row's grid has 5 columns)
    ti.appendChild(document.createTextNode(firstLine(j.goal)));
    b.appendChild(ti);
    b.appendChild(el('span', 'st', L.t || stTime(j)));
    r.appendChild(b);
    if (j.approve_state === 'approved') r.appendChild(el('div', 'apr', 'auto-approved: ' + (j.approve_note || '')));   // hub 1.11
    else if (j.approve_state === 'held' && j.status === 'needs_human') r.appendChild(el('div', 'apr', 'held: ' + (j.approve_note || 'no reason given')));
    var rbl = blockedLine(j); if (rbl) r.appendChild(rbl);   // hub 1.40
    var d = el('div', 'more'); d.id = 'jm-' + j.id;
    if (j.status === 'running') d.appendChild(el('div', 'step', '▸ ' + (j.step || 'no step reported yet') + (j.hb_ago_s != null ? '  · beat ' + mins(j.hb_ago_s) + ' ago' : '')));
    if (j.attempt_note) d.appendChild(el('div', 'muted', j.attempt_note));   // hub 1.13
    if (j.api) d.appendChild(el('div', 'muted mono', apiLine(j.api, j.status)));         // hub 1.21: API credit $x / subscription: why
    if (j.human_reason) d.appendChild(el('div', '', 'waits on: ' + j.human_reason));
    if (j.route && j.route.note) d.appendChild(el('div', 'muted', (j.route.why === 'fallback' ? 'role router: ' : j.route.role === j.skill ? 'role: ' : 'hub suggested: ') + j.route.note +
                                                   (j.route.asked ? ' · asked ' + j.route.asked : ' · skill left unset')));
    if (j.tier) d.appendChild(el('div', 'muted mono', 'tier ' + j.tier + (j.tier_escalated ? ' (escalated)' : '') + (j.tier_why ? ' · ' + j.tier_why : '')));   // hub 1.25
    if (j.model) d.appendChild(el('div', 'muted mono', 'model ' + j.model + (j.model_why ? ' · ' + j.model_why : '') + (j.source ? ' · from ' + j.source : '')));   // hub 1.40
    var lk = locks(j); if (lk) d.appendChild(lk);
    var lg = gauge(j); if (lg) d.appendChild(lg);                    // hub 1.26
    var lw = waterfall(j, false, 'l'); if (lw) d.appendChild(lw);
    if (j.convo && MOD.console && CONSOLE) {          // hub 1.9: the console agent's working log for this job (in the Claude console)
      var cv = el('a', 'mini', 'Open its conversation in the console ↗' + (j.console_usd ? ' · ' + money(j.console_usd) + ' so far' : ''));
      cv.href = CONSOLE + '#' + encodeURIComponent(j.convo); d.appendChild(cv);
    }
    d.appendChild(el('pre', '', j.output_preview ? j.output_preview : j.goal));
    d.appendChild(el('div', 'mono muted', [j.skill, j.worker, threadTitle(j.thread_id), 'created ' + (j.created || '').replace('T', ' ').slice(0, 16), j.attempts ? (j.status === 'running' && j.max_attempts ? 'attempt ' + Math.min(j.attempts, j.max_attempts) + ' of ' + j.max_attempts : 'attempts ' + j.attempts) : ''].filter(Boolean).join(' · ')));
    r.appendChild(d);
    b.onclick = function () { openRows[j.id] = !openRows[j.id]; r.classList.toggle('open', !!openRows[j.id]); b.setAttribute('aria-expanded', openRows[j.id] ? 'true' : 'false'); };
    return r;
  }
  function renderLedger() {
    var jl = $('#jobs'), jobs = allJobs().filter(function (j) { return modelPick === 'all' || mfam(j) === modelPick; });   // hub 1.40
    if (jl.contains(document.activeElement) && Date.now() < holdUntil) return;
    var focusId = jl.contains(document.activeElement) && document.activeElement.getAttribute('aria-controls');
    var focusK = jl.contains(document.activeElement) && document.activeElement.dataset ? document.activeElement.dataset.k : null;
    var y0 = jl.scrollTop;          // from 600px the ledger scrolls inside its card: keep its place across the refresh
    jobs.sort(function (a, b) {
      var oa = ORDER[a.status] != null ? ORDER[a.status] : 3, ob = ORDER[b.status] != null ? ORDER[b.status] : 3;
      return oa - ob || (ts(b.updated) || 0) - (ts(a.updated) || 0);
    });
    clear(jl);
    $('#ledger-n').textContent = jobs.length ? ' · ' + Math.min(30, jobs.length) : '';    // the header's count (shut too)
    if (!jobs.length) { jl.appendChild(el('p', 'muted', !(last && last.hub) ? 'Hub unreachable.' : modelPick !== 'all' ? 'No jobs on ' + MODELS[modelPick] + '.' : 'No jobs.')); return; }
    jobs.slice(0, 30).forEach(function (j) { jl.appendChild(row(j)); });
    jl.scrollTop = y0;
    if (focusId) { var f = jl.querySelector('[aria-controls="' + focusId + '"]'); if (f) f.focus(); }
    else if (focusK) { var g = jl.querySelector('[data-k="' + focusK + '"]'); if (g) g.focus({ preventScroll: true }); }
  }
  // a job link can open it on its row. keep: the owner's own toggle, kept in localStorage; a jump opens it for this load only.
  function ledgerShow(on, keep) {
    if (keep) accKeep('ledger', on); else accOpen.ledger = !!on;
    $('#ledger-card').classList.toggle('acc-shut', !on);
    $('#jobs').hidden = !on;
    $('#mdl-bar').hidden = !on;                                       // hub 1.40: the model filter and Dispatch
    $('#ledger-t').setAttribute('aria-expanded', on ? 'true' : 'false');
    ledgerAreas();
  }
  /* Shut, the ledger would leave its rows empty beside Fleet, Console and Links (cp.css's bands give it an elastic area
     of two or three rows). One rewrite of the band's own areas, inline on .cr-main, covers every band, state and module
     set: the ledger takes one row of its own where its rows began (beside any area that runs through them, e.g. the
     ultra-wide console or the slot column), and the cards it sat beside share one row under it, side by side. Opened (or
     on the phone's flex column) the inline areas go and cp.css's apply as before. An unexpected shape is left alone. */
  function liftLedger(rows) {
    var R = [], n = rows[0].length;
    rows.forEach(function (r, k) { if (r.indexOf('ledger') >= 0) R.push(k); });
    if (!R.length || R[R.length - 1] - R[0] + 1 !== R.length) return null;
    var r0 = R[0], r1 = R[R.length - 1], pinned = {}, moved = [], c, k;
    var outside = function (a) { return rows.some(function (r, i) { return (i < r0 || i > r1) && r.indexOf(a) >= 0; }); };
    for (k = r0; k <= r1; k++) rows[k].forEach(function (a) {      // reading order: Fleet, Console, Links
      if (a === 'ledger' || a === '.' || pinned[a] || moved.indexOf(a) >= 0) return;
      if (outside(a)) pinned[a] = true; else moved.push(a);
    });
    // the ledger's row: the pinned areas that pass through it keep their cells
    var head = rows[r0].map(function (a) { return pinned[a] ? a : 'ledger'; });
    // under it: a pinned area in a later row of the ledger's runs on through the next row, and through every row when
    // it also sits below the ledger's rows. One that ends beside the header line runs on too when it spans just one row
    // above it (the slot column beside the swimlanes: its height would land beside the header line); a taller one
    // (from two rows above: Approved and the swimlanes) ends there, its height spread over those rows. Measured with
    // hub_layout_check.py --scenario all --modules all. The moved cards fill the other columns, side by side, row by row.
    var keep1 = [], keepAll = [], below = function (a) { return rows.slice(r1 + 1).some(function (r) { return r.indexOf(a) >= 0; }); };
    var up = function (a, col) { for (var i = r0 - 1; i >= 0 && rows[i][col] === a;) i--; return r0 - 1 - i; };
    for (c = 0; c < n; c++) {
      keep1[c] = head[c] !== 'ledger' && up(head[c], c) < 2 ? head[c] : null;
      for (k = r0 + 1; k <= r1 && !keep1[c]; k++) if (pinned[rows[k][c]]) keep1[c] = rows[k][c];
      keepAll[c] = keep1[c] && below(keep1[c]) ? keep1[c] : null;
    }
    var body = [], rest = moved.slice();
    if (!rest.length && keep1.some(Boolean)) return null;
    while (rest.length) {
      var keep = body.length ? keepAll : keep1, line = keep.slice(), free = [];
      for (c = 0; c < n; c++) if (!keep[c]) free.push(c);
      if (!free.length) return null;
      var part = rest.splice(0, free.length);
      free.forEach(function (fc, fi) { line[fc] = part[Math.floor(fi * part.length / free.length)]; });
      body.push(line);
    }
    var out = rows.slice(0, r0).concat([head], body, rows.slice(r1 + 1));
    // every area still one filled rectangle, or the band's areas stay
    var box = {};
    out.forEach(function (r, i) { r.forEach(function (a, j) {
      var b = box[a] || (box[a] = { t: i, b: i, l: j, r: j, n: 0 });
      b.t = Math.min(b.t, i); b.b = Math.max(b.b, i); b.l = Math.min(b.l, j); b.r = Math.max(b.r, j); b.n++;
    }); });
    for (var a in box) if (a !== '.' && box[a].n !== (box[a].b - box[a].t + 1) * (box[a].r - box[a].l + 1)) return null;
    // an area beside the header line runs on below it: the row under it is minmax(0, 1fr) (cp.css's "Limits under
    // Slots" rule: such a row takes the height a spanning area adds), so the shut ledger keeps its one line
    var fr = head.some(function (x) { return x !== 'ledger'; }) && body.length > 0;
    return { areas: out, rows: fr ? out.map(function (r, i) { return i === r0 + 1 ? 'minmax(0, 1fr)' : 'auto'; }) : null };
  }
  var ledgerFrame = 0;
  function ledgerAreas() {
    var m = $('.cr-main');
    m.style.gridTemplateAreas = ''; m.style.gridTemplateRows = ''; m.classList.remove('led-lift');
    if (accOpen.ledger) return;
    var t = getComputedStyle(m), q = t.display === 'grid' && t.gridTemplateAreas !== 'none' ? t.gridTemplateAreas.match(/"[^"]*"/g) : null;
    if (!q) return;
    var rows = q.map(function (r) { return r.slice(1, -1).trim().split(/\s+/); }), out = liftLedger(rows);
    if (!out) return;
    m.style.gridTemplateAreas = out.areas.map(function (r) { return '"' + r.join(' ') + '"'; }).join(' ');
    if (out.rows) m.style.gridTemplateRows = out.rows.join(' ');
    m.classList.add('led-lift');      // cp.css: Links' tiles fill the row they now share
  }
  window.addEventListener('resize', function () {
    if (accOpen.ledger) return;
    cancelAnimationFrame(ledgerFrame); ledgerFrame = requestAnimationFrame(ledgerAreas);
  });
  $('#ledger-t').addEventListener('click', function () { ledgerShow(!accOpen.ledger, true); });
  /*
     a model ('' auto: the role router and the worker tier) through api.php ?a=dispatch, which adds source=panel. The
     hub's role router, locks, gate and auto-approver handle it as any other dispatch. */
  function modelButtons() {
    document.querySelectorAll('#mdl-f [data-m]').forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.m === modelPick ? 'true' : 'false'); });
  }
  document.querySelectorAll('#mdl-f [data-m]').forEach(function (b) {
    b.addEventListener('click', function () {
      modelPick = b.dataset.m;
      try { localStorage.setItem(MODEL_K, modelPick); } catch (e) { /* private mode: this load only */ }
      modelButtons(); renderLedger();
    });
  });
  modelButtons();
  var dspBusy = false;
  $('#dsp-go').addEventListener('click', function () {
    var goal = $('#dsp-goal').value.trim(), model = $('#dsp-model').value, msg = $('#dsp-msg');
    if (dspBusy) return;
    if (!goal) { setT(msg, 'Write the goal first.'); setCls(msg, 'tile-err bad'); return; }
    dspBusy = true; $('#dsp-go').setAttribute('aria-disabled', 'true');
    setT(msg, 'Dispatching…'); setCls(msg, 'tile-err');
    api('POST', 'dispatch', { goal: goal, model: model }, 25000).then(function (r) {
      dspBusy = false; $('#dsp-go').removeAttribute('aria-disabled');
      if (!r.ok) { setT(msg, r.timeout ? 'No answer in 25 s: it may have queued. Check the ledger before you send it again.' : 'Not dispatched: ' + (r.error || 'the hub refused it')); setCls(msg, 'tile-err bad'); return; }
      $('#dsp-goal').value = '';
      setT(msg, 'Queued #' + r.job_id + (r.skill ? ' · ' + r.skill : '') + (r.model ? ' · ' + r.model : '') + (r.model_why ? ' (' + r.model_why + ')' : '') + (r.blocked ? ' · ' + r.blocked : ''));
      setCls(msg, 'tile-err ok');
      load();
    });
  });
  ledgerShow(accOpen.ledger, false);

  /* ---------------------------------------------------------------- fleet */
  var FL = P.fleet || {}, SHOP_RE = null;
  try { SHOP_RE = FL.pin_match ? new RegExp(FL.pin_match, 'i') : null; } catch (e) { SHOP_RE = null; }
  function renderFleet() {
    if (!MOD.fleet) return;          // module off: no fleet card
    var svg = clear($('#fleet')), s = last && last.hub, w = worker(), fl = hist ? hist.fleet : undefined;
    var devs = fl || [], FRESH = { shop: 900, mob: 3600 };
    var isShop = function (d) { return !!SHOP_RE && SHOP_RE.test(d.name); };
    var shop = devs.filter(isShop), mob = devs.filter(function (d) { return !isShop(d) && d.status !== 'revoked' && d.mobile; });
    function devLed(list, fresh) {
      if (!list.length) return 'idle';
      return list.some(function (d) { return d.seen_ago_s != null && d.seen_ago_s < fresh; }) ? 'run' : 'dead';
    }
    function seen(list) {
      var best = list.reduce(function (m, d) { return d.seen_ago_s != null && (m == null || d.seen_ago_s < m) ? d.seen_ago_s : m; }, null);
      return best == null ? 'never seen' : 'seen ' + mins(best) + ' ago';
    }
    var noSent = fl === null ? SENT + ' unreachable' : fl === undefined ? 'loading…' : null;
    var nodes = [
      { id: 'srv', x: 210, y: 36, name: SERVER, k: s ? 'run' : 'dead', sub: s ? String(s.server || 'hub').replace('pw-hub ', 'hub ') + ' · reachable' : 'hub unreachable' },
      { id: 'home', x: 78, y: 160, name: WORKER, k: !w ? 'idle' : w.seen_ago_s < 300 ? 'run' : 'dead', sub: w ? 'worker ' + (w.seen_ago_s != null ? 'seen ' + mins(w.seen_ago_s) + ' ago' : 'never seen') : 'worker never seen' },
      SHOP_RE ? { id: 'shop', x: 210, y: 210, name: FL.pin_name || 'shop', k: noSent ? 'idle' : devLed(shop, FRESH.shop), sub: noSent || (shop.length ? SENT + ' ' + seen(shop) : 'not in ' + SENT) } : null,
      { id: 'mob', x: 342, y: 160, name: 'phones / tablets', k: noSent ? 'idle' : devLed(mob, FRESH.mob),
        sub: noSent || (mob.length ? mob.filter(function (d) { return d.seen_ago_s != null && d.seen_ago_s < FRESH.mob; }).length + ' of ' + mob.length + ' seen <1h' : 'none enrolled') }
    ].filter(Boolean);
    nodes.slice(1).forEach(function (n) {
      var on = nodes[0].k === 'run' && n.k === 'run';
      svg.appendChild(sv('path', { 'class': 'link' + (on ? ' on' : ''), d: 'M210,58 C210,' + ((58 + n.y) / 2) + ' ' + n.x + ',' + ((58 + n.y) / 2) + ' ' + n.x + ',' + (n.y - 20) }));
    });
    nodes.forEach(function (n) {
      var g = sv('g', { 'class': 'node' }), wd = 156, hd = 46;
      g.appendChild(sv('rect', { x: n.x - wd / 2, y: n.y - hd / 2, width: wd, height: hd, rx: 5 }));
      g.appendChild(svTitle(sv('circle', { 'class': 'l l-' + n.k, cx: n.x - wd / 2 + 12, cy: n.y - 6, r: 4.5 }), n.name + ': ' + (n.k === 'run' ? 'alive' : n.k === 'dead' ? 'not seen' : 'no data')));
      g.appendChild(sv('text', { 'class': 'nm', x: n.x - wd / 2 + 22, y: n.y - 2 }, n.name));
      g.appendChild(sv('text', { 'class': 'sb', x: n.x - wd / 2 + 10, y: n.y + 15 }, n.sub.length > 22 ? n.sub.slice(0, 21) + '…' : n.sub));
      svg.appendChild(g);
    });
    svg.setAttribute('aria-label', 'Fleet map: ' + nodes.map(function (n) { return n.name + ' ' + (n.k === 'run' ? 'alive' : n.k === 'dead' ? 'not seen' : 'no data') + ' (' + n.sub + ')'; }).join('; '));
  }

  var cs = { booted: false, convo: null, busy: false };
  function capi(action, body) {
    return fetch(CONSOLE + 'api.php?action=' + action, {
      method: body ? 'POST' : 'GET', credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json', 'X-CSRF': CSRF } : {},
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) { return r.json().catch(function () { return { error: 'HTTP ' + r.status }; }); }, function () { return { error: 'network error' }; });
  }
  function csStatus(t, bad) { var s = $('#cs-status'); s.textContent = t || ''; s.className = 'cs-status mono' + (bad ? ' bad' : ''); }
  function turnText(m) {
    if (m.role === 'user') return m.text || (m.images ? '(image)' : '');
    return (m.content || []).map(function (b) { return b.type === 'text' ? b.text : b.type === 'mcp_tool_use' ? '⚙ ' + (b.server_name || 'mcp') + ' › ' + (b.name || '?') : null; }).filter(function (s) { return s != null; }).join('\n') || (m.error ? 'error: ' + (m.error.message || m.error) : '');
  }
  function msgEl(m) {
    var d = el('div', 'msg ' + (m.role === 'user' ? 'user' : 'asst')), w = el('div', 'who'), ag = m.by === 'console-agent';
    w.appendChild(el('span', '', m.role === 'user' ? (ag ? 'Hub' : 'You') : (m.model || 'Claude').replace(/^claude-/, '') + (ag ? ' · agent' : '')));
    if (m.role !== 'user') w.appendChild(el('span', 'cost', m.cost != null ? '$' + Number(m.cost).toFixed(4) + (m.usage ? ' · ' + ((m.usage.output_tokens || 0)) + ' out' : '') : 'cost n/a'));
    d.appendChild(w); d.appendChild(el('div', 'body', turnText(m)));
    return d;
  }
  function csRender() {
    var log = clear($('#cs-log')), c = cs.convo;
    if (!c || !(c.messages || []).length) { log.appendChild(el('p', 'muted', c ? 'New chat — type below.' : 'No conversation yet — your first prompt starts one.')); return; }
    var ms = c.messages.slice(-12);
    if (c.messages.length > ms.length) log.appendChild(el('p', 'muted mono', '… ' + (c.messages.length - ms.length) + ' earlier turns in the full console'));
    ms.forEach(function (m) { log.appendChild(msgEl(m)); });
    log.scrollTop = log.scrollHeight;
  }
  function csChips(boot) {
    var c = cs.convo || boot.settings || {}, mSel = clear($('#cs-model')), eSel = clear($('#cs-effort'));
    var models = (boot.models && boot.models.models) || [];
    if (c.model && !models.some(function (m) { return m.id === c.model; })) models = [{ id: c.model, display_name: c.model }].concat(models);
    models.forEach(function (m) { var o = el('option', '', (m.display_name || m.id).replace(/^Claude /, '')); o.value = m.id; mSel.appendChild(o); });
    mSel.value = c.model || '';
    var o0 = el('option', '', 'default'); o0.value = ''; eSel.appendChild(o0);
    (boot.efforts || []).forEach(function (e) { var o = el('option', '', e); o.value = e; eSel.appendChild(o); });
    eSel.value = c.effort || '';
    $('#cs-thinking').value = c.thinking === 'summarized' ? 'summarized' : 'omitted';
  }
  function csSave(field, value) {
    function bad(r) { csStatus(r.error || 'could not save', true); csChips(cs.boot); }   // the dropdown shows what is actually in use
    if (!cs.convo) { var b = {}; b[field] = value; return capi('settings', Object.assign({}, cs.boot.settings, b)).then(function (r) { if (r.settings) cs.boot.settings = r.settings; if (r.error || !r.settings) bad(r); }); }
    var body = { id: cs.convo.id }; body[field] = value;
    capi('update', body).then(function (r) { if (r.convo) cs.convo = r.convo; if (r.error || !r.convo) bad(r); });   // 422 on a job convo + local model: {error, convo unchanged}
  }
  function csBoot() {
    if (cs.booted) return; cs.booted = true;
    csStatus('loading console…');
    capi('boot').then(function (b) {
      if (b.error) { csStatus(b.error, true); cs.booted = false; return; }
      cs.boot = b;
      if (!b.ready) csStatus('No API key on file — set it in the full console.', true);
      // open the newest conversation that is not a PW Hub job (those refuse local models); the list has no hub_job, so
      // get them in order, at most 8, else start fresh. "New chat" pressed while loading (or mid-walk) wins
      var list = (b.convos || []).slice(0, 8);
      function walk(i) {
        if (cs.fresh || i >= list.length) return Promise.resolve();
        return capi('get', { id: list[i].id }).then(function (r) {
          if (cs.fresh) return;
          if (r.convo && !r.convo.hub_job) { cs.convo = r.convo; return; }
          return walk(i + 1);
        });
      }
      walk(0).then(function () { csChips(b); csRender(); if (b.ready) csStatus(cs.convo ? (cs.convo.title || 'untitled') + ' · ' + cs.convo.messages.length + ' turns' : 'ready'); });
    });
  }
  function csSend(text) {
    if (cs.busy) return;
    cs.busy = true; $('#cs-send').disabled = true;
    var ensure = cs.convo ? Promise.resolve(cs.convo) : capi('new', {}).then(function (r) {
      if (!r.convo) throw new Error(r.error || 'could not start a chat');
      cs.convo = r.convo;
      var b = { id: r.convo.id, model: $('#cs-model').value, effort: $('#cs-effort').value, thinking: $('#cs-thinking').value };
      return capi('update', b).then(function (u) { if (u.convo) cs.convo = u.convo; return cs.convo; });
    });
    ensure.then(function (c) {
      c.messages.push({ role: 'user', text: text, ts: Math.floor(Date.now() / 1000) });
      csRender();
      var live = { role: 'assistant', model: c.model, content: [{ type: 'text', text: '' }] }, node = msgEl(live), bodyEl = node.querySelector('.body');
      $('#cs-log').appendChild(node);
      var acc = '', gotDone = false;
      csStatus('streaming from ' + c.model + '…');
      return fetch(CONSOLE + 'api.php?action=send', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF': CSRF, 'Accept': 'text/event-stream' },
        body: JSON.stringify({ id: c.id, text: text })
      }).then(function (r) {
        if (!r.ok || !/text\/event-stream/.test(r.headers.get('content-type') || '')) {
          return r.json().then(function (j) { throw new Error(j.error || ('HTTP ' + r.status)); }, function () { throw new Error('HTTP ' + r.status); });
        }
        var reader = r.body.getReader(), dec = new TextDecoder(), buf = '';
        function pump() {
          return reader.read().then(function (res) {
            if (res.done) return;
            buf += dec.decode(res.value, { stream: true });
            var idx;
            while ((idx = buf.indexOf('\n\n')) >= 0) {
              var raw = buf.slice(0, idx), name = '', data = []; buf = buf.slice(idx + 2);
              raw.split('\n').forEach(function (line) {
                if (line.indexOf('event:') === 0) name = line.slice(6).trim();
                else if (line.indexOf('data:') === 0) data.push(line.slice(5).trim());
              });
              if (!data.length) continue;
              var d; try { d = JSON.parse(data.join('\n')); } catch (e) { continue; }
              name = name || d.type;
              if (name === 'content_block_delta' && d.delta && d.delta.type === 'text_delta') { acc += d.delta.text || ''; bodyEl.textContent = acc; $('#cs-log').scrollTop = 1e9; }
              else if (name === 'pw_done') { gotDone = true; c.messages.push(d.turn); csRender(); csStatus('done · ' + (d.turn.cost != null ? '$' + Number(d.turn.cost).toFixed(4) : 'cost n/a')); }
              else if (name === 'pw_error' || name === 'error') { var er = d.error || d; csStatus('error: ' + (er.message || er.type || 'failed'), true); }
            }
            return pump();
          });
        }
        return pump().then(function () { if (!gotDone) capi('get', { id: c.id }).then(function (g) { if (g.convo) { cs.convo = g.convo; csRender(); } }); });
      });
    }).catch(function (e) { csStatus(e.message || 'failed', true); })
      .then(function () { cs.busy = false; $('#cs-send').disabled = false; });
  }
  if (MOD.console) {                    // module off: no console card, and the Claude console's API is never called
  $('#cs-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var t = $('#cs-in').value.trim(); if (!t) return;
    if (!cs.booted || !cs.boot) { csBoot(); return; }
    $('#cs-in').value = ''; csSend(t);
  });
  $('#cs-in').addEventListener('keydown', function (e) { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $('#cs-form').requestSubmit(); } });
  $('#cs-new').addEventListener('click', function () { if (cs.busy) return; cs.fresh = true; csBoot(); cs.convo = null; csRender(); csStatus('new chat: your next prompt starts it'); });
  $('#cs-model').addEventListener('change', function () { csSave('model', this.value); });
  $('#cs-effort').addEventListener('change', function () { csSave('effort', this.value); });
  $('#cs-thinking').addEventListener('change', function () { csSave('thinking', this.value); });
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(function (es, o) { if (es.some(function (e) { return e.isIntersecting; })) { o.disconnect(); csBoot(); } }, { rootMargin: '200px' }).observe($('#t-console'));
  } else csBoot();
  $('#cs-in').addEventListener('focus', csBoot);
  }

  /*
     .idle (nothing running), .calm (nothing waiting on the owner) and .apr-none (the Approved list is empty: one line) on
     .cr-main pick cp.css's grid-template-areas for that state, which moves cards. The first poll applies them at once; after that a change waits while the owner is using the
     page (focus inside the panel, a pointer, touch, wheel or key in the last 10 s, or text in the console box)
     and lands on the next quiet refresh, so nothing rearranges under their hand. */
  var LAYOUT_QUIET = 10000, layoutWant = {}, layoutDone = false, lastUse = 0;
  ['pointermove', 'pointerdown', 'touchstart', 'wheel', 'keydown'].forEach(function (ev) {
    window.addEventListener(ev, function () { lastUse = Date.now(); }, { passive: true, capture: true });
  });
  function layoutState(k, on) { layoutWant[k] = !!on; applyLayout(false); }
  function applyLayout(full) {      // full: the end of a whole render; the first one with data sets the page's first layout
    var m = $('.cr-main'), a = document.activeElement, ci = $('#cs-in');
    var busy = Date.now() - lastUse < LAYOUT_QUIET || (a && a !== document.body && m.contains(a)) || (ci && ci.value.trim() !== '');
    if (!(layoutDone && busy)) {
      Object.keys(layoutWant).forEach(function (k) { if (m.classList.contains(k) !== layoutWant[k]) m.classList.toggle(k, layoutWant[k]); });
      if (full && last) layoutDone = true;
    }
    ledgerAreas();      // the classes (these, .no-apr) pick the band's areas: a shut ledger's are rewritten from them
  }

  /* ---------------------------------------------------------------- polling */
  function renderAll() {
    renderHeader(); renderToday(); renderTodayMore(); renderServices(); renderAdvisor(); renderApprover(); renderConsoleAgent(); renderRoles(); renderModels(); renderEvals(); renderKpis(); renderWaiting(); renderAdvised(); renderUnfinished(); renderHero(); renderSlots(); renderLimits(); renderCredit(); renderLanes(); renderLedger(); renderFleet();
    applyLayout(true);
  }
  var jumped = false;
  function load() {
    clearTimeout(timer);
    return api('GET', 'state').then(function (r) {
      if (!r.ok) { $('#sum-txt').textContent = r.error || 'error'; $('#sum-led').className = 'led led-master led-dead'; }
      else {
        last = r;
        if (window.PWMap) window.PWMap.state(r);    // the Map tab's Record card lists a thread's open jobs from it
        if (r.hub && r.hub.at_unix) skew = r.hub.at_unix - Date.now() / 1000;
        noteBeats();
        renderAll();
        if (!jumped && /^#(advice|job|jm)-\d+$/.test(location.hash)) {
          var tgt = document.getElementById(location.hash.slice(1));
          if (tgt && !accOpen.ledger && $('#jobs').contains(tgt)) ledgerShow(true, false);   // a ledger row: open it for this load
          if (tgt) { jumped = true; viewFor(tgt); tgt.scrollIntoView({ block: 'center', behavior: RM ? 'auto' : 'smooth' }); }
        }
      }
      if (!document.hidden) timer = setTimeout(load, POLL);
    });
  }
  function loadHist() {
    clearTimeout(htimer);
    var seq = last && last.hub ? last.hub.event_seq || 0 : 0;
    return api('GET', 'history&seq=' + seq).then(function (r) {
      if (r.ok) { hist = r; histErr = false; if (last) renderAll(); }
      else if (!histErr) { histErr = true; if (last) renderTodayMore(); }      // By hour and Done today stop saying loading
      if (!document.hidden) htimer = setTimeout(loadHist, HPOLL);
    });
  }
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) { load().then(loadHist); } else { clearTimeout(timer); clearTimeout(htimer); }
  });
  // the trace scrolls with time between polls (static under reduced motion)
  if (!RM) setInterval(function () { if (!document.hidden) drawEcg(); }, 2000);

  /*
     Status, Threads, Map and Net are views of their own (cp.css "views": html[data-view] hides the rest); Waiting, Console
     and Links are blocks of the home view, so those tabs show home and jump to the block, as every tab did before. */
  var TAB = { waiting: 't-waiting', console: 't-console', status: 't-status', threads: 't-threads', map: 't-map', net: 't-net', links: 't-links' };
  var VIEW = { status: 'status', threads: 'threads', map: 'map', net: 'net' }, ROOT = document.documentElement;
  if (!MOD.console) delete TAB.console;   // no Console tab or card: #console falls back to Waiting
  function viewOf(n) {
    return !n || !n.closest ? 'home' : n.closest('#t-status, #t-services') ? 'status' : n.closest('#t-threads') ? 'threads' : n.closest('.mp-band') ? 'map' : n.closest('.nt-band') ? 'net' : 'home';
  }
  function setView(v) {
    if (ROOT.getAttribute('data-view') === v) return false;
    ROOT.setAttribute('data-view', v);
    window.dispatchEvent(new Event('resize'));     // cards that measure themselves do it again now that they show
    return true;
  }
  function markTab(t) {
    document.querySelectorAll('.cr-tabs a').forEach(function (a) { a.classList.toggle('on', a.dataset.t === t); if (a.dataset.t === t) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current'); });
  }
  // a row another view holds (a job link, a push link): switch to its view; the address follows so the tabs stay true
  function viewFor(n) {
    var v = viewOf(n);
    if (!setView(v)) return;
    var t = v === 'home' ? 'waiting' : v;
    markTab(t);
    try { history.replaceState(null, '', '#' + t); } catch (e) { /* the view changed; the address is a nicety */ }
  }
  function show(scroll) {
    var t = (location.hash || '#waiting').slice(1);
    if (/^(advice|job|jm)-\d+$/.test(t)) {      // a push link to a row: load() scrolls to it once it is drawn (viewFor)
      var row = document.getElementById(t), rv = viewOf(row);
      setView(rv); markTab(rv === 'home' ? 'waiting' : rv);
      return;
    }
    if (!TAB[t]) t = 'waiting';
    var changed = setView(VIEW[t] || 'home');
    markTab(t);
    if (scroll && t === 'console') csBoot();
    if (!scroll && !changed) return;
    // a view opens at its top (Waiting too, so Now running leads when coming back from another view); a block of the
    // view already showing is jumped to, Waiting included
    var y = 0;
    if (!VIEW[t] && (t !== 'waiting' || !changed)) {
      var target = document.getElementById(TAB[t]), head = document.querySelector('.cr-head');
      y = target.getBoundingClientRect().top + window.scrollY - head.offsetHeight - 12;
    }
    window.scrollTo({ top: y, behavior: changed || RM ? 'auto' : 'smooth' });
  }
  window.addEventListener('hashchange', function () { show(true); });
  document.querySelectorAll('.cr-tabs a').forEach(function (a) {    // the current tab still jumps to its block
    a.addEventListener('click', function () { if (location.hash === '#' + a.dataset.t) setTimeout(function () { show(true); }); });
  });
  show(!!location.hash && location.hash !== '#waiting');
  load().then(loadHist);
})();
