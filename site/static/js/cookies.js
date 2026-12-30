/* First-party cookie consent & storage manager (EU ePrivacy / GDPR compliant).
 *
 * Undercurrent sets zero advertising, analytics, or third-party cookies.
 * - Essential: `uc_consent` stores the visitor's consent choice ('all' or 'essential').
 * - Preferences (opt-in): first-party browser cookies for watchlist, theme, chart settings,
 *   and position-size calculator (`uc_watchlist`, `uc_theme`, `uc_chart_prefs`,
 *   `uc_chart_params`, `uc_calc_pln`).
 *
 * When the visitor chooses "Essential only" (or before making a choice), zero preference
 * cookies or localStorage entries are written; rejecting clears any previously saved
 * preference cookies and storage immediately.
 */
(function (root) {
  'use strict';

  var CONSENT_COOKIE = 'uc_consent';
  var PREF_KEYS = [
    'uc_theme',
    'uc_watchlist',
    'uc_chart_prefs',
    'uc_chart_prefs_v1',
    'uc_chart_params',
    'uc_calc_pln'
  ];

  function basePath() {
    var p = root.UC_BASE_PATH;
    if (typeof p === 'string' && p.charAt(0) === '/') {
      return p.charAt(p.length - 1) === '/' ? p : p + '/';
    }
    return '/';
  }

  function isHttps() {
    try {
      return !!(root.location && root.location.protocol === 'https:');
    } catch (e) {
      return false;
    }
  }

  function readRawCookie(name) {
    try {
      var raw = document.cookie || '';
      if (!raw) return null;
      var parts = raw.split(';');
      var prefix = name + '=';
      for (var i = 0; i < parts.length; i++) {
        var part = parts[i].trim();
        if (part.indexOf(prefix) === 0) {
          return decodeURIComponent(part.slice(prefix.length));
        }
      }
    } catch (e) {
      /* cookie access blocked */
    }
    return null;
  }

  function writeRawCookie(name, value, days) {
    try {
      var maxAge = Math.max(0, Math.round((days || 365) * 86400));
      var attrs = [
        name + '=' + encodeURIComponent(String(value)),
        'path=' + basePath(),
        'max-age=' + maxAge,
        'SameSite=Lax'
      ];
      if (isHttps()) attrs.push('Secure');
      document.cookie = attrs.join('; ');
      return true;
    } catch (e) {
      return false;
    }
  }

  function expireRawCookie(name) {
    try {
      var paths = [basePath()];
      if (paths[0] !== '/') paths.push('/');
      for (var i = 0; i < paths.length; i++) {
        var attrs = [name + '=', 'path=' + paths[i], 'max-age=0', 'SameSite=Lax'];
        if (isHttps()) attrs.push('Secure');
        document.cookie = attrs.join('; ');
      }
    } catch (e) {
      /* ignore */
    }
  }

  function lsGet(name) {
    try {
      return root.localStorage.getItem(name);
    } catch (e) {
      return null;
    }
  }

  function lsSet(name, value) {
    try {
      root.localStorage.setItem(name, String(value));
    } catch (e) {
      /* ignore */
    }
  }

  function lsRemove(name) {
    try {
      root.localStorage.removeItem(name);
    } catch (e) {
      /* ignore */
    }
  }

  function consent() {
    var v = readRawCookie(CONSENT_COOKIE);
    return v === 'all' || v === 'essential' ? v : null;
  }

  function canSave() {
    return consent() === 'all';
  }

  function get(name) {
    if (name === CONSENT_COOKIE) return consent();
    if (!canSave()) return null;
    var c = readRawCookie(name);
    if (c !== null) return c;
    return lsGet(name);
  }

  function set(name, value, days) {
    if (name === CONSENT_COOKIE) {
      return writeRawCookie(name, value, days || 365);
    }
    if (!canSave()) return false;
    var s = String(value);
    var ok = writeRawCookie(name, s, days || 365);
    lsSet(name, s);
    return ok;
  }

  function remove(name) {
    expireRawCookie(name);
    lsRemove(name);
  }

  function clearPreferences() {
    for (var i = 0; i < PREF_KEYS.length; i++) {
      expireRawCookie(PREF_KEYS[i]);
      lsRemove(PREF_KEYS[i]);
    }
  }

  function emit(level) {
    var ev;
    if (typeof CustomEvent === 'function') {
      ev = new CustomEvent('uc-consent-change', { detail: level });
    } else {
      ev = document.createEvent('CustomEvent');
      ev.initCustomEvent('uc-consent-change', false, false, level);
    }
    root.dispatchEvent(ev);
  }

  function setBannerVisible(show) {
    var el = document.getElementById('cookie-banner');
    if (!el) return;
    el.hidden = !show;
    var acceptBtn = document.getElementById('cookie-accept');
    if (show && acceptBtn) {
      try {
        acceptBtn.focus();
      } catch (e) {
        /* ignore */
      }
    }
  }

  function accept() {
    writeRawCookie(CONSENT_COOKIE, 'all', 365);
    setBannerVisible(false);
    emit('all');
    return 'all';
  }

  function reject() {
    clearPreferences();
    writeRawCookie(CONSENT_COOKIE, 'essential', 365);
    setBannerVisible(false);
    emit('essential');
    return 'essential';
  }

  function openBanner() {
    setBannerVisible(true);
  }

  function bind() {
    var banner = document.getElementById('cookie-banner');
    var acceptBtn = document.getElementById('cookie-accept');
    var rejectBtn = document.getElementById('cookie-reject');
    var settingsBtn = document.getElementById('cookie-settings-btn');
    if (acceptBtn && !acceptBtn.dataset.ucBound) {
      acceptBtn.dataset.ucBound = '1';
      acceptBtn.addEventListener('click', accept);
    }
    if (rejectBtn && !rejectBtn.dataset.ucBound) {
      rejectBtn.dataset.ucBound = '1';
      rejectBtn.addEventListener('click', reject);
    }
    if (settingsBtn && !settingsBtn.dataset.ucBound) {
      settingsBtn.dataset.ucBound = '1';
      settingsBtn.addEventListener('click', openBanner);
    }
    if (banner && consent() === null) {
      banner.hidden = false;
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }

  root.UCCookies = {
    CONSENT_COOKIE: CONSENT_COOKIE,
    PREF_KEYS: PREF_KEYS.slice(),
    consent: consent,
    canSave: canSave,
    get: get,
    set: set,
    remove: remove,
    clearPreferences: clearPreferences,
    accept: accept,
    reject: reject,
    openBanner: openBanner
  };
})(this);
