"""Regression tests for silent-failure, data-gate, math, scraper, and delivery fixes."""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import duckdb
import httpx
import numpy as np
import openpyxl
import polars as pl
import pytest

from tests.unit.test_esef_bankier import IXBRL, LEI, LISTING
from tests.unit.test_pick import market as synthetic_pick_market
from tests.unit.test_price_gates import DBT, _build, _days, _render, _row
from undercurrent import (
    bad_prints,
    cli,
    esef,
    esef_bankier,
    forms,
    indicators,
    ingest,
    lake,
    market_state,
    parse,
    pick,
    pick_features,
    pipeline,
    probe,
    publish,
    risk,
    stock_export,
    study,
    valuation,
)
from undercurrent.fetch import PoliteClient

GATE = Path(__file__).resolve().parents[2] / "scripts" / "nightly_gate.sh"
IND_HTML = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "indicators"
    / "gpw_wskazniki_2026-11-15.html"
).read_text(encoding="utf-8")


# --------------------------------------------------------------- Priority 1: price gates & math


def test_new_price_gates_catch_missing_sessions_and_missing_nc_reference() -> None:
    d = _days(3)
    rows = [
        _row("PLA000000001", d[0], 10.0, 0.0),
        _row("PLA000000001", d[1], 10.5, 5.0),
        _row("PLN000000001", d[0], 2.0, 0.0, market="NC", reference=2.0),
        _row("PLN000000001", d[1], 2.1, 5.0, market="NC", reference=None),
    ]
    # Session d[1] missing from sessions table -> assert_prices_have_sessions catches it,
    # and NC session d[1] has no positive reference -> assert_nc_has_reference catches it.
    con = _build(rows, [(d[0], 1)])
    miss_sess = con.execute(_render(DBT / "tests" / "assert_prices_have_sessions.sql")).fetchall()
    assert len(miss_sess) == 2  # both GPW and NC on d[1]

    miss_ref = con.execute(_render(DBT / "tests" / "assert_nc_has_reference.sql")).fetchall()
    assert [r[0] for r in miss_ref] == [d[1]]

    con_ok = _build(
        [
            _row("PLA000000001", d[0], 10.0, 0.0),
            _row("PLN000000001", d[0], 2.0, 0.0, market="NC", reference=2.0),
        ],
        [(d[0], 1)],
    )
    assert (
        con_ok.execute(_render(DBT / "tests" / "assert_prices_have_sessions.sql")).fetchall() == []
    )
    assert con_ok.execute(_render(DBT / "tests" / "assert_nc_has_reference.sql")).fetchall() == []


def test_bad_prints_lists_unsettled_quarantined_ex_date_moves() -> None:
    d = _days(3)
    rows = [_row("PLA", d[0], 0.15, 0.0), _row("PLA", d[1], 4.0, 66.67)]
    sessions = [(x, i + 1) for i, x in enumerate(d)]
    con = _build(rows, sessions)
    cases = bad_prints.find_cases(con)
    assert len(cases) == 1
    assert cases[0].gate == "unexplained_jump"
    assert "quarantined on an ex-date without an override" in cases[0].summary

    settled = _build(rows, sessions, [("PLA", d[1].isoformat(), "reverse_split", 16.0, "checked")])
    assert bad_prints.find_cases(settled) == []


