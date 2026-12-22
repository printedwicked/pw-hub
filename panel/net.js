/*
  Net tab of the control panel: one canvas where every open hub thread is a neuron (size and brightness fall off
  with idle time; threads active in the last hour pulse), coloured by area. Net view: a force layout whose synapses
  are the router's own nearest neighbours. Layered view (the toggle): INPUT (chat sources) -> ROLES -> THREADS ->
  MACHINES, from routing and job records. A click (or the arrow keys) picks a neuron; the readout under the net says
  what it is, with a link to the thread.
  Data: api.php?a=net (the hub's /api/net), polled every 30 s while the Net view shows; no model calls, nothing writes.
  prefers-reduced-motion: no animation loop, a static frame redrawn on each change. Titles are typed by people and
  agents: canvas text and textContent only, never markup.
*/
(function () {
  'use strict';
  var root = document.getElementById('cp'), sec = document.getElementById('t-net');
  if (!root || !sec) return;
  var $ = function (s) { return sec.querySelector(s); };
  var cv = $('#nt-cv'), box = $('#nt-view'), read = $('#nt-read'), note = $('#nt-note'), meta = $('#nt-meta');
  if (!cv || !cv.getContext || !box) return;
  var cx = cv.getContext('2d'), BASE = root.dataset.base || '/hub/', ROOT = document.documentElement, TPOLL = 30000;
  var RMQ = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  var RM = function () { return !!(RMQ && RMQ.matches); };
  var AREA = { systems: '#4de3ff', shop: '#ff5fd2', work: '#ffb347', personal: '#8a9bb5' };
  var KIND = { i: '#9ad8ff', r: '#c3a6ff', m: '#7dffb0' }, KNAME = { i: 'INPUT', r: 'ROLE', m: 'MACHINE' };
  var COLS = ['INPUT', 'ROLES', 'THREADS', 'MACHINES'];
  var FONT = '"IBM Plex Mono", ui-monospace, Consolas, monospace';

  function api(q) {
    return fetch(BASE + 'api.php?a=' + q, { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json().catch(function () { return { ok: false, error: 'HTTP ' + r.status }; }); },
            function () { return { ok: false, error: 'could not reach the panel' }; });
  }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  var cut = function (s, n) { s = String(s || ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
  function idle(s) {
    s = Math.max(0, s);
    return s < 60 ? 'now' : s < 3600 ? Math.floor(s / 60) + 'm' : s < 86400 ? Math.floor(s / 3600) + 'h' : Math.floor(s / 86400) + 'd';
  }
  function hash(s) { var h = 2166136261; for (var i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; }
  function rgba(hex, a) {
    var n = parseInt(hex.slice(1), 16);
    return 'rgba(' + (n >> 16) + ',' + (n >> 8 & 255) + ',' + (n & 255) + ',' + Math.max(0, Math.min(1, a)).toFixed(3) + ')';
  }
  var clamp = function (v, a, b) { return v < a ? a : v > b ? b : v; };

  /* ---- the data: nodes (t: thread, i: input, r: role, m: machine) and links (s: synapse, r/m/i: routing, jobs) ---- */
  var D = null, N = [], E = [], BY = {}, TH = [], at0 = 0, sel = null, hov = null;
  var mode = 0, mt = 0;                     // 0 Net, 1 Layered; mt follows mode over ~0.9 s
  try { mode = localStorage.getItem('pw-net-mode') === 'layer' ? 1 : 0; } catch (e) { /* private mode */ }
  mt = mode;
  function age(n) { return n.idle + (Date.now() / 1000 - at0); }
  function bright(n) { return clamp(1 - Math.log10(1 + age(n) / 600) / 3.2, 0.18, 1); }

  function build(r) {
    var old = BY, seen = {};
    D = r; BY = {}; N = []; E = []; at0 = Date.now() / 1000;
    function node(k, kind, o) {
      var n = old[k] || { k: k, ux: NaN, uy: NaN };
      n.kind = kind; n.deg = 0;
      Object.keys(o).forEach(function (x) { n[x] = o[x]; });
      BY[k] = n; N.push(n);
      return n;
    }
    function aux(kind, name) { return BY[kind + ':' + name] || node(kind + ':' + name, kind, { name: String(name), uses: 0 }); }
    function link(a, b, w, kind) {
      if (!a || !b || a === b) return;
      var key = kind + (a.k < b.k ? a.k + '|' + b.k : b.k + '|' + a.k);
      if (seen[key]) { seen[key].w = Math.max(seen[key].w, w); return; }
      seen[key] = { a: a, b: b, w: w, kind: kind, seed: (hash(key) % 997) / 997 };
      E.push(seen[key]);
    }
    var fireS = +r.fire_s || 3600, floor = +r.floor || 0;
    TH = (r.threads || []).slice().sort(function (a, b) { return (+a.idle_s || 0) - (+b.idle_s || 0); }).map(function (t, i) {
      var s = +t.idle_s || 0;
      return node('t:' + t.id, 't', { id: t.id, title: t.title || '#' + t.id, tag: t.tag || '', area: Object.prototype.hasOwnProperty.call(AREA, t.group || t.area) ? t.group || t.area : 'systems',
                                      idle: s, fire: !!t.fire || s < fireS, rank: i, raw: t, inp: {} });
    });
    (r.inputs || []).forEach(function (x) { aux('i', x); });
    (r.roles || []).forEach(function (x) { aux('r', x); });
    (r.machines || []).forEach(function (x) { aux('m', x); });
    TH.forEach(function (n) {
      var t = n.raw;
      (t.nb || []).forEach(function (p) { if (+p[1] >= floor) link(n, BY['t:' + p[0]], +p[1], 's'); });
      (t.roles || []).forEach(function (p) { var o = aux('r', p[0]); o.uses++; link(o, n, +p[1] || 1, 'r'); });
      (t.workers || []).forEach(function (p) { var o = aux('m', p[0]); o.uses++; link(n, o, +p[1] || 1, 'm'); });
      // the chat sources feed the roles that took the thread's work (INPUT -> ROLES); a thread no role took is fed directly
      (t.inputs || []).forEach(function (p) {
        var o = aux('i', p[0]); o.uses++; n.inp[o.k] = 1;
        if ((t.roles || []).length) t.roles.forEach(function (q) { link(o, BY['r:' + q[0]], +p[1] || 1, 'i'); });
        else link(o, n, +p[1] || 1, 'i');
      });
    });
    E.forEach(function (e) { if (e.kind === 's') { e.a.deg++; e.b.deg++; } });
    if (sel && !BY[sel.k]) sel = null; else if (sel) sel = BY[sel.k];
    sim(Object.keys(old).length ? 90 : 320);
    place();
    readout();
    var nf = TH.filter(function (n) { return n.fire; }).length, ns = E.filter(function (e) { return e.kind === 's'; }).length;
    cv.setAttribute('aria-label', 'Router net: ' + TH.length + ' open threads, ' + nf + ' firing in the last hour, ' + ns + ' synapses');
    if (meta) meta.textContent = (r.model || 'embedding') + ' neighbours ≥ ' + floor.toFixed(2) + ' · every 30 s';
  }

  /* ---- layout: a Fruchterman-Reingold net in a box of the canvas' aspect (unit space, warm-started on every poll),
     stretched to fill the canvas; the layered columns are placed in pixels ---- */
  var W = 0, H = 0, DPR = 1, grid = null, simA = 0;
  var PAD = { l: 44, r: 44, t: 86, b: 64 };
  function sim(iters) {
    var n = TH.length; if (!n) return;
    var A = clamp((W || 1200) / (H || 700), 0.55, 3), k = Math.sqrt(4 * A / n) * 0.72;
    var anc = { systems: [-0.3 * A, -0.28], shop: [0.3 * A, -0.28], work: [0.3 * A, 0.32], personal: [-0.3 * A, 0.32] };
    var syn = E.filter(function (e) { return e.kind === 's'; });
    simA = A;
    TH.forEach(function (a) {
      if (isNaN(a.ux)) { var h = hash('p' + a.id); a.ux = ((h % 1000) / 500 - 1) * A * 0.8; a.uy = ((Math.floor(h / 1000) % 1000) / 500 - 1) * 0.8; }
    });
    for (var it = 0; it < iters; it++) {
      var temp = 0.1 * (1 - it / iters) + 0.004;
      TH.forEach(function (a) { a.dx = 0; a.dy = 0; });
      for (var i = 0; i < n; i++) {
        for (var j = i + 1; j < n; j++) {
          var a = TH[i], b = TH[j], dx = a.ux - b.ux, dy = a.uy - b.uy, d = Math.sqrt(dx * dx + dy * dy) + 1e-3, f = k * k / d / d;
          a.dx += dx * f; a.dy += dy * f; b.dx -= dx * f; b.dy -= dy * f;
        }
      }
      syn.forEach(function (e) {
        var a = e.a, b = e.b, dx = a.ux - b.ux, dy = a.uy - b.uy, d = Math.sqrt(dx * dx + dy * dy) + 1e-3, f = d / k * (0.4 + e.w);
        a.dx -= dx * f; a.dy -= dy * f; b.dx += dx * f; b.dy += dy * f;
      });
      TH.forEach(function (a) {
        var p = anc[a.area];
        a.dx += (p[0] - a.ux) * k * 0.5; a.dy += (p[1] - a.uy) * k * 0.5;
        var m = Math.sqrt(a.dx * a.dx + a.dy * a.dy) || 1, s = Math.min(m, temp) / m;
        a.ux = clamp(a.ux + a.dx * s, -A, A); a.uy = clamp(a.uy + a.dy * s, -1, 1);
      });
    }
  }
  function place() {
    var L = PAD.l, R = W - PAD.r, T = PAD.t, B = H - PAD.b;
    var x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    TH.forEach(function (n) { x0 = Math.min(x0, n.ux); x1 = Math.max(x1, n.ux); y0 = Math.min(y0, n.uy); y1 = Math.max(y1, n.uy); });
    TH.forEach(function (n) {
      n.nx = x1 > x0 ? L + (n.ux - x0) / (x1 - x0) * (R - L) : (L + R) / 2;
      n.ny = y1 > y0 ? T + (n.uy - y0) / (y1 - y0) * (B - T) : (T + B) / 2;
    });
    var by = function (kind) {
      return N.filter(function (n) { return n.kind === kind; }).sort(function (a, b) { return b.uses - a.uses || (a.name < b.name ? -1 : 1); });
    };
    [by('i'), by('r'), TH, by('m')].forEach(function (c, ci) {
      var x = L + (R - L) * (ci + 0.5) / 4 - (ci === 2 ? (R - L) / 16 : 0);
      c.forEach(function (n, j) { n.lx = x; n.ly = c.length === 1 ? (T + B) / 2 : T + (B - T) * (j + 0.5) / c.length; });
    });
  }
  function size() {
    var r = box.getBoundingClientRect(), w = Math.round(r.width), h = Math.round(r.height);
    if (!w || !h) return;
    DPR = Math.min(2, window.devicePixelRatio || 1);
    if (w !== W || h !== H) {
      W = w; H = h; cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
      grid = document.createElement('canvas'); grid.width = cv.width; grid.height = cv.height;
      var g = grid.getContext('2d'); g.scale(DPR, DPR);
      var v = g.createRadialGradient(W / 2, H / 2, 0, W / 2, H / 2, Math.max(W, H) * 0.7);
      v.addColorStop(0, 'rgba(18,48,66,.28)'); v.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = v; g.fillRect(0, 0, W, H);
      g.fillStyle = 'rgba(77,227,255,.09)';
      for (var x = 12; x < W; x += 24) for (var y = 12; y < H; y += 24) g.fillRect(x, y, 1, 1);
      if (Math.abs(W / H - simA) / (simA || 1) > 0.15) sim(80);
      place();
    }
    kick();
  }

  /* ---- drawing ---- */
  var last = 0, raf = 0, on = false;
  function ease(t) { return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2; }
  function ctrl(e, a, b) {
    var mx = (a.px + b.px) / 2, my = (a.py + b.py) / 2, dx = b.px - a.px, dy = b.py - a.py, c = (e.kind === 's' ? 0.2 : 0.07) * (e.seed < 0.5 ? -1 : 1);
    return [mx - dy * c, my + dx * c];
  }
  function at(a, c, b, u) {
    var v = 1 - u;
    return [v * v * a.px + 2 * v * u * c[0] + u * u * b.px, v * v * a.py + 2 * v * u * c[1] + u * u * b.py];
  }
  function lit() {
    var s = {}; if (!sel) return s;
    s[sel.k] = 1;
    E.forEach(function (e) { if (e.a === sel) s[e.b.k] = 1; else if (e.b === sel) s[e.a.k] = 1; });
    if (sel.kind === 't') Object.keys(sel.inp).forEach(function (k) { s[k] = 1; });
    return s;
  }
  function edgeOn(e, L) {
    if (!sel) return false;
    if (e.a === sel || e.b === sel) return true;
    // a thread's path through the layers: its chat sources into its roles
    return sel.kind === 't' && e.kind === 'i' && sel.inp[e.a.k] && L[e.b.k] && e.b.kind === 'r';
  }
  function hex(x, y, r) {
    cx.beginPath();
    for (var i = 0; i < 6; i++) { var a = Math.PI / 3 * i + Math.PI / 6; cx[i ? 'lineTo' : 'moveTo'](x + r * Math.cos(a), y + r * Math.sin(a)); }
    cx.closePath();
  }
  function brackets(x, y, s, len, col) {
    cx.strokeStyle = col; cx.beginPath();
    [[-1, -1], [1, -1], [1, 1], [-1, 1]].forEach(function (q) {
      var px = x + q[0] * s, py = y + q[1] * s;
      cx.moveTo(px, py - q[1] * len); cx.lineTo(px, py); cx.lineTo(px - q[0] * len, py);
    });
    cx.stroke();
  }
  function frame(now) {
    var still = RM(), t = still ? 0 : now / 1000, dt = last ? Math.min(0.1, (now - last) / 1000) : 0;
    last = now;
    if (still) mt = mode; else if (mt !== mode) mt = mode > mt ? Math.min(mode, mt + dt / 0.9) : Math.max(mode, mt - dt / 0.9);
    var e = ease(mt), S = clamp(Math.min(W, H) / 760, 0.75, 1.35), L = lit(), dim = sel ? 0.16 : 1;
    cx.setTransform(DPR, 0, 0, DPR, 0, 0);
    cx.fillStyle = '#04070d'; cx.fillRect(0, 0, W, H);
    if (grid) cx.drawImage(grid, 0, 0, W, H);
    N.forEach(function (n) {
      if (n.kind === 't') { n.px = n.nx + (n.lx - n.nx) * e; n.py = n.ny + (n.ly - n.ny) * e; n.b = bright(n); n.pr = S * (2.4 + 5 * n.b); n.vis = 1; }
      else { n.px = n.lx; n.py = n.ly; n.b = 1; n.pr = S * 7; n.vis = e; }
    });
    if (e > 0.02) {                                   // the layers' headings
      cx.font = '600 10px ' + FONT; cx.textAlign = 'center'; cx.fillStyle = rgba('#4de3ff', 0.55 * e);
      var Lx = PAD.l, Rx = W - PAD.r;
      COLS.forEach(function (c, ci) {
        var x = Lx + (Rx - Lx) * (ci + 0.5) / 4 - (ci === 2 ? (Rx - Lx) / 16 : 0);
        cx.fillText('[ ' + c + ' ]', x, PAD.t - 22);
        cx.fillRect(x - 24, PAD.t - 15, 48, 1);
      });
    }
    // links
    cx.lineCap = 'round';
    E.forEach(function (ed) {
      var a = ed.a, b = ed.b, vis = ed.kind === 's' ? 1 - 0.8 * e : e;
      if (vis < 0.01) { ed.alpha = 0; return; }
      var on2 = edgeOn(ed, L), base = ed.kind === 's' ? 0.14 + 0.5 * Math.max(a.b, b.b) : 0.26;
      ed.alpha = vis * (sel ? (on2 ? 0.85 : base * dim) : base);
      var c = ctrl(ed, a, b), col = ed.kind === 's' ? AREA[(a.b >= b.b ? a : b).area] : ed.kind === 'm' ? KIND.m : ed.kind === 'r' ? KIND.r : KIND.i;
      ed.c = c;
      cx.strokeStyle = rgba(col, ed.alpha);
      cx.lineWidth = ed.kind === 's' ? clamp(0.6 + (ed.w - (+D.floor || 0.6)) * 7, 0.6, 2.4) : 0.6 + Math.min(ed.w, 8) * 0.15;
      cx.beginPath(); cx.moveTo(a.px, a.py); cx.quadraticCurveTo(c[0], c[1], b.px, b.py); cx.stroke();
    });
    // pulses: bright dots with a short trail, out of each firing thread along its links
    E.forEach(function (ed) {
      if (!ed.alpha || ed.alpha < 0.05 || !(ed.a.fire || ed.b.fire)) return;
      if (sel && !edgeOn(ed, L)) return;
      var rev = ed.kind === 's' ? !ed.a.fire : false, u0 = (t * (0.28 + ed.seed * 0.2) + ed.seed) % 1;
      var col = ed.kind === 's' ? AREA[(ed.a.fire ? ed.a : ed.b).area] : KIND[ed.kind];
      for (var j = 6; j >= 0; j--) {
        var u = u0 - j * 0.022; if (u < 0) continue;
        var p = at(ed.a, ed.c, ed.b, rev ? 1 - u : u);
        cx.fillStyle = rgba(j ? col : '#eaffff', (j ? 0.5 * (1 - j / 7) : 0.95) * Math.min(1, ed.alpha * 2));
        cx.beginPath(); cx.arc(p[0], p[1], (j ? 1.6 - j * 0.15 : 2.2) * S, 0, 7); cx.fill();
      }
    });
    // neurons and hexagons
    N.forEach(function (n) {
      if (n.vis < 0.01) return;
      var a = n.vis * (sel && !L[n.k] ? 0.25 : 1), col = n.kind === 't' ? AREA[n.area] : KIND[n.kind];
      if (n.kind !== 't') {
        hex(n.px, n.py, n.pr);
        cx.fillStyle = rgba('#04070d', 0.9 * a); cx.fill();
        cx.lineWidth = 1.2; cx.strokeStyle = rgba(col, 0.85 * a); cx.shadowColor = col; cx.shadowBlur = 8 * a; cx.stroke();
        cx.shadowBlur = 0;
        hex(n.px, n.py, n.pr * 0.38); cx.fillStyle = rgba(col, 0.7 * a); cx.fill();
        return;
      }
      cx.shadowColor = col; cx.shadowBlur = 16 * n.b * S * a;
      cx.fillStyle = rgba(col, (0.35 + 0.65 * n.b) * a);
      cx.beginPath(); cx.arc(n.px, n.py, n.pr, 0, 7); cx.fill();
      cx.shadowBlur = 0;
      cx.lineWidth = 1; cx.strokeStyle = rgba(col, (0.2 + 0.45 * n.b) * a);
      cx.beginPath(); cx.arc(n.px, n.py, n.pr * 1.9, 0, 7); cx.stroke();
      if (n.fire) {
        var ph = (t * 0.7 + n.id * 0.137) % 1;
        cx.strokeStyle = rgba(col, (still ? 0.35 : (1 - ph) * 0.6) * a);
        cx.beginPath(); cx.arc(n.px, n.py, n.pr * (1.9 + (still ? 0.8 : ph * 2.4)), 0, 7); cx.stroke();
        var a0 = t * 1.6 + n.id;
        cx.lineWidth = 1.6; cx.strokeStyle = rgba(col, 0.9 * a);
        cx.beginPath(); cx.arc(n.px, n.py, n.pr * 2.6, a0, a0 + 1.7); cx.stroke();
        cx.beginPath(); cx.arc(n.px, n.py, n.pr * 2.6, a0 + Math.PI, a0 + Math.PI + 0.5); cx.stroke();
      }
    });
    // labels: the hexagons, and the threads with room for one (the newest in the net, the whole column when it fits)
    cx.font = '10px ' + FONT; cx.textBaseline = 'middle';
    var room = TH.length ? (H - PAD.t - PAD.b) / TH.length : 0, few = Math.max(6, Math.round(W * H / 90000));
    N.forEach(function (n) {
      var on3 = sel === n || hov === n, a;
      if (n.kind !== 't') {
        if (n.vis < 0.05) return;
        a = n.vis * (sel && !L[n.k] ? 0.3 : 0.85);
        cx.textAlign = 'center'; cx.fillStyle = rgba(KIND[n.kind], a);
        cx.fillText(cut(n.name, 18).toUpperCase(), n.px, n.py + n.pr + 10);
        return;
      }
      var show = on3 || (sel && L[n.k]) || (e < 0.5 ? n.rank < few : room >= 11);
      if (!show) return;
      a = on3 ? 1 : (sel && !L[n.k] ? 0.25 : 0.4 + 0.5 * n.b);
      var s = cut(n.title, e < 0.5 ? 28 : 24).toUpperCase(), off = n.pr * (n.fire ? 2.9 : 2.1) + 5;
      var left = n.px + off + cx.measureText(s).width > W - 18;     // no label runs off the right edge
      cx.textAlign = left ? 'right' : 'left'; cx.fillStyle = rgba(on3 ? '#eaffff' : AREA[n.area], a);
      cx.fillText(s, n.px + (left ? -off : off), n.py);
    });
    if (sel && sel.vis > 0.05) brackets(sel.px, sel.py, sel.pr * 2.6 + 6, 6, 'rgba(234,255,255,.9)');
    // scan line, frame brackets, HUD
    if (!still) {
      var sy = (t / 9 % 1) * H, gr = cx.createLinearGradient(0, sy - 70, 0, sy);
      gr.addColorStop(0, 'rgba(77,227,255,0)'); gr.addColorStop(1, 'rgba(77,227,255,.06)');
      cx.fillStyle = gr; cx.fillRect(0, sy - 70, W, 70);
      cx.fillStyle = 'rgba(77,227,255,.16)'; cx.fillRect(0, sy, W, 1);
    }
    cx.lineWidth = 1.5;
    cx.strokeStyle = 'rgba(77,227,255,.55)'; cx.beginPath();
    [[10, 10, 1, 1], [W - 10, 10, -1, 1], [W - 10, H - 10, -1, -1], [10, H - 10, 1, -1]].forEach(function (q) {
      cx.moveTo(q[0], q[1] + q[3] * 20); cx.lineTo(q[0], q[1]); cx.lineTo(q[0] + q[2] * 20, q[1]);
    });
    cx.stroke();
    var nf = TH.filter(function (n) { return n.fire; }).length;
    cx.textAlign = 'left'; cx.textBaseline = 'alphabetic';
    cx.font = '600 11px ' + FONT; cx.fillStyle = 'rgba(200,244,255,.9)';
    cx.fillText('PW HUB // ROUTER NET // ' + TH.length + ' THREADS // ' + nf + ' FIRING', 24, 32);
    cx.font = '10px ' + FONT; cx.fillStyle = 'rgba(77,227,255,.5)';
    cx.fillText((mode ? 'LAYERED' : 'NET') + ' // ' + (D ? 'SYNC ' + new Date(at0 * 1000).toTimeString().slice(0, 5) : 'LINKING…'), 24, 48);
    if (D && !TH.length) { cx.textAlign = 'center'; cx.fillText('NO OPEN THREADS', W / 2, H / 2); }
  }
  function loop(now) {
    raf = 0;
    if (!on) return;
    frame(now);
    if (!RM()) raf = requestAnimationFrame(loop);
  }
  function kick() {                                   // reduced motion: one static frame per change
    if (on && W && (RM() || !raf)) { if (RM()) frame(performance.now()); else raf = requestAnimationFrame(loop); }
  }

  /* ---- picking and the readout ---- */
  function pick(ev) {
    var r = cv.getBoundingClientRect(), x = ev.clientX - r.left, y = ev.clientY - r.top, best = null, bd = Infinity;
    N.forEach(function (n) {
      if (n.vis < 0.5 || n.px == null) return;
      var d = Math.hypot(n.px - x, n.py - y), lim = Math.max(n.pr * 2.2, 14);
      if (d < lim && d < bd) { bd = d; best = n; }
    });
    return best;
  }
  function openThread(id) {
    if (window.PWThreads && window.PWThreads.open) window.PWThreads.open(id);
  }
  function readout() {
    if (!read) return;
    read.textContent = '';
    if (!sel) { read.appendChild(el('span', 'nt-hint', D && TH.length ? 'Select a neuron: click, or the arrow keys' : '')); return; }
    if (sel.kind === 't') {
      var nl = E.filter(function (e) { return e.kind === 's' && (e.a === sel || e.b === sel); }).length;
      read.appendChild(el('span', 'nt-id', '#' + sel.id + ' '));
      read.appendChild(el('b', null, sel.title));
      read.appendChild(el('span', null, ' // idle ' + idle(age(sel)) + ' // ' + nl + (nl === 1 ? ' link' : ' links') + ' // ' + sel.area + (sel.fire ? ' // firing' : '')));
      var a = el('a', null, 'Open thread →');
      a.href = '#threads';
      a.addEventListener('click', function () { openThread(sel.id); });
      read.appendChild(document.createTextNode(' '));
      read.appendChild(a);
      return;
    }
    var nt = E.filter(function (e) { return (e.a === sel || e.b === sel) && (e.a.kind === 't' || e.b.kind === 't'); }).length;
    read.appendChild(el('span', 'nt-id', KNAME[sel.kind] + ' '));
    read.appendChild(el('b', null, sel.name));
    read.appendChild(el('span', null, ' // ' + (sel.kind === 'i' ? sel.uses : nt) + (sel.kind === 'i' ? ' threads fed' : ' threads')));
  }
  function choose(n) { sel = n; readout(); kick(); }
  cv.addEventListener('click', function (ev) { var n = pick(ev); choose(n === sel ? null : n); });
  cv.addEventListener('mousemove', function (ev) {
    var n = pick(ev);
    if (n !== hov) { hov = n; cv.classList.toggle('hov', !!n); kick(); }
  });
  cv.addEventListener('mouseleave', function () { if (hov) { hov = null; cv.classList.remove('hov'); kick(); } });
  cv.addEventListener('keydown', function (ev) {
    if (!TH.length) return;
    var i = sel && sel.kind === 't' ? sel.rank : -1;
    if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') choose(TH[(i + 1) % TH.length]);
    else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') choose(TH[(i - 1 + TH.length) % TH.length]);
    else if (ev.key === 'Escape') choose(null);
    else if (ev.key === 'Enter' && sel && sel.kind === 't') { openThread(sel.id); location.hash = '#threads'; }
    else return;
    ev.preventDefault();
  });
  sec.querySelectorAll('.nt-mode button').forEach(function (b) {
    b.setAttribute('aria-pressed', String((b.dataset.m === 'layer') === !!mode));
    b.addEventListener('click', function () {
      mode = b.dataset.m === 'layer' ? 1 : 0;
      try { localStorage.setItem('pw-net-mode', mode ? 'layer' : 'net'); } catch (e) { /* private mode */ }
      sec.querySelectorAll('.nt-mode button').forEach(function (o) { o.setAttribute('aria-pressed', String(o === b)); });
      if (sel && sel.kind !== 't' && !mode) choose(null);
      kick();
    });
  });

  /* ---- life: runs (draws and polls) only while the Net view shows and the page is visible ---- */
  var timer = 0;
  function load() {
    clearTimeout(timer);
    return api('net').then(function (r) {
      if (r && r.ok) { if (note) note.hidden = true; build(r); }
      else if (note) { note.hidden = false; note.textContent = (r && r.error) || 'hub unreachable'; }
      if (on) timer = setTimeout(load, TPOLL);
      kick();
    });
  }
  function wake() {
    var v = ROOT.getAttribute('data-view') === 'net' && !document.hidden;
    if (v && !on) { on = true; last = 0; size(); load(); kick(); }
    else if (!v && on) { on = false; clearTimeout(timer); if (raf) cancelAnimationFrame(raf); raf = 0; }
  }
  if (window.MutationObserver) new MutationObserver(wake).observe(ROOT, { attributes: true, attributeFilter: ['data-view'] });
  document.addEventListener('visibilitychange', wake);
  window.addEventListener('resize', function () { if (on) size(); });
  if (window.ResizeObserver) new ResizeObserver(function () { if (on) size(); }).observe(box);
  if (RMQ && RMQ.addEventListener) RMQ.addEventListener('change', function () { if (raf) cancelAnimationFrame(raf); raf = 0; kick(); });
  readout();
  wake();
})();
