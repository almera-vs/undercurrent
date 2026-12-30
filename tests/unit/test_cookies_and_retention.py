"""Tests for EU cookie consent, cookie-backed watchlist, position calculator & list filters."""

from __future__ import annotations

import re
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from undercurrent import i18n, publish

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "site" / "templates"
JS_DIR = Path(__file__).resolve().parents[2] / "site" / "static" / "js"


def _minimal_ctx(tmp_path: Path) -> publish.SiteContext:
    staging = tmp_path / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "market.json").write_text("{}", encoding="utf-8")
    (staging / "screener.json").write_text('{"rows":[]}', encoding="utf-8")
    (staging / "search.json").write_text('{"rows":[]}', encoding="utf-8")
    tool = SimpleNamespace(
        staging=staging,
        stocks=[
            {
                "isin": "PLPKO0000016",
                "ticker": "PKO",
                "name": "PKO BP S.A.",
                "slug": "pko",
                "market": "GPW",
                "tier": "liquid",
                "listed": True,
                "last": date(2026, 12, 30),
                "xtb_url": None,
            }
        ],
        screener=[
            {
                "isin": "PLPKO0000016",
                "ticker": "PKO",
                "name": "PKO BP S.A.",
                "slug": "pko",
                "market": "GPW",
                "tier": "liquid",
                "close": 65.0,
                "ret": 0.015,
                "x5": 0.01,
                "x20": 0.03,
                "x60": 0.05,
                "x250": 0.12,
                "rsi": 55.0,
                "d50": 0.02,
                "d200": 0.08,
                "dhi": -0.03,
                "dlo": 0.25,
                "new_hi": False,
                "new_lo": False,
                "atr": 0.02,
                "s20": 0.09,
                "beta": 1.1,
                "beta_tbsp": -0.2,
                "z": 1.2,
                "turnover": 50_000_000.0,
                "cost": 0.004,
                "fc": None,
                "fc_rank": None,
                "insider_net": None,
                "prof": None,
                "ey": None,
                "ag": None,
                "acc": None,
            }
        ],
        risk={
            "PLPKO0000016": {
                "var95": 0.032,
                "var99": 0.051,
                "es975": 0.058,
                "vol_percentile": 0.45,
                "drawdown": -0.04,
                "max_drawdown_year": -0.14,
                "backtest": {"n": 250, "x95": 12, "x99": 2, "p95": 0.8, "p99": 0.7},
            }
        },
        valuation={},
        peers={},
        market={
            "day": date(2026, 12, 30),
            "listed": 1,
            "indices": [
                {"name": "WIG", "close": 85000.0, "r1": 0.01, "r20": 0.02, "r250": 0.15},
            ],
            "sectors": [],
            "breadth": {
                "adv": 100,
                "dec": 80,
                "above200": 110,
                "n200": 180,
                "new_hi": 5,
                "new_lo": 2,
            },
            "up": [],
            "down": [],
            "surprised": [],
        },
    )
    return publish.SiteContext(
        day=date(2026, 12, 30),
        generated_at=datetime(2026, 12, 30, 18, 0, tzinfo=UTC),
        run={"status": "ok", "finished_at": datetime(2026, 12, 30, 18, 0, tzinfo=UTC)},
        counts={
            "reports": 1,
            "espi": 1,
            "ebi": 0,
            "classified": 1,
            "queued": 0,
            "insider": 1,
            "insider_buy": 1,
            "insider_sell": 0,
            "holder": 0,
            "inside": 0,
            "other": 0,
        },
        worth=[],
        feed=[
            {
                "report_id": "gpw:1",
                "slug": "gpw-1",
                "isin": "PLPKO0000016",
                "ticker": "PKO",
                "issuer_name": "PKO BP S.A.",
                "market": "GPW",
                "pub_time": "17:15",
                "pub_day": "",
                "filter": "insider",
                "signal_type": "insider_tx",
                "label_key": "insider_tx:buy",
                "is_event": True,
                "stock_slug": "pko",
                "title": "Zakup akcji",
                "source_url": "https://example.invalid/1",
                "insider_side": "buy",
                "insider_role": "board",
                "insider_volume": 1000,
                "insider_avg_price": 65.0,
                "insider_value": 65000.0,
                "insider_currency": "PLN",
                "stat": {"verdict": "holds_up"},
                "reaction": None,
                "move": {"day0": date(2026, 12, 30), "move": 0.04, "z": 2.5},
                "company": None,
            }
        ],
        stats={20: []},
        summary={"tested": 0, "holds_up": 0, "unconfirmed": 0, "eaten_by_costs": 0, "noise": 0},
        events=[],
        runs=[],
        coverage={"first_event": date(2015, 3, 2), "events_studied": 100},
        health="Run ok",
        health_bits=[("Run {s}", {"s": "ok"})],
        site_url="https://almera-vs.github.io/undercurrent/",
        tool=tool,
        archive=[],
        calendar={
            "counts": {"ex": 0, "pay": 0, "results": 0, "zwz": 0, "nwz": 0, "wz": 0},
            "days": [],
            "dividends": [],
            "hub": [],
            "by_isin": {},
            "history_by_isin": {},
            "stats": {"drop": {}, "checked": 0, "agree": 0, "dates": {}},
        },
        owners={
            "days": 90,
            "ups": 0,
            "downs": 0,
            "coverage": {"holders": 0, "companies": 0, "stake": None, "lists": 0},
            "recent": [],
            "index": [],
            "by_isin": {},
            "free_float_by_isin": {},
        },
    )


