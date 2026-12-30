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


def hub(
    reports: pl.DataFrame,
    day: date,
    stocks: dict[str, dict[str, Any]],
    *,
    with_pages: set[str] | None = None,
    window_days: int = 90,
    cluster_days: int = 30,
) -> dict[str, Any]:
    """Build market-wide Art. 19 MAR insider activity hub data ending on ``day``.

    Only listed stocks present in ``stocks`` are included. Monetary totals (``*_pln*``) sum
    only finite PLN-denominated values so foreign-currency filings never contaminate PLN sums.
    """
    empty_summary: dict[str, Any] = {
        "buys_30d": 0,
        "sells_30d": 0,
        "buy_pln_30d": 0.0,
        "sell_pln_30d": 0.0,
        "buys_90d": 0,
        "sells_90d": 0,
        "buy_pln_90d": 0.0,
        "sell_pln_90d": 0.0,
        "cluster_count": 0,
    }
    empty: dict[str, Any] = {
        "window_days": window_days,
        "cluster_days": cluster_days,
        "summary": empty_summary,
        "clusters": [],
        "top_buys": [],
        "top_sells": [],
        "recent": [],
    }
    if (
        reports.is_empty()
        or not stocks
        or "signal_type" not in reports.columns
        or "isin" not in reports.columns
    ):
        return empty
    with_dates = _with_pub_date(reports)
    if with_dates is None:
        return empty

    since_window = day - timedelta(days=window_days)
    since_30 = day - timedelta(days=30)
    since_cluster = day - timedelta(days=cluster_days)
    earliest = min(since_window, since_30, since_cluster)

    ins = with_dates.filter(
        (pl.col("signal_type") == "insider_tx")
        & pl.col("isin").is_not_null()
        & (pl.col("isin").cast(pl.String).str.len_chars() > 0)
        & pl.col("pub_date").is_not_null()
        & (pl.col("pub_date") >= earliest)
        & (pl.col("pub_date") <= day)
    )
    if ins.is_empty():
        return empty

    listed_rows = [r for r in ins.iter_rows(named=True) if str(r["isin"]) in stocks]
    if not listed_rows:
        return empty

    listed_rows.sort(
        key=lambda r: (
            r["pub_date"],
            str(r.get("published_at_local") or ""),
            str(r.get("report_id") or ""),
        ),
        reverse=True,
    )

    buys_30d = sells_30d = buys_90d = sells_90d = 0
    buy_pln_30d = sell_pln_30d = buy_pln_90d = sell_pln_90d = 0.0

    # Per-ISIN accumulators for clusters (cluster_days) and top_buys/top_sells (window_days)
    cluster_acc: dict[str, dict[str, Any]] = {}
    buy_acc: dict[str, dict[str, Any]] = {}
    sell_acc: dict[str, dict[str, Any]] = {}

    for r in listed_rows:
        isin = str(r["isin"])
        pub_d: date = r["pub_date"]
        side = r.get("insider_side")
        person = r.get("insider_person")
        person_str = str(person).strip() if person is not None and str(person).strip() else None
        norm_person = normalize(person_str) if person_str is not None else ""
        val = _finite(r.get("insider_value"))
        ccy = _currency(r.get("insider_currency"))
        val_pln = val if (ccy == "PLN" and val is not None) else 0.0

        in_30 = pub_d >= since_30
        in_window = pub_d >= since_window
        in_cluster = pub_d >= since_cluster

        if side == "buy":
            if in_30:
                buys_30d += 1
                buy_pln_30d += val_pln
            if in_window:
                buys_90d += 1
                buy_pln_90d += val_pln
                ba = buy_acc.setdefault(
                    isin, {"buys": 0, "buy_pln": 0.0, "buyers": set(), "last_date": pub_d}
                )
                ba["buys"] += 1
                ba["buy_pln"] += val_pln
                if norm_person:
                    ba["buyers"].add(norm_person)
                if pub_d > ba["last_date"]:
                    ba["last_date"] = pub_d
            if in_cluster:
                ca = cluster_acc.setdefault(
                    isin, {"buys": 0, "buy_pln": 0.0, "buyers": {}, "last_date": pub_d}
                )
                ca["buys"] += 1
                ca["buy_pln"] += val_pln
                if norm_person and norm_person not in ca["buyers"] and person_str is not None:
                    ca["buyers"][norm_person] = person_str
                if pub_d > ca["last_date"]:
                    ca["last_date"] = pub_d
        elif side == "sell":
            if in_30:
                sells_30d += 1
                sell_pln_30d += val_pln
            if in_window:
                sells_90d += 1
                sell_pln_90d += val_pln
                sa = sell_acc.setdefault(
                    isin, {"sells": 0, "sell_pln": 0.0, "sellers": set(), "last_date": pub_d}
                )
                sa["sells"] += 1
                sa["sell_pln"] += val_pln
                if norm_person:
                    sa["sellers"].add(norm_person)
                if pub_d > sa["last_date"]:
                    sa["last_date"] = pub_d

    clusters: list[dict[str, Any]] = []
    for isin, ca in cluster_acc.items():
        distinct = len(ca["buyers"])
        if distinct < 2:
            continue
        st = stocks[isin]
        clusters.append(
            {
                "isin": isin,
                "stock": st,
                "distinct_buyers": distinct,
                "buys": ca["buys"],
                "buy_pln": ca["buy_pln"],
                "buyers": list(ca["buyers"].values())[:5],
                "last_date": ca["last_date"],
            }
        )
    clusters.sort(
        key=lambda c: (-c["distinct_buyers"], -c["buy_pln"], str(c["stock"].get("ticker") or ""))
    )
    cluster_isins = {c["isin"] for c in clusters}

    top_buys: list[dict[str, Any]] = []
    for isin, ba in buy_acc.items():
        if ba["buy_pln"] <= 0:
            continue
        st = stocks[isin]
        top_buys.append(
            {
                "isin": isin,
                "stock": st,
                "buys": ba["buys"],
                "buy_pln": ba["buy_pln"],
                "distinct_buyers": len(ba["buyers"]),
                "last_date": ba["last_date"],
                "is_cluster": isin in cluster_isins,
            }
        )
    top_buys.sort(key=lambda b: (-b["buy_pln"], -b["buys"], str(b["stock"].get("ticker") or "")))
    top_buys = top_buys[:25]

    top_sells: list[dict[str, Any]] = []
    for isin, sa in sell_acc.items():
        if sa["sell_pln"] <= 0:
            continue
        st = stocks[isin]
        top_sells.append(
            {
                "isin": isin,
                "stock": st,
                "sells": sa["sells"],
                "sell_pln": sa["sell_pln"],
                "distinct_sellers": len(sa["sellers"]),
                "last_date": sa["last_date"],
            }
        )
    top_sells.sort(key=lambda s: (-s["sell_pln"], -s["sells"], str(s["stock"].get("ticker") or "")))
    top_sells = top_sells[:25]

    recent: list[dict[str, Any]] = []
    for r in listed_rows:
        if r["pub_date"] < since_window:
            continue
        if len(recent) >= 80:
            break
        isin = str(r["isin"])
        rid = r.get("report_id")
        rid_str = str(rid) if rid is not None else None
        slug = (
            rid_str.replace(":", "-")
            if rid_str is not None and with_pages is not None and rid_str in with_pages
            else None
        )
        person = r.get("insider_person")
        role = r.get("insider_role")
        side = r.get("insider_side")
        venue = r.get("insider_venue")
        source_url = r.get("source_url")
        recent.append(
            {
                "isin": isin,
                "stock": stocks[isin],
                "date": r["pub_date"],
                "person": str(person) if person is not None else None,
                "role": str(role) if role is not None else None,
                "side": str(side) if side is not None else None,
                "volume": _finite(r.get("insider_volume")),
                "price": _finite(r.get("insider_avg_price")),
                "value": _finite(r.get("insider_value")),
                "currency": _currency(r.get("insider_currency")),
                "venue": str(venue) if venue is not None else None,
                "slug": slug,
                "source_url": str(source_url) if source_url is not None else None,
                "is_cluster": isin in cluster_isins,
            }
        )

    return {
        "window_days": window_days,
        "cluster_days": cluster_days,
        "summary": {
            "buys_30d": buys_30d,
            "sells_30d": sells_30d,
            "buy_pln_30d": buy_pln_30d,
            "sell_pln_30d": sell_pln_30d,
            "buys_90d": buys_90d,
            "sells_90d": sells_90d,
            "buy_pln_90d": buy_pln_90d,
            "sell_pln_90d": sell_pln_90d,
            "cluster_count": len(clusters),
        },
        "clusters": clusters,
        "top_buys": top_buys,
        "top_sells": top_sells,
        "recent": recent,
    }
