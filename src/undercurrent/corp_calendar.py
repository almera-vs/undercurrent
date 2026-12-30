"""Corporate calendar: dividends, general meetings and periodic-report dates, from the reports.

Everything comes from current reports already in the lake, read by plain rules:

* **Dividends.** The exchange's structured dividend form ("Decyzja o wypłacie dywidendy"),
  board recommendations and the general meeting's resolution all state the amount per
  share, the record date (*dzień dywidendy*) and the payment date in the text. Each is read
  with its stage: ``proposed`` (board or supervisory-board recommendation, a draft
  resolution), ``resolved`` (the meeting's resolution, or the exchange form) or
  ``interim`` (an advance on the year's dividend). A subsidiary paying its parent is not
  the issuer's dividend and is skipped. The ex-date is the session before the record date
  (T+2 settlement), from the exchange calendar.
* **General meetings.** Notices convening an ordinary (ZWZ) or extraordinary (NWZ) meeting,
  and notices cancelling one.
* **Periodic-report dates.** Every January issuers publish when their quarterly,
  half-year and annual reports will come out; later reports move single dates.

A field the text does not state stays ``None``; nothing is guessed. Per issuer and event
the latest report wins, so a resolution replaces the recommendation before it.

The extracted dividends are checked against the exchange's own numbers: on the ex-date
GPW and NewConnect lower the reference price by the dividend, so ``prev_close −
reference`` recovers the amount the market adjusted for (:func:`check_against_exchange`).
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from undercurrent import gpw_calendar
from undercurrent.classify import _COMPANY_DOTS, normalize
from undercurrent.parse import PL_MONTHS, parse_pl_number

# --------------------------------------------------------------------------- text helpers

# "(słownie: dwadzieścia dwa grosze)" and "_słownie: …_" sit between an amount and its unit.
_SPELLED = re.compile(r"[(_\[]\s*slownie\s*:?[^)_\]]{0,200}[)_\]]")
# No word boundary after the year: "28 czerwca 2017r." is common.
_DATE_ANY = re.compile(
    r"\b(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)|\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?!\d)"
    r"|\b(\d{1,2})\s+([a-z]+)\s+(\d{4})(?!\d)"
)


def clean(text: str | None) -> str:
    """Normalised text with spelled-out amounts removed."""
    t = _SPELLED.sub(" ", normalize(text))
    t = re.sub(r"\b\d{1,2}/100\b", " ", t)  # "0,55 zł 55/100 złotych"
    # "Kino Polska TV S.A. podjęło": a company form's dots must not end the sentence
    t = _COMPANY_DOTS.sub(lambda m: m.group(0).replace(".", ""), t)
    t = re.sub(r"(\d), (\d{2})\b", r"\1,\2", t)  # "33, 00 zł"
    # one form of "dzień" for the rules: "dniem dywidendy", "dnia dywidendy", "w dniu …"
    t = re.sub(r"\b(dnia|dniu|dniem)\b", "dzien", t)
    # underscores stand in for brackets in the exchange's text ("_dzień dywidendy_"); they
    # become quotes, so a label in brackets still reads as one
    return re.sub(r"\s+", " ", t.replace("_", ' " '))


def dates_in(text: str) -> list[tuple[int, int, date]]:
    """Every date in normalised ``text`` as ``(start, end, date)``, in order."""
    out: list[tuple[int, int, date]] = []
    for m in _DATE_ANY.finditer(text):
        g = m.groups()
        try:
            if g[0]:
                d = date(int(g[0]), int(g[1]), int(g[2]))
            elif g[3]:
                d = date(int(g[5]), int(g[4]), int(g[3]))
            else:
                month = PL_MONTHS.get(g[7])
                if month is None:
                    continue
                d = date(int(g[8]), month, int(g[6]))
        except ValueError:
            continue
        out.append((m.start(), m.end(), d))
    return out


# A date labelled by what follows it: "8 lipca 2026 r. jako dzień dywidendy",
# "w dniu 31 lipca 2015 roku ("dzień dywidendy")". The label needs a bracket, a quote or
# "jako": "… 28.08.2018 r. Termin wypłaty …" starts a new sentence, not a label.
_LABEL_AFTER_DATE = re.compile(
    r"\s*(r\.?|roku)?\s*,?\s*(?:[(\"„”]+[\s(\"„”]*"
    r"|((ustalono|ustala sie|wyznaczono|okreslono) )?(jako|tj\.?)\s+[(\"„”]*\s*)"
)
# A record or payment date is near the report: from two months before it (a report on a
# dividend already paid) to well over a year after (a recommendation in spring for autumn).
_DATE_RANGE = (timedelta(days=-60), timedelta(days=400))


def _date_near(
    text: str,
    anchor: re.Pattern[str],
    after: int = 70,
    before: int = 45,
    published: date | None = None,
) -> date | None:
    """The date ``anchor`` labels.

    In order of confidence, over every place the anchor occurs: a date written right before
    it as its label ("8 lipca jako dzień dywidendy"), else the next date after it, else a
    date shortly before it. A weak early mention ("… i terminu jej wypłaty") then cannot
    win over a clear later one. With ``published``, dates far from it are not candidates:
    "zysk za okres od 1 stycznia 2015" is not a record date.
    """
    found = dates_in(text)
    if published is not None:
        lo, hi = published + _DATE_RANGE[0], published + _DATE_RANGE[1]
        found = [x for x in found if lo <= x[2] <= hi]
    hits = list(anchor.finditer(text))
    for m in hits:
        labelled = [
            d
            for _, e, d in found
            if e <= m.start() and _LABEL_AFTER_DATE.fullmatch(text[e : m.start()])
        ]
        if labelled:
            return labelled[-1]
    for m in hits:
        nxt = [d for s, _, d in found if m.end() <= s <= m.end() + after]
        if nxt:
            return nxt[0]
    for m in hits:
        prev = [d for _, e, d in found if m.start() - before <= e <= m.start()]
        if prev:
            return prev[-1]
    return None


# --------------------------------------------------------------------------- dividends

DIVIDEND_STAGES = ("proposed", "resolved", "interim", "none")

_DIV_TITLE = re.compile(r"dywidend|podzial\w* zysku|przeznaczeni\w* zysku")
_DIV_BODY = re.compile(r"dzien dywidendy|praw\w* do dywidendy|wyplat\w* dywidendy")
_FORM_TITLE = re.compile(r"decyzja o wyplacie dywidendy")
_SUBSIDIARY = re.compile(r"spolk\w* zalezn|spolk\w* corki|od spolki zaleznej|zalezn\w+ od emitenta")
_INTERIM = re.compile(r"zaliczk\w* (na poczet|na dywidend)|zaliczkow\w+ dywidend")
_NO_DIV = re.compile(
    r"(nie|bez) (wyplac\w*|wyplaty|przeznacz\w*)[^.]{0,40}dywidend|niewyplaceni\w* dywidendy"
    r"|brak\w* (wyplaty )?dywidendy|zawieszeni\w* (wyplaty|polityki) dywidend"
    r"|nieprzeznaczeni\w* zysku na dywidend|pokryci\w* straty"
)
_RESOLVED = re.compile(
    r"walne\w* zgromadzeni\w* [^.]{0,80}(podjel\w*|uchwalil\w*|postanowil\w*|zdecydowal\w*)"
    r"|uchwal\w* (nr \S+ )?(zwyczajnego |nadzwyczajnego )?walnego"
    r"|(podjet\w*|podjal\w*) przez (zwyczajne |nadzwyczajne )?walne"
    r"|zgromadzenie [^.]{0,40}uchwala"
    r"|uchwal\w* (podjet\w*|powzi\w*)[^.]{0,40}(zwz|wza|walne)"
)
_PROPOSED = re.compile(
    r"rekomend\w*|propozycj\w*|proponowan\w*|wniosk\w*|intencj\w*|zamierz\w*|projekt\w* uchwal"
    r"|zaproponuj\w*|przedlozy\w*|przedlozeni\w*|zaopiniowa\w*"
)
_PER_SHARE = re.compile(r"na (jedna|1|kazda|jednej) akcj\w*|na akcj[ea]\b|przypadajac\w* na akcj")
_AMOUNT = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[ \xa0.]\d{3})*(?:,\d{1,4})|\d+(?:[.,]\d{1,4})?)\s*"
    r"(zl\b|zlot\w*|pln\b|gr\b|grosz\w*|usd\b|eur\b|euro\b)(?:\s+(\d{1,2})\s+grosz\w*)?"
)
_RECORD = re.compile(
    r"dzien\w* dywidendy|dniem dywidendy"
    r"|(dzien|dni)\w* (ustalenia )?prawa (akcjonariuszy )?do (dywidendy|zaliczki)"
    r"|termin\w* (nabycia|ustalenia) praw\w* do dywidendy|dzien\w* nabycia praw\w* do dywidendy"
    r"|list\w* akcjonariuszy uprawnionych do dywidendy[^.]{0,40}ustala sie na"
    r"|dzien\w* ustalenia list\w* akcjonariuszy uprawnionych do dywidendy"
    r"|uprawnionymi do dywidendy (beda|sa) [^.]{0,60}w dzien"
    r"|dzien,? (wedlug|w) ktor\w+ (ustala sie liste akcjonariuszy|wlasciciele akcji nabywaja)"
    # an interim dividend: "dzień ustalenia prawa do zaliczki"
    r"|dzien\w* (ustalenia )?prawa do (otrzymania )?zaliczki|uprawnionych do (otrzymania )?zaliczki"
)
_PAY = re.compile(
    r"termin\w* wyplaty( dywidendy)?|dzien\w* wyplaty( dywidendy)?"
    r"|wyplat\w* (dywidendy )?nastapi|wyplacon\w* w dzien|wyplata dywidendy w dzien"
)
_FORM_DPS = re.compile(r"wartosc dywidendy przypadajaca na akcje((?:\s+\d+(?:[.,]\d+)?)+)")
_FORM_TOTAL = re.compile(r"wysokosc dywidendy\s+(\d[\d \xa0]*(?:,\d+)?)")
_FORM_RECORD = re.compile(r"dzien dywidendy\s+(\d{4}-\d{2}-\d{2})")
_FORM_PAY = re.compile(r"dzien wyplaty (dywidendy|transzy)\s+(\d{4}-\d{2}-\d{2})")
_FORM_CCY = re.compile(r"waluta dywidendy\s+([a-z]{3})")
_FISCAL = re.compile(
    r"(?:zysk\w*|rok\w*|obrotow\w*|za)\s+(?:netto\s+)?(?:za\s+)?(?:rok\s+)?(?:obrotowy\s+)?(20\d\d)"
)


@dataclass
class Dividend:
    """One dividend as a report states it; ``None`` = not stated."""

    stage: str
    dps: float | None = None
    currency: str = "PLN"
    record_date: date | None = None
    pay_date: date | None = None
    fiscal_year: int | None = None
    notes: list[str] = field(default_factory=list)


def _dps(text: str) -> tuple[float, str] | None:
    """The amount per share and its currency: the amount nearest an "on one share" phrase."""
    amounts = [
        (m.start(), m.end(), m.group(1), m.group(2), m.group(3)) for m in _AMOUNT.finditer(text)
    ]
    best: tuple[int, float, str] | None = None
    for m in _PER_SHARE.finditer(text):
        for s, e, num, unit, grosze in amounts:
            gap = m.start() - e if e <= m.start() else s - m.end()
            if gap < 0 or gap > 45:
                continue
            v = parse_pl_number(num)
            if v is None or v <= 0:
                continue
            if unit.startswith("gr"):
                v /= 100
            elif grosze:  # "7 złotych 43 grosze"
                v += int(grosze) / 100
            if v > 2000:  # a total, not an amount per share
                continue
            ccy = "USD" if unit == "usd" else "EUR" if unit.startswith("eur") else "PLN"
            if best is None or gap < best[0]:
                best = (gap, v, ccy)
    return (best[1], best[2]) if best else None


def _fiscal_year(text: str, published: date | None) -> int | None:
    for m in _FISCAL.finditer(text):
        y = int(m.group(1))
        if published is None or published.year - 2 <= y <= published.year:
            return y
    return None


def extract_dividend(
    title: str | None, body: str | None, published: date | None = None
) -> Dividend | None:
    """The issuer's own dividend in one report, or ``None`` when it is not about one."""
    t, b = clean(title), clean(body)
    if not (_DIV_TITLE.search(t) or _DIV_BODY.search(b)):
        return None
    if _SUBSIDIARY.search(t) or _SUBSIDIARY.search(b[:400]):
        return None
    if _FORM_TITLE.search(t) or _FORM_DPS.search(b):
        d = Dividend("resolved")
        if m := _FORM_DPS.search(b):
            # one value per instalment; the exchange adjusts for all of them on the ex-date
            parts = [parse_pl_number(x) for x in m.group(1).split()]
            d.dps = sum(x for x in parts if x is not None) or None
        if m := _FORM_CCY.search(b):
            d.currency = m.group(1).upper()
        if m := _FORM_RECORD.search(b):
            d.record_date = date.fromisoformat(m.group(1))
        if m := _FORM_PAY.search(b):
            d.pay_date = date.fromisoformat(m.group(2))
        if _PROPOSED.search(b) and not _RESOLVED.search(b):
            d.stage = "proposed"
        d.fiscal_year = _fiscal_year(b, published)
        return d
    # Only the stretch of text about the dividend: an AGM report carries every resolution.
    i = b.find("dywidend")
    window = b[max(0, i - 900) : i + 1500] if i >= 0 else b[:1500]
    text = t + " . " + window
    if _NO_DIV.search(text) and not _PER_SHARE.search(window):
        return Dividend("none", fiscal_year=_fiscal_year(text, published))
    if _INTERIM.search(text):
        stage = "interim"
    elif _RESOLVED.search(text) and not re.search(r"rekomend\w*|projekt\w* uchwal", t):
        stage = "resolved"
    elif _PROPOSED.search(text):
        stage = "proposed"
    else:
        stage = "resolved" if _RECORD.search(window) else "proposed"
    d = Dividend(stage)
    if (amount := _dps(window)) is not None:
        d.dps, d.currency = amount
    d.record_date = _date_near(window, _RECORD, published=published)
    d.pay_date = _date_near(window, _PAY, published=published)
    d.fiscal_year = _fiscal_year(text, published)
    if d.dps is None:
        d.notes.append("amount per share not stated")
    if d.record_date is None:
        d.notes.append("record date not stated")
    if d.pay_date is not None and d.record_date is not None and d.pay_date < d.record_date:
        d.pay_date = None
        d.notes.append("payment date before record date dropped")
    if d.dps is None and d.record_date is None and d.pay_date is None:
        # a policy, a KNF letter, a mention in passing: nothing to put in a calendar
        return None
    return d


