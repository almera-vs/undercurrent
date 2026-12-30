"""Render the static site (Jinja2 + inline SVG) and send the Telegram digest.

The site is plain HTML/CSS. The analysis pages (market, screener, one page per stock) draw
their charts in the browser from JSON that ``stock_export`` writes, with vanilla JS and the
vendored Lightweight Charts library. No framework, no build step. Telegram is a plain HTTPS
POST to the Bot API; the token is read from the environment and never logged.
"""

from __future__ import annotations

import html
import importlib
import inspect
import json
import logging
import math
import os
import shutil
import time as time_mod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import duckdb
import httpx
import polars as pl
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from undercurrent import (
    feeds,
    gpw_calendar,
    i18n,
    lake,
    logos,
    pages,
    reactions,
    sectors,
    terms,
    xtb,
)

log = logging.getLogger(__name__)
WARSAW = ZoneInfo("Europe/Warsaw")
SITE_DIR = Path(__file__).resolve().parents[2] / "site"
DEFAULT_SITE_URL = "https://almera-vs.github.io/undercurrent/"
HORIZON_DEFAULT = 20
VERDICT_ORDER = {
    "holds_up": 0,
    "unconfirmed": 1,
    "eaten_by_costs": 2,
    "untested": 3,
    "noise": 4,
    "too_few": 5,
}
VERDICT_LABEL = i18n.VERDICT_LABELS["en"]
# "Worth a look": the signal type has moved prices significantly in the past. The Today page
# shows them in this order, one section per verdict.
WORTH_VERDICTS = ("holds_up", "unconfirmed", "eaten_by_costs", "untested")
# Reports of the same company listed on its event pages.
COMPANY_HISTORY = 8
# Sessions kept in the archive (each with its digest's events and their pages).
ARCHIVE_SESSIONS = 30
# Some exchange pages carry the legal basis with Polish letters dropped; repair for display.
_BASIS_REPAIRS = (
    ("Rozporzdzenia", "Rozporządzenia"),
    ("penice obowizki zarzdcze", "pełniące obowiązki zarządcze"),
)


def repair_basis(text: str | None) -> str | None:
    """Restore Polish letters the source page dropped from a legal basis."""
    if text:
        for bad, good in _BASIS_REPAIRS:
            text = text.replace(bad, good)
    return text


def _tick_label(v: float, step: float, lang: str) -> str:
    """Axis label: whole percent when the grid allows, no sign on zero."""
    digits = 0 if step >= 0.01 else 1 if step >= 0.001 else 2
    if round(v * 100, digits) == 0:
        return "0%"
    return i18n.pct(v, lang, digits=digits)


def label_for(key: str, lang: str = "en") -> str:
    """Human label for a signal key (or a bare ``other`` / ``periodic`` type)."""
    labels = i18n.SIGNAL_LABELS[lang]
    return labels.get(key, key.replace("_", " ").replace(":", " · "))


# --------------------------------------------------------------------------- formatting
# English defaults; the site binds the language through the Jinja filters.
pct = i18n.pct
num = i18n.num
short_pln = i18n.short_pln


def tone(x: float | None) -> str:
    """CSS class: blue for up, orange for down."""
    if x is None or (isinstance(x, float) and math.isnan(x)) or x == 0:
        return "flat"
    return "up" if x > 0 else "down"


# --------------------------------------------------------------------------- SVG chart


# The "bad case" tile: the outcome that only this share of past events did worse than.
TAIL_SHARE = 0.05
MIN_EVENTS_FOR_TAIL = 20


def tail_outcome(cars: pl.DataFrame, horizon: int, *, short: bool) -> float | None:
    """Excess return that only 1 past event in 20 did worse than; for a short, the rise.

    A percentile, not the single worst event: the extreme of a sample is one stock's story
    and grows with the sample. One event per stock and day; None with too few events.
    """
    col = (
        cars.unique(subset=["isin", "event_date"], keep="first", maintain_order=True)
        .get_column(f"car_{horizon}")
        .drop_nulls()
    )
    if col.len() < MIN_EVENTS_FOR_TAIL:
        return None
    q = col.quantile(1 - TAIL_SHARE if short else TAIL_SHARE, interpolation="linear")
    return None if q is None else float(q)


def car_chart_svg(
    path: list[dict[str, Any]],
    width: int = 900,
    height: int = 380,
    lang: str = "en",
    entry: int | None = 1,
    horizon: int | None = None,
) -> str:
    """Average CAR path [-5, +20] with bootstrap band as inline SVG.

    ``entry`` is the entry session relative to day 0 (marked with a labelled line); ``None``
    hides it. With ``horizon``, the end of the holding period the statistics use is marked
    too, when it falls inside the chart.
    """
    _ = i18n.tr(lang)
    if not path:
        return f'<p class="muted">{_("Not enough past events for a chart yet.")}</p>'
    pad_l, pad_r, pad_t, pad_b = 96, 24, 44, 44
    days = [int(p["day"]) for p in path]
    vals = [float(v) for p in path for v in (p["lo"], p["hi"], p["mean_car"])]
    lo_v, hi_v = min([*vals, 0.0]), max([*vals, 0.0])
    span = (hi_v - lo_v) or 0.01
    lo_v, hi_v = lo_v - span * 0.08, hi_v + span * 0.12

    def x(d: float) -> float:
        return float(pad_l + (d - days[0]) / (days[-1] - days[0]) * (width - pad_l - pad_r))

    def y(v: float) -> float:
        return float(pad_t + (hi_v - v) / (hi_v - lo_v) * (height - pad_t - pad_b))

    lx, ly = x(path[-1]["day"]), y(path[-1]["mean_car"])

    band = " ".join(f"{x(p['day']):.1f},{y(p['hi']):.1f}" for p in path)
    band += " " + " ".join(f"{x(p['day']):.1f},{y(p['lo']):.1f}" for p in reversed(path))
    line = " ".join(f"{x(p['day']):.1f},{y(p['mean_car']):.1f}" for p in path)
    step = 10 ** math.floor(math.log10(span / 3)) if span > 0 else 0.01
    ticks = []
    t = math.floor(lo_v / step) * step
    while t <= hi_v:
        if t >= lo_v:
            ticks.append(t)
        t += step
    ticks = ticks[:: max(1, len(ticks) // 6)]
    last = path[-1]
    end_tone = "up" if last["mean_car"] >= 0 else "down"
    parts = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_("Average excess return path, day -5 to +20")}">',
        *(
            f'<line class="grid" x1="{pad_l}" x2="{width - pad_r}" '
            f'y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
            f'<text class="tick" x="{pad_l - 8}" y="{y(v) + 4:.1f}" text-anchor="end">'
            f"{_tick_label(v, step, lang)}</text>"
            for v in ticks
        ),
        f'<line class="zero" x1="{pad_l}" x2="{width - pad_r}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>',
        f'<line class="event" x1="{x(0):.1f}" x2="{x(0):.1f}" y1="{pad_t}" y2="{height - pad_b}"/>',
        f'<text class="tick lbl" x="{x(0) - 6:.1f}" y="{pad_t - 12}" text-anchor="end">'
        f"{_('publication')}</text>",
        f'<line class="entry" x1="{x(entry):.1f}" x2="{x(entry):.1f}" '
        f'y1="{pad_t}" y2="{height - pad_b}"/>'
        f'<text class="tick lbl lbl-entry" x="{x(entry) + 6:.1f}" y="{pad_t - 12}">'
        f"{_('entry')}</text>"
        if entry is not None and entry in days
        else "",
        f'<line class="horizon" x1="{x(entry + horizon):.1f}" x2="{x(entry + horizon):.1f}" '
        f'y1="{pad_t}" y2="{height - pad_b}"/>'
        f'<text class="tick lbl" x="{x(entry + horizon) - 6:.1f}" y="{pad_t - 12}" '
        f'text-anchor="end">{_("end of {h} sessions", h=horizon)}</text>'
        if entry is not None and horizon is not None and entry + horizon in days
        else "",
        f'<polygon class="band band-{end_tone}" points="{band}"/>',
        f'<polyline class="line line-{end_tone}" points="{line}"/>',
        f'<circle class="dot-{end_tone}" cx="{lx:.1f}" cy="{ly:.1f}" r="5"/>',
        f'<text class="tick strong" x="{lx - 8:.1f}" y="{ly - 12:.1f}" text-anchor="end">'
        f"{pct(last['mean_car'], lang)}</text>",
        *(
            f'<text class="tick" x="{x(d):.1f}" y="{height - 10}" text-anchor="middle">'
            f"{_('day 0') if d == 0 else f'{d:+d}'}</text>"
            for d in (-5, 0, 5, 10, 15, 20)
            if d in days
        ),
        "</svg>",
    ]
    return "".join(parts)


# --------------------------------------------------------------------------- context


@dataclass
class SiteContext:
    """Everything the templates and the digest need."""

    day: date
    generated_at: datetime
    run: dict[str, Any]
    counts: dict[str, Any]
    worth: list[dict[str, Any]]
    feed: list[dict[str, Any]]
    stats: dict[int, list[dict[str, Any]]]
    summary: dict[str, int]
    events: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    coverage: dict[str, Any]
    health: str
    site_url: str
    health_bits: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    # earlier digests, newest first: {"day": date, "events": [...]}
    archive: list[dict[str, Any]] = field(default_factory=list)
    # today's events worth a look: one section per verdict, one group per signal type
    tiers: list[dict[str, Any]] = field(default_factory=list)
    # how the archive's events have done since entry, per verdict
    record: list[dict[str, Any]] = field(default_factory=list)
    # stock of the week (pick.py): None until the pick has been computed
    pick: dict[str, Any] | None = None
    # the analysis pages' data (stock_export.ToolData): None without a built work dir
    tool: Any = None
    # chart setups through the event study (setups.py), per horizon like ``stats``
    setups: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    # screener preset → its setup's row at the headline horizon
    preset_setups: dict[str, dict[str, Any]] = field(default_factory=dict)
    # ISIN → its icon file (logos.py), copied to the site's logos/
    logos: dict[str, Path] = field(default_factory=dict)
    # dividends, meetings and report dates ahead (corp_calendar.context); None before a run
    calendar: dict[str, Any] | None = None
    # major holders and their recent moves (ownership.context); None before a run
    owners: dict[str, Any] | None = None
    # how much each kind of report moves the price on its day (reactions.py), biggest first
    reactions: list[dict[str, Any]] = field(default_factory=list)
    # today's reports whose stock moved beyond ±2 σ by the close, one per stock, biggest first
    moves: list[dict[str, Any]] = field(default_factory=list)
    # every stock beyond ±2 σ today with what was published about it (news_timeline.py)
    movers: list[dict[str, Any]] = field(default_factory=list)
    # multi-year & quarterly financials per ISIN (financials.by_isin)
    financials: dict[str, dict[str, Any]] = field(default_factory=dict)
    # insider activity history per ISIN (insider_history.by_isin)
    insiders: dict[str, dict[str, Any]] = field(default_factory=dict)
    # historical news headlines per ISIN (news_timeline.by_isin)
    news_by_isin: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # cross-market insider activity hub (insider_history.hub)
    insiders_hub: dict[str, Any] | None = None


def headline_horizon(key: str, by_key_h: dict[tuple[str, int], dict[str, Any]]) -> int:
    """Horizon whose numbers back a signal's verdict, for cards, event pages and the digest.

    For a walk-forward verdict it is the holding period of the latest rule; for a signal
    that is significant but not yet tested, the horizon with the lowest q; otherwise 20.
    """
    from undercurrent.study import HORIZONS

    rows = {h: by_key_h.get((key, h)) for h in HORIZONS}
    any_row = next((r for r in rows.values() if r), None)
    if any_row is None:
        return HORIZON_DEFAULT
    rule = any_row.get("oos_last_rule")
    if any_row["verdict"] in ("holds_up", "unconfirmed", "eaten_by_costs") and rule:
        h = int(rule.split()[-1].rstrip("d"))
        if h in rows:
            return h
    if any_row["verdict"] == "untested":
        qs = [(r["q_value"], h) for h, r in rows.items() if r and r["q_value"] is not None]
        if qs:
            return min(qs)[1]
    return HORIZON_DEFAULT