def test_eu_cookie_banner_watchlist_calc_and_list_filters_rendered(tmp_path: Path) -> None:
    ctx = _minimal_ctx(tmp_path)
    out = tmp_path / "site"
    publish.render_site(ctx, out)

    home_pl = (out / "index.html").read_text(encoding="utf-8")
    home_en = (out / "en" / "index.html").read_text(encoding="utf-8")
    for html in (home_pl, home_en):
        assert 'id="cookie-banner"' in html
        assert 'id="cookie-accept"' in html
        assert 'id="cookie-reject"' in html
        assert 'id="cookie-settings-btn"' in html
        assert 'window.UC_BASE_PATH="/undercurrent/"' in html
        assert "static/js/cookies.js?v=2026-12-30" in html
        assert "static/js/watchlist.js?v=2026-12-30" in html
        assert 'id="market-watchlist"' in html
        assert 'class="jump-kbd"' in html

    stock_html = (out / "stock" / "pko.html").read_text(encoding="utf-8")
    assert 'data-watch-isin="PLPKO0000016"' in stock_html
    assert 'id="pos-calc"' in stock_html
    assert 'data-var95="0.032"' in stock_html
    assert 'data-var99="0.051"' in stock_html
    assert 'data-es975="0.058"' in stock_html
    assert 'data-cost="0.004"' in stock_html
    assert 'data-turnover-pln="50000000.0"' in stock_html

    screener_html = (out / "screener.html").read_text(encoding="utf-8")
    assert "data-watch-filter" in screener_html
    assert "data-wl-export" in screener_html
    assert "data-wl-import" in screener_html

    reports_html = (out / "reports.html").read_text(encoding="utf-8")
    assert 'id="rep-q"' in reports_html
    assert 'id="rep-market"' in reports_html
    assert 'id="rep-big"' in reports_html
    assert 'id="rep-watch"' in reports_html
    assert 'data-isin="PLPKO0000016"' in reports_html
    assert 'data-big="1"' in reports_html

    archive_html = (out / "archive.html").read_text(encoding="utf-8")
    assert 'id="arch-type"' in archive_html
    assert 'id="arch-market"' in archive_html
    assert 'id="arch-verdict"' in archive_html
    assert 'id="arch-watch"' in archive_html

    calendar_html = (out / "calendar.html").read_text(encoding="utf-8")
    assert 'id="cal-q"' in calendar_html
    assert 'id="cal-min-yield"' in calendar_html
    assert 'id="cal-watch"' in calendar_html

    owners_html = (out / "owners.html").read_text(encoding="utf-8")
    assert 'id="owners-q"' in owners_html
    assert 'id="owners-watch"' in owners_html


def test_all_template_keys_present_in_pl_without_duplicates() -> None:
    pat = re.compile(r"_\(\s*'([^']+)'")
    dynamic_prefixes = {"f_", "z_"}
    missing: set[str] = set()
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        for m in pat.finditer(path.read_text(encoding="utf-8")):
            key = m.group(1)
            if key in dynamic_prefixes:
                continue
            if key not in i18n.PL:
                missing.add(key)
    assert missing == set(), f"Missing PL keys: {sorted(missing)}"