def ex_date(record: date) -> date:
    """The ex-dividend session: one session before the record date (T+2 since 2014-10-06)."""
    # a record date on a closed day counts from the last session before it
    d = record
    while not gpw_calendar.is_session(d):
        d -= timedelta(days=1)
    back = 1 if record >= date(2014, 10, 6) else 2
    while back:
        d -= timedelta(days=1)
        if gpw_calendar.is_session(d):
            back -= 1
    return d


# --------------------------------------------------------------------------- meetings

_MEETING_TITLE = re.compile(r"walne\w* zgromadzeni\w*|\b(zwz|nwz|wza|zwza|nwza)\b")
_CONVENE = re.compile(r"zwolani\w*|zwoluje|ogloszeni\w* (o zwolaniu|zarzadu o zwolaniu)")
_CANCEL = re.compile(r"odwolani\w*|odwoluje")
_MEETING_DATE = re.compile(r"na dzien|w dzien|zwolan\w* na|\bna\b(?= \d)|odbedzie sie")


@dataclass(frozen=True)
class Meeting:
    """A general meeting a report convenes or cancels."""

    kind: str  # zwz | nwz | wz
    status: str  # convened | cancelled
    meeting_date: date | None


def extract_meeting(
    title: str | None, body: str | None, published: date | None = None
) -> Meeting | None:
    """A convened or cancelled general meeting, or ``None``."""
    t, b = clean(title), clean(body)
    if not _MEETING_TITLE.search(t):
        return None
    if re.search(r"przerw\w* w obradach|wznowieni|projekt\w* uchwal\w* zgloszon|zgloszeni\w*", t):
        return None
    status = "cancelled" if _CANCEL.search(t) else "convened" if _CONVENE.search(t) else None
    if status is None:
        return None
    if re.search(r"nadzwyczajn|\bnwz", t):
        kind = "nwz"
    elif re.search(r"zwyczajn|\bzwz", t):
        kind = "zwz"
    else:
        kind = "wz"
    when = _date_near(t, _MEETING_DATE, after=25, before=0) or _date_near(
        b[:900], _MEETING_DATE, after=25, before=0
    )
    if (
        when is not None
        and published is not None
        and not (published - timedelta(days=5) <= when <= published + timedelta(days=200))
    ):
        when = None
    return Meeting(kind, status, when)