def within_slo(run: dict[str, Any]) -> bool | None:
    """Digest delivered by 20:30 Warsaw on the run date; None on an exchange holiday.

    A failed run, or one that found no GPW session data on a session day (it sends an alert,
    not a digest), does not count, whatever time it finished. A holiday has no digest due.
    """
    from undercurrent.pipeline import CLOSED_NOTE

    if CLOSED_NOTE in (run.get("notes") or ""):
        return None
    fin = run.get("finished_at")
    if fin is None or run.get("status") == "failed":
        return False
    if "no GPW session" in (run.get("notes") or ""):
        return False
    local = fin.astimezone(WARSAW)
    return bool(local.date() == run["run_date"] and local.strftime("%H:%M") <= "20:30")


def health_text(bits: list[tuple[str, dict[str, Any]]], lang: str) -> str:
    """One-line run health summary, e.g. ``Run ok · history since 2015-03-02``."""
    _ = i18n.tr(lang)
    out = []
    for tmpl, kw in bits:
        kw = {k: (_(v) if isinstance(v, str) and k in ("s", "h") else v) for k, v in kw.items()}
        out.append(_(tmpl, **kw))
    text = " · ".join(out)
    return text[:1].upper() + text[1:]


_FACT_SIDE = {
    "en": {
        "buy": "bought",
        "sell": "sold",
        "pledge": "pledged",
        "mixed": "traded",
        "gift": "gave away",
        "incentive": "was granted",
    },
}


def _fact_line(r: dict[str, Any], lang: str = "en") -> str:
    """One line of fact for a card / digest, built only from parsed fields or the title."""
    if r["signal_type"] != "insider_tx":
        title = r.get("title") or r.get("subject")
        if title:
            return str(title)
        # periodic reports often have no title on the exchange page: name the report kind
        kind = (r.get("kind") or "").strip()
        if kind:
            return f"Raport {kind.lower()}"
        return "(bez tytułu)" if lang == "pl" else "(no title)"
    role = r.get("insider_role") or ""
    side = r.get("insider_side") or ""
    vol = r.get("insider_volume")
    price = r.get("insider_avg_price")
    value = r.get("insider_value")
    ccy = (r.get("insider_currency") or "PLN").upper()
    if lang == "pl":
        unit = "zł" if ccy == "PLN" else ccy
        who = i18n.ROLE_LABELS["pl"].get(role, "insider")
        what = i18n.SIDE_LABELS["pl"].get(side)
        if what and vol:
            s = f"{what.capitalize()} ({who}): {num(vol, 'pl')} akcji"
            if price:
                s += f" po {num(price, 'pl')} {unit}"
            if value:
                s += f" ({short_pln(value, 'pl')} {unit})"
            return s + "."
        if what:
            return f"{what.capitalize()} akcji ({who}); wolumen i cena nie są podane."
        return f"Powiadomienie z art. 19 MAR ({who}); szczegóły transakcji nie są podane."
    who = i18n.ROLE_LABELS["en"].get(role, "insider")
    who = who[:1].upper() + who[1:]
    verb = _FACT_SIDE["en"].get(side)
    if verb and vol:
        s = f"{who} {verb} {num(vol)} shares"
        if price:
            s += f" at {price:.2f} {ccy}"
        if value:
            s += f" ({short_pln(value)} {ccy})"
        return s + "."
    if verb:
        return f"{who} {verb} shares; volume and price are not stated."
    return f"Art. 19 MAR notification ({who}); trade details are not stated."


def gather(work: Path, data_dir: Path, day: date, site_url: str = DEFAULT_SITE_URL) -> SiteContext:
    """Collect all site/digest data for ``day`` from the work dir and the lake."""
    from undercurrent.study import HORIZONS, digest_window, entry_offset, signal_key
    from undercurrent.transform import duckdb_path

    con = duckdb.connect(str(duckdb_path(work)))
    try:
        rep_cols = {
            r[0]
            for r in con.sql(
                "select column_name from information_schema.columns where table_name = 'reports'"
            ).fetchall()
        }
        ccy_expr = (
            "insider_currency"
            if "insider_currency" in rep_cols
            else "cast(null as varchar) as insider_currency"
        )
        reports = con.sql(
            "select report_id, site, system, kind, issuer_name, ticker, short_name, isin, title, "
            "subject, legal_basis, signal_type, subtype, insider_person, insider_role, "
            f"insider_side, insider_volume, insider_avg_price, insider_value, {ccy_expr}, "
            "insider_trade_date, insider_venue, insider_parse_notes, insider_source, "
            "insider_form_url, published_at_local, body_text, market, "
            "known_at, source_url, report_number from reports"
        ).pl()
        session_days = [r[0] for r in con.sql("select trade_date from sessions").fetchall()]
    finally:
        con.close()
    stats_df = pl.read_parquet(work / "gold" / "signal_stats.parquet")
    paths_df = pl.read_parquet(work / "gold" / "car_paths.parquet")
    ev_cars = pl.read_parquet(work / "gold" / "event_cars.parquet")

    reports = reports.with_columns(
        pl.col("published_at_local").str.slice(0, 10).str.to_date().alias("pub_date"),
        pl.col("published_at_local").str.slice(11, 5).alias("pub_time"),
    )
    # The same window the study assumes: after the previous session's cut-off, up to today's.
    start, end = digest_window(day, sorted(session_days))
    known = pl.col("known_at").cast(pl.Datetime("us", "UTC"))
    today = reports.filter((known > start) & (known <= end)).sort(
        "published_at_local", descending=True
    )

    stats_rows = stats_df.to_dicts()
    sig_sparks = _paths_spark_map(paths_df)
    by_h: dict[int, list[dict[str, Any]]] = {h: [] for h in HORIZONS}
    for r in stats_rows:
        r["label"] = label_for(r["signal_key"])
        r["basis"] = i18n.BASIS_LABELS["en"].get(r["signal_key"].split(":")[0], "")
        r["spark"] = sig_sparks.get(r["signal_key"], "")
        by_h[int(r["horizon"])].append(r)
    for h, rows in by_h.items():
        rows.sort(
            key=lambda r: (
                VERDICT_ORDER.get(r["verdict"], 9),
                r["q_value"] if r["q_value"] is not None else 2,
                -(r["n"] or 0),
            )
        )
        by_h[h] = rows
    stat20 = {r["signal_key"]: r for r in by_h.get(HORIZON_DEFAULT, [])}
    reaction_rows, reaction_by_key, report_moves = _reaction_rows(work)
    setups_by_h, preset_setups = _setup_rows(work)
    by_key_h = {(r["signal_key"], int(r["horizon"])): r for r in stats_rows}
    summary = {
        "tested": len(stat20),
        **{v: sum(1 for r in stat20.values() if r["verdict"] == v) for v in VERDICT_ORDER},
    }

    # calendar for entry markers: known sessions plus the coming GPW trading sessions
    cal = sorted(session_days)
    nxt = cal[-1] if cal else day - timedelta(days=1)
    while len(cal) < len(session_days) + 10:
        nxt += timedelta(days=1)
        if gpw_calendar.is_session(nxt):
            cal.append(nxt)

    def day0_for(known_at: datetime) -> date | None:
        local = known_at.astimezone(WARSAW).replace(tzinfo=None)
        return next((s for s in cal if local < datetime(s.year, s.month, s.day, 17, 5)), None)

    def entry_for(known_at: datetime) -> int | None:
        day0 = day0_for(known_at)
        off = entry_offset(known_at, day0, cal) if day0 else -1
        return off if off >= 0 else None

    def make_item(r: dict[str, Any], digest: date) -> dict[str, Any]:
        """One report as the templates see it; signal events also get their statistics."""
        r["legal_basis"] = repair_basis(r["legal_basis"])
        key = signal_key(r["signal_type"], r["subtype"], r["insider_side"])
        label_key = key if r["signal_type"] not in ("other", "periodic") else r["signal_type"]
        item = {
            **r,
            "signal_key": key,
            "label_key": label_key,
            "label": label_for(label_key),
            "fact": _fact_line(r),
            "ticker": r["ticker"] or r["short_name"] or "—",
            # reports from an earlier calendar day (evening, weekend) show their date too
            "pub_day": "" if r["pub_date"] == digest else f"{r['pub_date']:%d.%m}",
            "filter": {
                "insider_tx": "insider",
                "inside_info": "inside",
                "holder_threshold": "holdings",
            }.get(r["signal_type"], "other"),
            "slug": r["report_id"].replace(":", "-"),
            "is_event": r["signal_type"] in ("insider_tx", "holder_threshold", "inside_info"),
            # how much reports of this kind move the price on their day (reactions.py)
            "reaction": reaction_by_key.get(
                reactions.kind_of(r["signal_type"], r["subtype"], r["insider_side"]) or ""
            ),
            # this report's own move, once its day 0 has closed (None before, or too thin)
            "move": report_moves.get(r["report_id"]),
        }
        if item["is_event"]:
            h = headline_horizon(key, by_key_h)
            item["stat"] = by_key_h.get((key, h))
            item["horizon"] = h
            item["entry"] = entry_for(r["known_at"])
            d0 = day0_for(r["known_at"])
            item["day0"] = d0
            item["entry_date"] = (
                cal[cal.index(d0) + item["entry"]]
                if d0 is not None and item["entry"] is not None
                else None
            )
        return item

    feed, worth, events = [], [], []
    for r in today.iter_rows(named=True):
        item = make_item(r, day)
        feed.append(item)
        if item["is_event"]:
            events.append(item)
            st = item["stat"]
            if st is not None and st["verdict"] in WORTH_VERDICTS:
                worth.append(item)

    # archive: the signal events of each earlier digest, newest first
    archive: list[dict[str, Any]] = []
    signal_reports = reports.filter(
        pl.col("signal_type").is_in(["insider_tx", "holder_threshold", "inside_info"])
    )
    # recent sessions only: nothing from the far side of a hole in the lake
    recent = day - timedelta(days=2 * ARCHIVE_SESSIONS)
    earlier = [s for s in sorted(session_days) if recent <= s < day][-ARCHIVE_SESSIONS:]
    for s in reversed(earlier):
        a_start, a_end = digest_window(s, sorted(session_days))
        rows = signal_reports.filter((known > a_start) & (known <= a_end)).sort(
            "published_at_local", descending=True
        )
        items = [make_item(r, s) for r in rows.iter_rows(named=True)]
        if items:
            archive.append({"day": s, "events": items})
            events.extend(items)

    def rank(i: dict[str, Any]) -> tuple[Any, ...]:
        st = i["stat"]
        strength = (
            abs(st["oos_mean_net"] or 0)
            if st["verdict"] == "holds_up"
            else abs(st["mean_car"] or 0)
        )
        return (VERDICT_ORDER.get(st["verdict"], 9), -strength, i["report_id"])

    worth.sort(key=rank)
    moves = big_moves(feed, day)

    # detail pages: path chart + closest past events of the same signal
    for e in events:
        p = paths_df.filter(pl.col("signal_key") == e["signal_key"]).sort("day").to_dicts()
        e["path"] = p
        e["chart"] = car_chart_svg(p, entry=e["entry"], horizon=e["horizon"])
        e["path_n"] = p[0]["n"] if p else 0
        past = (
            ev_cars.filter(
                (pl.col("signal_key") == e["signal_key"])
                & (pl.col("event_date") < e["pub_date"])
                & pl.col(f"car_{e['horizon']}").is_not_null()
            )
            .sort(["event_date", "report_id"], descending=True)
            .unique(subset=["isin", "event_date"], keep="first", maintain_order=True)
            .head(6)
            .join(
                reports.select(
                    "report_id",
                    "ticker",
                    "short_name",
                    "insider_role",
                    "insider_value",
                    "insider_currency",
                ),
                on="report_id",
                how="left",
            )
        )
        e["past"] = past.to_dicts()
        # a bad outcome for the rule shown: a fall, or a rise for a short
        st = e["stat"]
        e["tail_short"] = bool(
            st
            and st["verdict"] in ("holds_up", "unconfirmed", "eaten_by_costs")
            and (st.get("oos_last_rule") or "").startswith("short")
        )
        e["tail"] = None
        if st is not None and st.get("mean_car") is not None:
            e["tail"] = tail_outcome(
                ev_cars.filter(pl.col("signal_key") == e["signal_key"]),
                e["horizon"],
                short=e["tail_short"],
            )

    _add_company_context(work, data_dir, day, reports, events, sorted(session_days))
    tiers = _tiers(worth)
    record = _track_record([i for d in archive for i in d["events"]])
    pick_ctx = _pick_context(work, data_dir, day, reports, by_key_h, events)
    from undercurrent import indicators, stock_export

    logo_files = logos.read_logos(data_dir)
    with_pages = {e["report_id"] for e in events}
    cal_upcoming, cal_markers = _calendar_hooks(work, day)
    build_kwargs: dict[str, Any] = {
        "pages": with_pages,
        "forecast": _forecast_rows(work, day),
        "indicators": indicators.latest(data_dir, day),
        "logos": {isin: p.name for isin, p in logo_files.items()},
    }
    build_params = inspect.signature(stock_export.build).parameters
    if "upcoming_ex_isins" in build_params:
        build_kwargs["upcoming_ex_isins"] = cal_upcoming
    if "calendar_markers" in build_params:
        build_kwargs["calendar_markers"] = cal_markers
    tool = stock_export.build(work, day, **build_kwargs)
    links = xtb.read_links(data_dir)
    for meta in tool.stocks:
        meta["xtb_url"] = links.get(meta["isin"])
    slugs = tool.slug_by_isin
    _attach_pick_slugs(pick_ctx, slugs)
    for item in (*feed, *events):
        item["stock_slug"] = slugs.get(item.get("isin") or "")
    from undercurrent import corp_calendar, ownership

    stock_meta = {st["isin"]: st for st in tool.stocks if st.get("listed")}
    closes = {r["isin"]: r["close"] for r in tool.screener if r.get("close")}
    calendar_ctx = corp_calendar.context(work, day, stock_meta, closes)
    movers_ctx = _movers(work, data_dir, day, slugs)
    owners_ctx = ownership.context(work, day, stock_meta)
    _attach_owner_event_slugs(owners_ctx, with_pages)
    financials_ctx = _financials_by_isin(data_dir, work, day)
    insiders_ctx = _insiders_by_isin(reports, day, with_pages)
    news_by_isin_ctx = _news_by_isin(data_dir, day)
    insiders_hub_ctx = _insiders_hub(reports, day, stock_meta, with_pages)

    runs_df = lake.read_state(data_dir, "runs")
    runs = runs_df.sort("started_at", descending=True).to_dicts() if runs_df is not None else []
    # one row per run date: the latest run is the one that counts (reruns replace earlier ones)
    latest: dict[Any, dict[str, Any]] = {}
    for r in runs:
        latest.setdefault(r["run_date"], r)
    runs_by_day = sorted(latest.values(), key=lambda r: r["run_date"], reverse=True)
    for r in runs_by_day:
        r["reruns"] = sum(1 for x in runs if x["run_date"] == r["run_date"]) - 1
        r["within_slo"] = within_slo(r)
    run = next((r for r in runs if r["run_date"] == day), runs[0] if runs else {})
    if run:
        # a rerun only adds what earlier runs of the day missed: show the day's totals
        same = [x for x in runs if x["run_date"] == run["run_date"]]
        totals = ("reports_new", "prices_gpw_rows", "prices_nc_rows")
        run = {**run, **{k: sum(x.get(k) or 0 for x in same) for k in totals}}
    failed = 0
    for m in {day.replace(day=1), (day.replace(day=1) - timedelta(days=1)).replace(day=1)}:
        f = lake.read_state(data_dir, f"failed_reports/month={m:%Y-%m}")
        if f is not None:
            failed += f.height
    stuck = 0
    for m in {day.replace(day=1)}:
        f = lake.read_state(data_dir, f"failed_reports/month={m:%Y-%m}")
        if f is not None:
            stuck += f.filter(pl.col("attempts") >= 5).height

    sessions = ev_cars["event_date"] if ev_cars.height else pl.Series([], dtype=pl.Date)
    coverage = {
        "first_report": reports["pub_date"].min(),
        "last_report": reports["pub_date"].max(),
        "events_studied": ev_cars.height,
        "first_event": sessions.min() if len(sessions) else None,
    }
    counts = {
        "reports": today.height,
        "espi": today.filter(pl.col("system") == "ESPI").height,
        "ebi": today.filter(pl.col("system") == "EBI").height,
        "classified": today.filter(pl.col("signal_type").is_not_null()).height,
        "queued": failed,
        "insider": today.filter(pl.col("signal_type") == "insider_tx").height,
        "insider_buy": today.filter(pl.col("insider_side") == "buy").height,
        "insider_sell": today.filter(pl.col("insider_side") == "sell").height,
        "holder": today.filter(pl.col("signal_type") == "holder_threshold").height,
        "inside": today.filter(pl.col("signal_type") == "inside_info").height,
        "other": today.filter(pl.col("signal_type").is_in(["other", "periodic"])).height,
        # today's reports of kinds that clearly move the price on their day
        "moving_kinds": sum(
            1 for i in feed if i["reaction"] and i["reaction"]["verdict"] == "moves"
        ),
    }
    status = run.get("status", "unknown")
    health_bits: list[tuple[str, dict[str, Any]]] = [("Run {s}", {"s": status})]
    from undercurrent.pipeline import CLOSED_NOTE

    for note in (run.get("notes") or "").split("; "):
        if note.startswith(CLOSED_NOTE):
            health_bits.append(("exchange closed ({h})", {"h": note[len(CLOSED_NOTE) :]}))
    if run.get("nc_pending"):
        health_bits.append(("NewConnect prices pending", {}))
    if stuck:
        health_bits.append(("{n} reports failed 5+ times", {"n": stuck}))
    if failed and not stuck:
        health_bits.append(("{n} queued for retry", {"n": failed}))
    health_bits.append(("history since {d}", {"d": coverage["first_event"] or "—"}))
    # the pipeline table shows each day's totals too, not the last rerun's leftovers
    totals = ("reports_new", "prices_gpw_rows", "prices_nc_rows")
    for r in runs_by_day:
        same = [x for x in runs if x["run_date"] == r["run_date"]]
        r.update({k: sum(x.get(k) or 0 for x in same) for k in totals})
    return SiteContext(
        day=day,
        generated_at=datetime.now(UTC),
        run=run,
        counts=counts,
        worth=worth,
        feed=feed,
        stats=by_h,
        summary=summary,
        events=events,
        runs=runs_by_day[:60],
        coverage=coverage,
        health=health_text(health_bits, "en"),
        health_bits=health_bits,
        site_url=site_url,
        archive=archive,
        tiers=tiers,
        record=record,
        pick=pick_ctx,
        tool=tool,
        setups=setups_by_h,
        preset_setups=preset_setups,
        logos=logo_files,
        calendar=calendar_ctx,
        owners=owners_ctx,
        reactions=reaction_rows,
        moves=moves,
        movers=movers_ctx,
        financials=financials_ctx,
        insiders=insiders_ctx,
        news_by_isin=news_by_isin_ctx,
        insiders_hub=insiders_hub_ctx,
    )


