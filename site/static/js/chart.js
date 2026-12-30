/* Charts of the analysis pages, on TradingView Lightweight Charts (vendored, Apache-2.0).
 *
 * UCChart.stock(el, opts): one stock's candles, volume, overlays, indicator panes and
 *   report markers, from data/stocks/<ISIN>.json and the calendar in data/market.json.
 * UCChart.market(el, opts): WIG with the regime's stress probability and the breadth.
 *
 * Numbers come from the pipeline (stock_export.py); indicators are recomputed here with
 * indicators.js, the copy of ta.py, so a reader can change their parameters. */
(function (root) {
  'use strict';
  var LW = root.LightweightCharts, I = root.UCIndicators;

  var PREFS_KEY = 'uc_chart_prefs';
  var PARAMS_KEY = 'uc_chart_params';
  var RANGE_SESSIONS = { '1m': 21, '3m': 63, '6m': 126, '1y': 250, '3y': 750 };

  var PARAM_SPECS = [
    { key: 'sma1', id: 'param-sma1', min: 2, max: 400, def: 20, type: 'int' },
    { key: 'sma2', id: 'param-sma2', min: 2, max: 400, def: 50, type: 'int' },
    { key: 'sma3', id: 'param-sma3', min: 2, max: 400, def: 200, type: 'int' },
    { key: 'bb', id: 'param-bb', min: 2, max: 200, def: 20, type: 'int' },
    { key: 'bbK', id: 'param-bb-k', min: 0.5, max: 5, def: 2, type: 'float' },
    { key: 'rsi', id: 'param-rsi', min: 2, max: 100, def: 14, type: 'int' },
    { key: 'macdFast', id: 'param-macd-fast', min: 2, max: 100, def: 12, type: 'int' },
    { key: 'macdSlow', id: 'param-macd-slow', min: 3, max: 200, def: 26, type: 'int' },
    { key: 'macdSig', id: 'param-macd-sig', min: 2, max: 100, def: 9, type: 'int' }
  ];

  function defaultParams() {
    var p = {};
    PARAM_SPECS.forEach(function (spec) { p[spec.key] = spec.def; });
    return p;
  }

  function sanitizeParams(raw, changedKey) {
    var p = defaultParams();
    if (raw && typeof raw === 'object') {
      PARAM_SPECS.forEach(function (spec) {
        var rawVal = raw[spec.key];
        if (rawVal === null || rawVal === undefined || rawVal === '') return;
        var v = Number(rawVal);
        if (!isFinite(v)) return;
        if (spec.type === 'int') {
          p[spec.key] = Math.max(spec.min, Math.min(spec.max, Math.round(v)));
        } else {
          p[spec.key] = Math.round(Math.max(spec.min, Math.min(spec.max, v)) * 10) / 10;
        }
      });
    }
    if (p.macdFast >= p.macdSlow) {
      if (changedKey === 'macdFast') {
        if (p.macdFast < 200) p.macdSlow = p.macdFast + 1;
        else p.macdFast = p.macdSlow - 1;
      } else {
        if (p.macdSlow > 2) p.macdFast = p.macdSlow - 1;
        else p.macdSlow = p.macdFast + 1;
      }
    }
    return p;
  }

  function storeGet(key) {
    if (root.UCCookies) return root.UCCookies.get(key);
    try { return root.localStorage.getItem(key); } catch (e) { return null; }
  }

  function storeSet(key, val) {
    if (root.UCCookies) { root.UCCookies.set(key, val, 365); return; }
    try { root.localStorage.setItem(key, val); } catch (e) { /* ignore */ }
  }

  function storeRemove(key) {
    if (root.UCCookies) { root.UCCookies.remove(key); return; }
    try { root.localStorage.removeItem(key); } catch (e) { /* ignore */ }
  }

  function loadParams() {
    try {
      var raw = storeGet(PARAMS_KEY);
      if (!raw) return defaultParams();
      return sanitizeParams(JSON.parse(raw));
    } catch (e) {
      return defaultParams();
    }
  }

  function saveParams(params) {
    try {
      storeSet(PARAMS_KEY, JSON.stringify(params));
    } catch (e) {
      /* private browsing or storage full */
    }
  }

  function clearParams() {
    try {
      storeRemove(PARAMS_KEY);
    } catch (e) {
      /* private browsing */
    }
  }

  function defaultState() {
    return {
      adjusted: true,
      overlays: { sma20: false, sma50: true, sma200: true, bb: false, band: false },
      panes: { rsi: true, macd: false, atr: false, adx: false, z: true, beta: false, beta_tbsp: false },
      range: '1y',
      compare: 'none',
      markers: { insider_buy: true, insider_sell: true, holder: true, inside: true, cal: true }
    };
  }

  function loadPrefs() {
    var s = defaultState();
    try {
      var raw = storeGet(PREFS_KEY);
      if (!raw) return s;
      var saved = JSON.parse(raw);
      if (!saved || typeof saved !== 'object') return s;
      if (typeof saved.adjusted === 'boolean') s.adjusted = saved.adjusted;
      if (typeof saved.range === 'string') s.range = saved.range;
      if (typeof saved.compare === 'string') s.compare = saved.compare;
      ['overlays', 'panes', 'markers'].forEach(function (group) {
        if (saved[group] && typeof saved[group] === 'object') {
          Object.keys(s[group]).forEach(function (k) {
            if (typeof saved[group][k] === 'boolean') s[group][k] = saved[group][k];
          });
        }
      });
    } catch (e) {
      /* private browsing or invalid JSON */
    }
    return s;
  }

  function savePrefs(state) {
    try {
      storeSet(PREFS_KEY, JSON.stringify({
        adjusted: state.adjusted,
        overlays: state.overlays,
        panes: state.panes,
        range: state.range,
        compare: state.compare,
        markers: state.markers
      }));
    } catch (e) {
      /* private browsing or storage full */
    }
  }

  function withAlpha(color, alpha) {
    var c = String(color || '').trim();
    if (/^#[0-9a-f]{6}$/i.test(c)) {
      var r = parseInt(c.slice(1, 3), 16), g = parseInt(c.slice(3, 5), 16), b = parseInt(c.slice(5, 7), 16);
      return 'rgba(' + r + ', ' + g + ', ' + b + ', ' + alpha + ')';
    }
    if (/^#[0-9a-f]{3}$/i.test(c)) {
      var r3 = parseInt(c[1] + c[1], 16), g3 = parseInt(c[2] + c[2], 16), b3 = parseInt(c[3] + c[3], 16);
      return 'rgba(' + r3 + ', ' + g3 + ', ' + b3 + ', ' + alpha + ')';
    }
    var m = c.match(/^rgba?\((\d+),\s*(\d+),\s*(\d+)/i);
    if (m) return 'rgba(' + m[1] + ', ' + m[2] + ', ' + m[3] + ', ' + alpha + ')';
    return c;
  }

  function hasFinite(arr) {
    if (!arr || !arr.length) return false;
    for (var i = 0; i < arr.length; i++) {
      if (isFinite(arr[i])) return true;
    }
    return false;
  }

  function findSectorSeries(market, sectorIndex) {
    if (!sectorIndex || !market || !market.sectors) return null;
    var sec = market.sectors;
    var raw = String(sectorIndex);
    var withPrefix = raw.indexOf('WIG-') === 0 ? raw : 'WIG-' + raw;
    var withoutPrefix = raw.indexOf('WIG-') === 0 ? raw.slice(4) : raw;
    if (hasFinite((sec[withPrefix] || []).map(num))) return { label: withPrefix, data: sec[withPrefix] };
    if (hasFinite((sec[raw] || []).map(num))) return { label: withPrefix, data: sec[raw] };
    if (hasFinite((sec[withoutPrefix] || []).map(num))) return { label: withPrefix, data: sec[withoutPrefix] };
    return null;
  }

  function css(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }

  function theme() {
    return {
      bg: css('--panel', '#161b22'), text: css('--muted', '#b3bcc8'), grid: css('--line', '#2b323d'),
      up: css('--up', '#6cb6ff'), down: css('--down', '#f0a35e'), accent: css('--accent', '#9fb4d9'),
      amber: css('--amber', '#e5c07b'), violet: css('--violet', '#c4a7f5'), ink: css('--ink', '#e6e9ee'),
      good: css('--good', '#5fd3b0')
    };
  }

  function getJSON(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error(url + ': ' + r.status);
      return r.json();
    });
  }

  function num(v) { return v === null || v === undefined ? NaN : v; }

  function expandRuns(runs) {
    var out = [];
    runs.forEach(function (r) { for (var i = 0; i < r[1]; i++) out.push(r[0] + i); });
    return out;
  }

  function expandSteps(points, n) {
    var out = new Array(n), k = 0;
    for (var i = 0; i < n; i++) {
      while (k + 1 < points.length && points[k + 1][0] <= i) k++;
      out[i] = points.length ? points[k][1] : 1;
    }
    return out;
  }

  function baseOptions(t, height) {
    return {
      height: height,
      autoSize: true,
      layout: { background: { type: 'solid', color: t.bg }, textColor: t.text,
                fontFamily: 'Inter, system-ui, sans-serif', attributionLogo: true,
                panes: { separatorColor: t.grid } },
      grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
      rightPriceScale: { borderColor: t.grid },
      timeScale: { borderColor: t.grid },
      crosshair: { mode: LW.CrosshairMode.Normal },
      // the wheel scrolls the page; zoom with the range buttons, a drag on the axis or a pinch
      handleScroll: { mouseWheel: false },
      handleScale: { mouseWheel: false }
    };
  }

  function nextDay(t) {
    var d = new Date(t + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() + 1);
    return d.toISOString().slice(0, 10);
  }

  // A blank slot after the last session before each hole in the lake: lines break there and
  // the gap shows, instead of a straight line across months without data.
  function gapped(data, seg) {
    if (!seg) return data;
    var out = [];
    for (var i = 0; i < data.length; i++) {
      if (i && seg[i] !== seg[i - 1]) out.push({ time: nextDay(data[i - 1].time) });
      out.push(data[i]);
    }
    return out;
  }

  // Contiguous stretches [a, b) of finite values inside one segment of the calendar.
  function runs(values, seg) {
    var out = [], a = -1;
    for (var i = 0; i <= values.length; i++) {
      var ok = i < values.length && isFinite(values[i]) && (a < 0 || !seg || seg[i] === seg[a]);
      if (ok && a < 0) a = i;
      if (!ok && a >= 0) {
        out.push([a, i]);
        a = i < values.length && isFinite(values[i]) ? i : -1;
      }
    }
    return out;
  }

  // A line (or area) as one series per stretch: the library joins a line across blank
  // points, so a hole in the lake or an undefined stretch would be drawn as a straight line.
  // Returns the first series (for price lines); only the last shows its value on the axis.
  function addLine(chart, kind, opts, pane, values, times, seg) {
    var rs = runs(values, seg), first = null;
    rs.forEach(function (r, k) {
      var o = Object.assign({}, opts);
      if (k < rs.length - 1) o.lastValueVisible = false;
      var sr = chart.addSeries(kind, o, pane);
      var data = [];
      for (var i = r[0]; i < r[1]; i++) data.push({ time: times[i], value: values[i] });
      sr.setData(data);
      if (!first) first = sr;
    });
    return first || chart.addSeries(kind, opts, pane);
  }

  function fmt(x, d) {
    if (!isFinite(x)) return '—';
    return x.toLocaleString(document.documentElement.lang || 'pl', {
      minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function pct(x, d) {
    if (!isFinite(x)) return '—';
    return (x > 0 ? '+' : x < 0 ? '−' : '') + fmt(Math.abs(x) * 100, d === undefined ? 1 : d) + '%';
  }

  // ------------------------------------------------------------------ the stock's data

  function stockData(market, s, adjusted) {
    var pos = expandRuns(s.pos), n = pos.length;
    var f = adjusted ? expandSteps(s.adj, n) : pos.map(function () { return 1; });
    var times = pos.map(function (p) { return market.cal[p]; });
    var segAll = expandSteps(market.seg, market.cal.length);
    var seg = pos.map(function (p) { return segAll[p]; });
    function adj(a) { return a.map(function (v, i) { return num(v) * f[i]; }); }
    var c = adj(s.c), o = adj(s.o).map(function (v, i) { return isFinite(v) && v > 0 ? v : c[i]; });
    var hl = I.fillRange(adj(s.h), adj(s.l), c);
    var gaps = [0];  // blank slots before each session (chart positions = row + gaps)
    for (var i = 1; i < n; i++) gaps.push(gaps[i - 1] + (seg[i] !== seg[i - 1] ? 1 : 0));
    var cal = (s.cal || []).filter(function (item) {
      return item && item.length >= 2 && item[0] >= 0 && item[0] < n;
    });
    return { n: n, pos: pos, times: times, seg: seg, gaps: gaps, o: o, h: hl[0], l: hl[1], c: c,
             tv: s.tv.map(num), s20: s.s20.map(num), beta: s.beta.map(num),
             beta_tbsp: (s.beta_tbsp || []).map(num),
             z: s.z.map(num),
             ev: (s.ev || []).map(function (e) { return [e[0], s.kinds[e[1]], e[2], e[3]]; }),
             cal: cal };
  }

  var KIND_COLORS = { insider_tx: 'up', holder_threshold: 'accent', inside_info: 'violet' };

  function eventMarkerKey(e) {
    var parts = e[1].split(':'), fam = parts[0], side = parts[1];
    if (fam === 'insider_tx') return side === 'sell' ? 'insider_sell' : 'insider_buy';
    if (fam === 'holder_threshold') return 'holder';
    if (fam === 'inside_info') return 'inside';
    return 'inside';
  }

  function markerFor(e, d, t) {
    var kind = e[1], fam = kind.split(':')[0], side = kind.split(':')[1];
    var color = t[KIND_COLORS[fam] || 'text'];
    if (fam === 'insider_tx' && side === 'sell') color = t.down;
    return {
      time: d.times[e[0]], position: 'aboveBar', shape: 'circle', color: color, size: 0.6,
      id: String(e[0]) + '|' + (e[3] || ''),
      text: ''
    };
  }

  function calMarkerFor(item, d, t) {
    var isEx = item[1] === 'ex';
    return {
      time: d.times[item[0]], position: 'belowBar', shape: 'square',
      color: isEx ? t.amber : t.accent, size: 0.7,
      text: isEx ? 'D' : 'R'
    };
  }

  // ------------------------------------------------------------------ the stock chart

  function stock(el, opts) {
    var labels = opts.labels || {}, t = theme();
    var state = loadPrefs();
    var params = loadParams();
    var controls = el.querySelector('.chart-controls');
    var host = el.querySelector('.chart-host');
    var legend = el.querySelector('.chart-legend');
    var evList = opts.eventsEl;
    var compareSel = controls ? controls.querySelector('select[data-compare]') : null;
    var market, s, d, chart, useFocus = !!opts.focus;
    var paramTimer = null;

    function syncParamInputs() {
      PARAM_SPECS.forEach(function (spec) {
        var input = document.getElementById(spec.id);
        if (input) input.value = String(params[spec.key]);
      });
    }

    function updateParamLabels() {
      var map = {
        sma1: 'SMA ' + params.sma1,
        sma2: 'SMA ' + params.sma2,
        sma3: 'SMA ' + params.sma3,
        bb: 'Bollinger ' + params.bb + ', ' + params.bbK,
        rsi: 'RSI ' + params.rsi,
        macd: 'MACD ' + params.macdFast + ', ' + params.macdSlow + ', ' + params.macdSig
      };
      el.querySelectorAll('[data-param-label]').forEach(function (node) {
        var k = node.getAttribute('data-param-label');
        if (k && map[k]) node.textContent = map[k];
      });
    }

    function readParamInputs(changedKey) {
      var raw = Object.assign({}, params);
      PARAM_SPECS.forEach(function (spec) {
        var input = document.getElementById(spec.id);
        if (!input || input.value === '') return;
        raw[spec.key] = input.value;
      });
      return sanitizeParams(raw, changedKey);
    }

    function applyParams(changedKey, syncInputs) {
      params = readParamInputs(changedKey);
      if (syncInputs) syncParamInputs();
      saveParams(params);
      updateParamLabels();
      if (market && s) draw();
    }

    syncParamInputs();
    updateParamLabels();
    PARAM_SPECS.forEach(function (spec) {
      var input = document.getElementById(spec.id);
      if (!input) return;
      input.addEventListener('input', function () {
        if (paramTimer) clearTimeout(paramTimer);
        paramTimer = setTimeout(function () {
          paramTimer = null;
          if (input.value === '') return;
          applyParams(spec.key, false);
        }, 120);
      });
      input.addEventListener('change', function () {
        if (paramTimer) { clearTimeout(paramTimer); paramTimer = null; }
        applyParams(spec.key, true);
      });
    });
    var resetBtn = document.getElementById('param-reset');
    if (resetBtn) {
      resetBtn.addEventListener('click', function () {
        if (paramTimer) { clearTimeout(paramTimer); paramTimer = null; }
        clearParams();
        params = defaultParams();
        syncParamInputs();
        updateParamLabels();
        if (market && s) draw();
      });
    }

    function syncRangeButtons() {
      controls.querySelectorAll('button[data-range]').forEach(function (x) {
        x.setAttribute('aria-pressed', String(x.dataset.range === state.range));
      });
    }

    controls.querySelectorAll('input[data-overlay]').forEach(function (cb) {
      cb.checked = !!state.overlays[cb.dataset.overlay];
      cb.addEventListener('change', function () {
        state.overlays[cb.dataset.overlay] = cb.checked;
        savePrefs(state);
        if (market && s) draw();
      });
    });
    controls.querySelectorAll('input[data-pane]').forEach(function (cb) {
      cb.checked = !!state.panes[cb.dataset.pane];
      cb.addEventListener('change', function () {
        state.panes[cb.dataset.pane] = cb.checked;
        savePrefs(state);
        if (market && s) draw();
      });
    });
    controls.querySelectorAll('input[data-marker]').forEach(function (cb) {
      var k = cb.dataset.marker;
      cb.checked = state.markers[k] !== false;
      cb.addEventListener('change', function () {
        state.markers[k] = cb.checked;
        savePrefs(state);
        if (market && s) draw();
      });
    });
    var adjBox = controls.querySelector('input[data-adjusted]');
    if (adjBox) {
      adjBox.checked = !!state.adjusted;
      adjBox.addEventListener('change', function () {
        state.adjusted = adjBox.checked;
        savePrefs(state);
        if (market && s) draw();
      });
    }
    if (compareSel) {
      compareSel.value = state.compare;
      compareSel.addEventListener('change', function () {
        state.compare = compareSel.value;
        savePrefs(state);
        if (market && s) draw();
      });
    }
    syncRangeButtons();
    controls.querySelectorAll('button[data-range]').forEach(function (b) {
      b.addEventListener('click', function () {
        useFocus = false;
        state.range = b.dataset.range;
        savePrefs(state);
        syncRangeButtons();
        if (market && s && activeCompare()) draw();
        else setRange(state.range);
      });
    });

    function activeCompare() {
      if (!market || !s || state.compare === 'none') return null;
      if (state.compare === 'WIG') {
        var wig = market.index && market.index.WIG;
        if (hasFinite((wig || []).map(num))) return { label: labels.compareWig || 'WIG', data: wig };
        return null;
      }
      if (state.compare === 'sector') {
        var sec = findSectorSeries(market, s.sector_index);
        if (sec) return { label: labels.compareSector || sec.label, data: sec.data };
        return null;
      }
      return null;
    }

    function syncAvailability() {
      if (compareSel && market && s) {
        var hasWig = hasFinite(((market.index && market.index.WIG) || []).map(num));
        var secInfo = findSectorSeries(market, s.sector_index);
        var optWig = compareSel.querySelector('option[value="WIG"]');
        var optSec = compareSel.querySelector('option[value="sector"]');
        if (optWig) { optWig.disabled = !hasWig; optWig.hidden = !hasWig; }
        if (optSec) {
          optSec.disabled = !secInfo;
          optSec.hidden = !secInfo;
          if (secInfo) optSec.textContent = secInfo.label;
        }
        compareSel.value = (state.compare === 'WIG' && hasWig) || (state.compare === 'sector' && secInfo)
          ? state.compare : 'none';
      }
      var tbspCb = controls.querySelector('input[data-pane="beta_tbsp"]');
      if (tbspCb && s) {
        tbspCb.disabled = !hasFinite((s.beta_tbsp || []).map(num));
      }
    }

    function rangeStartIndex(r) {
      var sessions = RANGE_SESSIONS[r];
      if (!sessions || !d.n) return 0;
      return Math.max(0, d.n - sessions);
    }

    function setRange(r) {
      if (!chart || !d.n) return;
      var sessions = RANGE_SESSIONS[r];
      var last = d.n - 1 + (d.n ? d.gaps[d.n - 1] : 0);
      if (!sessions) { chart.timeScale().fitContent(); return; }
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, last - sessions), to: last + 2 });
    }

    function draw() {
      t = theme();
      if (chart) chart.remove();
      d = stockData(market, s, state.adjusted);
      chart = LW.createChart(host, baseOptions(t, opts.height || 520));
      var candles = chart.addSeries(LW.CandlestickSeries, {
        upColor: t.up, downColor: t.down, borderVisible: false, wickUpColor: t.up, wickDownColor: t.down,
        priceLineVisible: false });
      candles.setData(gapped(d.times.map(function (tm, i) {
        return { time: tm, open: d.o[i], high: d.h[i], low: d.l[i], close: d.c[i] }; }), d.seg));
      var vol = chart.addSeries(LW.HistogramSeries, {
        priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
      chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      vol.setData(gapped(d.times.map(function (tm, i) {
        var prev = i && d.seg[i] === d.seg[i - 1] ? d.c[i - 1] : d.o[i];
        return { time: tm, value: isFinite(d.tv[i]) ? d.tv[i] * 1000 : 0,
                 color: withAlpha(d.c[i] >= prev ? t.up : t.down, 0.33) }; }), d.seg));

      var thin = { lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
      function overlay(values, color, extra) {
        return addLine(chart, LW.LineSeries, Object.assign({ color: color }, thin, extra || {}), 0,
                       values, d.times, d.seg);
      }
      if (state.overlays.sma20) overlay(I.sma(d.c, params.sma1, d.seg), t.violet);
      if (state.overlays.sma50) overlay(I.sma(d.c, params.sma2, d.seg), t.amber);
      if (state.overlays.sma200) overlay(I.sma(d.c, params.sma3, d.seg), t.accent);
      if (state.overlays.bb) {
        var bb = I.bollinger(d.c, d.seg, params.bb, params.bbK);
        overlay(bb[0], t.text, { lineStyle: 2 }); overlay(bb[2], t.text, { lineStyle: 2 });
      }
      if (state.overlays.band) {
        // the ±1σ range the market state forecast 20 calendar sessions earlier, for this close
        var lo = [], hi = [], byPos = {};
        for (var k = 0; k < d.n; k++) byPos[d.pos[k]] = k;
        for (var i = 0; i < d.n; i++) {
          var j = byPos[d.pos[i] - 20];
          var ok = j !== undefined && d.seg[j] === d.seg[i] && isFinite(d.s20[j]);
          lo.push(ok ? d.c[j] * Math.exp(-d.s20[j]) : NaN);
          hi.push(ok ? d.c[j] * Math.exp(d.s20[j]) : NaN);
        }
        overlay(lo, withAlpha(t.ink, 0.4), { lineStyle: 1 }); overlay(hi, withAlpha(t.ink, 0.4), { lineStyle: 1 });
      }

      // Optional comparison benchmark rebased to the stock's close at range start
      var cmp = activeCompare(), cmpVals = null, cmpAnchor = -1, cmpRaw = null;
      if (cmp) {
        cmpRaw = d.pos.map(function (p) { return num(cmp.data[p]); });
        var startIdx = rangeStartIndex(state.range);
        if (useFocus) {
          var fi = d.times.indexOf(opts.focus);
          if (fi < 0) { for (fi = 0; fi < d.n && d.times[fi] < opts.focus; fi++); }
          startIdx = Math.max(0, Math.min(fi, d.n - 1) - 60);
        }
        for (var ci = startIdx; ci < d.n; ci++) {
          if (isFinite(d.c[ci]) && d.c[ci] > 0 && isFinite(cmpRaw[ci]) && cmpRaw[ci] > 0) {
            cmpAnchor = ci;
            break;
          }
        }
        if (cmpAnchor >= 0) {
          var scale = d.c[cmpAnchor] / cmpRaw[cmpAnchor];
          cmpVals = cmpRaw.map(function (v) { return isFinite(v) && v > 0 ? v * scale : NaN; });
          overlay(cmpVals, withAlpha(t.ink, 0.78), { lineWidth: 2, lineStyle: 2 });
        }
      }

      var pane = 0;
      function addPane() { pane += 1; return pane; }
      var paneSeries = [];
      if (state.panes.rsi) {
        var p = addPane();
        var r = addLine(chart, LW.LineSeries, Object.assign({ color: t.violet }, thin), p,
                        I.rsi(d.c, params.rsi, d.seg), d.times, d.seg);
        r.createPriceLine({ price: 70, color: t.grid, lineStyle: 2, axisLabelVisible: false });
        r.createPriceLine({ price: 30, color: t.grid, lineStyle: 2, axisLabelVisible: false });
        paneSeries.push(['RSI ' + params.rsi, r]);
      }
      if (state.panes.macd) {
        var pm = addPane(), m = I.macd(d.c, d.seg, params.macdFast, params.macdSlow, params.macdSig);
        var hist = chart.addSeries(LW.HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, pm);
        hist.setData(gapped(d.times.map(function (tm, i) {
          return isFinite(m[2][i]) ? { time: tm, value: m[2][i], color: withAlpha(m[2][i] >= 0 ? t.up : t.down, 0.55) } : { time: tm }; }), d.seg));
        addLine(chart, LW.LineSeries, Object.assign({ color: t.accent }, thin), pm, m[0], d.times, d.seg);
        addLine(chart, LW.LineSeries, Object.assign({ color: t.amber }, thin), pm, m[1], d.times, d.seg);
        paneSeries.push(['MACD ' + params.macdFast + ', ' + params.macdSlow + ', ' + params.macdSig, hist]);
      }
      if (state.panes.atr) {
        var pa = addPane(), a = I.atr(d.h, d.l, d.c, 14, d.seg);
        var ar = addLine(chart, LW.LineSeries, Object.assign({ color: t.text }, thin), pa,
                         a.map(function (v, i) { return v / d.c[i] * 100; }), d.times, d.seg);
        paneSeries.push(['ATR %', ar]);
      }
      if (state.panes.adx) {
        var px = addPane(), ax = I.adx(d.h, d.l, d.c, 14, d.seg);
        var adxs = addLine(chart, LW.LineSeries, Object.assign({ color: t.ink }, thin, { lineWidth: 2 }), px,
                           ax[0], d.times, d.seg);
        addLine(chart, LW.LineSeries, Object.assign({ color: t.up }, thin), px, ax[1], d.times, d.seg);
        addLine(chart, LW.LineSeries, Object.assign({ color: t.down }, thin), px, ax[2], d.times, d.seg);
        adxs.createPriceLine({ price: 25, color: t.grid, lineStyle: 2, axisLabelVisible: false });
        paneSeries.push(['ADX 14', adxs]);
      }
      if (state.panes.z) {
        var pz = addPane();
        var zs = chart.addSeries(LW.HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, pz);
        zs.setData(gapped(d.times.map(function (tm, i) {
          var z = d.z[i];
          return isFinite(z) ? { time: tm, value: z, color: Math.abs(z) >= 3 ? (z > 0 ? t.up : t.down) : withAlpha(t.text, 0.4) } : { time: tm }; }), d.seg));
        paneSeries.push([labels.surprise || 'Surprise σ', zs]);
      }
      if (state.panes.beta) {
        var pb = addPane();
        var bs = addLine(chart, LW.LineSeries, Object.assign({ color: t.accent }, thin), pb,
                         d.beta, d.times, d.seg);
        paneSeries.push([labels.beta || 'Beta to WIG', bs]);
      }
      if (state.panes.beta_tbsp && hasFinite(d.beta_tbsp)) {
        var pt = addPane();
        var bt = addLine(chart, LW.LineSeries, Object.assign({ color: t.amber }, thin), pt,
                         d.beta_tbsp, d.times, d.seg);
        bt.createPriceLine({ price: 0, color: t.grid, lineStyle: 2, axisLabelVisible: false });
        paneSeries.push([labels.betaTbsp || 'Beta to TBSP', bt]);
      }
      var panes = chart.panes();
      if (panes.length > 1) {
        panes[0].setStretchFactor(3);
        for (var pk = 1; pk < panes.length; pk++) panes[pk].setStretchFactor(1);
      }

      var marks = d.ev.filter(function (e) {
        return e[0] < d.n && state.markers[eventMarkerKey(e)] !== false;
      }).map(function (e) { return markerFor(e, d, t); });
      if (state.markers.cal !== false && d.cal.length) {
        d.cal.forEach(function (item) { marks.push(calMarkerFor(item, d, t)); });
      }
      marks.sort(function (a, b) { return a.time < b.time ? -1 : a.time > b.time ? 1 : 0; });
      LW.createSeriesMarkers(candles, marks);

      chart.subscribeClick(function (param) {
        var id = param.hoveredObjectId;
        if (!id || typeof id !== 'string') return;
        var page = id.split('|')[1];
        if (page) window.location.href = (opts.eventBase || '') + page + '.html';
      });

      var byTime = {};
      d.times.forEach(function (tm, i) { byTime[tm] = i; });
      function showLegend(i) {
        if (i === undefined || i < 0) i = d.n - 1;
        var prev = i > 0 && d.seg[i] === d.seg[i - 1] ? d.c[i - 1] : NaN;
        var evHere = d.ev.filter(function (e) {
          return e[0] === i && state.markers[eventMarkerKey(e)] !== false;
        });
        var calHere = state.markers.cal !== false
          ? d.cal.filter(function (item) { return item[0] === i; }) : [];
        var cmpHtml = '';
        if (cmp && cmpAnchor >= 0 && isFinite(cmpRaw[i]) && cmpRaw[i] > 0 && isFinite(d.c[i]) && d.c[cmpAnchor] > 0) {
          var bRet = cmpRaw[i] / cmpRaw[cmpAnchor] - 1;
          var sRet = d.c[i] / d.c[cmpAnchor] - 1;
          cmpHtml = ' <span>' + esc(cmp.label) + ' <b class="mono ' + (bRet >= 0 ? 'up' : 'down') + '">' +
            pct(bRet, 1) + '</b> <span class="muted">(' + esc(labels.vs || 'rel.') + ' ' +
            pct(sRet - bRet, 1) + ')</span></span>';
        }
        var evBits = evHere.map(function (e) {
          return '<span class="chip chip-mini chip-' + e[1].split(':')[0] + '">' +
            esc((labels.kinds || {})[e[1]] || e[1]) + '</span> ' + esc(e[2]);
        }).concat(calHere.map(function (item) {
          var isEx = item[1] === 'ex';
          var tag = isEx ? (labels.exDiv || 'Ex-dividend') : (labels.results || 'Results');
          return '<span class="chip chip-mini ' + (isEx ? 'cal-ex' : 'cal-results') + '">' +
            esc(tag) + '</span> ' + esc(item[2] || '');
        }));
        legend.innerHTML =
          '<span class="mono">' + d.times[i] + '</span>' +
          ' <span>O <b class="mono">' + fmt(d.o[i], 2) + '</b></span>' +
          ' <span>H <b class="mono">' + fmt(d.h[i], 2) + '</b></span>' +
          ' <span>L <b class="mono">' + fmt(d.l[i], 2) + '</b></span>' +
          ' <span>C <b class="mono">' + fmt(d.c[i], 2) + '</b></span>' +
          ' <b class="mono ' + (isFinite(prev) ? (d.c[i] >= prev ? 'up' : 'down') : '') + '">' + pct(d.c[i] / prev - 1, 2) + '</b>' +
          ' <span>' + esc(labels.turnover || 'Turnover') + ' <b class="mono">' + fmt(d.tv[i], 0) + ' k</b></span>' +
          (isFinite(d.z[i]) ? ' <span>' + esc(labels.surprise || 'Surprise') + ' <b class="mono">' + fmt(d.z[i], 1) + 'σ</b></span>' : '') +
          cmpHtml +
          (evBits.length ? '<span class="legend-ev">' + evBits.join('<br>') + '</span>' : '');
      }
      chart.subscribeCrosshairMove(function (param) {
        showLegend(param && param.time !== undefined ? byTime[param.time] : undefined);
      });
      showLegend();
      if (useFocus) focusOn(opts.focus);
      else setRange(state.range || '1y');
    }

    function focusOn(day) {
      var i = d.times.indexOf(day);
      if (i < 0) { for (i = 0; i < d.n && d.times[i] < day; i++); }
      var x = Math.min(i, d.n - 1), at = x + (x >= 0 ? d.gaps[x] : 0), end = d.n - 1 + d.gaps[d.n - 1];
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, at - 60), to: Math.min(end + 2, at + 45) });
    }

    function renderEvents() {
      if (!evList) return;
      var items = d.ev.slice(-40).reverse();
      if (!items.length) { evList.innerHTML = '<li class="muted">' + esc(labels.noEvents || '—') + '</li>'; return; }
      evList.innerHTML = items.map(function (e) {
        var title = esc(e[2] || ''), kind = esc((labels.kinds || {})[e[1]] || e[1]);
        var link = e[3] ? '<a href="' + (opts.eventBase || '') + e[3] + '.html" lang="pl">' + title + '</a>' : '<span lang="pl">' + title + '</span>';
        return '<li><time class="mono muted">' + d.times[e[0]] + '</time><span><span class="chip chip-mini chip-' +
          e[1].split(':')[0] + '">' + kind + '</span> ' + link + '</span></li>';
      }).join('');
    }

    root.addEventListener('uc-theme-change', function () {
      if (market && s) draw();
    });

    host.setAttribute('aria-busy', 'true');
    Promise.all([getJSON(opts.marketUrl), getJSON(opts.stockUrl)]).then(function (res) {
      market = res[0]; s = res[1];
      syncAvailability();
      draw();
      renderEvents();
      host.removeAttribute('aria-busy');
    }).catch(function (err) {
      host.removeAttribute('aria-busy');
      host.innerHTML = '<p class="muted">' + esc(labels.loadError || 'Chart data could not be loaded.') + '</p>';
      if (root.console) console.error(err);
    });
  }

  function esc(x) {
    return String(x).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; });
  }

  // ------------------------------------------------------------------ the market chart

  function market(el, opts) {
    var labels = opts.labels || {}, mData = null, chart = null;
    var selectedKey = 'WIG';
    var selectedLabel = 'WIG';

    function resolveSeries(key) {
      if (!mData) return null;
      var k = String(key || 'WIG');
      var idxMap = mData.index || mData.indices || {};
      var secMap = mData.sectors || {};
      if (idxMap[k] && idxMap[k].length) return idxMap[k];
      if (secMap[k] && secMap[k].length) return secMap[k];
      if (k.indexOf('WIG-') !== 0 && secMap['WIG-' + k] && secMap['WIG-' + k].length) {
        return secMap['WIG-' + k];
      }
      if (k.indexOf('WIG-') === 0 && secMap[k.slice(4)] && secMap[k.slice(4)].length) {
        return secMap[k.slice(4)];
      }
      if (k === 'WIG' && mData.wig && mData.wig.length) return mData.wig;
      return null;
    }

    function syncSwitcherUI() {
      var controls = document.querySelectorAll('[data-market-index]');
      controls.forEach(function (ctrl) {
        var key = ctrl.getAttribute('data-market-index');
        var active = key === selectedKey;
        ctrl.setAttribute('aria-pressed', active ? 'true' : 'false');
        ctrl.classList.toggle('is-active', active);
      });
      document.querySelectorAll('[data-market-title]').forEach(function (heading) {
        heading.textContent = selectedLabel;
      });
    }

    function drawMarket(rangeMode) {
      var t = theme(), savedRange = null;
      if (chart && rangeMode === 'preserve') {
        try { savedRange = chart.timeScale().getVisibleLogicalRange(); } catch (e) { /* ignore */ }
      }
      if (chart) chart.remove();
      chart = LW.createChart(el, baseOptions(t, opts.height || 380));
      var cal = mData.cal || mData.dates || [];
      var seg = mData.seg ? expandSteps(mData.seg, cal.length) : cal.map(function () { return 0; });
      var raw = resolveSeries(selectedKey);
      var vals = raw ? raw.map(num) : [];
      addLine(chart, LW.AreaSeries, {
        lineColor: t.accent, topColor: withAlpha(t.accent, 0.27), bottomColor: withAlpha(t.accent, 0.02),
        lineWidth: 2, priceLineVisible: false }, 0, vals, cal, seg);
      var paneIdx = 0, stressPane = -1, breadthPane = -1;
      if (mData.regime && mData.regime.length) {
        stressPane = ++paneIdx;
        var stress = chart.addSeries(LW.HistogramSeries, {
          priceLineVisible: false, lastValueVisible: false, priceFormat: { type: 'percent' } }, stressPane);
        stress.setData(gapped(cal.map(function (tm, i) {
          var v = num(mData.regime[i]);
          return isFinite(v) ? { time: tm, value: v * 100, color: withAlpha(v > 0.5 ? t.down : t.text, v > 0.5 ? 0.67 : 0.27) } : { time: tm };
        }), seg));
      }
      var b = mData.breadth;
      if (b && b.n200 && b.above200) {
        breadthPane = ++paneIdx;
        addLine(chart, LW.LineSeries, {
          color: t.amber, lineWidth: 1, priceLineVisible: false, lastValueVisible: true,
          priceFormat: { type: 'percent' } }, breadthPane,
          b.n200.map(function (n, i) { return n >= 20 ? 100 * b.above200[i] / n : NaN; }), cal, seg);
      }
      var panes = chart.panes();
      if (panes.length) panes[0].setStretchFactor(panes.length >= 3 ? 4 : panes.length === 2 ? 3 : 1);
      if (stressPane >= 0 && panes[stressPane]) panes[stressPane].setStretchFactor(1);
      if (breadthPane >= 0 && panes[breadthPane]) panes[breadthPane].setStretchFactor(1.4);
      var n = cal.length;
      if (rangeMode === 'preserve' && savedRange && isFinite(savedRange.from) && isFinite(savedRange.to)) {
        chart.timeScale().setVisibleLogicalRange(savedRange);
      } else if (rangeMode === 'fit') {
        chart.timeScale().fitContent();
      } else {
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - 500), to: n + 2 });
      }
      if (opts.legendEl) {
        var bits = ['<span class="key key-wig"></span> ' + esc(selectedLabel)];
        if (stressPane >= 0) {
          bits.push('<span class="key key-stress"></span> ' + esc(labels.stress || 'stress probability'));
        }
        if (breadthPane >= 0) {
          bits.push('<span class="key key-breadth"></span> ' + esc(labels.breadth || 'share above SMA200'));
        }
        opts.legendEl.innerHTML = bits.join(' · ');
      }
    }

    function selectIndex(key, label) {
      if (!key) return;
      selectedKey = key;
      selectedLabel = label || key;
      syncSwitcherUI();
      if (mData) drawMarket('fit');
    }

    document.addEventListener('click', function (ev) {
      var target = ev.target && ev.target.closest ? ev.target.closest('[data-market-index]') : null;
      if (!target) return;
      var key = target.getAttribute('data-market-index');
      if (!key) return;
      var lbl = target.getAttribute('data-market-label') || key;
      selectIndex(key, lbl);
    });

    root.addEventListener('uc-theme-change', function () {
      if (mData) drawMarket('preserve');
    });

    var initialActive = document.querySelector('[data-market-index].is-active, [data-market-index][aria-pressed="true"]');
    if (initialActive) {
      var initKey = initialActive.getAttribute('data-market-index');
      if (initKey) {
        selectedKey = initKey;
        selectedLabel = initialActive.getAttribute('data-market-label') || initKey;
      }
    }
    syncSwitcherUI();

    getJSON(opts.marketUrl).then(function (m) {
      mData = m;
      if (!resolveSeries(selectedKey) && resolveSeries('WIG')) {
        selectedKey = 'WIG';
        selectedLabel = 'WIG';
      }
      syncSwitcherUI();
      drawMarket('default');
    }).catch(function (err) {
      el.innerHTML = '<p class="muted">' + esc(labels.loadError || 'Chart data could not be loaded.') + '</p>';
      if (root.console) console.error(err);
    });
  }

  root.UCChart = { stock: stock, market: market, pct: pct, fmt: fmt, esc: esc, getJSON: getJSON };
})(this);