# --------------------------------------------------------------------------- report dates

PERIODS = ("q1", "q2", "q3", "q4", "h1", "annual")
_SCHEDULE_TITLE = re.compile(
    r"(termin\w*|harmonogram\w*|kalendarz\w*|dat\w*) [^.]{0,40}"
    r"(przekazywani|publikacj|publikowani|przekazani)\w* [^.]{0,30}raport\w* okresow"
    r"|raport\w* okresow\w* [^.]{0,20}(termin|harmonogram)"
)
_CHANGE = re.compile(r"zmian\w* (termin|daty|harmonogram)|przesunieci\w* termin|korekt\w* termin")
_PERIOD_RX: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("h1", re.compile(r"polroczn|polrocz|\bh1\b|\bi pol")),
    ("annual", re.compile(r"roczn\w*|\bza (rok )?(obrotowy )?20\d\d( r\.?| rok)?\b(?! ?kw)")),
    ("q4", re.compile(r"\b(iv|4)\s*\.?\s*(kw|kwartal)|czwart\w* kwartal")),
    ("q3", re.compile(r"\b(iii|3)\s*\.?\s*(kw|kwartal)|trzeci\w* kwartal")),
    ("q2", re.compile(r"\b(ii|2)\s*\.?\s*(kw|kwartal)|drugi\w* kwartal")),
    ("q1", re.compile(r"\b(i|1)\s*\.?\s*(kw|kwartal)|pierwsz\w* kwartal")),
)
# a date that ends a period, not a publication date: "rok zakończony 31 grudnia 2025"
_PERIOD_END = re.compile(
    r"(zakonczon\w*|konczac\w*|\bod( dzien)?|\bdo( dzien)?|stan na|okres\w*|(?<!w )\bna dzien)\s*$"
)


