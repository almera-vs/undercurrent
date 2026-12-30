"""Unit tests for foreign-currency event rendering, internal cross-links, and stock panels."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from undercurrent import i18n, pages, publish, terms


def _base_ctx(
    *,
    pick: dict[str, Any] | None = None,
    owners: dict[str, Any] | None = None,
    tool: Any = None,
) -> publish.SiteContext:
    return publish.SiteContext(
        day=date(2026, 11, 12),
        generated_at=datetime(2026, 11, 12, 20, tzinfo=UTC),
        run={"status": "ok", "finished_at": datetime(2026, 11, 12, 19, 30, tzinfo=UTC)},
        counts={"reports": 5, "insider": 2, "inside": 1, "holder": 1, "other": 1},
        worth=[],
        feed=[],
        stats={},
        summary={},
        events=[],
        runs=[],
        coverage={},
        health="Run ok",
        site_url="https://example.invalid/",
        pick=pick,
        owners=owners,
        tool=tool,
    )


def _render(template: str, lang: str = "en", **kw: Any) -> str:
    env = publish._env(lang)
    defaults: dict[str, Any] = {
        "ctx": _base_ctx(),
        "root": "../" if template in ("event.html", "stock.html") else "",
        "assets": "../" if template in ("event.html", "stock.html") else "",
        "other_lang_url": "",
        "other_lang": "en" if lang == "pl" else "pl",
        "kinds": i18n.SIGNAL_LABELS[lang],
    }
    defaults.update(kw)
    return env.get_template(template).render(**defaults)


def _event_payload(
    *, currency: str | None = "PLN", past_currency: str | None = "EUR"
) -> dict[str, Any]:
    company = pages.CompanyContext(
        last_close=50.0,
        last_date=date(2026, 11, 12),
        median_close=48.0,
        median_turnover=250_000.0,
        buyable=True,
        tier="liquid",
        spark={"en": "", "pl": ""},
    )
    return {
        "report_id": "gpw:100",
        "slug": "gpw-100",
        "ticker": "ABC",
        "issuer_name": "ABC S.A.",
        "isin": "PLABC0000011",
        "stock_slug": "abc",
        "signal_type": "insider_tx",
        "label_key": "insider_tx:buy",
        "filter": "insider",
        "legal_basis": "Art. 19 MAR",
        "system": "ESPI",
        "report_number": "12/2026",
        "title": "Informacja o transakcji",
        "subject": "Informacja o transakcji",
        "pub_date": date(2026, 11, 12),
        "published_at_local": "2026-11-12T18:00:00",
        "known_at": datetime(2026, 11, 12, 17, 5, tzinfo=UTC),
        "source_url": "https://example.invalid/r/100",
        "horizon": 20,
        "entry": 1,
        "day0": date(2026, 11, 12),
        "stat": {
            "verdict": "holds_up",
            "mean_car": 0.032,
            "hit_rate": 0.62,
            "n": 40,
            "oos_mean_net": 0.015,
            "q_value": 0.01,
        },
        "company": company,
        "insider_person": "Jan Kowalski",
        "insider_role": "CEO",
        "insider_side": "buy",
        "insider_venue": None,
        "insider_volume": 1000.0,
        "insider_avg_price": 25.5,
        "insider_value": 25_500.0,
        "insider_currency": currency,
        "insider_trade_date": "2026-11-11",
        "insider_source": "text",
        "insider_form_url": None,
        "lead": "",
        "full_text": "",
        "amounts": [],
        "effect": None,
        "xtb_url": None,
        "history": [],
        "path": [],
        "path_n": 0,
        "tail_short": False,
        "tail": -0.08,
        "past": [
            {
                "event_date": date(2026, 10, 1),
                "ticker": "XYZ",
                "short_name": "XYZ",
                "insider_role": "CFO",
                "insider_value": 50_000.0,
                "insider_currency": past_currency,
                "car_20": 0.04,
            },
            {
                "event_date": date(2026, 9, 15),
                "ticker": "DEF",
                "short_name": "DEF",
                "insider_role": "CEO",
                "insider_value": 100_000.0,
                "insider_currency": "PLN",
                "car_20": -0.02,
            },
        ],
    }


@pytest.mark.parametrize("ccy", ["EUR", "USD"])
def test_event_foreign_currency_hides_pln_and_turnover_ratio(ccy: str) -> None:
    html = _render("event.html", "en", page="event", e=_event_payload(currency=ccy))
    assert f"25.50 {ccy}" in html
    assert f"25,500 {ccy}" in html
    assert "25.50 PLN" not in html
    assert "25,500 PLN" not in html
    assert "Size vs a usual day" not in html
    # Past events table displays non-PLN currency tag, and omits PLN suffix for PLN rows
    assert "50k EUR" in html
    assert "100k PLN" not in html
    assert ">100k<" in html


def test_event_pln_shows_pln_and_turnover_ratio() -> None:
    html = _render("event.html", "en", page="event", e=_event_payload(currency="PLN"))
    assert "25.50 PLN" in html
    assert "25,500 PLN" in html
    assert "Size vs a usual day" in html
    assert "0.1×" in html


def test_event_null_currency_defaults_to_pln() -> None:
    html = _render("event.html", "en", page="event", e=_event_payload(currency=None))
    assert "25.50 PLN" in html
    assert "Size vs a usual day" in html


def test_pick_template_links_hero_top10_and_basket() -> None:
    pick_ctx: dict[str, Any] = {
        "ready": True,
        "is_live": True,
        "held_since": date(2026, 11, 9),
        "summary": {
            "verdict": "beats_wig",
            "scored_on": date(2026, 11, 9),
            "basket_weeks": 10,
            "basket_total_net": 0.12,
            "total_net": 0.08,
            "oos_weeks": 0,
        },
        "pick": {
            "isin": "PLPKO0000016",
            "ticker": "PKO",
            "name": "PKO BP S.A.",
            "slug": "pko",
            "rank": 1,
            "universe": 80,
            "weight": 0.1,
            "source": "basket",
            "logo": None,
            "hue": 200,
            "initials": "PK",
            "row": {"expected": 0.04, "f_turnover": 13.8155},
            "bad_case": -0.08,
            "returns": {"12m": (0.15, 0.25)},
            "chart": {"en": "", "pl": ""},
            "why": [],
            "reports": [],
            "xtb_url": None,
        },
        "top": [
            {
                "isin": "PLPKO0000016",
                "ticker": "PKO",
                "name": "PKO BP S.A.",
                "slug": "pko",
                "rank": 1,
                "expected": 0.04,
                "bar": 100,
                "spark": "",
            },
            {
                "isin": "PLNOSLUG0001",
                "ticker": "NOS",
                "name": "No Slug S.A.",
                "slug": None,
                "rank": 2,
                "expected": 0.02,
                "bar": 50,
                "spark": "",
            },
        ],
        "basket": {
            "max_names": 15,
            "max_per_sector": 4,
            "keep": 45,
            "live_weeks": 0,
            "live_total": None,
            "rows": [
                {
                    "isin": "PLKGHM000017",
                    "ticker": "KGH",
                    "name": "KGHM S.A.",
                    "slug": "kgh",
                    "expected": 0.03,
                    "weight": 0.067,
                    "bar": 100,
                }
            ],
        },
        "live": [],
        "model": [],
        "backtest_chart": None,
    }
    html = _render("pick.html", "en", page="pick", ctx=_base_ctx(pick=pick_ctx))
    assert '<h1 class="spot-ticker"><a href="stock/pko.html" class="sym-link">PKO</a></h1>' in html
    assert '<a href="stock/pko.html" class="sym-link">' in html
    assert '<a href="stock/kgh.html" class="sym-link">' in html
    assert "stock/None.html" not in html
    assert "NOS" in html


def test_attach_pick_slugs_helper() -> None:
    pick_ctx: dict[str, Any] = {
        "pick": {"isin": "PL1"},
        "top": [{"isin": "PL1"}, {"isin": "PL9"}],
        "basket": {"rows": [{"isin": "PL2"}]},
    }
    publish._attach_pick_slugs(pick_ctx, {"PL1": "aaa", "PL2": "bbb"})
    assert pick_ctx["pick"]["slug"] == "aaa"
    assert pick_ctx["top"][0]["slug"] == "aaa"
    assert pick_ctx["top"][1]["slug"] is None
    assert pick_ctx["basket"]["rows"][0]["slug"] == "bbb"


def test_owners_template_links_internal_event_and_external_source() -> None:
    owners_ctx: dict[str, Any] = {
        "days": 90,
        "ups": 1,
        "downs": 1,
        "coverage": {"holders": 10, "companies": 5, "stake": 0.8, "lists": 12},
        "recent": [
            {
                "report_id": "gpw:1",
                "published": date(2026, 11, 10),
                "stock": {"isin": "PL1", "ticker": "AAA", "slug": "aaa"},
                "name": "Fund Alpha",
                "pct_before": 4.9,
                "pct_after": 5.2,
                "direction": "up",
                "threshold": 5.0,
                "source_url": "https://example.invalid/1",
            },
            {
                "report_id": "gpw:2",
                "published": date(2026, 11, 9),
                "stock": {"isin": "PL2", "ticker": "BBB", "slug": "bbb"},
                "name": "Fund Beta",
                "pct_before": 6.0,
                "pct_after": 4.8,
                "direction": "down",
                "threshold": 5.0,
                "source_url": "https://example.invalid/2",
            },
        ],
        "index": [],
    }
    publish._attach_owner_event_slugs(owners_ctx, {"gpw:1"})
    assert owners_ctx["recent"][0]["event_slug"] == "gpw-1"
    assert owners_ctx["recent"][1]["event_slug"] is None

    html = _render("owners.html", "en", page="owners", ctx=_base_ctx(owners=owners_ctx))
    assert 'href="event/gpw-1.html"' in html
    assert 'href="https://example.invalid/1"' in html
    assert 'href="event/gpw-2.html"' not in html
    assert 'href="https://example.invalid/2"' in html


def test_market_template_links_sector_table_and_phase_changes() -> None:
    fake_tool = SimpleNamespace(
        stocks=[],
        market={
            "day": date(2026, 11, 12),
            "listed": 100,
            "indices": [],
            "sectors": [
                {
                    "key": "BANKI",
                    "r1": 0.01,
                    "x5": 0.02,
                    "x20": 0.03,
                    "x60": 0.04,
                    "x250": 0.1,
                    "quadrant": "leading",
                    "week_ago": "improving",
                    "rs": 1.05,
                    "trend": 102.0,
                    "momentum": 101.0,
                    "tail": [(100.0, 100.0), (102.0, 101.0)],
                }
            ],
        },
    )

    html = _render("market.html", "en", page="market", ctx=_base_ctx(tool=fake_tool))
    assert html.count('href="screener.html#sector=BANKI&tier=tradable"') == 2
    assert 'id="theme-toggle"' in html
    assert "static/js/theme.js?v=2026-11-12" in html


def _stock_base_kwargs() -> dict[str, Any]:
    return {
        "page": "stock",
        "s": {
            "isin": "PLPKO0000016",
            "ticker": "PKO",
            "name": "PKO BP S.A.",
            "slug": "pko",
            "market": "GPW",
            "tier": "liquid",
            "listed": True,
            "last": date(2026, 11, 12),
            "xtb_url": None,
        },
        "row": {
            "close": 62.5,
            "ret": 0.012,
            "x5": 0.02,
            "x20": 0.05,
            "x60": 0.08,
            "x250": 0.18,
            "rsi": 58.0,
            "d50": 0.03,
            "d200": 0.10,
            "dhi": -0.02,
            "dlo": 0.25,
            "new_hi": False,
            "new_lo": False,
            "atr": 0.022,
            "s20": 0.09,
            "beta": 1.12,
            "beta_tbsp": -0.35,
            "z": 0.8,
            "turnover": 120_000_000.0,
            "cost": 0.004,
            "fc": 0.03,
            "fc_rank": 4,
            "insider_net": 500_000.0,
            "prof": 0.05,
            "ey": 0.11,
            "ag": 0.06,
            "acc": -0.01,
        },
        "rk": None,
        "val": {
            "market_cap": 78_000_000_000.0,
            "sector": "Banki",
            "sector_code": 111,
            "peer_group": "sector",
            "ep": 0.11,
            "ep_pct": 0.7,
            "pe": 9.1,
            "bp": 0.8,
            "bp_pct": 0.6,
            "pbv": 1.25,
            "fcf_yield": 0.08,
            "fcf_yield_pct": 0.65,
            "ebit_yield": 0.14,
            "ebit_yield_pct": 0.75,
            "dividend_yield": 0.06,
            "dividend_yield_pct": 0.8,
            "value_score_pct": 0.72,
            "dcf": None,
            "fscore": None,
            "stale": None,
            "altman": None,
            "fiscal_year_end": date(2025, 12, 31),
        },
        "cal": [],
        "own": [],
    }


@pytest.mark.parametrize("lang", i18n.LANGS)
def test_stock_template_renders_all_new_panels(lang: str) -> None:
    kw = _stock_base_kwargs()
    kw["fin"] = {
        "currency": "PLN",
        "annual": [
            {
                "year": 2025,
                "period_end": date(2025, 12, 31),
                "revenue": 25_000_000_000.0,
                "operating_profit": 10_000_000_000.0,
                "net_profit": 8_000_000_000.0,
                "operating_cash_flow": 9_000_000_000.0,
                "fcf": 7_500_000_000.0,
                "equity": 50_000_000_000.0,
                "assets": 500_000_000_000.0,
                "eps": 6.4,
                "rev_yoy": 0.12,
                "net_yoy": 0.18,
            }
        ],
        "quarterly": [
            {
                "label": "Q3 2026",
                "period_end": date(2026, 9, 30),
                "period_kind": "quarter",
                "revenue": 6_500_000_000.0,
                "operating_profit": 2_600_000_000.0,
                "net_profit": 2_100_000_000.0,
                "operating_cash_flow": 2_300_000_000.0,
                "equity": 52_000_000_000.0,
            }
        ],
        "sparks": {
            "revenue": "<svg class='spark'></svg>",
            "operating_profit": "",
            "net_profit": "",
        },
    }
    kw["peers"] = [
        {
            "isin": "PLPEKAO00016",
            "ticker": "PEO",
            "name": "Bank Pekao S.A.",
            "slug": "peo",
            "close": 155.0,
            "x20": 0.025,
            "mcap": 40_000_000_000.0,
            "pe": 8.4,
            "pbv": 1.15,
            "dy": 0.07,
            "fcfy": 0.06,
            "value": 0.81,
            "fscore": 7,
            "logo": None,
            "hue": 140,
        }
    ]
    kw["div_hist"] = [
        {
            "year": 2025,
            "dps": 3.5,
            "currency": "PLN",
            "ex_date": date(2025, 8, 5),
            "pay_date": date(2025, 8, 14),
            "stage": "resolved",
            "yield": 0.056,
            "drop_ratio": 0.82,
            "agrees": True,
        }
    ]
    kw["insiders"] = {
        "buys": 2,
        "sells": 1,
        "buy_pln": 600_000.0,
        "sell_pln": 100_000.0,
        "net_pln": 500_000.0,
        "distinct_buyers": 2,
        "distinct_sellers": 1,
        "rows": [
            {
                "date": date(2026, 11, 1),
                "person": "Anna Nowak",
                "role": "board",
                "side": "buy",
                "volume": 5000.0,
                "price": 60.0,
                "value": 300_000.0,
                "currency": "PLN",
                "venue": None,
                "slug": "gpw-777",
                "source_url": "https://example.invalid/777",
            },
            {
                "date": date(2026, 10, 15),
                "person": "John Smith",
                "role": "supervisory_board",
                "side": "sell",
                "volume": 1000.0,
                "price": 15.0,
                "value": 15_000.0,
                "currency": "EUR",
                "venue": None,
                "slug": None,
                "source_url": "https://example.invalid/778",
            },
        ],
    }

    html = _render("stock.html", lang, **kw)
    # Chart controls
    assert 'data-pane="beta_tbsp"' in html
    assert "data-compare" in html
    assert 'data-marker="insider_buy"' in html
    assert 'data-marker="cal"' in html
    assert '"betaTbsp"' in html
    assert '"compareWig"' in html
    assert '"exDiv"' in html
    # Beta to TBSP row
    assert "-0.35" in html or "-0,35" in html
    # Financial history panel
    assert "fin-panel" in html
    assert "Q3 2026" in html
    assert "<svg class='spark'></svg>" in html
    # Sector peers panel
    assert "peers-panel" in html
    assert 'href="peo.html"' in html
    assert 'href="../screener.html#sector=Banki"' in html
    # Dividend history panel
    assert "div-hist-panel" in html
    assert "2025-08-05" in html
    assert "✓" in html
    # Insider history panel
    assert "insider-panel" in html
    assert "Anna Nowak" in html
    assert 'href="../event/gpw-777.html"' in html
    assert "EUR" in html
    assert 'href="https://example.invalid/778"' in html


def test_stock_template_renders_cleanly_when_new_panels_absent() -> None:
    kw = _stock_base_kwargs()
    kw["row"].pop("beta_tbsp")
    # Omit fin, peers, div_hist, insiders completely as older callers do
    html = _render("stock.html", "en", **kw)
    assert "PKO" in html
    assert "fin-panel" not in html
    assert "peers-panel" not in html
    assert "div-hist-panel" not in html
    assert "insider-panel" not in html


def test_beta_tbsp_term_and_new_i18n_keys() -> None:
    assert "beta_tbsp" in terms.TERMS
    assert terms.HOW["beta_tbsp"] == "beta-tbsp"
    for lang in i18n.LANGS:
        assert len(terms.definition("beta_tbsp", lang)) <= 220
        assert "Undercurrent" not in terms.definition("beta_tbsp", lang)
    required_pl = (
        "Toggle theme",
        "Ex-dividend ahead",
        "All sectors",
        "Sector groups",
        "Sectors",
        "Beta to TBSP",
        "Export CSV",
        "Show all",
        "Show 100 per page",
        "Reset",
        "Pagination",
        "Page {p} of {pages}",
        "Range filters",
        "Min market cap (M PLN)",
        "Min div. yield (%)",
        "Max P/E",
        "Min F-score",
        "Min RSI",
        "Max RSI",
        "Compare",
        "None",
        "Markers",
        "Financial history",
        "Annual",
        "Quarterly",
        "Sector peers",
        "Dividend history",
        "Insider activity, last 12 months",
        "Verified",
    )
    for key in required_pl:
        assert key in i18n.PL, f"Missing PL translation for {key!r}"


def test_calendar_hooks_missing_dir(tmp_path: Path) -> None:
    upcoming, markers = publish._calendar_hooks(tmp_path, date(2026, 11, 12))
    assert upcoming == set()
    assert markers == {}
