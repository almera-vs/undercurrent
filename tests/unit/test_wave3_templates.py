"""Unit tests for Wave 3 templates, hubs, CAR sparklines, i18n, and terms/how alignment."""

from __future__ import annotations

import ast
import re
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from undercurrent import i18n, pages, publish, terms

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "site" / "templates"


def _make_ctx(**overrides: Any) -> publish.SiteContext:
    day = date(2026, 12, 30)
    stock_a = {
        "isin": "PLPKO0000016",
        "ticker": "PKO",
        "name": "PKO BP S.A.",
        "slug": "pko",
        "market": "GPW",
        "listed": True,
        "tier": "liquid",
        "last": day,
        "first": date(2020, 1, 2),
        "xtb_url": None,
    }
    stock_nc = {
        "isin": "PLNEWCO00011",
        "ticker": "NWC",
        "name": "NewCo S.A.",
        "slug": "nwc",
        "market": "NC",
        "listed": True,
        "tier": "tradable",
        "last": day,
        "first": date(2022, 1, 3),
        "xtb_url": None,
    }
    tool = SimpleNamespace(
        stocks=[stock_a, stock_nc],
        slug_by_isin={stock_a["isin"]: "pko", stock_nc["isin"]: "nwc"},
        staging=Path("/nonexistent-staging-dir"),
        market={
            "day": day,
            "listed": 2,
            "regime": 0.25,
            "indices": [
                {"name": "WIG", "close": 85000.0, "r1": 0.01, "r20": 0.03, "r250": 0.15},
                {"name": "MWIG40", "close": 6200.0, "r1": -0.005, "r20": 0.01, "r250": 0.08},
            ],
            "sectors": [
                {
                    "key": "BANKI",
                    "close": 12000.0,
                    "r1": 0.02,
                    "x5": 0.01,
                    "x20": 0.04,
                    "x60": 0.08,
                    "x250": 0.12,
                    "trend": 102.0,
                    "momentum": 101.0,
                    "quadrant": "leading",
                    "week_ago": "improving",
                    "tail": [[100.0, 100.0], [102.0, 101.0]],
                }
            ],
            "breadth": {
                "adv": 100,
                "dec": 80,
                "above200": 95,
                "n200": 150,
                "new_hi": 5,
                "new_lo": 2,
            },
            "up": [],
            "down": [],
            "surprised": [],
        },
        screener=[
            {
                "isin": stock_a["isin"],
                "ticker": "PKO",
                "name": "PKO BP S.A.",
                "slug": "pko",
                "close": 60.0,
                "ret": 0.01,
                "x5": 0.01,
                "x20": 0.03,
                "x60": 0.05,
                "x250": 0.20,
                "rsi": 55.0,
                "d50": 0.02,
                "d200": 0.10,
                "dhi": -0.04,
                "dlo": 0.30,
                "atr": 0.02,
                "s20": 0.08,
                "beta": 1.1,
                "beta_tbsp": -0.4,
                "z": 0.5,
                "turnover": 50_000_000.0,
                "cost": 0.012,
                "fc": 0.02,
                "fc_rank": 3,
                "insider_net": 100_000.0,
                "prof": 0.08,
                "ey": 0.10,
                "ag": 0.05,
                "acc": -0.01,
                "new_hi": False,
                "new_lo": False,
            },
            {
                "isin": stock_nc["isin"],
                "ticker": "NWC",
                "name": "NewCo S.A.",
                "slug": "nwc",
                "close": 12.0,
                "ret": -0.01,
                "x5": 0.0,
                "x20": -0.02,
                "x60": 0.0,
                "x250": 0.05,
                "rsi": 42.0,
                "d50": -0.01,
                "d200": 0.01,
                "dhi": -0.15,
                "dlo": 0.10,
                "atr": 0.04,
                "s20": 0.14,
                "beta": 0.7,
                "beta_tbsp": None,
                "z": -0.3,
                "turnover": 25_000.0,
                "cost": 0.052,
                "fc": None,
                "fc_rank": None,
                "insider_net": None,
                "prof": None,
                "ey": None,
                "ag": None,
                "acc": None,
                "new_hi": False,
                "new_lo": False,
            },
        ],
        valuation={
            stock_a["isin"]: {
                "market_cap": 75_000_000_000.0,
                "sector": "Finanse - banki",
                "peer_group": "sector",
                "ep": 0.10,
                "pe": 10.0,
                "bp": 0.80,
                "pbv": 1.25,
                "fcf_yield": 0.09,
                "ebit_yield": 0.12,
                "dividend_yield": 0.06,
                "ep_pct": 0.7,
                "bp_pct": 0.6,
                "fcf_yield_pct": 0.8,
                "ebit_yield_pct": 0.75,
                "dividend_yield_pct": 0.85,
                "value_score_pct": 0.7,
                "dcf": {"0.1": 0.05},
                "fiscal_year_end": date(2025, 12, 31),
                "fscore": None,
                "stale": None,
                "altman": None,
                "is_nc": False,
            },
            stock_nc["isin"]: {
                "market_cap": 120_000_000.0,
                "sector": None,
                "peer_group": "market",
                "ep": 0.08,
                "pe": 12.5,
                "bp": 0.50,
                "pbv": 2.0,
                "fcf_yield": 0.05,
                "ebit_yield": 0.09,
                "dividend_yield": None,
                "ep_pct": None,
                "bp_pct": None,
                "fcf_yield_pct": None,
                "ebit_yield_pct": None,
                "dividend_yield_pct": None,
                "value_score_pct": None,
                "dcf": None,
                "fiscal_year_end": date(2025, 12, 31),
                "fscore": None,
                "stale": None,
                "altman": None,
                "is_nc": True,
            },
        },
        risk={},
        peers={},
    )
    spark_up = pages.car_spark_svg(
        [{"day": -2, "mean_car": -0.01}, {"day": 0, "mean_car": 0.0}, {"day": 5, "mean_car": 0.03}]
    )
    spark_dn = pages.car_spark_svg(
        [{"day": -2, "mean_car": 0.01}, {"day": 0, "mean_car": 0.0}, {"day": 5, "mean_car": -0.02}]
    )
    stat_row = {
        "signal_key": "insider_tx:buy",
        "verdict": "holds_up",
        "n": 120,
        "mean_car": 0.03,
        "ci_lo": 0.01,
        "ci_hi": 0.05,
        "hit_rate": 0.62,
        "q_value": 0.004,
        "oos_mean_net": 0.015,
        "oos_n": 30,
        "oos_last_rule": "long 20d",
        "deflated_sharpe": 0.96,
        "spark": spark_up,
    }
    setup_row = {
        "signal_key": "setup:rsi_below_30",
        "preset_key": "rsi_low",
        "verdict": "noise",
        "n": 250,
        "mean_car": -0.01,
        "ci_lo": -0.02,
        "ci_hi": 0.005,
        "hit_rate": 0.48,
        "q_value": 0.42,
        "oos_mean_net": -0.012,
        "oos_n": 80,
        "oos_last_rule": None,
        "deflated_sharpe": 0.1,
        "spark": spark_dn,
    }
    base = {
        "day": day,
        "generated_at": datetime(2026, 12, 30, 19, 0, tzinfo=UTC),
        "run": {"status": "ok", "finished_at": datetime(2026, 12, 30, 19, 0, tzinfo=UTC)},
        "counts": {
            "reports": 10,
            "espi": 7,
            "ebi": 3,
            "classified": 10,
            "queued": 0,
            "insider": 2,
            "insider_buy": 2,
            "insider_sell": 0,
            "holder": 1,
            "inside": 3,
            "other": 4,
        },
        "worth": [],
        "feed": [],
        "stats": {20: [stat_row]},
        "summary": {
            "tested": 1,
            "holds_up": 1,
            "unconfirmed": 0,
            "eaten_by_costs": 0,
            "untested": 0,
            "noise": 0,
            "too_few": 0,
        },
        "events": [],
        "runs": [],
        "coverage": {"first_event": date(2020, 1, 1), "events_studied": 1000},
        "health": "Run ok",
        "site_url": "https://almera-vs.github.io/undercurrent/",
        "tool": tool,
        "setups": {20: [setup_row]},
        "calendar": {
            "days": [],
            "dividends": [],
            "counts": {"ex": 1, "pay": 0, "results": 0, "zwz": 0, "nwz": 0, "wz": 0},
            "stats": {"drop": {}, "checked": 10, "agree": 9, "dates": {}},
            "by_isin": {},
            "history_by_isin": {},
            "hub": [
                {
                    "isin": stock_a["isin"],
                    "stock": stock_a,
                    "dps": 3.5,
                    "currency": "PLN",
                    "yield": 0.058,
                    "stage": "resolved",
                    "upcoming": True,
                    "ex_date": date(2027, 1, 15),
                    "pay_date": date(2027, 1, 25),
                    "fiscal_year": 2026,
                    "streak": 4,
                    "years_paid": 6,
                    "median_drop": 0.82,
                    "checked_n": 5,
                    "agreed_n": 5,
                }
            ],
        },
        "owners": {
            "days": 30,
            "recent": [],
            "ups": 0,
            "downs": 0,
            "coverage": {"holders": 1, "companies": 1, "stake": 0.9, "lists": 10},
            "index": [
                {
                    "name": "Skarb Państwa",
                    "anchor": "holder-skarb-panst",
                    "companies": 5,
                    "stakes": [{"stock": stock_a, "pct": 29.43}],
                }
            ],
            "by_isin": {
                stock_a["isin"]: [
                    {
                        "name": "Skarb Państwa",
                        "pct": 29.43,
                        "as_of": date(2026, 10, 1),
                        "stale": False,
                        "anchor": "holder-skarb-panst",
                        "in_index": True,
                    }
                ]
            },
            "free_float_by_isin": {
                stock_a["isin"]: {"known_pct": 29.43, "implied_free_float": 70.57, "overlap": False}
            },
        },
        "financials": {
            stock_a["isin"]: {
                "currency": "PLN",
                "ttm": {
                    "label": "TTM (Q3 2026)",
                    "as_of": date(2026, 9, 30),
                    "method": "ytd_diff",
                    "revenue": 1_200_000_000.0,
                    "operating_profit": 400_000_000.0,
                    "net_profit": 300_000_000.0,
                    "operating_cash_flow": 350_000_000.0,
                    "equity": 5_000_000_000.0,
                },
                "annual": [
                    {
                        "year": 2025,
                        "period_end": date(2025, 12, 31),
                        "revenue": 1_000_000_000.0,
                        "operating_profit": 350_000_000.0,
                        "net_profit": 250_000_000.0,
                        "operating_cash_flow": 300_000_000.0,
                        "fcf": 200_000_000.0,
                        "equity": 4_800_000_000.0,
                        "assets": 10_000_000_000.0,
                        "eps": 2.0,
                        "rev_yoy": 0.1,
                        "net_yoy": 0.12,
                        "nonstandard_period": True,
                    }
                ],
                "quarterly": [],
                "sparks": {},
            }
        },
        "news_by_isin": {
            stock_a["isin"]: [
                {
                    "date": date(2026, 12, 29),
                    "time": "14:30",
                    "source": "PAP",
                    "title": "PKO BP expands lending",
                    "url": "https://example.com/news/1",
                    "event": True,
                    "routine": False,
                }
            ]
        },
        "insiders_hub": {
            "window_days": 90,
            "cluster_days": 30,
            "summary": {
                "buys_30d": 3,
                "sells_30d": 1,
                "buy_pln_30d": 500_000.0,
                "sell_pln_30d": 100_000.0,
                "buys_90d": 8,
                "sells_90d": 4,
                "buy_pln_90d": 1_200_000.0,
                "sell_pln_90d": 450_000.0,
                "cluster_count": 1,
            },
            "clusters": [
                {
                    "isin": stock_a["isin"],
                    "stock": stock_a,
                    "distinct_buyers": 2,
                    "buys": 3,
                    "buy_pln": 500_000.0,
                    "buyers": ["Jan Kowalski", "Anna Nowak"],
                    "last_date": date(2026, 12, 28),
                }
            ],
            "top_buys": [
                {
                    "isin": stock_a["isin"],
                    "stock": stock_a,
                    "buys": 3,
                    "buy_pln": 500_000.0,
                    "distinct_buyers": 2,
                    "last_date": date(2026, 12, 28),
                    "is_cluster": True,
                }
            ],
            "top_sells": [],
            "recent": [
                {
                    "isin": stock_a["isin"],
                    "stock": stock_a,
                    "date": date(2026, 12, 28),
                    "person": "Jan Kowalski",
                    "role": "CEO",
                    "side": "buy",
                    "volume": 1000.0,
                    "price": 60.0,
                    "value": 60_000.0,
                    "currency": "PLN",
                    "venue": None,
                    "slug": None,
                    "source_url": "https://example.com/rep/1",
                    "is_cluster": True,
                }
            ],
        },
        "pick": {
            "ready": True,
            "is_live": True,
            "held_since": date(2026, 12, 28),
            "summary": {
                "verdict": "unconfirmed",
                "scored_on": date(2026, 12, 28),
                "oos_weeks": 52,
                "ic_mean": 0.06,
                "ic_t": 2.1,
                "top10_total": 0.14,
                "basket_total": 0.05,
                "basket_weeks": 52,
                "basket_total_net": 0.12,
                "basket_active_total_net": 0.07,
                "basket_deflated_sharpe": 0.91,
                "basket_turnover": 0.18,
                "basket_cost_total": 0.04,
                "total_net": 0.08,
                "band_coverage": 0.89,
                "live_coverage": None,
                "ledger_scored_weeks": 0,
            },
            "pick": {
                "isin": stock_a["isin"],
                "ticker": "PKO",
                "name": "PKO BP S.A.",
                "slug": "pko",
                "weight": 1 / 15,
                "source": "basket",
                "row": {"expected": 0.025, "f_turnover": 17.5},
                "rank": 1,
                "universe": 100,
                "logo": None,
                "initials": "PK",
                "hue": 200,
                "xtb_url": None,
                "why": [],
                "reports": [],
                "returns": {},
                "bad_case": -0.08,
                "chart": {"pl": "", "en": ""},
            },
            "top": [],
            "live": [],
            "model": [],
            "ablation": [
                {
                    "variant": "base",
                    "features": 12,
                    "adopted": True,
                    "ic_mean": 0.05,
                    "ic_t": 2.0,
                    "total_net": 0.1,
                    "switches": 18,
                }
            ],
            "basket": {
                "rows": [
                    {
                        "isin": stock_a["isin"],
                        "ticker": "PKO",
                        "name": "PKO BP S.A.",
                        "slug": "pko",
                        "expected": 0.025,
                        "weight": 1 / 15,
                        "bar": 100,
                    }
                ],
                "invested": 1.0,
                "wig": 0.0,
                "max_names": 15,
                "keep": 45,
                "max_per_sector": 4,
                "live_total": None,
                "live_weeks": 0,
                "diff": {
                    "prev_week": date(2026, 12, 21),
                    "added": [
                        {"isin": stock_a["isin"], "ticker": "PKO", "name": "PKO", "slug": "pko"}
                    ],
                    "removed": [
                        {"isin": "PLOLD0000001", "ticker": "OLD", "name": "Old", "slug": None}
                    ],
                    "kept_n": 14,
                },
            },
        },
    }
    base.update(overrides)
    return publish.SiteContext(**base)


