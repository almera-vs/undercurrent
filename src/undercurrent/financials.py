"""Multi-year annual and interim financial histories per stock, point in time.

Reads annual statement facts from DuckDB's ``fundamentals`` table when present (falling back
to :func:`undercurrent.esef.fundamentals_as_of` when DuckDB lacks the table) and interim
(quarterly and half-year) facts from :func:`undercurrent.gpw_importer.native_facts`. Every
input is gated by ``known_at <= study.as_of_for(day)`` so nothing from the future can leak
into a historical build.

For each ISIN a single consistent currency is selected (PLN when available, else the most
common currency), annual rows are built for up to five distinct fiscal years (newest first)
with year-on-year revenue and net profit growth, interim rows for up to six reports (newest
first, consolidated preferred over standalone), and inline SVG sparklines for revenue,
operating profit and net profit.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from undercurrent import esef, gpw_importer, pages, study, transform, valuation

MAX_ANNUAL_YEARS = 5
MAX_QUARTERLY_REPORTS = 6
_ANNUAL_KEYS = (
    "revenue",
    "operating_profit",
    "net_profit",
    "operating_cash_flow",
    "fcf",
    "equity",
    "assets",
    "eps",
)
_QUARTERLY_KEYS = (
    "revenue",
    "operating_profit",
    "net_profit",
    "operating_cash_flow",
    "equity",
)
_TTM_FLOW_KEYS = (
    "revenue",
    "operating_profit",
    "net_profit",
    "operating_cash_flow",
)
_SPARK_KEYS = ("revenue", "operating_profit", "net_profit")


def _finite(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _pick(mapping: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        val = _finite(mapping.get(key))
        if val is not None:
            return val
    return None


def _yoy(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or prev <= 0:
        return None
    return (cur - prev) / prev


def _filter_as_of(df: pl.DataFrame, as_of: datetime) -> pl.DataFrame:
    if df.is_empty() or "known_at" not in df.columns:
        return df
    dtype = df.schema["known_at"]
    col = pl.col("known_at")
    if isinstance(dtype, pl.Datetime) and dtype.time_zone is None:
        col = col.dt.replace_time_zone("UTC").cast(pl.Datetime("us", "UTC"))
    else:
        col = col.cast(pl.Datetime("us", "UTC"))
    ts = pl.lit(as_of).cast(pl.Datetime("us", "UTC"))
    return df.filter(col <= ts)


def _load_annual_facts(data_dir: Path, work_dir: Path, as_of: datetime) -> pl.DataFrame:
    db_path = transform.duckdb_path(work_dir)
    if db_path.exists():
        con = duckdb.connect(str(db_path))
        try:
            tables = {
                str(r[0])
                for r in con.sql("select table_name from information_schema.tables").fetchall()
            }
            if "fundamentals" in tables:
                facts = con.sql("select * from fundamentals").pl()
                return _filter_as_of(facts, as_of)
        finally:
            con.close()
    return esef.fundamentals_as_of(data_dir, as_of)


def _annual_row(
    period_end: date,
    lines: dict[str, float | None],
    *,
    nonstandard_period: bool = False,
) -> dict[str, Any] | None:
    fcf = _finite(valuation.free_cash_flow(lines))
    row: dict[str, Any] = {
        "year": period_end.year,
        "period_end": period_end,
        "revenue": _pick(lines, "revenue", "revenue_contracts"),
        "operating_profit": _pick(lines, "operating_profit"),
        "net_profit": _pick(lines, "net_profit_parent", "net_profit"),
        "operating_cash_flow": _pick(lines, "operating_cash_flow"),
        "fcf": fcf,
        "equity": _pick(lines, "equity_parent", "equity"),
        "assets": _pick(lines, "assets"),
        "eps": _pick(lines, "eps_basic"),
        "rev_yoy": None,
        "net_yoy": None,
        "nonstandard_period": nonstandard_period,
    }
    if all(row[k] is None for k in _ANNUAL_KEYS):
        return None
    return row


def _collect_annual(facts: pl.DataFrame) -> dict[str, dict[str, dict[int, dict[str, Any]]]]:
    """Build ``isin -> currency -> fiscal_year -> annual_row`` from annual facts."""
    if facts.is_empty() or "isin" not in facts.columns or "fiscal_period_end" not in facts.columns:
        return {}
    clean = facts.filter(pl.col("isin").is_not_null() & pl.col("fiscal_period_end").is_not_null())
    if clean.is_empty():
        return {}
    direct: dict[str, dict[str, dict[int, dict[str, Any]]]] = {}
    comparative: dict[str, dict[str, dict[int, tuple[date, dict[str, Any]]]]] = {}
    for (isin_raw, _fy), grp in clean.group_by(["isin", "fiscal_period_end"], maintain_order=True):
        stmts = esef.statements(grp)
        if not stmts:
            continue
        stmt = stmts[-1]
        isin = str(isin_raw)
        cur = str(stmt["currency"])
        fy_end: date = stmt["fiscal_year_end"]
        row = _annual_row(
            fy_end,
            stmt["cur"],
            nonstandard_period=bool(stmt.get("nonstandard_period", False)),
        )
        if row is not None:
            by_year = direct.setdefault(isin, {}).setdefault(cur, {})
            existing = by_year.get(fy_end.year)
            if existing is None or fy_end >= existing["period_end"]:
                by_year[fy_end.year] = row
        prior_end: date | None = stmt.get("prior_year_end")
        if prior_end is not None:
            prev_row = _annual_row(prior_end, stmt["prev"])
            if prev_row is not None:
                comp_by_year = comparative.setdefault(isin, {}).setdefault(cur, {})
                prev_existing = comp_by_year.get(prior_end.year)
                if prev_existing is None or fy_end >= prev_existing[0]:
                    comp_by_year[prior_end.year] = (fy_end, prev_row)
    merged: dict[str, dict[str, dict[int, dict[str, Any]]]] = {}
    for isin in set(direct) | set(comparative):
        ccys = set(direct.get(isin, {})) | set(comparative.get(isin, {}))
        for cur in ccys:
            years = dict(direct.get(isin, {}).get(cur, {}))
            for yr, (_, comp_row) in comparative.get(isin, {}).get(cur, {}).items():
                years.setdefault(yr, comp_row)
            if years:
                merged.setdefault(isin, {})[cur] = years
    return merged


def _interim_label(period_kind: str, period_end: date) -> str:
    if period_kind == "half":
        half = 1 if period_end.month <= 6 else 2
        return f"H{half} {period_end.year}"
    if period_kind == "quarter":
        quarter = (period_end.month - 1) // 3 + 1
        return f"Q{quarter} {period_end.year}"
    return f"{period_end:%Y-%m}"


def _pick_interim_filing(
    by_filing: dict[str, list[dict[str, Any]]], period_end: date, currency: str
) -> list[dict[str, Any]]:
    """Prefer consolidated over standalone for one interim ``period_end``, then latest filing."""

    def is_consolidated(fid: str) -> bool:
        return any(
            gpw_importer.FORMS.get(str(f.get("form") or ""), ("", False))[1] for f in by_filing[fid]
        )

    def assets(fid: str) -> float | None:
        for f in by_filing[fid]:
            if f["concept"] == "assets" and f["period_end"] == period_end and f["unit"] == currency:
                val = _finite(f["value"])
                if val is not None and val > 0:
                    return val
        return None

    def rank(fid: str) -> tuple[bool, bool, datetime, str]:
        recs = by_filing[fid]
        is_half = any(f.get("period_kind") == "half" for f in recs)
        latest: datetime = max(f["known_at"] for f in recs)
        return is_consolidated(fid), is_half, latest, fid

    candidates = list(by_filing)
    consol = [fid for fid in candidates if is_consolidated(fid)]
    if consol:
        candidates = consol
    else:
        with_assets = {fid: a for fid in candidates if (a := assets(fid)) is not None}
        if with_assets:
            largest = max(with_assets.values())
            candidates = [fid for fid, a in with_assets.items() if a * esef.SCOPE_RATIO >= largest]
    return by_filing[max(candidates, key=rank)]


def _collect_interim(facts: pl.DataFrame) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Build ``isin -> currency -> list[quarterly_row]`` (newest first) from interim facts."""
    if facts.is_empty():
        return {}
    clean = facts.filter(
        pl.col("isin").is_not_null()
        & pl.col("period_end").is_not_null()
        & pl.col("unit").is_not_null()
        & ~pl.col("unit").str.contains("/")
        & (pl.col("unit") != "xbrli:shares")
    )
    if clean.is_empty():
        return {}
    grouped: dict[tuple[str, str, date], dict[str, list[dict[str, Any]]]] = {}
    for r in clean.iter_rows(named=True):
        key = (str(r["isin"]), str(r["unit"]), r["period_end"])
        grouped.setdefault(key, {}).setdefault(str(r["filing_id"]), []).append(r)

    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for (isin, cur, period_end), by_filing in grouped.items():
        chosen = _pick_interim_filing(by_filing, period_end, cur)
        vals: dict[str, float | None] = {}
        flow_starts: set[date] = set()
        period_kind = "quarter"
        for f in chosen:
            if f.get("period_kind") in ("quarter", "half"):
                period_kind = str(f["period_kind"])
            if f["period_end"] != period_end or f["unit"] != cur:
                continue
            concept = str(f["concept"])
            if concept not in vals:
                vals[concept] = _finite(f["value"])
                ps = f.get("period_start")
                if isinstance(ps, date) and concept in (
                    "revenue",
                    "revenue_contracts",
                    "operating_profit",
                    "net_profit_parent",
                    "net_profit",
                    "operating_cash_flow",
                ):
                    flow_starts.add(ps)
        period_start = next(iter(flow_starts)) if len(flow_starts) == 1 else None
        row: dict[str, Any] = {
            "label": _interim_label(period_kind, period_end),
            "period_start": period_start,
            "period_end": period_end,
            "period_kind": period_kind,
            "revenue": _pick(vals, "revenue", "revenue_contracts"),
            "operating_profit": _pick(vals, "operating_profit"),
            "net_profit": _pick(vals, "net_profit_parent", "net_profit"),
            "operating_cash_flow": _pick(vals, "operating_cash_flow"),
            "equity": _pick(vals, "equity_parent", "equity"),
        }
        if all(row[k] is None for k in _QUARTERLY_KEYS):
            continue
        out.setdefault(isin, {}).setdefault(cur, []).append(row)

    for by_ccy in out.values():
        for rows in by_ccy.values():
            rows.sort(key=lambda r: r["period_end"], reverse=True)
    return out


