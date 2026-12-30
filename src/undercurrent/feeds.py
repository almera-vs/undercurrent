"""SEO, Atom 1.0 syndication, RFC 5545 iCalendar, and Schema.org JSON-LD generators.

All outputs are built with the Python standard library only so static site generation adds
zero runtime dependencies and zero external requests.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr as xml_quoteattr
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from undercurrent import i18n


def _last_sunday(year: int, month: int) -> int:
    return 31 - (date(year, month, 31).weekday() + 1) % 7


class _WarsawFallbackTz(tzinfo):
    """EU CET/CEST fallback when IANA ``tzdata`` is unavailable on Windows."""

    def _is_dst(self, dt: datetime | None) -> bool:
        if dt is None:
            return False
        naive = dt.replace(tzinfo=None)
        start = datetime(dt.year, 3, _last_sunday(dt.year, 3), 2, 0, 0)
        end = datetime(dt.year, 10, _last_sunday(dt.year, 10), 3, 0, 0)
        return start <= naive < end

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=2 if self._is_dst(dt) else 1)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1 if self._is_dst(dt) else 0)

    def tzname(self, dt: datetime | None) -> str:
        return "CEST" if self._is_dst(dt) else "CET"


def _load_warsaw_tz() -> tzinfo:
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return _WarsawFallbackTz()


WARSAW: tzinfo = _load_warsaw_tz()

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
XHTML_NS = "http://www.w3.org/1999/xhtml"
ATOM_NS = "http://www.w3.org/2005/Atom"

_EXCLUDED_SITEMAP_PATHS = frozenset({"404.html", "signals.html"})
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")

_FEED_STRINGS: dict[str, dict[str, str]] = {
    "pl": {
        "feed_title": "Undercurrent · Raporty i sygnały GPW",
        "feed_subtitle": "Wieczorny radar zdarzeń ESPI/EBI z GPW i NewConnect.",
        "pick_title": "Spółka tygodnia: {ticker}",
        "pick_summary": "{name} — wybór modelu na tydzień od {week}{verdict}.",
        "cal_name": "Undercurrent · Kalendarz GPW",
        "ex_div": "Dzień bez dywidendy",
        "pay_div": "Wypłata dywidendy",
        "results": "Wyniki",
        "zwz": "ZWZ",
        "nwz": "NWZ",
        "wz": "Walne zgromadzenie",
        "stage_resolved": "uchwalona",
        "stage_proposed": "proponowana",
        "stage_interim": "zaliczkowa",
        "record_date": "dzień dywidendy",
        "pay_date": "wypłata",
        "ex_date": "odcięcie",
        "yield_label": "stopa",
        "scheduled_report": "Zapowiedziana publikacja raportu okresowego",
        "meeting_desc": "Zwołane walne zgromadzenie akcjonariuszy",
    },
    "en": {
        "feed_title": "Undercurrent · GPW & NewConnect reports",
        "feed_subtitle": "Nightly GPW and NewConnect ESPI/EBI event radar.",
        "pick_title": "Stock of the week: {ticker}",
        "pick_summary": "{name} — model selection for the week of {week}{verdict}.",
        "cal_name": "Undercurrent · GPW Calendar",
        "ex_div": "Ex-dividend",
        "pay_div": "Dividend payment",
        "results": "Results",
        "zwz": "AGM",
        "nwz": "EGM",
        "wz": "General meeting",
        "stage_resolved": "approved",
        "stage_proposed": "proposed",
        "stage_interim": "interim",
        "record_date": "record date",
        "pay_date": "payment",
        "ex_date": "ex-date",
        "yield_label": "yield",
        "scheduled_report": "Scheduled periodic report publication",
        "meeting_desc": "Convened general meeting of shareholders",
    },
}

_PERIOD_LABELS: dict[str, dict[str, str]] = {
    "pl": {
        "q1": "Q1",
        "q2": "Q2",
        "q3": "Q3",
        "q4": "Q4",
        "h1": "I półrocze",
        "annual": "Raport roczny",
    },
    "en": {
        "q1": "Q1",
        "q2": "Q2",
        "q3": "Q3",
        "q4": "Q4",
        "h1": "H1",
        "annual": "Annual report",
    },
}

_FACT_SIDE_EN: dict[str, str] = {
    "buy": "bought",
    "sell": "sold",
    "pledge": "pledged",
    "mixed": "traded",
    "gift": "gave away",
    "incentive": "was granted",
}


def _norm_lang(lang: str) -> str:
    return lang if lang in _FEED_STRINGS else i18n.DEFAULT_LANG


def _base_url(site_url: str) -> str:
    cleaned = site_url.strip()
    if not cleaned:
        return "/"
    return f"{cleaned.rstrip('/')}/"


def _xml_clean(value: str) -> str:
    return _XML_ILLEGAL_RE.sub("", value)


def _xml_text(value: str) -> str:
    return xml_escape(_xml_clean(value))


def _xml_attr(value: str) -> str:
    return xml_quoteattr(_xml_clean(value))


def canonical_url(site_url: str, rel_path: str, lang: str = "pl") -> str:
    """Canonical absolute URL for a site-relative path in ``lang``.

    Polish (the default language) is served from the site root; other languages live under
    ``<lang>/``. ``index.html`` maps to the directory trailing slash.
    """
    base = _base_url(site_url)
    prefix = "" if lang == i18n.DEFAULT_LANG else f"{lang.strip('/')}/"
    rel = rel_path.strip().lstrip("/")
    tail = "" if rel in ("", "index.html") else rel
    return f"{base}{prefix}{tail}"


def render_robots(site_url: str) -> str:
    """Render ``robots.txt`` allowing full indexing and pointing to ``sitemap.xml``."""
    base = _base_url(site_url)
    return f"User-agent: *\nAllow: /\n\nSitemap: {base}sitemap.xml\n"


def render_sitemap(site_url: str, page_paths: Sequence[str], lastmod: date) -> str:
    """Render a bilingual UTF-8 XML sitemap with ``xhtml:link`` ``hreflang`` annotations."""
    cleaned: set[str] = set()
    for raw in page_paths:
        rel = raw.strip().lstrip("/")
        if not rel:
            rel = "index.html"
        if rel in _EXCLUDED_SITEMAP_PATHS:
            continue
        cleaned.add(rel)

    ordered = sorted(cleaned, key=lambda p: (0 if p == "index.html" else 1, p))
    lastmod_str = lastmod.isoformat()
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<urlset xmlns="{SITEMAP_NS}" xmlns:xhtml="{XHTML_NS}">',
    ]
    for path in ordered:
        pl_url = canonical_url(site_url, path, "pl")
        en_url = canonical_url(site_url, path, "en")
        for lang in i18n.LANGS:
            loc = pl_url if lang == "pl" else en_url
            lines.extend(
                [
                    "  <url>",
                    f"    <loc>{_xml_text(loc)}</loc>",
                    f"    <lastmod>{_xml_text(lastmod_str)}</lastmod>",
                    f'    <xhtml:link rel="alternate" hreflang="pl" href={_xml_attr(pl_url)}/>',
                    f'    <xhtml:link rel="alternate" hreflang="en" href={_xml_attr(en_url)}/>',
                    '    <xhtml:link rel="alternate" hreflang="x-default" '
                    f"href={_xml_attr(pl_url)}/>",
                    "  </url>",
                ]
            )
    lines.append("</urlset>\n")
    return "\n".join(lines)


def _to_utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, 0, 0, 0, tzinfo=UTC)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=WARSAW).astimezone(UTC)
        return dt.astimezone(UTC)
    return None


def _rfc3339_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ctx_updated_dt(ctx: Any) -> datetime:
    gen = _to_utc_datetime(getattr(ctx, "generated_at", None))
    if gen is not None:
        return gen
    day_val = getattr(ctx, "day", None)
    if isinstance(day_val, date) and not isinstance(day_val, datetime):
        return datetime(day_val.year, day_val.month, day_val.day, 18, 30, 0, tzinfo=UTC)
    day_dt = _to_utc_datetime(day_val)
    if day_dt is not None:
        return day_dt
    return datetime(1970, 1, 1, 0, 0, 0, tzinfo=UTC)


def _signal_label(key: str, lang: str) -> str:
    lang_key = _norm_lang(lang)
    labels = i18n.SIGNAL_LABELS.get(lang_key, i18n.SIGNAL_LABELS["en"])
    return labels.get(key, key.replace("_", " ").replace(":", " · "))


def _event_fact_line(r: dict[str, Any], lang: str) -> str:
    """Localized one-line summary for an event report without importing ``publish``."""
    lang_key = _norm_lang(lang)
    sig_type = r.get("signal_type")
    if sig_type != "insider_tx":
        title = r.get("title") or r.get("subject") or r.get("fact")
        if title:
            return str(title)
        kind = str(r.get("kind") or "").strip()
        if kind:
            return f"Raport {kind.lower()}"
        return "(bez tytułu)" if lang_key == "pl" else "(no title)"

    role = str(r.get("insider_role") or "")
    side = str(r.get("insider_side") or "")
    vol = r.get("insider_volume")
    price = r.get("insider_avg_price")
    value = r.get("insider_value")
    ccy = str(r.get("insider_currency") or "PLN").upper()

    if lang_key == "pl":
        unit = "zł" if ccy == "PLN" else ccy
        who = i18n.ROLE_LABELS["pl"].get(role, "insider")
        what = i18n.SIDE_LABELS["pl"].get(side)
        if what and vol:
            s = f"{what.capitalize()} ({who}): {i18n.num(vol, 'pl')} akcji"
            if price:
                s += f" po {i18n.num(price, 'pl')} {unit}"
            if value:
                s += f" ({i18n.short_pln(value, 'pl')} {unit})"
            return s + "."
        if what:
            return f"{what.capitalize()} akcji ({who}); wolumen i cena nie są podane."
        return f"Powiadomienie z art. 19 MAR ({who}); szczegóły transakcji nie są podane."

    who_en = i18n.ROLE_LABELS["en"].get(role, "insider")
    who_cap = who_en[:1].upper() + who_en[1:]
    verb = _FACT_SIDE_EN.get(side)
    if verb and vol:
        s = f"{who_cap} {verb} {i18n.num(vol)} shares"
        if price:
            s += f" at {float(price):.2f} {ccy}"
        if value:
            s += f" ({i18n.short_pln(value)} {ccy})"
        return s + "."
    if verb:
        return f"{who_cap} {verb} shares; volume and price are not stated."
    return f"Art. 19 MAR notification ({who_en}); trade details are not stated."


def _event_dt(ev: dict[str, Any], fallback: datetime) -> datetime:
    for field in ("published_at_local", "known_at", "pub_date"):
        dt = _to_utc_datetime(ev.get(field))
        if dt is not None:
            return dt
    return fallback


def _event_day_str(ev: dict[str, Any], fallback_day: date | None) -> str:
    pub_date = ev.get("pub_date")
    if isinstance(pub_date, date) and not isinstance(pub_date, datetime):
        return pub_date.isoformat()
    pub_local = str(ev.get("published_at_local") or "").strip()
    if len(pub_local) >= 10 and pub_local[4:5] == "-" and pub_local[7:8] == "-":
        return pub_local[:10]
    known = _to_utc_datetime(ev.get("known_at"))
    if known is not None:
        return known.astimezone(WARSAW).date().isoformat()
    if fallback_day is not None:
        return fallback_day.isoformat()
    return "1970-01-01"


def render_atom_feed(ctx: Any, lang: str = "pl", max_entries: int = 40) -> str:
    """Render an Atom 1.0 XML feed for ``ctx`` in ``lang``."""
    lang_key = _norm_lang(lang)
    strings = _FEED_STRINGS[lang_key]
    site_url = str(getattr(ctx, "site_url", "https://almera-vs.github.io/undercurrent/"))
    feed_url = canonical_url(site_url, "feed.xml", lang_key)
    home_url = canonical_url(site_url, "index.html", lang_key)
    feed_updated = _ctx_updated_dt(ctx)
    ctx_day = getattr(ctx, "day", None)
    fallback_day = (
        ctx_day if isinstance(ctx_day, date) and not isinstance(ctx_day, datetime) else None
    )

    entries_xml: list[str] = []
    remaining = max(0, max_entries)

    pick_ctx = getattr(ctx, "pick", None)
    if (
        remaining > 0
        and isinstance(pick_ctx, dict)
        and pick_ctx.get("ready")
        and isinstance(pick_ctx.get("pick"), dict)
    ):
        pick = pick_ctx["pick"]
        raw_ticker = str(pick.get("ticker") or pick.get("isin") or "PICK").strip()
        safe_ticker = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_ticker) or "PICK"
        held_since = pick_ctx.get("held_since") or fallback_day or feed_updated.date()
        week_str = (
            held_since.isoformat()
            if isinstance(held_since, date) and not isinstance(held_since, datetime)
            else str(held_since)
        )
        pick_id = f"tag:undercurrent,week:{week_str}:pick:{safe_ticker}:{lang_key}"
        pick_title = strings["pick_title"].format(ticker=raw_ticker)
        pick_url = canonical_url(site_url, "pick.html", lang_key)
        summary_meta = pick_ctx.get("summary")
        verdict_code = summary_meta.get("verdict") if isinstance(summary_meta, dict) else None
        verdict_lbl = i18n.PICK_VERDICTS.get(lang_key, {}).get(str(verdict_code or ""), "")
        verdict_suffix = f" ({verdict_lbl})" if verdict_lbl else ""
        comp_name = str(pick.get("name") or raw_ticker)
        pick_summary = strings["pick_summary"].format(
            name=comp_name,
            week=week_str,
            verdict=verdict_suffix,
        )
        pick_day = fallback_day or (
            held_since
            if isinstance(held_since, date) and not isinstance(held_since, datetime)
            else feed_updated.date()
        )
        pick_updated = datetime(pick_day.year, pick_day.month, pick_day.day, 18, 30, 0, tzinfo=UTC)
        entries_xml.append(
            "\n".join(
                [
                    "  <entry>",
                    f"    <id>{_xml_text(pick_id)}</id>",
                    f"    <title>{_xml_text(pick_title)}</title>",
                    f'    <link rel="alternate" type="text/html" href={_xml_attr(pick_url)}/>',
                    f"    <updated>{_rfc3339_utc(pick_updated)}</updated>",
                    f"    <summary>{_xml_text(pick_summary)}</summary>",
                    "  </entry>",
                ]
            )
        )
        remaining -= 1

    raw_events = getattr(ctx, "events", None) or []
    deduped: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        rid = str(ev.get("report_id") or ev.get("slug") or "").strip()
        if not rid or rid in seen_ids:
            continue
        seen_ids.add(rid)
        deduped.append(ev)

    deduped.sort(
        key=lambda ev: (
            str(ev.get("published_at_local") or ""),
            _rfc3339_utc(_event_dt(ev, feed_updated)),
            str(ev.get("report_id") or ""),
        ),
        reverse=True,
    )

    for ev in deduped[:remaining]:
        rid = str(ev.get("report_id") or ev.get("slug") or "")
        slug = str(ev.get("slug") or rid.replace(":", "-"))
        safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", slug) or "event"
        ev_day = _event_day_str(ev, fallback_day)
        entry_id = f"tag:undercurrent,{ev_day}:event:{safe_slug}:{lang_key}"
        ticker = str(ev.get("ticker") or ev.get("short_name") or ev.get("isin") or "—")
        label_key = str(
            ev.get("label_key") or ev.get("signal_key") or ev.get("signal_type") or "other"
        )
        label = _signal_label(label_key, lang_key)
        title = f"{ticker} · {label}"
        ev_url = canonical_url(site_url, f"event/{slug}.html", lang_key)
        ev_updated = _event_dt(ev, feed_updated)
        summary = _event_fact_line(ev, lang_key)
        entries_xml.append(
            "\n".join(
                [
                    "  <entry>",
                    f"    <id>{_xml_text(entry_id)}</id>",
                    f"    <title>{_xml_text(title)}</title>",
                    f'    <link rel="alternate" type="text/html" href={_xml_attr(ev_url)}/>',
                    f"    <updated>{_rfc3339_utc(ev_updated)}</updated>",
                    f"    <summary>{_xml_text(summary)}</summary>",
                    "  </entry>",
                ]
            )
        )

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<feed xmlns="{ATOM_NS}" xml:lang={_xml_attr(lang_key)}>',
        f"  <id>{_xml_text(feed_url)}</id>",
        f"  <title>{_xml_text(strings['feed_title'])}</title>",
        f"  <subtitle>{_xml_text(strings['feed_subtitle'])}</subtitle>",
        f"  <updated>{_rfc3339_utc(feed_updated)}</updated>",
        "  <author>",
        "    <name>Undercurrent</name>",
        "  </author>",
        f'  <link rel="self" type="application/atom+xml" href={_xml_attr(feed_url)}/>',
        f'  <link rel="alternate" type="text/html" href={_xml_attr(home_url)}/>',
        *entries_xml,
        "</feed>\n",
    ]
    return "\n".join(lines)


def _ics_escape(text: str) -> str:
    """Escape an RFC 5545 TEXT property value."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return (
        normalized.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _ics_fold(line: str) -> str:
    """Fold a content line at 75 UTF-8 octets without splitting multi-byte characters."""
    if len(line.encode("utf-8")) <= 75:
        return line
    parts: list[str] = []
    cur: list[str] = []
    cur_bytes = 0
    limit = 75
    for ch in line:
        b = len(ch.encode("utf-8"))
        if cur and cur_bytes + b > limit:
            parts.append("".join(cur))
            cur = [ch]
            cur_bytes = b
            limit = 74  # leading space on continuation line takes 1 octet
        else:
            cur.append(ch)
            cur_bytes += b
    if cur:
        parts.append("".join(cur))
    return "\r\n ".join(parts)


