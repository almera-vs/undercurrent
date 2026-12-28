from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

from undercurrent import feeds

SITE_URL = "https://almera-vs.github.io/undercurrent"
NS_SITEMAP = {"sm": feeds.SITEMAP_NS, "xhtml": feeds.XHTML_NS}
NS_ATOM = {"atom": feeds.ATOM_NS}


def test_canonical_url_normalizes_root_and_languages() -> None:
    assert (
        feeds.canonical_url("https://example.com/undercurrent", "index.html", "pl")
        == "https://example.com/undercurrent/"
    )
    assert (
        feeds.canonical_url("https://example.com/undercurrent/", "/index.html", "en")
        == "https://example.com/undercurrent/en/"
    )
    assert (
        feeds.canonical_url("https://example.com/undercurrent", "", "pl")
        == "https://example.com/undercurrent/"
    )
    assert (
        feeds.canonical_url("https://example.com/undercurrent", "stock/cdr.html", "pl")
        == "https://example.com/undercurrent/stock/cdr.html"
    )
    assert (
        feeds.canonical_url("https://example.com/undercurrent/", "/stock/cdr.html", "en")
        == "https://example.com/undercurrent/en/stock/cdr.html"
    )


def test_render_robots_normalizes_trailing_slash() -> None:
    txt = feeds.render_robots(SITE_URL)
    assert "User-agent: *" in txt
    assert "Allow: /" in txt
    assert "Sitemap: https://almera-vs.github.io/undercurrent/sitemap.xml\n" in txt


def test_render_sitemap_xml_validity_exclusions_and_hreflang_symmetry() -> None:
    pages = [
        "screener.html",
        "index.html",
        "404.html",
        "signals.html",
        "signals-20d.html",
        "screener.html",  # duplicate
        "/stock/cdr.html",
        "event/espi-123.html",
    ]
    xml_text = feeds.render_sitemap(SITE_URL, pages, date(2026, 11, 9))
    root = ET.fromstring(xml_text)
    assert root.tag == f"{{{feeds.SITEMAP_NS}}}urlset"

    urls = root.findall("sm:url", NS_SITEMAP)
    # 5 unique valid paths * 2 languages = 10 <url> entries
    assert len(urls) == 10

    locs = [u.findtext("sm:loc", default="", namespaces=NS_SITEMAP) for u in urls]
    assert locs[0] == "https://almera-vs.github.io/undercurrent/"
    assert locs[1] == "https://almera-vs.github.io/undercurrent/en/"
    assert not any("404.html" in loc for loc in locs)
    assert not any(loc.endswith("/signals.html") for loc in locs)
    assert "https://almera-vs.github.io/undercurrent/signals-20d.html" in locs
    assert "https://almera-vs.github.io/undercurrent/en/signals-20d.html" in locs

    # Every pair (PL, EN) must declare identical pl / en / x-default hreflang links
    for i in range(0, len(urls), 2):
        pl_entry, en_entry = urls[i], urls[i + 1]
        pl_loc = pl_entry.findtext("sm:loc", namespaces=NS_SITEMAP)
        en_loc = en_entry.findtext("sm:loc", namespaces=NS_SITEMAP)
        for entry in (pl_entry, en_entry):
            assert entry.findtext("sm:lastmod", namespaces=NS_SITEMAP) == "2026-11-09"
            links = {
                el.attrib["hreflang"]: el.attrib["href"]
                for el in entry.findall("xhtml:link", NS_SITEMAP)
            }
            assert links == {
                "pl": pl_loc,
                "en": en_loc,
                "x-default": pl_loc,
            }


