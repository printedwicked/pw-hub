/*
  Threads view of the control panel: open threads with a freshness meter, a thread view with restore / move to
  the old bin, the old bin with purge dates, chats per thread, and the route tester. Talks to api.php only.
*/
(function () {
  'use strict';
  var root = document.getElementById('cp'); if (!root) return;
  // names, links and modules from index.php's #pw-panel JSON (panel-config.php); cp.js has usually parsed it already
  var P = window.PW_PANEL || (function () {
    try { return JSON.parse(document.getElementById('pw-panel').textContent); } catch (e) { return {}; }
  })();
  var NM = P.names || {}, CHATS = !!(P.modules || {}).chat_sync, ARCHIVE = NM.archive || 'the archive';
  var CHAT_URL = (P.links || {}).claude_chat || '', SYNC = NM.chat_sync || 'the chat sync extension';
  var BASE = root.dataset.base || '/hub/', CSRF = root.dataset.csrf || '';
  var $ = function (s) { return document.querySelector(s); };
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function api(q, body) {
    return fetch(BASE + 'api.php?a=' + q, {
      method: body ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store',
      headers: body ? { 'Content-Type': 'application/json', 'X-CSRF': CSRF } : {},
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) { return r.json().catch(function () { return { ok: false, error: 'HTTP ' + r.status }; }); },
            function () { return { ok: false, error: 'could not reach the panel' }; });
  }
  var DAY = 864e5, STALE = 14, busy = 0, picking = 0, CH = null, VIEW = 0;
  function day(s) { return (s || '').slice(0, 10); }
  function ago(s) { var t = Date.parse(s); return isNaN(t) ? null : Math.max(0, (Date.now() - t) / DAY); }
  function when(s) {
    var t = Date.parse(s); if (isNaN(t)) return '';
    var m = Math.max(0, (Date.now() - t) / 6e4);
    return m < 1 ? 'just now' : m < 60 ? Math.floor(m) + ' min ago' : m < 1440 ? Math.floor(m / 60) + ' h ago' : Math.floor(m / 1440) + 'd ago';
  }
  var UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

  /* ---- chat registry (hub 1.10) ---- */
  function byThread() {
    var m = {}; (CH ? CH.chats : []).forEach(function (c) { if (c.thread_id) (m[c.thread_id] = m[c.thread_id] || []).push(c); });
    return m;
  }
  function chatLink(c) {
    var a = el('a', 'ch-link', c.title || '(untitled chat)');
    if (CHAT_URL && UUID.test(c.uuid)) { a.href = CHAT_URL + c.uuid; a.target = '_blank'; a.rel = 'noopener noreferrer'; }
    return a;
  }
  // the one-tap move: pick a thread and the chat moves; picking its own thread confirms a review
  function mover(c, out) {
    var s = el('select', 'ch-move'); s.setAttribute('aria-label', 'Move ' + (c.title || 'chat') + ' to thread');
    var tl = (CH.threads || []).slice().sort(function (a, b) { return (a.tag || a.title).localeCompare(b.tag || b.title); });
    tl.forEach(function (t) {
      var o = el('option', '', '[' + (t.tag || '?') + '] ' + t.title + (t.status !== 'open' ? ' (' + t.status + ')' : ''));
      o.value = String(t.id); if (t.id === c.thread_id) o.selected = true; s.appendChild(o);
    });
    if (!c.thread_id) { var o0 = el('option', '', 'Pick a thread…'); o0.value = ''; o0.selected = true; o0.disabled = true; s.insertBefore(o0, s.firstChild); }
    s.onfocus = function () { picking = 1; }; s.onblur = function () { picking = 0; };
    s.onchange = function () { move(c, +s.value, s, out); };
    return s;
  }
  function move(c, tid, s, out) {
    if (!tid) return;
    s.disabled = true; out.className = 'muted'; out.textContent = '…';
    api('chat_move', { uuid: c.uuid, thread: tid }).then(function (r) {
      s.disabled = false;
      if (!r.ok) { out.className = 'th-bad'; out.textContent = r.error || 'move failed'; return; }
      out.className = 'ok-t'; out.textContent = (tid === c.thread_id ? 'kept in ' : 'moved to ') + '[' + r.tag + ']' + (r.retag ? ' · retagged on next sync' : '');
      setTimeout(function () { picking = 0; load().then(function () { if (VIEW) open(VIEW, true); }); }, 700);
    });
  }
  function chatRow(c, review) {
    var row = el('div', 'ch-row' + (review ? ' ch-rev' : ''));
    var top = el('div', 'ch-top'); top.appendChild(chatLink(c));
    top.appendChild(el('span', 'muted mono ch-when', when(c.updated))); row.appendChild(top);
    if (review && c.why) row.appendChild(el('div', 'th-meta ch-why', c.why));
    if (review && c.excerpt) row.appendChild(el('div', 'ch-ex', c.excerpt));
    var act = el('div', 'ch-act'), out = el('span', 'muted');
    act.appendChild(mover(c, out));
    if (review && c.thread_id) {
      var k = el('button', 'mini ok', 'Keep here'); k.type = 'button';
      k.onclick = function () { k.disabled = true; move(c, c.thread_id, k, out); };
      act.appendChild(k);
    }
    act.appendChild(out); row.appendChild(act);
    return row;
  }
  function renderChats(r) {
    if (!CHATS) { CH = null; return; }   // module chat_sync off: no registry line or review pile (index.php leaves them out)
    var line = $('#ch-line'), box = $('#ch-review');
    CH = r.chats || null;
    if (!CH) { line.textContent = r.chats_err ? 'Chats: ' + r.chats_err : ''; box.hidden = true; return; }
    var n = CH.counts || {}, ls = CH.last_sync;
    line.textContent = (n.chats || 0) + ' chats, ' + (n.routed || 0) + ' routed, last sync ' +
      (ls ? when(ls.at) + ' (' + (ls.at || '').replace('T', ' ').slice(0, 16) + ' UTC)' : 'never: load ' + SYNC + ' in Chrome');
    line.className = 'mono th-meta ch-line' + (!ls || ls.ago_s > 3600 ? ' th-bad' : '');
    var pile = CH.chats.filter(function (c) { return c.state !== 'routed'; });
    box.hidden = false; box.textContent = '';
    var h = el('h3', 'lbl ch-h', 'Unrouted / needs review '); h.appendChild(el('span', 'th-n mono', pile.length ? String(pile.length) : 'none'));
    box.appendChild(h);
    if (!pile.length) box.appendChild(el('p', 'muted ch-empty', 'Every chat is in its thread.'));
    pile.forEach(function (c) { box.appendChild(chatRow(c, true)); });
    var um = CH.unmapped_tags || {}, keys = Object.keys(um);
    if (keys.length) box.appendChild(el('p', 'muted th-meta ch-um', 'Tags with no hub thread (filed in Misc): ' +
      keys.map(function (k) { return '[' + k + '] ' + um[k]; }).join(' · ')));
  }

  /* ---- grid: one card per open thread (plus any binned/closed one that still has chats),
          freshness meter = days left before the old bin ---- */
  function render(r) {
    if (picking) return;                 // a move picker is open: don't pull the list out from under it
    STALE = r.stale_days || 14;
    renderChats(r);
    $('#th-n').textContent = r.thread_count + ' open';
    var g = $('#th-grid'); g.textContent = '';
    var bt = byThread(), seen = {}, list = r.threads.slice();
    list.forEach(function (t) { seen[t.id] = 1; });
    (CH ? CH.threads : []).forEach(function (t) { if (!seen[t.id] && bt[t.id]) { list.push(t); seen[t.id] = 1; } });
    var tags = {}; (CH ? CH.threads : []).forEach(function (t) { tags[t.id] = t; });
    list.forEach(function (t) {
      var a = ago(t.updated), left = a == null ? STALE : Math.max(0, STALE - a), mine = bt[t.id] || [];
      var info = tags[t.id] || t, tag = info.tag || t.tag;
      var c = el('div', 'th-card');
      var hb = el('button', 'th-card-h'); hb.type = 'button';
      if (tag) hb.appendChild(el('span', 'th-tag mono', '[' + tag + ']'));
      hb.appendChild(el('b', '', t.title));
      if (t.summary) hb.appendChild(el('span', 'th-sum', t.summary));
      hb.onclick = function () { open(t.id); };
      c.appendChild(hb);
      if (info.status && info.status !== 'open') c.appendChild(el('span', 'th-st th-st-' + info.status, info.status));
      else { var m = el('span', 'th-meter'), f = el('i'); f.style.width = (left / STALE * 100).toFixed(0) + '%';
             f.className = left < 3 ? 'warn' : ''; m.appendChild(f); c.appendChild(m); }
      if (mine.length) {
        var ul = el('ul', 'ch-mini');
        mine.slice(0, 3).forEach(function (x) { var li = el('li'); li.appendChild(chatLink(x)); ul.appendChild(li); });
        c.appendChild(ul);
      }
      c.appendChild(el('span', 'th-meta mono', '#' + t.id + ' · ' + (CH ? mine.length + ' chat' + (mine.length === 1 ? '' : 's') + ' · ' : '') +
        (t.n != null ? t.n + ' notes · ' : '') + (a == null ? '' : a < 1 ? 'today' : Math.floor(a) + 'd ago') +
        (!info.status || info.status === 'open' ? (left < 3 ? ' · bins in ' + Math.ceil(left) + 'd' : '') : '')));
      g.appendChild(c);
    });
    renderOld(r);
  }

  /* ---- thread view ---- */
  function open(id, quiet) {
    VIEW = id;
    var v = $('#th-view'); v.hidden = false; if (!quiet) { v.textContent = ''; v.appendChild(el('p', 'muted', 'Loading #' + id + '…')); }
    api('thread&id=' + id).then(function (r) {
      v.textContent = '';
      if (!r.ok) { v.appendChild(el('p', 'th-bad', r.error || 'could not load #' + id)); return; }
      var t = r.thread, h = el('div', 'card-h');
      h.appendChild(el('h3', 'th-title', '#' + t.id + ' · ' + t.title));
      var x = el('button', 'mini', 'Close'); x.type = 'button'; x.onclick = function () { v.hidden = true; VIEW = 0; }; h.appendChild(x);
      v.appendChild(h);
      if (t.summary) v.appendChild(el('p', 'th-sum', t.summary));
      var act = el('div', 'th-act'), out = el('span', 'muted');
      act.appendChild(el('span', 'th-st th-st-' + t.status, t.status));
      if (t.status === 'old') act.appendChild(el('span', 'muted mono', 'binned ' + day(t.old_since) + ' · deleted after ' + day(t.purge_after)));
      if (t.status === 'open') act.appendChild(binBtn(t.id, 'old', 'Move to old bin', out));
      else act.appendChild(binBtn(t.id, 'restore', 'Restore', out, 'ok'));
      act.appendChild(out); v.appendChild(act);
      if (CH) {
        var mine = byThread()[t.id] || [];
        v.appendChild(el('h4', 'lbl ch-h', 'Chats · ' + mine.length));
        if (!mine.length) v.appendChild(el('p', 'muted', 'No claude.ai chats in this thread yet.'));
        mine.forEach(function (c) { v.appendChild(chatRow(c, c.state !== 'routed')); });
        v.appendChild(el('h4', 'lbl ch-h', 'Notes'));
      }
      (r.entries || []).forEach(function (e) {
        var n = el('div', 'th-note');
        n.appendChild(el('div', 'th-meta mono', (e.at || '').replace('T', ' ').slice(0, 16) + ' · ' + e.source));
        n.appendChild(el('pre', '', e.text)); v.appendChild(n);
      });
      if (!quiet) v.scrollIntoView({ block: 'start', behavior: 'smooth' });
    });
  }
  function binBtn(id, action, label, out, cls) {
    var b = el('button', 'mini' + (cls ? ' ' + cls : ''), label); b.type = 'button';
    b.onclick = function () {
      b.disabled = true; busy++; out.className = 'muted'; out.textContent = '…';
      api('bin', { thread: id, action: action }).then(function (r) {
        busy = Math.max(0, busy - 1);
        if (!r.ok) { b.disabled = false; out.className = 'th-bad'; out.textContent = r.error || 'failed'; return; }
        out.textContent = action === 'restore' ? 'open again' : action === 'old' ? 'moved to the old bin' : 'deleted · history in ' + ARCHIVE;
        load(); if (action !== 'purge') setTimeout(function () { open(id); }, 300); else { $('#th-view').hidden = true; VIEW = 0; }
      });
    };
    return b;
  }

  /* ---- old bin ---- */
  function renderOld(r) {
    var box = $('#ob-list'); if (busy) return;
    var list = r.old || [];
    $('#ob-n').textContent = list.length ? list.length + ' binned' : 'empty';
    $('#ob-rule').textContent = 'Threads nobody has discussed for ' + STALE + ' days. Raising the topic in a chat, a note or a merged PR brings one straight back. ' +
      'Each is deleted ' + Math.round(r.retention_days || 183) + ' days after binning; its history goes to ' + (r.archive_where || ARCHIVE) + ' first.';
    box.textContent = '';
    list.forEach(function (t) {
      var row = el('div', 'th-orow');
      var name = el('button', 'th-oname', '#' + t.id + ' ' + t.title); name.type = 'button'; name.onclick = function () { open(t.id); };
      row.appendChild(name);
      row.appendChild(el('span', 'muted mono', t.n + ' notes · binned ' + day(t.old_since) + ' · deleted after ' + day(t.purge_after)));
      var out = el('span', 'muted'), act = el('span', 'th-act');
      act.appendChild(binBtn(t.id, 'restore', 'Restore', out, 'ok'));
      var del = el('button', 'mini no', 'Delete now'), armed = 0; del.type = 'button';
      del.onclick = function () {
        if (!armed) { busy++; armed = setTimeout(function () { armed = 0; busy = Math.max(0, busy - 1); del.textContent = 'Delete now'; }, 5000); del.textContent = 'Tap again to delete #' + t.id; return; }
        clearTimeout(armed); armed = 0; del.disabled = true; out.textContent = 'saving to ' + ARCHIVE + ', then deleting…';
        api('bin', { thread: t.id, action: 'purge' }).then(function (r) {
          busy = Math.max(0, busy - 1); if (VIEW === t.id) { VIEW = 0; $('#th-view').hidden = true; }
          if (!r.ok) { del.disabled = false; del.textContent = 'Delete now'; out.className = 'th-bad'; out.textContent = r.error || 'failed'; return; }
          out.textContent = 'deleted · history in ' + ARCHIVE; row.classList.add('gone'); setTimeout(load, 1500);
        });
      };
      act.appendChild(del); act.appendChild(out); row.appendChild(act); box.appendChild(row);
    });
  }

  /* ---- route tester: score bars, files nothing ---- */
  $('#th-route').addEventListener('submit', function (e) {
    e.preventDefault();
    var out = $('#th-routed'); out.textContent = 'routing…';
    api('route', { text: e.target.text.value }).then(function (r) {
      out.textContent = '';
      if (!r.ok) { out.appendChild(el('p', 'th-bad', r.error || 'route failed')); return; }
      out.appendChild(el('p', 'mono th-meta', r.decision + ' · ' + r.model + ' · joins at ≥ ' + r.thresholds.match));
      r.candidates.forEach(function (c) {
        var row = el('button', 'th-rt'); row.type = 'button'; row.onclick = function () { open(c.thread_id); };
        var bar = el('span', 'th-bar'), f = el('i'); f.style.width = Math.max(2, Math.min(100, (c.score - 0.3) / 0.5 * 100)).toFixed(0) + '%';
        if (c.score >= r.thresholds.match) f.className = 'hit';
        bar.appendChild(f);
        row.appendChild(el('span', 'mono', c.score.toFixed(3))); row.appendChild(bar);
        row.appendChild(el('span', '', c.title + (c.status === 'old' ? ' (old bin)' : ''))); out.appendChild(row);
      });
    });
  });

  var timer = 0;
  function load() {
    clearTimeout(timer);
    return api('threads').then(function (r) {
      if (r.ok) render(r); else $('#th-grid').textContent = r.error || 'hub unreachable';
      if (!document.hidden) timer = setTimeout(load, 30000);
    });
  }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) load(); else clearTimeout(timer); });
  window.PWThreads = { open: open };     // the Net tab's readout opens a thread here (net.js)
  load();
})();
