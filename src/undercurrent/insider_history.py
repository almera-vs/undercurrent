"""Recent Art. 19 MAR insider transaction histories per stock.

Aggregates insider buys and sells over a rolling window ending on ``day`` from the
``reports`` DataFrame. Monetary totals (``buy_pln``, ``sell_pln``, ``net_pln``) include
only transactions denominated in PLN so foreign-currency filings (EUR, USD, etc.) never
contaminate PLN sums.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

import polars as pl

from undercurrent.classify import normalize


def _finite(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _currency(raw: Any) -> str:
    if raw is None:
        return "PLN"
    cleaned = str(raw).strip().upper()
    return cleaned or "PLN"


def _with_pub_date(df: pl.DataFrame) -> pl.DataFrame | None:
    if "pub_date" in df.columns:
        dtype = df.schema["pub_date"]
        if dtype == pl.Date:
            return df
        if dtype == pl.Null:
            return df.with_columns(pl.col("pub_date").cast(pl.Date))
        if isinstance(dtype, pl.Datetime):
            return df.with_columns(pl.col("pub_date").dt.date().alias("pub_date"))
        return df.with_columns(pl.col("pub_date").str.slice(0, 10).str.to_date().alias("pub_date"))
    if "published_at_local" in df.columns:
        dtype = df.schema["published_at_local"]
        if dtype == pl.Null:
            return df.with_columns(pl.col("published_at_local").cast(pl.Date).alias("pub_date"))
        if isinstance(dtype, pl.Datetime):
            return df.with_columns(pl.col("published_at_local").dt.date().alias("pub_date"))
        return df.with_columns(
            pl.col("published_at_local").str.slice(0, 10).str.to_date().alias("pub_date")
        )
    return None


def by_isin(
    reports: pl.DataFrame,
    day: date,
    *,
    with_pages: set[str] | None = None,
    window_days: int = 365,
    max_rows: int = 12,
) -> dict[str, dict[str, Any]]:
    """Build rolling insider transaction summaries and recent rows per ISIN.

    Reads ``signal_type == "insider_tx"`` rows with a non-null ``isin`` published in
    ``[day - timedelta(days=window_days), day]``. PLN totals sum only finite values whose
    currency is PLN (default when ``insider_currency`` is absent or null).
    """
    if reports.is_empty() or "signal_type" not in reports.columns or "isin" not in reports.columns:
        return {}
    with_dates = _with_pub_date(reports)
    if with_dates is None:
        return {}
    since = day - timedelta(days=window_days)
    ins = with_dates.filter(
        (pl.col("signal_type") == "insider_tx")
        & pl.col("isin").is_not_null()
        & (pl.col("isin").cast(pl.String).str.len_chars() > 0)
        & pl.col("pub_date").is_not_null()
        & (pl.col("pub_date") >= since)
        & (pl.col("pub_date") <= day)
    )
    if ins.is_empty():
        return {}

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in ins.iter_rows(named=True):
        grouped.setdefault(str(r["isin"]), []).append(r)

    out: dict[str, dict[str, Any]] = {}
    for isin in sorted(grouped):
        recs = grouped[isin]
        recs.sort(
            key=lambda r: (
                r["pub_date"],
                str(r.get("published_at_local") or ""),
                str(r.get("report_id") or ""),
            ),
            reverse=True,
        )
        buys = 0
        sells = 0
        buy_pln = 0.0
        sell_pln = 0.0
        buyers: set[str] = set()
        sellers: set[str] = set()
        rows: list[dict[str, Any]] = []

        for r in recs:
            side = r.get("insider_side")
            person = r.get("insider_person")
            norm_person = normalize(str(person)) if person is not None else ""
            val = _finite(r.get("insider_value"))
            ccy = _currency(r.get("insider_currency"))
            if side == "buy":
                buys += 1
                if ccy == "PLN" and val is not None:
                    buy_pln += val
                if norm_person:
                    buyers.add(norm_person)
            elif side == "sell":
                sells += 1
                if ccy == "PLN" and val is not None:
                    sell_pln += val
                if norm_person:
                    sellers.add(norm_person)

            if len(rows) < max_rows:
                rid = r.get("report_id")
                rid_str = str(rid) if rid is not None else None
                slug = (
                    rid_str.replace(":", "-")
                    if rid_str is not None and with_pages is not None and rid_str in with_pages
                    else None
                )
                role = r.get("insider_role")
                venue = r.get("insider_venue")
                source_url = r.get("source_url")
                rows.append(
                    {
                        "date": r["pub_date"],
                        "person": str(person) if person is not None else None,
                        "role": str(role) if role is not None else None,
                        "side": str(side) if side is not None else None,
                        "volume": _finite(r.get("insider_volume")),
                        "price": _finite(r.get("insider_avg_price")),
                        "value": val,
                        "currency": ccy,
                        "venue": str(venue) if venue is not None else None,
                        "slug": slug,
                        "source_url": str(source_url) if source_url is not None else None,
                    }
                )

        out[isin] = {
            "buys": buys,
            "sells": sells,
            "buy_pln": buy_pln,
            "sell_pln": sell_pln,
            "net_pln": buy_pln - sell_pln,
            "distinct_buyers": len(buyers),
            "distinct_sellers": len(sellers),
            "rows": rows,
        }
    return out
