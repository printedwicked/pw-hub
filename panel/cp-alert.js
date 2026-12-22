/*
  Waiting-on-you alarm for the control panel: while anything waits on the owner, the Waiting card gets a
  moving border, the tab title and favicon change, and (optionally) a sound plays once per new item.
*/
(function () {
  'use strict';
  var root = document.getElementById('cp'), badge = document.getElementById('n-wait');
  if (!root || !badge) return;
  var TITLE = document.title, REMIND = 10 * 60 * 1000;
  var count = 0, flip = false, titleTimer = 0, lastChime = 0, audio = null, unlocked = false;
  var icon = document.querySelector('link[rel~="icon"]'), iconHref = icon ? icon.href : '';

  /* ---- sound: a two-note chime, built in WebAudio (no file to fetch) ---- */
  function unlock() {
    if (unlocked) return; unlocked = true;
    try { audio = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { audio = null; }
    if ('Notification' in window && window.isSecureContext && Notification.permission === 'default') {
      try { Notification.requestPermission(); } catch (e) { /* older API */ }
    }
  }
  ['pointerdown', 'keydown'].forEach(function (ev) { window.addEventListener(ev, unlock, { once: true, capture: true }); });
  function chime() {
    if (!audio) return;
    try {
      if (audio.state === 'suspended') audio.resume();
      [[880, 0], [1320, .18]].forEach(function (n) {
        var o = audio.createOscillator(), g = audio.createGain(), t = audio.currentTime + n[1];
        o.type = 'sine'; o.frequency.value = n[0];
        g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(.18, t + .02); g.gain.exponentialRampToValueAtTime(.001, t + .55);
        o.connect(g); g.connect(audio.destination); o.start(t); o.stop(t + .6);
      });
      lastChime = Date.now();
    } catch (e) { /* no audio device */ }
  }
  function notify(n) {
    if (!('Notification' in window) || !window.isSecureContext || Notification.permission !== 'granted') return;
    try { new Notification('Claude is waiting on you', { body: n + ' item' + (n > 1 ? 's' : '') + ' need your decision', tag: 'pw-waiting', renotify: true }); }
    catch (e) { /* notifications off */ }
  }

  /* ---- favicon: yellow dot with the count ---- */
  function setIcon(n) {
    if (!n) { if (icon && iconHref) icon.href = iconHref; return; }
    var c = document.createElement('canvas'); c.width = c.height = 64;
    var x = c.getContext('2d');
    x.fillStyle = '#facc15'; x.beginPath(); x.arc(32, 32, 30, 0, Math.PI * 2); x.fill();
    x.fillStyle = '#000'; x.font = 'bold 38px system-ui, sans-serif'; x.textAlign = 'center'; x.textBaseline = 'middle';
    x.fillText(n > 9 ? '9+' : String(n), 32, 35);
    if (!icon) { icon = document.createElement('link'); icon.rel = 'icon'; document.head.appendChild(icon); }
    icon.href = c.toDataURL('image/png');
  }

  /* ---- tab title: flashes while waiting ---- */
  function title() {
    flip = !flip;
    document.title = flip ? '● ' + count + ' WAITING · ' + TITLE : '○ ' + count + ' waiting · ' + TITLE;
  }

  function update() {
    var n = badge.hidden ? 0 : parseInt(badge.textContent, 10) || 0;
    if (n === count) return;
    var more = n > count; count = n;
    root.classList.toggle('cr-alert', n > 0);
    setIcon(n);
    clearInterval(titleTimer);
    if (n) { title(); titleTimer = setInterval(title, 1000); } else { document.title = TITLE; }
    if (more) { chime(); notify(n); }
  }
  new MutationObserver(update).observe(badge, { attributes: true, childList: true, characterData: true, subtree: true });
  setInterval(function () { if (count && Date.now() - lastChime >= REMIND) { chime(); notify(count); } }, 30000);
  update();
})();
