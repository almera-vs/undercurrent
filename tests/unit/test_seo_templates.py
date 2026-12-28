"""Unit tests for SEO meta tags, JSON-LD, feeds wiring, 404.html, and i18n coverage."""

from __future__ import annotations

import ast
import json
import re
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from undercurrent import feeds, i18n, pages, publish


def _sample_event(*, title: str = "Informacja o transakcji") -> dict[str, Any]:
    company = pages.CompanyContext(
        last_close=162.5,
        last_date=date(2026, 11, 12),
        median_close=158.0,
        median_turnover=15_000_000.0,
        buyable=True,
        tier="liquid",
        spark={"en": "", "pl": ""},
    )
    return {
        "report_id": "gpw:100",
        "slug": "gpw-100",
        "ticker": "CDR",
        "short_name": "CDPROJEKT",
        "issuer_name": "CD PROJEKT S.A.",
        "isin": "PLOPTTC00011",
        "stock_slug": "cdr",
        "signal_type": "insider_tx",
        "signal_key": "insider_tx:buy",
        "label_key": "insider_tx:buy",
        "filter": "insider",
        "legal_basis": "Art. 19 MAR",
        "system": "ESPI",
        "report_number": "12/2026",
        "title": title,
        "subject": title,
        "pub_date": date(2026, 11, 12),
        "pub_time": "18:00",
        "pub_day": "",
        "published_at_local": "2026-11-12T18:00:00",
        "known_at": datetime(2026, 11, 12, 17, 5, tzinfo=UTC),
        "source_url": "https://example.invalid/r/100",
        "is_event": True,
        "horizon": 20,
        "entry": 1,
        "day0": date(2026, 11, 12),
        "stat": {
            "verdict": "holds_up",
            "mean_car": 0.032,
            "hit_rate": 0.62,
            "n": 40,
            "oos_mean_net": 0.015,
            "q_value": 0.01,
        },
        "company": company,
        "insider_person": "Jan Kowalski",
        "insider_role": "CEO",
        "insider_side": "buy",
        "insider_venue": None,
        "insider_volume": 1000.0,
        "insider_avg_price": 160.0,
        "insider_value": 160_000.0,
        "insider_currency": "PLN",
        "insider_trade_date": "2026-11-11",
        "insider_source": "text",
        "insider_form_url": None,
        "lead": "",
        "full_text": "",
        "amounts": [],
        "effect": None,
        "xtb_url": None,
        "history": [],
        "path": [],
        "path_n": 0,
        "tail_short": False,
        "tail": -0.08,
        "past": [],
    }


def _sample_tool(staging: Path) -> Any:
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "search.json").write_text("[]", encoding="utf-8")
    return SimpleNamespace(
        staging=staging,
        stocks=[
            {
                "isin": "PLOPTTC00011",
                "ticker": "CDR",
                "name": "CD PROJEKT S.A.",
                "slug": "cdr",
                "market": "GPW",
                "tier": "liquid",
                "listed": True,
                "first": date(2015, 1, 2),
                "last": date(2026, 11, 12),
                "xtb_url": None,
            }
        ],
        screener=[
            {
                "isin": "PLOPTTC00011",
                "close": 162.5,
                "ret": 0.015,
                "x5": 0.02,
                "x20": 0.05,
                "x60": 0.08,
                "x250": 0.22,
                "rsi": 57.0,
                "d50": 0.04,
                "d200": 0.12,
                "dhi": -0.03,
                "dlo": 0.30,
                "new_hi": False,
                "new_lo": False,
                "atr": 0.025,
                "s20": 0.09,
                "beta": 1.05,
                "beta_tbsp": -0.15,
                "z": 0.6,
                "turnover": 45_000_000.0,
                "cost": 0.004,
                "fc": 0.035,
                "fc_rank": 3,
                "insider_net": 160_000.0,
                "prof": 0.18,
                "ey": 0.041,
                "ag": 0.08,
                "acc": -0.02,
            }
        ],
        market={
            "day": date(2026, 11, 12),
            "listed": 410,
            "indices": [],
            "sectors": [],
        },
        risk={},
        valuation={
            "PLOPTTC00011": {
                "market_cap": 16_200_000_000.0,
                "sector": "Gry",
                "sector_code": 515,
                "peer_group": "sector",
                "ep": 0.041,
                "ep_pct": 0.55,
                "pe": 24.3,
                "bp": 0.2,
                "bp_pct": 0.4,
                "pbv": 5.0,
                "fcf_yield": 0.038,
                "fcf_yield_pct": 0.6,
                "ebit_yield": 0.045,
                "ebit_yield_pct": 0.58,
                "dividend_yield": 0.01,
                "dividend_yield_pct": 0.5,
                "value_score_pct": 0.52,
                "dcf": None,
                "fscore": None,
                "stale": None,
                "altman": None,
                "fiscal_year_end": date(2025, 12, 31),
            }
        },
        peers={},
    )


