from datetime import UTC, date, datetime

import httpx
import polars as pl

from undercurrent import lake, pipeline, publish


def _ctx(worth=None):
    return publish.SiteContext(
        day=date(2026, 11, 9),
        generated_at=datetime(2026, 11, 9, tzinfo=UTC),
        run={},
        counts={"reports": 214},
        worth=worth or [],
        feed=[],
        stats={},
        summary={},
        events=[],
        runs=[],
        coverage={},
        health="Run ok",
        site_url="https://example.test/",
    )


def test_digest_message_lists_worth_and_disclaimer():
    item = {
        "ticker": "KDX",
        "label": "Insider buy",
        "fact": "CEO bought 42,000 shares.",
        "slug": "gpw-1",
        "stat": {"mean_car": 0.031, "n": 146, "verdict": "holds_up"},
    }
    text, markup = publish.digest_message(_ctx([item] * 7))
    assert text.startswith("<b>GPW digest · Mon 9 Nov</b>")
    assert text.count("KDX") == 5  # at most 5 items
    assert "+3.1% / 20d after entry · n=146 · ✓ holds up" in text
    assert "Not investment advice. Historical statistics only." in text
    assert markup["inline_keyboard"][0][0]["url"] == "https://example.test/reports.html"
    assert markup["inline_keyboard"][0][1]["url"].endswith("event/gpw-1.html")


def test_digest_escapes_html():
    item = {
        "ticker": "A<B",
        "label": "x",
        "fact": "1 < 2 & 3",
        "slug": "s",
        "stat": {"mean_car": 0.0, "n": 10, "verdict": "noise"},
    }
    text, _ = publish.digest_message(_ctx([item]))
    assert "A&lt;B" in text and "1 &lt; 2 &amp; 3" in text