def _format_dps(dps: Any, currency: str, lang: str) -> str | None:
    if not isinstance(dps, int | float):
        return None
    val = float(dps)
    txt = f"{val:.2f}".replace(".", ",") if lang == "pl" else f"{val:.2f}"
    return f"{txt} {currency}"


def _calendar_event_text(entry: dict[str, Any], lang: str) -> tuple[str, str]:
    """Build ``(summary, description)`` for one ``corp_calendar`` entry."""
    lang_key = _norm_lang(lang)
    s = _FEED_STRINGS[lang_key]
    raw_stock = entry.get("stock")
    stock: dict[str, Any] = raw_stock if isinstance(raw_stock, dict) else {}
    ticker = str(stock.get("ticker") or entry.get("isin") or "—")
    name = str(stock.get("name") or ticker)
    kind = str(entry.get("kind") or "")

    if kind in ("ex", "pay"):
        raw_div = entry.get("div")
        div: dict[str, Any] = raw_div if isinstance(raw_div, dict) else {}
        ccy = str(div.get("currency") or "PLN")
        dps_txt = _format_dps(div.get("dps"), ccy, lang_key)
        action = s["ex_div"] if kind == "ex" else s["pay_div"]
        summary = f"{ticker} · {action} ({dps_txt})" if dps_txt else f"{ticker} · {action}"

        stage_raw = str(div.get("stage") or "")
        stage_lbl = s.get(f"stage_{stage_raw}", stage_raw)
        bits = [name]
        if dps_txt:
            bits.append(f"{dps_txt} ({stage_lbl})" if stage_lbl else dps_txt)
        elif stage_lbl:
            bits.append(stage_lbl)
        dy = div.get("yield")
        if isinstance(dy, int | float) and dy > 0:
            bits.append(f"{s['yield_label']}: {i18n.pct(float(dy), lang_key, sign=False)}")
        rec = div.get("record_date")
        if isinstance(rec, date):
            bits.append(f"{s['record_date']}: {rec.isoformat()}")
        ex_d = div.get("ex_date")
        if kind == "pay" and isinstance(ex_d, date):
            bits.append(f"{s['ex_date']}: {ex_d.isoformat()}")
        pay_d = div.get("pay_date")
        if kind == "ex" and isinstance(pay_d, date):
            bits.append(f"{s['pay_date']}: {pay_d.isoformat()}")
        return summary, "\n".join(bits)

    if kind == "results":
        period = str(entry.get("period") or "")
        fy = entry.get("fiscal_year")
        p_lbl = _PERIOD_LABELS[lang_key].get(period, period.upper() or s["results"])
        period_txt = f"{p_lbl} {fy}" if fy is not None else p_lbl
        summary = f"{ticker} · {s['results']} ({period_txt})"
        return summary, f"{name}\n{s['scheduled_report']}: {period_txt}"

    meeting_lbl = s.get(kind, s["wz"])
    summary = f"{ticker} · {meeting_lbl}"
    return summary, f"{name}\n{s['meeting_desc']} ({meeting_lbl})"