def _period_of(label: str) -> str | None:
    for name, rx in _PERIOD_RX:
        if rx.search(label):
            return name
    return None


def _year_of(label: str, period: str, schedule_year: int) -> int:
    ys = [int(y) for y in re.findall(r"\b(20\d\d)\b", label)]
    if ys:
        return ys[-1]
    return schedule_year - 1 if period in ("annual", "q4") else schedule_year


def extract_report_dates(
    title: str | None, body: str | None, published: date
) -> list[tuple[str, int, date]]:
    """``(period, fiscal_year, publication_date)`` for each date a schedule announces."""
    t, b = clean(title), clean(body)
    if not (_SCHEDULE_TITLE.search(t) or (_CHANGE.search(t) and "raport" in t)):
        return []
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", t)]
    schedule_year = years[-1] if years else (published.year + (published.month == 12))
    out: dict[tuple[str, int], date] = {}
    last_end = 0
    text = b
    for s, e, d in dates_in(text):
        if _PERIOD_END.search(text[max(0, s - 22) : s]):
            continue  # part of the label ("roczny za rok zakończony 31 grudnia 2025 – …")
        label = text[last_end:s]
        last_end = e
        if not (published <= d <= published + timedelta(days=500)):
            continue
        # the label is the text since the previous date; only its last stretch names it
        tail = label[-140:]
        period = _period_of(tail)
        if period is None:
            continue
        key = (period, _year_of(tail, period, schedule_year))
        # a change report says "from <old> to <new>": the later mention is the new date
        if key not in out or _CHANGE.search(t):
            out[key] = d
    return [(p, y, d) for (p, y), d in out.items()]


# --------------------------------------------------------------------------- build

DIVIDEND_SCHEMA: dict[str, Any] = {
    "report_id": pl.String,
    "isin": pl.String,
    "published": pl.Date,
    "stage": pl.String,
    "dps": pl.Float64,
    "currency": pl.String,
    "record_date": pl.Date,
    "ex_date": pl.Date,
    "pay_date": pl.Date,
    "fiscal_year": pl.Int64,
    "notes": pl.String,
}
MEETING_SCHEMA: dict[str, Any] = {
    "report_id": pl.String,
    "isin": pl.String,
    "published": pl.Date,
    "kind": pl.String,
    "status": pl.String,
    "meeting_date": pl.Date,
}
REPORT_DATE_SCHEMA: dict[str, Any] = {
    "report_id": pl.String,
    "isin": pl.String,
    "published": pl.Date,
    "period": pl.String,
    "fiscal_year": pl.Int64,
    "report_date": pl.Date,
}


@dataclass
class CalendarTables:
    """Everything the calendar reads, one row per report and event."""

    dividends: pl.DataFrame
    meetings: pl.DataFrame
    report_dates: pl.DataFrame


def extract_all(reports: pl.DataFrame) -> CalendarTables:
    """Run the three extractors over ``reports`` (report_id, isin, title, body_text, published)."""
    divs: list[dict[str, Any]] = []
    meets: list[dict[str, Any]] = []
    sched: list[dict[str, Any]] = []
    for r in reports.iter_rows(named=True):
        if not r["isin"]:
            continue
        pub = r["published"]
        title, body = r["title"], r["body_text"]
        base = {"report_id": r["report_id"], "isin": r["isin"], "published": pub}
        # cheap screens first: normalising every body of the lake is most of the cost
        low_t, low_b = (title or "").lower(), (body or "").lower()
        maybe_div = "dywidend" in low_b or "dywidend" in low_t or "zysk" in low_t
        if maybe_div and (d := extract_dividend(title, body, pub)) is not None:
            divs.append(
                base
                | {
                    "stage": d.stage,
                    "dps": d.dps,
                    "currency": d.currency,
                    "record_date": d.record_date,
                    "ex_date": ex_date(d.record_date) if d.record_date else None,
                    "pay_date": d.pay_date,
                    "fiscal_year": d.fiscal_year,
                    "notes": "; ".join(d.notes) or None,
                }
            )
        maybe_meeting = "zgromadz" in low_t or re.search(r"\b(n?zwz|n?wza|nwz)", low_t)
        if maybe_meeting and (m := extract_meeting(title, body, pub)) is not None:
            meets.append(
                base | {"kind": m.kind, "status": m.status, "meeting_date": m.meeting_date}
            )
        if "raport" not in low_t:
            continue
        for period, fy, when in extract_report_dates(title, body, pub):
            sched.append(base | {"period": period, "fiscal_year": fy, "report_date": when})
    return CalendarTables(
        pl.DataFrame(divs, schema=DIVIDEND_SCHEMA),
        pl.DataFrame(meets, schema=MEETING_SCHEMA),
        pl.DataFrame(sched, schema=REPORT_DATE_SCHEMA),
    )