def _attach_pick_slugs(pick_ctx: dict[str, Any] | None, slugs: dict[str, str]) -> None:
    """Attach stock page slugs to the pick hero, top-10, basket, and weekly diff rows."""
    if not pick_ctx:
        return
    if pick_ctx.get("pick"):
        pick_ctx["pick"]["slug"] = slugs.get(pick_ctx["pick"].get("isin") or "")
    for row in pick_ctx.get("top") or []:
        row["slug"] = slugs.get(row.get("isin") or "")
    basket = pick_ctx.get("basket")
    if basket:
        for row in basket.get("rows") or []:
            row["slug"] = slugs.get(row.get("isin") or "")
        diff = basket.get("diff")
        if diff:
            for key in ("added", "removed"):
                for row in diff.get(key) or []:
                    row["slug"] = slugs.get(row.get("isin") or "")


def _attach_owner_event_slugs(owners_ctx: dict[str, Any] | None, with_pages: set[str]) -> None:
    """Attach internal event page slugs to recent threshold notices when a page exists."""
    if not owners_ctx or not owners_ctx.get("recent"):
        return
    for row in owners_ctx["recent"]:
        rid = row.get("report_id")
        row["event_slug"] = rid.replace(":", "-") if rid and rid in with_pages else None


def _calendar_hooks(work: Path, day: date) -> tuple[set[str], dict[str, list[dict[str, Any]]]]:
    """Upcoming ex-dividend ISINs and chart calendar markers from gold calendar tables."""
    from undercurrent import corp_calendar

    gold = work / "gold"
    upcoming: set[str] = set()
    markers: dict[str, list[dict[str, Any]]] = {}
    until = day + timedelta(days=corp_calendar.HORIZON_DAYS)
    div_path = gold / corp_calendar.GOLD["dividends"]
    if div_path.exists():
        divs = pl.read_parquet(div_path)
        if not divs.is_empty():
            for r in divs.filter(pl.col("stage") != "none").iter_rows(named=True):
                isin = r.get("isin")
                ex_date = r.get("ex_date")
                if not isin or ex_date is None:
                    continue
                if day < ex_date <= until:
                    upcoming.add(str(isin))
                dps = r.get("dps")
                ccy = r.get("currency") or "PLN"
                lbl = f"Ex-div {float(dps):.2f} {ccy}" if dps else "Ex-div"
                markers.setdefault(str(isin), []).append(
                    {"date": ex_date, "kind": "ex", "label": lbl}
                )
    sched_path = gold / corp_calendar.GOLD["report_dates"]
    if sched_path.exists():
        sched = pl.read_parquet(sched_path)
        if not sched.is_empty():
            period_names = {
                "q1": "Q1",
                "q2": "Q2",
                "q3": "Q3",
                "q4": "Q4",
                "h1": "H1",
                "annual": "Annual",
            }
            for r in sched.iter_rows(named=True):
                isin = r.get("isin")
                rdate = r.get("report_date")
                if not isin or rdate is None:
                    continue
                p_lbl = period_names.get(str(r.get("period") or ""), str(r.get("period") or ""))
                fy = r.get("fiscal_year")
                lbl = f"{p_lbl} {fy}".strip() if fy else p_lbl or "Results"
                markers.setdefault(str(isin), []).append(
                    {"date": rdate, "kind": "results", "label": lbl}
                )
    for items in markers.values():
        items.sort(key=lambda m: m["date"])
    return upcoming, markers


def _financials_by_isin(data_dir: Path, work: Path, day: date) -> dict[str, dict[str, Any]]:
    """Multi-year and quarterly financials per ISIN (``financials.py``), empty if unavailable."""
    try:
        mod = importlib.import_module("undercurrent.financials")
    except ImportError:
        return {}
    try:
        by_isin_fn = getattr(mod, "by_isin", None)
        if not callable(by_isin_fn):
            return {}
        res = by_isin_fn(data_dir, work, day)
        return cast(dict[str, dict[str, Any]], res) if isinstance(res, dict) else {}
    except Exception as exc:
        log.warning("financials not built: %s: %s", type(exc).__name__, exc)
        return {}


