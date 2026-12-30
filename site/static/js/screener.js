/* The screener: every listed stock at the last session, from data/screener.json.
 * Sort by any column, filter by market, liquidity and text, or apply a preset. The state
 * lives in the URL hash, so a view can be bookmarked or shared. Numbers are the pipeline's
 * (stock_export.py); nothing is computed here but the order. */
(function (root) {
  'use strict';
  var C = root.UCChart;

  // column: key, kind (pct | upct | num | int | text | sigma | money | rank), group
  var COLUMNS = [
    ['ticker', 'text', 'base'], ['close', 'num', 'base'], ['ret', 'pct', 'base'],
    ['x5', 'pct', 'trend'], ['x20', 'pct', 'trend'], ['x60', 'pct', 'trend'], ['x250', 'pct', 'trend'],
    ['rsi', 'int', 'tech'], ['d50', 'pct', 'tech'], ['d200', 'pct', 'tech'], ['dhi', 'pct', 'tech'],
    ['atr', 'upct', 'tech'], ['rvol', 'num', 'tech'], ['adx', 'int', 'tech'],
    ['s20', 'upct', 'risk'], ['beta', 'num', 'risk'], ['beta_tbsp', 'num', 'risk'], ['z', 'sigma', 'risk'],
    ['var95', 'upct', 'risk'], ['es975', 'upct', 'risk'], ['dd', 'pct', 'risk'],
    ['vol_pct', 'upct', 'risk'],
    ['turnover', 'money', 'liq'], ['cost', 'upct', 'liq'],
    ['fc', 'pct', 'model'], ['fc_rank', 'int', 'model'], ['insider_net', 'money', 'model'],
    ['ey', 'pct', 'fund'], ['prof', 'pct', 'fund'], ['ag', 'pct', 'fund'], ['acc', 'pct', 'fund'],
    ['sector', 'text', 'value'], ['mcap', 'money', 'value'], ['pe', 'num', 'value'], ['pbv', 'num', 'value'],
    ['dy', 'upct', 'value'], ['fcfy', 'pct', 'value'], ['value', 'rank', 'value'], ['fscore', 'int', 'value'],
    ['altman', 'num', 'value']
  ];

  var PAGE_SIZE = 100;
  var RANGE_KEYS = ['mcap_min', 'dy_min', 'pe_max', 'fscore_min', 'rsi_min', 'rsi_max'];

  // Presets that are chart setups are computed in Python (setups.states), the same
  // definition the Signals page tests; the row lists the ones the stock is in tonight.
  function inPreset(key) { return function (r) { return (r.presets || []).indexOf(key) >= 0; }; }
  var PRESETS = {
    all: function () { return true; },
    surprise: function (r) { return r.z !== null && Math.abs(r.z) >= 3; },
    insider: function (r) { return r.insider_net !== null && r.insider_net > 0; },
    forecast: function (r) { return r.fc !== null; }
  };
  ['new_hi', 'new_lo', 'rsi_low', 'rsi_high', 'above200', 'pullback', 'squeeze', 'breakout',
   'oversold', 'trend', 'cheap', 'quality', 'distress', 'div_soon'].forEach(function (k) { PRESETS[k] = inPreset(k); });
  var PRESET_SORT = { new_hi: ['x250', -1], new_lo: ['x250', 1], rsi_low: ['rsi', 1], rsi_high: ['rsi', -1],
    above200: ['x60', -1], surprise: ['z', -1], insider: ['insider_net', -1], forecast: ['fc', -1],
    pullback: ['x250', -1], squeeze: ['atr', 1], breakout: ['rvol', -1], oversold: ['rsi', 1],
    trend: ['adx', -1], cheap: ['value', -1], quality: ['fscore', -1], distress: ['altman', 1],
    div_soon: ['dy', -1] };

  function money(x) {
    if (x === null || !isFinite(x)) return '—';
    var a = Math.abs(x), s = x < 0 ? '−' : '';
    if (a >= 1e9) return s + C.fmt(a / 1e9, 1) + ' bn';
    if (a >= 1e6) return s + C.fmt(a / 1e6, 1) + ' M';
    if (a >= 1e3) return s + C.fmt(a / 1e3, 0) + ' k';
    return s + C.fmt(a, 0);
  }

  function numOrNull(v) {
    if (v === null || v === undefined) return null;
    var s = String(v).trim().replace(',', '.');
    if (!s) return null;
    var n = Number(s);
    return isFinite(n) ? n : null;
  }

  function csvCell(v) {
    if (v === null || v === undefined) return '';
    var s = String(v);
    if (/[",\r\n]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  function matchesSector(r, target) {
    if (!target || target === 'all') return true;
    if (r.sector === target || r.sector_group === target) return true;
    if (r.sector_code !== null && r.sector_code !== undefined && String(r.sector_code) === target) return true;
    var idx = r.sector_index ? String(r.sector_index) : '';
    if (!idx) return false;
    var normT = target.toLowerCase().replace(/^wig-/, '');
    var normI = idx.toLowerCase().replace(/^wig-/, '');
    return !!normI && normI === normT;
  }

  // the stock's icon (logos/), or the same coloured monogram the pages draw without one
  function icon(r, base) {
    if (r.logo) {
      return '<img class="tlogo' + (/\.png$/.test(r.logo) ? ' tlogo-png' : '') + '" src="' +
        base + C.esc(r.logo) + '" alt="" loading="lazy" decoding="async">';
    }
    var t = (r.ticker || '?').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 2) || '?';
    return '<span class="tlogo tmono" style="--h: ' + (+r.hue || 0) + '" aria-hidden="true">' + C.esc(t) + '</span>';
  }

  function cell(kind, v) {
    if (v === null || v === undefined || (typeof v === 'number' && !isFinite(v))) return ['—', ''];
    switch (kind) {
      case 'pct': return [C.pct(v), v > 0 ? 'up' : v < 0 ? 'down' : ''];
      case 'upct': return [C.fmt(v * 100, 1) + '%', ''];
      case 'num': return [C.fmt(v, v >= 100 ? 1 : 2), ''];
      case 'rank': return [C.fmt(v * 100, 0), ''];
      case 'int': return [C.fmt(v, 0), ''];
      case 'sigma': return [C.fmt(v, 1) + 'σ', Math.abs(v) >= 3 ? (v > 0 ? 'up' : 'down') : ''];
      case 'money': return [money(v), ''];
      default: return [String(v), ''];
    }
  }

  function mount(el, opts) {
    var labels = opts.labels, rows = [], lastFiltered = [], st = readHash();
    var page = 1, showAll = false;
    var table = el.querySelector('table'), body = table.querySelector('tbody');
    var head = table.querySelector('thead tr'), count = el.querySelector('.scr-count');
    var form = el.querySelector('.scr-filters'), setupLine = el.querySelector('.scr-setup');
    var sectorSel = form.querySelector('select[data-field="sector"]');
    var rangeDetails = form.querySelector('.scr-ranges');
    var csvBtn = el.querySelector('.scr-csv'), resetBtn = el.querySelector('.scr-reset');
    var watchBtn = el.querySelector('[data-watch-filter]');
    var pager = el.querySelector('.scr-pager');

    function defaultState() {
      var o = { sort: 'x20', dir: -1, market: 'all', tier: 'tradable', sector: 'all',
                q: '', preset: 'all', groups: 'base,trend', watch: '0' };
      RANGE_KEYS.forEach(function (k) { o[k] = ''; });
      return o;
    }

    function readHash() {
      var o = defaultState();
      (location.hash.slice(1) || '').split('&').forEach(function (kv) {
        var idx = kv.indexOf('=');
        if (idx <= 0) return;
        var k = kv.slice(0, idx), v = kv.slice(idx + 1);
        o[k] = decodeURIComponent(v.replace(/\+/g, ' '));
      });
      o.dir = Number(o.dir) || -1;
      if (!o.sector) o.sector = 'all';
      o.watch = o.watch === '1' ? '1' : '0';
      RANGE_KEYS.forEach(function (k) { if (o[k] === undefined || o[k] === null) o[k] = ''; });
      return o;
    }
    function writeHash() {
      var keys = ['sort', 'dir', 'market', 'tier', 'q', 'preset', 'groups'];
      if (st.sector && st.sector !== 'all') keys.push('sector');
      if (st.watch === '1') keys.push('watch');
      RANGE_KEYS.forEach(function (k) {
        if (st[k] !== '' && st[k] !== undefined && st[k] !== null) keys.push(k);
      });
      var parts = keys.map(function (k) {
        return k + '=' + encodeURIComponent(st[k]); });
      history.replaceState(null, '', '#' + parts.join('&'));
    }

    function hasActiveRange() {
      return RANGE_KEYS.some(function (k) { return numOrNull(st[k]) !== null; });
    }

    function populateSectors() {
      if (!sectorSel) return;
      var groupsSet = {}, sectorsSet = {};
      rows.forEach(function (r) {
        if (r.sector_group) groupsSet[r.sector_group] = true;
        if (r.sector) sectorsSet[r.sector] = true;
      });
      var groups = Object.keys(groupsSet).sort(function (a, b) { return a.localeCompare(b); });
      var sectors = Object.keys(sectorsSet).filter(function (s) { return !groupsSet[s]; })
        .sort(function (a, b) { return a.localeCompare(b); });
      var html = '<option value="all">' + C.esc(labels.allSectors || 'All sectors') + '</option>';
      if (groups.length) {
        html += '<optgroup label="' + C.esc(labels.sectorGroups || 'Sector groups') + '">' +
          groups.map(function (g) {
            return '<option value="' + C.esc(g) + '">' + C.esc(g) + '</option>';
          }).join('') + '</optgroup>';
      }
      if (sectors.length) {
        html += '<optgroup label="' + C.esc(labels.sectors || 'Sectors') + '">' +
          sectors.map(function (s) {
            return '<option value="' + C.esc(s) + '">' + C.esc(s) + '</option>';
          }).join('') + '</optgroup>';
      }
      sectorSel.innerHTML = html;
      ensureSectorOption(st.sector);
      sectorSel.value = st.sector;
    }

    function ensureSectorOption(val) {
      if (!sectorSel || !val || val === 'all') return;
      var exists = Array.prototype.some.call(sectorSel.options, function (opt) { return opt.value === val; });
      if (!exists) {
        var opt = document.createElement('option');
        opt.value = val;
        opt.textContent = val;
        sectorSel.appendChild(opt);
      }
    }

    function visibleColumns() {
      var groups = st.groups.split(',');
      return COLUMNS.filter(function (c) { return c[2] === 'base' || groups.indexOf(c[2]) >= 0; });
    }

    function renderPager(total) {
      if (!pager) return;
      if (total <= PAGE_SIZE && !showAll) {
        pager.hidden = true;
        pager.innerHTML = '';
        return;
      }
      pager.hidden = false;
      var pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      if (page < 1) page = 1;
      if (showAll) {
        pager.innerHTML = '<button type="button" data-action="toggle-all">' +
          C.esc(labels.paginate || 'Show 100 per page') + '</button>' +
          '<span class="range muted small">' +
          C.esc((labels.range || '{a}–{b} of {n}').replace('{a}', total ? 1 : 0).replace('{b}', total).replace('{n}', total)) +
          '</span>';
        return;
      }
      var start = total ? (page - 1) * PAGE_SIZE + 1 : 0;
      var end = Math.min(page * PAGE_SIZE, total);
      pager.innerHTML =
        '<button type="button" data-action="prev"' + (page <= 1 ? ' disabled' : '') + '>' +
        C.esc(labels.prev || 'Previous') + '</button>' +
        '<span class="small mono muted">' +
        C.esc((labels.page || 'Page {p} of {pages}').replace('{p}', page).replace('{pages}', pages)) + '</span>' +
        '<button type="button" data-action="next"' + (page >= pages ? ' disabled' : '') + '>' +
        C.esc(labels.next || 'Next') + '</button>' +
        '<button type="button" data-action="toggle-all">' +
        C.esc(labels.showAll || 'Show all') + '</button>' +
        '<span class="range muted small">' +
        C.esc((labels.range || '{a}–{b} of {n}').replace('{a}', start).replace('{b}', end).replace('{n}', total)) +
        '</span>';
    }

    function exportCsv() {
      var cols = visibleColumns();
      var lines = [];
      lines.push(cols.map(function (c) { return csvCell(labels.cols[c[0]] || c[0]); }).join(','));
      lastFiltered.forEach(function (r) {
        lines.push(cols.map(function (c) {
          var v = r[c[0]];
          if (v === null || v === undefined || (typeof v === 'number' && !isFinite(v))) return '';
          return csvCell(v);
        }).join(','));
      });
      var blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = 'undercurrent-screener.csv';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    }

    function render() {
      var cols = visibleColumns();
      head.innerHTML = cols.map(function (c) {
        var active = st.sort === c[0];
        return '<th class="' + (c[1] === 'text' ? '' : 'r') + '" aria-sort="' +
          (active ? (st.dir > 0 ? 'ascending' : 'descending') : 'none') + '"><button type="button" data-sort="' +
          c[0] + '"' + (labels.titles[c[0]] ? ' class="term" title="' + C.esc(labels.titles[c[0]]) + '"' : '') + '>' +
          C.esc(labels.cols[c[0]] || c[0]) +
          (active ? (st.dir > 0 ? ' ↑' : ' ↓') : '') + '</button></th>';
      }).join('');
      var q = st.q.trim().toLowerCase(), preset = PRESETS[st.preset] || PRESETS.all;
      var mcapMin = numOrNull(st.mcap_min), dyMin = numOrNull(st.dy_min), peMax = numOrNull(st.pe_max);
      var fscoreMin = numOrNull(st.fscore_min), rsiMin = numOrNull(st.rsi_min), rsiMax = numOrNull(st.rsi_max);

      var wl = root.UCWatchlist;
      var list = rows.filter(function (r) {
        if (st.watch === '1' && (!wl || !wl.has(r.isin))) return false;
        if (st.market !== 'all' && r.market !== st.market) return false;
        if (st.watch !== '1') {
          if (st.tier === 'tradable' && r.tier !== 'tradable' && r.tier !== 'liquid') return false;
          if (st.tier === 'liquid' && r.tier !== 'liquid') return false;
        }
        if (!matchesSector(r, st.sector)) return false;
        if (mcapMin !== null && !(r.mcap !== null && r.mcap !== undefined && r.mcap >= mcapMin * 1e6)) return false;
        if (dyMin !== null && !(r.dy !== null && r.dy !== undefined && r.dy >= dyMin / 100)) return false;
        if (peMax !== null && !(r.pe !== null && r.pe !== undefined && r.pe > 0 && r.pe <= peMax)) return false;
        if (fscoreMin !== null && !(r.fscore !== null && r.fscore !== undefined && r.fscore >= fscoreMin)) return false;
        if (rsiMin !== null && !(r.rsi !== null && r.rsi !== undefined && r.rsi >= rsiMin)) return false;
        if (rsiMax !== null && !(r.rsi !== null && r.rsi !== undefined && r.rsi <= rsiMax)) return false;
        if (q && (r.ticker || '').toLowerCase().indexOf(q) < 0 && (r.name || '').toLowerCase().indexOf(q) < 0) return false;
        return preset(r);
      });
      var key = st.sort, dir = st.dir;
      list.sort(function (a, b) {
        var x = a[key], y = b[key];
        var xn = x === null || x === undefined, yn = y === null || y === undefined;
        if (xn && yn) return a.ticker < b.ticker ? -1 : 1;
        if (xn) return 1;
        if (yn) return -1;
        if (typeof x === 'string') return dir * x.localeCompare(y);
        return dir * (x - y);
      });
      lastFiltered = list;
      count.textContent = labels.count.replace('{n}', list.length).replace('{t}', rows.length);
      var su = (labels.setups || {})[st.preset];
      setupLine.hidden = !su;
      if (su) setupLine.innerHTML = su;

      var pages = Math.max(1, Math.ceil(list.length / PAGE_SIZE));
      if (page > pages) page = pages;
      var slice = showAll ? list : list.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

      body.innerHTML = slice.map(function (r) {
        var watched = wl && wl.has(r.isin);
        return '<tr>' + cols.map(function (c) {
          if (c[0] === 'ticker') {
            return '<td class="sym"><span class="sym-cell"><button type="button" class="star-btn' +
              (watched ? ' is-watched' : '') + '" data-watch-isin="' + C.esc(r.isin) +
              '" aria-pressed="' + String(!!watched) + '" aria-label="Watch">' +
              (watched ? '★' : '☆') + '</button><a href="' + opts.stockBase + r.slug +
              '.html" class="sym-link">' + icon(r, opts.logoBase) + '<span class="tick-sym">' +
              C.esc(r.ticker) + '</span></a></span><small class="muted">' + C.esc(r.name || '') +
              (r.market === 'NC' ? ' · NC' : '') + '</small></td>';
          }
          var v = cell(c[1], r[c[0]]);
          if (c[1] === 'text') {
            return '<td class="txt muted small">' + C.esc(v[0]) + '</td>';
          }
          return '<td class="r mono ' + v[1] + '">' + v[0] + '</td>';
        }).join('') + '</tr>';
      }).join('') || '<tr><td colspan="' + cols.length + '" class="muted">' + C.esc(labels.none) + '</td></tr>';

      if (watchBtn) {
        watchBtn.setAttribute('aria-pressed', String(st.watch === '1'));
        watchBtn.classList.toggle('is-active', st.watch === '1');
      }
      if (wl) wl.syncButtons();
      renderPager(list.length);
      writeHash();
    }

    function syncControls() {
      form.querySelectorAll('[data-field]').forEach(function (inp) {
        if (inp.type === 'checkbox') inp.checked = st.groups.split(',').indexOf(inp.value) >= 0;
        else {
          if (inp.dataset.field === 'sector') ensureSectorOption(st.sector);
          inp.value = st[inp.dataset.field] !== undefined ? st[inp.dataset.field] : '';
        }
      });
      form.querySelectorAll('input[data-range]').forEach(function (inp) {
        inp.value = st[inp.dataset.range] || '';
      });
    }

    head.addEventListener('click', function (e) {
      var b = e.target.closest('button[data-sort]');
      if (!b) return;
      if (st.sort === b.dataset.sort) st.dir = -st.dir;
      else { st.sort = b.dataset.sort; st.dir = b.dataset.sort === 'ticker' ? 1 : -1; }
      page = 1;
      render();
    });
    form.querySelectorAll('[data-field]').forEach(function (inp) {
      if (inp.type === 'checkbox') inp.checked = st.groups.split(',').indexOf(inp.value) >= 0;
      else {
        if (inp.dataset.field === 'sector') ensureSectorOption(st.sector);
        inp.value = st[inp.dataset.field];
      }
      inp.addEventListener(inp.type === 'search' ? 'input' : 'change', function () {
        if (inp.type === 'checkbox') {
          st.groups = Array.prototype.filter.call(form.querySelectorAll('input[data-field="groups"]'),
            function (x) { return x.checked; }).map(function (x) { return x.value; }).join(',');
        } else {
          st[inp.dataset.field] = inp.value;
          if (inp.dataset.field === 'preset' && PRESET_SORT[inp.value]) {
            st.sort = PRESET_SORT[inp.value][0]; st.dir = PRESET_SORT[inp.value][1];
          }
          page = 1;
        }
        render();
      });
    });
    form.querySelectorAll('input[data-range]').forEach(function (inp) {
      inp.value = st[inp.dataset.range] || '';
      inp.addEventListener('input', function () {
        st[inp.dataset.range] = inp.value;
        page = 1;
        render();
      });
    });
    if (rangeDetails && hasActiveRange()) rangeDetails.open = true;

    if (watchBtn) {
      watchBtn.addEventListener('click', function () {
        st.watch = st.watch === '1' ? '0' : '1';
        page = 1;
        render();
      });
    }
    root.addEventListener('uc-watchlist-change', function () {
      if (rows.length && st.watch === '1') render();
    });
    if (resetBtn) {
      resetBtn.addEventListener('click', function () {
        var groups = st.groups;
        st = defaultState();
        st.groups = groups;
        page = 1;
        showAll = false;
        syncControls();
        render();
      });
    }
    if (csvBtn) {
      csvBtn.addEventListener('click', exportCsv);
    }
    if (pager) {
      pager.addEventListener('click', function (e) {
        var b = e.target.closest('button[data-action]');
        if (!b) return;
        var act = b.dataset.action;
        if (act === 'prev' && page > 1) page -= 1;
        else if (act === 'next') page += 1;
        else if (act === 'toggle-all') { showAll = !showAll; page = 1; }
        render();
      });
    }

    C.getJSON(opts.url).then(function (d) {
      rows = d.rows;
      populateSectors();
      render();
    }).catch(function (err) {
      body.innerHTML = '<tr><td class="muted">' + C.esc(labels.loadError) + '</td></tr>';
      if (root.console) console.error(err);
    });
  }

  root.UCScreener = { mount: mount };
})(this);
