"""Data for the site's analysis pages: the market, the screener, and one file per stock.

``build`` reads the work dir (adjusted prices, the market state, signal events, the forecast,
ESEF snapshots) up to the run's session and writes JSON the browser loads:

* ``market.json``: the session calendar since the lake begins (positions every other file
  refers to), its segments, WIG and the other indices, the regime's stress probability, and
  the main market's breadth each session;
* ``screener.json``: one row per listed stock at the last session;
* ``stocks/<ISIN>.json``: one stock's full history, loaded only by its own page.

Every number is computed here; the browser draws, sorts and filters, and recomputes an
indicator only when a reader changes its parameter (``site/static/js/indicators.js`` has the
same formulas as ``ta.py``). Nothing after the run's session is read.

A stock file is columnar. ``pos`` gives the stock's sessions as runs of calendar positions
``[first, count]``; ``o h l c`` are the exchange's own prices and ``adj`` the adjustment
factor's change points ``[row, factor]`` (adjusted price = price × factor, the factor that
``adjusted_prices`` applies for dividends, splits and rights issues); ``tv`` turnover in
thousands of złoty (the volume bars: unlike a share count it survives a split); ``s20 beta
z`` the market state's 20-session σ, Kalman beta to WIG and surprise; ``ev`` the stock's
signal events ``[row, kind, title, page]``, the kind an index into ``kinds``, the title kept
for the latest ``TITLED_EVENTS`` only (the page lists those; older markers keep their link).
"""

from __future__ import annotations

import bisect
import csv
import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import numpy.typing as npt
import polars as pl

from undercurrent import pages as page_text
from undercurrent import risk, sectors, setups, ta, valuation

log = logging.getLogger(__name__)
FloatArray = npt.NDArray[np.float64]

FORMAT = 1
LISTED_WITHIN = 5  # a stock without a session among the last 5 is no longer listed
WINDOWS = (5, 20, 60, 250)  # sessions of the screener's returns against WIG
INSIDER_WINDOW = 20  # sessions of insider buying net of selling
TOP = 8  # movers and surprises on the market page
INDICES = ("WIG", "WIG20", "MWIG40", "SWIG80", "TBSP.INDEX")
FUND_STALE_DAYS = 550  # as pick_features: an annual report older than this is not shown
TITLE_CHARS = 90
TITLED_EVENTS = 60  # the latest events keep their titles; older ones only a kind and link
STAGING = "site_data"
SECTOR_INDEX_CSV = Path(__file__).resolve().parents[2] / "seeds" / "sector_index.csv"
MIN_EXACT_PEERS = 3
PEERS_MAX = 6


@dataclass
class ToolData:
    """What the templates need about the analysis pages (the files are on disk)."""

    day: date
    staging: Path
    stocks: list[dict[str, Any]] = field(default_factory=list)  # every stock with a page
    screener: list[dict[str, Any]] = field(default_factory=list)
    market: dict[str, Any] = field(default_factory=dict)
    risk: dict[str, dict[str, Any]] = field(default_factory=dict)  # risk.profile per ISIN
    valuation: dict[str, dict[str, Any]] = field(default_factory=dict)  # per ISIN, listed GPW
    peers: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # per ISIN, up to 6 peers

    @property
    def slug_by_isin(self) -> dict[str, str]:
        """Each stock's page name."""
        return {s["isin"]: s["slug"] for s in self.stocks}


# --------------------------------------------------------------------------- helpers


def _load_sector_index_map(path: Path | None = None) -> dict[int, str]:
    """Load ``sector_code -> index_name`` from ``seeds/sector_index.csv``."""
    csv_path = SECTOR_INDEX_CSV if path is None else path
    if not csv_path.is_file():
        return {}
    out: dict[int, str] = {}
    with csv_path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            raw_code = (row.get("sector_code") or "").strip()
            index_name = (row.get("index_name") or "").strip().upper()
            if not raw_code or not index_name:
                continue
            try:
                out[int(raw_code)] = index_name
            except ValueError:
                continue
    return out


def _sector_index_key(sector_code: int | None, index_map: dict[int, str]) -> str | None:
    """Short sector index key (e.g. ``"BANKI"``) for ``sector_code``, or None."""
    if sector_code is None:
        return None
    name = index_map.get(int(sector_code))
    return name.removeprefix("WIG-") if name else None


def _map_calendar_markers(markers: list[dict[str, Any]], dates: list[date]) -> list[list[Any]]:
    """Map calendar markers ``{date, kind, label}`` onto chart row indices."""
    if not markers or not dates:
        return []
    out: list[list[Any]] = []
    for m in markers:
        m_date = m.get("date")
        if not isinstance(m_date, date):
            continue
        row = bisect.bisect_right(dates, m_date) - 1
        if 0 <= row < len(dates):
            out.append([row, str(m.get("kind") or ""), str(m.get("label") or "")])
    out.sort(key=lambda item: int(item[0]))
    return out


def _r(x: Any, digits: int = 4) -> float | None:
    """``x`` to ``digits`` significant digits; None when missing (JSON null)."""
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x):
        return None
    return float(f"{x:.{digits}g}")


def _price(x: Any) -> float | None:
    """A price as the exchange prints it: at most 4 decimals."""
    if x is None or not math.isfinite(float(x)):
        return None
    return round(float(x), 4)


def _split_crossed_since(
    ref_day: date | None,
    series: tuple[list[date], FloatArray, npt.NDArray[np.bool_], npt.NDArray[np.int64]] | None,
) -> bool:
    """True when a segment break, quarantine, or large factor jump occurred after ``ref_day``."""
    if ref_day is None or series is None:
        return False
    dates, f, quar, seg_at_pos = series
    j = bisect.bisect_right(dates, ref_day) - 1
    if j < 0 or not len(f):
        return False
    return bool(
        seg_at_pos[j] != seg_at_pos[-1]
        or bool(quar[j + 1 :].any())
        or (f[j] > 0 and f[-1] > 0 and abs(math.log(f[-1] / f[j])) > math.log(1.35))
    )