def test_car_spark_svg_directions_and_empty() -> None:
    assert pages.car_spark_svg([]) == ""
    assert pages.car_spark_svg([{"day": 0, "mean_car": 0.01}]) == ""

    up = pages.car_spark_svg(
        [{"day": -5, "mean_car": -0.01}, {"day": 0, "mean_car": 0.0}, {"day": 20, "mean_car": 0.04}]
    )
    assert 'aria-hidden="true"' in up
    assert "line-up" in up
    assert 'class="zero"' in up
    assert 'class="event"' in up

    down = pages.car_spark_svg([{"day": 1, "mean_car": 0.01}, {"day": 5, "mean_car": -0.03}])
    assert "line-down" in down
    assert 'class="event"' not in down


def test_i18n_zero_duplicates_and_full_template_coverage() -> None:
    src = Path(i18n.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    tables: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) in (
            "PL",
            "EN_OVERRIDES",
        ):
            keys = [
                k.value
                for k in node.value.keys  # type: ignore[union-attr]
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            ]
            assert len(keys) == len(set(keys)), f"Duplicate keys in {node.target.id}"
            tables[node.target.id] = set(keys)

    rx = re.compile(r"_\('([^']+)'")
    missing: list[tuple[str, str]] = []
    for p in sorted(TEMPLATES_DIR.glob("*.html")):
        txt = p.read_text(encoding="utf-8")
        for m in rx.finditer(txt):
            k = m.group(1)
            if k not in tables["PL"] and k not in ("f_", "z_"):
                missing.append((p.name, k))
        if p.name == "how.html":
            for m in re.finditer(r"item\('[^']+',\s*'([^']+)',\s*\[([^\]]+)\]\)", txt):
                if m.group(1) not in tables["PL"]:
                    missing.append(("how.html", m.group(1)))
                for g in re.findall(r"'([^']+)'", m.group(2)):
                    if g not in tables["PL"]:
                        missing.append(("how.html", g))
    assert not missing, f"Missing PL translations: {missing}"