def test_quarantine_and_splits_guarded_in_stock_export_and_pick_features() -> None:
    dates = _days(10)
    pos = np.arange(10, dtype=np.int64)
    seg = np.zeros(10, dtype=np.int64)
    wig = np.linspace(100.0, 109.0, 10)
    c = np.array([40.0] * 5 + [20.0] * 5, dtype=np.float64)  # 2:1 split at index 5
    adj = np.full(10, 20.0, dtype=np.float64)
    quar = np.zeros(10, dtype=bool)

    assert stock_export._excess(adj, pos, wig, seg, 5, quar) is not None
    # Split-adjusted EY: pre-split EPS 4.00 per old share == 2.00 post-split -> 2/20 = 0.10
    fu = {"eps_pln": 4.0, "fiscal_year_end": dates[2]}
    assert stock_export._split_adjusted_ey(fu, dates, c, adj, quar, seg) == pytest.approx(0.10)

    # Stale GPW share count from before the 2:1 split is invalidated
    f = adj / c
    stale_g = {"trade_date": dates[2], "shares": 1_000_000, "market_value_pln": 40_000_000.0}
    cleaned = stock_export._sanitize_stale_gpw(stale_g, dates[-1], (dates, f, quar, seg))
    assert cleaned is not None and cleaned["shares"] is None and cleaned["market_value_pln"] is None

    # A normal 5% cash dividend does NOT invalidate GPW share count
    f_div = np.array([0.95] * 5 + [1.0] * 5, dtype=np.float64)
    kept = stock_export._sanitize_stale_gpw(stale_g, dates[-1], (dates, f_div, quar, seg))
    assert kept is not None and kept["shares"] == 1_000_000

    # Quarantined jump inside the window blocks both _excess and _split_adjusted_ey
    quar_bad = quar.copy()
    quar_bad[6] = True
    assert stock_export._excess(adj, pos, wig, seg, 5, quar_bad) is None
    assert stock_export._split_adjusted_ey(fu, dates, c, adj, quar_bad, seg) is None

    # pick_features._fundamental_features also masks earnings_yield across quarantined jumps
    cal = _days(300)
    known = [datetime.combine(d, time(18, 0), tzinfo=UTC) for d in cal]
    bench = pl.DataFrame({"trade_date": cal, "wig_ret": [0.001] * len(cal), "known_at": known})
    px_rows = [
        {
            "isin": "PLQUAR000001",
            "trade_date": d,
            "ticker": "QRN",
            "close": 10.0 if k < 200 else 25.0,
            "adj_close": 160.0 if k < 200 else 25.0,
            "adj_ret": None if k == 200 else 0.001,
            "value_pln": 200_000.0,
            "ca": int(k == 200),
            "quarantined": k == 200,
            "known_at": known[k],
        }
        for k, d in enumerate(cal)
    ]
    empty_ev = pl.DataFrame(
        schema={
            "isin": pl.String,
            "event_date": pl.Date,
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
            "known_at": pl.Datetime("us", "UTC"),
        }
    )
    fund = pl.DataFrame(
        {
            "isin": ["PLQUAR000001"],
            "known_at": [known[160]],
            "fiscal_year_end": [cal[150]],
            "eps_pln": [2.0],
            "profitability": [0.12],
            "asset_growth": [0.05],
            "accruals": [-0.02],
        }
    )
    panel = pick_features.build_panel(
        pick_features.cut_inputs(
            pl.DataFrame(px_rows), bench, empty_ev, known[-1], fundamentals=fund
        )
    )
    feats = pick_features.raw_features(panel, len(cal) - 1)
    ey_idx = pick_features.ALL_FEATURES.index("earnings_yield")
    assert math.isnan(feats[0, ey_idx])


def test_valuation_prefers_report_shares_when_gpw_lists_partial_tranche() -> None:
    rep = {
        "fiscal_year_end": date(2025, 12, 31),
        "cur": {"shares_weighted": 10_000_000.0, "net_profit_parent": 20_000_000.0},
        "prev": {},
    }
    # GPW lists only 5M bearer shares while 5M founder registered shares are unlisted (50% < 75%)
    gpw = {
        "shares": 5_000_000,
        "report_date": date(2025, 12, 31),
        "pe": None,
        "market_value_pln": 50_000_000.0,
        "book_value_pln": 80_000_000.0,
    }
    y = valuation.yields(10.0, gpw, rep)
    assert y["shares_source"] == "report"
    assert y["shares"] == pytest.approx(10_000_000.0)
    assert y["market_cap"] == pytest.approx(100_000_000.0)