def _sample_ctx(
    staging: Path,
    *,
    site_url: str = "https://almera-vs.github.io/undercurrent/",
    event_title: str = "Informacja o transakcji",
) -> publish.SiteContext:
    ev = _sample_event(title=event_title)
    cal = {
        "counts": {"ex": 1, "pay": 0, "results": 0, "zwz": 0, "nwz": 0, "wz": 0},
        "days": [
            {
                "date": date(2026, 11, 20),
                "entries": [
                    {
                        "date": date(2026, 11, 20),
                        "isin": "PLOPTTC00011",
                        "kind": "ex",
                        "stock": {
                            "isin": "PLOPTTC00011",
                            "ticker": "CDR",
                            "name": "CD PROJEKT S.A.",
                            "slug": "cdr",
                        },
                        "div": {
                            "dps": 1.0,
                            "currency": "PLN",
                            "stage": "resolved",
                            "yield": 0.006,
                            "record_date": date(2026, 11, 23),
                            "ex_date": date(2026, 11, 20),
                            "pay_date": date(2026, 11, 30),
                        },
                    }
                ],
            }
        ],
        "dividends": [],
        "stats": {"checked": 0, "agree": 0, "drop": {}, "dates": {"n": 0}},
        "by_isin": {},
        "history_by_isin": {},
    }
    return publish.SiteContext(
        day=date(2026, 11, 12),
        generated_at=datetime(2026, 11, 12, 19, 45, tzinfo=UTC),
        run={"status": "ok", "finished_at": datetime(2026, 11, 12, 19, 30, tzinfo=UTC)},
        counts={
            "reports": 5,
            "espi": 4,
            "ebi": 1,
            "classified": 5,
            "queued": 0,
            "insider": 2,
            "insider_buy": 1,
            "insider_sell": 1,
            "inside": 1,
            "holder": 1,
            "other": 1,
        },
        worth=[ev],
        feed=[ev],
        stats={20: []},
        summary={
            "tested": 10,
            "holds_up": 1,
            "unconfirmed": 1,
            "eaten_by_costs": 2,
            "untested": 1,
            "noise": 5,
            "too_few": 0,
        },
        events=[ev],
        runs=[],
        coverage={"first_event": date(2015, 3, 2), "events_studied": 12_345},
        health="Run ok",
        health_bits=[("Run {s}", {"s": "ok"})],
        site_url=site_url,
        tool=_sample_tool(staging),
        calendar=cal,
    )


def _extract_meta(html: str, attr: str, name: str) -> str:
    pattern = rf'<meta\s+{attr}="{re.escape(name)}"\s+content="([^"]*)"'
    m = re.search(pattern, html)
    assert m is not None, f"Missing <meta {attr}={name!r}>"
    return m.group(1)


def _extract_json_ld(html: str) -> dict[str, Any]:
    matches = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, flags=re.DOTALL
    )
    assert len(matches) == 1, f"Expected 1 JSON-LD script block, got {len(matches)}"
    parsed = json.loads(matches[0])
    assert isinstance(parsed, dict)
    return parsed