def _sanitize_stale_gpw(
    g: dict[str, Any] | None,
    day: date,
    series: tuple[list[date], FloatArray, npt.NDArray[np.bool_], npt.NDArray[np.int64]] | None,
) -> dict[str, Any] | None:
    """Drop stale GPW share counts if a split or quarantined jump followed ``g['trade_date']``."""
    if g is None or series is None:
        return g
    g_day = g.get("trade_date")
    if not isinstance(g_day, date) or g_day >= day:
        return g
    if _split_crossed_since(g_day, series):
        return {**g, "shares": None, "market_value_pln": None}
    return g


def _split_adjusted_ey(
    fu: dict[str, Any] | None,
    dates: list[date],
    c: FloatArray,
    adj: FloatArray,
    quar: npt.NDArray[np.bool_],
    seg_at_pos: npt.NDArray[np.int64],
) -> float | None:
    """Annual report EPS over today's close, split-adjusted since fiscal year end."""
    if fu is None or fu.get("eps_pln") is None or not len(c) or not (c[-1] > 0):
        return None
    eps = float(fu["eps_pln"])
    j_fy = bisect.bisect_right(dates, fu["fiscal_year_end"]) - 1
    ratio = 1.0
    if j_fy >= 0:
        if bool(quar[j_fy + 1 :].any()) or seg_at_pos[j_fy] != seg_at_pos[-1]:
            return None
        if (
            math.isfinite(adj[j_fy])
            and math.isfinite(c[j_fy])
            and c[j_fy] > 0
            and math.isfinite(adj[-1])
            and adj[-1] > 0
        ):
            ratio = (adj[j_fy] / c[j_fy]) / (adj[-1] / c[-1])
    return _r(eps * ratio / c[-1])