def test_study_bridges_temporary_trading_halts_without_crossing_quarantine() -> None:
    cal = _days(120)
    known = [datetime.combine(d, time(18, 0), tzinfo=UTC) for d in cal]
    bench = pl.DataFrame({"trade_date": cal, "wig_ret": [0.0] * len(cal), "known_at": known})
    # Event on day index 80; entry is day 81 (close 100.0). Halted on day 82 (no row),
    # reopens on day 83 at 70.0 (-30% adverse crash, adj_ret is None due to gap).
    ret_rows = []
    for k, d in enumerate(cal):
        if k == 82:
            continue
        cl = 100.0 if k <= 81 else 70.0
        adj_r = 0.0 if (0 < k <= 81 or k >= 84) else None
        ret_rows.append(
            {
                "isin": "PLHALT000001",
                "trade_date": d,
                "adj_ret": adj_r,
                "adj_close": cl,
                "quarantined": False,
                "volume": 1000.0,
                "close": cl,
                "value_pln": 100_000.0,
                "known_at": known[k],
            }
        )
    ev = pl.DataFrame(
        {
            "report_id": ["gpw:halt1"],
            "signal_type": ["inside_info"],
            "subtype": ["profit_warning"],
            "insider_side": [None],
            "isin": ["PLHALT000001"],
            "known_at": [datetime.combine(cal[80], time(10, 0), tzinfo=UTC)],
            "event_date": [cal[80]],
            "market": ["GPW"],
        }
    )
    inputs = study.cut_inputs(ev, pl.DataFrame(ret_rows), bench, known[-1])
    [ear] = study.compute_event_ars(inputs)
    assert study.trade_car(ear, 5) == pytest.approx(-0.30, abs=1e-9)

    # If the reopening move was quarantined, trade_car refuses to bridge across it.
    quar_rows = [{**r, "quarantined": r["trade_date"] == cal[83]} for r in ret_rows]
    [ear_q] = study.compute_event_ars(
        study.cut_inputs(ev, pl.DataFrame(quar_rows), bench, known[-1])
    )
    assert math.isnan(study.trade_car(ear_q, 5))


def test_risk_suppresses_gaussian_backtest_when_today_uses_student_t() -> None:
    rng = np.random.default_rng(11)
    # 320 sessions: z[-500:] has 319 >= 150 (Student-t nu fitted),
    # while z[:-250] has 69 < 150 (bt_nu is None -> distribution family mismatch).
    n = 320
    sigma = np.full(n, 0.02)
    ret = sigma * rng.standard_t(5, size=n) / math.sqrt(5 / 3)
    ret[0] = np.nan
    c = 100.0 * np.cumprod(1 + np.nan_to_num(ret))
    c[10] = np.nan
    seg = np.zeros(n, dtype=np.int64)
    prof = risk.profile(ret, sigma, c, seg)
    assert prof is not None
    assert prof["nu"] is not None
    assert prof["backtest"]["nu"] is None
    assert prof["backtest"]["p95"] is None and prof["backtest"]["p99"] is None
    assert prof["drawdown"] is not None and math.isfinite(prof["drawdown"])
    assert prof["max_drawdown_year"] is not None and math.isfinite(prof["max_drawdown_year"])


def test_market_state_range_variance_ignores_out_of_bounds_open() -> None:
    d = date(2026, 11, 6)
    ts = datetime(2026, 11, 6, 18, 0, tzinfo=UTC)
    prices = pl.DataFrame(
        {
            "isin": ["PLBADOHLC001"],
            "trade_date": [d],
            "market": ["GPW"],
            "close": [10.0],
            "adj_ret": [0.01],
            "value_pln": [50_000.0],
            "volume": [5_000.0],
            "open": [150.0],  # garbled open > high
            "high": [10.5],
            "low": [9.8],
            "ca": [0],
            "known_at": [ts],
        }
    )
    indices = pl.DataFrame({"name": ["WIG"], "trade_date": [d], "ret": [0.0], "known_at": [ts]})
    sessions = pl.DataFrame({"trade_date": [d], "known_at": [ts]})
    grid = market_state.build_grid(market_state.cut_inputs(prices, indices, sessions, ts))
    assert math.isnan(float(grid.rv[0, 0]))


