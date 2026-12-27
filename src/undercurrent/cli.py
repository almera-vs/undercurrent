"""Command-line entry point: ``undercurrent run | backfill | probe``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    import polars as pl

    from undercurrent import news_coverage
    from undercurrent.news_common import NameIndex

WARSAW = ZoneInfo("Europe/Warsaw")
log = logging.getLogger("undercurrent")


def _parse_date(value: str) -> date:
    """Accept ``YYYY-MM-DD`` or the literal ``today`` (Warsaw local date)."""
    if value == "today":
        return datetime.now(WARSAW).date()
    return date.fromisoformat(value)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="undercurrent", description=__doc__)
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="root of the Parquet lake (checked out from the `data` branch)",
    )
    p.add_argument(
        "--work-dir",
        type=Path,
        default=Path(".work"),
        help="scratch dir for rebuilt silver/gold outputs (never committed)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the nightly pipeline for one trading day")
    run.add_argument("--date", type=_parse_date, default=_parse_date("today"))
    run.add_argument("--no-publish", action="store_true", help="skip site + Telegram")
    run.add_argument("--no-send", action="store_true", help="render site + archive, defer Telegram")
    run.add_argument(
        "--no-wait-nc", action="store_true", help="don't poll for the NewConnect price file"
    )

    sd = sub.add_parser("send-digest", help="send the cached Telegram digest for one trading day")
    sd.add_argument("--date", type=_parse_date, default=_parse_date("today"))

    bf = sub.add_parser("backfill", help="ingest + parse a historical date range")
    bf.add_argument("--start", type=_parse_date, required=True)
    bf.add_argument("--end", type=_parse_date, required=True)

    gp = sub.add_parser(
        "lake-gaps", help="GPW sessions the price lake lacks, as backfill ranges (JSON)"
    )
    gp.add_argument("--start", type=_parse_date, required=True)
    gp.add_argument("--end", type=_parse_date, required=True)

    fm = sub.add_parser("forms", help="collect insider notification forms from portal copies")
    fm.add_argument("--start", type=_parse_date, default=None)
    fm.add_argument("--end", type=_parse_date, default=None)
    fm.add_argument(
        "--catch-up-minutes",
        type=float,
        default=0.0,
        help="also scan older months, newest first, for this many minutes",
    )

    sub.add_parser("nightly-date", help="print the trading day a run started now belongs to")

    ck = sub.add_parser("check-lake", help="fail if the Parquet lake exceeds a size budget")
    ck.add_argument("--max-mb", type=float, default=900.0)

    tr = sub.add_parser("transform", help="rebuild silver/gold from bronze (parse + dbt)")
    tr.add_argument("--as-of", default=None, help="point-in-time cut-off (ISO timestamp)")
    tr.add_argument("--no-dbt", action="store_true")

    pb = sub.add_parser("publish", help="render the site and send the Telegram digest")
    pb.add_argument("--date", type=_parse_date, default=_parse_date("today"))
    pb.add_argument("--out", type=Path, default=Path("_site"))
    pb.add_argument("--no-send", action="store_true", help="render only, no Telegram")

    al = sub.add_parser("alert", help="send a Telegram alert (job failure / stale data)")
    al.add_argument("message", nargs="?", default=None)
    al.add_argument("--if-stale", action="store_true", help="only alert if data is stale")
    al.add_argument(
        "--run-date", type=date.fromisoformat, help="add why that day's nightly run failed"
    )
    al.add_argument("--failed-step", help="the workflow step that failed")

    cp = sub.add_parser("compact", help="merge daily bronze partitions of past months")
    cp.add_argument(
        "--keep-months",
        type=int,
        default=2,
        help="leave the current and previous N-1 months as daily partitions",
    )

    pk = sub.add_parser("pick", help="compute the stock of the week (needs a built work dir)")
    pk.add_argument("--date", type=_parse_date, default=_parse_date("today"))

    st = sub.add_parser(
        "market-state",
        help="compute σ, betas, regime, liquidity and costs (needs a built work dir)",
    )
    st.add_argument("--date", type=_parse_date, default=_parse_date("today"))

    rx = sub.add_parser(
        "reactions",
        help="measure how much each kind of report moves the price (needs the market state)",
    )
    rx.add_argument("--date", type=_parse_date, default=_parse_date("today"))

    ntl = sub.add_parser(
        "news-timeline",
        help="the big movers' news timeline for a session (nightly step)",
    )
    ntl.add_argument("--date", type=_parse_date, default=None, help="default: last state day")
    ntl.add_argument("--no-fetch", action="store_true", help="only show what the lake holds")

    nc = sub.add_parser(
        "news-coverage",
        help="measure how often a big move's cause can be found (the news feature's gate)",
    )
    nc.add_argument(
        "action",
        choices=("collect", "report", "score", "sheet"),
        help="collect: fetch news for the moves; report: coverage tables and the hand-check "
        "sample; score: precision from a labelled sample; sheet: a blind labelling sheet of "
        "moves and their news, for scoring a judge (news_sheet.py)",
    )
    nc.add_argument("--since", type=_parse_date, default=None, help="default: 12 months back")
    nc.add_argument("--until", type=_parse_date, default=None, help="default: last state day")
    nc.add_argument(
        "--news-dir", type=Path, default=None, help="scratch lake for news (default: work dir/news)"
    )
    nc.add_argument(
        "--indicators", type=Path, default=None, help="a GPW indicators file for the sectors"
    )
    nc.add_argument("--google-min-z", type=float, default=3.0)
    nc.add_argument(
        "--interval",
        type=float,
        default=0.0,
        help="seconds between requests to BiznesRadar and Bankier (default: no pause)",
    )
    nc.add_argument(
        "--google-interval",
        type=float,
        default=3.0,
        help="seconds between Google News queries (it bans quickly)",
    )
    nc.add_argument("--limit", type=int, default=None, help="collect: at most this many companies")
    nc.add_argument(
        "--gate-only",
        action="store_true",
        help="collect: only companies with a gate move (liquid, |z| >= 3)",
    )
    nc.add_argument("--per-class", type=int, default=40, help="report: sample size per cause kind")
    nc.add_argument("--seed", type=int, default=7)
    nc.add_argument("--sample", type=Path, default=None, help="score: the labelled sample CSV")
    nc.add_argument(
        "--sheet-band",
        type=float,
        nargs=2,
        default=(2.0, 2.5),
        metavar=("MIN_Z", "MAX_Z"),
        help="sheet: liquid moves with MIN_Z <= |z| < MAX_Z (default 2 2.5: never labelled)",
    )
    nc.add_argument("--per-sign", type=int, default=75, help="sheet: rises and falls sampled")
    nc.add_argument("--check", action="store_true", help="sheet: count what is labelled")

    cal = sub.add_parser(
        "calendar",
        help="extract dividends, meetings, report dates and holders (needs a built work dir)",
    )
    cal.add_argument("--date", type=_parse_date, default=_parse_date("today"))

    es = sub.add_parser(
        "esef", help="read ESEF annual reports (filings.xbrl.org) into bronze fundamentals"
    )
    es.add_argument("--max", type=int, default=25, help="at most this many new filings")

    bp = sub.add_parser(
        "bad-prints",
        help="list what the price gates caught and draft override rows (needs a built work dir)",
    )
    bp.add_argument(
        "--append",
        action="store_true",
        help="append the drafted rows of clear bad prints to seeds/corporate_action_overrides.csv",
    )
    bp.add_argument("--all", action="store_true", help="include cases already settled")

    xl = sub.add_parser("xtb-links", help="verify links to company pages on xtb.com")
    xl.add_argument("--days", type=int, default=45, help="stocks with events in this many days")
    xl.add_argument("--max", type=int, default=400, help="at most this many stocks per run")

    gr = sub.add_parser(
        "gpw-reports",
        help="read periodic reports' selected financial data from the exchange's own pages",
    )
    gr.add_argument("--max", type=int, default=400, help="at most this many report pages per run")
    gr.add_argument(
        "--companies", type=int, default=40, help="at most this many company cards paged per run"
    )

    grc = sub.add_parser(
        "gpw-reconcile",
        help="compare the exchange's figures with ESEF filings of the same year and scope",
    )
    grc.add_argument(
        "--min-within-5pct",
        type=float,
        default=0.0,
        help="fail if any concept with >= 5 pairs agrees within 5%% less often than this",
    )

    eb = sub.add_parser(
        "esef-bankier", help="read annual reports in ESEF from Bankier's copies (fiscal 2024 on)"
    )
    eb.add_argument("--max", type=int, default=60, help="at most this many companies per run")

    lg = sub.add_parser("logos", help="find each listed stock's icon (XTB, else its website)")
    lg.add_argument("--max", type=int, default=120, help="at most this many stocks per run")

    pr = sub.add_parser("probe", help="check reachability of every official source")
    pr.add_argument("--date", type=_parse_date, default=date(2026, 11, 6))
    pr.add_argument("--geru-id", type=int, default=500131)
    pr.add_argument(
        "--attachment",
        default=None,
        help="relative attachment path from a report page, to test PDF access",
    )
    pr.add_argument("--json", type=Path, default=None, help="also write results as JSON")
    return p


def cmd_run(args: argparse.Namespace) -> int:
    """Nightly pipeline: ingest, transform, study, publish."""
    from undercurrent import pipeline

    return pipeline.run_day(
        args.date,
        data_dir=args.data_dir,
        work_dir=args.work_dir,
        publish=not args.no_publish,
        send_digest=not args.no_send,
        wait_for_nc=not args.no_wait_nc,
    )


def cmd_send_digest(args: argparse.Namespace) -> int:
    """Send the cached Telegram digest after data commits succeed."""
    from undercurrent import publish

    publish.send_cached_digest(args.work_dir, args.data_dir, args.date)
    return 0


def cmd_nightly_date(args: argparse.Namespace) -> int:
    """Print the trading day for a nightly run that starts now (late schedules included)."""
    from undercurrent import pipeline

    print(pipeline.nightly_date(datetime.now(WARSAW)).isoformat())
    return 0


def cmd_backfill(args: argparse.Namespace) -> int:
    """Historical backfill over ``[start, end]``."""
    from undercurrent import pipeline

    if args.end < args.start:
        log.error("--end %s is before --start %s", args.end, args.start)
        return 2
    return pipeline.backfill(args.start, args.end, data_dir=args.data_dir)


def cmd_lake_gaps(args: argparse.Namespace) -> int:
    """Print the missing sessions as ``[{"start": ..., "end": ...}]`` (the backfill matrix)."""
    import json

    from undercurrent import pipeline

    missing = pipeline.price_gaps(args.data_dir, args.start, min(args.end, date.today()))
    ranges = pipeline.gap_ranges(missing)
    log.info("%d missing session(s) in %d range(s)", len(missing), len(ranges))
    print(json.dumps([{"start": a.isoformat(), "end": b.isoformat()} for a, b in ranges]))
    return 0


def cmd_forms(args: argparse.Namespace) -> int:
    """Collect forms for ``[start, end]`` and/or catch up on older months."""
    from undercurrent import forms
    from undercurrent.fetch import PoliteClient

    with PoliteClient() as client:
        if args.start and args.end:
            days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]
            st = forms.collect_forms(client, args.data_dir, days)
            log.info("insider forms %s..%s: %s", args.start, args.end, st.as_dict())
        if args.catch_up_minutes > 0:
            forms.catch_up(client, args.data_dir, budget_s=args.catch_up_minutes * 60)
    return 0


def cmd_transform(args: argparse.Namespace) -> int:
    """Rebuild silver and gold."""
    from undercurrent import transform

    transform.build(args.data_dir, args.work_dir, as_of=args.as_of, dbt=not args.no_dbt)
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    """Render site + digest."""
    from undercurrent import publish

    publish.publish(args.work_dir, args.data_dir, args.date, out=args.out, send=not args.no_send)
    return 0


def cmd_alert(args: argparse.Namespace) -> int:
    """Send an alert, or check staleness first with ``--if-stale``."""
    from undercurrent import publish

    msg = args.message
    if args.if_stale:
        reason = publish.is_stale(args.data_dir)
        if reason is None:
            return 0
        msg = f"Data is stale: {reason}."
    msg = msg or "The nightly job failed. See the Actions log."
    if args.run_date is not None:
        msg = f"{msg}\n{failure_details(args.data_dir, args.run_date, args.failed_step)}"
    ok = publish.send_alert(msg)
    return 0 if ok else 1


def failure_details(data_dir: Path, day: date, failed_step: str | None) -> str:
    """Why the nightly run for ``day`` failed, and what happens next, for its alert."""
    import polars as pl

    from undercurrent import failures, lake

    runs = lake.read_state(data_dir, "runs")
    last = None
    if runs is not None and runs.height:
        mine = runs.filter(pl.col("run_date") == day).sort("started_at")
        last = mine.row(-1, named=True) if mine.height else None
    lines: list[str] = []
    if last is not None and last["status"] == "failed":
        reason = last.get("failure") or last.get("notes") or "not recorded"
        lines.append(f"Reason: {reason}")
        if now := failures.reachable_now(reason):
            lines.append(now)
    elif last is not None:
        step = f' "{failed_step}"' if failed_step else ""
        lines.append(
            f"Reason: the data run itself finished ({last['status']}); a later step{step} "
            "failed. See the log."
        )
    else:
        step = f' at "{failed_step}"' if failed_step else ""
        lines.append(f"Reason: the job stopped{step} before the run recorded anything.")
    lines.append(
        "The next attempt, within 30 minutes, retries the day; the watchdog alerts at 20:15 "
        "Warsaw time if it is still missing."
    )
    return "\n".join(lines)


def cmd_compact(args: argparse.Namespace) -> int:
    """Compact every bronze table's months older than ``--keep-months``."""
    from undercurrent import lake

    today = datetime.now(WARSAW).date().replace(day=1)
    cutoff = today
    for _ in range(args.keep_months - 1):
        cutoff = (cutoff - timedelta(days=1)).replace(day=1)
    bronze = args.data_dir / "bronze"
    if not bronze.exists():
        return 0
    for table in sorted(p.name for p in bronze.iterdir() if p.is_dir()):
        months = sorted({d.name[5:12] for d in (bronze / table).glob("date=*")})
        for m in months:
            month = date.fromisoformat(f"{m}-01")
            if month < cutoff:
                lake.compact_month(args.data_dir, "bronze", table, month)
    return 0


