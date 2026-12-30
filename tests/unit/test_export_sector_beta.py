"""Tests for sector metadata, peers, bond sensitivity, and calendar hooks in stock_export."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import polars as pl
import pytest

from undercurrent import stock_export
from undercurrent.transform import duckdb_path


def _weekdays(start: date, n: int) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _make_work(
    tmp_path: Path,
    stocks: list[tuple[str, str, str, float]],
    *,
    with_beta_tbsp: bool = True,
    n_days: int = 40,
) -> tuple[Path, list[date]]:
    """Build a minimal DuckDB + market_state.parquet work directory."""
    cal = _weekdays(date(2025, 1, 2), n_days)
    rows: list[dict[str, object]] = []
    for isin, ticker, market, base in stocks:
        for i, d in enumerate(cal):
            close = round(base * (1.0 + 0.002 * i), 2)
            rows.append(
                {
                    "isin": isin,
                    "trade_date": d,
                    "market": market,
                    "ticker": ticker,
                    "short_name": ticker,
                    "close": close,
                    "adj_close": close,
                    "adj_ret": 0.002 if i > 0 else None,
                    "open": close * 0.99,
                    "high": close * 1.01,
                    "low": close * 0.98,
                    "volume": 1000.0,
                    "value_pln": 100_000.0,
                }
            )
    px = pl.DataFrame(rows).sort(["isin", "trade_date"])
    sessions = pl.DataFrame({"trade_date": cal, "after_hole": [False] * len(cal)})
    wig = [1000.0 + i for i in range(len(cal))]
    idx = pl.DataFrame({"name": ["WIG"] * len(cal), "trade_date": cal, "close": wig})
    sec_idx = pl.concat(
        [
            idx.with_columns(
                pl.lit("WIG-banki").alias("name"),
                pl.lit(datetime(2026, 1, 1, tzinfo=UTC)).alias("ingested_at"),
            ),
            idx.with_columns(
                pl.lit("WIG-INFO").alias("name"),
                pl.Series("close", [2000.0 + 2 * i for i in range(len(cal))]),
                pl.lit(datetime(2026, 1, 1, tzinfo=UTC)).alias("ingested_at"),
            ),
        ]
    )
    events = pl.DataFrame(
        schema={
            "report_id": pl.String,
            "isin": pl.String,
            "event_date": pl.Date,
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
            "insider_value": pl.Float64,
            "title": pl.String,
        }
    )
    reports = pl.DataFrame(
        {
            "isin": [s[0] for s in stocks],
            "issuer_name": [f"{s[1]} S.A." for s in stocks],
            "known_at": [datetime(2025, 1, 1, tzinfo=UTC)] * len(stocks),
        }
    )
    w = tmp_path / "work"
    w.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(duckdb_path(w)))
    con.register("px", px.to_arrow())
    con.execute(
        "create table adjusted_prices as select isin, trade_date, market, ticker, short_name, "
        "close, adj_close, adj_ret, volume, value_pln from px"
    )
    con.execute(
        "create table prices_daily as select isin, trade_date, open, high, low, close from px"
    )
    for name, df in (
        ("sessions", sessions),
        ("index_returns", idx),
        ("bronze_indices_gpw", sec_idx),
        ("events", events),
        ("reports", reports),
    ):
        con.register("t", df.to_arrow())
        con.execute(f"create table {name} as select * from t")
        con.unregister("t")
    con.close()

    (w / "gold").mkdir()
    state_data: dict[str, list[object]] = {
        "isin": [s[0] for s in stocks],
        "trade_date": [cal[-1]] * len(stocks),
        "sigma": [0.02] * len(stocks),
        "sigma_20": [0.09] * len(stocks),
        "beta_wig": [1.05] * len(stocks),
        "surprise": [0.5] * len(stocks),
        "regime_stress": [0.15] * len(stocks),
        "liquidity_tier": ["tradable"] * len(stocks),
        "median_turnover": [100_000.0] * len(stocks),
        "cost": [0.01] * len(stocks),
        "signal_effect": [0.0] * len(stocks),
    }
    if with_beta_tbsp:
        state_data["beta_tbsp"] = [-0.4234 + 0.1 * i for i in range(len(stocks))]
    pl.DataFrame(state_data).write_parquet(w / "gold" / "market_state.parquet")
    return w, cal


def _indicators(entries: list[tuple[str, date, int | None, str | None, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "isin": [e[0] for e in entries],
            "trade_date": [e[1] for e in entries],
            "sector_code": [e[2] for e in entries],
            "sector": [e[3] for e in entries],
            "shares": [e[4] for e in entries],
            "market_value_pln": [None] * len(entries),
            "book_value_pln": [None] * len(entries),
            "pe": [10.0] * len(entries),
            "pbv": [1.5] * len(entries),
            "dividend_yield": [0.05] * len(entries),
            "report_date": [None] * len(entries),
        }
    )


def test_load_sector_index_map_and_missing(tmp_path: Path) -> None:
    mapping = stock_export._load_sector_index_map()
    assert mapping[111] == "WIG-BANKI"
    assert stock_export._sector_index_key(111, mapping) == "BANKI"
    assert stock_export._sector_index_key(None, mapping) is None
    assert stock_export._sector_index_key(99999, mapping) is None
    assert stock_export._load_sector_index_map(tmp_path / "does_not_exist.csv") == {}


def test_beta_tbsp_present_and_absent(tmp_path: Path) -> None:
    stocks = [("PLBANK000011", "BNK1", "GPW", 50.0)]
    w_with, cal = _make_work(tmp_path / "with", stocks, with_beta_tbsp=True)
    ind = _indicators([("PLBANK000011", cal[-1], 111, "Finanse - banki komercyjne", 1_000_000.0)])
    tool = stock_export.build(w_with, cal[-1], indicators=ind)
    s = json.loads((tool.staging / "stocks" / "PLBANK000011.json").read_text(encoding="utf-8"))
    assert s["beta_tbsp"][-1] == pytest.approx(-0.42, abs=1e-9)
    assert s["beta_tbsp"][0] is None
    assert s["last"]["beta_tbsp"] == pytest.approx(-0.423, abs=1e-9)
    assert s["sector_index"] == "WIG-BANKI"
    row = tool.screener[0]
    assert row["beta_tbsp"] == pytest.approx(-0.423, abs=1e-9)
    assert row["sector"] == "Finanse - banki komercyjne"
    assert row["sector_group"] == "Finanse"
    assert row["sector_code"] == 111
    assert row["sector_index"] == "BANKI"

    m = json.loads((tool.staging / "market.json").read_text(encoding="utf-8"))
    assert set(m["sectors"]) == {"WIG-BANKI", "WIG-INFO"}
    assert len(m["sectors"]["WIG-BANKI"]) == len(cal)
    assert m["sectors"]["WIG-INFO"][-1] == pytest.approx(2000.0 + 2 * (len(cal) - 1))

    # Backwards compatible when beta_tbsp is missing from market_state.parquet
    w_without, cal2 = _make_work(tmp_path / "without", stocks, with_beta_tbsp=False)
    tool2 = stock_export.build(w_without, cal2[-1])
    s2 = json.loads((tool2.staging / "stocks" / "PLBANK000011.json").read_text(encoding="utf-8"))
    assert len(s2["beta_tbsp"]) == len(cal2)
    assert all(x is None for x in s2["beta_tbsp"])
    assert s2["last"]["beta_tbsp"] is None
    assert s2["sector_index"] is None
    assert tool2.screener[0]["beta_tbsp"] is None
    assert tool2.screener[0]["sector_index"] is None


def test_peers_exact_sector_and_group_fallback(tmp_path: Path) -> None:
    # 4 banks (code 111) -> exact sector peers (3 others)
    # 1 real-estate dev (code 141) -> <3 exact peers, falls back to Finanse group
    # 1 IT stock (code 821) -> no other IT/Tech peers -> omitted from peers
    stocks = [
        ("PLB1", "BNK1", "GPW", 10.0),
        ("PLB2", "BNK2", "GPW", 10.0),
        ("PLB3", "BNK3", "GPW", 10.0),
        ("PLB4", "BNK4", "GPW", 10.0),
        ("PLR1", "DEV1", "GPW", 10.0),
        ("PLI1", "TECH", "GPW", 10.0),
    ]
    w, cal = _make_work(tmp_path, stocks)
    ind = _indicators(
        [
            ("PLB1", cal[-1], 111, "Finanse - banki komercyjne", 100.0),
            ("PLB2", cal[-1], 111, "Finanse - banki komercyjne", 400.0),
            ("PLB3", cal[-1], 111, "Finanse - banki komercyjne", 300.0),
            ("PLB4", cal[-1], 111, "Finanse - banki komercyjne", 200.0),
            ("PLR1", cal[-1], 141, "Finanse - sprzedaż nieruchomości", 50.0),
            ("PLI1", cal[-1], 821, "Technologie - oprogramowanie", 500.0),
        ]
    )
    tool = stock_export.build(w, cal[-1], indicators=ind)
    b1_peers = tool.peers["PLB1"]
    assert [p["ticker"] for p in b1_peers] == ["BNK2", "BNK3", "BNK4"]
    expected_keys = {
        "isin",
        "ticker",
        "name",
        "slug",
        "close",
        "x20",
        "mcap",
        "pe",
        "pbv",
        "dy",
        "fcfy",
        "value",
        "fscore",
        "logo",
        "hue",
    }
    assert set(b1_peers[0]) == expected_keys
    assert b1_peers[0]["mcap"] > b1_peers[1]["mcap"] > b1_peers[2]["mcap"]

    # DEV1 has 0 exact code-141 peers, so it falls back to Finanse group (the 4 banks)
    r1_peers = tool.peers["PLR1"]
    assert [p["ticker"] for p in r1_peers] == ["BNK2", "BNK3", "BNK4", "BNK1"]
    assert "PLI1" not in tool.peers


def test_peers_capped_at_six_with_null_mcap_last(tmp_path: Path) -> None:
    stocks = [(f"PLB{i}", f"B{i}", "GPW", 10.0) for i in range(9)]
    w, cal = _make_work(tmp_path, stocks)
    ind_rows: list[tuple[str, date, int | None, str | None, float]] = [
        (f"PLB{i}", cal[-1], 111, "Finanse - banki komercyjne", float(100 * i if i > 0 else np.nan))
        for i in range(9)
    ]
    ind = _indicators(ind_rows)
    tool = stock_export.build(w, cal[-1], indicators=ind)
    peers = tool.peers["PLB8"]
    assert len(peers) == 6
    assert all(p["isin"] != "PLB8" for p in peers)
    assert [p["ticker"] for p in peers] == ["B7", "B6", "B5", "B4", "B3", "B2"]


def test_calendar_and_dividend_hooks(tmp_path: Path) -> None:
    stocks = [("PLAAA1", "AAA", "GPW", 20.0), ("PLBBB2", "BBB", "NC", 10.0)]
    w, cal = _make_work(tmp_path, stocks)
    markers = {
        "PLAAA1": [
            {"date": cal[0] - timedelta(days=10), "kind": "ex", "label": "Too early"},
            {"date": cal[10], "kind": "results", "label": "Q1 2025"},
            {"date": cal[5], "kind": "ex", "label": "Ex-div 1.00 PLN"},
            {"date": cal[-1] + timedelta(days=5), "kind": "ex", "label": "Ex-div 2.00 PLN"},
        ]
    }
    tool = stock_export.build(
        w,
        cal[-1],
        upcoming_ex_isins={"PLAAA1"},
        calendar_markers=markers,
    )
    rows = {r["isin"]: r for r in tool.screener}
    assert "div_soon" in rows["PLAAA1"]["presets"]
    assert "div_soon" not in rows["PLBBB2"]["presets"]

    sa = json.loads((tool.staging / "stocks" / "PLAAA1.json").read_text(encoding="utf-8"))
    assert sa["cal"] == [
        [5, "ex", "Ex-div 1.00 PLN"],
        [10, "results", "Q1 2025"],
        [len(cal) - 1, "ex", "Ex-div 2.00 PLN"],
    ]
    sb = json.loads((tool.staging / "stocks" / "PLBBB2.json").read_text(encoding="utf-8"))
    assert sb["cal"] == []


def test_nc_valuation_standalone_excluded_from_gpw_pools(tmp_path: Path) -> None:
    from undercurrent import esef

    stocks = [
        ("PLGPW1", "GPW1", "GPW", 10.0),
        ("PLNC01", "NC01", "NC", 20.0),
    ]
    w, cal = _make_work(tmp_path, stocks)
    fy_end = date(cal[-1].year - 1, 12, 31)
    fy_start = date(fy_end.year, 1, 1)
    known_at = datetime(cal[-1].year, 1, 10, 10, 0, tzinfo=UTC)

    fact_rows: list[dict[str, object]] = []
    for isin, rev, op, net, cfo, capex, eq, assets, liab, ca, cl, re_, shares in [
        (
            "PLGPW1",
            100.0,
            20.0,
            15.0,
            25.0,
            -5.0,
            80.0,
            150.0,
            70.0,
            60.0,
            30.0,
            40.0,
            10.0,
        ),
        (
            "PLNC01",
            200.0,
            40.0,
            30.0,
            50.0,
            -10.0,
            160.0,
            300.0,
            140.0,
            120.0,
            60.0,
            80.0,
            10.0,
        ),
    ]:
        # Scale up to realistic magnitudes
        s = 1_000_000.0
        vals: dict[str, tuple[float, str, date | None]] = {
            "revenue": (rev * s, "PLN", fy_start),
            "operating_profit": (op * s, "PLN", fy_start),
            "net_profit": (net * s, "PLN", fy_start),
            "operating_cash_flow": (cfo * s, "PLN", fy_start),
            "capex_combined": (capex * s, "PLN", fy_start),
            "equity": (eq * s, "PLN", None),
            "assets": (assets * s, "PLN", None),
            "liabilities": (liab * s, "PLN", None),
            "current_assets": (ca * s, "PLN", None),
            "current_liabilities": (cl * s, "PLN", None),
            "retained_earnings": (re_ * s, "PLN", None),
            "shares_weighted": (shares * s, "xbrli:shares", fy_start),
        }
        for concept, (val, unit, ps) in vals.items():
            fact_rows.append(
                {
                    "fact_key": f"f-{isin}:{concept}:{ps}:{fy_end}:{unit}",
                    "filing_id": f"f-{isin}",
                    "lei": f"LEI{isin}",
                    "fiscal_period_end": fy_end,
                    "concept": concept,
                    "period_start": ps,
                    "period_end": fy_end,
                    "value": val,
                    "unit": unit,
                    "decimals": 0,
                    "known_at": known_at,
                    "isin": isin,
                    "form": None,
                }
            )
    facts_df = pl.DataFrame(fact_rows, schema=esef.AS_OF_SCHEMA).drop("form")
    con = duckdb.connect(str(duckdb_path(w)))
    con.register("f", facts_df.to_arrow())
    con.execute("create table fundamentals as select * from f")
    con.close()

    ind = _indicators([("PLGPW1", cal[-1], 111, "Finanse - banki komercyjne", 10_000_000.0)])
    tool = stock_export.build(w, cal[-1], indicators=ind)

    assert "PLNC01" in tool.valuation
    nc_val = tool.valuation["PLNC01"]
    assert nc_val["is_nc"] is True
    assert nc_val["market_cap"] is not None and nc_val["market_cap"] > 0
    assert nc_val["pe"] is not None
    assert nc_val["pbv"] is not None
    assert nc_val["fcf_yield"] is not None
    assert nc_val["ebit_yield"] is not None
    assert nc_val["fscore"] is not None
    assert nc_val["altman"] is not None
    assert nc_val["dcf"] is not None
    # NC must NOT be in GPW percentile pool or peer groups
    assert nc_val["peer_group"] is None
    assert nc_val["value_score_pct"] is None
    assert nc_val["ep_pct"] is None
    assert "PLNC01" not in tool.peers
    assert all(p["isin"] != "PLNC01" for peers in tool.peers.values() for p in peers)

    rows = {r["isin"]: r for r in tool.screener}
    assert rows["PLNC01"]["mcap"] == pytest.approx(nc_val["market_cap"], rel=1e-3)
    assert rows["PLNC01"]["pe"] is not None
    assert rows["PLNC01"]["pbv"] is not None
    assert rows["PLNC01"]["value"] is None
    assert "cheap" not in rows["PLNC01"]["presets"]