def test_pick_require_state_for_live_blocks_fallback_ledger_pollution(tmp_path: Path) -> None:
    prices, bench, _, cal = synthetic_pick_market(
        n_stocks=25, n_sessions=620, drift=0.0015, seed=71
    )
    mondays = [
        d for k, d in enumerate(cal) if k and d.isocalendar()[:2] != cal[k - 1].isocalendar()[:2]
    ]
    monday = mondays[-2]
    work = tmp_path / "work"
    (work / "gold").mkdir(parents=True)
    data = tmp_path / "data"
    db = work / "undercurrent.duckdb"
    con = duckdb.connect(str(db))
    try:
        px_df = prices.with_columns(
            pl.col("close").alias("adj_close"),
            pl.lit("GPW").alias("market"),
            pl.lit(None, dtype=pl.String).alias("factor_source"),
            pl.lit(False).alias("quarantined"),
        )
        con.register("px_df", px_df)
        con.execute("create table adjusted_prices as select * from px_df")
        con.register("b_df", bench)
        con.execute("create table benchmark_returns as select trade_date, wig_ret from b_df")
        con.execute("create table benchmark as select trade_date, known_at from b_df")
        con.execute(
            "create table events (isin varchar, event_date date, signal_type varchar, "
            "subtype varchar, insider_side varchar, insider_value double, known_at timestamptz)"
        )
    finally:
        con.close()

    # No market_state.parquet exists; require_state_for_live=True must NOT write live ledgers.
    pick.run_pick(db, work, data, monday, require_state_for_live=True)
    assert lake.read_state(data, pick.LEDGER_STATE) is None
    assert lake.read_state(data, pick.BASKET_STATE) is None


def test_price_gaps_detects_missing_indices_gpw_partition(tmp_path: Path) -> None:
    d1, d2 = date(2026, 11, 5), date(2026, 11, 6)
    df1 = pl.DataFrame({"trade_date": [d1]})
    df2 = pl.DataFrame({"trade_date": [d2]})
    lake.append_partition(tmp_path, "bronze", "prices_gpw", d1, df1)
    lake.append_partition(tmp_path, "bronze", "prices_gpw", d2, df2)
    lake.append_partition(tmp_path, "bronze", "indices_gpw", d1, df1)
    # d2 has prices_gpw but is missing indices_gpw
    assert pipeline.price_gaps(tmp_path, d1, d2) == [d2]


# --------------------------------------------------------- Priority 2: insider currency & ESEF


