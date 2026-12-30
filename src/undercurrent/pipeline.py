"""Pipeline orchestration: ingest → parse → dbt → study → publish.

Plain function calls, no orchestrator. The commit of
new Parquet partitions to the ``data`` branch is a workflow step, not Python.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time as time_mod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import polars as pl

from undercurrent import failures, gpw_calendar, ingest, lake
from undercurrent.fetch import PoliteClient

log = logging.getLogger(__name__)
WARSAW = ZoneInfo("Europe/Warsaw")

# Calendar days of reports re-listed every night (covers weekends and late Friday reports).
REPORT_LOOKBACK_DAYS = 4
# Weekdays of prices checked for gaps every night.
PRICE_LOOKBACK_SESSIONS = 10
# Stop waiting for the NewConnect file at this Warsaw local time (SLO is 20:30).
NC_WAIT_UNTIL_LOCAL = time(20, 5)
# Run note on an exchange holiday, followed by its name (gpw_calendar). Not a problem.
CLOSED_NOTE = "GPW closed: "
INDICATORS_NOTE = "GPW indicators not landed"
CONVENIENCE_NOTES = ("xtb links not refreshed", "insider forms catch-up failed")
NC_POLL_EVERY_S = 300
# Never wait longer than this for the NewConnect file, whatever the clock says: a run started
# hours early or late must not sit until the job times out.
NC_MAX_WAIT_S = 100 * 60
# Time the nightly run may spend, after publishing, on insider forms of older months.
FORMS_CATCH_UP_S = 20 * 60
# Calendar days of insider reports checked for forms every night (how far the listing
# portals reach). Reports that already have forms cost no requests.
FORMS_WINDOW_DAYS = 21
# The site keeps 30 sessions of digests; their stocks get verified XTB links.
XTB_LOOKBACK_DAYS = 45
# Backfill yields to the nightly job inside this UTC window on weekdays.
NIGHTLY_WINDOW_UTC = (time(17, 30), time(19, 30))
# Days in a row a backfill may fail on the network before it stops: the source is down, and
# retrying every remaining day would only run the job into its time limit (2020-02 did).
MAX_UNREACHABLE_DAYS = 3

RUNS_SCHEMA: dict[str, Any] = {
    "run_date": pl.Date,
    "started_at": pl.Datetime("us", "UTC"),
    "finished_at": pl.Datetime("us", "UTC"),
    "status": pl.String,
    "reports_listed": pl.Int64,
    "reports_new": pl.Int64,
    "reports_failed": pl.Int64,
    "prices_gpw_rows": pl.Int64,
    "prices_nc_rows": pl.Int64,
    "nc_pending": pl.Boolean,
    "notes": pl.String,
    "failure": pl.String,  # why a failed run stopped, in words (failures.explain)
}


@dataclass
class RunResult:
    """What one nightly run did; becomes a row of ``state/runs``."""

    run_date: date
    started_at: datetime
    finished_at: datetime | None = None
    status: str = "running"
    reports_listed: int = 0
    reports_new: int = 0
    reports_failed: int = 0
    prices_gpw_rows: int = 0
    prices_nc_rows: int = 0
    nc_pending: bool = False
    notes: list[str] = field(default_factory=list)
    failure: str | None = None

    @property
    def problems(self) -> list[str]:
        """Notes that make the run degraded.

        An exchange holiday is not one, nor a missed GPW indicators table: the valuation then
        reads the previous session's, and the digest does not depend on it.
        """
        return [
            n
            for n in self.notes
            if not n.startswith((CLOSED_NOTE, INDICATORS_NOTE, *CONVENIENCE_NOTES))
        ]

    def row(self) -> dict[str, Any]:
        """Row for the runs table."""
        return {
            "run_date": self.run_date,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "reports_listed": self.reports_listed,
            "reports_new": self.reports_new,
            "reports_failed": self.reports_failed,
            "prices_gpw_rows": self.prices_gpw_rows,
            "prices_nc_rows": self.prices_nc_rows,
            "nc_pending": self.nc_pending,
            "notes": "; ".join(self.notes) or None,
            "failure": self.failure,
        }


def _record_run(root: Path, result: RunResult) -> None:
    """Upsert this run's row (keyed by run_date + started_at) into ``state/runs``."""
    new = pl.DataFrame([result.row()], schema=RUNS_SCHEMA)
    old = lake.read_state(root, "runs")
    if old is not None:
        old = old.filter(
            ~((pl.col("run_date") == result.run_date) & (pl.col("started_at") == result.started_at))
        )
    df = new if old is None else pl.concat([old, new], how="diagonal_relaxed")
    lake.write_state(root, "runs", df.sort("started_at"))