def test_terms_and_how_anchors_aligned() -> None:
    assert terms.HOW["beta_tbsp"] == "beta-tbsp"
    for key in ("free_float", "ttm", "cluster_buy"):
        assert key in terms.TERMS
        assert terms.label(key, "pl")
        assert terms.label(key, "en")
        assert key in terms.HOW

    how_html = (TEMPLATES_DIR / "how.html").read_text(encoding="utf-8")
    anchors = set(re.findall(r"item\('([^']+)'", how_html)) | set(
        re.findall(r'id="([^"]+)"', how_html)
    )
    for term_key, anchor in terms.HOW.items():
        assert anchor in anchors, f"terms.HOW[{term_key!r}] -> #{anchor} missing in how.html"


def test_render_site_wave3_hubs_sitemap_and_features(tmp_path: Path) -> None:
    ctx = _make_ctx()
    out = tmp_path / "_site"
    publish.render_site(ctx, out)

    # New hubs rendered in both PL (root) and EN (/en/)
    for rel in ("dividends.html", "insiders.html", "en/dividends.html", "en/insiders.html"):
        p = out / rel
        assert p.exists(), f"{rel} missing"

    # Sitemap indexes dividends.html and insiders.html in PL & EN
    sitemap = ET.fromstring((out / "sitemap.xml").read_text(encoding="utf-8"))
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [el.text for el in sitemap.findall(".//s:loc", ns) if el.text]
    assert any(u.endswith("/dividends.html") for u in locs)
    assert any(u.endswith("/en/dividends.html") for u in locs)
    assert any(u.endswith("/insiders.html") for u in locs)
    assert any(u.endswith("/en/insiders.html") for u in locs)

    # Nav menu includes both hubs
    market_html = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="dividends.html"' in market_html
    assert 'href="insiders.html"' in market_html
    assert 'data-market-index="WIG"' in market_html
    assert 'data-market-index="WIG-BANKI"' in market_html
    assert "data-market-title" in market_html

    # Stock page: indicator params, TTM, nonstandard_period badge, free float, anchor link, news
    pko_html = (out / "stock" / "pko.html").read_text(encoding="utf-8")
    for pid in (
        "ind-params",
        "param-sma1",
        "param-sma2",
        "param-sma3",
        "param-bb",
        "param-bb-k",
        "param-rsi",
        "param-macd-fast",
        "param-macd-slow",
        "param-macd-sig",
        "param-reset",
    ):
        assert f'id="{pid}"' in pko_html
    assert "fin-ttm-row" in pko_html
    assert "badge-warn" in pko_html
    assert "70,6%" in pko_html
    assert "../owners.html#holder-skarb-panst" in pko_html
    assert "PKO BP expands lending" in pko_html

    # NewConnect valuation note
    nwc_html = (out / "stock" / "nwc.html").read_text(encoding="utf-8")
    assert "NewConnect" in nwc_html
    assert "nc" in nwc_html.lower()
    assert "ESEF" in nwc_html

    # Owners anchor target IDs
    owners_html = (out / "owners.html").read_text(encoding="utf-8")
    assert 'id="holder-skarb-panst"' in owners_html

    # Pick page: weekly diff, DSR/turnover/cost KPIs, ablations
    pick_html = (out / "pick.html").read_text(encoding="utf-8")
    assert "basket-diff" in pick_html
    assert "OLD" in pick_html
    assert "0,91" in pick_html
    assert "18,0%" in pick_html
    assert "ablation-table" in pick_html

    # Signals page: CAR sparklines + preset link
    sig_html = (out / "signals.html").read_text(encoding="utf-8")
    assert "sig-spark" in sig_html
    assert "car-spark" in sig_html
    assert 'href="screener.html#preset=rsi_low"' in sig_html

    # Dividends & Insiders hubs content
    div_html = (out / "dividends.html").read_text(encoding="utf-8")
    assert "hub-controls" in div_html
    assert "PKO" in div_html

    ins_html = (out / "insiders.html").read_text(encoding="utf-8")
    assert "cluster-grid" in ins_html
    assert "Jan Kowalski" in ins_html
    assert "Anna Nowak" in ins_html