def test_insider_foreign_currency_preserved_and_excluded_from_pln_net() -> None:
    f = forms.Form(
        lang="en",
        person="Jan Kowalski",
        position="Prezes Zarządu",
        amendment=False,
        issuer="Test S.A.",
        lei=LEI,
        transactions=[
            forms.Transaction(
                instrument="Shares",
                isin="PLTEST000001",
                side="buy",
                volume=1_000.0,
                price=5.0,
                currency="EUR",
                trade_date=date(2026, 11, 5),
                venue="GPW",
            )
        ],
    )
    s = forms.summarise([f], "PLTEST000001")
    assert s["form_currency"] == "EUR"
    assert s["form_value"] == pytest.approx(5_000.0)

    row: dict[str, object] = {"signal_type": "insider_tx"}
    form_row = {
        "pdf_index": 0,
        "txn_index": 0,
        "lang": "en",
        "person": "Jan Kowalski",
        "position": "Prezes Zarządu",
        "amendment": False,
        "form_issuer": "Test S.A.",
        "lei": LEI,
        "instrument": "Shares",
        "isin": "PLTEST000001",
        "nature": "acquisition",
        "side": "buy",
        "volume": 1_000.0,
        "price": 5.0,
        "currency": "EUR",
        "trade_date": date(2026, 11, 5),
        "venue": "GPW",
        "venue_text": "XWAR",
        "portal": "bankier",
        "page_url": "https://www.bankier.pl/wiadomosc/x.html",
    }
    parse.apply_forms(row, [form_row], "PLTEST000001")
    assert row["insider_currency"] == "EUR"
    assert "EUR" in publish._fact_line(row, "pl") and "zł" not in publish._fact_line(row, "pl")
    assert "EUR" in publish._fact_line(row, "en") and "PLN" not in publish._fact_line(row, "en")

    # EUR insider_value must NOT be added into PLN insider_value prefix sums in pick_features
    d = date(2026, 11, 5)
    ts = datetime(2026, 11, 5, 18, 0, tzinfo=UTC)
    px = pl.DataFrame(
        {
            "isin": ["PLTEST000001"],
            "trade_date": [d],
            "ticker": ["TST"],
            "close": [10.0],
            "adj_ret": [0.01],
            "value_pln": [100_000.0],
            "ca": [0],
            "known_at": [ts],
        }
    )
    bench = pl.DataFrame({"trade_date": [d], "wig_ret": [0.0], "known_at": [ts]})
    ev = pl.DataFrame(
        {
            "isin": ["PLTEST000001", "PLTEST000001"],
            "event_date": [d, d],
            "signal_type": ["insider_tx", "insider_tx"],
            "subtype": [None, None],
            "insider_side": ["buy", "buy"],
            "insider_value": [5_000.0, 20_000.0],
            "insider_currency": ["EUR", "PLN"],
            "known_at": [ts, ts],
        }
    )
    panel = pick_features.build_panel(pick_features.cut_inputs(px, bench, ev, ts))
    assert float(panel.insider_value[0, -1]) == pytest.approx(20_000.0)


def test_esef_flags_nonstandard_fiscal_period_and_bankier_numbers() -> None:
    assert esef_bankier._number("-1 234,5", "ixt5:num-comma-decimal") == pytest.approx(-1234.5)
    assert esef_bankier._number("(1,234.5)", "ixt:num-dot-decimal") == pytest.approx(-1234.5)
    assert esef_bankier._number("12 zł 34 gr", "ixt4:num-unit-decimal") == pytest.approx(12.34)
    assert esef_bankier._number("-0 zł 05 gr", "ixt5:num-unit-decimal") == pytest.approx(-0.05)

    # 9-month transition fiscal year (Apr-Dec 2025): flagged as nonstandard_period
    ts = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)
    facts = pl.DataFrame(
        [
            {
                "fact_key": "f1",
                "filing_id": "1",
                "lei": LEI,
                "fiscal_period_end": date(2025, 12, 31),
                "concept": "assets",
                "period_start": None,
                "period_end": date(2025, 12, 31),
                "value": 10_000_000.0,
                "unit": "PLN",
                "decimals": 0,
                "known_at": ts,
                "isin": "PLTRANS00001",
                "form": None,
            },
            {
                "fact_key": "f2",
                "filing_id": "1",
                "lei": LEI,
                "fiscal_period_end": date(2025, 12, 31),
                "concept": "revenue",
                "period_start": date(2025, 4, 1),
                "period_end": date(2025, 12, 31),
                "value": 8_000_000.0,
                "unit": "PLN",
                "decimals": 0,
                "known_at": ts,
                "isin": "PLTRANS00001",
                "form": None,
            },
        ],
        schema=esef.AS_OF_SCHEMA,
    )
    [st] = esef.statements(facts)
    assert st["nonstandard_period"] is True