def _add_valuation(
    tool: ToolData,
    closes: dict[str, float],
    facts: pl.DataFrame | None,
    gpw: pl.DataFrame | None,
    day: date,
    price_factors: dict[
        str, tuple[list[date], FloatArray, npt.NDArray[np.bool_], npt.NDArray[np.int64]]
    ]
    | None = None,
    sector_index_map: dict[int, str] | None = None,
    closes_nc: dict[str, float] | None = None,
) -> None:
    """Valuation of listed main-market stocks, and standalone PLN valuation for NewConnect.

    Into the screener rows, ``tool.valuation`` and ``tool.peers``. Percentile pools
    (``valuation.percentiles``) and peer groups (``_build_peers``) remain strictly scoped to
    GPW main-market stocks.
    """
    from undercurrent import esef

    index_map = _load_sector_index_map() if sector_index_map is None else sector_index_map
    reports: dict[str, list[dict[str, Any]]] = {}
    if facts is not None and facts.height:
        for st in esef.statements(facts):
            reports.setdefault(st["isin"], []).append(st)
    table = {r["isin"]: r for r in gpw.iter_rows(named=True)} if gpw is not None else {}
    rows: list[dict[str, Any]] = []
    for isin, close in closes.items():
        rep = valuation.report_on(reports.get(isin, []), day)
        if rep is not None and rep["currency"] != "PLN":
            rep = None  # a report in euros against a price in złoty: not without FX rates
        last = valuation.last_report(reports.get(isin, []), day)
        g = _sanitize_stale_gpw(
            table.get(isin), day, price_factors.get(isin) if price_factors else None
        )
        y = valuation.yields(close, g, rep)
        rows.append(
            {
                "isin": isin,
                "sector_code": g["sector_code"] if g else None,
                "sector": g["sector"] if g else None,
                "gpw": g,
                "report": rep,
                "last": last,
                **y,
            }
        )
    valuation.percentiles(rows)
    screener = {r["isin"]: r for r in tool.screener}
    for r in rows:
        rep, g = r["report"], r["gpw"]
        f = valuation.piotroski(rep["cur"], rep["prev"]) if rep else None
        z = (
            None
            if rep is None or valuation.is_financial(r["sector"])
            else valuation.altman(rep["cur"], r["market_cap"])
        )
        dcf = {
            f"{rate:.2f}": valuation.implied_growth(r["fcf"], r["market_cap"], rate)
            for rate in valuation.DISCOUNT_RATES
        }
        detail = {
            k: r.get(k)
            for k in (
                "market_cap", "shares", "shares_source", "sector", "sector_code", "peer_group",
                "ep", "bp", "fcf", "fcf_yield", "ebit_yield", "dividend_yield", "value_score",
                "value_score_pct",
                *(f"{k}_pct" for k in valuation.YIELD_KEYS),
            )
        }  # fmt: skip
        detail |= {
            "pe": 1 / r["ep"] if r.get("ep") and r["ep"] > 0 else None,
            "pbv": 1 / r["bp"] if r.get("bp") and r["bp"] > 0 else None,
            "fscore": f,
            "altman": z,
            "dcf": dcf if any(x is not None for x in dcf.values()) else None,
            "fiscal_year_end": rep["fiscal_year_end"] if rep else None,
            "report_known_at": rep["known_at"] if rep else None,
            "gpw_report_date": g["report_date"] if g else None,
            # the last report however old, for its own scores only (not against today's price)
            "stale": None
            if rep is not None or r["last"] is None
            else {
                "fiscal_year_end": r["last"]["fiscal_year_end"],
                "fscore": valuation.piotroski(r["last"]["cur"], r["last"]["prev"]),
            },
            "gpw_day": g["trade_date"] if g else None,
        }
        tool.valuation[r["isin"]] = detail
        row = screener.get(r["isin"])
        if row is None:
            continue
        raw_code = detail["sector_code"]
        sector_code = int(raw_code) if raw_code is not None else None
        idx_key = _sector_index_key(sector_code, index_map)
        row |= {
            "sector": detail["sector"],
            "sector_group": valuation.sector_group(detail["sector"]),
            "sector_code": sector_code,
            "sector_index": idx_key,
            "mcap": _r(detail["market_cap"]),
            "pe": _r(detail["pe"], 3),
            "pbv": _r(detail["pbv"], 3),
            "dy": _r(detail["dividend_yield"], 3),
            "fcfy": _r(detail["fcf_yield"], 3),
            "value": _r(detail["value_score_pct"], 3),
            "fscore": f["score"] if f and f["seen"] >= valuation.QUALITY_SEEN else None,
            "altman": _r(z["z"], 3) if z else None,
        }
        if (detail["value_score_pct"] or 0.0) >= valuation.CHEAP:
            row["presets"].append("cheap")
        if f and f["seen"] >= valuation.QUALITY_SEEN and f["score"] >= valuation.QUALITY:
            row["presets"].append("quality")
        if z and z["zone"] == "distress":
            row["presets"].append("distress")

    _build_peers(tool, rows, screener)

    # NewConnect standalone valuation: never mixed into GPW percentile pools or peer groups.
    if not closes_nc:
        return
    for isin, close in closes_nc.items():
        if isin in tool.valuation:
            continue
        rep = valuation.report_on(reports.get(isin, []), day)
        if rep is None or rep["currency"] != "PLN":
            continue
        series = price_factors.get(isin) if price_factors else None
        g = _sanitize_stale_gpw(table.get(isin), day, series)
        y = valuation.yields(close, g, rep)
        # Report-based share counts are pre-split if a split/quarantined jump followed FY end.
        if y.get("shares_source") == "report" and _split_crossed_since(
            rep["fiscal_year_end"], series
        ):
            y = {
                **y,
                "market_cap": None,
                "shares": None,
                "shares_source": None,
                "ep": None,
                "bp": None,
                "fcf_yield": None,
                "ebit_yield": None,
            }
        sector = g["sector"] if g else None
        raw_code = g["sector_code"] if g else None
        sector_code = int(raw_code) if raw_code is not None else None
        f = valuation.piotroski(rep["cur"], rep["prev"])
        z = (
            None
            if valuation.is_financial(sector)
            else valuation.altman(rep["cur"], y["market_cap"])
        )
        dcf = {
            f"{rate:.2f}": valuation.implied_growth(y["fcf"], y["market_cap"], rate)
            for rate in valuation.DISCOUNT_RATES
        }
        ep_val = y.get("ep")
        bp_val = y.get("bp")
        pe_val = (
            1 / ep_val if ep_val is not None and ep_val > 0 and math.isfinite(1 / ep_val) else None
        )
        pbv_val = (
            1 / bp_val if bp_val is not None and bp_val > 0 and math.isfinite(1 / bp_val) else None
        )
        nc_detail: dict[str, Any] = {
            k: y.get(k)
            for k in (
                "market_cap",
                "shares",
                "shares_source",
                "ep",
                "bp",
                "fcf",
                "fcf_yield",
                "ebit_yield",
                "dividend_yield",
            )
        }
        nc_detail |= {
            "sector": sector,
            "sector_code": sector_code,
            "peer_group": None,
            "value_score": None,
            "value_score_pct": None,
            **{f"{k}_pct": None for k in valuation.YIELD_KEYS},
            "pe": pe_val,
            "pbv": pbv_val,
            "fscore": f,
            "altman": z,
            "dcf": dcf if any(x is not None for x in dcf.values()) else None,
            "fiscal_year_end": rep["fiscal_year_end"],
            "report_known_at": rep["known_at"],
            "gpw_report_date": g["report_date"] if g else None,
            "stale": None,
            "gpw_day": g["trade_date"] if g else None,
            "is_nc": True,
        }
        tool.valuation[isin] = nc_detail
        row = screener.get(isin)
        if row is None:
            continue
        idx_key = _sector_index_key(sector_code, index_map)
        row |= {
            "sector": sector,
            "sector_group": valuation.sector_group(sector),
            "sector_code": sector_code,
            "sector_index": idx_key,
            "mcap": _r(nc_detail["market_cap"]),
            "pe": _r(nc_detail["pe"], 3),
            "pbv": _r(nc_detail["pbv"], 3),
            "dy": _r(nc_detail["dividend_yield"], 3),
            "fcfy": _r(nc_detail["fcf_yield"], 3),
            "value": None,
            "fscore": f["score"] if f and f["seen"] >= valuation.QUALITY_SEEN else None,
            "altman": _r(z["z"], 3) if z else None,
        }
        if f and f["seen"] >= valuation.QUALITY_SEEN and f["score"] >= valuation.QUALITY:
            row["presets"].append("quality")
        if z and z["zone"] == "distress":
            row["presets"].append("distress")