def test_no_google_fonts_anywhere_in_templates() -> None:
    templates_dir = publish.SITE_DIR / "templates"
    for path in templates_dir.glob("*.html"):
        raw = path.read_text(encoding="utf-8")
        assert "fonts.googleapis.com" not in raw, f"Google Fonts link left in {path.name}"
        assert "fonts.gstatic.com" not in raw, f"Google Fonts preconnect left in {path.name}"


def test_render_site_head_seo_feeds_and_json_ld(tmp_path: Path) -> None:
    ctx = _sample_ctx(tmp_path / "staging")
    out = tmp_path / "_site"
    publish.render_site(ctx, out)

    # Root & per-language syndication and SEO files exist
    for rel in (
        "404.html",
        "robots.txt",
        "sitemap.xml",
        "favicon.ico",
        "feed.xml",
        "calendar.ics",
        "en/feed.xml",
        "en/calendar.ics",
        "index.html",
        "en/index.html",
        "stock/cdr.html",
        "en/stock/cdr.html",
        "event/gpw-100.html",
        "en/event/gpw-100.html",
        "calendar.html",
        "en/calendar.html",
    ):
        assert (out / rel).exists(), f"Expected generated file {rel}"

    # Validate robots.txt & XML feeds
    robots = (out / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://almera-vs.github.io/undercurrent/sitemap.xml" in robots
    sitemap_root = ET.fromstring((out / "sitemap.xml").read_text(encoding="utf-8"))
    locs = {
        el.text
        for el in sitemap_root.findall(
            "{http://www.sitemaps.org/schemas/sitemap/0.9}url/{http://www.sitemaps.org/schemas/sitemap/0.9}loc"
        )
        if el.text
    }
    assert "https://almera-vs.github.io/undercurrent/" in locs
    assert "https://almera-vs.github.io/undercurrent/en/" in locs
    assert "https://almera-vs.github.io/undercurrent/stock/cdr.html" in locs
    assert "https://almera-vs.github.io/undercurrent/en/stock/cdr.html" in locs
    assert not any("404.html" in u for u in locs)

    ET.fromstring((out / "feed.xml").read_text(encoding="utf-8"))
    ET.fromstring((out / "en/feed.xml").read_text(encoding="utf-8"))
    ics_bytes = (out / "calendar.ics").read_bytes()
    assert b"\r\r\n" not in ics_bytes
    assert b"BEGIN:VCALENDAR\r\n" in ics_bytes and b"BEGIN:VEVENT\r\n" in ics_bytes

    # Check Polish home page head tags, anti-flash theme script, footer links, and JSON-LD
    pl_home = (out / "index.html").read_text(encoding="utf-8")
    assert "fonts.googleapis.com" not in pl_home
    assert "fonts.gstatic.com" not in pl_home
    assert '<link rel="icon" type="image/svg+xml" href="static/favicon.svg">' in pl_home
    assert '<link rel="icon" href="static/favicon.ico" sizes="any">' in pl_home
    assert '<link rel="canonical" href="https://almera-vs.github.io/undercurrent/">' in pl_home
    assert '<meta property="og:url" content="https://almera-vs.github.io/undercurrent/">' in pl_home
    assert (
        '<link rel="alternate" hreflang="pl" href="https://almera-vs.github.io/undercurrent/">'
        in pl_home
    )
    assert (
        '<link rel="alternate" hreflang="en" '
        'href="https://almera-vs.github.io/undercurrent/en/">' in pl_home
    )
    assert (
        '<link rel="alternate" hreflang="x-default" '
        'href="https://almera-vs.github.io/undercurrent/">' in pl_home
    )
    assert (
        '<link rel="alternate" type="application/atom+xml" '
        'title="Undercurrent · Kanał raportów" href="feed.xml">' in pl_home
    )
    assert "prefers-color-scheme: light" in pl_home
    assert "document.documentElement.dataset.theme" in pl_home
    assert 'href="feed.xml"' in pl_home and 'href="calendar.ics"' in pl_home
    home_ld = _extract_json_ld(pl_home)
    assert home_ld["@context"] == "https://schema.org"
    types = {node["@type"] for node in home_ld["@graph"]}
    assert types == {"Organization", "WebSite"}

    # Check stock page dynamic description + hreflang from depth=1 + stock JSON-LD
    pl_stock = (out / "stock/cdr.html").read_text(encoding="utf-8")
    en_stock = (out / "en/stock/cdr.html").read_text(encoding="utf-8")
    pl_stock_desc = _extract_meta(pl_stock, "name", "description")
    assert _extract_meta(pl_stock, "property", "og:description") == pl_stock_desc
    assert "CDR (Cd Projekt S.A.)" in pl_stock_desc
    assert "162,50 PLN" in pl_stock_desc
    assert "Gry" in pl_stock_desc
    assert "C/Z 24,3" in pl_stock_desc
    assert "GPW" in pl_stock_desc
    assert '<link rel="icon" type="image/svg+xml" href="../static/favicon.svg">' in pl_stock
    assert '<link rel="icon" type="image/svg+xml" href="../../static/favicon.svg">' in en_stock
    assert 'href="../feed.xml"' in en_stock and 'href="../calendar.ics"' in en_stock
    stock_ld = _extract_json_ld(pl_stock)
    assert stock_ld["@graph"][0]["description"] == pl_stock_desc
    assert stock_ld["@graph"][1]["tickerSymbol"] == "CDR"

    en_stock_desc = _extract_meta(en_stock, "name", "description")
    assert "162.50 PLN" in en_stock_desc and "P/E 24.3" in en_stock_desc

    # Check event page dynamic description + NewsArticle JSON-LD
    pl_event = (out / "event/gpw-100.html").read_text(encoding="utf-8")
    pl_ev_desc = _extract_meta(pl_event, "name", "description")
    assert "CDR" in pl_ev_desc and "2026-11-12" in pl_ev_desc
    ev_ld = _extract_json_ld(pl_event)
    assert ev_ld["@type"] == "NewsArticle"
    assert ev_ld["description"] == pl_ev_desc

    # Calendar page subscribe (.ics) CTA button
    pl_cal = (out / "calendar.html").read_text(encoding="utf-8")
    en_cal = (out / "en/calendar.html").read_text(encoding="utf-8")
    assert '<a class="btn btn-ghost cal-sub" href="calendar.ics">' in pl_cal
    assert '<a class="btn btn-ghost cal-sub" href="calendar.ics">' in en_cal


def test_json_ld_escapes_closing_script_tag(tmp_path: Path) -> None:
    malicious = "Umowa </script><script>alert('xss')</script> z kontrahentem"
    ctx = _sample_ctx(tmp_path / "staging", event_title=malicious)
    ev = ctx.events[0]
    ev["signal_type"] = "inside_info"
    ev["label_key"] = "inside_info:large_contract"
    out = tmp_path / "_site"
    publish.render_site(ctx, out)

    html = (out / "event/gpw-100.html").read_text(encoding="utf-8")
    assert "<script>alert(" not in html
    parsed = _extract_json_ld(html)
    assert "</script><script>alert('xss')</script>" in parsed["headline"]


@pytest.mark.parametrize(
    ("site_url", "expected_base"),
    [
        ("https://almera-vs.github.io/undercurrent/", "/undercurrent/"),
        ("https://almera-vs.github.io/undercurrent", "/undercurrent/"),
        ("https://undercurrent.example.com/", "/"),
    ],
)
def test_404_uses_root_relative_paths_and_noindex(
    tmp_path: Path, site_url: str, expected_base: str
) -> None:
    ctx = _sample_ctx(tmp_path / "staging", site_url=site_url)
    out = tmp_path / "_site"
    publish.render_site(ctx, out)

    html = (out / "404.html").read_text(encoding="utf-8")
    assert '<meta name="robots" content="noindex">' in html
    assert 'rel="canonical"' not in html
    assert 'property="og:url"' not in html
    assert '<link rel="alternate" hreflang=' not in html
    assert f'href="{expected_base}static/style.css?v=2026-11-12"' in html
    assert f'href="{expected_base}static/favicon.svg"' in html
    assert f'href="{expected_base}static/favicon.ico"' in html
    assert f'src="{expected_base}static/js/search.js?v=2026-11-12"' in html
    assert f'"{expected_base}data/search.json?v=2026-11-12"' in html
    assert f'"{expected_base}stock/"' in html
    assert f'href="{expected_base}en/index.html"' in html
    for target in ("index.html", "screener.html", "reports.html", "signals.html", "calendar.html"):
        assert f'href="{expected_base}{target}"' in html


@pytest.mark.parametrize("lang", i18n.LANGS)
def test_every_page_has_distinct_non_empty_meta_description(tmp_path: Path, lang: str) -> None:
    ctx = _sample_ctx(tmp_path / f"staging_{lang}")
    out = tmp_path / f"_site_{lang}"
    publish.render_site(ctx, out)

    base = out if lang == i18n.DEFAULT_LANG else out / lang
    pages_to_check = (
        "index.html",
        "screener.html",
        "reports.html",
        "signals-20d.html",
        "calendar.html",
        "pick.html",
        "owners.html",
        "archive.html",
        "how.html",
        "glossary.html",
        "pipeline.html",
        "stock/cdr.html",
        "event/gpw-100.html",
    )
    seen: dict[str, str] = {}
    for rel in pages_to_check:
        html = (base / rel).read_text(encoding="utf-8")
        desc = _extract_meta(html, "name", "description")
        og_desc = _extract_meta(html, "property", "og:description")
        assert desc and desc == og_desc
        assert desc not in seen, f"{rel} shares meta description with {seen[desc]}: {desc!r}"
        seen[desc] = rel


def test_all_template_translation_keys_covered_in_pl_and_no_duplicates() -> None:
    # Ensure i18n.py has no duplicate dictionary keys in PL or EN_OVERRIDES
    i18n_src = Path(i18n.__file__).read_text(encoding="utf-8")
    tree = ast.parse(i18n_src)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id in ("PL", "EN_OVERRIDES")
            and isinstance(node.value, ast.Dict)
        ):
            keys = [
                k.value
                for k in node.value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            ]
            assert len(keys) == len(set(keys)), f"Duplicate keys in i18n.{node.target.id}"

    # Every static _('...') call across all Jinja templates must exist in i18n.PL
    templates_dir = publish.SITE_DIR / "templates"
    call_re = re.compile(
        r"""_\(\s*(?:'([^'\\]*(?:\\.[^'\\]*)*)'|"([^"\\]*(?:\\.[^"\\]*)*)")\s*([,)])"""
    )
    missing: list[tuple[str, str]] = []
    for path in sorted(templates_dir.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        # Also verify template compiles cleanly in both languages
        for lang in i18n.LANGS:
            publish._env(lang).get_template(path.name)
        for m in call_re.finditer(text):
            raw = m.group(1) if m.group(1) is not None else m.group(2)
            key = raw.replace("\\'", "'").replace('\\"', '"')
            if key not in i18n.PL:
                missing.append((path.name, key))
    assert not missing, f"Missing Polish translations in i18n.PL: {missing}"


def test_canonical_urls_match_feeds_helper() -> None:
    site = "https://almera-vs.github.io/undercurrent/"
    assert feeds.canonical_url(site, "index.html", "pl") == site
    assert feeds.canonical_url(site, "index.html", "en") == f"{site}en/"
    assert (
        feeds.canonical_url(site, "stock/cdr.html", "pl")
        == "https://almera-vs.github.io/undercurrent/stock/cdr.html"
    )
    assert (
        feeds.canonical_url(site, "stock/cdr.html", "en")
        == "https://almera-vs.github.io/undercurrent/en/stock/cdr.html"
    )