def test_esef_bankier_retries_transient_download_errors(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("abc-2025-12-31-1-pl/reports/abc-2025-12-31-1-pl.xhtml", IXBRL)
    pkg = buf.getvalue()
    page = (
        '<p>Raport roczny SRR 2025</p><a href="https://bonnier.pl/static/att/emitent/2026-03/'
        '20260323_190000_1_abc-2025-12-31-1-pl.zip">zip</a>'
    )
    fail_bonnier = {"on": True}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/komunikaty" in url:
            return httpx.Response(200, text=LISTING)
        if "bankier.pl/wiadomosc/" in url:
            return httpx.Response(200, text=page)
        if "bonnier.pl" in url:
            if fail_bonnier["on"]:
                raise httpx.ReadTimeout("timeout", request=req)
            return httpx.Response(200, content=pkg)
        if "gleif" in url:
            return httpx.Response(
                200, text=json.dumps({"data": [{"attributes": {"isin": "PLABC0000001"}}]})
            )
        return httpx.Response(404)

    co = [esef_bankier.Company("PLABC0000001", "ABC")]
    now = datetime(2026, 11, 17, tzinfo=UTC)
    with PoliteClient(
        tmp_path / "cache",
        min_interval_s=0,
        max_jitter_s=0,
        retry_pauses_s=(),
        transport=httpx.MockTransport(handler),
    ) as client:
        first = esef_bankier.ingest(client, tmp_path, co, now=now)
        assert first["ok"] == 0 and first["download_errors"] == 1
        assert lake.read_state(tmp_path, esef_bankier.COMPANY_STATE) is None

        fail_bonnier["on"] = False
        second = esef_bankier.ingest(client, tmp_path, co, now=now + timedelta(hours=1))
        assert second["ok"] == 1 and second["facts"] == 7
        assert lake.read_state(tmp_path, esef_bankier.COMPANY_STATE) is not None


def test_forms_catch_up_leaves_month_open_when_parkiet_fails(tmp_path: Path) -> None:
    old_day = date(2026, 5, 15)
    pub_ts = datetime(2026, 5, 15, 12, 0, tzinfo=UTC)
    rep = pl.DataFrame(
        [
            {
                "report_id": "gpw:900001",
                "site": "gpw",
                "geru_id": 900001,
                "system": "ESPI",
                "kind": "Bieżący",
                "report_number": "1/2026",
                "issuer_name": "TEST S.A.",
                "isin": "PLTEST000001",
                "title": "Powiadomienie o transakcjach art. 19 MAR",
                "published_at_local": "2026-05-15T14:00:00",
                "published_at": pub_ts,
                "known_at": pub_ts,
                "template": "espi_legacy",
                "subject": "Art. 19 MAR",
                "legal_basis": "Art. 19 ust. 3 Rozporządzenia MAR",
                "body_text": "Powiadomienie",
                "attachments_json": "[]",
                "extract_notes": None,
                "source_url": "https://www.gpw.pl/komunikat?geru_id=900001",
                "content_sha256": "abc",
                "ingested_at": pub_ts,
            }
        ],
        schema=ingest.REPORT_SCHEMA,
    )
    lake.append_partition(tmp_path, "bronze", "reports", old_day, rep, key="report_id")

    def handler(req: httpx.Request) -> httpx.Response:
        if "parkiet.com" in str(req.url):
            raise httpx.ConnectError("parkiet down", request=req)
        return httpx.Response(200, text="<html></html>")

    now = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    with PoliteClient(
        tmp_path / "cache",
        min_interval_s=0,
        max_jitter_s=0,
        retry_pauses_s=(),
        transport=httpx.MockTransport(handler),
    ) as client:
        done = forms.catch_up(client, tmp_path, budget_s=60.0, clock=lambda: now)
    assert done == []
    assert lake.read_state(tmp_path, forms.MONTHS_STATE) is None


# ------------------------------------------------------------ Priority 3: scraper schema locks


def test_indicators_rejects_shifted_headers_or_missing_table(tmp_path: Path) -> None:
    d = date(2026, 11, 13)
    now = datetime(2026, 11, 13, 19, 0, tzinfo=UTC)
    shifted = IND_HTML.replace("Liczba wyemitowanych akcji", "Nowa nieznana kolumna")
    with pytest.raises(ValueError, match="layout"):
        indicators.parse(shifted, d, now)

    no_foreign = IND_HTML.split(
        '<table class="footable table" data-sorting="true" id="footable_Z">'
    )[0]

    class Client:
        def get(self, url: str, **kw: object) -> object:
            class Res:
                @staticmethod
                def text() -> str:
                    return no_foreign

            return Res()

    with pytest.raises(ValueError, match="layout"):
        indicators.ingest(Client(), tmp_path, d, now=now)  # type: ignore[arg-type]


def test_nc_daily_rejects_missing_required_column() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "akcje"
    ws.append(["Akcje / Shares"])
    ws.append(
        [
            "ISIN",
            "Ticker",
            "Security",
            "Currency",
            "Closing",
            "Change",
            "Opening",
            "Low",
            "High",
            "Number of trades",
            "Volume",
            "Trading value",
        ]
    )
    ws.append(
        ["PLONESL00011", "ONE", "1SOLUTION", "PLN", 1.25, 0.0, 1.25, 1.25, 1.25, 5, 100, 125.0]
    )
    buf = io.BytesIO()
    wb.save(buf)
    # Missing "Reference" column -> must fail loudly rather than silently emitting without reference
    with pytest.raises(ValueError, match="reference"):
        ingest.parse_nc_daily(buf.getvalue(), date(2026, 11, 6), xlsx=True)


def test_listing_pagination_drift_and_unknown_report_template_guard(tmp_path: Path) -> None:
    d = date(2026, 11, 6)

    def item(gid: int, day_str: str) -> str:
        return (
            f'<li><span class="date">{day_str} 12:00:00 | Bieżący | ESPI | 1/2026</span>'
            f'<strong class="name"><a href="komunikat?geru_id={gid}">'
            "TEST (PLTEST000001)</a></strong>"
            "<p>Tytuł</p></li>"
        )

    # Page 1 has 100 <li> items (99 on 06-11-2026 + 1 on 05-11-2026); page 2 has 1 on 06-11-2026.
    page1 = "".join(item(1000 + i, "06-11-2026") for i in range(99)) + item(1999, "05-11-2026")
    page2 = item(2001, "06-11-2026")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ajaxindex.php":
            if "newconnect" in req.url.host:
                return httpx.Response(200, text="")
            body = req.content.decode()
            if "offset=0&" in body:
                return httpx.Response(200, text=page1)
            if "offset=100&" in body:
                return httpx.Response(200, text=page2)
            return httpx.Response(200, text="")
        # Detail page returns unrecognised HTML layout
        return httpx.Response(
            200,
            text="<html><body><main>Redesigned report page</main></body></html>",
            headers={"content-type": "text/html"},
        )

    with PoliteClient(
        tmp_path / "cache",
        min_interval_s=0,
        max_jitter_s=0,
        transport=httpx.MockTransport(handler),
    ) as client:
        rows = ingest.fetch_listing(client, "gpw", d)
        assert len(rows) == 100  # 99 from offset 0 + 1 from offset 100

        st = ingest.ingest_reports(client, tmp_path / "lake", d)
        assert st.listed == 100 and st.failed == 100 and st.written == 0
        assert lake.read_partition(tmp_path / "lake", "bronze", "reports", d) is None
        failed = lake.read_state(tmp_path / "lake", ingest.failed_state_name(d))
        assert failed is not None and failed.height == 100

    # Listing HTML drift checks
    with pytest.raises(ValueError, match="listing markup changed"):
        ingest.parse_listing("<li><div>changed markup</div></li>", "gpw")
    with pytest.raises(ValueError, match="contained no <li>"):
        ingest.parse_listing("<div>" + ("x" * 600) + "</div>", "gpw")


# -------------------------------------------------------- Priority 4 & 5: writes, alerts & gate


def test_write_frame_cleans_up_temp_file_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "sub" / "part-0.parquet"
    df = pl.DataFrame({"a": [1, 2, 3]})

    def boom(self: pl.DataFrame, file: Path, **kw: object) -> None:
        Path(file).write_bytes(b"corrupt-half-parquet")
        raise OSError("disk full")

    monkeypatch.setattr(pl.DataFrame, "write_parquet", boom)
    with pytest.raises(OSError, match="disk full"):
        lake.write_frame(df, target)
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_send_telegram_checks_json_ok_retries_and_truncates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TOKEN")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert publish.has_telegram_env() is True
    assert publish.send_telegram("hello") is False  # partial config rejected

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "99")
    calls = {"n": 0, "lengths": []}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        form_text = httpx.QueryParams(req.content.decode()).get("text", "")
        calls["lengths"].append(len(form_text))
        if calls["n"] == 1:
            return httpx.Response(502, text="bad gateway")
        if calls["n"] == 2:
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(200, json={"ok": False, "description": "chat not found"})

    transport = httpx.MockTransport(handler)
    huge = "\n".join(
        [
            "<b>GPW digest</b>",
            *[f"<b>STK{i}</b> · line {i} " + ("x" * 90) for i in range(80)],
            "<i>Run ok</i>",
            "Not investment advice.",
        ]
    )
    assert (
        publish.send_telegram(
            huge, transport=transport, retry_pauses_s=(0.0,), sleep=lambda _: None
        )
        is True
    )
    assert calls["n"] == 2
    assert all(ln <= publish.TELEGRAM_MAX_CHARS for ln in calls["lengths"])

    # HTTP 200 with {"ok": false} must return False
    assert publish.send_telegram("hi", transport=transport) is False