def test_send_telegram_posts_without_leaking_token(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SECRET")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    seen = {}

    def handler(req):
        seen["path"] = req.url.path
        seen["body"] = req.content.decode()
        return httpx.Response(500, text="nope")

    ok = publish.send_telegram(
        "hi", {"inline_keyboard": []}, transport=httpx.MockTransport(handler)
    )
    assert not ok
    assert seen["path"] == "/bot123:SECRET/sendMessage"
    assert "chat_id=42" in seen["body"] and "parse_mode=HTML" in seen["body"]
    assert "SECRET" not in caplog.text


def test_send_telegram_unconfigured_is_noop(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert publish.send_telegram("hi") is False


def test_is_stale(tmp_path):
    now = datetime(2026, 11, 9, 19, 15, tzinfo=UTC)  # Monday
    assert publish.is_stale(tmp_path, now) == "no runs recorded"
    row = {
        "run_date": date(2026, 11, 6),
        "started_at": now,
        "finished_at": now,
        "status": "ok",
        "reports_listed": 1,
        "reports_new": 1,
        "reports_failed": 0,
        "prices_gpw_rows": 1,
        "prices_nc_rows": 1,
        "nc_pending": False,
        "notes": None,
    }
    lake.write_state(tmp_path, "runs", pl.DataFrame([row], schema=pipeline.RUNS_SCHEMA))
    assert "no successful run for 2026-11-09" in publish.is_stale(tmp_path, now)
    row["run_date"] = date(2026, 11, 9)
    lake.write_state(tmp_path, "runs", pl.DataFrame([row], schema=pipeline.RUNS_SCHEMA))
    assert publish.is_stale(tmp_path, now) is None
    # a check delivered late (after midnight) still asks about Monday's run
    assert publish.is_stale(tmp_path, datetime(2026, 11, 10, 1, 30, tzinfo=UTC)) is None
    # before 20:15 the run that is due is the previous weekday's; at weekends, Friday's
    assert "2026-11-06" in publish.is_stale(tmp_path, datetime(2026, 11, 9, 17, 0, tzinfo=UTC))
    assert "2026-11-06" in publish.is_stale(tmp_path, datetime(2026, 11, 8, 12, tzinfo=UTC))


def test_formatting_helpers():
    assert publish.pct(0.031) == "+3.1%" and publish.pct(None) == "—"
    assert publish.num(0) == "0" and publish.num(1234567) == "1,234,567"
    assert publish.short_pln(772800) == "773k"
    assert publish.short_pln(56_860_000_000) == "56.9bn"
    assert publish.tone(-0.1) == "down" and publish.tone(0.1) == "up"


def test_car_chart_svg():
    path = [
        {"day": d, "mean_car": d / 1000, "lo": d / 1000 - 0.01, "hi": d / 1000 + 0.01}
        for d in range(-5, 21)
    ]
    svg = publish.car_chart_svg(path)
    assert svg.startswith("<svg") and 'class="entry"' in svg and "+2.0%" in svg
    assert "Not enough" in publish.car_chart_svg([])


def test_polish_formatting_and_plurals() -> None:
    from undercurrent import i18n

    assert i18n.pct(0.031, "pl") == "+3,1%"
    assert i18n.num(1234567, "pl") == "1\xa0234\xa0567"
    assert i18n.num(18.4, "pl") == "18,40"
    assert i18n.short_pln(772800, "pl") == "773 tys."
    assert i18n.short_pln(56_860_000_000, "pl") == "56,9 mld"
    assert [i18n.plural("pl", n, "event worth a look today").split()[0] for n in (1, 3, 5, 22)] == [
        "zdarzenie",
        "zdarzenia",
        "zdarzeń",
        "zdarzenia",
    ]
    assert i18n.long_date(date(2026, 11, 9), "pl") == "poniedziałek, 9 listopada 2026"


def test_fact_line_polish_and_english() -> None:
    row = {
        "signal_type": "insider_tx",
        "insider_role": "CEO",
        "insider_side": "buy",
        "insider_volume": 42000.0,
        "insider_avg_price": 18.4,
        "insider_value": 772800.0,
    }
    assert publish._fact_line(row, "pl") == (
        "Zakup (prezes zarządu): 42\xa0000 akcji po 18,40 zł (773 tys. zł)."
    )
    assert publish._fact_line(row) == "CEO bought 42,000 shares at 18.40 PLN (773k PLN)."
    gift = {**row, "insider_side": "gift", "insider_volume": None}
    assert "Darowizna" in publish._fact_line(gift, "pl")


def test_zero_is_never_signed():
    from undercurrent import i18n

    assert i18n.pct(-0.0004) == "0.0%" and i18n.pct(0.0004, "pl") == "0,0%"
    assert i18n.pct(-0.0006) == "-0.1%"
    assert publish._tick_label(0.0, 0.01, "en") == "0%"
    assert publish._tick_label(-0.06, 0.01, "pl") == "-6%"
    assert publish._tick_label(0.005, 0.001, "pl") == "+0,5%"


def test_untitled_report_is_named_by_kind():
    r = {"signal_type": "periodic", "title": None, "subject": None, "kind": "Kwartalny"}
    assert publish._fact_line(r, "pl") == "Raport kwartalny"
    assert publish._fact_line({**r, "kind": None}, "pl") == "(bez tytułu)"
    assert publish._fact_line({**r, "kind": None}, "en") == "(no title)"


def test_legal_basis_letters_are_repaired():
    broken = "Art. 19 ust. 3 Rozporzdzenia MAR informacja o osobach penice obowizki zarzdcze"
    fixed = publish.repair_basis(broken)
    assert "Rozporządzenia" in fixed and "pełniące obowiązki zarządcze" in fixed
    assert publish.repair_basis(None) is None


def test_chart_marks_this_reports_entry():
    path = [{"day": d, "mean_car": 0.001 * d, "lo": -0.01, "hi": 0.01} for d in range(-5, 21)]
    assert 'class="entry"' in publish.car_chart_svg(path, entry=0)
    assert 'class="entry"' not in publish.car_chart_svg(path, entry=None)


def test_tail_outcome_is_a_percentile_not_the_extreme():
    n = 100
    cars = pl.DataFrame(
        {
            "isin": [f"PL{i}" for i in range(n)],
            "event_date": [date(2026, 1, 5)] * n,
            "car_20": [i / 100 - 0.5 for i in range(n - 1)] + [7.97],  # one +797 % event
        }
    )
    low = publish.tail_outcome(cars, 20, short=False)
    high = publish.tail_outcome(cars, 20, short=True)
    assert low is not None and -0.5 < low < -0.4
    assert high is not None and 0.4 < high < 0.6  # the outlier does not set the figure
    # several reports on one stock and day count once
    dup = pl.concat([cars, cars.head(1).with_columns(pl.lit(-0.99).alias("car_20"))])
    assert publish.tail_outcome(dup, 20, short=False) == low
    assert publish.tail_outcome(cars.head(10), 20, short=False) is None


def test_today_is_one_list_newest_first_with_every_reports_type():
    import re
    from datetime import UTC, date, datetime

    from undercurrent import publish

    def item(rid, t, signal_type, label_key, verdict=None):
        return {
            "report_id": rid,
            "slug": rid.replace(":", "-"),
            "pub_time": t,
            "pub_day": "",
            "ticker": f"T{rid[-1]}",
            "issuer_name": "Spółka Testowa S.A.",
            "title": f"Raport {rid}",
            "subtype": None,
            "insider_side": None,
            "signal_type": signal_type,
            "label_key": label_key,
            "filter": {"inside_info": "inside", "insider_tx": "insider"}.get(signal_type, "other"),
            "is_event": signal_type != "other",
            "stat": {"verdict": verdict} if verdict else None,
            "source_url": "https://example.invalid/r",
        }

    # the publisher sorts the feed newest first; the page must keep that order
    feed = [
        item("gpw:3", "18:26", "inside_info", "inside_info:financing", "eaten_by_costs"),
        item("gpw:2", "12:00", "other", "other"),
        item("gpw:1", "08:01", "insider_tx", "insider_tx:buy", "noise"),
    ]
    ctx = publish.SiteContext(
        day=date(2026, 11, 12),
        generated_at=datetime(2026, 11, 12, 20, tzinfo=UTC),
        run={},
        counts={"reports": 3, "insider": 1, "inside": 1, "holder": 0, "other": 1},
        worth=[],
        feed=feed,
        stats={},
        summary={},
        events=[],
        runs=[],
        coverage={},
        health="ok",
        site_url="",
    )
    for lang in ("pl", "en"):
        html = (
            publish._env(lang)
            .get_template("today.html")
            .render(ctx=ctx, root="", assets="", other_lang_url="", other_lang="en", page="today")
        )
        rows = re.findall(r'<li data-type="(\w+)"[^>]*>(.*?)</li>', html, re.S)
        assert [t for t, _ in rows] == ["inside", "other", "insider"]  # newest first, as given
        for (_, body), it in zip(rows, feed, strict=True):
            assert 'class="chip chip-' in body  # every report says its type
            assert publish.label_for(it["label_key"], lang) in body
        assert "verdict v-eaten_by_costs" in rows[0][1] and "verdict v-" not in rows[1][1]
        assert 'class="tier' not in html and "group-events" not in html  # no grouping
