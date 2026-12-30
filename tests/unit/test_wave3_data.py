"""Unit tests for wave 3 backend data features."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pytest

from undercurrent import (
    corp_calendar as cc,
)
from undercurrent import (
    esef,
    financials,
    gpw_importer,
    insider_history,
    lake,
    news_common,
    news_timeline,
    transform,
)
from undercurrent import (
    ownership as ow,
)

# --------------------------------------------------------------------------- helpers


def _annual_facts(
    *,
    isin: str,
    filing_id: str,
    fy_start: date,
    fy_end: date,
    known_at: datetime,
    values: dict[str, float],
    currency: str = "PLN",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for concept, val in values.items():
        ps: date | None = None if concept in esef.BALANCES else fy_start
        rows.append(
            {
                "fact_key": f"{filing_id}:{concept}:{ps}:{fy_end}:{currency}",
                "filing_id": filing_id,
                "lei": f"LEI{isin}",
                "fiscal_period_end": fy_end,
                "concept": concept,
                "period_start": ps,
                "period_end": fy_end,
                "value": float(val),
                "unit": currency,
                "decimals": 0,
                "known_at": known_at,
                "isin": isin,
                "form": None,
            }
        )
    return rows


def _interim_facts(
    *,
    isin: str,
    geru_id: int,
    form: str,
    period_kind: str,
    period_start: date,
    period_end: date,
    known_at: datetime,
    values: dict[str, float],
    currency: str = "PLN",
) -> list[dict[str, Any]]:
    fid = f"{gpw_importer.NATIVE_PREFIX}{geru_id}"
    rows: list[dict[str, Any]] = []
    for concept, val in values.items():
        ps: date | None = None if concept in gpw_importer.BALANCES else period_start
        rows.append(
            {
                "fact_key": f"{fid}:v1:{concept}:{ps}:{period_end}:{currency}",
                "filing_id": fid,
                "lei": None,
                "fiscal_period_end": period_end,
                "concept": concept,
                "period_start": ps,
                "period_end": period_end,
                "value": float(val),
                "unit": currency,
                "decimals": None,
                "known_at": known_at,
                "isin": isin,
                "geru_id": geru_id,
                "form": form,
                "period_kind": period_kind,
                "parser_version": 1,
            }
        )
    return rows


def _write_fundamentals_db(work_dir: Path, rows: list[dict[str, Any]]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(rows, schema=esef.AS_OF_SCHEMA).drop("form")
    con = duckdb.connect(str(transform.duckdb_path(work_dir)))
    try:
        con.register("df_in", df)
        con.sql("create table fundamentals as select * from df_in")
    finally:
        con.close()


# --------------------------------------------------------------------------- 1. financials


def test_financials_nonstandard_period_flag_and_ttm_skipped(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    work_dir = tmp_path / "work"
    isin = "PLNONSTD0001"
    # 18-month extended fiscal year (non-standard duration -> flag True)
    ann_rows = _annual_facts(
        isin=isin,
        filing_id="f-18m",
        fy_start=date(2024, 7, 1),
        fy_end=date(2025, 12, 31),
        known_at=datetime(2026, 4, 1, tzinfo=UTC),
        values={"revenue": 150.0, "assets": 300.0, "equity": 100.0},
    )
    # Normal 12-month fiscal year 2023 (flag False)
    ann_rows += _annual_facts(
        isin=isin,
        filing_id="f-12m",
        fy_start=date(2022, 7, 1),
        fy_end=date(2023, 6, 30),
        known_at=datetime(2023, 10, 1, tzinfo=UTC),
        values={"revenue": 90.0, "assets": 200.0, "equity": 80.0},
    )
    _write_fundamentals_db(work_dir, ann_rows)

    # Cumulative YTD Q3 2026 + Q3 2025: should NOT be used with nonstandard FY 2025!
    int_rows = _interim_facts(
        isin=isin,
        geru_id=1,
        form="QSr",
        period_kind="quarter",
        period_start=date(2025, 1, 1),
        period_end=date(2025, 9, 30),
        known_at=datetime(2025, 11, 15, tzinfo=UTC),
        values={"revenue": 70.0, "equity": 95.0},
    ) + _interim_facts(
        isin=isin,
        geru_id=2,
        form="QSr",
        period_kind="quarter",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 9, 30),
        known_at=datetime(2026, 11, 15, tzinfo=UTC),
        values={"revenue": 85.0, "equity": 110.0},
    )
    lake.append_partition(
        data_dir,
        "bronze",
        gpw_importer.TABLE,
        date(2026, 11, 15),
        pl.DataFrame(int_rows, schema=gpw_importer.FACT_SCHEMA),
        key="fact_key",
    )

    res = financials.by_isin(data_dir, work_dir, date(2026, 11, 20))
    ann = res[isin]["annual"]
    assert ann[0]["year"] == 2025
    assert ann[0]["nonstandard_period"] is True
    assert ann[1]["year"] == 2023
    assert ann[1]["nonstandard_period"] is False
    assert res[isin]["ttm"] is None


def test_financials_ttm_ytd_diff_and_equity_point_in_time(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    work_dir = tmp_path / "work"
    isin = "PLTTMYTD0001"

    ann_rows = _annual_facts(
        isin=isin,
        filing_id="fy2025",
        fy_start=date(2025, 1, 1),
        fy_end=date(2025, 12, 31),
        known_at=datetime(2026, 3, 20, tzinfo=UTC),
        values={
            "revenue": 1000.0,
            "operating_profit": 200.0,
            "net_profit_parent": 150.0,
            "operating_cash_flow": 180.0,
            "equity_parent": 500.0,
            "assets": 900.0,
        },
    )
    _write_fundamentals_db(work_dir, ann_rows)

    int_rows = _interim_facts(
        isin=isin,
        geru_id=10,
        form="QSr",
        period_kind="quarter",
        period_start=date(2025, 1, 1),
        period_end=date(2025, 9, 30),
        known_at=datetime(2025, 11, 10, tzinfo=UTC),
        values={
            "revenue": 700.0,
            "operating_profit": 130.0,
            "net_profit_parent": 100.0,
            "operating_cash_flow": 120.0,
            "equity_parent": 480.0,
        },
    ) + _interim_facts(
        isin=isin,
        geru_id=11,
        form="QSr",
        period_kind="quarter",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 9, 30),
        known_at=datetime(2026, 11, 10, tzinfo=UTC),
        values={
            "revenue": 820.0,
            "operating_profit": 160.0,
            "net_profit_parent": 125.0,
            "operating_cash_flow": 145.0,
            "equity_parent": 560.0,
        },
    )
    lake.append_partition(
        data_dir,
        "bronze",
        gpw_importer.TABLE,
        date(2026, 11, 10),
        pl.DataFrame(int_rows, schema=gpw_importer.FACT_SCHEMA),
        key="fact_key",
    )

    res = financials.by_isin(data_dir, work_dir, date(2026, 11, 20))
    ttm = res[isin]["ttm"]
    assert ttm is not None
    assert ttm["method"] == "ytd_diff"
    assert ttm["label"] == "TTM (Q3 2026)"
    assert ttm["as_of"] == date(2026, 9, 30)
    assert ttm["revenue"] == pytest.approx(1000.0 + 820.0 - 700.0)
    assert ttm["operating_profit"] == pytest.approx(200.0 + 160.0 - 130.0)
    assert ttm["net_profit"] == pytest.approx(150.0 + 125.0 - 100.0)
    assert ttm["operating_cash_flow"] == pytest.approx(180.0 + 145.0 - 120.0)
    # Equity is point-in-time from Q3 2026, NEVER 500 + 560 - 480
    assert ttm["equity"] == pytest.approx(560.0)


def test_financials_ttm_4q_sum_and_missing_prior_returns_none(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    work_dir = tmp_path / "work"
    isin_4q = "PLTTM4Q00001"
    isin_bad = "PLTTMBAD0001"

    rows: list[dict[str, Any]] = []
    quarters = [
        (1, date(2025, 10, 1), date(2025, 12, 31), 100.0, 400.0),
        (2, date(2026, 1, 1), date(2026, 3, 31), 110.0, 420.0),
        (3, date(2026, 4, 1), date(2026, 6, 30), 120.0, 440.0),
        (4, date(2026, 7, 1), date(2026, 9, 30), 130.0, 460.0),
    ]
    for gid, ps, pe, rev, eq in quarters:
        rows += _interim_facts(
            isin=isin_4q,
            geru_id=gid,
            form="QSr",
            period_kind="quarter",
            period_start=ps,
            period_end=pe,
            known_at=datetime(pe.year, pe.month, pe.day, tzinfo=UTC) + timedelta(days=20),
            values={
                "revenue": rev,
                "operating_profit": rev * 0.2,
                "net_profit": rev * 0.1,
                "operating_cash_flow": rev * 0.15,
                "equity": eq,
            },
        )
    # isin_bad: gap in Q2 2026 and cumulative Q3 without annual/prior -> ttm must be None
    for gid, ps, pe, rev in [
        (10, date(2025, 10, 1), date(2025, 12, 31), 50.0),
        (11, date(2026, 1, 1), date(2026, 3, 31), 60.0),
        (12, date(2026, 1, 1), date(2026, 9, 30), 190.0),
    ]:
        rows += _interim_facts(
            isin=isin_bad,
            geru_id=gid,
            form="QSr",
            period_kind="quarter",
            period_start=ps,
            period_end=pe,
            known_at=datetime(pe.year, pe.month, pe.day, tzinfo=UTC) + timedelta(days=20),
            values={"revenue": rev, "equity": 200.0},
        )

    lake.append_partition(
        data_dir,
        "bronze",
        gpw_importer.TABLE,
        date(2026, 10, 20),
        pl.DataFrame(rows, schema=gpw_importer.FACT_SCHEMA),
        key="fact_key",
    )

    res = financials.by_isin(data_dir, work_dir, date(2026, 11, 20))
    ttm = res[isin_4q]["ttm"]
    assert ttm is not None
    assert ttm["method"] == "4q_sum"
    assert ttm["label"] == "TTM (Q3 2026)"
    assert ttm["as_of"] == date(2026, 9, 30)
    assert ttm["revenue"] == pytest.approx(460.0)
    assert ttm["operating_profit"] == pytest.approx(92.0)
    assert ttm["net_profit"] == pytest.approx(46.0)
    assert ttm["operating_cash_flow"] == pytest.approx(69.0)
    assert ttm["equity"] == pytest.approx(460.0)

    assert res[isin_bad]["ttm"] is None


# --------------------------------------------------------------------------- 2. corp_calendar hub


def _write_cal_gold(
    work_dir: Path,
    divs: list[dict[str, Any]],
    checked: pl.DataFrame | None = None,
) -> None:
    gold = work_dir / "gold"
    gold.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(divs, schema=cc.DIVIDEND_SCHEMA).write_parquet(gold / cc.GOLD["dividends"])
    pl.DataFrame([], schema=cc.MEETING_SCHEMA).write_parquet(gold / cc.GOLD["meetings"])
    pl.DataFrame([], schema=cc.REPORT_DATE_SCHEMA).with_columns(
        pl.lit(False).alias("done")
    ).write_parquet(gold / cc.GOLD["report_dates"])
    if checked is not None:
        checked.write_parquet(gold / cc.GOLD["checked"])
    (gold / cc.STATS_FILE).write_text(json.dumps({"checked": 0}), encoding="utf-8")


def test_corp_calendar_hub_streaks_drops_sorting_and_filters(tmp_path: Path) -> None:
    day = date(2026, 6, 15)
    stocks = {
        "PLU1": {"isin": "PLU1", "ticker": "UPP", "slug": "upp", "name": "Up Co"},
        "PLU2": {"isin": "PLU2", "ticker": "UP2", "slug": "up2", "name": "Up Two"},
        "PLP1": {"isin": "PLP1", "ticker": "PST", "slug": "pst", "name": "Past Co"},
        "PLNE": {"isin": "PLNE", "ticker": "EUR", "slug": "eur", "name": "Euro Co"},
        "PLNO": {"isin": "PLNO", "ticker": "NON", "slug": "non", "name": "None Co"},
    }
    closes = {"PLU1": 100.0, "PLU2": 50.0, "PLP1": 40.0, "PLNE": 10.0, "PLNO": 10.0}

    divs: list[dict[str, Any]] = [
        # PLU1: upcoming ex 2026-07-10 (FY 2025) + past FY 2024, 2023 + gap + 2021
        # -> streak 3, years_paid 4
        {
            "report_id": "u1-25",
            "isin": "PLU1",
            "published": date(2026, 5, 1),
            "stage": "resolved",
            "dps": 5.0,
            "currency": "PLN",
            "record_date": date(2026, 7, 13),
            "ex_date": date(2026, 7, 10),
            "pay_date": date(2026, 7, 25),
            "fiscal_year": 2025,
            "notes": None,
        },
        {
            "report_id": "u1-24",
            "isin": "PLU1",
            "published": date(2025, 5, 1),
            "stage": "resolved",
            "dps": 4.0,
            "currency": "PLN",
            "record_date": date(2025, 6, 4),
            "ex_date": date(2025, 6, 3),
            "pay_date": date(2025, 6, 18),
            "fiscal_year": 2024,
            "notes": None,
        },
        {
            "report_id": "u1-23",
            "isin": "PLU1",
            "published": date(2024, 5, 1),
            "stage": "resolved",
            "dps": 3.0,
            "currency": "PLN",
            "record_date": date(2024, 6, 5),
            "ex_date": date(2024, 6, 4),
            "pay_date": date(2024, 6, 19),
            "fiscal_year": 2023,
            "notes": None,
        },
        {
            "report_id": "u1-21",
            "isin": "PLU1",
            "published": date(2022, 5, 1),
            "stage": "resolved",
            "dps": 2.0,
            "currency": "PLN",
            "record_date": date(2022, 6, 5),
            "ex_date": date(2022, 6, 4),
            "pay_date": date(2022, 6, 19),
            "fiscal_year": 2021,
            "notes": None,
        },
        # PLU2: earlier upcoming proposed ex 2026-06-25
        {
            "report_id": "u2-25",
            "isin": "PLU2",
            "published": date(2026, 6, 1),
            "stage": "proposed",
            "dps": 2.5,
            "currency": "PLN",
            "record_date": date(2026, 6, 26),
            "ex_date": date(2026, 6, 25),
            "pay_date": date(2026, 7, 10),
            "fiscal_year": 2025,
            "notes": None,
        },
        # PLP1: past-only PLN
        {
            "report_id": "p1-24",
            "isin": "PLP1",
            "published": date(2025, 4, 1),
            "stage": "resolved",
            "dps": 2.0,
            "currency": "PLN",
            "record_date": date(2025, 5, 11),
            "ex_date": date(2025, 5, 9),
            "pay_date": date(2025, 5, 25),
            "fiscal_year": 2024,
            "notes": None,
        },
        # PLNE: past EUR -> yield is None
        {
            "report_id": "ne-24",
            "isin": "PLNE",
            "published": date(2025, 4, 1),
            "stage": "resolved",
            "dps": 1.0,
            "currency": "EUR",
            "record_date": date(2025, 5, 12),
            "ex_date": date(2025, 5, 10),
            "pay_date": date(2025, 5, 26),
            "fiscal_year": 2024,
            "notes": None,
        },
        # PLNO: stage=="none" only -> excluded from hub
        {
            "report_id": "no-25",
            "isin": "PLNO",
            "published": date(2026, 4, 1),
            "stage": "none",
            "dps": None,
            "currency": "PLN",
            "record_date": None,
            "ex_date": None,
            "pay_date": None,
            "fiscal_year": 2025,
            "notes": None,
        },
        # Unlisted stock -> excluded from hub
        {
            "report_id": "unlisted",
            "isin": "PLUNLISTED99",
            "published": date(2026, 5, 1),
            "stage": "resolved",
            "dps": 10.0,
            "currency": "PLN",
            "record_date": date(2026, 6, 20),
            "ex_date": date(2026, 6, 19),
            "pay_date": date(2026, 7, 5),
            "fiscal_year": 2025,
            "notes": None,
        },
    ]

    # Checked rows for PLU1: 2024 agrees (0.8), 2023 agrees (1.0), 2021 disagrees (excluded)
    checked = pl.DataFrame(
        {
            "isin": ["PLU1", "PLU1", "PLU1"],
            "ex_date": [date(2025, 6, 3), date(2024, 6, 4), date(2022, 6, 4)],
            "prev_close": [80.0, 60.0, 50.0],
            "close": [76.8, 57.0, 40.0],
            "drop_ratio": [0.8, 1.0, 5.0],
            "yield_": [0.05, 0.05, 0.04],
            "agrees": [True, True, False],
        }
    )
    _write_cal_gold(tmp_path, divs, checked)

    ctx = cc.context(tmp_path, day, stocks, closes)
    assert ctx is not None
    hub = ctx["hub"]
    assert [r["isin"] for r in hub] == ["PLU2", "PLU1", "PLP1", "PLNE"]

    u1 = hub[1]
    assert u1["upcoming"] is True
    assert u1["stage"] == "resolved"
    assert u1["dps"] == pytest.approx(5.0)
    assert u1["yield"] == pytest.approx(0.05)
    assert u1["streak"] == 3
    assert u1["years_paid"] == 4
    assert u1["checked_n"] == 3
    assert u1["agreed_n"] == 2
    assert u1["median_drop"] == pytest.approx(0.9)

    u2 = hub[0]
    assert u2["stage"] == "proposed"
    assert u2["upcoming"] is True

    p1 = hub[2]
    assert p1["upcoming"] is False
    assert p1["stage"] == "past"
    assert p1["yield"] == pytest.approx(0.05)

    ne = hub[3]
    assert ne["upcoming"] is False
    assert ne["yield"] is None


# --------------------------------------------------------------------------- 3. insider_history hub


def test_insider_history_hub_empty() -> None:
    empty = insider_history.hub(pl.DataFrame(), date(2026, 6, 15), {})
    assert empty["window_days"] == 90
    assert empty["cluster_days"] == 30
    assert empty["summary"]["buys_30d"] == 0
    assert empty["summary"]["cluster_count"] == 0
    assert empty["clusters"] == []
    assert empty["top_buys"] == []
    assert empty["top_sells"] == []
    assert empty["recent"] == []


def test_insider_history_hub_clusters_pln_only_and_limits() -> None:
    day = date(2026, 6, 15)
    stocks = {
        "PLCLU": {"isin": "PLCLU", "ticker": "CLU", "slug": "clu", "name": "Cluster Co"},
        "PLONE": {"isin": "PLONE", "ticker": "ONE", "slug": "one", "name": "One Co"},
        "PLSEL": {"isin": "PLSEL", "ticker": "SEL", "slug": "sel", "name": "Sell Co"},
    }
    rows: list[dict[str, Any]] = [
        # Cluster on PLCLU: 2 distinct normalized buyers in 30d (3rd matches w/o diacritics)
        {
            "report_id": "gpw:1",
            "isin": "PLCLU",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 10),
            "published_at_local": "2026-06-10 10:00:00",
            "insider_person": "Łukasz Nowak",
            "insider_role": "ceo",
            "insider_side": "buy",
            "insider_volume": 1000.0,
            "insider_avg_price": 50.0,
            "insider_value": 50_000.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": "https://example.com/1",
        },
        {
            "report_id": "gpw:2",
            "isin": "PLCLU",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 8),
            "published_at_local": "2026-06-08 10:00:00",
            "insider_person": "lukasz nowak",
            "insider_role": "ceo",
            "insider_side": "buy",
            "insider_volume": 200.0,
            "insider_avg_price": 50.0,
            "insider_value": 10_000.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": "https://example.com/2",
        },
        {
            "report_id": "gpw:3",
            "isin": "PLCLU",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 1),
            "published_at_local": "2026-06-01 10:00:00",
            "insider_person": "Anna Kowalska",
            "insider_role": "cfo",
            "insider_side": "buy",
            "insider_volume": 500.0,
            "insider_avg_price": 40.0,
            "insider_value": 20_000.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": "https://example.com/3",
        },
        # EUR buy on PLONE inside 30d: counted in buys_30d, NOT in buy_pln_30d or top_buys
        {
            "report_id": "gpw:4",
            "isin": "PLONE",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 5),
            "published_at_local": "2026-06-05 10:00:00",
            "insider_person": "Jan Test",
            "insider_role": "board",
            "insider_side": "buy",
            "insider_volume": 100.0,
            "insider_avg_price": 100.0,
            "insider_value": 10_000.0,
            "insider_currency": "EUR",
            "insider_venue": "XWAR",
            "source_url": "https://example.com/4",
        },
        # Older PLN buy (60d ago) on PLONE -> in 90d, NOT in 30d or clusters
        {
            "report_id": "gpw:5",
            "isin": "PLONE",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 4, 20),
            "published_at_local": "2026-04-20 10:00:00",
            "insider_person": "Piotr Old",
            "insider_role": "board",
            "insider_side": "buy",
            "insider_volume": 100.0,
            "insider_avg_price": 100.0,
            "insider_value": 100_000.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": "https://example.com/5",
        },
        # PLN sell on PLSEL
        {
            "report_id": "gpw:6",
            "isin": "PLSEL",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 12),
            "published_at_local": "2026-06-12 12:00:00",
            "insider_person": "Marek Sell",
            "insider_role": "board",
            "insider_side": "sell",
            "insider_volume": 1000.0,
            "insider_avg_price": 30.0,
            "insider_value": 30_000.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": "https://example.com/6",
        },
        # Unlisted ISIN & future row -> excluded
        {
            "report_id": "gpw:unlisted",
            "isin": "PLUNL",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 12),
            "published_at_local": "2026-06-12 12:00:00",
            "insider_person": "Ghost",
            "insider_role": "board",
            "insider_side": "buy",
            "insider_volume": 1.0,
            "insider_avg_price": 1.0,
            "insider_value": 999_999.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": None,
        },
        {
            "report_id": "gpw:future",
            "isin": "PLCLU",
            "signal_type": "insider_tx",
            "pub_date": date(2026, 6, 16),
            "published_at_local": "2026-06-16 12:00:00",
            "insider_person": "Future",
            "insider_role": "board",
            "insider_side": "buy",
            "insider_volume": 1.0,
            "insider_avg_price": 1.0,
            "insider_value": 999_999.0,
            "insider_currency": "PLN",
            "insider_venue": "XWAR",
            "source_url": None,
        },
    ]
    res = insider_history.hub(pl.DataFrame(rows), day, stocks, with_pages={"gpw:1"})
    sm = res["summary"]
    assert sm["buys_30d"] == 4
    assert sm["buy_pln_30d"] == pytest.approx(80_000.0)
    assert sm["sells_30d"] == 1
    assert sm["sell_pln_30d"] == pytest.approx(30_000.0)
    assert sm["buys_90d"] == 5
    assert sm["buy_pln_90d"] == pytest.approx(180_000.0)
    assert sm["sells_90d"] == 1
    assert sm["sell_pln_90d"] == pytest.approx(30_000.0)
    assert sm["cluster_count"] == 1

    assert len(res["clusters"]) == 1
    c = res["clusters"][0]
    assert c["isin"] == "PLCLU"
    assert c["distinct_buyers"] == 2
    assert c["buys"] == 3
    assert c["buy_pln"] == pytest.approx(80_000.0)
    assert c["buyers"] == ["Łukasz Nowak", "Anna Kowalska"]
    assert c["last_date"] == date(2026, 6, 10)

    assert [b["isin"] for b in res["top_buys"]] == ["PLONE", "PLCLU"]
    assert res["top_buys"][0]["is_cluster"] is False
    assert res["top_buys"][1]["is_cluster"] is True

    assert [s["isin"] for s in res["top_sells"]] == ["PLSEL"]
    assert res["top_sells"][0]["sell_pln"] == pytest.approx(30_000.0)

    assert len(res["recent"]) == 6
    assert res["recent"][0]["isin"] == "PLSEL"
    assert res["recent"][1]["slug"] == "gpw-1"
    assert res["recent"][1]["is_cluster"] is True


# --------------------------------------------------------------------------- 4. ownership


def test_ownership_holder_anchor_and_free_float(tmp_path: Path) -> None:
    assert ow.holder_anchor("nn_ofe") == "holder-nn-ofe"
    assert ow.holder_anchor("Żółć Capital!") == "holder-zolc-capital"
    assert ow.holder_anchor(None) is None
    assert ow.holder_anchor("   ") is None

    day = date(2026, 6, 15)
    (tmp_path / "gold").mkdir(parents=True, exist_ok=True)
    obs_rows: list[dict[str, Any]] = [
        # Holder in 3 companies -> appears in index!
        {
            "report_id": "r1",
            "isin": "PLNORM",
            "published": date(2026, 1, 10),
            "source": "meeting",
            "holder": "Nationale-Nederlanden OFE",
            "holder_key": "nn_ofe",
            "pct_before": None,
            "pct_after": 12.5,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
        {
            "report_id": "r2",
            "isin": "PLOVLP",
            "published": date(2026, 1, 10),
            "source": "meeting",
            "holder": "Nationale-Nederlanden OFE",
            "holder_key": "nn_ofe",
            "pct_before": None,
            "pct_after": 60.0,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
        {
            "report_id": "r3",
            "isin": "PLSTAL",
            "published": date(2026, 1, 10),
            "source": "meeting",
            "holder": "Nationale-Nederlanden OFE",
            "holder_key": "nn_ofe",
            "pct_before": None,
            "pct_after": 10.0,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
        # Second holder in PLNORM (not in index) -> total 42.5%, free float 57.5%
        {
            "report_id": "r4",
            "isin": "PLNORM",
            "published": date(2026, 2, 1),
            "source": "meeting",
            "holder": "Jan Kowalski",
            "holder_key": "jan kowal",
            "pct_before": None,
            "pct_after": 30.0,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
        # Stale holder in PLNORM -> excluded from free float calculation
        {
            "report_id": "r5",
            "isin": "PLNORM",
            "published": date(2020, 1, 1),
            "source": "meeting",
            "holder": "Old Fund",
            "holder_key": "old fund",
            "pct_before": None,
            "pct_after": 25.0,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
        # Parent/subsidiary overlap in PLOVLP: 60% + 55% = 115% -> overlap=True, implied=None
        {
            "report_id": "r6",
            "isin": "PLOVLP",
            "published": date(2026, 2, 1),
            "source": "meeting",
            "holder": "Parent Holding S.A.",
            "holder_key": "paren holdi",
            "pct_before": None,
            "pct_after": 55.0,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
        # Non-finite pct ignored safely
        {
            "report_id": "r7",
            "isin": "PLNORM",
            "published": date(2026, 2, 2),
            "source": "meeting",
            "holder": "Nan Corp",
            "holder_key": "nan corp",
            "pct_before": None,
            "pct_after": math.nan,
            "direction": None,
            "threshold": None,
            "notes": None,
            "source_url": None,
        },
    ]
    pl.DataFrame(obs_rows, schema={**ow.OBS_SCHEMA, "source_url": pl.String}).write_parquet(
        tmp_path / "gold" / ow.GOLD_FILE
    )
    stocks = {
        "PLNORM": {"isin": "PLNORM", "ticker": "NRM", "slug": "nrm", "name": "Norm"},
        "PLOVLP": {"isin": "PLOVLP", "ticker": "OVL", "slug": "ovl", "name": "Overlap"},
        "PLSTAL": {"isin": "PLSTAL", "ticker": "STL", "slug": "stl", "name": "Third"},
    }
    ctx = ow.context(tmp_path, day, stocks)
    assert ctx is not None

    assert len(ctx["index"]) == 1
    assert ctx["index"][0]["anchor"] == "holder-nn-ofe"

    norm_rows = {r["holder_key"]: r for r in ctx["by_isin"]["PLNORM"]}
    assert norm_rows["nn_ofe"]["anchor"] == "holder-nn-ofe"
    assert norm_rows["nn_ofe"]["in_index"] is True
    assert norm_rows["jan kowal"]["anchor"] == "holder-jan-kowal"
    assert norm_rows["jan kowal"]["in_index"] is False

    ff = ctx["free_float_by_isin"]
    assert ff["PLNORM"] == {
        "known_pct": 42.5,
        "implied_free_float": 57.5,
        "holder_count": 2,
        "overlap": False,
    }
    assert ff["PLOVLP"] == {
        "known_pct": 115.0,
        "implied_free_float": None,
        "holder_count": 2,
        "overlap": True,
    }


# ------------------------------------------------------------------ 5. news_timeline.by_isin


def test_news_timeline_by_isin_empty_and_dedup_sorting_and_caps(tmp_path: Path) -> None:
    day = date(2026, 6, 15)
    assert news_timeline.by_isin(tmp_path, day) == {}

    def make_row(
        item_id: str,
        isin: str,
        at: datetime,
        title: str,
        url: str,
        precision: str = "minute",
        outlet: str = "Bankier",
        routine: bool = False,
    ) -> dict[str, Any]:
        return {
            "item_id": item_id,
            "isin": isin,
            "source": "bankier",
            "outlet": outlet,
            "outlet_url": None,
            "published_at": at,
            "precision": precision,
            "title": title,
            "url": url,
            "fetched_at": at,
            "routine": routine,
        }

    # Partition inside window
    part_in = [
        make_row(
            "dup1",
            "PLNEWS1",
            datetime(2026, 6, 14, 10, 0, tzinfo=UTC),
            "Spółka X podpisała kontrakt na 50 mln zł",
            "https://example.com/a",
        ),
        make_row(
            "dup1",
            "PLNEWS1",
            datetime(2026, 6, 14, 10, 30, tzinfo=UTC),
            "Spółka X podpisała kontrakt na 50 mln zł (aktualizacja)",
            "https://example.com/a",
        ),
        make_row(
            "day1",
            "PLNEWS1",
            datetime(2026, 6, 13, 8, 0, tzinfo=UTC),
            "Komentarz dnia",
            "https://example.com/b",
            precision="day",
        ),
        # Routine item should be excluded when non-routine items exist
        make_row(
            "rt1",
            "PLNEWS1",
            datetime(2026, 6, 15, 9, 0, tzinfo=UTC),
            "Rutynowe ogłoszenie",
            "https://example.com/r",
            routine=True,
        ),
        # Fallback to routine when all items for an ISIN are routine
        make_row(
            "rt_only",
            "PLROUT1",
            datetime(2026, 6, 14, 11, 0, tzinfo=UTC),
            "Tylko rutynowe",
            "https://example.com/ro",
            routine=True,
        ),
        # Future item inside partition day+1 -> excluded by point-in-time filter
        make_row(
            "fut1",
            "PLNEWS1",
            datetime(2026, 6, 16, 10, 0, tzinfo=UTC),
            "Future news",
            "https://example.com/f",
        ),
    ]
    df_in = pl.DataFrame(part_in, schema={**news_common.ITEM_SCHEMA, "routine": pl.Boolean})
    lake.append_partition(
        tmp_path, "bronze", news_timeline.TABLE, date(2026, 6, 14), df_in, key="url"
    )

    # Partition outside 10-day lookback -> ignored
    part_old = [
        make_row(
            "old1",
            "PLNEWS1",
            datetime(2026, 5, 1, 10, 0, tzinfo=UTC),
            "Old news",
            "https://example.com/old",
        )
    ]
    lake.append_partition(
        tmp_path,
        "bronze",
        news_timeline.TABLE,
        date(2026, 5, 1),
        pl.DataFrame(part_old, schema={**news_common.ITEM_SCHEMA, "routine": pl.Boolean}),
        key="item_id",
    )

    out = news_timeline.by_isin(tmp_path, day, lookback_days=10, max_per_isin=12)
    assert set(out) == {"PLNEWS1", "PLROUT1"}
    items = out["PLNEWS1"]
    assert len(items) == 2
    # Newest first, duplicate resolved to 10:30 UTC (12:30 Warsaw CEST)
    assert items[0]["title"].endswith("(aktualizacja)")
    assert items[0]["date"] == date(2026, 6, 14)
    assert items[0]["time"] == "12:30"
    assert items[0]["source"] == "Bankier"
    assert items[0]["event"] is True
    assert items[0]["routine"] is False
    assert items[1]["time"] == ""
    assert items[1]["date"] == date(2026, 6, 13)

    assert len(out["PLROUT1"]) == 1
    assert out["PLROUT1"][0]["routine"] is True
