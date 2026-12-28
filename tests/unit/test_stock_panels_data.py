"""Unit tests for stock panel data builders: financials, dividend history, insider history."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pytest

from undercurrent import corp_calendar as cc
from undercurrent import esef, financials, gpw_importer, insider_history, lake, transform

# --------------------------------------------------------------------------- helpers


def _annual_fact_rows(
    *,
    isin: str,
    filing_id: str,
    fy_end: date,
    known_at: datetime,
    values: dict[str, float],
    currency: str = "PLN",
    lei: str = "LEI00000000000000001",
    form: str | None = None,
) -> list[dict[str, Any]]:
    fy_start = date(fy_end.year, 1, 1)
    rows: list[dict[str, Any]] = []
    for concept, val in values.items():
        if concept == "eps_basic":
            unit = f"{currency}/xbrli:shares"
            p_start: date | None = fy_start
        elif concept == "shares_weighted":
            unit = "xbrli:shares"
            p_start = fy_start
        elif concept in esef.BALANCES:
            unit = currency
            p_start = None
        else:
            unit = currency
            p_start = fy_start
        rows.append(
            {
                "fact_key": f"{filing_id}:{concept}:{p_start}:{fy_end}:{unit}",
                "filing_id": filing_id,
                "lei": lei,
                "fiscal_period_end": fy_end,
                "concept": concept,
                "period_start": p_start,
                "period_end": fy_end,
                "value": float(val),
                "unit": unit,
                "decimals": 0,
                "known_at": known_at,
                "isin": isin,
                "form": form,
            }
        )
    return rows


def _interim_fact_rows(
    *,
    isin: str,
    geru_id: int,
    form: str,
    period_kind: str,
    period_end: date,
    known_at: datetime,
    values: dict[str, float],
    currency: str = "PLN",
) -> list[dict[str, Any]]:
    fid = f"{gpw_importer.NATIVE_PREFIX}{geru_id}"
    p_start_default = date(period_end.year, 1, 1)
    rows: list[dict[str, Any]] = []
    for concept, val in values.items():
        p_start: date | None = None if concept in gpw_importer.BALANCES else p_start_default
        rows.append(
            {
                "fact_key": f"{fid}:v1:{concept}:{p_start}:{period_end}:{currency}",
                "filing_id": fid,
                "lei": None,
                "fiscal_period_end": period_end,
                "concept": concept,
                "period_start": p_start,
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


def _write_duckdb_fundamentals(work_dir: Path, rows: list[dict[str, Any]]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(rows, schema=esef.AS_OF_SCHEMA).drop("form")
    con = duckdb.connect(str(transform.duckdb_path(work_dir)))
    try:
        con.register("df_in", df)
        con.sql("create table fundamentals as select * from df_in")
    finally:
        con.close()


# --------------------------------------------------------------------------- Feature 1: financials


def test_financials_missing_lake_and_duckdb_returns_empty(tmp_path: Path) -> None:
    out = financials.by_isin(tmp_path / "data", tmp_path / "work", date(2026, 6, 1))
    assert out == {}


def test_financials_annual_from_duckdb_yoy_fcf_sparks_and_point_in_time(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    work_dir = tmp_path / "work"
    isin = "PLTEST000001"

    rows: list[dict[str, Any]] = []
    # 6 fiscal years (2020..2025) so 2021..2025 are returned and 2021 can compute YoY vs 2020.
    yearly = [
        (2020, 80.0, 8.0, 5.0, 10.0, 3.0, 40.0, 100.0, 0.50),
        (2021, 100.0, 10.0, -4.0, 12.0, 2.0, 45.0, 110.0, -0.40),
        (2022, 120.0, 15.0, 10.0, 18.0, 4.0, 55.0, 125.0, 1.00),
        (2023, 150.0, 20.0, 15.0, 24.0, 6.0, 65.0, 140.0, 1.50),
        (2024, 180.0, 25.0, 21.0, 30.0, 10.0, 80.0, 160.0, 2.10),
        (2025, 216.0, 32.0, 27.3, 36.0, 6.0, 95.0, 180.0, 2.73),
    ]
    for yr, rev, ebit, net, cfo, capex, eq, assets, eps in yearly:
        vals: dict[str, float] = {
            "operating_profit": ebit,
            "net_profit": net - 1.0,
            "net_profit_parent": net,
            "operating_cash_flow": cfo,
            "capex_combined": -capex,
            "equity": eq + 2.0,
            "equity_parent": eq,
            "assets": assets,
            "eps_basic": eps,
        }
        # Exercise revenue_contracts fallback in 2025.
        vals["revenue_contracts" if yr == 2025 else "revenue"] = rev
        rows.extend(
            _annual_fact_rows(
                isin=isin,
                filing_id=f"esef-{yr}",
                fy_end=date(yr, 12, 31),
                known_at=datetime(yr + 1, 4, 15, 10, 0, tzinfo=UTC),
                values=vals,
            )
        )
    # Future filing arriving after day must be excluded (point-in-time).
    rows.extend(
        _annual_fact_rows(
            isin=isin,
            filing_id="esef-2026-future",
            fy_end=date(2026, 12, 31),
            known_at=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
            values={"revenue": 999.0, "assets": 999.0},
        )
    )
    _write_duckdb_fundamentals(work_dir, rows)

    res = financials.by_isin(data_dir, work_dir, date(2026, 6, 1))
    assert set(res) == {isin}
    item = res[isin]
    assert item["currency"] == "PLN"
    assert item["quarterly"] == []

    annual = item["annual"]
    assert [r["year"] for r in annual] == [2025, 2024, 2023, 2022, 2021]

    y2025 = annual[0]
    assert y2025["period_end"] == date(2025, 12, 31)
    assert y2025["revenue"] == pytest.approx(216.0)
    assert y2025["operating_profit"] == pytest.approx(32.0)
    assert y2025["net_profit"] == pytest.approx(27.3)
    assert y2025["operating_cash_flow"] == pytest.approx(36.0)
    assert y2025["fcf"] == pytest.approx(30.0)
    assert y2025["equity"] == pytest.approx(95.0)
    assert y2025["assets"] == pytest.approx(180.0)
    assert y2025["eps"] == pytest.approx(2.73)
    assert y2025["rev_yoy"] == pytest.approx(0.20)
    assert y2025["net_yoy"] == pytest.approx(0.30)

    # 2022 had prior net_profit = -4.0 <= 0, so net_yoy must be None while rev_yoy is computed.
    y2022 = annual[3]
    assert y2022["rev_yoy"] == pytest.approx(0.20)
    assert y2022["net_yoy"] is None

    # 2021 computes YoY against 2020 (even though 2020 is outside the top-5 slice).
    y2021 = annual[4]
    assert y2021["rev_yoy"] == pytest.approx(0.25)
    assert y2021["net_yoy"] == pytest.approx(-1.8)

    # Sparklines rendered for all three metrics (>= 3 points, trending up).
    for key in ("revenue", "operating_profit", "net_profit"):
        assert item["sparks"][key].startswith('<svg class="spark-mini up"')


def test_financials_fallback_to_esef_and_interim_quarterly_consolidated_preferred(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    work_dir = tmp_path / "work"
    isin = "PLINT0000001"
    lei = "LEIINT00000000000001"

    # Two annual years in bronze/fundamentals_esef (fewer than 3 points -> empty sparklines).
    esef_rows = _annual_fact_rows(
        isin=isin,
        filing_id="f2024",
        fy_end=date(2024, 12, 31),
        known_at=datetime(2025, 4, 1, 9, 0, tzinfo=UTC),
        values={"revenue": 100.0, "operating_profit": 10.0, "net_profit": 8.0, "assets": 200.0},
        lei=lei,
    ) + _annual_fact_rows(
        isin=isin,
        filing_id="f2025",
        fy_end=date(2025, 12, 31),
        known_at=datetime(2026, 4, 1, 9, 0, tzinfo=UTC),
        values={"revenue": 125.0, "operating_profit": 14.0, "net_profit": 11.0, "assets": 220.0},
        lei=lei,
    )
    esef_df = pl.DataFrame(esef_rows, schema=esef.AS_OF_SCHEMA).select(list(esef.FACT_SCHEMA))
    lake.append_partition(data_dir, "bronze", esef.TABLE, date(2026, 4, 1), esef_df, key="fact_key")
    lake.write_state(
        data_dir,
        esef.LEI_STATE,
        pl.DataFrame(
            [{"lei": lei, "isin": isin, "checked_at": datetime(2026, 4, 1, 9, 0, tzinfo=UTC)}]
        ),
    )

    # 7 interim periods + a standalone duplicate for Q3 2026 + 1 future Q4 2026 report.
    interim_specs = [
        (101, "QSr", "quarter", date(2025, 3, 31), datetime(2025, 5, 15, tzinfo=UTC), 30.0),
        (102, "PSr", "half", date(2025, 6, 30), datetime(2025, 8, 20, tzinfo=UTC), 62.0),
        (103, "QSr", "quarter", date(2025, 9, 30), datetime(2025, 11, 15, tzinfo=UTC), 95.0),
        (104, "QSr", "quarter", date(2025, 12, 31), datetime(2026, 2, 20, tzinfo=UTC), 125.0),
        (105, "QSr", "quarter", date(2026, 3, 31), datetime(2026, 5, 15, tzinfo=UTC), 35.0),
        (106, "PSr", "half", date(2026, 6, 30), datetime(2026, 8, 20, tzinfo=UTC), 72.0),
        # Standalone QS filed AFTER QSr for 2026-09-30: consolidated QSr must still win.
        (107, "QSr", "quarter", date(2026, 9, 30), datetime(2026, 11, 10, tzinfo=UTC), 115.0),
        (108, "QS", "quarter", date(2026, 9, 30), datetime(2026, 11, 12, tzinfo=UTC), 40.0),
        # Future report after day (2026-11-20): must be excluded.
        (109, "QSr", "quarter", date(2026, 12, 31), datetime(2026, 12, 5, tzinfo=UTC), 999.0),
    ]
    gpw_rows: list[dict[str, Any]] = []
    for gid, form, kind, pend, known, rev in interim_specs:
        gpw_rows.extend(
            _interim_fact_rows(
                isin=isin,
                geru_id=gid,
                form=form,
                period_kind=kind,
                period_end=pend,
                known_at=known,
                values={
                    "revenue": rev,
                    "operating_profit": rev * 0.1,
                    "net_profit_parent": rev * 0.08,
                    "operating_cash_flow": rev * 0.12,
                    "equity_parent": 250.0,
                },
            )
        )
    gpw_df = pl.DataFrame(gpw_rows, schema=gpw_importer.FACT_SCHEMA)
    lake.append_partition(
        data_dir, "bronze", gpw_importer.TABLE, date(2026, 11, 12), gpw_df, key="fact_key"
    )

    res = financials.by_isin(data_dir, work_dir, date(2026, 11, 20))
    assert set(res) == {isin}
    item = res[isin]
    assert [r["year"] for r in item["annual"]] == [2025, 2024]
    # Fewer than 3 annual points -> sparklines are empty strings.
    assert item["sparks"] == {"revenue": "", "operating_profit": "", "net_profit": ""}

    q = item["quarterly"]
    assert len(q) == 6
    assert [r["label"] for r in q] == [
        "Q3 2026",
        "H1 2026",
        "Q1 2026",
        "Q4 2025",
        "Q3 2025",
        "H1 2025",
    ]
    assert [r["period_kind"] for r in q] == [
        "quarter",
        "half",
        "quarter",
        "quarter",
        "quarter",
        "half",
    ]
    # Consolidated QSr (115.0) beat standalone QS (40.0) for Q3 2026.
    assert q[0]["revenue"] == pytest.approx(115.0)
    assert q[0]["operating_profit"] == pytest.approx(11.5)
    assert q[0]["net_profit"] == pytest.approx(9.2)
    assert q[0]["operating_cash_flow"] == pytest.approx(13.8)
    assert q[0]["equity"] == pytest.approx(250.0)


def test_financials_currency_selection_prefers_pln_else_most_common(tmp_path: Path) -> None:
    work_dir = tmp_path / "work"
    rows: list[dict[str, Any]] = []
    # Stock A: 1 year PLN, 2 years EUR -> PLN preferred, only PLN kept.
    rows.extend(
        _annual_fact_rows(
            isin="PLMIX0000001",
            filing_id="a-2023-eur",
            fy_end=date(2023, 12, 31),
            known_at=datetime(2024, 4, 1, tzinfo=UTC),
            values={"revenue": 50.0, "assets": 100.0},
            currency="EUR",
        )
    )
    rows.extend(
        _annual_fact_rows(
            isin="PLMIX0000001",
            filing_id="a-2024-eur",
            fy_end=date(2024, 12, 31),
            known_at=datetime(2025, 4, 1, tzinfo=UTC),
            values={"revenue": 60.0, "assets": 110.0},
            currency="EUR",
        )
    )
    rows.extend(
        _annual_fact_rows(
            isin="PLMIX0000001",
            filing_id="a-2025-pln",
            fy_end=date(2025, 12, 31),
            known_at=datetime(2026, 4, 1, tzinfo=UTC),
            values={"revenue": 250.0, "assets": 500.0},
            currency="PLN",
        )
    )
    # Stock B: 2 years EUR, 1 year USD -> EUR preferred.
    for yr, ccy, rev in ((2023, "USD", 10.0), (2024, "EUR", 20.0), (2025, "EUR", 25.0)):
        rows.extend(
            _annual_fact_rows(
                isin="LUFOR0000002",
                filing_id=f"b-{yr}",
                fy_end=date(yr, 12, 31),
                known_at=datetime(yr + 1, 4, 1, tzinfo=UTC),
                values={"revenue": rev, "assets": rev * 2},
                currency=ccy,
            )
        )
    _write_duckdb_fundamentals(work_dir, rows)

    res = financials.by_isin(tmp_path / "data", work_dir, date(2026, 6, 1))
    assert res["PLMIX0000001"]["currency"] == "PLN"
    assert [r["year"] for r in res["PLMIX0000001"]["annual"]] == [2025]
    assert res["LUFOR0000002"]["currency"] == "EUR"
    assert [r["year"] for r in res["LUFOR0000002"]["annual"]] == [2025, 2024]


# ------------------------------------------------------------------ Feature 4: corp_calendar


def _write_calendar_gold(
    work_dir: Path,
    divs: list[dict[str, Any]],
    sched: list[dict[str, Any]],
    checked: pl.DataFrame | None = None,
) -> None:
    gold = work_dir / "gold"
    gold.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(divs, schema=cc.DIVIDEND_SCHEMA).write_parquet(gold / cc.GOLD["dividends"])
    pl.DataFrame([], schema=cc.MEETING_SCHEMA).write_parquet(gold / cc.GOLD["meetings"])
    sched_df = pl.DataFrame(sched, schema=cc.REPORT_DATE_SCHEMA).with_columns(
        pl.lit(False).alias("done")
    )
    sched_df.write_parquet(gold / cc.GOLD["report_dates"])
    if checked is not None:
        checked.write_parquet(gold / cc.GOLD["checked"])
    (gold / cc.STATS_FILE).write_text(
        json.dumps({"checked": 0, "drop": {"n": 0}, "dates": {}}), encoding="utf-8"
    )


def test_corp_calendar_history_checked_upcoming_and_markers(tmp_path: Path) -> None:
    day = date(2026, 6, 15)
    isin_a = "PLDIV0000001"
    isin_b = "PLDIV0000002"
    stocks = {
        isin_a: {"isin": isin_a, "ticker": "DIVA", "slug": "diva", "name": "Div A S.A."},
        isin_b: {"isin": isin_b, "ticker": "DIVB", "slug": "divb", "name": "Div B S.A."},
    }
    closes = {isin_a: 100.0, isin_b: 50.0}

    divs: list[dict[str, Any]] = [
        # Past verified PLN dividend (checked row exists)
        {
            "report_id": "d1",
            "isin": isin_a,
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
        # Past PLN dividend without checked row (falls back to closes)
        {
            "report_id": "d2",
            "isin": isin_a,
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
        # Past EUR dividend -> yield stays None
        {
            "report_id": "d3",
            "isin": isin_a,
            "published": date(2023, 5, 1),
            "stage": "resolved",
            "dps": 1.5,
            "currency": "EUR",
            "record_date": date(2023, 6, 6),
            "ex_date": date(2023, 6, 5),
            "pay_date": date(2023, 6, 20),
            "fiscal_year": 2022,
            "notes": None,
        },
        # stage == "none" must be excluded from history, upcoming_ex_isins, and markers
        {
            "report_id": "d4",
            "isin": isin_a,
            "published": date(2022, 5, 1),
            "stage": "none",
            "dps": None,
            "currency": "PLN",
            "record_date": None,
            "ex_date": date(2022, 6, 1),
            "pay_date": None,
            "fiscal_year": 2021,
            "notes": None,
        },
        # Upcoming ex-date within HORIZON_DAYS (45d) -> in upcoming_ex_isins
        {
            "report_id": "d5",
            "isin": isin_a,
            "published": date(2026, 5, 20),
            "stage": "resolved",
            "dps": 2.5,
            "currency": "PLN",
            "record_date": date(2026, 7, 2),
            "ex_date": date(2026, 7, 1),
            "pay_date": date(2026, 7, 15),
            "fiscal_year": 2025,
            "notes": None,
        },
        # Upcoming ex-date BEYOND HORIZON_DAYS -> not in upcoming_ex_isins
        {
            "report_id": "d6",
            "isin": isin_b,
            "published": date(2026, 5, 20),
            "stage": "resolved",
            "dps": 1.0,
            "currency": "PLN",
            "record_date": date(2026, 9, 10),
            "ex_date": date(2026, 9, 9),
            "pay_date": date(2026, 9, 25),
            "fiscal_year": 2025,
            "notes": None,
        },
    ]
    # Add 11 historical dividends for isin_b to verify the 10-row cap.
    for yr in range(2015, 2026):
        divs.append(
            {
                "report_id": f"b-{yr}",
                "isin": isin_b,
                "published": date(yr, 4, 1),
                "stage": "resolved",
                "dps": 1.0 + (yr - 2015) * 0.1,
                "currency": "PLN",
                "record_date": date(yr, 5, 11),
                "ex_date": date(yr, 5, 10),
                "pay_date": date(yr, 5, 25),
                "fiscal_year": yr - 1,
                "notes": None,
            }
        )

    checked = cc.check_against_exchange(
        pl.DataFrame([divs[0]], schema=cc.DIVIDEND_SCHEMA),
        pl.DataFrame(
            {
                "isin": [isin_a],
                "trade_date": [date(2025, 6, 3)],
                "close": [76.8],
                "prev_close": [80.0],
                "exch_reference": [76.0],
            }
        ),
    )
    sched = [
        {
            "report_id": "s1",
            "isin": isin_a,
            "published": date(2026, 1, 10),
            "period": "annual",
            "fiscal_year": 2025,
            "report_date": date(2026, 3, 25),
        },
        {
            "report_id": "s2",
            "isin": isin_a,
            "published": date(2026, 1, 10),
            "period": "q3",
            "fiscal_year": 2026,
            "report_date": date(2026, 11, 12),
        },
    ]
    _write_calendar_gold(tmp_path, divs, sched, checked)

    ctx = cc.context(tmp_path, day, stocks, closes)
    assert ctx is not None
    # Existing keys intact.
    for key in ("days", "dividends", "by_isin", "counts", "stats", "until"):
        assert key in ctx

    # upcoming_ex_isins contains only isin_a (within 45 days).
    assert ctx["upcoming_ex_isins"] == {isin_a}

    # history_by_isin for isin_a: 3 past dividends newest-first, stage="none" excluded.
    hist_a = ctx["history_by_isin"][isin_a]
    assert [h["year"] for h in hist_a] == [2025, 2024, 2023]
    # 2025 uses checked prev_close=80.0 -> yield = 4/80 = 0.05, drop_ratio = (80-76.8)/4 = 0.8.
    assert hist_a[0]["dps"] == pytest.approx(4.0)
    assert hist_a[0]["yield"] == pytest.approx(0.05)
    assert hist_a[0]["drop_ratio"] == pytest.approx(0.8)
    assert hist_a[0]["agrees"] is True
    # 2024 falls back to close=100.0 -> yield = 3/100 = 0.03, checked fields None.
    assert hist_a[1]["yield"] == pytest.approx(0.03)
    assert hist_a[1]["drop_ratio"] is None
    assert hist_a[1]["agrees"] is None
    # 2023 is EUR -> yield None.
    assert hist_a[2]["currency"] == "EUR"
    assert hist_a[2]["yield"] is None

    # history_by_isin capped at 10 newest-first for isin_b.
    hist_b = ctx["history_by_isin"][isin_b]
    assert len(hist_b) == 10
    assert [h["year"] for h in hist_b] == list(range(2025, 2015, -1))

    # markers_by_isin sorted ascending by date, combining ex-div and results markers.
    markers_a = ctx["markers_by_isin"][isin_a]
    assert markers_a == [
        {"date": date(2023, 6, 5), "kind": "ex", "label": "Ex-div 1.50 EUR"},
        {"date": date(2024, 6, 4), "kind": "ex", "label": "Ex-div 3.00 PLN"},
        {"date": date(2025, 6, 3), "kind": "ex", "label": "Ex-div 4.00 PLN"},
        {"date": date(2026, 3, 25), "kind": "results", "label": "FY 2025"},
        {"date": date(2026, 7, 1), "kind": "ex", "label": "Ex-div 2.50 PLN"},
        {"date": date(2026, 11, 12), "kind": "results", "label": "Q3 2026"},
    ]


def test_corp_calendar_history_without_checked_parquet(tmp_path: Path) -> None:
    day = date(2026, 6, 15)
    isin = "PLNOCHK00001"
    stocks = {isin: {"isin": isin, "ticker": "NCK", "slug": "nck", "name": "NoCheck S.A."}}
    divs = [
        {
            "report_id": "d1",
            "isin": isin,
            "published": date(2026, 4, 1),
            "stage": "resolved",
            "dps": 2.0,
            "currency": "PLN",
            "record_date": date(2026, 5, 11),
            "ex_date": date(2026, 5, 8),
            "pay_date": date(2026, 5, 20),
            "fiscal_year": 2025,
            "notes": None,
        }
    ]
    _write_calendar_gold(tmp_path, divs, [], checked=None)

    ctx = cc.context(tmp_path, day, stocks, {isin: 40.0})
    assert ctx is not None
    hist = ctx["history_by_isin"][isin]
    assert len(hist) == 1
    assert hist[0]["yield"] == pytest.approx(0.05)
    assert hist[0]["drop_ratio"] is None
    assert hist[0]["agrees"] is None


# ------------------------------------------------------------------ Feature 5: insider_history


def test_insider_history_excludes_foreign_currency_and_counts_distinct_people() -> None:
    day = date(2026, 6, 15)
    isin = "PLINS0000001"
    reports = pl.DataFrame(
        [
            # PLN buy #1
            {
                "report_id": "gpw:1",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 6, 10),
                "published_at_local": "2026-06-10 12:00:00",
                "insider_person": "Łukasz Nowak",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 1000.0,
                "insider_avg_price": 50.0,
                "insider_value": 50_000.0,
                "insider_currency": "PLN",
                "insider_venue": "XWAR",
                "source_url": "https://example.com/1",
            },
            # PLN buy #2 by same person (different casing / no diacritics -> same distinct buyer)
            {
                "report_id": "gpw:2",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 6, 1),
                "published_at_local": "2026-06-01 09:00:00",
                "insider_person": "lukasz   nowak",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 500.0,
                "insider_avg_price": 40.0,
                "insider_value": 20_000.0,
                "insider_currency": None,  # defaults to PLN
                "insider_venue": "XWAR",
                "source_url": "https://example.com/2",
            },
            # EUR buy: counted in buys & distinct_buyers, NOT added to buy_pln!
            {
                "report_id": "gpw:3",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 5, 15),
                "published_at_local": "2026-05-15 10:00:00",
                "insider_person": "Anna Kowalska",
                "insider_role": "supervisory",
                "insider_side": "buy",
                "insider_volume": 200.0,
                "insider_avg_price": 10.0,
                "insider_value": 2_000.0,
                "insider_currency": "EUR",
                "insider_venue": "XWAR",
                "source_url": "https://example.com/3",
            },
            # PLN sell
            {
                "report_id": "gpw:4",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 4, 20),
                "published_at_local": "2026-04-20 15:00:00",
                "insider_person": "Jan Zieliński",
                "insider_role": "ceo",
                "insider_side": "sell",
                "insider_volume": 300.0,
                "insider_avg_price": 100.0,
                "insider_value": 30_000.0,
                "insider_currency": "pln",
                "insider_venue": "XWAR",
                "source_url": "https://example.com/4",
            },
            # USD sell: counted in sells & distinct_sellers, NOT added to sell_pln!
            {
                "report_id": "gpw:5",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 3, 10),
                "published_at_local": "2026-03-10 11:00:00",
                "insider_person": "Maria Wiśniewska",
                "insider_role": "related",
                "insider_side": "sell",
                "insider_volume": 100.0,
                "insider_avg_price": 25.0,
                "insider_value": 2_500.0,
                "insider_currency": "USD",
                "insider_venue": "OTC",
                "source_url": "https://example.com/5",
            },
            # Non-finite PLN value: counted in buys, excluded from buy_pln.
            {
                "report_id": "gpw:6",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 2, 1),
                "published_at_local": "2026-02-01 08:00:00",
                "insider_person": None,
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 10.0,
                "insider_avg_price": 10.0,
                "insider_value": math.nan,
                "insider_currency": "PLN",
                "insider_venue": None,
                "source_url": None,
            },
            # Outside 365-day window -> ignored.
            {
                "report_id": "gpw:old",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2025, 6, 14),
                "published_at_local": "2025-06-14 08:00:00",
                "insider_person": "Old Buyer",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 100.0,
                "insider_avg_price": 10.0,
                "insider_value": 1_000_000.0,
                "insider_currency": "PLN",
                "insider_venue": "XWAR",
                "source_url": None,
            },
            # Future date (> day) -> ignored.
            {
                "report_id": "gpw:future",
                "isin": isin,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 6, 16),
                "published_at_local": "2026-06-16 08:00:00",
                "insider_person": "Future Buyer",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 100.0,
                "insider_avg_price": 10.0,
                "insider_value": 9_000_000.0,
                "insider_currency": "PLN",
                "insider_venue": "XWAR",
                "source_url": None,
            },
            # Non-insider signal_type -> ignored.
            {
                "report_id": "gpw:other",
                "isin": isin,
                "signal_type": "inside_info",
                "pub_date": date(2026, 6, 10),
                "published_at_local": "2026-06-10 08:00:00",
                "insider_person": "Ignored",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 100.0,
                "insider_avg_price": 10.0,
                "insider_value": 500_000.0,
                "insider_currency": "PLN",
                "insider_venue": "XWAR",
                "source_url": None,
            },
            # Null ISIN -> ignored.
            {
                "report_id": "gpw:noisin",
                "isin": None,
                "signal_type": "insider_tx",
                "pub_date": date(2026, 6, 10),
                "published_at_local": "2026-06-10 08:00:00",
                "insider_person": "No Isin",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 10.0,
                "insider_avg_price": 10.0,
                "insider_value": 100.0,
                "insider_currency": "PLN",
                "insider_venue": "XWAR",
                "source_url": None,
            },
        ]
    )

    out = insider_history.by_isin(reports, day, with_pages={"gpw:1", "gpw:3"}, max_rows=4)
    assert set(out) == {isin}
    s = out[isin]
    assert s["buys"] == 4
    assert s["sells"] == 2
    assert s["buy_pln"] == pytest.approx(70_000.0)
    assert s["sell_pln"] == pytest.approx(30_000.0)
    assert s["net_pln"] == pytest.approx(40_000.0)
    assert s["distinct_buyers"] == 2  # Łukasz Nowak + Anna Kowalska (None ignored)
    assert s["distinct_sellers"] == 2  # Jan Zieliński + Maria Wiśniewska

    rows = s["rows"]
    assert len(rows) == 4
    assert [r["date"] for r in rows] == [
        date(2026, 6, 10),
        date(2026, 6, 1),
        date(2026, 5, 15),
        date(2026, 4, 20),
    ]
    assert rows[0]["slug"] == "gpw-1"
    assert rows[0]["currency"] == "PLN"
    assert rows[0]["price"] == pytest.approx(50.0)
    assert rows[0]["source_url"] == "https://example.com/1"
    assert rows[1]["slug"] is None
    assert rows[1]["currency"] == "PLN"
    assert rows[2]["slug"] == "gpw-3"
    assert rows[2]["currency"] == "EUR"
    assert rows[2]["value"] == pytest.approx(2_000.0)


def test_insider_history_derives_pub_date_and_defaults_currency() -> None:
    day = date(2026, 6, 15)
    reports = pl.DataFrame(
        [
            {
                "report_id": "gpw:10",
                "isin": "PLMIN0000001",
                "signal_type": "insider_tx",
                "published_at_local": "2026-06-12 16:30:00",
                "insider_person": "Adam Nowak",
                "insider_role": "board",
                "insider_side": "buy",
                "insider_volume": 100.0,
                "insider_avg_price": 12.5,
                "insider_value": 1_250.0,
            }
        ]
    )
    out = insider_history.by_isin(reports, day)
    assert set(out) == {"PLMIN0000001"}
    s = out["PLMIN0000001"]
    assert s["buy_pln"] == pytest.approx(1_250.0)
    assert s["net_pln"] == pytest.approx(1_250.0)
    assert s["rows"][0]["date"] == date(2026, 6, 12)
    assert s["rows"][0]["currency"] == "PLN"
    assert s["rows"][0]["venue"] is None
    assert s["rows"][0]["slug"] is None
    assert s["rows"][0]["source_url"] is None


def test_insider_history_empty_returns_empty() -> None:
    assert insider_history.by_isin(pl.DataFrame(), date(2026, 6, 15)) == {}