def render_calendar_ics(ctx: Any, lang: str = "pl") -> str:
    """Render an RFC 5545 iCalendar (``.ics``) feed from ``ctx.calendar``."""
    lang_key = _norm_lang(lang)
    s = _FEED_STRINGS[lang_key]
    site_url = str(getattr(ctx, "site_url", "https://almera-vs.github.io/undercurrent/"))
    dtstamp = _ctx_updated_dt(ctx).strftime("%Y%m%dT%H%M%SZ")

    raw_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Undercurrent//GPW Calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(s['cal_name'])}",
        "X-WR-TIMEZONE:Europe/Warsaw",
    ]

    cal = getattr(ctx, "calendar", None)
    days = cal.get("days") if isinstance(cal, dict) else None
    seen_uids: set[str] = set()

    if isinstance(days, list):
        for day_block in days:
            if not isinstance(day_block, dict):
                continue
            block_date = day_block.get("date")
            entries = day_block.get("entries")
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                when = entry.get("date") or block_date
                if not isinstance(when, date) or isinstance(when, datetime):
                    continue
                dtstart = when.strftime("%Y%m%d")
                dtend = (when + timedelta(days=1)).strftime("%Y%m%d")
                isin = re.sub(r"[^A-Za-z0-9._-]+", "-", str(entry.get("isin") or "UNKNOWN"))
                kind = re.sub(r"[^A-Za-z0-9._-]+", "-", str(entry.get("kind") or "event"))
                base_uid = f"cal-{isin}-{kind}-{dtstart}@undercurrent"
                uid = base_uid
                if uid in seen_uids:
                    period = re.sub(r"[^A-Za-z0-9._-]+", "-", str(entry.get("period") or ""))
                    if period:
                        uid = f"cal-{isin}-{kind}-{period}-{dtstart}@undercurrent"
                    idx = 2
                    while uid in seen_uids:
                        uid = f"cal-{isin}-{kind}-{dtstart}-{idx}@undercurrent"
                        idx += 1
                seen_uids.add(uid)

                summary, description = _calendar_event_text(entry, lang_key)
                raw_stock = entry.get("stock")
                stock: dict[str, Any] = raw_stock if isinstance(raw_stock, dict) else {}
                slug = stock.get("slug")
                rel = f"stock/{slug}.html" if slug else "calendar.html"
                url = canonical_url(site_url, rel, lang_key)

                raw_lines.extend(
                    [
                        "BEGIN:VEVENT",
                        f"UID:{uid}",
                        f"DTSTAMP:{dtstamp}",
                        f"DTSTART;VALUE=DATE:{dtstart}",
                        f"DTEND;VALUE=DATE:{dtend}",
                        f"SUMMARY:{_ics_escape(summary)}",
                        f"DESCRIPTION:{_ics_escape(description)}",
                        f"URL:{url}",
                        "END:VEVENT",
                    ]
                )

    raw_lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(line) for line in raw_lines) + "\r\n"