def _insiders_by_isin(
    reports: pl.DataFrame, day: date, with_pages: set[str]
) -> dict[str, dict[str, Any]]:
    """Insider activity history per ISIN (``insider_history.py``), empty if unavailable."""
    try:
        mod = importlib.import_module("undercurrent.insider_history")
    except ImportError:
        return {}
    try:
        by_isin_fn = getattr(mod, "by_isin", None)
        if not callable(by_isin_fn):
            return {}
        res = by_isin_fn(reports, day, with_pages=with_pages)
        return cast(dict[str, dict[str, Any]], res) if isinstance(res, dict) else {}
    except Exception as exc:
        log.warning("insider history not built: %s: %s", type(exc).__name__, exc)
        return {}


def _insiders_hub(
    reports: pl.DataFrame,
    day: date,
    stock_meta: dict[str, dict[str, Any]],
    with_pages: set[str],
) -> dict[str, Any] | None:
    """Cross-market insider hub data (``insider_history.hub``), None if unavailable."""
    try:
        mod = importlib.import_module("undercurrent.insider_history")
    except ImportError:
        return None
    try:
        hub_fn = getattr(mod, "hub", None)
        if not callable(hub_fn):
            return None
        res = hub_fn(reports, day, stock_meta, with_pages=with_pages)
        return cast(dict[str, Any], res) if isinstance(res, dict) else None
    except Exception as exc:
        log.warning("insiders hub not built: %s: %s", type(exc).__name__, exc)
        return None


def _news_by_isin(data_dir: Path, day: date) -> dict[str, list[dict[str, Any]]]:
    """Per-stock historical news (``news_timeline.by_isin``), empty if unavailable."""
    try:
        mod = importlib.import_module("undercurrent.news_timeline")
    except ImportError:
        return {}
    try:
        by_isin_fn = getattr(mod, "by_isin", None)
        if not callable(by_isin_fn):
            return {}
        res = by_isin_fn(data_dir, day)
        return cast(dict[str, list[dict[str, Any]]], res) if isinstance(res, dict) else {}
    except Exception as exc:
        log.warning("per-stock news not built: %s: %s", type(exc).__name__, exc)
        return {}


def _paths_spark_map(paths_df: pl.DataFrame) -> dict[str, str]:
    """Inline CAR-path sparkline SVG per ``signal_key``."""
    if paths_df.is_empty() or "signal_key" not in paths_df.columns:
        return {}
    out: dict[str, str] = {}
    for (sig_key,), g in paths_df.sort(["signal_key", "day"]).group_by(
        ["signal_key"], maintain_order=True
    ):
        out[str(sig_key)] = pages.car_spark_svg(g.to_dicts())
    return out


def _movers(work: Path, data_dir: Path, day: date, slugs: dict[str, str]) -> list[dict[str, Any]]:
    """Today's big movers with their news timeline. Empty without the state.

    Optional like the other context blocks: a failure is logged and the page goes without.
    """
    from undercurrent import news_timeline
    from undercurrent.transform import duckdb_path

    path = work / "gold" / "market_state.parquet"
    if not path.exists():
        return []
    try:
        state = pl.read_parquet(
            path, columns=["isin", "trade_date", "surprise", "resid", "liquidity_tier"]
        )
        out = news_timeline.build(data_dir, duckdb_path(work), state, day)
    except Exception as exc:  # the site must not wait on the news
        log.warning("news timeline not built: %s: %s", type(exc).__name__, exc)
        return []
    for m in out:
        m["stock_slug"] = slugs.get(m["isin"])
    return out