def test_render_atom_feed_with_pick_and_deduplicated_sorted_events() -> None:
    ctx = SimpleNamespace(
        day=date(2026, 11, 9),
        generated_at=datetime(2026, 11, 9, 18, 45, 12, tzinfo=UTC),
        site_url=SITE_URL,
        pick={
            "ready": True,
            "held_since": date(2026, 11, 2),
            "summary": {"verdict": "beats_wig"},
            "pick": {"isin": "PLOPTTC00011", "ticker": "CDR", "name": "CD PROJEKT"},
        },
        events=[
            {
                "report_id": "espi:100",
                "slug": "espi-100",
                "ticker": "KGH",
                "signal_type": "inside_info",
                "signal_key": "inside_info:large_contract",
                "label_key": "inside_info:large_contract",
                "title": "Zawarcie znaczącej umowy & aneksu <2026>\x07",
                "published_at_local": "2026-11-08 16:10:00",
                "pub_date": date(2026, 11, 8),
                "known_at": datetime(2026, 11, 8, 15, 12, 0, tzinfo=UTC),
            },
            {
                "report_id": "espi:200",
                "slug": "espi-200",
                "ticker": "PKO",
                "signal_type": "insider_tx",
                "signal_key": "insider_tx:buy",
                "label_key": "insider_tx:buy",
                "insider_role": "CEO",
                "insider_side": "buy",
                "insider_volume": 1500,
                "insider_avg_price": 50.25,
                "insider_value": 75375.0,
                "insider_currency": "PLN",
                "published_at_local": "2026-11-09 17:30:00",
                "pub_date": date(2026, 11, 9),
                "known_at": datetime(2026, 11, 9, 16, 35, 0, tzinfo=UTC),
            },
            # Duplicate report_id must be skipped
            {
                "report_id": "espi:200",
                "slug": "espi-200",
                "ticker": "PKO",
                "signal_type": "insider_tx",
                "signal_key": "insider_tx:buy",
                "label_key": "insider_tx:buy",
                "published_at_local": "2026-11-09 17:30:00",
            },
        ],
    )

    xml_pl = feeds.render_atom_feed(ctx, lang="pl", max_entries=40)
    root_pl = ET.fromstring(xml_pl)
    assert root_pl.tag == f"{{{feeds.ATOM_NS}}}feed"
    assert root_pl.attrib.get("{http://www.w3.org/XML/1998/namespace}lang") == "pl"
    assert root_pl.findtext("atom:updated", namespaces=NS_ATOM) == "2026-11-09T18:45:12Z"

    links_pl = {el.attrib["rel"]: el.attrib["href"] for el in root_pl.findall("atom:link", NS_ATOM)}
    assert links_pl["self"] == "https://almera-vs.github.io/undercurrent/feed.xml"
    assert links_pl["alternate"] == "https://almera-vs.github.io/undercurrent/"

    entries = root_pl.findall("atom:entry", NS_ATOM)
    assert len(entries) == 3

    # Entry 0: Stock of the Week
    assert (
        entries[0].findtext("atom:id", namespaces=NS_ATOM)
        == "tag:undercurrent,week:2026-11-02:pick:CDR:pl"
    )
    assert "CDR" in entries[0].findtext("atom:title", default="", namespaces=NS_ATOM)
    assert (
        entries[0].find("atom:link", NS_ATOM).attrib["href"]  # type: ignore[union-attr]
        == "https://almera-vs.github.io/undercurrent/pick.html"
    )

    # Entry 1: Newer event (PKO, 2026-11-09)
    assert entries[1].findtext("atom:title", namespaces=NS_ATOM) == "PKO · Zakup przez insidera"
    assert "prezes zarządu" in entries[1].findtext("atom:summary", default="", namespaces=NS_ATOM)
    assert (
        entries[1].find("atom:link", NS_ATOM).attrib["href"]  # type: ignore[union-attr]
        == "https://almera-vs.github.io/undercurrent/event/espi-200.html"
    )

    # Entry 2: Older event (KGH, 2026-11-08) with XML special chars & control char stripped
    assert entries[2].findtext("atom:title", namespaces=NS_ATOM) == "KGH · Znacząca umowa"
    assert (
        entries[2].findtext("atom:summary", namespaces=NS_ATOM)
        == "Zawarcie znaczącej umowy & aneksu <2026>"
    )

    # English feed localization & max_entries truncation
    xml_en = feeds.render_atom_feed(ctx, lang="en", max_entries=2)
    root_en = ET.fromstring(xml_en)
    assert root_en.attrib.get("{http://www.w3.org/XML/1998/namespace}lang") == "en"
    en_entries = root_en.findall("atom:entry", NS_ATOM)
    assert len(en_entries) == 2
    assert (
        en_entries[0].findtext("atom:id", namespaces=NS_ATOM)
        == "tag:undercurrent,week:2026-11-02:pick:CDR:en"
    )
    assert en_entries[1].findtext("atom:title", namespaces=NS_ATOM) == "PKO · Insider buy"
    assert "CEO bought" in en_entries[1].findtext("atom:summary", default="", namespaces=NS_ATOM)