def site_json_ld(site_url: str, lang: str, description: str) -> dict[str, Any]:
    """Schema.org JSON-LD ``@graph`` for the home / market page."""
    base = _base_url(site_url)
    home_url = canonical_url(site_url, "index.html", lang)
    screener_url = canonical_url(site_url, "screener.html", lang)
    org_id = f"{base}#organization"
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": org_id,
                "name": "Undercurrent",
                "url": base,
                "logo": f"{base}static/favicon.svg",
            },
            {
                "@type": "WebSite",
                "@id": f"{home_url}#website",
                "url": home_url,
                "name": "Undercurrent",
                "description": description,
                "inLanguage": lang,
                "publisher": {"@id": org_id},
                "potentialAction": {
                    "@type": "SearchAction",
                    "target": {
                        "@type": "EntryPoint",
                        "urlTemplate": f"{screener_url}#q={{search_term_string}}",
                    },
                    "query-input": "required name=search_term_string",
                },
            },
        ],
    }


def stock_json_ld(
    site_url: str,
    lang: str,
    stock: dict[str, Any],
    page_url: str,
    description: str,
) -> dict[str, Any]:
    """Schema.org JSON-LD ``@graph`` for a stock analysis page."""
    base = _base_url(site_url)
    home_url = canonical_url(site_url, "index.html", lang)
    ticker = str(stock.get("ticker") or stock.get("isin") or "")
    name = str(stock.get("name") or ticker)
    isin = str(stock.get("isin") or "")
    raw_market = str(stock.get("market") or "GPW").upper()
    exchange = "NewConnect" if raw_market in ("NC", "NEWCONNECT") else "GPW"
    corp_id = f"{page_url}#corporation"

    corp: dict[str, Any] = {
        "@type": "Corporation",
        "@id": corp_id,
        "name": name,
        "tickerSymbol": ticker,
        "exchange": exchange,
        "url": page_url,
    }
    if isin:
        corp["identifier"] = {
            "@type": "PropertyValue",
            "propertyID": "ISIN",
            "value": isin,
        }

    page_title = (
        f"{ticker} ({name}) · Undercurrent"
        if name and name != ticker
        else f"{ticker} · Undercurrent"
    )
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebPage",
                "@id": page_url,
                "url": page_url,
                "name": page_title,
                "description": description,
                "inLanguage": lang,
                "isPartOf": {"@id": f"{home_url}#website", "url": home_url},
                "publisher": {"@type": "Organization", "name": "Undercurrent", "url": base},
                "about": {"@id": corp_id},
            },
            corp,
        ],
    }


