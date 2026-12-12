/* ==========================================================================
   Presency — shared kiosk scripts (vanilla JS, no jQuery)
   Loaded from basic.html on every page.
   1. Header clock (updates once per second; only text changes, no layout work)
   2. Idle dimming: shows a dark overlay after inactivity; the first touch
      while dimmed only wakes the screen.
   3. Small helpers for page scripts: Kiosk.getJSON, Kiosk.twoTap
   ========================================================================== */

(function () {
  'use strict';

  /* ---- 1. clock ---- */
  var timeEl = document.getElementById('clock-time');
  var dateEl = document.getElementById('clock-date');
  var lastDate = '';
  function tick() {
    var now = new Date();
    if (timeEl) timeEl.textContent = now.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
    var d = now.toLocaleDateString('de-DE', { weekday: 'short', day: '2-digit', month: '2-digit', year: 'numeric' });
    if (dateEl && d !== lastDate) { dateEl.textContent = d; lastDate = d; }
  }
  tick();
  // align to the next full second, then tick every second
  setTimeout(function () { tick(); setInterval(tick, 1000); }, 1000 - (Date.now() % 1000));

  /* ---- 2. idle dimming ---- */
  /* 10 minutes; must stay > 5 min so the screen isn't dark during a short lull */
  var IDLE_TIMEOUT_MS = 10 * 60 * 1000;
  var root = document.documentElement;
  var idleTimer = null;
  var overlay = document.querySelector('.idle-overlay');

  function dim() { root.classList.add('is-idle'); }
  function resetIdleTimer() {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = setTimeout(dim, IDLE_TIMEOUT_MS);
  }
  function wake() {
    root.classList.remove('is-idle');
    resetIdleTimer();
  }
  window.kioskWake = wake;
  window.wake = wake;

  if (overlay) {
    // The overlay receives the whole waking tap (down, up, click) and only
    // then disappears, so the tap never reaches a button underneath.
    overlay.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); wake(); });
  }
  document.addEventListener('pointerdown', function () {
    if (!root.classList.contains('is-idle')) resetIdleTimer();
  }, true);
  document.addEventListener('keydown', wake, true);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') wake();
  });
  resetIdleTimer();

  /* ---- 3. helpers ---- */
  function getJSON(url, onOk, onFail) {
    var xhr = new XMLHttpRequest();
    xhr.open('GET', url + (url.indexOf('?') === -1 ? '?' : '&') + '_=' + Date.now());
    xhr.timeout = 8000;
    xhr.onload = function () {
      if (xhr.status >= 200 && xhr.status < 300) {
        var data;
        try { data = JSON.parse(xhr.responseText); } catch (e) { if (onFail) onFail(); return; }
        onOk(data, xhr.responseText);
      } else if (onFail) { onFail(); }
    };
    xhr.onerror = xhr.ontimeout = function () { if (onFail) onFail(); };
    xhr.send();
  }

  /* Two-tap confirmation for destructive buttons. First tap arms the button
     (shows `armedLabel`), a second tap within `ms` runs `action`. Tapping
     anywhere else or waiting disarms it. */
  var armed = null;
  function disarm() {
    if (!armed) return;
    clearTimeout(armed.timer);
    armed.btn.classList.remove('armed');
    armed.btn.innerHTML = armed.html;
    armed.btn.setAttribute('aria-label', armed.label);
    armed = null;
  }
  function twoTap(btn, armedLabel, action, ms) {
    if (armed && armed.btn === btn) { disarm(); action(); return; }
    disarm();
    armed = { btn: btn, html: btn.innerHTML, label: btn.getAttribute('aria-label') || '' };
    btn.classList.add('armed');
    btn.textContent = armedLabel;
    btn.setAttribute('aria-label', armedLabel + ' Zum Bestätigen erneut tippen.');
    armed.timer = setTimeout(disarm, ms || 3000);
  }
  document.addEventListener('pointerdown', function (e) {
    if (armed && !armed.btn.contains(e.target)) disarm();
  }, true);

  window.Kiosk = { getJSON: getJSON, twoTap: twoTap, disarm: disarm };
})();