def _select_currency(
    annual_by_ccy: dict[str, dict[int, dict[str, Any]]],
    interim_by_ccy: dict[str, list[dict[str, Any]]],
) -> str | None:
    counts: dict[str, int] = {}
    for ccy, years in annual_by_ccy.items():
        counts[ccy] = counts.get(ccy, 0) + len(years)
    for ccy, rows in interim_by_ccy.items():
        counts[ccy] = counts.get(ccy, 0) + len(rows)
    if not counts:
        return None
    if "PLN" in counts:
        return "PLN"
    return min(counts, key=lambda c: (-counts[c], c))


def _compute_ttm(
    years_map: dict[int, dict[str, Any]],
    interim_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Compute Trailing Twelve Months when mathematically valid, else ``None``.

    Method A (``ytd_diff``, preferred): ``Annual + Latest_YTD - Prior_YTD`` for flow metrics
    when a standard annual report exists alongside a newer cumulative YTD interim starting at
    the next fiscal year and its matching prior-year YTD interim (±10 days).

    Method B (``4q_sum``, fallback): sum of 4 consecutive non-overlapping standalone quarterly
    filings (75–105 days each, 350–380 days total span).

    Balance-sheet ``equity`` is always taken as a point-in-time figure from the newest interim
    and is never summed.
    """
    # Method A: cumulative YTD difference anchored to the latest standard annual report
    if years_map:
        latest_ann = max(years_map.values(), key=lambda r: r["period_end"])
        if not latest_ann.get("nonstandard_period", False):
            ann_end: date = latest_ann["period_end"]
            next_fy_start = ann_end + timedelta(days=1)
            for cur_ytd in interim_rows:
                cur_start = cur_ytd.get("period_start")
                cur_end: date = cur_ytd["period_end"]
                if (
                    cur_ytd.get("period_kind") not in ("quarter", "half")
                    or cur_end <= ann_end
                    or not isinstance(cur_start, date)
                ):
                    continue
                if abs((cur_start - next_fy_start).days) > 3:
                    continue
                dur = (cur_end - cur_start).days
                if not (80 <= dur <= 280):
                    continue
                prev_ytd: dict[str, Any] | None = None
                for cand in interim_rows:
                    cand_start = cand.get("period_start")
                    cand_end: date = cand["period_end"]
                    if not isinstance(cand_start, date) or cand_end > ann_end:
                        continue
                    cand_dur = (cand_end - cand_start).days
                    if abs((cur_end - cand_end).days - 365) <= 10 and abs(dur - cand_dur) <= 10:
                        prev_ytd = cand
                        break
                if prev_ytd is None:
                    continue
                flows: dict[str, float | None] = {}
                for k in _TTM_FLOW_KEYS:
                    a_val = _finite(latest_ann.get(k))
                    c_val = _finite(cur_ytd.get(k))
                    p_val = _finite(prev_ytd.get(k))
                    flows[k] = (
                        a_val + c_val - p_val
                        if a_val is not None and c_val is not None and p_val is not None
                        else None
                    )
                if any(v is not None for v in flows.values()):
                    return {
                        "label": f"TTM ({cur_ytd['label']})",
                        "as_of": cur_end,
                        "method": "ytd_diff",
                        **flows,
                        "equity": _finite(cur_ytd.get("equity")),
                    }

    # Method B: 4 consecutive non-overlapping standalone quarters newer than latest annual FY
    latest_ann_end: date | None = (
        max(r["period_end"] for r in years_map.values()) if years_map else None
    )
    standalone: list[dict[str, Any]] = []
    for row in interim_rows:
        ps = row.get("period_start")
        pe: date = row["period_end"]
        if not isinstance(ps, date):
            continue
        if 75 <= (pe - ps).days <= 105:
            standalone.append(row)
    standalone.sort(key=lambda r: r["period_end"], reverse=True)
    for i in range(len(standalone) - 3):
        win = standalone[i : i + 4]
        if latest_ann_end is not None and win[0]["period_end"] <= latest_ann_end:
            continue
        contiguous = all(
            1 <= (win[j]["period_start"] - win[j + 1]["period_end"]).days <= 5 for j in range(3)
        )
        if not contiguous:
            continue
        total_span = (win[0]["period_end"] - win[3]["period_start"]).days
        if not (350 <= total_span <= 380):
            continue
        flows = {}
        for k in _TTM_FLOW_KEYS:
            vals = [_finite(q.get(k)) for q in win]
            flows[k] = (
                sum(v for v in vals if v is not None) if all(v is not None for v in vals) else None
            )
        if any(v is not None for v in flows.values()):
            return {
                "label": f"TTM ({win[0]['label']})",
                "as_of": win[0]["period_end"],
                "method": "4q_sum",
                **flows,
                "equity": _finite(win[0].get("equity")),
            }
    return None


def by_isin(data_dir: Path, work_dir: Path, day: date) -> dict[str, dict[str, Any]]:
    """Build multi-year annual and interim financial histories per ISIN as of ``day``.

    Reads annual facts from ``work_dir/undercurrent.duckdb`` (table ``fundamentals``) when
    available, falling back to :func:`undercurrent.esef.fundamentals_as_of`, and reads
    half-year and quarterly facts via :func:`undercurrent.gpw_importer.native_facts`.
    """
    as_of = study.as_of_for(day)
    annual_facts = _load_annual_facts(data_dir, work_dir, as_of)
    interim_facts = gpw_importer.native_facts(data_dir, as_of, kinds=("half", "quarter"))

    annual_all = _collect_annual(annual_facts)
    interim_all = _collect_interim(interim_facts)

    result: dict[str, dict[str, Any]] = {}
    for isin in sorted(set(annual_all) | set(interim_all)):
        ann_by_ccy = annual_all.get(isin, {})
        int_by_ccy = interim_all.get(isin, {})
        currency = _select_currency(ann_by_ccy, int_by_ccy)
        if currency is None:
            continue

        years_map = ann_by_ccy.get(currency, {})
        annual_rows: list[dict[str, Any]] = []
        for yr in sorted(years_map, reverse=True)[:MAX_ANNUAL_YEARS]:
            base = dict(years_map[yr])
            prior = years_map.get(yr - 1)
            base["rev_yoy"] = _yoy(base["revenue"], prior["revenue"] if prior else None)
            base["net_yoy"] = _yoy(base["net_profit"], prior["net_profit"] if prior else None)
            annual_rows.append(base)

        all_interim = int_by_ccy.get(currency, [])
        quarterly_rows = all_interim[:MAX_QUARTERLY_REPORTS]
        if not annual_rows and not quarterly_rows:
            continue

        chron = list(reversed(annual_rows))
        sparks = {
            k: pages.spark_svg(
                [float(r[k]) for r in chron if r[k] is not None and math.isfinite(r[k])]
            )
            for k in _SPARK_KEYS
        }
        result[isin] = {
            "currency": currency,
            "annual": annual_rows,
            "quarterly": quarterly_rows,
            "ttm": _compute_ttm(years_map, all_interim),
            "sparks": sparks,
        }
    return result
