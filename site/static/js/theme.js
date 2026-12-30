/* Light/dark theme switcher.
 * Reads preference from UCCookies('uc_theme') when preference cookies are accepted,
 * falling back to OS prefers-color-scheme: light (else 'dark'). Toggling always works
 * in-memory for the current session and persists to the uc_theme cookie when consent
 * allows. Dispatches 'uc-theme-change' on window so charts redraw with updated CSS tokens. */
(function (root) {
  'use strict';
  var KEY = 'uc_theme';
  var manualTheme = null;

  function cookies() {
    return root.UCCookies || null;
  }

  function saved() {
    var ck = cookies();
    if (ck) {
      if (!ck.canSave()) return manualTheme;
      var c = ck.get(KEY);
      return c === 'light' || c === 'dark' ? c : manualTheme;
    }
    try {
      var v = root.localStorage.getItem(KEY);
      return v === 'light' || v === 'dark' ? v : manualTheme;
    } catch (e) {
      return manualTheme;
    }
  }

  function preferred() {
    try {
      return root.matchMedia && root.matchMedia('(prefers-color-scheme: light)').matches
        ? 'light'
        : 'dark';
    } catch (e) {
      return 'dark';
    }
  }

  function stored() {
    return saved() || preferred();
  }

  function save(theme) {
    manualTheme = theme;
    var ck = cookies();
    if (ck) {
      if (ck.canSave()) ck.set(KEY, theme, 365);
      return;
    }
    try {
      root.localStorage.setItem(KEY, theme);
    } catch (e) {
      /* private browsing or storage unavailable */
    }
  }

  function syncButton(theme) {
    var btn = document.getElementById('theme-toggle');
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(theme === 'light'));
    btn.dataset.theme = theme;
  }

  function apply(theme, persist, notify) {
    var next = theme === 'light' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    syncButton(next);
    if (persist) save(next);
    if (notify) {
      var ev;
      if (typeof CustomEvent === 'function') {
        ev = new CustomEvent('uc-theme-change', { detail: next });
      } else {
        ev = document.createEvent('CustomEvent');
        ev.initCustomEvent('uc-theme-change', false, false, next);
      }
      root.dispatchEvent(ev);
    }
    return next;
  }

  function toggle() {
    var cur = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
    return apply(cur === 'light' ? 'dark' : 'light', true, true);
  }

  function watchMedia() {
    if (!root.matchMedia) return;
    var mq;
    try {
      mq = root.matchMedia('(prefers-color-scheme: light)');
    } catch (e) {
      return;
    }
    if (!mq) return;
    var onChange = function (e) {
      if (saved() === null) {
        apply(e.matches ? 'light' : 'dark', false, true);
      }
    };
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', onChange);
    } else if (typeof mq.addListener === 'function') {
      mq.addListener(onChange);
    }
  }

  function bind() {
    var btn = document.getElementById('theme-toggle');
    if (!btn || btn.dataset.ucThemeBound) return;
    btn.dataset.ucThemeBound = '1';
    syncButton(document.documentElement.dataset.theme || stored());
    btn.addEventListener('click', toggle);
  }

  root.addEventListener('uc-consent-change', function (e) {
    if (e && e.detail === 'all' && manualTheme) {
      save(manualTheme);
    } else if (e && e.detail === 'essential') {
      manualTheme = null;
      apply(preferred(), false, true);
    }
  });

  // Apply immediately so the page renders in the right theme before paint.
  apply(stored(), false, false);
  watchMedia();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }

  root.UCTheme = { get: stored, set: function (t) { return apply(t, true, true); }, toggle: toggle };
})(this);