def test_is_stale_flags_degraded_run_and_cli_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 11, 9, 19, 30, tzinfo=UTC)  # Monday 20:30 Warsaw
    deg = {
        "run_date": date(2026, 11, 9),
        "started_at": now,
        "finished_at": now,
        "status": "degraded",
        "reports_listed": 50,
        "reports_new": 50,
        "reports_failed": 2,
        "prices_gpw_rows": 400,
        "prices_nc_rows": 0,
        "nc_pending": True,
        "notes": "2 report page(s) failed",
        "failure": None,
    }
    lake.write_state(tmp_path, "runs", pl.DataFrame([deg], schema=pipeline.RUNS_SCHEMA))
    reason = publish.is_stale(tmp_path, now)
    assert reason is not None and "degraded" in reason and "2 report page(s) failed" in reason

    # Unconfigured / failing alert returns exit code 1 from CLI
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert cli.main(["--data-dir", str(tmp_path), "alert", "broken"]) == 1

    # Required probe failure detection
    results = [
        probe.ProbeResult("espi_list_gpw", "u", True, 200, "text/html", 100, False, ""),
        probe.ProbeResult("gpw_shares_xls", "u", True, 200, "text/html", 100, True, "captcha"),
        probe.ProbeResult("pap_espiebi", "u", False, None, "", 0, True, "optional"),
    ]
    assert probe.failed_required(results) == ["gpw_shares_xls"]