def test_render_atom_feed_handles_empty_events_and_no_pick() -> None:
    ctx = SimpleNamespace(
        day=date(2026, 11, 9),
        generated_at=None,
        site_url=SITE_URL,
        pick=None,
        events=[],
    )
    xml_text = feeds.render_atom_feed(ctx, lang="pl")
    root = ET.fromstring(xml_text)
    assert root.findall("atom:entry", NS_ATOM) == []
    assert root.find("atom:author/atom:name", NS_ATOM) is not None


def _unfold_ics(ics: str) -> list[str]:
    assert "\n" not in ics.replace("\r\n", "")
    assert ics.endswith("\r\n")
    raw_lines = ics[:-2].split("\r\n")
    for line in raw_lines:
        assert len(line.encode("utf-8")) <= 75, f"Line exceeds 75 octets: {line!r}"
    unfolded: list[str] = []
    for line in raw_lines:
        if line.startswith(" ") and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def test_render_calendar_ics_crlf_folding_escaping_and_kinds() -> None:
    long_company = (
        "Spółka Akcyjna z Bardzo Długą Polską Nazwą, Przecinkiem; Średnikiem \\ Ukośnikiem "
        "oraz Wieloma Znakami Diakrytycznymi Żółć Gęślą Jaźń S.A."
    )
    stock_cdr = {"isin": "PLOPTTC00011", "ticker": "CDR", "name": long_company, "slug": "cdr"}
    stock_kgh = {
        "isin": "PLKGHM000017",
        "ticker": "KGH",
        "name": "KGHM Polska Miedź",
        "slug": "kgh",
    }

    ctx = SimpleNamespace(
        day=date(2026, 11, 9),
        generated_at=datetime(2026, 11, 9, 19, 0, 0, tzinfo=UTC),
        site_url=SITE_URL,
        calendar={
            "days": [
                {
                    "date": date(2026, 11, 15),
                    "entries": [
                        {
                            "date": date(2026, 11, 15),
                            "kind": "ex",
                            "isin": "PLOPTTC00011",
                            "stock": stock_cdr,
                            "div": {
                                "stage": "resolved",
                                "dps": 1.5,
                                "currency": "PLN",
                                "record_date": date(2026, 11, 16),
                                "ex_date": date(2026, 11, 15),
                                "pay_date": date(2026, 11, 30),
                                "yield": 0.024,
                            },
                        },
                        {
                            "date": date(2026, 11, 15),
                            "kind": "results",
                            "isin": "PLKGHM000017",
                            "stock": stock_kgh,
                            "period": "q3",
                            "fiscal_year": 2026,
                        },
                        {
                            "date": date(2026, 11, 15),
                            "kind": "results",
                            "isin": "PLKGHM000017",
                            "stock": stock_kgh,
                            "period": "annual",
                            "fiscal_year": 2025,
                        },
                    ],
                },
                {
                    "date": date(2026, 11, 30),
                    "entries": [
                        {
                            "date": date(2026, 11, 30),
                            "kind": "pay",
                            "isin": "PLOPTTC00011",
                            "stock": stock_cdr,
                            "div": {
                                "stage": "resolved",
                                "dps": 1.5,
                                "currency": "PLN",
                                "ex_date": date(2026, 11, 15),
                                "pay_date": date(2026, 11, 30),
                            },
                        },
                        {
                            "date": date(2026, 11, 30),
                            "kind": "zwz",
                            "isin": "PLKGHM000017",
                            "stock": stock_kgh,
                        },
                    ],
                },
            ]
        },
    )

    ics_pl = feeds.render_calendar_ics(ctx, lang="pl")
    # Valid UTF-8 guarantees no multi-byte character was split across a fold
    ics_pl.encode("utf-8").decode("utf-8")
    lines = _unfold_ics(ics_pl)

    assert lines[0] == "BEGIN:VCALENDAR"
    assert lines[-1] == "END:VCALENDAR"
    assert "VERSION:2.0" in lines
    assert "PRODID:-//Undercurrent//GPW Calendar//EN" in lines
    assert "CALSCALE:GREGORIAN" in lines
    assert "METHOD:PUBLISH" in lines
    assert "X-WR-TIMEZONE:Europe/Warsaw" in lines

    uids = [ln[4:] for ln in lines if ln.startswith("UID:")]
    assert len(uids) == 5
    assert len(set(uids)) == 5
    assert "cal-PLOPTTC00011-ex-20261115@undercurrent" in uids
    assert "DTSTART;VALUE=DATE:20261115" in lines
    assert "DTEND;VALUE=DATE:20261116" in lines
    assert "URL:https://almera-vs.github.io/undercurrent/stock/cdr.html" in lines

    descriptions = [ln for ln in lines if ln.startswith("DESCRIPTION:")]
    assert any(r"\," in d and r"\;" in d and r"\\" in d and r"\n" in d for d in descriptions)

    ics_en = feeds.render_calendar_ics(ctx, lang="en")
    en_lines = _unfold_ics(ics_en)
    assert "URL:https://almera-vs.github.io/undercurrent/en/stock/cdr.html" in en_lines
    assert any("Ex-dividend" in ln for ln in en_lines if ln.startswith("SUMMARY:"))
    assert any("AGM" in ln for ln in en_lines if ln.startswith("SUMMARY:"))