def _build_peers(
    tool: ToolData,
    rows: list[dict[str, Any]],
    screener: dict[str, dict[str, Any]],
) -> None:
    """Populate ``tool.peers`` with up to ``PEERS_MAX`` listed main-market peers per stock."""
    candidates: list[dict[str, Any]] = []
    for r in rows:
        isin = str(r["isin"])
        row = screener.get(isin)
        if row is None:
            continue
        detail = tool.valuation[isin]
        raw_code = detail["sector_code"]
        sector_code = int(raw_code) if raw_code is not None else None
        s_group = valuation.sector_group(detail["sector"])
        raw_mcap = detail["market_cap"]
        mcap_sort = (
            float(raw_mcap) if raw_mcap is not None and math.isfinite(float(raw_mcap)) else None
        )
        candidates.append(
            {
                "isin": isin,
                "sector_code": sector_code,
                "sector_group": s_group,
                "mcap_sort": mcap_sort,
                "peer": {
                    "isin": isin,
                    "ticker": str(row["ticker"] or ""),
                    "name": str(row["name"] or ""),
                    "slug": str(row["slug"]),
                    "close": row["close"],
                    "x20": row["x20"],
                    "mcap": row["mcap"],
                    "pe": row["pe"],
                    "pbv": row["pbv"],
                    "dy": row["dy"],
                    "fcfy": row["fcfy"],
                    "value": row["value"],
                    "fscore": row["fscore"],
                    "logo": row.get("logo"),
                    "hue": row.get("hue"),
                },
            }
        )
    by_code: dict[int, list[dict[str, Any]]] = {}
    by_group: dict[str, list[dict[str, Any]]] = {}
    for c in candidates:
        if c["sector_code"] is not None:
            by_code.setdefault(c["sector_code"], []).append(c)
        if c["sector_group"] is not None:
            by_group.setdefault(c["sector_group"], []).append(c)
    for c in candidates:
        code = c["sector_code"]
        group = c["sector_group"]
        if code is None and group is None:
            continue
        isin = c["isin"]
        code_peers = (
            [p for p in by_code.get(code, []) if p["isin"] != isin] if code is not None else []
        )
        pool = code_peers
        if len(code_peers) < MIN_EXACT_PEERS and group is not None:
            group_peers = [p for p in by_group.get(group, []) if p["isin"] != isin]
            if len(group_peers) > len(code_peers):
                pool = group_peers
        if not pool:
            continue
        pool.sort(
            key=lambda p: (
                p["mcap_sort"] is None,
                -(p["mcap_sort"] or 0.0),
                str(p["peer"]["ticker"]),
            )
        )
        tool.peers[isin] = [p["peer"] for p in pool[:PEERS_MAX]]


def _risk_json(rk: dict[str, Any] | None) -> dict[str, Any] | None:
    """``risk.profile`` rounded for the page."""
    if rk is None:
        return None
    out = {k: (v if k == "nu" else _r(v)) for k, v in rk.items() if k != "backtest"}
    out["backtest"] = {
        k: (_r(v) if isinstance(v, float) and k.startswith("p") else v)
        for k, v in rk["backtest"].items()
    }
    return out


def _thousands(x: Any) -> float | None:
    """Turnover in thousands of złoty: whole thousands, two digits below ten thousand."""
    if x is None or not math.isfinite(float(x)):
        return None
    k = float(x) / 1000
    return float(round(k)) if k >= 10 else _r(k, 2)


def _runs(pos: npt.NDArray[np.int64]) -> list[list[int]]:
    """Calendar positions as runs ``[first, count]``."""
    out: list[list[int]] = []
    for p in pos.tolist():
        if out and out[-1][0] + out[-1][1] == p:
            out[-1][1] += 1
        else:
            out.append([p, 1])
    return out


def _change_points(f: FloatArray) -> list[list[float]]:
    """``[row, value]`` wherever the (rounded) factor changes, starting at row 0."""
    out: list[list[float]] = []
    for i, x in enumerate(f.tolist()):
        v = _r(x, 7)
        v = 1.0 if v is None else v
        if not out or out[-1][1] != v:
            out.append([i, v])
    return out


def slugify(ticker: str | None, isin: str, taken: set[str]) -> str:
    """A stock page's file name: its ticker in lower case, the ISIN when that is taken."""
    base = re.sub(r"[^a-z0-9]+", "-", (ticker or "").lower()).strip("-") or isin.lower()
    slug = base if base not in taken else f"{base}-{isin.lower()}"
    taken.add(slug)
    return slug


def _excess(
    adj: FloatArray,
    pos: npt.NDArray[np.int64],
    wig: FloatArray,
    seg: npt.NDArray[np.int64],
    k: int,
    quar: npt.NDArray[np.bool_] | None = None,
) -> float | None:
    """Stock minus WIG, compounded, over the last ``k`` calendar sessions (same segment)."""
    p = int(pos[-1])
    q = p - k
    if q < 0 or seg[q] != seg[p] or not (math.isfinite(wig[p]) and math.isfinite(wig[q])):
        return None
    j = int(np.searchsorted(pos, q, side="right")) - 1  # the stock's last close at or before q
    if j < 0 or seg[pos[j]] != seg[p]:
        return None
    if quar is not None and bool(quar[j + 1 :].any()):
        return None
    return float(adj[-1] / adj[j] - wig[p] / wig[q])


# --------------------------------------------------------------------------- reading


def _read(work: Path, day: date) -> dict[str, Any]:
    from undercurrent.transform import duckdb_path

    con = duckdb.connect(str(duckdb_path(work)))  # as every other reader: one config per process
    try:
        cal = con.sql(
            "select trade_date, after_hole from sessions where trade_date <= ? order by 1",
            params=[day],
        ).pl()
        ap_cols = {
            r[0]
            for r in con.sql(
                "select column_name from information_schema.columns "
                "where table_name = 'adjusted_prices'"
            ).fetchall()
        }
        q_expr = (
            "coalesce(a.quarantined, false) as quarantined"
            if "quarantined" in ap_cols
            else "false as quarantined"
        )
        prices = con.sql(
            "select a.isin, a.trade_date, a.market, a.ticker, a.short_name, a.close, a.adj_close, "
            f"a.adj_ret, a.volume, a.value_pln, {q_expr}, p.open, p.high, p.low "
            "from adjusted_prices a left join prices_daily p using (isin, trade_date) "
            "where a.trade_date <= ? order by a.isin, a.trade_date",
            params=[day],
        ).pl()
        indices = con.sql(
            "select name, trade_date, close from index_returns where trade_date <= ?",
            params=[day],
        ).pl()
        sector_idx = con.sql(
            "select name, trade_date, close from bronze_indices_gpw "
            "where upper(name) like 'WIG-%' and trade_date <= ? "
            "qualify row_number() over "
            "(partition by upper(name), trade_date order by ingested_at desc) = 1",
            params=[day],
        ).pl()
        ev_cols = {
            r[0]
            for r in con.sql(
                "select column_name from information_schema.columns where table_name = 'events'"
            ).fetchall()
        }
        ccy_expr = (
            "insider_currency"
            if "insider_currency" in ev_cols
            else "cast(null as varchar) as insider_currency"
        )
        events = con.sql(
            f"select report_id, isin, event_date, signal_type, subtype, insider_side, "
            f"insider_value, {ccy_expr}, title from events "
            "where isin is not null and event_date is not null and event_date <= ? "
            "order by isin, event_date, report_id",
            params=[day],
        ).pl()
        names = con.sql(
            "select isin, arg_max(issuer_name, known_at) as name from reports "
            "where isin is not null and issuer_name is not null group by isin"
        ).pl()
        tables = {
            r[0] for r in con.sql("select table_name from information_schema.tables").fetchall()
        }
        facts = con.sql("select * from fundamentals").pl() if "fundamentals" in tables else None
    finally:
        con.close()
    state_path = work / "gold" / "market_state.parquet"
    state = None
    if state_path.exists():
        avail = set(pl.scan_parquet(state_path).collect_schema().names())
        cols = ["isin", "trade_date", "sigma", "sigma_20", "beta_wig", "surprise", "regime_stress"]
        cols += ["liquidity_tier", "median_turnover", "cost", "signal_effect"]
        if "beta_tbsp" in avail:
            cols.append("beta_tbsp")
        state = (
            pl.scan_parquet(state_path).select(cols).filter(pl.col("trade_date") <= day).collect()
        )
    return {
        "cal": cal,
        "prices": prices,
        "indices": indices,
        "sectors": sector_idx,
        "events": events,
        "names": names,
        "facts": facts,
        "state": state,
    }