def _ingest_report_days(
    client: PoliteClient,
    root: Path,
    days: list[date],
    res: RunResult,
    *,
    target_day: date | None = None,
) -> None:
    day_listed: int | None = None
    for d in days:
        st = ingest.ingest_reports(client, root, d)
        res.reports_listed += st.listed
        res.reports_new += st.written
        res.reports_failed += st.failed + st.blocked
        if target_day is not None and d == target_day:
            day_listed = st.listed
        log.info("reports %s: %s", d, json.dumps(st.as_dict(), ensure_ascii=False))
    if res.reports_failed > 0:
        res.notes.append(f"{res.reports_failed} report page(s) failed")
    if target_day is not None and day_listed == 0 and gpw_calendar.is_session(target_day):
        res.notes.append(f"no reports listed for {target_day}")


def _collect_forms(
    client: PoliteClient, root: Path, days: list[date], res: RunResult | None = None
) -> None:
    """Notification forms for recent insider reports. Never fails the run."""
    from undercurrent import forms

    try:
        st = forms.collect_forms(client, root, days)
        log.info("insider forms: %s", json.dumps(st.as_dict(), ensure_ascii=False))
    except Exception as exc:
        log.exception("insider forms collection failed; continuing without")
        if res is not None:
            res.notes.append(f"insider forms not collected ({type(exc).__name__})")


def _catch_up_forms(
    client: PoliteClient, root: Path, budget_s: float, res: RunResult | None = None
) -> None:
    from undercurrent import forms

    try:
        done = forms.catch_up(client, root, budget_s=budget_s, skip_recent_days=FORMS_WINDOW_DAYS)
        log.info("insider forms catch-up: %d months", len(done))
    except Exception as exc:
        log.exception("insider forms catch-up failed; continuing without")
        if res is not None:
            res.notes.append(f"insider forms catch-up failed ({type(exc).__name__})")


def _recent_sessions(day: date, n: int) -> list[date]:
    """The ``n`` GPW session days up to and including ``day``, oldest first."""
    weekdays = ingest.recent_weekdays(day, n + 15)
    return [d for d in weekdays if gpw_calendar.is_session(d)][-n:]


def _fill_price_gaps(client: PoliteClient, root: Path, day: date, res: RunResult) -> None:
    for d in _recent_sessions(day, PRICE_LOOKBACK_SESSIONS):
        try:
            res.prices_gpw_rows += sum(ingest.ingest_gpw_prices(client, root, d).values())
        except ingest.NoSessionError:
            if d == day:
                res.notes.append(f"no GPW session data for {d}")
        if d == day:
            continue
        with contextlib.suppress(ingest.NoSessionError):
            res.prices_nc_rows += ingest.ingest_nc_prices(client, root, d)