def cmd_check_lake(args: argparse.Namespace) -> int:
    """Size check for the ``data`` branch (keep it well under 1 GB)."""
    from undercurrent.lake import lake_size_bytes

    mb = lake_size_bytes(args.data_dir) / 1e6
    print(f"lake size: {mb:.1f} MB (budget {args.max_mb:.0f} MB)")
    return 0 if mb <= args.max_mb else 1


def cmd_pick(args: argparse.Namespace) -> int:
    """Stock of the week from the work dir's gold tables; appends the live record."""
    from undercurrent import pick, transform

    pick.run_pick(transform.duckdb_path(args.work_dir), args.work_dir, args.data_dir, args.date)
    return 0


def cmd_market_state(args: argparse.Namespace) -> int:
    """Market state (L2) from the work dir's gold tables."""
    from undercurrent import market_state, transform

    market_state.run_market_state(transform.duckdb_path(args.work_dir), args.work_dir, args.date)
    return 0


def cmd_reactions(args: argparse.Namespace) -> int:
    """Reaction of the price to each kind of report, from the market state."""
    from undercurrent import reactions, transform

    reactions.run_reactions(transform.duckdb_path(args.work_dir), args.work_dir, args.date)
    return 0


def _last_state_day(work_dir: Path) -> date:
    import polars as pl

    d = (
        pl.scan_parquet(work_dir / "gold" / "market_state.parquet")
        .select(pl.col("trade_date").max())
        .collect()
        .item()
    )
    assert isinstance(d, date)
    return d