def _fundamentals(facts: pl.DataFrame | None, day: date) -> dict[str, dict[str, Any]]:
    """The latest ESEF snapshot known by the run, per ISIN, while it is fresh."""
    if facts is None or not facts.height:
        return {}
    from undercurrent import esef
    from undercurrent.study import as_of_for

    snaps = esef.snapshots(facts).filter(pl.col("known_at") <= as_of_for(day))
    out: dict[str, dict[str, Any]] = {}
    for r in snaps.sort("known_at").iter_rows(named=True):
        out[r["isin"]] = r
    return {k: v for k, v in out.items() if (day - v["fiscal_year_end"]).days <= FUND_STALE_DAYS}


def _event_kind(r: dict[str, Any]) -> str:
    from undercurrent.study import signal_key

    return signal_key(r["signal_type"], r["subtype"], r["insider_side"])


# --------------------------------------------------------------------------- build


class _Breadth:
    """Main-market breadth per calendar session: counts of stocks, summed stock by stock."""

    KEYS = (
        "adv",
        "dec",
        "with_ret",
        "above50",
        "n50",
        "above200",
        "n200",
        "new_hi",
        "new_lo",
        "n_year",
    )

    def __init__(self, n: int) -> None:
        self.counts = {k: np.zeros(n, dtype=np.int64) for k in self.KEYS}

    def add(
        self,
        pos: npt.NDArray[np.int64],
        ret: FloatArray,
        c: FloatArray,
        ind: dict[str, FloatArray],
    ) -> None:
        k = self.counts
        ok = np.isfinite(ret)
        np.add.at(k["with_ret"], pos[ok], 1)
        np.add.at(k["adv"], pos[ok & (ret > 0)], 1)
        np.add.at(k["dec"], pos[ok & (ret < 0)], 1)
        for sma, above, cnt in (("sma50", "above50", "n50"), ("sma200", "above200", "n200")):
            m = np.isfinite(ind[sma])
            np.add.at(k[cnt], pos[m], 1)
            np.add.at(k[above], pos[m & (c > ind[sma])], 1)
        m = np.isfinite(ind["hi52"])
        np.add.at(k["n_year"], pos[m], 1)
        np.add.at(k["new_hi"], pos[m & (ind["h"] >= ind["hi52"])], 1)
        np.add.at(k["new_lo"], pos[m & (ind["l"] <= ind["lo52"])], 1)


def _indicators(
    o: FloatArray, h: FloatArray, lo: FloatArray, c: FloatArray, seg: npt.NDArray[np.int64]
) -> dict[str, FloatArray]:
    hh, ll = ta.fill_range(h, lo, c)
    hi52, lo52 = ta.high_low(hh, ll, seg)
    return {
        "h": hh,
        "l": ll,
        "sma50": ta.sma(c, 50, seg),
        "sma200": ta.sma(c, 200, seg),
        "rsi": ta.rsi(c, ta.RSI_N, seg),
        "atr": ta.atr(hh, ll, c, ta.ATR_N, seg),
        "hi52": hi52,
        "lo52": lo52,
    }