def _wait_for_nc(
    client: PoliteClient,
    root: Path,
    day: date,
    res: RunResult,
    *,
    wait_until: datetime | None,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> None:
    while True:
        try:
            res.prices_nc_rows += ingest.ingest_nc_prices(client, root, day)
            return
        except ingest.NoSessionError:
            if wait_until is None or clock() + timedelta(seconds=NC_POLL_EVERY_S) > wait_until:
                res.nc_pending = True
                # Not waiting is the normal nightly case (the digest goes out first and the
                # next run fills the day in), so it is flagged but not a degraded run.
                if wait_until is not None:
                    res.notes.append(f"NewConnect prices for {day} pending")
                return
            log.info("NewConnect file for %s not out yet; retrying in %ds", day, NC_POLL_EVERY_S)
            sleep(NC_POLL_EVERY_S)


def snapshot_gold(data_dir: Path, stats_path: Path, day: date) -> None:
    """Keep an immutable daily copy of signal_stats on the data branch (small: KBs/day)."""
    df = pl.read_parquet(stats_path)
    lake.append_partition(data_dir, "gold", "signal_stats", day, df)


def _had_prior_no_session(data_dir: Path, day: date, started_at: datetime) -> bool:
    """True when an earlier run for ``day`` already logged a missing GPW session."""
    runs = lake.read_state(data_dir, "runs")
    if runs is None or runs.height == 0:
        return False
    prev = runs.filter(
        (pl.col("run_date") == day)
        & (pl.col("started_at") != started_at)
        & pl.col("notes").fill_null("").str.contains("no GPW session")
    )
    return prev.height > 0


def run_day(
    day: date,
    *,
    data_dir: Path,
    work_dir: Path = Path(".work"),
    publish: bool = True,
    send_digest: bool = True,
    wait_for_nc: bool = True,
    run_transform: bool = True,
    site_dir: Path = Path("_site"),
    digest_dir: Path = Path("digests"),
    client: PoliteClient | None = None,
    sleep: Callable[[float], None] = time_mod.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    forms_catch_up_s: float = FORMS_CATCH_UP_S,
) -> int:
    """Run the nightly pipeline for ``day``. Returns a process exit code."""
    res = RunResult(run_date=day, started_at=clock())
    own_client = client is None
    client = client or PoliteClient()
    # Recorded as "running" straight away: if the job is killed (a timeout, a cancelled
    # workflow) the row stays that way and the pipeline page shows a run that did not finish.
    _record_run(data_dir, res)
    # An exchange holiday: reports are still collected (they go into the next session's
    # digest), but there are no prices to wait for and no digest to send.
    closed = gpw_calendar.closed_reason(day)
    if closed:
        res.notes.append(f"{CLOSED_NOTE}{closed}")
        log.info("%s: GPW closed (%s)", day, closed)
    try:
        days = [day - timedelta(days=i) for i in range(REPORT_LOOKBACK_DAYS - 1, -1, -1)]
        this_month = day.replace(day=1)
        prev_month = (this_month - timedelta(days=1)).replace(day=1)
        retry = [d for d in ingest.failed_days(data_dir, [prev_month, this_month]) if d not in days]
        _ingest_report_days(client, data_dir, retry + days, res, target_day=None if closed else day)
        forms_days = [day - timedelta(days=i) for i in range(FORMS_WINDOW_DAYS - 1, -1, -1)]
        _collect_forms(client, data_dir, sorted(set(retry + forms_days)), res)
        _fill_price_gaps(client, data_dir, day, res)
        # If GPW had no session archive after all (unlisted holiday or delayed archive), retract
        # the "no reports listed" note so it matches the no-session alert path.
        if any(n.startswith("no GPW session") for n in res.notes):
            res.notes = [n for n in res.notes if n != f"no reports listed for {day}"]
        wait_until = None
        if wait_for_nc:
            wait_until = datetime.combine(day, NC_WAIT_UNTIL_LOCAL, tzinfo=WARSAW).astimezone(UTC)
            wait_until = min(wait_until, res.started_at + timedelta(seconds=NC_MAX_WAIT_S))
        if not closed:
            _wait_for_nc(
                client, data_dir, day, res, wait_until=wait_until, sleep=sleep, clock=clock
            )
        if not closed:
            _ingest_indicators(client, data_dir, day, res)
        if run_transform:
            from undercurrent import study, transform

            transform.build(data_dir, work_dir, as_of=study.as_of_for(day).isoformat())
            _check_quarantined_day(transform.duckdb_path(work_dir), day, res)
            stats_path = study.run_study(transform.duckdb_path(work_dir), work_dir, day)
            snapshot_gold(data_dir, stats_path, day)
            _run_setups(work_dir, transform.duckdb_path(work_dir), day, data_dir, res)
            _run_market_state(work_dir, transform.duckdb_path(work_dir), day, res)
            if not closed:
                _run_news(work_dir, data_dir, day, res)
            _run_reactions(work_dir, transform.duckdb_path(work_dir), day, res)
            _run_calendar_and_owners(work_dir, transform.duckdb_path(work_dir), day, res)
            _run_pick(work_dir, data_dir, transform.duckdb_path(work_dir), day, res)
            _refresh_xtb_links(client, data_dir, transform.duckdb_path(work_dir), clock(), res)
        res.status = "ok" if not res.problems else "degraded"
        if publish and run_transform:
            from undercurrent import publish as pub

            # record the run first so the site and digest show it
            res.finished_at = clock()
            _record_run(data_dir, res)
            no_session = any(n.startswith("no GPW session") for n in res.notes)
            already_alerted = no_session and _had_prior_no_session(data_dir, day, res.started_at)
            pub.publish(
                work_dir,
                data_dir,
                day,
                out=site_dir,
                digest_dir=digest_dir,
                send=send_digest and not no_session and not closed,
                digest=not closed and not no_session,
            )
            if no_session and not already_alerted:
                alert_ok = pub.send_alert(
                    f"No GPW session data for {day} (holiday, or the archive is late). "
                    "Will retry on the next run."
                )
                if not alert_ok and pub.has_telegram_env():
                    raise RuntimeError(f"Telegram no-session alert delivery failed for {day}")
        elif not publish:
            log.info("publish disabled")
        if forms_catch_up_s > 0:
            _catch_up_forms(client, data_dir, forms_catch_up_s, res)
        return 0
    except Exception as exc:
        res.status = "failed"
        res.notes.append(f"{type(exc).__name__}: {exc}")
        res.failure = failures.explain(exc)
        log.exception("run %s failed", day)
        log.error("reason: %s", res.failure)
        from undercurrent import transform as _transform

        if run_transform and isinstance(exc, _transform.DbtError):
            _report_price_cases(work_dir)
        return 1
    finally:
        if res.finished_at is None or res.status == "failed":
            res.finished_at = clock()
        _record_run(data_dir, res)
        if own_client:
            client.close()
        log.info("run summary: %s", json.dumps(res.row(), default=str, ensure_ascii=False))


def _report_price_cases(work_dir: Path) -> None:
    """After a failed dbt build: what the price gates caught, with drafted override rows.

    Goes to the log and, on GitHub Actions, to the job summary, so the red run already says
    which rows would settle it (``undercurrent bad-prints --append`` writes the clear ones).
    Best effort: a build that failed before ``adjusted_prices`` exists has nothing to show.
    """
    import os

    from undercurrent import bad_prints, transform

    try:
        cases, _ = bad_prints.review(transform.duckdb_path(work_dir))
    except Exception:
        log.warning("price cases not listed", exc_info=True)
        return
    if not cases:
        return
    text = bad_prints.report(cases)
    log.error("price gates caught %d case(s):\n%s", len(cases), text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)


def _ingest_indicators(client: PoliteClient, data_dir: Path, day: date, res: RunResult) -> None:
    """GPW's market indicators for the session (``indicators.py``). A failure is a note.

    Only on a session whose share prices are in: the page is the exchange's latest table, so
    it is landed under the session it belongs to, the evening of that session.
    """
    from undercurrent import indicators

    if not lake.partition_exists(data_dir, "bronze", "prices_gpw", day):
        return
    try:
        indicators.ingest(client, data_dir, day)
    except Exception as exc:  # the digest must not wait on it
        log.warning("GPW indicators not landed: %s: %s", type(exc).__name__, exc)
        res.notes.append(f"{INDICATORS_NOTE} ({type(exc).__name__})")
        latest_df = indicators.latest(data_dir, day)
        last_ind = (
            latest_df["trade_date"].max() if latest_df is not None and latest_df.height else None
        )
        if isinstance(last_ind, date) and gpw_calendar.sessions_between(last_ind, day) >= 2:
            res.notes.append(f"GPW indicators stale since {last_ind}")


def _run_setups(
    work_dir: Path, duckdb_file: Path, day: date, data_dir: Path, res: RunResult | None = None
) -> None:
    """Chart setups through the event study (``setups.py``). A failure is logged and noted.

    A table from an earlier run is removed first, so the site never shows yesterday's.
    """
    from undercurrent import setups

    for name in ("setup_stats.parquet", "setup_paths.parquet"):
        (work_dir / "gold" / name).unlink(missing_ok=True)
    try:
        setups.run_setups(duckdb_file, work_dir, day, data_dir)
    except Exception as exc:  # the digest must not wait on it
        log.warning("chart setups not computed: %s: %s", type(exc).__name__, exc)
        if res is not None:
            res.notes.append(f"chart setups not computed ({type(exc).__name__})")


def _check_quarantined_day(duckdb_file: Path, day: date, res: RunResult) -> None:
    """Flag unsettled quarantined corporate-action moves on ``day`` so they are reviewed."""
    import duckdb

    con = duckdb.connect(str(duckdb_file))
    try:
        rows = con.execute(
            "select ticker, isin from adjusted_prices "
            "where trade_date = ? and coalesce(quarantined, false) and override_action is null "
            "order by isin",
            [day],
        ).fetchall()
    finally:
        con.close()
    if rows:
        names = ", ".join(f"{t or i} ({i})" for t, i in rows[:5])
        more = f" +{len(rows) - 5} more" if len(rows) > 5 else ""
        log.warning("quarantined ex-date move(s) on %s: %s%s", day, names, more)
        res.notes.append(f"quarantined ex-date move(s) on {day}: {names}{more}")


def _run_market_state(
    work_dir: Path, duckdb_file: Path, day: date, res: RunResult | None = None
) -> None:
    """Market state (``market_state.py``), read by the pick. A failure is logged and noted.

    A table left over from an earlier run is removed first, so a failure can never feed the
    pick yesterday's state: the pick then falls back to its base model at flat costs without
    appending to the live ledgers, and records that it did (``uses_state`` in its summary).
    """
    from undercurrent import market_state
    from undercurrent.pick_features import STATE_FILE

    (work_dir / "gold" / STATE_FILE).unlink(missing_ok=True)
    try:
        market_state.run_market_state(duckdb_file, work_dir, day)
    except Exception as exc:  # the digest must not wait on it
        log.warning("market state not computed: %s: %s", type(exc).__name__, exc)
        if res is not None:
            res.notes.append(f"market state not computed ({type(exc).__name__})")


def _run_news(work_dir: Path, data_dir: Path, day: date, res: RunResult) -> None:
    """Collect the big movers' news for the timeline (``news_timeline.run``). Optional.

    A source that is down is a note; any other failure is logged and noted, and the site
    goes without the timeline's new items.
    """
    from undercurrent import news_timeline

    try:
        res.notes += news_timeline.run(data_dir, work_dir, day)
    except Exception as exc:  # the digest must not wait on the news
        log.warning("news timeline not collected: %s: %s", type(exc).__name__, exc)
        res.notes.append(f"news timeline not collected ({type(exc).__name__})")


def _run_reactions(
    work_dir: Path, duckdb_file: Path, day: date, res: RunResult | None = None
) -> None:
    """How much each kind of report moves the price (``reactions.py``). Optional.

    It reads the market state, so it runs after it; tables from an earlier run are removed
    first, and without them the digest and pages leave the reaction out.
    """
    from undercurrent import reactions

    for name in (reactions.STATS_FILE, reactions.REPORTS_FILE):
        (work_dir / "gold" / name).unlink(missing_ok=True)
    if not (work_dir / "gold" / "market_state.parquet").exists():
        log.warning("reactions not computed: no market state")
        return
    try:
        reactions.run_reactions(duckdb_file, work_dir, day)
    except Exception as exc:  # the digest must not wait on it
        log.warning("reactions not computed: %s: %s", type(exc).__name__, exc)
        if res is not None:
            res.notes.append(f"reactions not computed ({type(exc).__name__})")


def _run_calendar_and_owners(
    work_dir: Path, duckdb_file: Path, day: date, res: RunResult | None = None
) -> None:
    """Corporate calendar and holder register. Optional: a failure is logged and noted.

    Tables from an earlier run are removed first, so the site never shows yesterday's.
    """
    from undercurrent import corp_calendar, ownership

    gold = work_dir / "gold"
    for name in (*corp_calendar.GOLD.values(), corp_calendar.STATS_FILE, ownership.GOLD_FILE):
        (gold / name).unlink(missing_ok=True)
    for label, step in (
        ("corporate calendar", corp_calendar.run_calendar),
        ("holder register", ownership.run_ownership),
    ):
        try:
            step(duckdb_file, work_dir, day)
        except Exception as exc:  # the digest must not wait on it
            log.warning("%s not computed: %s: %s", label, type(exc).__name__, exc)
            if res is not None:
                res.notes.append(f"{label} not computed ({type(exc).__name__})")


def _run_pick(
    work_dir: Path,
    data_dir: Path,
    duckdb_file: Path,
    day: date,
    res: RunResult | None = None,
) -> None:
    """Stock of the week (``pick.py``). Optional: a failure is logged and noted.

    Stale gold tables from an earlier run are removed first so a failure never publishes
    yesterday's pick as today's.
    """
    from undercurrent import pick

    for old in (work_dir / "gold").glob("pick_*.parquet"):
        old.unlink(missing_ok=True)
    try:
        pick.run_pick(duckdb_file, work_dir, data_dir, day, require_state_for_live=True)
    except Exception as exc:  # the digest must not wait on the pick
        log.warning("stock of the week not computed: %s: %s", type(exc).__name__, exc)
        if res is not None:
            res.notes.append(f"stock of the week not computed ({type(exc).__name__})")


def _refresh_xtb_links(
    client: PoliteClient,
    data_dir: Path,
    duckdb_file: Path,
    now: datetime,
    res: RunResult | None = None,
) -> None:
    """Verify XTB links for recent events' stocks. Optional: a failure is logged and noted."""
    from undercurrent import xtb

    try:
        since = now - timedelta(days=XTB_LOOKBACK_DAYS)
        top = duckdb_file.parent / "gold" / "pick_scores.parquet"
        scores = pl.read_parquet(top) if top.exists() else pl.DataFrame()
        also = scores.head(10)["isin"].to_list() if "isin" in scores.columns else []
        xtb.refresh(client, data_dir, xtb.recent_companies(duckdb_file, since, also), now=now)
    except Exception as exc:  # the links are a convenience; the digest must not wait on them
        log.warning("xtb links not refreshed: %s: %s", type(exc).__name__, exc)
        if res is not None:
            res.notes.append(f"xtb links not refreshed ({type(exc).__name__})")


def nightly_date(now: datetime) -> date:
    """Trading day a nightly run started at ``now`` belongs to.

    GitHub can deliver a schedule hours late. A run that starts before the 17:05 close belongs
    to the last session that has finished, not to the new day; weekends and exchange
    holidays (``gpw_calendar``) are skipped.
    """
    local = now.astimezone(WARSAW)
    day = local.date()
    if local.time() < time(17, 5):
        day -= timedelta(days=1)
    return gpw_calendar.last_session(day)


def _yield_to_nightly(clock: Callable[[], datetime], sleep: Callable[[float], None]) -> None:
    now = clock()
    start, end = NIGHTLY_WINDOW_UTC
    if now.weekday() < 5 and start <= now.time() < end:
        resume = datetime.combine(now.date(), end, tzinfo=UTC)
        wait = (resume - now).total_seconds()
        log.info("inside nightly window; backfill pauses %.0fs", wait)
        sleep(wait)


def backfill(
    start: date,
    end: date,
    *,
    data_dir: Path,
    client: PoliteClient | None = None,
    sleep: Callable[[float], None] = time_mod.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Backfill every day in ``[start, end]``: reports daily, prices on weekdays.

    A day that fails (a file is malformed, one request times out) does not stop the range:
    the remaining days run, the failed days are tried once more at the end, and the exit code
    is 1 only if some still fail. Every day is idempotent, so a re-run fetches what is missing.

    If ``MAX_UNREACHABLE_DAYS`` days in a row fail on the network, the source is down: the
    run stops at once with exit code 1 instead of waiting out every remaining day, and the
    days left are found again by ``price_gaps`` (the workflow's ``gaps`` mode).
    """
    own_client = client is None
    client = client or PoliteClient()
    failures = 0

    def one_day(d: date) -> int:
        st = ingest.ingest_reports(client, data_dir, d)
        prices = 0
        if d.weekday() < 5:
            try:
                prices += sum(ingest.ingest_gpw_prices(client, data_dir, d).values())
            except ingest.NoSessionError:
                log.info("%s: no GPW session (holiday)", d)
            try:
                prices += ingest.ingest_nc_prices(client, data_dir, d)
            except ingest.NoSessionError:
                log.info("%s: no NewConnect file", d)
        log.info(
            "backfill %s: listed=%d new=%d failed=%d price_rows=%d",
            d,
            st.listed,
            st.written,
            st.failed + st.blocked,
            prices,
        )
        return st.failed + st.blocked

    unreachable = 0

    def attempt(days: list[date]) -> list[date]:
        nonlocal failures, unreachable
        broken: list[date] = []
        for k, d in enumerate(days):
            _yield_to_nightly(clock, sleep)
            try:
                failures += one_day(d)
                unreachable = 0
            except Exception as exc:
                log.exception("backfill %s failed; continuing with the next day", d)
                broken.append(d)
                unreachable = unreachable + 1 if _network_error(exc) else 0
                if unreachable >= MAX_UNREACHABLE_DAYS:
                    log.error(
                        "the source failed on the network %d days in a row; stopping here",
                        unreachable,
                    )
                    return broken + days[k + 1 :]
        return broken

    try:
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        broken = attempt(days)
        if broken and unreachable < MAX_UNREACHABLE_DAYS:
            log.info("retrying %d failed day(s): %s", len(broken), ", ".join(map(str, broken)))
            broken = attempt(broken)
    finally:
        if own_client:
            client.close()
    log.info("backfill %s..%s done; %d report failures queued for retry", start, end, failures)
    if broken:
        log.error("days still failing: %s", ", ".join(map(str, broken)))
        return 1
    return 0


def _network_error(exc: BaseException) -> bool:
    """A timeout, refused or reset connection, anywhere in the exception's chain."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, httpx.TransportError):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def price_gaps(data_dir: Path, start: date, end: date) -> list[date]:
    """GPW sessions in ``[start, end]`` missing main-market share or index archives."""
    have = lake.partition_dates(data_dir, "bronze", "prices_gpw", "trade_date")
    if (data_dir / "bronze" / "indices_gpw").exists():
        have &= lake.partition_dates(data_dir, "bronze", "indices_gpw", "trade_date")
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return [d for d in days if gpw_calendar.is_session(d) and d not in have]


def gap_ranges(missing: list[date]) -> list[tuple[date, date]]:
    """The missing sessions as backfill ranges: one per run of missing sessions in a month.

    A run that starts at the month's first session starts on the 1st, and one that ends at
    its last session ends on the last day, so the weekends' reports come along too.
    """
    runs: list[list[date]] = []
    for d in sorted(set(missing)):
        if runs and _next_session(d, -1) == runs[-1][-1] and _same_month(runs[-1][0], d):
            runs[-1].append(d)
        else:
            runs.append([d])
    out = []
    for run in runs:
        first = run[0].replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        a = first if _next_session(run[0], -1).month != first.month else run[0]
        b = last if _next_session(run[-1], 1).month != first.month else run[-1]
        out.append((a, b))
    return out


def _same_month(a: date, b: date) -> bool:
    return (a.year, a.month) == (b.year, b.month)


def _next_session(d: date, step: int) -> date:
    """The session before (``step=-1``) or after (``step=1``) ``d``."""
    x = d + timedelta(days=step)
    while not gpw_calendar.is_session(x):
        x += timedelta(days=step)
    return x