def cmd_news_timeline(args: argparse.Namespace) -> int:
    """Collect and show the session's big movers with what was published about them."""
    import polars as pl

    from undercurrent import news_timeline, transform

    day = args.date or _last_state_day(args.work_dir)
    if not args.no_fetch:
        for note in news_timeline.run(args.data_dir, args.work_dir, day):
            print(f"note: {note}")
    state = pl.read_parquet(args.work_dir / "gold" / "market_state.parquet")
    built = news_timeline.build(args.data_dir, transform.duckdb_path(args.work_dir), state, day)
    for m in built:
        move = f"{m['move']:+.1%} " if m["move"] is not None else ""
        print(f"\n{m['ticker']}  {move}({m['z']:+.1f} sigma)  {m['name']}")
        if not m["timeline"]:
            print("    nothing published since the previous close")
        for e in m["timeline"]:
            when = f"{e['date']} {e['time'] or '--:--'}"
            flag = " [after close]" if e["after_close"] else (" [routine]" if e["routine"] else "")
            print(f"    {when}  {e['source'][:14]:14}  {e['title'][:90]}{flag}")
    return 0


def cmd_news_coverage(args: argparse.Namespace) -> int:
    """The news feature's deploy gate: collect news, report coverage, score precision."""
    import polars as pl

    from undercurrent import news, transform
    from undercurrent import news_coverage as nc
    from undercurrent.fetch import PoliteClient
    from undercurrent.news_common import NameIndex

    root = args.news_dir or (args.work_dir / "news")
    out = root / "coverage"
    if args.action == "score":
        sample = args.sample or out / "sample.csv"
        prec = nc.score(pl.read_csv(sample, infer_schema_length=0))
        for kind, (k, n, w) in sorted(prec.by_kind.items()):
            print(f"{kind:12} {k}/{n} correct, {w:.0%} of the causes found")
        verdict = (
            "passes"
            if prec.low >= nc.GATE_PRECISION
            else ("fails" if prec.high < nc.GATE_PRECISION else "is not settled by this sample")
        )
        print(
            f"precision {prec.value:.1%} (95% {prec.low:.1%}-{prec.high:.1%}); "
            f"target {nc.GATE_PRECISION:.0%}: {verdict}"
        )
        return 0

    if args.action == "sheet" and args.check:
        return _sheet_check(root / "judge" / "sheet.csv")

    since, until = nc.default_window(args.work_dir)
    since, until = args.since or since, args.until or until
    store = nc.Store(root)
    db = transform.duckdb_path(args.work_dir)

    def inputs() -> nc.Inputs:
        return nc.load_inputs(
            args.work_dir,
            args.data_dir,
            db,
            store,
            since=since,
            until=until,
            indicators_file=args.indicators,
        )

    inp = inputs()
    names = NameIndex({i: c.company() for i, c in inp.companies.items()})
    if args.action == "collect":
        p = nc.plan(inp.companies, inp.moves)
        if args.gate_only:
            gate = set(nc.gate_rows(inp.moves)["isin"].to_list())
            p.order = [i for i in p.order if i in gate]
        if args.limit is not None:
            p.order = p.order[: args.limit]
        keep = set(p.order)
        p.companies = {i: c for i, c in p.companies.items() if i in keep}
        with nc.collect_lock(root):
            nc.collect(
                store,
                p,
                attribute_now=lambda: nc.attribute(inputs(), store, names),
                google_min_z=args.google_min_z,
                # short timeout and one retry: a host that stops answering is noticed in under a
                # minute (news_coverage.MAX_UNREACHABLE_IN_A_ROW), not after minutes of retries
                make_client=lambda source: PoliteClient(
                    min_interval_s=args.google_interval if source == news.GOOGLE else args.interval,
                    max_jitter_s=0.5 if source == news.GOOGLE else 0.0,
                    timeout_s=20.0,
                    retry_pauses_s=(5.0,),
                ),
            )
            print(f"bronze news rows written: {store.publish_bronze()}")
        return 0

    attr = nc.attribute(inp, store, names, google_min_z=args.google_min_z)
    if args.action == "sheet":
        return _sheet_build(args, attr, inp, store, names, db, root / "judge")
    out.mkdir(parents=True, exist_ok=True)
    attr.write_csv(out / "moves.csv")
    attr.filter(pl.col("cause") == "none").write_csv(out / "no_cause.csv")
    sample = nc.sample_for_check(attr, args.per_class, args.seed)
    sample_path = nc.write_sheet(sample, out / "sample.csv", "correct")
    md = nc.report_markdown(
        attr, since, until, args.google_min_z, nc.fetch_summary(store), store.sources()
    )
    (out / "coverage.md").write_text(md, encoding="utf-8")
    print(md)
    print()
    print(f"written to {out}: coverage.md, moves.csv, no_cause.csv, {sample_path.name}")
    return 0