def build(
    work: Path,
    day: date,
    *,
    pages: set[str] | None = None,
    forecast: dict[str, dict[str, Any]] | None = None,
    indicators: pl.DataFrame | None = None,
    logos: dict[str, str] | None = None,
    upcoming_ex_isins: set[str] | None = None,
    calendar_markers: dict[str, list[dict[str, Any]]] | None = None,
) -> ToolData:
    """Write the analysis pages' JSON into ``work/site_data`` and return what pages need.

    ``pages``: report IDs that have an event page (their markers link to it); ``forecast``:
    the forecast per ISIN (``publish._forecast_rows``); ``indicators``: GPW's latest
    indicators per ISIN (``indicators.latest``) for the valuation; ``logos``: each ISIN's
    icon file under the site's ``logos/`` (``logos.read_logos``); ``upcoming_ex_isins``:
    ISINs with an upcoming ex-dividend date (tagged with preset ``"div_soon"``);
    ``calendar_markers``: per-ISIN list of ``{date, kind, label}`` chart markers.
    """
    pages = pages or set()
    forecast = forecast or {}
    logos = logos or {}
    upcoming_ex_isins = upcoming_ex_isins or set()
    calendar_markers = calendar_markers or {}
    sector_index_map = _load_sector_index_map()
    sector_code_by_isin: dict[str, int] = {}
    if indicators is not None and indicators.height and "sector_code" in indicators.columns:
        for ind_row in indicators.select("isin", "sector_code").iter_rows(named=True):
            sc = ind_row["sector_code"]
            if ind_row["isin"] is not None and sc is not None:
                sector_code_by_isin[str(ind_row["isin"])] = int(sc)
    src = _read(work, day)
    staging = work / STAGING
    stocks_dir = staging / "stocks"
    stocks_dir.mkdir(parents=True, exist_ok=True)
    for old in stocks_dir.glob("*.json"):
        old.unlink()

    cal_df: pl.DataFrame = src["cal"]
    cal: list[date] = cal_df["trade_date"].to_list()
    idx = {d: i for i, d in enumerate(cal)}
    seg = np.cumsum(cal_df["after_hole"].fill_null(False).cast(pl.Int64).to_numpy())
    n_cal = len(cal)
    tool = ToolData(day=day, staging=staging)
    if not n_cal:
        return tool

    idx_close: dict[str, FloatArray] = {}
    for (name,), g in src["indices"].group_by(["name"]):
        a = np.full(n_cal, np.nan)
        for d, v in zip(g["trade_date"].to_list(), g["close"].to_list(), strict=True):
            if d in idx and v is not None:
                a[idx[d]] = v
        idx_close[str(name)] = a
    wig = idx_close.get("WIG", np.full(n_cal, np.nan))

    state_by: dict[str, pl.DataFrame] = {}
    regime = np.full(n_cal, np.nan)
    if src["state"] is not None and src["state"].height:
        st: pl.DataFrame = src["state"]
        reg = st.group_by("trade_date").agg(pl.col("regime_stress").drop_nulls().first())
        for d, v in zip(reg["trade_date"].to_list(), reg["regime_stress"].to_list(), strict=True):
            if d in idx and v is not None:
                regime[idx[d]] = v
        state_by = {str(k[0]): v for k, v in st.partition_by("isin", as_dict=True).items()}

    ev_by: dict[str, pl.DataFrame] = {
        str(k[0]): v for k, v in src["events"].partition_by("isin", as_dict=True).items()
    }
    names = dict(zip(src["names"]["isin"].to_list(), src["names"]["name"].to_list(), strict=True))
    fund = _fundamentals(src["facts"], day)
    val_in: dict[str, float] = {}  # listed main-market stocks: last close
    val_in_nc: dict[str, float] = {}  # listed NewConnect stocks: last close
    val_factors: dict[
        str, tuple[list[date], FloatArray, npt.NDArray[np.bool_], npt.NDArray[np.int64]]
    ] = {}
    breadth = _Breadth(n_cal)
    taken: set[str] = set()
    last_pos = n_cal - 1

    for (isin,), g in sorted(src["prices"].partition_by("isin", as_dict=True).items()):
        isin = str(isin)
        pos = np.array([idx.get(d, -1) for d in g["trade_date"].to_list()], dtype=np.int64)
        keep = pos >= 0
        if not keep.any():
            continue
        g, pos = g.filter(pl.Series(keep)), pos[keep]
        dates = g["trade_date"].to_list()
        c = g["close"].to_numpy().astype(np.float64)
        f = g["adj_close"].to_numpy().astype(np.float64) / c
        f = np.where(np.isfinite(f) & (f > 0), f, 1.0)
        o = g["open"].fill_null(np.nan).to_numpy().astype(np.float64)
        h = g["high"].fill_null(np.nan).to_numpy().astype(np.float64)
        lo = g["low"].fill_null(np.nan).to_numpy().astype(np.float64)
        adj = c * f
        quar = g["quarantined"].fill_null(False).to_numpy().astype(bool)
        breaks = np.zeros(len(pos), dtype=bool)
        if len(pos) > 1:
            breaks[1:] |= (seg[pos[1:]] != seg[pos[:-1]]) | (
                (pos[1:] - pos[:-1]) > setups.MAX_STOCK_GAP
            )
        breaks |= quar
        sseg = np.cumsum(breaks.astype(np.int64))
        ind = _indicators(o * f, h * f, lo * f, adj, sseg)
        ret = g["adj_ret"].fill_null(np.nan).to_numpy().astype(np.float64)
        market = g["market"][-1]
        is_gpw = g["market"].to_numpy() == "GPW"
        if is_gpw.any():
            breadth.add(
                pos[is_gpw],
                ret[is_gpw],
                adj[is_gpw],
                {k: v[is_gpw] for k, v in ind.items()},
            )

        ticker = g["ticker"][-1] or g["short_name"][-1]
        slug = slugify(ticker, isin, taken)
        listed = int(pos[-1]) >= n_cal - LISTED_WITHIN
        name = names.get(isin) or g["short_name"][-1] or ticker

        stt = state_by.get(isin)
        cols = {
            "s20": np.full(len(pos), np.nan),
            "beta": np.full(len(pos), np.nan),
            "beta_tbsp": np.full(len(pos), np.nan),
            "z": np.full(len(pos), np.nan),
            "sigma": np.full(len(pos), np.nan),
        }
        last_state: dict[str, Any] = {}
        if stt is not None and stt.height:
            row_of = {d: i for i, d in enumerate(dates)}
            tbsp_list = (
                stt["beta_tbsp"].to_list() if "beta_tbsp" in stt.columns else [None] * stt.height
            )
            for d, s1, s20, b, bt, z in zip(
                stt["trade_date"].to_list(),
                stt["sigma"].to_list(),
                stt["sigma_20"].to_list(),
                stt["beta_wig"].to_list(),
                tbsp_list,
                stt["surprise"].to_list(),
                strict=True,
            ):
                i = row_of.get(d)
                if i is not None:
                    cols["sigma"][i] = np.nan if s1 is None else s1
                    cols["s20"][i] = np.nan if s20 is None else s20
                    cols["beta"][i] = np.nan if b is None else b
                    cols["beta_tbsp"][i] = np.nan if bt is None else bt
                    cols["z"][i] = np.nan if z is None else z
            last_state = stt.sort("trade_date").row(-1, named=True)

        evs = ev_by.get(isin)
        ev_rows: list[list[Any]] = []
        last_event: dict[str, Any] | None = None
        insider_net = 0.0
        if evs is not None:
            for r in evs.iter_rows(named=True):
                p = idx.get(r["event_date"])
                if p is None:
                    continue
                row = int(np.searchsorted(pos, p, side="right")) - 1
                if row < 0:
                    continue
                kind = _event_kind(r)
                title = (r["title"] or "")[:TITLE_CHARS]
                page = r["report_id"].replace(":", "-") if r["report_id"] in pages else None
                ev_rows.append([row, kind, title, page])
                last_event = {"date": r["event_date"], "kind": kind}
                if (
                    r["signal_type"] == "insider_tx"
                    and p > last_pos - INSIDER_WINDOW
                    and r["insider_value"] is not None
                    and (r.get("insider_currency") or "PLN").upper() == "PLN"
                ):
                    sign = {"buy": 1.0, "sell": -1.0}.get(r["insider_side"] or "", 0.0)
                    insider_net += sign * float(r["insider_value"])

        kinds = sorted({e[1] for e in ev_rows})
        tv = g["value_pln"].fill_null(0.0).to_numpy().astype(np.float64)
        rk = risk.profile(ret, cols["sigma"], adj, sseg, pos=pos) if listed else None
        if rk is not None:
            tool.risk[isin] = rk
        fc = forecast.get(isin)
        fu = fund.get(isin)
        seg_at_pos = seg[pos]
        ey_adj = _split_adjusted_ey(fu, dates, c, adj, quar, seg_at_pos)
        tier = last_state.get("liquidity_tier")
        meta = {
            "isin": isin,
            "ticker": ticker,
            "name": name,
            "market": market,
            "slug": slug,
            "first": dates[0],
            "last": dates[-1],
            "listed": listed,
            "tier": tier,
            "logo": logos.get(isin),
        }
        if not meta["logo"]:  # a coloured monogram instead
            meta["hue"] = page_text.monogram(ticker)[1]
        tool.stocks.append(meta)

        idx_key = _sector_index_key(sector_code_by_isin.get(isin), sector_index_map)
        cal_rows = _map_calendar_markers(calendar_markers.get(isin, []), dates)
        payload = {
            "format": FORMAT,
            "isin": isin,
            "ticker": ticker,
            "name": name,
            "market": market,
            "sector_index": f"WIG-{idx_key}" if idx_key else None,
            "as_of": day.isoformat(),
            "listed": listed,
            "pos": _runs(pos),
            "o": [_price(x) for x in o.tolist()],
            "h": [_price(x) for x in h.tolist()],
            "l": [_price(x) for x in lo.tolist()],
            "c": [_price(x) for x in c.tolist()],
            "adj": _change_points(f),
            "tv": [_thousands(x) for x in g["value_pln"].to_list()],
            "s20": [_r(x, 2) for x in cols["s20"].tolist()],
            "beta": [_r(x, 2) for x in cols["beta"].tolist()],
            "beta_tbsp": [_r(x, 2) for x in cols["beta_tbsp"].tolist()],
            "z": [_r(x, 2) for x in cols["z"].tolist()],
            "kinds": kinds,
            "ev": [
                [e[0], kinds.index(e[1]), e[2] if k >= len(ev_rows) - TITLED_EVENTS else "", e[3]]
                for k, e in enumerate(ev_rows)
            ],
            "cal": cal_rows,
            "last": {
                "tier": tier,
                "cost": _r(last_state.get("cost")),
                "median_turnover": _r(last_state.get("median_turnover")),
                "signal_effect": _r(last_state.get("signal_effect")),
                "beta_tbsp": _r(last_state.get("beta_tbsp"), 3),
                "forecast": None
                if fc is None
                else {k: _r(fc.get(k)) for k in ("expected", "band_lo", "band_hi")}
                | {"rank": fc.get("rank"), "universe": fc.get("universe")},
                "risk": _risk_json(rk),
                "fund": None
                if fu is None
                else {
                    "fiscal_year_end": fu["fiscal_year_end"].isoformat(),
                    "earnings_yield": ey_adj,
                    "profitability": _r(fu["profitability"]),
                    "asset_growth": _r(fu["asset_growth"]),
                    "accruals": _r(fu["accruals"]),
                },
            },
        }
        (stocks_dir / f"{isin}.json").write_text(
            json.dumps(payload, separators=(",", ":"), allow_nan=False), encoding="utf-8"
        )

        if not listed:
            continue
        p = int(pos[-1])
        day_ret = ret[-1] if p == last_pos and math.isfinite(ret[-1]) else None
        in_state, _ = setups.states(h * f, lo * f, adj, tv, sseg)
        presets = [k for k, v in setups.PRESET_SETUP.items() if v in in_state and in_state[v][-1]]
        if isin in upcoming_ex_isins and "div_soon" not in presets:
            presets.append("div_soon")
        if market == "GPW":
            val_in[isin] = float(c[-1])
            val_factors[isin] = (dates, f, quar, seg_at_pos)
        elif market == "NC":
            val_in_nc[isin] = float(c[-1])
            val_factors[isin] = (dates, f, quar, seg_at_pos)
        rvol = ta.relative(tv, ta.RVOL_N, sseg)[-1]
        adx = ta.adx(ind["h"], ind["l"], adj, ta.ADX_N, sseg)[0][-1]
        tool.screener.append(
            {
                **meta,
                "close": _price(c[-1]),
                "ret": _r(day_ret),
                **{f"x{k}": _r(_excess(adj, pos, wig, seg, k, quar)) for k in WINDOWS},
                "rsi": _r(ind["rsi"][-1], 3),
                "d50": _r(adj[-1] / ind["sma50"][-1] - 1),
                "d200": _r(adj[-1] / ind["sma200"][-1] - 1),
                "dhi": _r(adj[-1] / ind["hi52"][-1] - 1),
                "dlo": _r(adj[-1] / ind["lo52"][-1] - 1),
                "new_hi": bool(np.isfinite(ind["hi52"][-1]) and ind["h"][-1] >= ind["hi52"][-1]),
                "new_lo": bool(np.isfinite(ind["lo52"][-1]) and ind["l"][-1] <= ind["lo52"][-1]),
                "atr": _r(ind["atr"][-1] / adj[-1]),
                "s20": _r(cols["s20"][-1], 3),
                "beta": _r(cols["beta"][-1], 3),
                "beta_tbsp": _r(cols["beta_tbsp"][-1], 3),
                "z": _r(cols["z"][-1], 3) if p == last_pos else None,
                "turnover": _r(last_state.get("median_turnover")),
                "cost": _r(last_state.get("cost")),
                "event": last_event,
                "insider_net": _r(insider_net) if insider_net else None,
                "fc": _r(fc.get("expected")) if fc else None,
                "fc_rank": fc.get("rank") if fc else None,
                "ey": ey_adj,
                "prof": _r(fu["profitability"]) if fu else None,
                "ag": _r(fu["asset_growth"]) if fu else None,
                "acc": _r(fu["accruals"]) if fu else None,
                "presets": presets,
                "rvol": _r(rvol, 3),
                "adx": _r(adx, 3),
                "var95": _r(rk["var95"]) if rk else None,
                "es975": _r(rk["es975"]) if rk else None,
                "dd": _r(rk["drawdown"]) if rk else None,
                "vol_pct": _r(rk["vol_percentile"], 3) if rk else None,
            }
        )

    _add_valuation(
        tool,
        val_in,
        src["facts"],
        indicators,
        day,
        val_factors,
        sector_index_map=sector_index_map,
        closes_nc=val_in_nc,
    )
    tool.market = _market_summary(tool, cal, idx_close, regime, seg)
    sec_closes = sectors.sector_closes(src["sectors"], idx, n_cal)
    tool.market["sectors"] = sectors.rotation(sec_closes, wig, seg)
    series = {
        "format": FORMAT,
        "as_of": day.isoformat(),
        "cal": [d.isoformat() for d in cal],
        "seg": _change_points(seg.astype(np.float64)),
        "index": {k: [_r(x, 7) for x in v.tolist()] for k, v in idx_close.items()},
        "sectors": {f"WIG-{k}": [_r(x, 7) for x in v.tolist()] for k, v in sec_closes.items()},
        "regime": [_r(x, 3) for x in regime.tolist()],
        "breadth": {k: v.tolist() for k, v in breadth.counts.items()},
    }
    (staging / "market.json").write_text(
        json.dumps(series, separators=(",", ":"), allow_nan=False), encoding="utf-8"
    )
    (staging / "screener.json").write_text(
        json.dumps(
            {"format": FORMAT, "as_of": day.isoformat(), "rows": tool.screener},
            separators=(",", ":"),
            allow_nan=False,
            default=str,
        ),
        encoding="utf-8",
    )
    # the header's search: listed stocks first, then those with a page but no recent session
    search = sorted(tool.stocks, key=lambda m: (not m["listed"], m["ticker"] or ""))
    (staging / "search.json").write_text(
        json.dumps(
            {
                "format": FORMAT,
                "rows": [
                    [
                        m["ticker"],
                        page_text.company_name(m["name"]),
                        m["slug"],
                        m.get("logo"),
                        m["market"],
                    ]
                    for m in search
                ],
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    log.info(
        "site data: %d stocks (%d listed), %.1f MB",
        len(tool.stocks),
        len(tool.screener),
        sum(p.stat().st_size for p in staging.rglob("*.json")) / 1e6,
    )
    return tool


def _market_summary(
    tool: ToolData,
    cal: list[date],
    idx_close: dict[str, FloatArray],
    regime: FloatArray,
    seg: npt.NDArray[np.int64],
) -> dict[str, Any]:
    """The market page's figures for the last session."""
    p = len(cal) - 1

    def back(a: FloatArray, k: int) -> float | None:
        q = p - k
        if q < 0 or seg[q] != seg[p] or not (math.isfinite(a[p]) and math.isfinite(a[q])):
            return None
        return float(a[p] / a[q] - 1)

    indices = [
        {
            "name": name,
            "close": _r(idx_close[name][p], 7),
            "r1": back(idx_close[name], 1),
            "r20": back(idx_close[name], 20),
            "r250": back(idx_close[name], 250),
        }
        for name in INDICES
        if name in idx_close
    ]
    rows = [r for r in tool.screener if r["tier"] in ("tradable", "liquid")]
    today = [r for r in rows if r["ret"] is not None]
    up = sorted(today, key=lambda r: -r["ret"])[:TOP]
    down = sorted(today, key=lambda r: r["ret"])[:TOP]
    surprised = sorted([r for r in rows if r["z"] is not None], key=lambda r: -abs(r["z"]))[:TOP]
    gpw = [r for r in tool.screener if r["market"] == "GPW"]
    return {
        "day": cal[p],
        "indices": indices,
        "regime": _r(regime[p], 3) if math.isfinite(regime[p]) else None,
        "regime_20": [_r(x, 3) for x in regime[max(0, p - 59) : p + 1].tolist()],
        "up": up,
        "down": down,
        "surprised": surprised,
        "breadth": {
            "adv": sum(1 for r in gpw if (r["ret"] or 0) > 0),
            "dec": sum(1 for r in gpw if (r["ret"] or 0) < 0),
            "above200": sum(1 for r in gpw if (r["d200"] or -1) > 0),
            "n200": sum(1 for r in gpw if r["d200"] is not None),
            "new_hi": sum(1 for r in gpw if r["new_hi"]),
            "new_lo": sum(1 for r in gpw if r["new_lo"]),
        },
        "listed": len(tool.screener),
    }