def latest_dividends(divs: pl.DataFrame) -> pl.DataFrame:
    """One row per dividend: the latest report about it wins.

    A dividend is one issuer's payout for one record date; a report that states no record
    date belongs with the issuer's other reports of the same fiscal year (or, without one,
    of the same season: published within 200 days).
    """
    if divs.is_empty():
        return divs
    rows = divs.sort("isin", "published", "report_id").to_dicts()
    groups: list[list[dict[str, Any]]] = []
    for r in rows:
        g = next(
            (
                g
                for g in reversed(groups)
                if g[-1]["isin"] == r["isin"]
                and r["published"] - g[-1]["published"] <= timedelta(days=200)
                and _same_dividend(g, r)
            ),
            None,
        )
        if g is None:
            groups.append([r])
        else:
            g.append(r)
    out = []
    for g in groups:
        last = dict(g[-1])
        # a later report that leaves a field out does not erase what an earlier one said
        for k in ("dps", "record_date", "ex_date", "pay_date", "fiscal_year"):
            if last[k] is None:
                last[k] = next((x[k] for x in reversed(g) if x[k] is not None), None)
        # once the meeting has resolved, a later note about the dividend does not undo that
        if last["stage"] == "proposed" and any(x["stage"] == "resolved" for x in g):
            last["stage"] = "resolved"
        last["reports"] = len(g)
        last["first_report_id"] = g[0]["report_id"]
        out.append(last)
    return pl.DataFrame(out).sort("isin", "published")


def _same_dividend(group: list[dict[str, Any]], r: dict[str, Any]) -> bool:
    rec = r["record_date"]
    seen = {x["record_date"] for x in group if x["record_date"]}
    if rec and seen:
        return rec in seen
    if r["stage"] == "interim" or any(x["stage"] == "interim" for x in group):
        return (
            r["stage"] == "interim"
            and all(x["stage"] == "interim" for x in group)
            and (rec is None or not seen)
        )
    fys = {x["fiscal_year"] for x in group if x["fiscal_year"]}
    return not (r["fiscal_year"] and fys and r["fiscal_year"] not in fys)


def latest_meetings(meets: pl.DataFrame) -> pl.DataFrame:
    """One row per (issuer, meeting date), with cancellations applied."""
    if meets.is_empty():
        return meets
    m = meets.filter(pl.col("meeting_date").is_not_null()).sort("published", "report_id")
    return m.unique(["isin", "meeting_date", "kind"], keep="last", maintain_order=True)


def latest_report_dates(sched: pl.DataFrame) -> pl.DataFrame:
    """One row per (issuer, period, fiscal year): the latest announcement wins."""
    if sched.is_empty():
        return sched
    return sched.sort("published", "report_id").unique(
        ["isin", "period", "fiscal_year"], keep="last", maintain_order=True
    )


# --------------------------------------------------------------------------- exchange check

CHECK_TOL = 0.03
# The exchange rounds the adjusted reference price to its tick, up to about 0.5 % of the price
# for a thinly traded stock: 2.60 zł on a 120 zł share can show as an adjustment of 2.50 zł.
TICK_TOL = 0.005


def check_against_exchange(divs: pl.DataFrame, prices: pl.DataFrame) -> pl.DataFrame:
    """Each past dividend with the amount the exchange adjusted for on its ex-date.

    ``prices``: isin, trade_date, close, prev_close, exch_reference (``adjusted_prices``).
    ``exchange_dps`` is ``prev_close − reference``; ``agrees`` when it is within
    ``CHECK_TOL`` of the extracted amount, or within a tick (``TICK_TOL`` of the price).
    """
    cols = ["isin", "trade_date", "close", "prev_close", "exch_reference"]
    d = divs.filter(
        pl.col("ex_date").is_not_null()
        & pl.col("dps").is_not_null()
        & (pl.col("stage") != "none")
        & (pl.col("currency") == "PLN")
    )
    j = d.join(
        prices.select(cols),
        left_on=["isin", "ex_date"],
        right_on=["isin", "trade_date"],
        how="inner",
    )
    j = j.with_columns(
        exchange_dps=(pl.col("prev_close") - pl.col("exch_reference")),
    ).with_columns(
        agrees=(
            (pl.col("exchange_dps") - pl.col("dps")).abs()
            <= pl.max_horizontal(
                pl.col("dps") * CHECK_TOL, pl.col("prev_close") * TICK_TOL, pl.lit(0.011)
            )
        ),
        drop_ratio=(pl.col("prev_close") - pl.col("close")) / pl.col("dps"),
        yield_=(pl.col("dps") / pl.col("prev_close")),
    )
    return j


def drop_off(
    checked: pl.DataFrame, bench: dict[date, float], seed: int = 20261120
) -> dict[str, Any]:
    """How much of the dividend the price lost on the ex-date, market move taken out.

    The market-adjusted drop-off ratio is ``(prev_close·(1 + r_WIG) − close) / dps``:
    when the market rises by ``r_WIG``, a stock that falls by the full dividend closes at
    ``prev_close·(1 + r_WIG) − dps`` (ratio 1.0); 0.81 corresponds to Poland's 19 % dividend
    tax. Only dividends the exchange confirmed (``agrees``) and of at least 1 % of the price,
    where a tick of rounding cannot swamp the ratio. A 95 % bootstrap interval of the median.
    """
    ok = checked.filter(pl.col("agrees") & (pl.col("yield_") >= 0.01))
    ratios = []
    for r in ok.iter_rows(named=True):
        wig = bench.get(r["ex_date"])
        if wig is None or r["prev_close"] is None or r["close"] is None:
            continue
        ratios.append((r["prev_close"] * (1 + wig) - r["close"]) / r["dps"])
    if len(ratios) < 10:
        return {"n": len(ratios)}
    a = np.asarray(ratios)
    a = a[np.isfinite(a)]
    rng = np.random.default_rng(seed)
    meds = np.median(rng.choice(a, size=(2000, a.size), replace=True), axis=1)
    lo, hi = np.percentile(meds, [2.5, 97.5])
    return {
        "n": int(a.size),
        "median": float(np.median(a)),
        "mean": float(np.mean(a)),
        "lo": float(lo),
        "hi": float(hi),
        "share_full": float(np.mean(a >= 0.9)),
    }