def _sheet_build(
    args: argparse.Namespace,
    attr: pl.DataFrame,
    inp: news_coverage.Inputs,
    store: news_coverage.Store,
    names: NameIndex,
    db: Path,
    out: Path,
) -> int:
    """Draw the blind labelling sheet (``news_sheet``) and write it with its instructions."""
    from undercurrent import news_coverage as nc
    from undercurrent import news_sheet, news_timeline
    from undercurrent.news_common import close_at, previous_session

    lo, hi = args.sheet_band
    moves = news_sheet.candidates(attr, tier="liquid", min_z=lo, max_z=hi)
    if moves.height == 0:
        print("no moves in the band")
        return 1
    first: date = moves["trade_date"].min()  # type: ignore[assignment]
    since = close_at(previous_session(first))
    reports = news_timeline.filings(db, sorted(set(moves["isin"].to_list())), since)
    sheet, pop = news_sheet.build(
        moves, store, inp.companies, reports, names, per_sign=args.per_sign, seed=args.seed
    )
    path = nc.write_sheet(sheet, out / "sheet.csv", news_sheet.LABEL, bom=True)
    band = f"liquid stocks, {lo:g} <= |z| < {hi:g}"
    (out / f"{path.stem}.md").write_text(
        news_sheet.instructions(pop, band, path.name), encoding="utf-8"
    )
    print(
        f"{pop.moves} moves in the band, {pop.with_items} with news before the close; "
        f"sampled {pop.sampled_up} up and {pop.sampled_down} down"
    )
    print(f"written: {path} and {path.stem}.md")
    return 0


