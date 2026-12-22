/*
  Map tab of the control panel: a site plan of the same threads and chats. A centre plaza with ring roads, one
  plaza per open hub thread (the most recently active on the inner ring, an orange outline when active in the last
  24 h), one lot per chat filed under it; pan, zoom and pick. Read-only: a tap shows the record beside the map (under
  it on phones); nothing here writes to the hub.
  Data: api.php?a=threads (threads and the chat registry), polled every 30 s while the page is visible, and a
  thread's open jobs from the state snapshot cp.js polls (PWMap.state(r)).
  Every title, tag and summary is typed by people or agents: textContent and SVG text nodes only, never markup.
*/
(function () {
  'use strict';
  var root = document.getElementById('cp'), sec = document.getElementById('t-map');
  if (!root || !sec) return;
  var P = window.PW_PANEL || (function () {
    try { return JSON.parse(document.getElementById('pw-panel').textContent); } catch (e) { return {}; }
  })();
  var CHATS = !!(P.modules || {}).chat_sync, BASE = root.dataset.base || '/hub/';
  var NS = 'http://www.w3.org/2000/svg', TPOLL = 30000, CHAT = 'https://claude.ai/chat/';
  var UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  var $ = function (s) { return sec.querySelector(s); };
  var plan = $('#mp-plan'), rec = $('#mp-rec'), idx = $('#mp-idx'), meta = $('#mp-meta'), note = $('#mp-note');
  if (!plan || !rec) return;

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function sv(tag, attrs, text) {
    var e = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text != null) e.textContent = text;
    return e;
  }
  function api(q) {
    return fetch(BASE + 'api.php?a=' + q, { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json().catch(function () { return { ok: false, error: 'HTTP ' + r.status }; }); },
            function () { return { ok: false, error: 'could not reach the panel' }; });
  }
  var f1 = function (n) { return n.toFixed(1); };
  var cut = function (s, n) { s = String(s || ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
  function ts(s) { var t = Date.parse(s || ''); return isNaN(t) ? 0 : t / 1000; }
  // the console's ago(): now / 12m / 5h / 3d / "Nov 2"
  function ago(t) {
    var d = Date.now() / 1000 - t;
    if (d < 60) return 'now';
    if (d < 3600) return Math.floor(d / 60) + 'm';
    if (d < 86400) return Math.floor(d / 3600) + 'h';
    if (d < 7 * 86400) return Math.floor(d / 86400) + 'd';
    return new Date(t * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }
  function stamp(t) { return t ? new Date(t * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—'; }

  /* ---- the data: threads + chats (api.php?a=threads), open jobs (cp.js's state snapshot) ---- */
  var M = { threads: [], chats: [], err: '', chatErr: '', at: 0, hubs: [], pos: {}, ext: 510, sel: null, v: null, jobs: [], unfiled: 0 };
  var timer = null, started = false, busy = false;

  function load() {
    clearTimeout(timer);
    if (busy) return Promise.resolve();
    busy = true;
    return api('threads').then(function (r) {
      busy = false;
      if (r && r.ok) {
        M.err = ''; M.at = Date.now() / 1000;
        M.threads = r.threads || [];
        var ch = r.chats && r.chats.chats;
        M.chats = Array.isArray(ch) ? ch : [];
        M.chatErr = r.chats_err || (!CHATS ? 'the chat registry is off on this panel (module chat_sync): plazas only, no lots' : '');
      } else M.err = (r && r.error) || 'could not read the threads';
      draw(); showRecord(M.sel);
      if (!document.hidden) timer = setTimeout(load, TPOLL);
    });
  }
  // cp.js hands over each state snapshot: the open jobs (running, waiting on the owner, queued, and from recent_jobs the
  // ones parked waiting on their sub-jobs) carry thread_id
  function state(r) {
    var h = r && r.hub; if (!h) return;
    var seen = {}, out = [];
    [h.running, h.needs_human, h.queued].forEach(function (l) {
      (l || []).forEach(function (j) { if (j && j.id != null && !seen[j.id]) { seen[j.id] = 1; out.push(j); } });
    });
    (h.recent_jobs || []).forEach(function (j) { if (j && j.id != null && j.status === 'waiting' && !seen[j.id]) { seen[j.id] = 1; out.push(j); } });
    M.jobs = out;
    if (M.sel && M.sel.indexOf('hub:') === 0) showRecord(M.sel);
  }

  function model() {
    var open = {}, lots = {};
    M.threads.forEach(function (t) { open[t.id] = 1; });
    M.unfiled = 0;
    M.chats.forEach(function (c) {
      if (c.thread_id != null && open[c.thread_id]) (lots[c.thread_id] = lots[c.thread_id] || []).push(c);
      else M.unfiled++;
    });
    return M.threads.slice().sort(function (a, b) { return ts(b.updated) - ts(a.updated); }).map(function (t) {
      var l = (lots[t.id] || []).sort(function (a, b) { return ts(b.updated) - ts(a.updated); });
      return { id: 'hub:' + t.id, label: t.tag || t.title || ('thread #' + t.id), ts: ts(t.updated), meta: '#' + t.id, t: t,
               lots: l.map(function (c) { return 'chat:' + c.uuid; }), chats: l };
    });
  }
  function find(id) {
    if (!id) return null;
    if (id.indexOf('hub:') === 0) {
      for (var i = 0; i < M.hubs.length; i++) if (M.hubs[i].id === id) return { kind: 'hub', h: M.hubs[i], t: M.hubs[i].t };
      return null;
    }
    var u = id.slice(5);
    for (var k = 0; k < M.chats.length; k++) if (M.chats[k].uuid === u) return { kind: 'chat', c: M.chats[k] };
    return null;
  }

  /* ---- the console's layout: ring roads, the most recently active plazas on the inner ring ---- */
  function layout(hubs) {
    var rings = [];
    for (var i = 0, k = 0; i < hubs.length; k++) {
      var R = 340 + k * 300, n = Math.min(Math.max(6, Math.floor(2 * Math.PI * R / 170)), hubs.length - i);
      for (var j = 0; j < n; j++) {
        var a = -Math.PI / 2 + (j + (k % 2 ? .5 : 0)) * 2 * Math.PI / n, h = hubs[i + j];
        h.a = a; h.ring = k; h.x = R * Math.cos(a); h.y = R * Math.sin(a);
      }
      rings.push(R); i += n;
    }
    return rings;
  }

  function draw() {
    var hubs = M.hubs = model(), rings = layout(hubs), now = Date.now() / 1000;
    var ext = M.ext = (rings[rings.length - 1] || 340) + 170, E = ext * 4;
    M.pos = {};
    while (plan.firstChild) plan.removeChild(plan.firstChild);
    var defs = sv('defs'), p1 = sv('pattern', { id: 'mp-g1', width: 50, height: 50, patternUnits: 'userSpaceOnUse' }),
        p2 = sv('pattern', { id: 'mp-g2', width: 250, height: 250, patternUnits: 'userSpaceOnUse' });
    p1.appendChild(sv('path', { 'class': 'gl', d: 'M50 0H0V50' }));
    p2.appendChild(sv('rect', { width: 250, height: 250, fill: 'url(#mp-g1)' }));
    p2.appendChild(sv('path', { 'class': 'gh', d: 'M250 0H0V250' }));
    defs.appendChild(p1); defs.appendChild(p2); plan.appendChild(defs);
    plan.appendChild(sv('rect', { x: -E, y: -E, width: 2 * E, height: 2 * E, fill: 'url(#mp-g2)' }));
    plan.appendChild(sv('circle', { 'class': 'bound', r: ext }));
    var roads = sv('g'), lines = sv('g'), nodes = sv('g'), labels = sv('g');
    rings.forEach(function (R) { roads.appendChild(sv('circle', { 'class': 'road', r: R })); lines.appendChild(sv('circle', { 'class': 'cl', r: R })); });
    hubs.forEach(function (h) {
      var r0 = h.ring ? rings[h.ring - 1] : 0,
          seg = { x1: f1(r0 * Math.cos(h.a)), y1: f1(r0 * Math.sin(h.a)), x2: f1(h.x), y2: f1(h.y) };
      seg['class'] = 'road'; roads.appendChild(sv('line', seg));
      var s2 = {}; Object.keys(seg).forEach(function (k) { s2[k] = seg[k]; }); s2['class'] = 'cl';
      lines.appendChild(sv('line', s2));
    });
    hubs.forEach(function (h) {
      M.pos[h.id] = [h.x, h.y];
      var age = now - h.ts, heat = age < 86400 ? 'hot' : age < 7 * 86400 ? 'warm' : 'cold', shown = h.chats.slice(0, 14);
      shown.forEach(function (c, j) {
        var id = 'chat:' + c.uuid, a = h.a + j * 2 * Math.PI / Math.max(shown.length, 7),
            lx = h.x + 62 * Math.cos(a), ly = h.y + 62 * Math.sin(a), title = c.title || '(untitled chat)';
        M.pos[id] = [lx, ly];
        nodes.appendChild(sv('line', { 'class': 'path', x1: f1(h.x), y1: f1(h.y), x2: f1(lx), y2: f1(ly) }));
        var g = sv('g', { 'class': 'lot' + (M.sel === id ? ' sel' : ''), 'data-id': id,
                          transform: 'translate(' + f1(lx) + ' ' + f1(ly) + ') rotate(' + f1(a * 180 / Math.PI) + ')' });
        g.appendChild(sv('rect', { x: -8, y: -11, width: 16, height: 22 }));
        g.appendChild(sv('title', {}, title));
        nodes.appendChild(g);
        if (shown.length <= 8 && Math.sin(a) < .82) {
          labels.appendChild(sv('text', { 'class': 'lotl', x: f1(h.x + 80 * Math.cos(a)), y: f1(h.y + 80 * Math.sin(a) + (Math.sin(a) < -.5 ? -3 : 4)),
            'text-anchor': Math.cos(a) < -.3 ? 'end' : Math.cos(a) > .3 ? 'start' : 'middle' }, cut(title, 22)));
        }
      });
      var ly = h.y + (shown.length ? 98 : 50), more = h.lots.length - shown.length;
      var g = sv('g', { 'class': 'hubn ' + heat + (M.sel === h.id ? ' sel' : ''), 'data-id': h.id, transform: 'translate(' + f1(h.x) + ' ' + f1(h.y) + ')' });
      g.appendChild(sv('rect', { 'class': 'outer', x: -27, y: -27, width: 54, height: 54 }));
      g.appendChild(sv('rect', { 'class': 'inner', x: -19, y: -19, width: 38, height: 38 }));
      g.appendChild(sv('text', { 'class': 'cnt', y: 5 }, h.lots.length ? String(h.lots.length) : ''));
      g.appendChild(sv('title', {}, (h.t.tag ? '[' + h.t.tag + '] ' : '') + (h.t.title || '')));
      nodes.appendChild(g);
      labels.appendChild(sv('text', { 'class': 'lbl', x: f1(h.x), y: f1(ly) }, cut(h.label, 24)));
      labels.appendChild(sv('text', { 'class': 'lbl2', x: f1(h.x), y: f1(ly + 15) },
        h.meta + ' · ' + (h.ts ? ago(h.ts) : '') + (more > 0 ? ' · +' + more + ' more' : '')));
    });
    plan.appendChild(roads); plan.appendChild(lines);
    var c = sv('g', { 'class': 'center' });
    c.appendChild(sv('circle', { 'class': 'outer', r: 62 }));
    c.appendChild(sv('circle', { 'class': 'inner', r: 50 }));
    c.appendChild(sv('text', { y: 0 }, 'PW HUB'));
    c.appendChild(sv('text', { 'class': 's', y: 18 }, hubs.length + ' threads'));
    plan.appendChild(c); plan.appendChild(nodes); plan.appendChild(labels);
    if (!M.v) fit(); else apply();
    declutter(labels);
    renderMeta(); renderIndex();
  }
  // The console draws every lot label; on a tight ring two of them can cross. Plaza labels always stay; a lot label
  // that would overlap one already placed (or a plaza) is dropped: its chat is still in the lot's title and the card.
  function declutter(g) {
    if (!plan.getBBox || !plan.getClientRects().length) return;
    var kept = [], boxes = [];
    function hit(b) { for (var i = 0; i < boxes.length; i++) { var o = boxes[i]; if (b.x < o.x + o.width && o.x < b.x + b.width && b.y < o.y + o.height && o.y < b.y + b.height) return true; } return false; }
    M.hubs.forEach(function (h) { boxes.push({ x: h.x - 30, y: h.y - 30, width: 60, height: 60 }); });
    var all = [].slice.call(g.childNodes);
    all.filter(function (t) { return t.getAttribute('class') !== 'lotl'; }).forEach(function (t) { try { boxes.push(t.getBBox()); } catch (e) {} });
    all.filter(function (t) { return t.getAttribute('class') === 'lotl'; }).forEach(function (t) {
      var b; try { b = t.getBBox(); } catch (e) { return; }
      if (hit(b)) g.removeChild(t); else { boxes.push(b); kept.push(t); }
    });
  }

  /* ---- pan, zoom, pick (pointer events: one finger pans, two pinch, a tap picks; ctrl/cmd + wheel or a trackpad pinch zooms, a plain wheel
     and a one-finger vertical swipe scroll the page) ---- */
  function apply() { if (M.v) plan.setAttribute('viewBox', M.v.map(f1).join(' ')); }
  function fit() {
    var r = plan.getBoundingClientRect(), asp = (r.width || 1200) / (r.height || 800);
    // lot labels run sideways off the outer ring, so the width needs room for them as well
    var h = 2 * M.ext, w = h * asp, ew = 2 * (M.ext + 130);
    if (w < ew) { w = ew; h = w / asp; }
    M.v = [-w / 2, -h / 2, w, h]; apply();
  }
  function zoomBy(k, cx, cy) {
    var v = M.v; if (!v) return;
    var s = Math.min(Math.max(v[2] * k, 260), 16000) / v[2];
    if (cx == null) { cx = v[0] + v[2] / 2; cy = v[1] + v[3] / 2; }
    v[0] = cx - (cx - v[0]) * s; v[1] = cy - (cy - v[1]) * s; v[2] *= s; v[3] *= s; apply();
  }
  function toWorld(x, y) { var r = plan.getBoundingClientRect(), v = M.v; return [v[0] + (x - r.left) / r.width * v[2], v[1] + (y - r.top) / r.height * v[3]]; }
  plan.addEventListener('wheel', function (e) { if (!M.v || !(e.ctrlKey || e.metaKey) || !e.deltaY) return; e.preventDefault(); var p = toWorld(e.clientX, e.clientY); zoomBy(e.deltaY > 0 ? 1.18 : 1 / 1.18, p[0], p[1]); }, { passive: false });
  var pts = {}, drag = null, pinch = null;
  function two() { var k = Object.keys(pts); return k.length === 2 ? [pts[k[0]], pts[k[1]]] : null; }
  plan.addEventListener('pointerdown', function (e) {
    if (!M.v || (e.pointerType === 'mouse' && e.button !== 0)) return;
    try { plan.setPointerCapture(e.pointerId); } catch (er) {}
    pts[e.pointerId] = { x: e.clientX, y: e.clientY };
    var p = two();
    if (p) {   // a second finger: the pan becomes a pinch about the two fingers' midpoint
      drag = null;
      var mx = (p[0].x + p[1].x) / 2, my = (p[0].y + p[1].y) / 2;
      pinch = { d: Math.max(1, Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y)), v: M.v.slice(), w: toWorld(mx, my) };
    } else if (!pinch) {
      drag = { x: e.clientX, y: e.clientY, vx: M.v[0], vy: M.v[1], moved: false, hit: e.target.closest ? e.target.closest('[data-id]') : null };
    }
  });
  plan.addEventListener('pointermove', function (e) {
    if (!pts[e.pointerId]) return;
    pts[e.pointerId] = { x: e.clientX, y: e.clientY };
    var r = plan.getBoundingClientRect(), v = M.v;
    if (pinch) {
      var p = two(); if (!p) return;
      var d = Math.max(1, Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y)), mx = (p[0].x + p[1].x) / 2, my = (p[0].y + p[1].y) / 2;
      var w = Math.min(Math.max(pinch.v[2] * pinch.d / d, 260), 16000), h = w * pinch.v[3] / pinch.v[2];
      // keep the world point first under the fingers' midpoint under their midpoint now
      v[2] = w; v[3] = h; v[0] = pinch.w[0] - (mx - r.left) / r.width * w; v[1] = pinch.w[1] - (my - r.top) / r.height * h;
      apply(); return;
    }
    if (!drag) return;
    var dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 5) { drag.moved = true; plan.classList.add('drag'); }
    if (drag.moved) { v[0] = drag.vx - dx / r.width * v[2]; v[1] = drag.vy - dy / r.height * v[3]; apply(); }
  });
  function up(e) {
    if (!pts[e.pointerId]) return;
    delete pts[e.pointerId];
    if (pinch) { if (!Object.keys(pts).length) pinch = null; drag = null; return; }
    var d = drag; drag = null; plan.classList.remove('drag');
    if (!d || d.moved || e.type === 'pointercancel') return;
    pick(d.hit ? d.hit.getAttribute('data-id') : null);
  }
  plan.addEventListener('pointerup', up);
  plan.addEventListener('pointercancel', up);
  if (window.ResizeObserver) new ResizeObserver(function () {
    var v = M.v, r = plan.getBoundingClientRect();
    if (v && r.width && r.height) { v[3] = v[2] * r.height / r.width; apply(); }
  }).observe(plan);
  $('#mp-tools').addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b) return;
    var a = b.dataset.a;
    if (a === 'in') zoomBy(1 / 1.35); else if (a === 'out') zoomBy(1.35); else if (a === 'fit') fit();
    else if (a === 'fresh') { b.disabled = true; load().then(function () { b.disabled = false; }); }
  });
  function mark() {
    [].forEach.call(plan.querySelectorAll('[data-id]'), function (g) {
      g.classList.toggle('sel', g.getAttribute('data-id') === M.sel);
    });
    [].forEach.call(idx.querySelectorAll('button'), function (b) {
      var on = b.dataset.id === M.sel; b.classList.toggle('on', on);
      if (on) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
    });
  }
  function pick(id) { M.sel = id || null; mark(); showRecord(M.sel); }
  function focusOn(id) {
    pick(id);
    var p = M.pos[id], v = M.v;
    if (p && v) { var w = Math.min(v[2], 1100), h = w * v[3] / v[2]; M.v = [p[0] - w / 2, p[1] - h / 2, w, h]; apply(); }
  }

  /* ---- the Record card (read-only) ---- */
  var JOBST = { running: ['run', 'running'], needs_human: ['need', 'waiting on you'], queued: ['idle', 'queued'], waiting: ['idle', 'waiting on sub-jobs'] };
  function row(k, v, cls) { var d = el('div', 'mp-kv'); d.appendChild(el('span', 'mp-k', k)); d.appendChild(el('span', 'mp-v' + (cls ? ' ' + cls : ''), v)); return d; }
  // #mp-rec is aria-live and every poll calls this: swap the card in only when its content changed, so a screen reader
  // does not read it again each poll and the summary keeps its scroll position
  var recSig = null;
  function showRecord(id) {
    var out = el('div');
    card(id, out);
    var sig = (M.sel || '') + '\n' + out.textContent;
    if (sig === recSig) return;
    recSig = sig;
    while (rec.firstChild) rec.removeChild(rec.firstChild);
    while (out.firstChild) rec.appendChild(out.firstChild);
  }
  function card(id, rec) {
    var r = find(id);
    if (!r) {
      if (id) M.sel = null;
      rec.appendChild(el('p', 'muted mp-hint', M.hubs.length ? 'Tap a plaza (a thread) or a lot (a chat) on the map, or a thread in the list.' : ''));
      return;
    }
    if (r.kind === 'hub') {
      var t = r.t, h = r.h;
      rec.appendChild(el('div', 'mp-kind', 'Hub thread #' + t.id + (h.ts ? ' · ' + ago(h.ts) : '')));
      var tt = el('div', 'mp-title');
      if (t.tag) tt.appendChild(el('span', 'th-tag', t.tag));
      tt.appendChild(document.createTextNode(t.title || '(untitled thread)'));
      rec.appendChild(tt);
      if (t.summary) rec.appendChild(el('p', 'mp-sum', t.summary));
      rec.appendChild(row('Last active', stamp(h.ts), 'mono'));
      rec.appendChild(row('Chats', CHATS ? String(h.lots.length) : 'registry off', 'mono'));
      if (t.n != null) rec.appendChild(row('Entries', String(t.n), 'mono'));
      rec.appendChild(el('h4', 'mp-head', 'Open jobs'));
      var js = M.jobs.filter(function (j) { return j.thread_id === t.id; });
      if (!js.length) rec.appendChild(el('p', 'muted mp-none', 'None running, waiting or queued.'));
      js.forEach(function (j) {
        var s = JOBST[j.status] || ['idle', j.status || '?'], d = el('div', 'mp-job');
        var led = el('span', 'led led-' + s[0]); led.setAttribute('aria-hidden', 'true'); d.appendChild(led);
        d.appendChild(el('span', 'mono mp-jid', '#' + j.id));
        d.appendChild(el('span', 'mp-jst', s[1]));
        d.appendChild(el('span', 'mp-jgoal', (j.skill ? j.skill + ': ' : '') + cut(j.goal, 140)));
        rec.appendChild(d);
      });
    } else {
      var c = r.c, a = el('a', 'mp-open', 'Open in claude.ai');
      rec.appendChild(el('div', 'mp-kind', 'Chat' + (c.updated ? ' · ' + ago(ts(c.updated)) : '')));
      rec.appendChild(el('div', 'mp-title', c.title || '(untitled chat)'));
      rec.appendChild(row('Last updated', stamp(ts(c.updated)), 'mono'));
      var th = find('hub:' + c.thread_id);
      if (th) rec.appendChild(row('Thread', (th.t.tag ? '[' + th.t.tag + '] ' : '') + (th.t.title || '')));
      if (UUID.test(c.uuid || '')) { a.href = CHAT + c.uuid; a.target = '_blank'; a.rel = 'noopener noreferrer'; rec.appendChild(a); }
    }
  }
  function renderMeta() {
    var n = 0; M.hubs.forEach(function (h) { n += h.lots.length; });
    meta.textContent = M.hubs.length + ' threads · ' + (CHATS ? n + ' chats' + (M.unfiled ? ' (+' + M.unfiled + ' unfiled)' : '') + ' · ' : '') +
      'read ' + (M.at ? new Date(M.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'never');
    var msg = M.err || M.chatErr || (M.at && !M.hubs.length ? 'No open threads.' : '');
    note.textContent = msg; note.hidden = !msg; note.classList.toggle('mp-err', !!M.err);
  }
  function renderIndex() {
    while (idx.firstChild) idx.removeChild(idx.firstChild);
    M.hubs.forEach(function (h) {
      var b = el('button', 'mp-it'); b.type = 'button'; b.dataset.id = h.id;
      var age = Date.now() / 1000 - h.ts;
      var k = el('i', 'mp-k-plaza' + (age < 86400 ? ' hot' : '')); k.setAttribute('aria-hidden', 'true'); b.appendChild(k);
      b.appendChild(el('span', 'mp-it-l', (h.t.tag ? '[' + h.t.tag + '] ' : '') + (h.t.title || '')));
      b.appendChild(el('span', 'mono mp-it-m', (h.ts ? ago(h.ts) : '') + (CHATS ? ' · ' + h.lots.length : '')));
      idx.appendChild(b);
    });
    mark();
  }
  idx.addEventListener('click', function (e) { var b = e.target.closest('button[data-id]'); if (b) focusOn(b.dataset.id); });

  /* ---- start once the block is on screen (or the Map tab is opened); stop polling while the page is hidden ---- */
  function start() { if (started) return; started = true; load(); }
  if (window.IntersectionObserver) new IntersectionObserver(function (es) { if (es.some(function (x) { return x.isIntersecting; })) start(); }, { rootMargin: '600px 0px' }).observe(sec);
  else start();
  function onHash() { if (location.hash === '#map') start(); }
  window.addEventListener('hashchange', onHash); onHash();
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) clearTimeout(timer); else if (started) load();
  });
  window.PWMap = { state: state, show: start };
})();