def test_render_calendar_ics_handles_none_and_empty() -> None:
    for cal_val in (None, {"days": []}):
        ctx = SimpleNamespace(
            day=date(2026, 11, 9),
            generated_at=datetime(2026, 11, 9, 19, 0, 0, tzinfo=UTC),
            site_url=SITE_URL,
            calendar=cal_val,
        )
        ics = feeds.render_calendar_ics(ctx, lang="pl")
        lines = _unfold_ics(ics)
        assert lines[0] == "BEGIN:VCALENDAR"
        assert lines[-1] == "END:VCALENDAR"
        assert not any(ln == "BEGIN:VEVENT" for ln in lines)


def test_json_ld_builders_serialize_valid_schema_org_objects() -> None:
    site_ld = feeds.site_json_ld(SITE_URL, "pl", "Radar GPW i NewConnect.")
    assert site_ld["@context"] == "https://schema.org"
    graph_types = {node["@type"] for node in site_ld["@graph"]}
    assert graph_types == {"Organization", "WebSite"}
    ws = next(n for n in site_ld["@graph"] if n["@type"] == "WebSite")
    assert (
        ws["potentialAction"]["target"]["urlTemplate"]
        == "https://almera-vs.github.io/undercurrent/screener.html#q={search_term_string}"
    )

    stock_meta: dict[str, Any] = {
        "isin": "PLOPTTC00011",
        "ticker": "CDR",
        "name": "CD PROJEKT",
        "market": "GPW",
        "slug": "cdr",
    }
    stock_url = feeds.canonical_url(SITE_URL, "stock/cdr.html", "en")
    stock_ld = feeds.stock_json_ld(SITE_URL, "en", stock_meta, stock_url, "CDR stock page.")
    assert stock_ld["@context"] == "https://schema.org"
    corp = next(n for n in stock_ld["@graph"] if n["@type"] == "Corporation")
    assert corp["tickerSymbol"] == "CDR"
    assert corp["exchange"] == "GPW"
    assert corp["identifier"]["value"] == "PLOPTTC00011"

    nc_ld = feeds.stock_json_ld(
        SITE_URL,
        "pl",
        {**stock_meta, "market": "NC"},
        feeds.canonical_url(SITE_URL, "stock/cdr.html", "pl"),
        "Spółka NewConnect.",
    )
    nc_corp = next(n for n in nc_ld["@graph"] if n["@type"] == "Corporation")
    assert nc_corp["exchange"] == "NewConnect"

    ev = {
        "ticker": "CDR",
        "issuer_name": "CD PROJEKT S.A.",
        "isin": "PLOPTTC00011",
        "label_key": "inside_info:large_contract",
        "title": "Podpisanie umowy dystrybucyjnej",
        "published_at_local": "2026-11-09 17:42:00",
    }
    ev_url = feeds.canonical_url(SITE_URL, "event/espi-999.html", "pl")
    ev_ld = feeds.event_json_ld(SITE_URL, "pl", ev, ev_url, "Opis zdarzenia.")
    assert ev_ld["@context"] == "https://schema.org"
    assert ev_ld["@type"] == "NewsArticle"
    assert "CDR" in ev_ld["headline"]
    assert ev_ld["datePublished"].startswith("2026-11-09T17:42:00")
    assert ev_ld["inLanguage"] == "pl"
    assert ev_ld["url"] == ev_url
    assert ev_ld["publisher"]["name"] == "Undercurrent"

    # All JSON-LD dicts must round-trip cleanly through json.dumps
    for obj in (site_ld, stock_ld, nc_ld, ev_ld):
        encoded = json.dumps(obj, ensure_ascii=False)
        assert json.loads(encoded)["@context"] == "https://schema.org"


