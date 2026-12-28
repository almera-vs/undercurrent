/* Light/dark theme switcher. Reads localStorage('uc_theme'), falls back to the OS
 * prefers-color-scheme preference, applies document.documentElement.dataset.theme
 * immediately (avoiding flash), and dispatches 'uc-theme-change' on window so charts
 * redraw with updated CSS tokens. */
(function (root) {
  'use strict';
  var KEY = 'uc_theme';

  function saved() {
    try {
      var v = root.localStorage.getItem(KEY);
      return v === 'light' || v === 'dark' ? v : null;
    } catch (e) {
      return null;
    }
  }

  function preferred() {
    return root.matchMedia && root.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }

  function stored() {
    return saved() || preferred();
  }

  function save(theme) {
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

  function bind() {
    var btn = document.getElementById('theme-toggle');
    if (!btn || btn.dataset.ucThemeBound) return;
    btn.dataset.ucThemeBound = '1';
    syncButton(document.documentElement.dataset.theme || stored());
    btn.addEventListener('click', toggle);
  }

  function watchMedia() {
    if (!root.matchMedia) return;
    var mq = root.matchMedia('(prefers-color-scheme: light)');
    var onChange = function (e) {
      if (saved() === null) apply(e.matches ? 'light' : 'dark', false, true);
    };
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', onChange);
    } else if (typeof mq.addListener === 'function') {
      mq.addListener(onChange);
    }
  }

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