def _reaction_rows(
    work: Path,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-kind reaction statistics, the same by kind, and each report's known move.

    A report's move is kept only when some of its window is known and the stock was liquid
    or tradable on day 0 (a thin stock's surprise is meaningless). Empty without the tables.
    """
    gold = work / "gold"
    spath, rpath = gold / reactions.STATS_FILE, gold / reactions.REPORTS_FILE
    rows = pl.read_parquet(spath).to_dicts() if spath.exists() else []
    for r in rows:
        r["label"] = label_for(r["signal_key"])
    by_key = {r["signal_key"]: r for r in rows}
    moves: dict[str, dict[str, Any]] = {}
    if rpath.exists():
        df = pl.read_parquet(rpath).filter(
            (pl.col("known") > 0) & pl.col("tier").is_in(reactions.TIERS) & pl.col("z").is_finite()
        )
        moves = {r["report_id"]: r for r in df.to_dicts()}
    return rows, by_key, moves


def big_moves(feed: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    """Today's reports whose stock moved beyond ±``reactions.BIG`` σ on today's session.

    One per stock (its report of the kind that moves prices most), biggest move first.
    Only reports whose day 0 is ``day``: a report after the close is measured tomorrow.
    """
    best: dict[str, dict[str, Any]] = {}
    for i in feed:
        m = i.get("move")
        if not m or m["day0"] != day or abs(m["z"]) < reactions.BIG:
            continue
        ratio = (i.get("reaction") or {}).get("ratio") or 0.0
        cur = best.get(m["isin"])
        if cur is None or ratio > ((cur.get("reaction") or {}).get("ratio") or 0.0):
            best[m["isin"]] = i
    return sorted(best.values(), key=lambda i: (-abs(i["move"]["z"]), i["report_id"]))


def _setup_rows(
    work: Path,
) -> tuple[dict[int, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Chart setups' statistics per horizon (verdict order), and per screener preset."""
    from undercurrent import setups

    path = work / "gold" / "setup_stats.parquet"
    if not path.exists():
        return {}, {}
    paths_path = work / "gold" / "setup_paths.parquet"
    sparks = _paths_spark_map(pl.read_parquet(paths_path)) if paths_path.exists() else {}
    setup_to_preset = {f"setup:{k}": p for p, k in setups.PRESET_SETUP.items()}
    by_h: dict[int, list[dict[str, Any]]] = {}
    for r in pl.read_parquet(path).to_dicts():
        r["spark"] = sparks.get(r["signal_key"], "")
        r["preset_key"] = setup_to_preset.get(r["signal_key"])
        by_h.setdefault(int(r["horizon"]), []).append(r)
    for rows in by_h.values():
        rows.sort(key=lambda r: (VERDICT_ORDER.get(r["verdict"], 9), -(r["n"] or 0)))
    head = {r["signal_key"]: r for r in by_h.get(HORIZON_DEFAULT, [])}
    presets = {
        p: head[f"setup:{k}"] for p, k in setups.PRESET_SETUP.items() if f"setup:{k}" in head
    }
    return dict(sorted(by_h.items())), presets


def _setup_line(r: dict[str, Any], lang: str) -> str:
    """One sentence (HTML) on how stocks entering a screener preset have done."""
    _ = i18n.tr(lang)
    v = html.escape(r["verdict"])
    label = html.escape(i18n.VERDICT_LABELS[lang].get(r["verdict"], r["verdict"]))
    return _(
        "setup_line",
        n=i18n.num(r["n"], lang),
        mean=i18n.pct(r.get("mean_car"), lang),
        oos=i18n.pct(r.get("oos_mean_net"), lang),
        verdict=f'<span class="verdict v-{v}">{label}</span>',
    )


PICK_REPORT_DAYS = 90  # the pick page lists the company's reports of this many days


def _series(work: Path, isin: str, day: date, sessions: int) -> dict[str, Any]:
    """The stock's and WIG's daily returns over its last ``sessions`` sessions up to ``day``.

    Restricted to the current calendar segment (never spans a lake hole) and bridges
    single-stock non-trading days via ``adj_close`` instead of booking them as 0 %.
    """
    from undercurrent import study
    from undercurrent.transform import duckdb_path

    con = duckdb.connect(str(duckdb_path(work)))
    try:
        ap_cols = {
            r[0]
            for r in con.execute(
                "select column_name from information_schema.columns "
                "where table_name = 'adjusted_prices'"
            ).fetchall()
        }
        acl_expr = "a.adj_close" if "adj_close" in ap_cols else "null::double as adj_close"
        q_expr = "coalesce(a.quarantined, false)" if "quarantined" in ap_cols else "false"
        rows = con.execute(
            f"select b.trade_date, a.adj_ret, b.wig_ret, {acl_expr}, {q_expr} "
            "from benchmark_returns b "
            "left join adjusted_prices a on a.trade_date = b.trade_date and a.isin = ? "
            "where b.trade_date <= ? and b.wig_ret is not null order by b.trade_date",
            [isin, day],
        ).fetchall()
        last = con.execute(
            "select close, trade_date from adjusted_prices where isin = ? and trade_date <= ? "
            "order by trade_date desc limit 1",
            [isin, day],
        ).fetchone()
    finally:
        con.close()
    if rows:
        all_dates = [r[0] for r in rows]
        seg = study.calendar_segments(all_dates)
        cur_seg = int(seg[-1])
        rows = [r for r, s in zip(rows, seg, strict=True) if int(s) == cur_seg]
    dates = [r[0] for r in rows]
    stock: list[float] = []
    prev_acl: float | None = None
    for _, ret, _, acl, quar in rows:
        acl_f = (
            float(acl) if acl is not None and math.isfinite(float(acl)) and float(acl) > 0 else None
        )
        if quar:
            stock.append(0.0)
        elif ret is not None and math.isfinite(float(ret)):
            stock.append(float(ret))
        elif acl_f is not None and prev_acl is not None and prev_acl > 0:
            stock.append(acl_f / prev_acl - 1.0)
        else:
            stock.append(0.0)
        if acl_f is not None:
            prev_acl = acl_f
    wig = [float(r[2]) for r in rows]
    return {
        "dates": dates[-sessions:],
        "all_stock": stock,
        "all_wig": wig,
        "stock": stock[-sessions:],
        "wig": wig[-sessions:],
        "last_close": None if last is None else float(last[0]),
        "last_date": None if last is None else last[1],
    }


def _spark_series(work: Path, isins: list[str], day: date, sessions: int) -> dict[str, list[float]]:
    """Each stock's compounded return over its last ``sessions`` sessions, for sparklines."""
    from undercurrent import study
    from undercurrent.transform import duckdb_path

    if not isins:
        return {}
    con = duckdb.connect(str(duckdb_path(work)))
    try:
        ap_cols = {
            r[0]
            for r in con.execute(
                "select column_name from information_schema.columns "
                "where table_name = 'adjusted_prices'"
            ).fetchall()
        }
        acl_expr = "adj_close" if "adj_close" in ap_cols else "null::double as adj_close"
        q_expr = "coalesce(quarantined, false)" if "quarantined" in ap_cols else "false"
        rows = con.execute(
            f"select isin, trade_date, adj_ret, {acl_expr}, {q_expr} from adjusted_prices "
            "where list_contains(?, isin) and trade_date <= ? order by isin, trade_date",
            [isins, day],
        ).fetchall()
    finally:
        con.close()
    grouped: dict[str, list[tuple[date, Any, Any, bool]]] = {}
    for isin, d, r, acl, quar in rows:
        grouped.setdefault(isin, []).append((d, r, acl, bool(quar)))
    out: dict[str, list[float]] = {}
    for k, items in grouped.items():
        seg = study.calendar_segments([it[0] for it in items])
        cur = int(seg[-1])
        rets: list[float] = []
        prev_acl: float | None = None
        for (_, r, acl, quar), s in zip(items, seg, strict=True):
            if int(s) != cur:
                continue
            acl_f = (
                float(acl)
                if acl is not None and math.isfinite(float(acl)) and float(acl) > 0
                else None
            )
            if quar:
                rets.append(0.0)
            elif r is not None and math.isfinite(float(r)):
                rets.append(float(r))
            elif acl_f is not None and prev_acl is not None and prev_acl > 0:
                rets.append(acl_f / prev_acl - 1.0)
            else:
                rets.append(0.0)
            if acl_f is not None:
                prev_acl = acl_f
        out[k] = _cum(rets[-sessions:])
    return out


def _cum(rets: list[float]) -> list[float]:
    out, acc = [], 1.0
    for r in rets:
        acc *= 1 + (r if math.isfinite(r) else 0.0)
        out.append(acc - 1)
    return out


def _pick_context(
    work: Path,
    data_dir: Path,
    day: date,
    reports: pl.DataFrame,
    by_key_h: dict[tuple[str, int], dict[str, Any]],
    events: list[dict[str, Any]],
    slugs: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Everything the stock-of-the-week page shows, from ``gold/pick_*.parquet``."""
    gold = work / "gold"
    if not (gold / "pick_summary.parquet").exists():
        return None
    summary = pl.read_parquet(gold / "pick_summary.parquet").row(0, named=True)
    scores = pl.read_parquet(gold / "pick_scores.parquet")
    model = pl.read_parquet(gold / "pick_model.parquet").to_dicts()
    bt = pl.read_parquet(gold / "pick_backtest.parquet")
    # the basket's live record is the live record (pick.py, "The basket is the decision")
    live_path = gold / "pick_basket_live.parquet"
    live = (
        pl.read_parquet(live_path)
        if live_path.exists()
        else pl.DataFrame(schema={"week": pl.Date, "net": pl.Float64})
    )
    names = {
        r["isin"]: r["issuer_name"]
        for r in reports.filter(pl.col("isin").is_not_null())
        .sort("published_at_local")
        .select("isin", "issuer_name")
        .iter_rows(named=True)
    }
    ctx: dict[str, Any] = {"summary": summary, "model": model, "ready": scores.height > 0}
    for m in model:
        m["kind"] = pages.FEATURE_KINDS.get(m["feature"], "count")
    ab_path = gold / "pick_ablation.parquet"
    if ab_path.exists():
        ab_df = pl.read_parquet(ab_path)
        if not ab_df.is_empty():
            ctx["ablation"] = ab_df.to_dicts()
    ctx["live"] = live.sort("week", descending=True).to_dicts()
    live_total = live["net"].drop_nans().drop_nulls()
    ctx["live_total"] = float((1 + live_total).product() - 1) if live_total.len() else None
    # The decision layer's basket (basket.py), as the pick wrote it.
    bpath = gold / "pick_basket.parquet"
    brows = pl.read_parquet(bpath).to_dicts() if bpath.exists() else []
    top_w = max((r["weight"] for r in brows), default=0.0) or 1.0
    for r in brows:
        r["name"] = names.get(r["isin"], r["ticker"])
        r["bar"] = round(r["weight"] / top_w * 100)
    invested = sum(r["weight"] for r in brows)
    blive_path = gold / "pick_basket_live.parquet"
    blive = (
        pl.read_parquet(blive_path)["net"].drop_nans().drop_nulls() if blive_path.exists() else None
    )
    from undercurrent import basket

    basket_diff: dict[str, Any] | None = None
    bw_path = gold / "pick_basket_weights.parquet"
    if bw_path.exists():
        bw = pl.read_parquet(bw_path)
        if not bw.is_empty() and {"day", "isin", "ticker"}.issubset(bw.columns):
            bw_days = sorted(bw["day"].drop_nulls().unique().to_list())
            if len(bw_days) >= 2:
                prev_day, curr_day = bw_days[-2], bw_days[-1]
                prev_rows = {
                    str(r["isin"]): r
                    for r in bw.filter(pl.col("day") == prev_day).iter_rows(named=True)
                }
                curr_rows = {
                    str(r["isin"]): r
                    for r in bw.filter(pl.col("day") == curr_day).iter_rows(named=True)
                }
                prev_set, curr_set = set(prev_rows), set(curr_rows)

                def _diff_item(isin_val: str, row_d: dict[str, Any]) -> dict[str, Any]:
                    tkr = str(row_d.get("ticker") or isin_val)
                    return {
                        "isin": isin_val,
                        "ticker": tkr,
                        "name": names.get(isin_val, tkr),
                        "slug": None,
                    }

                basket_diff = {
                    "prev_week": prev_day,
                    "added": [
                        _diff_item(i, curr_rows[i])
                        for i in sorted(
                            curr_set - prev_set, key=lambda k: str(curr_rows[k].get("ticker") or k)
                        )
                    ],
                    "removed": [
                        _diff_item(i, prev_rows[i])
                        for i in sorted(
                            prev_set - curr_set, key=lambda k: str(prev_rows[k].get("ticker") or k)
                        )
                    ],
                    "kept_n": len(curr_set & prev_set),
                }

    ctx["basket"] = {
        "rows": brows,
        "invested": invested,
        "wig": max(0.0, 1.0 - invested),
        "max_names": basket.N,
        "keep": basket.KEEP,
        "max_per_sector": basket.MAX_PER_SECTOR,
        "live_total": float((1 + blive).product() - 1)
        if blive is not None and blive.len()
        else None,
        "live_weeks": blive.len() if blive is not None else 0,
        "diff": basket_diff,
    }
    bpath_bt = gold / "pick_basket_backtest.parquet"
    bbt = pl.read_parquet(bpath_bt) if bpath_bt.exists() else pl.DataFrame()
    by_day = dict(zip(bbt["day"], bbt["net"], strict=True)) if bbt.height else {}
    bt_basket = [by_day.get(d, math.nan) for d in bt["day"].to_list()] if bt.height else []
    if bt.height:
        dates = bt["day"].to_list()
        ctx["backtest_chart"] = {
            lang: pages.lines_svg(
                [
                    (
                        "l-pick",
                        i18n.tr(lang)("The basket, after costs"),
                        _cum(bt_basket),
                    ),
                    (
                        "l-top",
                        i18n.tr(lang)("The single pick, after costs"),
                        _cum(bt["net"].to_list()),
                    ),
                    ("l-all", i18n.tr(lang)("All liquid stocks"), _cum(bt["basket"].to_list())),
                ],
                dates,
                lang,
                i18n.tr(lang)("Out-of-sample result against WIG"),
            )
            for lang in i18n.LANGS
        }
    if not ctx["ready"]:
        return ctx
    top = scores.head(10).to_dicts()
    sparks = _spark_series(work, [r["isin"] for r in top], day, 60)
    best = max((abs(r["expected"]) for r in top), default=0.0) or 1.0
    for r in top:
        r["name"] = names.get(r["isin"], r["ticker"])
        r["spark"] = pages.spark_svg(sparks.get(r["isin"], []))
        r["bar"] = round(abs(r["expected"]) / best * 100)
    ctx["top"] = top
    # The stock of the week is the pick's decision, not the page's: the basket's best-ranked
    # name (or the top score, flagged, in a week without a basket).
    isin = summary.get("headline_isin") or top[0]["isin"]
    ctx["is_live"] = bool(summary.get("headline_live"))
    ctx["held_since"] = summary.get("headline_since")
    row = scores.filter(pl.col("isin") == isin)
    pick_row = row.row(0, named=True) if row.height else None
    ctx["pick"] = {
        "isin": isin,
        "ticker": pick_row["ticker"] if pick_row else summary.get("headline_ticker"),
        "weight": summary.get("headline_weight"),
        "source": summary.get("headline_source"),
        "name": names.get(isin, isin),
        "row": pick_row,
        "rank": pick_row["rank"] if pick_row else None,
        "universe": scores.height,
        "xtb_url": xtb.read_links(data_dir).get(isin),
        "logo": getattr(logos.read_logos(data_dir).get(isin), "name", None),
    }
    ctx["pick"]["initials"], ctx["pick"]["hue"] = pages.monogram(ctx["pick"]["ticker"])
    # the adopted model's own features (pick_model.parquet), not a list of the page's own
    features = [m["feature"] for m in model if f"c_{m['feature']}" in scores.columns]
    if pick_row is not None:
        contrib = sorted(
            ((f, pick_row[f"c_{f}"], pick_row[f"f_{f}"]) for f in features),
            key=lambda t: -abs(t[1]),
        )

        def _empirical_above(feat: str, val: Any) -> int | None:
            if val is None or not math.isfinite(float(val)):
                return None
            col_name = f"f_{feat}"
            if col_name not in scores.columns:
                return None
            vals = scores[col_name].drop_nulls().drop_nans().to_numpy()
            if len(vals) < 2:
                return None
            return round(float((vals < float(val)).mean()) * 100)

        ctx["pick"]["why"] = [
            {
                "feature": f,
                "contribution": c,
                "value": v,
                # exact share of liquid stocks strictly below this value (handles tied zeros)
                "above": _empirical_above(f, v),
            }
            for f, c, v in contrib[:6]
            if c
        ]
        biggest = max((abs(w["contribution"]) for w in ctx["pick"]["why"]), default=0.0) or 1.0
        for w in ctx["pick"]["why"]:
            w["bar"] = round(abs(w["contribution"]) / biggest * 100)
    s = _series(work, isin, day, 252)
    ctx["pick"]["last_close"], ctx["pick"]["last_date"] = s["last_close"], s["last_date"]
    if s["dates"]:
        from undercurrent.study import signal_key as _key

        marks = []
        first = s["dates"][0]
        for r in reports.filter(
            (pl.col("isin") == isin)
            & (pl.col("pub_date") >= first)
            & pl.col("signal_type").is_in(["insider_tx", "holder_threshold", "inside_info"])
        ).iter_rows(named=True):
            marks.append((r["pub_date"], _key(r["signal_type"], r["subtype"], r["insider_side"])))
        ctx["pick"]["chart"] = {
            lang: pages.spotlight_svg(
                s["dates"],
                _cum(s["stock"]),
                _cum(s["wig"]),
                [(d, label_for(k, lang)) for d, k in marks],
                ctx["pick"]["ticker"] or isin,
                lang,
            )
            for lang in i18n.LANGS
        }
        rets = {}
        for label, n in (("1m", 21), ("3m", 63), ("6m", 126), ("12m", 252)):
            st, wg = s["all_stock"][-n:], s["all_wig"][-n:]
            if len(st) == n:
                rets[label] = (_cum(st)[-1] - _cum(wg)[-1], _cum(st)[-1])
        ctx["pick"]["returns"] = rets
    # The forecast's own band (pick.py), not a figure the page works out for itself.
    lo = (pick_row or {}).get("band_lo")
    ctx["pick"]["bad_case"] = float(lo) if lo is not None and math.isfinite(lo) else None
    with_pages = {e["report_id"] for e in events}
    since = day - timedelta(days=PICK_REPORT_DAYS)
    recent = reports.filter(
        (pl.col("isin") == isin) & pl.col("pub_date").is_between(since, day)
    ).sort("known_at", descending=True)
    from undercurrent.study import signal_key

    items = []
    for r in recent.iter_rows(named=True):
        is_event = r["signal_type"] in ("insider_tx", "holder_threshold", "inside_info")
        key = signal_key(r["signal_type"], r["subtype"], r["insider_side"])
        h = headline_horizon(key, by_key_h)
        items.append(
            {
                **r,
                "signal_key": key,
                "label_key": key if is_event else r["signal_type"],
                "is_event": is_event,
                "stat": by_key_h.get((key, h)) if is_event else None,
                "horizon": h,
                "slug": r["report_id"].replace(":", "-"),
                "has_page": r["report_id"] in with_pages,
            }
        )
    ctx["pick"]["reports"] = items
    if slugs is not None:
        _attach_pick_slugs(ctx, slugs)
    return ctx


def _tiers(worth: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Today's events worth a look as sections by verdict, groups by signal type.

    Every event of one signal type shares the same history, so a group shows it once and
    lists the companies under it. ``worth`` is already ranked; the order is kept.
    """
    out: list[dict[str, Any]] = []
    for v in WORTH_VERDICTS:
        groups: dict[str, dict[str, Any]] = {}
        for e in worth:
            if e["stat"]["verdict"] != v:
                continue
            g = groups.setdefault(
                e["signal_key"],
                {"key": e["signal_key"], "stat": e["stat"], "horizon": e["horizon"], "events": []},
            )
            g["events"].append(e)
        if groups:
            n = sum(len(g["events"]) for g in groups.values())
            out.append({"verdict": v, "groups": list(groups.values()), "n": n})
    return out


def _add_company_context(
    work: Path,
    data_dir: Path,
    day: date,
    reports: pl.DataFrame,
    events: list[dict[str, Any]],
    sessions: list[date],
) -> None:
    """Report text, the stock's price context, its other reports and an XTB link, per event."""
    from undercurrent.transform import duckdb_path

    isins = sorted({e["isin"] for e in events if e.get("isin")})
    hist: dict[str, pages.PriceHistory] = {}
    wig: dict[date, float] = {}
    if isins:
        first = min(e["pub_date"] for e in events) - timedelta(days=200)
        con = duckdb.connect(str(duckdb_path(work)))
        try:
            px = con.execute(
                "select isin, trade_date, close, adj_close, adj_ret, coalesce(value_pln, 0) "
                "from adjusted_prices where list_contains(?, isin) and trade_date >= ? "
                "and trade_date <= ? order by isin, trade_date",
                [isins, first, day],
            ).fetchall()
            wig = {
                d: float(r)
                for d, r in con.execute(
                    "select trade_date, wig_ret from benchmark_returns "
                    "where wig_ret is not null and trade_date >= ? and trade_date <= ?",
                    [first, day],
                ).fetchall()
            }
        finally:
            con.close()
        for isin, d, close, adj, ret, val in px:
            h = hist.setdefault(isin, pages.PriceHistory([], [], [], [], []))
            h.dates.append(d)
            h.close.append(float(close))
            h.adj_close.append(float(adj))
            h.ret.append(None if ret is None else float(ret))
            h.turnover.append(float(val))
    state = _state_rows(work, isins, day)
    forecasts = _forecast_rows(work, day)
    effects = _effect_rows(work, day)
    links = xtb.read_links(data_dir)
    with_pages = {e["report_id"] for e in events}
    by_isin = {
        k[0]: v
        for k, v in reports.filter(pl.col("isin").is_not_null())
        .sort("published_at_local", descending=True)
        .partition_by("isin", as_dict=True)
        .items()
    }
    for e in events:
        text = pages.clean_report_text(e.get("body_text"))
        e["full_text"] = text
        e["lead"] = pages.report_lead(text)
        e["amounts"] = pages.money_amounts(text)
        e["xtb_url"] = links.get(e.get("isin") or "")
        isin = e.get("isin") or ""
        e["company"] = _company(
            e, hist.get(isin), wig, sessions, day, state.get(isin), forecasts.get(isin)
        )
        e["effect"] = effects.get(e["signal_key"]) or effects.get("*")
        same = by_isin.get(e.get("isin"))
        e["history"] = []
        if same is not None:
            rows = same.filter(
                (pl.col("report_id") != e["report_id"]) & (pl.col("pub_date") <= day)
            ).head(COMPANY_HISTORY)
            for r in rows.iter_rows(named=True):
                e["history"].append(
                    {
                        **r,
                        "slug": r["report_id"].replace(":", "-"),
                        "has_page": r["report_id"] in with_pages,
                    }
                )


def _state_rows(work: Path, isins: list[str], day: date) -> dict[str, pl.DataFrame]:
    """The market state's rows for these stocks up to ``day``, per stock (none without it)."""
    path = work / "gold" / "market_state.parquet"
    if not isins or not path.exists():
        return {}
    cols = ["isin", "trade_date", "surprise", "sigma_20", "cost", "liquidity_tier"]
    cols += ["median_close", "median_turnover"]
    df = (
        pl.scan_parquet(path)
        .select(cols)
        .filter(pl.col("isin").is_in(isins) & (pl.col("trade_date") <= day))
        .sort(["isin", "trade_date"])
        .collect()
    )
    return {str(k[0]): v for k, v in df.partition_by("isin", as_dict=True).items()}


def _forecast_rows(work: Path, day: date) -> dict[str, dict[str, Any]]:
    """The forecast per stock (``pick_scores``), if it is this run's (as of ``day``)."""
    gold = work / "gold"
    if not (gold / "pick_scores.parquet").exists() or not (gold / "pick_summary.parquet").exists():
        return {}
    summary = pl.read_parquet(gold / "pick_summary.parquet").row(0, named=True)
    from undercurrent.study import as_of_for

    if summary.get("as_of") != as_of_for(day):  # a work dir left over from another day
        return {}
    scores = pl.read_parquet(gold / "pick_scores.parquet")
    n = scores.height
    return {r["isin"]: {**r, "universe": n} for r in scores.iter_rows(named=True)}


def _effect_rows(work: Path, day: date) -> dict[str, dict[str, Any]]:
    """Each kind of report's shrunk effect in use on ``day`` (``signal_effect.py``)."""
    path = work / "gold" / "signal_effects.parquet"
    if not path.exists():
        return {}
    df = pl.read_parquet(path).filter(pl.col("year") <= day.year)
    if not df.height:
        return {}
    df = df.filter(pl.col("year") == df["year"].max())
    return {r["signal_key"]: r for r in df.iter_rows(named=True)}


def _finite(x: Any) -> float | None:
    return float(x) if x is not None and math.isfinite(x) else None


def _company(
    e: dict[str, Any],
    h: pages.PriceHistory | None,
    wig: dict[date, float],
    sessions: list[date],
    day: date,
    st: pl.DataFrame | None = None,
    fc: dict[str, Any] | None = None,
) -> pages.CompanyContext:
    """Price, reaction, liquidity and result since entry of the stock of one event.

    Liquidity, the day-0 surprise, σ, cost and the forecast come from the shared layers
    (the market state and the pick) when they exist; the page computes none of them.
    """
    c = pages.CompanyContext()
    if h is None or not h.dates:
        return c
    c.last_close, c.last_date = h.close[-1], h.dates[-1]
    d0 = e.get("day0")
    ref = d0 if d0 is not None and d0 <= day else e["pub_date"]
    before = st.filter(pl.col("trade_date") < ref) if st is not None else None
    if before is not None and before.height and before["liquidity_tier"][-1] is not None:
        last = before.row(-1, named=True)
        c.median_close = _finite(last["median_close"])
        c.median_turnover = _finite(last["median_turnover"])
        c.tier = last["liquidity_tier"]
        c.buyable = c.tier != "thin"
    else:
        c.median_close, c.median_turnover, c.buyable = pages.liquidity(h, ref)
    if c.buyable is None:  # no history before the event (a hole in the lake): use the latest
        c.median_close, c.median_turnover, c.buyable = pages.liquidity(
            h, h.dates[-1] + timedelta(days=1)
        )
    if st is not None and st.height:
        if d0 is not None:
            on = st.filter(pl.col("trade_date") == d0)
            c.surprise = _finite(on["surprise"][0]) if on.height else None
        latest = st.row(-1, named=True)
        c.sigma_20, c.cost = _finite(latest["sigma_20"]), _finite(latest["cost"])
    c.forecast = fc
    if d0 is not None and d0 in h.dates and d0 in wig:
        c.day0_ret, c.day0_wig = h.ret[h.dates.index(d0)], wig[d0]
    entry = e.get("entry_date")
    if entry is not None and entry <= day:
        c.since_entry, c.since_sessions = pages.realised_excess(
            h, wig, sessions, entry, e["horizon"]
        )
    c.spark = {lang: pages.sparkline_svg(h, day, d0, lang) for lang in i18n.LANGS}
    return c


def _track_record(archived: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """How the archive's events have done since entry so far, per verdict of their type.

    One event per stock, signal and day 0. Most windows are still open: an early read on a
    small sample, and the page says so.
    """
    seen: set[tuple[Any, ...]] = set()
    by_v: dict[str, list[float]] = {}
    for e in archived:
        st = e.get("stat")
        c = e.get("company")
        if not st or c is None or c.since_entry is None:
            continue
        k = (e.get("isin"), e["signal_key"], e.get("day0"))
        if k in seen:
            continue
        seen.add(k)
        by_v.setdefault(st["verdict"], []).append(c.since_entry)
    out = []
    for v in (*WORTH_VERDICTS, "noise", "too_few"):
        xs = by_v.get(v)
        if xs:
            out.append(
                {
                    "verdict": v,
                    "n": len(xs),
                    "mean": sum(xs) / len(xs),
                    "better": sum(1 for x in xs if x > 0) / len(xs),
                }
            )
    return out


# --------------------------------------------------------------------------- site


def _env(lang: str = "en") -> Environment:
    env = Environment(
        loader=FileSystemLoader(SITE_DIR / "templates"),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    _ = i18n.tr(lang)
    # monograms only; _render_lang swaps in the site's icon files
    env.globals["icon"] = lambda isin, ticker, assets, big=False: icon_html(
        None, ticker, assets, big=big
    )

    def term(key: str, text: Any = None) -> Markup:
        """A technical term that shows its definition on hover (terms.py, terms.js)."""
        shown = terms.label(key, lang) if text is None else text
        return tip(shown, terms.definition(key, lang))

    env.globals |= {
        "term": term,
        "tip": tip,
        "glossary_terms": terms.glossary(lang),
        "how_anchor": lambda key: terms.HOW.get(key),
        "define": lambda key: terms.definition(key, lang),
    }

    def lookup(table: dict[str, dict[str, str]]) -> Any:
        return lambda k: table[lang].get(k or "", k or "—") if k else "—"

    env.filters |= {
        "pct": lambda x: pct(x, lang),
        "share": lambda x: pct(x, lang, sign=False),
        "num": lambda x: num(x, lang),
        "short_pln": lambda x: short_pln(x, lang),
        "tone": tone,
        "label": lambda k: label_for(k, lang),
        "basis": lambda k: i18n.BASIS_LABELS[lang].get((k or "").split(":")[0], ""),
        "verdict": lookup(i18n.VERDICT_LABELS),
        "role": lookup(i18n.ROLE_LABELS),
        "side": lookup(i18n.SIDE_LABELS),
        "venue": lambda k: i18n.VENUE_LABELS[lang].get(k, k) if k else "",
        "fact": lambda r: _fact_line(r, lang),
        "chart": lambda p, entry=1, horizon=None: car_chart_svg(
            p, lang=lang, entry=entry, horizon=horizon
        ),
        "summary": lambda stat, h: pages.plain_summary(stat, h, lang),
        "company": pages.company_name,
        "featval": lambda f, v: pages.feature_value(f, v, lang),
        "feature": lambda f: i18n.FEATURE_LABELS[lang].get(f, f),
        "pickverdict": lambda v: i18n.PICK_VERDICTS[lang].get(v or "", v or ""),
        "pickexplain": lambda v: i18n.PICK_EXPLAIN[lang].get(v or "", ""),
        "period": lambda h: pages.horizon_words(h, lang),
        "explain": lambda v: i18n.VERDICT_EXPLAIN[lang].get(v or "", ""),
        "tier": lambda v: i18n.TIER_TITLES[lang].get(v or "", ""),
        "setup_lines": lambda presets: {p: _setup_line(r, lang) for p, r in presets.items()},
        "dm": lambda d: f"{d:%d.%m}" if d else "",
        "longdate": lambda d: i18n.long_date(d, lang),
        "health": lambda bits: health_text(bits, lang),
        "decimal": lambda x, d=2: (
            "—"
            if not isinstance(x, int | float) or (isinstance(x, float) and math.isnan(x))
            else i18n.group_digits(f"{x:,.{d}f}", lang)
        ),
        "pct2": lambda x: i18n.pct(x, lang, digits=2),
        "qval": lambda q: (
            "—"
            if not isinstance(q, int | float) or (isinstance(q, float) and math.isnan(q))
            else ("< " + i18n.group_digits("0.01", lang))
            if q < 0.01
            else i18n.group_digits(f"{q:.2f}", lang)
        ),
    }
    env.globals |= {
        "tz": WARSAW,
        "_": _,
        "lang": lang,
        "plural": lambda n, key: i18n.plural(lang, n, key),
        "ring": lambda rank, universe: pages.ring_svg(rank, universe, lang),
        "rrg": lambda rows: sectors.rrg_svg(
            rows,
            lang,
            {
                k: _(t)
                for k, t in (
                    ("leading", "Leading"),
                    ("weakening", "Weakening"),
                    ("lagging", "Lagging"),
                    ("improving", "Improving"),
                    ("trend", "Relative trend"),
                    ("momentum", "Momentum"),
                    ("chart", "Sector rotation against WIG"),
                )
            },
        ),
        "sector_label": lambda k: sectors.LABELS[lang].get(k, k),
        "stock_meta_desc": lambda s, row=None, val=None: _stock_meta_desc(s, row, val, lang),
        "event_meta_desc": lambda e: _event_meta_desc(e, lang),
    }
    return env


def _site_base_path(site_url: str) -> str:
    """Normalized URL path prefix with leading and trailing ``/`` (e.g. ``/undercurrent/``)."""
    raw = urlparse(site_url).path.strip("/")
    return f"/{raw}/" if raw else "/"


def _stock_meta_desc(
    s: dict[str, Any],
    row: dict[str, Any] | None,
    val: dict[str, Any] | None,
    lang: str,
) -> str:
    """Localized meta description for a stock analysis page."""
    ticker = str(s.get("ticker") or s.get("isin") or "")
    comp = pages.company_name(str(s.get("name") or ""))
    head = f"{ticker} ({comp})" if comp and comp.upper() != ticker.upper() else ticker
    market = "NewConnect" if s.get("market") == "NC" else "GPW"
    bits = [head]
    close = (row or {}).get("close")
    if isinstance(close, int | float) and math.isfinite(float(close)):
        bits.append(f"{i18n.group_digits(f'{float(close):,.2f}', lang)} PLN")
    sector = str((val or {}).get("sector") or "").strip()
    if sector:
        bits.append(sector)
    pe = (val or {}).get("pe")
    if isinstance(pe, int | float) and math.isfinite(float(pe)) and float(pe) > 0:
        pe_lbl = "C/Z" if lang == "pl" else "P/E"
        bits.append(f"{pe_lbl} {i18n.group_digits(f'{float(pe):,.1f}', lang)}")
    tail = i18n.tr(lang)("stock_meta_tail", m=market)
    return f"{' · '.join(bits)} — {tail}"


def _event_meta_desc(e: dict[str, Any], lang: str) -> str:
    """Localized meta description for an ESPI/EBI event page."""
    ticker = str(e.get("ticker") or e.get("short_name") or "—")
    label_key = str(e.get("label_key") or e.get("signal_key") or e.get("signal_type") or "other")
    sig_label = label_for(label_key, lang)
    pub_date = e.get("pub_date") or str(e.get("published_at_local") or "")[:10]
    fact = " ".join(_fact_line(e, lang).split())
    prefix = f"{ticker} · {sig_label} ({pub_date}): " if pub_date else f"{ticker} · {sig_label}: "
    desc = prefix + fact
    return f"{desc[:199].rstrip()}…" if len(desc) > 200 else desc


def tip(text: Any, definition: str) -> Markup:
    """``text`` with ``definition`` in a hover panel; the ``title`` is the no-JS fallback."""
    return Markup('<span class="term" tabindex="0" title="{}">{}</span>').format(definition, text)


def icon_html(
    file: Path | str | None, ticker: str | None, assets: str, *, big: bool = False
) -> Markup:
    """A stock's icon (its file under ``logos/``), or a coloured monogram without one."""
    cls = "tlogo tlogo-l" if big else "tlogo"
    if file:
        name = file.name if isinstance(file, Path) else file
        kind = " tlogo-png" if name.endswith(".png") else ""
        return Markup(
            '<img class="{}{}" src="{}logos/{}" alt="" loading="lazy" decoding="async">'
        ).format(cls, kind, assets, name)
    initials, hue = pages.monogram(ticker)
    return Markup('<span class="{} tmono" style="--h: {}" aria-hidden="true">{}</span>').format(
        cls, hue, initials
    )


def _render_lang(ctx: SiteContext, out: Path, lang: str) -> list[Path]:
    """Render every page of one language. Polish lives at the root, others in ``<lang>/``."""
    default = lang == i18n.DEFAULT_LANG
    other_code = "en" if default else i18n.DEFAULT_LANG
    base = out if default else out / lang
    (base / "event").mkdir(parents=True, exist_ok=True)
    env = _env(lang)
    env.globals["icon"] = lambda isin, ticker, assets, big=False: icon_html(
        ctx.logos.get(isin or ""), ticker, assets, big=big
    )
    up = "" if default else "../"  # from a top-level page of this language to the site root
    written: list[Path] = []
    _ = i18n.tr(lang)

    base_path = _site_base_path(ctx.site_url)

    def write(name: str, template: str, depth: int = 0, **kw: Any) -> None:
        to_lang_root = "../" * depth
        to_site_root = to_lang_root + up
        other = f"{to_site_root}en/{name}" if default else f"{to_site_root}{name}"
        canon = feeds.canonical_url(ctx.site_url, name, lang)
        other_abs = feeds.canonical_url(ctx.site_url, name, other_code)
        default_abs = feeds.canonical_url(ctx.site_url, name, i18n.DEFAULT_LANG)
        render_kw: dict[str, Any] = {
            "ctx": ctx,
            "root": to_lang_root,
            "assets": to_site_root,
            "base_path": base_path,
            "other_lang_url": other,
            "other_lang": other_code,
            "canonical_url": canon,
            "other_lang_abs_url": other_abs,
            "default_lang_abs_url": default_abs,
        }
        render_kw.update(kw)
        text = env.get_template(template).render(**render_kw)
        (base / name).write_text(text, encoding="utf-8")
        written.append(base / name)

    tool = ctx.tool
    kinds = {k: label_for(k, lang) for k in i18n.SIGNAL_LABELS[lang]}
    market_desc = _("meta_market")
    write(
        "index.html",
        "market.html",
        page="market",
        kinds=kinds,
        json_ld=feeds.site_json_ld(ctx.site_url, lang, market_desc),
    )
    write("reports.html", "today.html", page="reports")
    write("screener.html", "screener.html", page="screener")
    if tool is not None:
        (base / "stock").mkdir(parents=True, exist_ok=True)
        rows = {r["isin"]: r for r in tool.screener}
        peers_map: dict[str, list[dict[str, Any]]] = getattr(tool, "peers", None) or {}
        for st in tool.stocks:
            stock_rel = f"stock/{st['slug']}.html"
            stock_url = feeds.canonical_url(ctx.site_url, stock_rel, lang)
            row = rows.get(st["isin"])
            val = tool.valuation.get(st["isin"])
            stock_desc = _stock_meta_desc(st, row, val, lang)
            write(
                stock_rel,
                "stock.html",
                depth=1,
                page="stock",
                s=st,
                row=row,
                rk=tool.risk.get(st["isin"]),
                val=val,
                kinds=kinds,
                cal=(ctx.calendar or {}).get("by_isin", {}).get(st["isin"], []),
                own=(ctx.owners or {}).get("by_isin", {}).get(st["isin"], []),
                free_float=(ctx.owners or {}).get("free_float_by_isin", {}).get(st["isin"]),
                fin=ctx.financials.get(st["isin"]),
                peers=peers_map.get(st["isin"], []),
                div_hist=(ctx.calendar or {}).get("history_by_isin", {}).get(st["isin"], []),
                insiders=ctx.insiders.get(st["isin"]),
                stock_news=ctx.news_by_isin.get(st["isin"], []),
                json_ld=feeds.stock_json_ld(ctx.site_url, lang, st, stock_url, stock_desc),
            )
    for h in ctx.stats:
        write(f"signals-{h}d.html", "signals.html", page="signals", horizon=h)
    default_sig = base / f"signals-{HORIZON_DEFAULT}d.html"
    if default_sig.exists():
        shutil.copy(default_sig, base / "signals.html")
        written.append(base / "signals.html")
    else:
        write("signals.html", "signals.html", page="signals", horizon=HORIZON_DEFAULT)
    write("pipeline.html", "pipeline.html", page="pipeline")
    write("archive.html", "archive.html", page="archive")
    write("glossary.html", "glossary.html", page="glossary")
    write("how.html", "how.html", page="how")
    write("pick.html", "pick.html", page="pick")
    write("calendar.html", "calendar.html", page="calendar")
    write("dividends.html", "dividends.html", page="dividends")
    write("insiders.html", "insiders.html", page="insiders")
    write("owners.html", "owners.html", page="owners")
    for e in ctx.events:
        event_rel = f"event/{e['slug']}.html"
        event_url = feeds.canonical_url(ctx.site_url, event_rel, lang)
        event_desc = _event_meta_desc(e, lang)
        write(
            event_rel,
            "event.html",
            depth=1,
            page="event",
            e=e,
            kinds=kinds,
            json_ld=feeds.event_json_ld(ctx.site_url, lang, e, event_url, event_desc),
        )
    feed_file = base / "feed.xml"
    feed_file.write_text(feeds.render_atom_feed(ctx, lang), encoding="utf-8")
    written.append(feed_file)
    cal_file = base / "calendar.ics"
    cal_file.write_text(feeds.render_calendar_ics(ctx, lang), encoding="utf-8", newline="")
    written.append(cal_file)
    return written


def render_site(ctx: SiteContext, out: Path) -> list[Path]:
    """Write the static site into ``out``: Polish at the root, English under ``en/``."""
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SITE_DIR / "static", out / "static")
    favicon_ico = SITE_DIR / "static" / "favicon.ico"
    if favicon_ico.exists():
        shutil.copy(favicon_ico, out / "favicon.ico")
    if ctx.tool is not None and ctx.tool.staging.exists():
        shutil.copytree(ctx.tool.staging, out / "data")
    if ctx.logos:
        (out / "logos").mkdir()
        for src in ctx.logos.values():
            shutil.copy(src, out / "logos" / src.name)
    by_lang = {lang: _render_lang(ctx, out, lang) for lang in i18n.LANGS}
    written = [p for lang in i18n.LANGS for p in by_lang[lang]]

    base_path = _site_base_path(ctx.site_url)
    env_404 = _env(i18n.DEFAULT_LANG)
    env_404.globals["icon"] = lambda isin, ticker, assets, big=False: icon_html(
        ctx.logos.get(isin or ""), ticker, assets, big=big
    )
    not_found = out / "404.html"
    not_found.write_text(
        env_404.get_template("404.html").render(
            ctx=ctx,
            page="not_found",
            root=base_path,
            assets=base_path,
            base_path=base_path,
            other_lang="en",
            other_lang_url=f"{base_path}en/index.html",
        ),
        encoding="utf-8",
    )
    written.append(not_found)

    pl_rel_paths = [
        p.relative_to(out).as_posix() for p in by_lang[i18n.DEFAULT_LANG] if p.suffix == ".html"
    ]
    robots_file = out / "robots.txt"
    robots_file.write_text(feeds.render_robots(ctx.site_url), encoding="utf-8")
    written.append(robots_file)
    sitemap_file = out / "sitemap.xml"
    sitemap_file.write_text(
        feeds.render_sitemap(ctx.site_url, pl_rel_paths, ctx.day), encoding="utf-8"
    )
    written.append(sitemap_file)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return written


# --------------------------------------------------------------------------- telegram


def mover_line(timeline: Sequence[dict[str, Any]]) -> str:
    """The digest's line under a big mover: the session's first news that names an event.

    Among the items before the close that name an event (``event``: a filing that can move
    prices, or a headline naming results, a contract, a regulator…), filings come first since
    they come from the company, then the earliest by time, date-only items last. It is shown
    as the first news, with its time, and the rest is counted; the reader judges whether it
    fits the move. Headlines naming no event (features, interviews, the move itself) were
    most of the wrong causes in the coverage study, so they are only counted.
    """
    live = [x for x in timeline if not x.get("routine")]
    if not live:
        return "Nothing published since the previous close."
    named = [x for x in live if x.get("event") and not x.get("after_close")]
    if not named:
        n = len(live)
        return (
            f"{n} {'item' if n == 1 else 'items'} published, none naming an event before the close."
        )
    first = min(
        named,
        key=lambda x: (x["kind"] != "filing", x.get("precision", "minute") != "minute", x["at"]),
    )
    at = f" {first['time']}" if first.get("time") else ""
    more = f" (+{len(live) - 1} more)" if len(live) > 1 else ""
    return f"First news: {first['source']}{at} · {first['title'][:110]}{more}"


def digest_message(ctx: SiteContext, max_items: int = 5) -> tuple[str, dict[str, Any]]:
    """Telegram HTML message + inline keyboard for the nightly digest."""
    e = html.escape
    d = ctx.day
    head = f"{ctx.counts['reports']} reports"
    if ctx.reactions:
        head += (
            f" · {ctx.counts.get('moving_kinds', 0)} of kinds that move prices"
            f" · {len(ctx.moves)} big {'move' if len(ctx.moves) == 1 else 'moves'} today"
        )
    lines = [f"<b>GPW digest · {d:%a} {d.day} {d:%b}</b>", head, ""]
    # What happened: today's reports that came with a big move by the close.
    for item in ctx.moves[:max_items]:
        m = item["move"]
        lines.append(f"<b>{e(item['ticker'])}</b> · {e(item['label'])}: {e(item['fact'][:120])}")
        lines.append(f"Today: {pct(m['move'])} vs market ({m['z']:+.1f}σ)")
    if ctx.reactions and not ctx.moves:
        lines.append("No report today came with a big move (beyond ±2σ) by the close.")
    # Other big movers with the session's first news that names an event (``mover_line``),
    # headed as first news, not a cause: the coverage study could not name causes reliably.
    shown = {i["move"]["isin"] for i in ctx.moves[:max_items]}
    others = [m for m in ctx.movers if m["isin"] not in shown][:max_items]
    if others:
        lines += [
            "",
            "<i>Other big moves, with the first news of the session (not a stated cause):</i>",
        ]
    for m in others:
        move = f"{pct(m['move'])} vs market " if m["move"] is not None else ""
        lines.append(f"<b>{e(m['ticker'] or '')}</b> {move}({m['z']:+.1f}σ)")
        lines.append(e(mover_line(m["timeline"])))
    # What may still pay: kinds whose drift after the digest has held up in the past.
    if ctx.worth:
        lines += ["", "<i>Kinds that kept moving after the digest:</i>"]
    for item in ctx.worth[:max_items]:
        st = item["stat"]
        verdict = {
            "holds_up": "✓ holds up",
            "unconfirmed": "not confirmed out of sample",
            "eaten_by_costs": "eaten by costs",
            "untested": "not yet tested",
            "noise": "probably noise",
            "too_few": "too few events",
        }.get(st["verdict"], st["verdict"])
        lines.append(f"<b>{e(item['ticker'])}</b> · {e(item['label'])}: {e(item['fact'][:120])}")
        h = item.get("horizon", HORIZON_DEFAULT)
        lines.append(f"Past: {pct(st['mean_car'])} / {h}d after entry · n={st['n']} · {verdict}")
    pk = ctx.pick
    if pk and pk.get("ready") and pk.get("pick"):
        verdict = i18n.PICK_VERDICTS["en"].get(pk["summary"]["verdict"], "")
        lines += [
            "",
            f"Stock of the week: <b>{e(pk['pick']['ticker'] or '')}</b> · model: {verdict}",
        ]
    lines += ["", f"<i>{e(ctx.health)}</i>", "Not investment advice. Historical statistics only."]
    buttons = [{"text": "Tonight's reports", "url": f"{ctx.site_url}reports.html"}]
    # an event page for the first item that has one (only signal events have pages)
    linked = [i for i in ctx.moves if i.get("is_event")] + list(ctx.worth)
    if linked:
        first = linked[0]
        buttons.append(
            {
                "text": f"{first['ticker']} details",
                "url": f"{ctx.site_url}event/{first['slug']}.html",
            }
        )
    if ctx.movers:
        buttons.append({"text": "Big moves", "url": f"{ctx.site_url}reports.html#bigmoves-h"})
    return "\n".join(lines), {"inline_keyboard": [buttons]}


TELEGRAM_MAX_CHARS = 4096
TELEGRAM_RETRY_PAUSES_S: tuple[float, ...] = (2.0, 5.0)
DIGEST_CACHE_FILE = "digest_telegram.json"


def has_telegram_env() -> bool:
    """True when either Telegram credential variable is set in the environment."""
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_CHAT_ID"))


def _truncate_telegram_html(text: str, limit: int = TELEGRAM_MAX_CHARS) -> str:
    """Fit ``text`` within Telegram's 4096-char limit without slicing HTML tags mid-line."""
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    note = "<i>… (truncated; full list on the site)</i>"
    tail = lines[-2:] if len(lines) >= 3 else []
    tail_str = "\n".join([note, *tail]) if tail else note
    budget = limit - len(tail_str) - 1
    if budget <= 0:
        plain = html.unescape(text)
        return html.escape(plain[: max(1, limit - 10)]) + "…"
    kept: list[str] = []
    used = 0
    for ln in lines[: len(lines) - len(tail)]:
        extra = len(ln) + (1 if kept else 0)
        if used + extra > budget:
            break
        kept.append(ln)
        used += extra
    if not kept:
        plain = html.unescape(text)
        return html.escape(plain[: max(1, limit - 10)]) + "…"
    return "\n".join([*kept, tail_str])


def send_telegram(
    text: str,
    markup: dict[str, Any] | None = None,
    transport: httpx.BaseTransport | None = None,
    *,
    retry_pauses_s: tuple[float, ...] | None = None,
    sleep: Callable[[float], None] = time_mod.sleep,
) -> bool:
    """POST a message to the configured chat. Returns False (and logs) if not configured."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token and not chat:
        log.warning("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID); skipping")
        return False
    if not token or not chat:
        log.error(
            "Telegram partially configured: both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID required"
        )
        return False
    text = _truncate_telegram_html(text)
    payload: dict[str, Any] = {
        "chat_id": chat,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if markup:
        payload["reply_markup"] = json.dumps(markup)
    pauses = (
        retry_pauses_s
        if retry_pauses_s is not None
        else (() if transport is not None else TELEGRAM_RETRY_PAUSES_S)
    )
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    with httpx.Client(timeout=30, transport=transport) as c:
        for attempt in range(len(pauses) + 1):
            try:
                r = c.post(url, data=payload)
            except httpx.TransportError as exc:
                log.warning(
                    "Telegram transport error (attempt %d): %s", attempt + 1, type(exc).__name__
                )
                if attempt < len(pauses):
                    sleep(pauses[attempt])
                    continue
                log.error("Telegram send failed after %d attempt(s)", attempt + 1)
                return False
            if r.status_code != 200:
                # never echo the URL (it contains the token)
                if attempt < len(pauses) and (r.status_code == 429 or r.status_code >= 500):
                    wait = pauses[attempt]
                    if r.status_code == 429:
                        try:
                            ra = float(r.json().get("parameters", {}).get("retry_after", wait))
                            wait = min(max(ra, wait), 30.0)
                        except (ValueError, AttributeError):
                            pass
                    log.warning(
                        "Telegram HTTP %s (attempt %d); retrying in %.1fs",
                        r.status_code,
                        attempt + 1,
                        wait,
                    )
                    sleep(wait)
                    continue
                log.error("Telegram send failed: HTTP %s %s", r.status_code, r.text[:200])
                return False
            try:
                body = r.json()
            except ValueError:
                log.error("Telegram send failed: non-JSON HTTP 200 %s", r.text[:200])
                return False
            if not isinstance(body, dict) or body.get("ok") is not True:
                log.error("Telegram API rejected message: %s", r.text[:200])
                return False
            log.info("Telegram message sent (%d chars)", len(text))
            return True
    return False


def send_alert(message: str) -> bool:
    """Short alert instead of the digest (job failed or data stale)."""
    return send_telegram(f"⚠️ <b>Undercurrent alert</b>\n{html.escape(message)}")


def digest_markdown(ctx: SiteContext) -> str:
    """Plain archive copy of the digest (committed to main as digests/YYYY/MM/DD.md)."""
    text, _ = digest_message(ctx)
    import re

    md = re.sub(r"</?b>", "**", text)
    md = re.sub(r"</?i>", "_", md)
    return html.unescape(md) + "\n"


def publish(
    work: Path,
    data_dir: Path,
    day: date,
    *,
    out: Path = Path("_site"),
    digest_dir: Path = Path("digests"),
    send: bool = True,
    site_url: str | None = None,
    digest: bool = True,
) -> SiteContext:
    """Render the site and (optionally) archive and send the digest.

    ``digest=False`` (an exchange holiday) renders the site only: the day's reports go into
    the next session's digest, so no digest file is written for this day.
    """
    ctx = gather(work, data_dir, day, site_url or os.environ.get("SITE_URL", DEFAULT_SITE_URL))
    files = render_site(ctx, out)
    log.info("site: %d pages in %s", len(files), out)
    text, markup = digest_message(ctx)
    if digest:
        work.mkdir(parents=True, exist_ok=True)
        (work / DIGEST_CACHE_FILE).write_text(
            json.dumps(
                {"day": day.isoformat(), "text": text, "markup": markup},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    if send:
        ok = send_telegram(text, markup)
        if not ok and has_telegram_env():
            raise RuntimeError(f"Telegram digest delivery failed for {day}")
    if digest:
        arch = digest_dir / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}.md"
        arch.parent.mkdir(parents=True, exist_ok=True)
        arch.write_text(digest_markdown(ctx), encoding="utf-8")
    return ctx


def send_cached_digest(
    work: Path,
    data_dir: Path,
    day: date,
    *,
    site_url: str | None = None,
) -> bool:
    """Send the digest cached by ``publish(..., send=False)`` (or gather if missing)."""
    from undercurrent import gpw_calendar

    if gpw_calendar.closed_reason(day):
        log.info("%s: GPW closed; no digest to send", day)
        return True
    runs = lake.read_state(data_dir, "runs")
    if runs is not None and runs.height:
        mine = runs.filter(pl.col("run_date") == day).sort("started_at")
        if mine.height and "no GPW session" in (mine.row(-1, named=True).get("notes") or ""):
            log.info("%s: no GPW session data; skipping digest send", day)
            return True
    cache = work / DIGEST_CACHE_FILE
    text: str
    markup: dict[str, Any]
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("day") == day.isoformat():
            text, markup = cached["text"], cached["markup"]
        else:
            ctx = gather(
                work, data_dir, day, site_url or os.environ.get("SITE_URL", DEFAULT_SITE_URL)
            )
            text, markup = digest_message(ctx)
    else:
        ctx = gather(work, data_dir, day, site_url or os.environ.get("SITE_URL", DEFAULT_SITE_URL))
        text, markup = digest_message(ctx)
    ok = send_telegram(text, markup)
    if not ok and has_telegram_env():
        raise RuntimeError(f"Telegram digest delivery failed for {day}")
    return ok


def expected_run_date(now: datetime) -> date:
    """Latest session day whose nightly run should have finished by ``now`` (20:15 Warsaw).

    Weekends and exchange holidays have no run due.
    """
    from undercurrent import gpw_calendar

    local = now.astimezone(WARSAW)
    day = local.date()
    if local.strftime("%H:%M") < "20:15":
        day -= timedelta(days=1)
    return gpw_calendar.last_session(day)


def is_stale(data_dir: Path, now: datetime | None = None) -> str | None:
    """Reason string if the latest due weekday run hasn't cleanly succeeded, else None."""
    today = expected_run_date(now or datetime.now(UTC))
    runs = lake.read_state(data_dir, "runs")
    if runs is None or runs.height == 0:
        return "no runs recorded"
    today_runs = runs.filter(pl.col("run_date") == today).sort("started_at")
    if today_runs.filter(pl.col("status") == "ok").height > 0:
        return None
    degraded = today_runs.filter(pl.col("status") == "degraded")
    if degraded.height > 0:
        notes = degraded.row(-1, named=True).get("notes") or "see run log"
        return f"run for {today} was degraded ({notes})"
    last = str(runs["run_date"].max())
    return f"no successful run for {today} (last run date: {last})"