PERIODIC_KIND = {
    "q1": "Kwartalny",
    "q2": "Kwartalny",
    "q3": "Kwartalny",
    "q4": "Kwartalny",
    "h1": "Półroczny",
    "annual": "Roczny",
}


def dates_kept(sched: pl.DataFrame, periodic: pl.DataFrame, day: date) -> dict[str, Any]:
    """How often an announced report date was kept: a periodic report out within a day.

    ``periodic``: isin, published (the lake's quarterly, half-year and annual reports).
    Issuers may publish early, and the lake has holes, so this is a floor, not an accuracy.
    """
    past = sched.filter(pl.col("report_date") <= day)
    if past.is_empty() or periodic.is_empty():
        return {"n": past.height}
    j = past.join(periodic.select("isin", pl.col("published").alias("out")), on="isin").filter(
        (pl.col("out") - pl.col("report_date")).dt.total_days().abs() <= 1
    )
    kept = j.select("report_id", "isin", "period", "fiscal_year").unique().height
    early = (
        past.join(periodic.select("isin", pl.col("published").alias("out")), on="isin")
        .filter((pl.col("report_date") - pl.col("out")).dt.total_days().is_between(2, 20))
        .select("report_id", "isin", "period", "fiscal_year")
        .unique()
        .height
    )
    return {"n": past.height, "kept": kept, "early": early}


GOLD = {
    "dividends": "calendar_dividends.parquet",
    "meetings": "calendar_meetings.parquet",
    "report_dates": "calendar_report_dates.parquet",
    "checked": "calendar_checked.parquet",
}
STATS_FILE = "calendar_stats.json"


def run_calendar(duckdb_file: Path, work: Path, day: date) -> Path:
    """Extract the calendar from every report known by ``day`` and write it to gold."""
    import json

    import duckdb

    from undercurrent import lake, study

    as_of = study.as_of_for(day)
    con = duckdb.connect(str(duckdb_file))
    try:
        reps = con.sql(
            "select report_id, isin, title, body_text, signal_type, "
            "cast(substr(published_at_local, 1, 10) as date) as published "
            "from reports where isin is not null and known_at <= ?",
            params=[as_of],
        ).pl()
        prices = con.sql(
            "select isin, trade_date, close, prev_close, exch_reference from adjusted_prices "
            "where trade_date <= ?",
            params=[day],
        ).pl()
        bench = dict(
            con.sql(
                "select trade_date, wig_ret from benchmark_returns "
                "where wig_ret is not null and trade_date <= ?",
                params=[day],
            ).fetchall()
        )
    finally:
        con.close()
    tabs = extract_all(reps.filter(pl.col("signal_type") != "periodic"))
    divs = latest_dividends(tabs.dividends)
    meets = latest_meetings(tabs.meetings)
    sched = latest_report_dates(tabs.report_dates)
    checked = (
        check_against_exchange(divs.filter(pl.col("ex_date") <= day), prices)
        if not divs.is_empty()
        else pl.DataFrame()
    )
    periodic = reps.filter(pl.col("signal_type") == "periodic").select("isin", "published")
    if not sched.is_empty():
        # a report that came out early is no longer coming up
        done = (
            sched.join(periodic.rename({"published": "out"}), on="isin")
            .filter(
                (pl.col("out") > pl.col("published"))
                & (pl.col("report_date") - pl.col("out")).dt.total_days().is_between(0, 25)
            )
            .select("report_id", "period", "fiscal_year", pl.lit(True).alias("done"))
            .unique()
        )
        sched = sched.join(
            done, on=["report_id", "period", "fiscal_year"], how="left"
        ).with_columns(pl.col("done").fill_null(False))
    gold = work / "gold"
    for key, frame in (
        ("dividends", divs),
        ("meetings", meets),
        ("report_dates", sched),
        ("checked", checked),
    ):
        lake.write_frame(frame, gold / GOLD[key])
    stats = {
        "day": day.isoformat(),
        "checked": checked.height,
        "agree": int(checked["agrees"].sum()) if checked.height else 0,
        "drop": drop_off(checked, bench) if checked.height else {"n": 0},
        "dates": dates_kept(sched, periodic, day),
        "dividends": divs.height,
        "meetings": meets.height,
        "report_dates": sched.height,
    }
    out = gold / STATS_FILE
    out.write_text(json.dumps(stats, indent=1, sort_keys=True), encoding="utf-8")
    return out


# --------------------------------------------------------------------------- site context

HORIZON_DAYS = 45
HISTORY_LIMIT = 10


def _finite_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _checked_lookup(gold: Path) -> dict[tuple[str, date], dict[str, Any]]:
    path = gold / GOLD["checked"]
    if not path.exists():
        return {}
    df = pl.read_parquet(path)
    if df.is_empty() or "isin" not in df.columns or "ex_date" not in df.columns:
        return {}
    out: dict[tuple[str, date], dict[str, Any]] = {}
    for r in df.iter_rows(named=True):
        if r["isin"] is None or r["ex_date"] is None:
            continue
        key = (str(r["isin"]), r["ex_date"])
        prev = out.get(key)
        if prev is None or (r.get("agrees") is True and prev.get("agrees") is not True):
            out[key] = r
    return out