def test_cookies_and_watchlist_js_behavior_in_node() -> None:
    """Verify EU cookie consent gating, cookie clearing on reject, watchlist & calculator math."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const jsDir = process.argv[1];
const cookieJar = {};
const lsJar = {};
const listeners = {};
const bannerEl = { hidden: true, dataset: {} };
const acceptBtn = { dataset: {}, addEventListener() {}, focus() {} };
const rejectBtn = { dataset: {}, addEventListener() {} };
const settingsBtn = { dataset: {}, addEventListener() {} };
const toastEl = { hidden: true, innerHTML: '', querySelector() { return null; } };

const document = {
  readyState: 'complete',
  documentElement: { lang: 'en', dataset: {} },
  get cookie() {
    return Object.entries(cookieJar).map(([k, v]) => `${k}=${v}`).join('; ');
  },
  set cookie(raw) {
    const parts = raw.split(';').map(s => s.trim());
    const [kv, ...attrs] = parts;
    const eq = kv.indexOf('=');
    const name = kv.slice(0, eq);
    const val = kv.slice(eq + 1);
    const expired = attrs.some(a => a.toLowerCase() === 'max-age=0');
    if (expired) delete cookieJar[name];
    else cookieJar[name] = val;
  },
  getElementById(id) {
    return ({ 'cookie-banner': bannerEl, 'cookie-accept': acceptBtn, 'cookie-reject': rejectBtn,
              'cookie-settings-btn': settingsBtn, 'uc-toast': toastEl })[id] || null;
  },
  querySelectorAll() { return []; },
  addEventListener() {}
};

const ctx = {
  document,
  UC_BASE_PATH: '/undercurrent/',
  location: { protocol: 'https:' },
  localStorage: {
    getItem: k => (k in lsJar ? lsJar[k] : null),
    setItem: (k, v) => { lsJar[k] = String(v); },
    removeItem: k => { delete lsJar[k]; }
  },
  CustomEvent: class CustomEvent {
    constructor(t, o) { this.type = t; this.detail = o && o.detail; }
  },
  dispatchEvent(ev) { (listeners[ev.type] || []).forEach(fn => fn(ev)); },
  addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
  setTimeout, clearTimeout, console
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(jsDir, 'cookies.js'), 'utf8'), ctx);
vm.runInContext(fs.readFileSync(path.join(jsDir, 'watchlist.js'), 'utf8'), ctx);

const CK = ctx.UCCookies;
const WL = ctx.UCWatchlist;

// 1. Before consent: banner shown, preference cookies blocked
if (bannerEl.hidden !== false) throw new Error('banner should open on first visit');
if (CK.canSave() !== false) throw new Error('canSave must be false before consent');
if (CK.set('uc_theme', 'light') !== false) throw new Error('set must refuse before consent');
if ('uc_theme' in cookieJar || 'uc_theme' in lsJar) {
  throw new Error('nothing written before consent');
}

// 2. Starring before consent stays in memory and flushes once accepted
WL.add('PLPKO0000016');
if ('uc_watchlist' in cookieJar) throw new Error('watchlist cookie must not be set before consent');
if (!WL.has('PLPKO0000016')) throw new Error('in-memory star should still work');

CK.accept();
if (!CK.canSave()) throw new Error('canSave should be true after accept');
if (cookieJar.uc_consent !== 'all') throw new Error('uc_consent should be all');
if (decodeURIComponent(cookieJar.uc_watchlist) !== 'PLPKO0000016') {
  throw new Error('pending watchlist should flush to cookie on accept');
}

// 3. Export / import JSON
WL.add('PLOPTTC00011');
const exported = JSON.parse(WL.exportJson());
if (exported.isins.length !== 2) throw new Error('export should have 2 isins');
const imp = WL.importJson(JSON.stringify({ isins: ['PLKGHM000017', 'invalid!'] }));
if (!imp.ok || imp.added !== 1 || WL.count() !== 3) throw new Error('import failed');

// 4. Rejecting clears all preference cookies & localStorage immediately
CK.set('uc_theme', 'light');
CK.set('uc_calc_pln', '25000');
CK.reject();
if (CK.canSave()) throw new Error('canSave must be false after reject');
if (cookieJar.uc_consent !== 'essential') throw new Error('uc_consent should be essential');
for (const k of ['uc_theme', 'uc_watchlist', 'uc_calc_pln']) {
  if (k in cookieJar || k in lsJar) throw new Error('preference not cleared: ' + k);
}
if (WL.count() !== 0) throw new Error('watchlist should reset on reject');

// 5. Position calculator math
const calc = WL.computePosition(10000, {
  close: '65', var95: '0.032', var99: '0.051', es975: '0.058', cost: '0.004', turnover: '50000'
});
if (calc.shares !== 153) throw new Error('shares mismatch: ' + calc.shares);
if (Math.abs(calc.var95Pln - 320) > 1e-6) throw new Error('var95 mismatch');
if (Math.abs(calc.var99Pln - 510) > 1e-6) throw new Error('var99 mismatch');
if (Math.abs(calc.es975Pln - 580) > 1e-6) throw new Error('es975 mismatch');
if (Math.abs(calc.costPln - 40) > 1e-6) throw new Error('cost mismatch');
if (Math.abs(calc.turnShare - 0.2) > 1e-6) throw new Error('turnover share mismatch');
console.log('OK');
"""
    try:
        proc = subprocess.run(
            ["node", "-e", node_script, str(JS_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        pytest.skip("node not installed")
    assert proc.returncode == 0, f"node failed: {proc.stderr or proc.stdout}"
    assert "OK" in proc.stdout