def _sheet_check(path: Path) -> int:
    """Print how much of the labelling sheet is done."""
    import polars as pl

    from undercurrent import news_sheet

    if not path.exists():
        print(f"no sheet at {path}")
        return 1
    p = news_sheet.check(pl.read_csv(path, infer_schema_length=0))
    print(f"{p.labelled} of {p.moves} moves labelled ({p.nothing} as nothing)")
    for m in p.errors:
        print(f"  more than one row marked: {m}")
    return 1 if p.errors else 0


def cmd_calendar(args: argparse.Namespace) -> int:
    """Corporate calendar and holder register from the work dir's DuckDB."""
    from undercurrent import corp_calendar, ownership, transform

    db = transform.duckdb_path(args.work_dir)
    corp_calendar.run_calendar(db, args.work_dir, args.date)
    ownership.run_ownership(db, args.work_dir, args.date)
    return 0


def cmd_bad_prints(args: argparse.Namespace) -> int:
    """List what the price gates caught, with drafted override rows. Exit 1 if any is open."""
    from undercurrent import bad_prints, transform

    cases, added = bad_prints.review(
        transform.duckdb_path(args.work_dir), include_settled=args.all, append=args.append
    )
    sys.stdout.write(bad_prints.report(cases))
    for row in added:
        log.info("appended override %s %s (%s)", row.isin, row.ex_date, row.action)
    if added:
        log.info("%d row(s) appended to %s; rebuild to check", len(added), bad_prints.SEED)
    still_open = [c for c in cases if not c.settled_as and not (args.append and c.clear)]
    return 1 if still_open else 0