def _period_marker_label(period: str, fiscal_year: int | None) -> str:
    tag = "FY" if period == "annual" else period.upper()
    return f"{tag} {fiscal_year}" if fiscal_year is not None else tag


def _ex_marker_label(dps: float | None, currency: str) -> str:
    if dps is not None:
        return f"Ex-div {dps:.2f} {currency}"
    return "Ex-div"


def context(
    work: Path, day: date, stocks: dict[str, dict[str, Any]], closes: dict[str, float]
) -> dict[str, Any] | None:
    """What the calendar page and the stock pages show, or ``None`` before a first run.

    ``stocks``: ISIN → the stock's page metadata (ticker, slug, name); only stocks with a
    page are listed. ``closes``: ISIN → last close, for the yield.
    """
    import json

    gold = work / "gold"
    if not (gold / STATS_FILE).exists():
        return None
    divs = pl.read_parquet(gold / GOLD["dividends"])
    meets = pl.read_parquet(gold / GOLD["meetings"])
    sched = pl.read_parquet(gold / GOLD["report_dates"])
    checked_by_key = _checked_lookup(gold)
    stats = json.loads((gold / STATS_FILE).read_text(encoding="utf-8"))
    until = day + timedelta(days=HORIZON_DAYS)
    entries: list[dict[str, Any]] = []

    def add(isin: str, when: date | None, kind: str, **kw: Any) -> None:
        st = stocks.get(isin)
        if st is None or when is None or not (day < when <= until):
            return
        entries.append({"date": when, "kind": kind, "isin": isin, "stock": st, **kw})

    dividends = []
    history_by_isin: dict[str, list[dict[str, Any]]] = {}
    hist_all_by_isin: dict[str, list[dict[str, Any]]] = {}
    upcoming_by_isin: dict[str, list[dict[str, Any]]] = {}
    paid_years_by_isin: dict[str, set[int]] = {}
    upcoming_ex_isins: set[str] = set()
    markers_by_isin: dict[str, list[dict[str, Any]]] = {}
    seen_markers: dict[str, set[tuple[date, str, str]]] = {}

    def add_marker(isin: str, when: date | None, kind: str, label: str) -> None:
        if when is None:
            return
        seen = seen_markers.setdefault(isin, set())
        key = (when, kind, label)
        if key in seen:
            return
        seen.add(key)
        markers_by_isin.setdefault(isin, []).append({"date": when, "kind": kind, "label": label})

    if not divs.is_empty():
        for r in divs.filter(pl.col("stage") != "none").iter_rows(named=True):
            isin = str(r["isin"])
            ccy = str(r.get("currency") or "PLN")
            dps = _finite_float(r.get("dps"))
            ex_d: date | None = r.get("ex_date")
            pay_d: date | None = r.get("pay_date")
            pub_d: date | None = r.get("published")
            raw_fy = r.get("fiscal_year")
            fy: int | None = int(raw_fy) if raw_fy is not None else None
            close = closes.get(isin)
            dy = dps / close if dps and dps > 0 and close and close > 0 and ccy == "PLN" else None
            row = {**r, "yield": dy}
            add(isin, ex_d, "ex", div=row)
            add(isin, pay_d, "pay", div=row)
            if isin in stocks and (
                (ex_d and ex_d > day) or (ex_d is None and pay_d and pay_d > day)
            ):
                dividends.append({**row, "stock": stocks[isin]})
            if isin in stocks and ((ex_d and ex_d > day) or (pay_d and pay_d > day)):
                upcoming_by_isin.setdefault(isin, []).append(row)
            if dps is not None and dps > 0:
                streak_fy = fy
                if streak_fy is None:
                    ref_d = ex_d or pay_d or pub_d
                    if ref_d is not None:
                        if str(r["stage"]) == "interim" and ref_d.month >= 7:
                            streak_fy = ref_d.year
                        else:
                            streak_fy = ref_d.year - 1
                if streak_fy is not None:
                    paid_years_by_isin.setdefault(isin, set()).add(streak_fy)
            if ex_d is not None and day < ex_d <= until:
                upcoming_ex_isins.add(isin)
            if ex_d is not None:
                add_marker(isin, ex_d, "ex", _ex_marker_label(dps, ccy))
            if (ex_d is not None and ex_d <= day) or (pay_d is not None and pay_d <= day):
                chk = checked_by_key.get((isin, ex_d)) if ex_d is not None else None
                hist_yield: float | None = dy
                drop_ratio: float | None = None
                agrees: bool | None = None
                if chk is not None:
                    prev_close = _finite_float(chk.get("prev_close"))
                    if (
                        ccy == "PLN"
                        and dps is not None
                        and prev_close is not None
                        and prev_close > 0
                    ):
                        hist_yield = dps / prev_close
                    elif (
                        ccy == "PLN" and (chk_yield := _finite_float(chk.get("yield_"))) is not None
                    ):
                        hist_yield = chk_yield
                    if dps is not None and dps > 0:
                        if (dr := _finite_float(chk.get("drop_ratio"))) is not None:
                            drop_ratio = dr
                        elif (drop_val := _finite_float(chk.get("drop"))) is not None:
                            drop_ratio = drop_val / dps
                        elif (
                            prev_close is not None
                            and (chk_close := _finite_float(chk.get("close"))) is not None
                        ):
                            drop_ratio = (prev_close - chk_close) / dps
                    if chk.get("agrees") is not None:
                        agrees = bool(chk["agrees"])
                if ex_d is not None:
                    year = ex_d.year
                elif pay_d is not None:
                    year = pay_d.year
                else:
                    year = pub_d.year if pub_d is not None else day.year
                hist_row = {
                    "year": year,
                    "fiscal_year": fy,
                    "dps": dps,
                    "currency": ccy,
                    "ex_date": ex_d,
                    "pay_date": pay_d,
                    "stage": str(r["stage"]),
                    "yield": hist_yield,
                    "drop_ratio": drop_ratio,
                    "agrees": agrees,
                }
                history_by_isin.setdefault(isin, []).append(hist_row)
                hist_all_by_isin.setdefault(isin, []).append(hist_row)
    for isin, items in history_by_isin.items():
        items.sort(
            key=lambda d: (d["ex_date"] or d["pay_date"] or date.min, d["pay_date"] or date.min),
            reverse=True,
        )
        history_by_isin[isin] = items[:HISTORY_LIMIT]

    hub_rows: list[dict[str, Any]] = []
    for isin in sorted(set(upcoming_by_isin) | set(hist_all_by_isin)):
        st = stocks.get(isin)
        if st is None:
            continue
        up_list = upcoming_by_isin.get(isin, [])
        past_all = hist_all_by_isin.get(isin, [])
        past_paid = [h for h in past_all if h["dps"] is not None and h["dps"] > 0]
        if up_list:
            chosen = min(
                up_list,
                key=lambda r: r.get("ex_date") or r.get("pay_date") or date.max,
            )
            upcoming = True
            stage = str(chosen["stage"])
            dps_val = _finite_float(chosen.get("dps"))
            ccy_val = str(chosen.get("currency") or "PLN").strip().upper() or "PLN"
            close = _finite_float(closes.get(isin))
            yield_val = (
                dps_val / close
                if dps_val is not None
                and dps_val > 0
                and close is not None
                and close > 0
                and ccy_val == "PLN"
                else None
            )
            ex_val: date | None = chosen.get("ex_date")
            pay_val: date | None = chosen.get("pay_date")
            raw_fy = chosen.get("fiscal_year")
            fy_val: int | None = int(raw_fy) if raw_fy is not None else None
        elif past_paid:
            chosen = max(
                past_paid,
                key=lambda h: (
                    h["ex_date"] or h["pay_date"] or date.min,
                    h["pay_date"] or date.min,
                ),
            )
            upcoming = False
            stage = "past"
            dps_val = _finite_float(chosen.get("dps"))
            ccy_val = str(chosen.get("currency") or "PLN").strip().upper() or "PLN"
            close = _finite_float(closes.get(isin))
            yield_val = (
                dps_val / close
                if dps_val is not None
                and dps_val > 0
                and close is not None
                and close > 0
                and ccy_val == "PLN"
                else None
            )
            ex_val = chosen.get("ex_date")
            pay_val = chosen.get("pay_date")
            fy_val = chosen.get("fiscal_year")
        else:
            continue

        paid_years = paid_years_by_isin.get(isin, set())
        years_paid = len(paid_years)
        streak = 0
        if paid_years:
            yr_cur = max(paid_years)
            while yr_cur in paid_years:
                streak += 1
                yr_cur -= 1
        checked_rows = [h for h in past_all if h["agrees"] is not None]
        agreed_rows = [h for h in checked_rows if h["agrees"] is True]
        drop_vals = [
            float(h["drop_ratio"])
            for h in agreed_rows
            if h["drop_ratio"] is not None and math.isfinite(float(h["drop_ratio"]))
        ]
        median_drop = float(statistics.median(drop_vals)) if drop_vals else None
        hub_rows.append(
            {
                "isin": isin,
                "stock": st,
                "dps": dps_val,
                "currency": ccy_val,
                "yield": yield_val,
                "stage": stage,
                "upcoming": upcoming,
                "ex_date": ex_val,
                "pay_date": pay_val,
                "fiscal_year": fy_val,
                "streak": streak,
                "years_paid": years_paid,
                "median_drop": median_drop,
                "checked_n": len(checked_rows),
                "agreed_n": len(agreed_rows),
            }
        )
    hub_rows.sort(
        key=lambda r: (
            not r["upcoming"],
            r["ex_date"] or date.max,
            -(r["yield"] or 0.0),
            str(r["stock"].get("ticker") or ""),
        )
    )
    if not meets.is_empty():
        for r in meets.filter(pl.col("status") == "convened").iter_rows(named=True):
            add(r["isin"], r["meeting_date"], r["kind"], report_id=r["report_id"])
    if not sched.is_empty():
        for r in sched.iter_rows(named=True):
            if r.get("isin") is None or r.get("report_date") is None:
                continue
            add_marker(
                str(r["isin"]),
                r["report_date"],
                "results",
                _period_marker_label(str(r["period"]), r.get("fiscal_year")),
            )
        fresh = sched.filter((pl.col("published") >= day - timedelta(days=460)) & ~pl.col("done"))
        for r in fresh.iter_rows(named=True):
            add(
                r["isin"],
                r["report_date"],
                "results",
                period=r["period"],
                fiscal_year=r["fiscal_year"],
                report_id=r["report_id"],
            )
    for markers in markers_by_isin.values():
        markers.sort(key=lambda m: (m["date"], 0 if m["kind"] == "ex" else 1, m["label"]))
    entries.sort(key=lambda e: (e["date"], KIND_ORDER.get(e["kind"], 9), e["stock"]["ticker"]))
    dividends.sort(key=lambda d: (d["ex_date"] or d["pay_date"], d["stock"]["ticker"]))
    days: list[dict[str, Any]] = []
    for e in entries:
        if not days or days[-1]["date"] != e["date"]:
            days.append({"date": e["date"], "entries": []})
        days[-1]["entries"].append(e)
    by_isin: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        by_isin.setdefault(e["isin"], []).append(e)
    counts = {k: sum(1 for e in entries if e["kind"] == k) for k in KIND_ORDER}
    return {
        "days": days,
        "dividends": dividends,
        "by_isin": by_isin,
        "counts": counts,
        "stats": stats,
        "until": until,
        "history_by_isin": history_by_isin,
        "upcoming_ex_isins": upcoming_ex_isins,
        "markers_by_isin": markers_by_isin,
        "hub": hub_rows,
    }


KIND_ORDER = {"ex": 0, "pay": 1, "results": 2, "zwz": 3, "nwz": 4, "wz": 5}
