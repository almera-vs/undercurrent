/* Personal Watchlist (cookie-backed via UCCookies) + Stock Position-Size / Risk Calculator.
 *
 * Watchlist is stored as a compact comma-separated ISIN list in the `uc_watchlist` cookie
 * when preference cookies are accepted (up to 150 ISINs, <2 KB). When preference cookies
 * are not accepted, starring still works in-memory for the current page and offers a
 * one-click banner/toast prompt to enable preference cookies to keep it across visits.
 */
(function (root) {
  'use strict';

  var COOKIE_KEY = 'uc_watchlist';
  var CALC_KEY = 'uc_calc_pln';
  var MAX_ITEMS = 150;
  var ISIN_RE = /^[A-Z0-9]{8,20}$/;

  var memList = [];
  var memDirty = false;
  var toastTimer = null;

  function cookies() {
    return root.UCCookies || null;
  }

  function cfg() {
    return root.UC_WATCHLIST || {};
  }

  function isPl() {
    return (document.documentElement.lang || 'pl').toLowerCase().indexOf('pl') === 0;
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function normIsin(raw) {
    var s = String(raw || '').trim().toUpperCase();
    return ISIN_RE.test(s) ? s : '';
  }

  function dedupe(arr) {
    var seen = {}, out = [];
    for (var i = 0; i < arr.length && out.length < MAX_ITEMS; i++) {
      var id = normIsin(arr[i]);
      if (id && !seen[id]) {
        seen[id] = true;
        out.push(id);
      }
    }
    return out;
  }

  function load() {
    var ck = cookies();
    if (ck && ck.canSave()) {
      var raw = ck.get(COOKIE_KEY);
      if (raw) {
        memList = dedupe(raw.split(','));
        return memList.slice();
      }
      if (!memDirty) memList = [];
    }
    return memList.slice();
  }

  function persist() {
    var ck = cookies();
    memList = dedupe(memList);
    if (ck && ck.canSave()) {
      if (memList.length) ck.set(COOKIE_KEY, memList.join(','), 365);
      else ck.remove(COOKIE_KEY);
      memDirty = false;
      return true;
    }
    memDirty = true;
    return false;
  }

  function showConsentHint() {
    var host = document.getElementById('uc-toast');
    if (!host) return;
    var labels = cfg();
    var msg = labels.needCookies || (isPl()
      ? 'Włącz cookies preferencji, aby zapisać obserwowaną listę między wizytami.'
      : 'Enable preference cookies to keep your watchlist across visits.');
    var cta = labels.enableCookies || (isPl() ? 'Włącz cookies' : 'Enable cookies');
    host.innerHTML = '<span>' + esc(msg) + '</span> ' +
      '<button type="button" class="btn btn-ghost toast-cta" data-accept-cookies>' + esc(cta) + '</button>';
    host.hidden = false;
    var btn = host.querySelector('[data-accept-cookies]');
    if (btn) {
      btn.addEventListener('click', function () {
        var ck = cookies();
        if (ck) ck.accept();
        host.hidden = true;
      });
    }
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { host.hidden = true; }, 7000);
  }

  function emit() {
    var list = memList.slice();
    syncButtons();
    var ev;
    if (typeof CustomEvent === 'function') {
      ev = new CustomEvent('uc-watchlist-change', { detail: list });
    } else {
      ev = document.createEvent('CustomEvent');
      ev.initCustomEvent('uc-watchlist-change', false, false, list);
    }
    root.dispatchEvent(ev);
  }

  function list() {
    return load();
  }

  function count() {
    return load().length;
  }

  function has(isin) {
    var id = normIsin(isin);
    if (!id) return false;
    return load().indexOf(id) >= 0;
  }

  function add(isin) {
    var id = normIsin(isin);
    if (!id) return false;
    load();
    if (memList.indexOf(id) === -1) memList.unshift(id);
    var saved = persist();
    emit();
    if (!saved) showConsentHint();
    return true;
  }

  function remove(isin) {
    var id = normIsin(isin);
    if (!id) return false;
    load();
    memList = memList.filter(function (x) { return x !== id; });
    persist();
    emit();
    return true;
  }

  function toggle(isin) {
    var id = normIsin(isin);
    if (!id) return false;
    if (has(id)) {
      remove(id);
      return false;
    }
    add(id);
    return true;
  }

  function clear() {
    memList = [];
    persist();
    emit();
  }

  function exportJson() {
    var payload = {
      app: 'undercurrent',
      version: 1,
      exported_at: new Date().toISOString().slice(0, 10),
      isins: list()
    };
    return JSON.stringify(payload, null, 2);
  }

  function downloadJson() {
    var text = exportJson();
    var blob = new Blob([text], { type: 'application/json;charset=utf-8' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'undercurrent-watchlist.json';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 500);
  }

  function importJson(text) {
    var parsed;
    try {
      parsed = JSON.parse(String(text || ''));
    } catch (e) {
      return { ok: false, added: 0 };
    }
    var arr = Array.isArray(parsed) ? parsed : (parsed && Array.isArray(parsed.isins) ? parsed.isins : null);
    if (!arr) return { ok: false, added: 0 };
    var before = load();
    var merged = dedupe(before.concat(arr));
    var added = merged.length - before.length;
    memList = merged;
    var saved = persist();
    emit();
    if (!saved && merged.length) showConsentHint();
    return { ok: true, added: added, total: merged.length };
  }

  function syncButtons() {
    var cur = memList;
    var labels = cfg();
    var lblWatch = labels.watch || (isPl() ? 'Obserwuj' : 'Watch');
    var lblWatching = labels.watching || (isPl() ? 'Obserwujesz' : 'Watching');
    Array.prototype.forEach.call(document.querySelectorAll('[data-watch-isin]'), function (btn) {
      var id = normIsin(btn.getAttribute('data-watch-isin'));
      var on = !!id && cur.indexOf(id) >= 0;
      btn.setAttribute('aria-pressed', String(on));
      btn.classList.toggle('is-watched', on);
      if (btn.classList.contains('watch-btn')) {
        btn.textContent = (on ? '★ ' : '☆ ') + (on ? lblWatching : lblWatch);
      } else if (btn.classList.contains('star-btn')) {
        btn.textContent = on ? '★' : '☆';
        btn.setAttribute('aria-label', on ? lblWatching : lblWatch);
        btn.title = on ? lblWatching : lblWatch;
      }
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-watch-count]'), function (el) {
      el.textContent = String(cur.length);
    });
  }

  /* ------------------------------------------------ Market page Watchlist card */
  var marketScreenerCache = null;

  function fmtNum(v, d) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    var s = Number(v).toFixed(d);
    return isPl() ? s.replace('.', ',') : s;
  }

  function fmtPct(v) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    return (v > 0 ? '+' : v < 0 ? '−' : '') + fmtNum(Math.abs(v) * 100, 1) + '%';
  }

  function renderMarketWatchlist() {
    var box = document.getElementById('market-watchlist');
    if (!box) return;
    var ids = list();
    var grid = box.querySelector('.wl-grid');
    var emptyEl = box.querySelector('.wl-empty');
    if (!ids.length) {
      box.hidden = true;
      if (grid) grid.innerHTML = '';
      return;
    }
    box.hidden = false;
    var url = box.getAttribute('data-screener-url');
    var stockBase = box.getAttribute('data-stock-base') || 'stock/';
    var logoBase = box.getAttribute('data-logo-base') || 'logos/';

    function draw(rows) {
      var byIsin = {};
      rows.forEach(function (r) { byIsin[r.isin] = r; });
      var html = '';
      ids.forEach(function (id) {
        var r = byIsin[id];
        if (!r) return;
        var tone = r.ret > 0 ? 'up' : r.ret < 0 ? 'down' : 'flat';
        var zHtml = (r.z !== null && isFinite(r.z) && Math.abs(r.z) >= 2)
          ? '<span class="badge badge-move ' + (r.z > 0 ? 'up' : 'down') + '">' + fmtNum(r.z, 1) + 'σ</span>'
          : '';
        var divHtml = (r.presets && r.presets.indexOf('div_soon') >= 0)
          ? '<span class="badge badge-ok">' + esc(cfg().exDiv || (isPl() ? 'Dywidenda' : 'Ex-div')) + '</span>'
          : '';
        var ico = r.logo
          ? '<img class="tlogo' + (/\.png$/.test(r.logo) ? ' tlogo-png' : '') + '" src="' + esc(logoBase + r.logo) + '" alt="" loading="lazy">'
          : '<span class="tlogo tmono" style="--h:' + (+r.hue || 0) + '" aria-hidden="true">' + esc((r.ticker || '?').slice(0, 2)) + '</span>';
        html += '<li class="wl-item">' +
          '<a href="' + esc(stockBase + r.slug + '.html') + '" class="sym-link">' + ico + '<span class="tick-sym">' + esc(r.ticker) + '</span></a>' +
          '<span class="muted small wl-name">' + esc(r.name || '') + '</span>' +
          '<span class="wl-vals"><b class="mono">' + fmtNum(r.close, 2) + '</b> <span class="mono ' + tone + '">' + fmtPct(r.ret) + '</span> ' + zHtml + divHtml + '</span>' +
          '<button type="button" class="star-btn is-watched" data-watch-isin="' + esc(id) + '" aria-pressed="true" aria-label="Remove">★</button>' +
          '</li>';
      });
      if (grid) grid.innerHTML = html;
      if (emptyEl) emptyEl.hidden = !!html;
    }

    if (marketScreenerCache) {
      draw(marketScreenerCache);
      return;
    }
    if (!url) return;
    fetch(url).then(function (resp) { return resp.json(); }).then(function (d) {
      marketScreenerCache = d.rows || [];
      draw(marketScreenerCache);
    }).catch(function () { /* ignore */ });
  }

  /* ------------------------------------------------ Stock Position-Size Calculator */
  function fmtPln(v) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    var abs = Math.abs(v);
    var dec = abs < 100 ? 2 : 0;
    var parts = abs.toFixed(dec).split('.');
    var sep = isPl() ? '\u00a0' : ',';
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, sep);
    var num = dec ? parts.join(isPl() ? ',' : '.') : parts[0];
    return (v < 0 ? '−' : '') + num + (isPl() ? ' zł' : ' PLN');
  }

  function computePosition(amount, data) {
    var amt = Number(amount);
    if (!isFinite(amt) || amt <= 0) return null;
    var close = Number(data.close);
    var var95 = Number(data.var95);
    var var99 = Number(data.var99);
    var es975 = Number(data.es975);
    var cost = Number(data.cost);
    var turn = Number(data.turnover);
    return {
      amount: amt,
      shares: isFinite(close) && close > 0 ? Math.floor(amt / close) : null,
      var95Pln: isFinite(var95) && var95 > 0 ? amt * Math.abs(var95) : null,
      var99Pln: isFinite(var99) && var99 > 0 ? amt * Math.abs(var99) : null,
      es975Pln: isFinite(es975) && es975 > 0 ? amt * Math.abs(es975) : null,
      costPln: isFinite(cost) && cost >= 0 ? amt * cost : null,
      turnShare: isFinite(turn) && turn > 0 ? amt / turn : null
    };
  }

  function initCalculator() {
    var box = document.getElementById('pos-calc');
    if (!box) return;
    var input = box.querySelector('#pos-calc-pln');
    if (!input) return;

    var ck = cookies();
    var savedAmt = ck && ck.canSave() ? ck.get(CALC_KEY) : null;
    if (savedAmt && isFinite(Number(savedAmt)) && Number(savedAmt) > 0) {
      input.value = String(Math.round(Number(savedAmt)));
    }

    var data = {
      close: box.getAttribute('data-close'),
      var95: box.getAttribute('data-var95'),
      var99: box.getAttribute('data-var99'),
      es975: box.getAttribute('data-es975'),
      cost: box.getAttribute('data-cost'),
      turnover: box.getAttribute('data-turnover-pln')
    };

    function setOut(attr, text, cls) {
      var el = box.querySelector('[data-calc-out="' + attr + '"]');
      if (!el) return;
      el.textContent = text;
      el.classList.remove('up', 'down');
      if (cls) el.classList.add(cls);
    }

    function update(saveCookie) {
      var raw = String(input.value || '').replace(/\s+/g, '').replace(',', '.');
      var res = computePosition(raw, data);
      if (!res) {
        setOut('shares', '—');
        setOut('var95', '—');
        setOut('var99', '—');
        setOut('es975', '—');
        setOut('cost', '—');
        setOut('turn', '—');
        return;
      }
      setOut('shares', res.shares !== null ? String(res.shares) : '—');
      setOut('var95', res.var95Pln !== null ? '−' + fmtPln(res.var95Pln) : '—', res.var95Pln !== null ? 'down' : '');
      setOut('var99', res.var99Pln !== null ? '−' + fmtPln(res.var99Pln) : '—', res.var99Pln !== null ? 'down' : '');
      setOut('es975', res.es975Pln !== null ? '−' + fmtPln(res.es975Pln) : '—', res.es975Pln !== null ? 'down' : '');
      setOut('cost', res.costPln !== null ? fmtPln(res.costPln) : '—');
      if (res.turnShare !== null) {
        var pct = res.turnShare * 100;
        var pctTxt = pct < 0.1 ? '<0.1%' : fmtNum(pct, pct >= 10 ? 0 : 1) + '%';
        setOut('turn', pctTxt, pct >= 10 ? 'down' : '');
      } else {
        setOut('turn', '—');
      }
      if (saveCookie) {
        var c = cookies();
        if (c && c.canSave()) c.set(CALC_KEY, String(Math.round(res.amount)), 365);
      }
    }

    input.addEventListener('input', function () { update(true); });
    root.addEventListener('uc-consent-change', function (e) {
      if (e && e.detail === 'all') update(true);
    });
    update(false);
  }

  /* ------------------------------------------------ Bindings */
  function bindGlobal() {
    load();
    syncButtons();
    renderMarketWatchlist();
    initCalculator();

    document.addEventListener('click', function (e) {
      var target = e.target && e.target.closest ? e.target.closest('[data-watch-isin]') : null;
      if (target) {
        e.preventDefault();
        e.stopPropagation();
        toggle(target.getAttribute('data-watch-isin'));
        return;
      }
      var exp = e.target && e.target.closest ? e.target.closest('[data-wl-export]') : null;
      if (exp) {
        e.preventDefault();
        downloadJson();
        return;
      }
      var clr = e.target && e.target.closest ? e.target.closest('[data-wl-clear]') : null;
      if (clr) {
        e.preventDefault();
        clear();
        return;
      }
      var imp = e.target && e.target.closest ? e.target.closest('[data-wl-import]') : null;
      if (imp) {
        e.preventDefault();
        var fileIn = document.getElementById('wl-import-file');
        if (!fileIn) {
          fileIn = document.createElement('input');
          fileIn.type = 'file';
          fileIn.id = 'wl-import-file';
          fileIn.accept = 'application/json,.json';
          fileIn.hidden = true;
          fileIn.addEventListener('change', function () {
            var f = fileIn.files && fileIn.files[0];
            if (!f) return;
            var reader = new FileReader();
            reader.onload = function () { importJson(reader.result); };
            reader.readAsText(f);
            fileIn.value = '';
          });
          document.body.appendChild(fileIn);
        }
        fileIn.click();
      }
    });

    root.addEventListener('uc-watchlist-change', function () {
      renderMarketWatchlist();
    });

    root.addEventListener('uc-consent-change', function (e) {
      if (e && e.detail === 'all') {
        if (memDirty && memList.length) persist();
        else load();
        emit();
      } else if (e && e.detail === 'essential') {
        memList = [];
        memDirty = false;
        emit();
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindGlobal);
  } else {
    bindGlobal();
  }

  root.UCWatchlist = {
    list: list,
    count: count,
    has: has,
    add: add,
    remove: remove,
    toggle: toggle,
    clear: clear,
    exportJson: exportJson,
    importJson: importJson,
    downloadJson: downloadJson,
    syncButtons: syncButtons,
    computePosition: computePosition
  };
})(this);