def cmd_esef(args: argparse.Namespace) -> int:
    """Read new ESEF filings into ``bronze/fundamentals_esef`` (polite, resumable)."""
    from undercurrent import esef
    from undercurrent.fetch import PoliteClient

    with PoliteClient() as client:
        esef.ingest(client, args.data_dir, max_filings=args.max)
    return 0


def cmd_xtb_links(args: argparse.Namespace) -> int:
    """Verify XTB links for the stocks of recent events (needs a built work dir)."""
    from datetime import UTC, datetime, timedelta

    from undercurrent import transform, xtb
    from undercurrent.fetch import PoliteClient

    now = datetime.now(UTC)
    companies = xtb.recent_companies(
        transform.duckdb_path(args.work_dir), now - timedelta(days=args.days)
    )
    with PoliteClient() as client:
        xtb.refresh(client, args.data_dir, companies, now=now, max_checks=args.max)
    return 0


def cmd_gpw_reports(args: argparse.Namespace) -> int:
    """Read new periodic reports from gpw.pl's report pages (``gpw_importer.py``)."""
    from undercurrent import esef_bankier, gpw_importer
    from undercurrent.fetch import PoliteClient

    listed = [c.isin for c in esef_bankier.listed_gpw(args.data_dir)]
    with PoliteClient() as client:
        out = gpw_importer.ingest(
            client,
            args.data_dir,
            listed=listed,
            max_reports=args.max,
            max_companies=args.companies,
        )
    print(f"gpw periodic reports: {len(listed)} listed, {out}")
    alarms = gpw_importer.health(out)
    for a in alarms:
        print(f"ALARM: {a}")
    return 1 if alarms else 0