def test_atom_feed_insider_branches_and_pick_fallback_day() -> None:
    ctx = SimpleNamespace(
        day=date(2026, 7, 15),
        generated_at=None,
        site_url=SITE_URL,
        pick={
            "ready": True,
            "held_since": None,
            "summary": {"verdict": "unconfirmed"},
            "pick": {"isin": "PLKGHM000017", "ticker": "KGH", "name": "KGHM"},
        },
        events=[
            {
                "report_id": "espi:301",
                "slug": "espi-301",
                "ticker": "ALE",
                "signal_type": "insider_tx",
                "label_key": "insider_tx:sell",
                "insider_role": "board",
                "insider_side": "sell",
                "insider_volume": 2500,
                "insider_avg_price": 12.5,
                "insider_value": 31250.0,
                "insider_currency": "EUR",
                "published_at_local": "2026-07-15 14:20:00",
            },
            {
                "report_id": "espi:302",
                "slug": "espi-302",
                "ticker": "CCC",
                "signal_type": "insider_tx",
                "label_key": "insider_tx:unknown",
                "insider_role": "supervisory_board",
                "insider_side": "",
                "published_at_local": "2026-07-15 12:00:00",
            },
            {
                "report_id": "ebi:303",
                "slug": "ebi-303",
                "ticker": "XYZ",
                "signal_type": "inside_info",
                "label_key": "inside_info:other",
                "title": None,
                "published_at_local": "2026-07-15 10:00:00",
            },
        ],
    )
    for lang in ("pl", "en"):
        xml_out = feeds.render_atom_feed(ctx, lang=lang)
        root = ET.fromstring(xml_out)
        entries = root.findall("atom:entry", NS_ATOM)
        assert len(entries) == 4
        assert (
            entries[0].findtext("atom:id", namespaces=NS_ATOM)
            == f"tag:undercurrent,week:2026-07-15:pick:KGH:{lang}"
        )
        summaries = [
            e.findtext("atom:summary", default="", namespaces=NS_ATOM) for e in entries[1:]
        ]
        assert "EUR" in summaries[0]
        assert "19 MAR" in summaries[1]
        assert summaries[2] == ("(bez tytułu)" if lang == "pl" else "(no title)")


def test_ics_folding_never_splits_multibyte_utf8_across_any_offset() -> None:
    for ch in ("ą", "—", "📈"):  # 2-byte, 3-byte, and 4-byte UTF-8 characters
        for prefix_len in range(60, 80):
            raw = "SUMMARY:" + ("A" * prefix_len) + (ch * 12)
            folded = feeds._ics_fold(raw)
            segments = folded.split("\r\n")
            for seg in segments:
                encoded = seg.encode("utf-8")
                assert len(encoded) <= 75
                encoded.decode("utf-8")
            unfolded = segments[0] + "".join(s[1:] for s in segments[1:])
            assert unfolded == raw