def _event_date_published(event: dict[str, Any]) -> str:
    pub_local = str(event.get("published_at_local") or "").strip()
    if pub_local:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(pub_local, fmt).replace(tzinfo=WARSAW)
                return dt.isoformat()
            except ValueError:
                continue
        try:
            dt = datetime.fromisoformat(pub_local)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=WARSAW)
            return dt.isoformat()
        except ValueError:
            pass
    known = _to_utc_datetime(event.get("known_at"))
    if known is not None:
        return _rfc3339_utc(known)
    pub_date = event.get("pub_date")
    if isinstance(pub_date, date) and not isinstance(pub_date, datetime):
        return pub_date.isoformat()
    return "1970-01-01"


def event_json_ld(
    site_url: str,
    lang: str,
    event: dict[str, Any],
    page_url: str,
    description: str,
) -> dict[str, Any]:
    """Schema.org ``NewsArticle`` JSON-LD for a single ESPI/EBI event page."""
    base = _base_url(site_url)
    ticker = str(event.get("ticker") or event.get("short_name") or event.get("isin") or "—")
    label_key = str(
        event.get("label_key") or event.get("signal_key") or event.get("signal_type") or "other"
    )
    label = _signal_label(label_key, lang)
    raw_title = str(event.get("title") or event.get("subject") or "").strip()
    headline = f"{ticker} · {label}: {raw_title}" if raw_title else f"{ticker} · {label}"
    if len(headline) > 220:
        headline = f"{headline[:219].rstrip()}…"

    doc: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": headline,
        "description": description,
        "datePublished": _event_date_published(event),
        "inLanguage": lang,
        "url": page_url,
        "mainEntityOfPage": page_url,
        "publisher": {
            "@type": "Organization",
            "name": "Undercurrent",
            "url": base,
        },
    }
    issuer = str(event.get("issuer_name") or event.get("short_name") or "").strip()
    isin = str(event.get("isin") or "").strip()
    if issuer or isin:
        about: dict[str, Any] = {"@type": "Corporation", "name": issuer or ticker}
        if ticker and ticker != "—":
            about["tickerSymbol"] = ticker
        if isin:
            about["identifier"] = {
                "@type": "PropertyValue",
                "propertyID": "ISIN",
                "value": isin,
            }
        doc["about"] = about
    return doc