def test_nightly_gate_aborts_on_github_api_500_instead_of_launching_duplicate(
    tmp_path: Path,
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    try:
        subprocess.run([bash, "-c", "true"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("bash not runnable")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    gh_script = fake_bin / "gh"

    def run_with_http(status_line: str, exit_code: int) -> subprocess.CompletedProcess[str]:
        gh_script.write_text(
            "#!/usr/bin/env bash\n"
            f"printf '%s\\r\\n\\r\\n{{}}\\n' {status_line!r}\n"
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        gh_script.chmod(gh_script.stat().st_mode | stat.S_IEXEC)
        env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "NOW": "2026-11-12 18:47",
            "GITHUB_REPOSITORY": "owner/repo",
            "PYTHON": sys.executable,
        }
        env.pop("DIGEST_EXISTS", None)
        return subprocess.run(
            [bash, str(GATE), "schedule", "today"],
            env=env,
            capture_output=True,
            text=True,
        )

    res_200 = run_with_http("HTTP/2.0 200 OK", 0)
    assert res_200.returncode == 0 and "go=false" in res_200.stdout

    res_404 = run_with_http("HTTP/2.0 404 Not Found", 1)
    assert res_404.returncode == 0 and "go=true" in res_404.stdout

    res_502 = run_with_http("HTTP/2.0 502 Bad Gateway", 1)
    assert res_502.returncode != 0 and "go=true" not in res_502.stdout