def cmd_gpw_reconcile(args: argparse.Namespace) -> int:
    """Compare the exchange's figures with ESEF filings of the same year and scope."""
    from undercurrent import gpw_importer

    summary, worst = gpw_importer.reconcile(args.data_dir)
    if not summary.height:
        print("nothing to compare: no fiscal year has both a native report and an ESEF filing")
        return 0
    import polars as pl

    with pl.Config(tbl_rows=60, tbl_cols=12, fmt_str_lengths=40, tbl_width_chars=160):
        print(summary)
        print("largest differences:")
        print(worst)
    if args.min_within_5pct > 0:
        bad = summary.filter(
            (pl.col("pairs") >= 5) & (pl.col("within_5pct") < args.min_within_5pct)
        )
        if bad.height:
            for r in bad.iter_rows(named=True):
                print(
                    f"ALARM: {r['concept']} within_5pct={r['within_5pct']:.1%} "
                    f"(< {args.min_within_5pct:.0%}, pairs={r['pairs']})"
                )
            return 1
    return 0


def cmd_esef_bankier(args: argparse.Namespace) -> int:
    """Look up main-market companies' annual reports on Bankier (``esef_bankier.py``)."""
    from undercurrent import esef_bankier
    from undercurrent.fetch import PoliteClient

    companies = esef_bankier.listed_gpw(args.data_dir)
    with PoliteClient() as client:
        out = esef_bankier.ingest(client, args.data_dir, companies, max_companies=args.max)
    print(f"esef via bankier: {len(companies)} listed, {out}")
    if out.get("due", 0) > 0 and out["companies"] == 0:
        log.error("Bankier failed on every due company (%d due, 0 checked)", out["due"])
        return 1
    if out.get("download_errors", 0) > 0 and out["ok"] == 0:
        log.error(
            "every chosen Bankier package failed to download (%d errors)", out["download_errors"]
        )
        return 1
    return 0


def cmd_logos(args: argparse.Namespace) -> int:
    """Fetch icons for listed stocks that have none yet or are due again (``logos.py``)."""
    from undercurrent import logos
    from undercurrent.fetch import PoliteClient

    stocks = logos.listed(args.data_dir)
    with PoliteClient() as client, logos.site_client() as sites:
        checked, found = logos.refresh(
            client, args.data_dir, stocks, max_checks=args.max, sites=sites
        )
    print(f"logos: {len(stocks)} listed, {checked} checked, {found} with an icon")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    """Probe sources and print a Markdown table (and to the Actions step summary)."""
    from undercurrent.probe import failed_required, run_probe, to_json, to_markdown

    results = run_probe(args.date, args.geru_id, args.attachment)
    md = to_markdown(results)
    print(md)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("## Source probe\n\n" + md + "\n")
    if args.json:
        args.json.write_text(to_json(results), encoding="utf-8")
    broken = failed_required(results)
    if broken:
        log.error("required probe sources failed or blocked: %s", ", ".join(broken))
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and dispatch to a sub-command."""
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    handlers = {
        "run": cmd_run,
        "send-digest": cmd_send_digest,
        "nightly-date": cmd_nightly_date,
        "backfill": cmd_backfill,
        "probe": cmd_probe,
        "check-lake": cmd_check_lake,
        "transform": cmd_transform,
        "publish": cmd_publish,
        "alert": cmd_alert,
        "compact": cmd_compact,
        "forms": cmd_forms,
        "xtb-links": cmd_xtb_links,
        "logos": cmd_logos,
        "gpw-reports": cmd_gpw_reports,
        "gpw-reconcile": cmd_gpw_reconcile,
        "esef-bankier": cmd_esef_bankier,
        "pick": cmd_pick,
        "market-state": cmd_market_state,
        "reactions": cmd_reactions,
        "news-coverage": cmd_news_coverage,
        "news-timeline": cmd_news_timeline,
        "calendar": cmd_calendar,
        "esef": cmd_esef,
        "bad-prints": cmd_bad_prints,
        "lake-gaps": cmd_lake_gaps,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
