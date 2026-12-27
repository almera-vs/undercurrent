"""Point-in-time features for the stock of the week (``pick.py``).

The panel is a stocks × sessions grid of daily returns, closes and turnover on the main
market, with WIG and the signal events. Features for a rebalance session ``t`` use only
sessions up to and including ``t`` (its close). The pick made on that close reaches readers
in the evening digest, after the session, so the first close anyone can buy at is ``t+1``'s
(``ENTRY_LAG``): the 20-session target and every holding result run from that close, the
target over ``t+2 … t+21``. Nothing reaches across a hole in the calendar
(``study.calendar_segments``).

Features, all measured against WIG where they are returns:

* trend: 12-1 and 6-1 month momentum, 1-month reversal, distance from the 52-week high;
* risk: 60-session volatility, 250-session beta and residual volatility, 250-session drawdown;
* liquidity: median turnover, share of sessions without a trade, Amihud illiquidity;
* news flow: signal events of the last 60 sessions by kind, insider net buying of the last
  20 sessions in days of turnover, corporate actions.

Two more read reports and turnover (``EVENT_FEATURES``):

* earnings drift: the surprise (residual return / residual σ, from the market state) on the
  session of the stock's latest periodic report and the one after, while that report is at
  most ``EARN_WINDOW`` sessions old. Prices keep drifting the way they first reacted to
  results (post-earnings-announcement drift); with no analyst consensus in the lake, the
  market's own reaction is the measure of the surprise;
* abnormal turnover: the last week's mean turnover against the 60 sessions before it, in
  logs (the high-volume return premium).

And four from ESEF annual reports (``FUNDAMENTAL_FEATURES``, ``esef.snapshots``), from the
first session after the filing reached the repository, and missing once the fiscal year
ended more than ``FUND_STALE_DAYS`` ago: earnings yield (EPS / close, PLN filers),
profitability (operating profit / assets), asset growth and accruals. There are no share
counts in the lake, so no book-to-market; the close is not adjusted for a split between the
year end and the session, a rare distortion the ranks bound.

From the market state (``market_state.py``) come six more, when its table
is in the work dir: the GARCH forecast of the next 20 sessions' volatility, the Kalman betas
to WIG and to bonds, residual momentum (12-1 months of the returns the betas did not
explain), the last month's surprises, and what the stock's recent reports are expected to
add (each kind's event-study result shrunk by its evidence, ``signal_effect.py``). The same
table gives each stock's σ (to turn a score into an expected return) and its round-trip
cost. ``FEATURES`` are the original features; ``ALL_FEATURES`` adds the state's.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import numpy.typing as npt
import polars as pl
from scipy import stats as sps

from undercurrent.study import (
    LookAheadError,
    buyable,
    calendar_segments,
    signal_key,
)

FloatArray = npt.NDArray[np.float64]
WARSAW = ZoneInfo("Europe/Warsaw")
BoolArray = npt.NDArray[np.bool_]

HORIZON = 20  # sessions the target looks ahead
# Sessions from the rebalance close to the entry close: the pick is published in that
# evening's digest (study.DIGEST_CUTOFF_LOCAL, after the 17:05 close) and bought at the next.
ENTRY_LAG = 1
HISTORY = 260  # continuous sessions a stock needs before it can be scored
MAX_HOLE_DAYS = 14  # calendar gap that splits the 1-year feature lookback (real lake holes)
YEAR = 252
MIN_RETURNS = 200  # of the last YEAR sessions, at least this many with a return
LIQ = 60
MIN_TURNOVER_PICK = 100_000.0  # zł a day, median over LIQ sessions (study: 10,000)
MIN_STATE_DAYS_YEAR = 150  # residual returns resid_mom needs out of its 231 sessions
MIN_STATE_DAYS_MONTH = 10  # surprises surprise_20 needs out of its 20 sessions

# News groups: signal key prefix → feature name.
NEWS_GROUPS: dict[str, tuple[str, ...]] = {
    "news_insider_buy": ("insider_tx:buy",),
    "news_insider_sell": ("insider_tx:sell",),
    "news_holder": ("holder_threshold",),
    "news_profit_warning": ("inside_info:profit_warning",),
    "news_contract": ("inside_info:large_contract",),
    "news_financing": ("inside_info:financing",),
    "news_buyback": ("inside_info:buyback", "inside_info:dividend_change"),
    "news_m_and_a": ("inside_info:m_and_a",),
    "news_other": (
        "inside_info:other",
        "inside_info:strategy",
        "inside_info:litigation",
        "inside_info:rating",
        "insider_tx:unknown",
    ),
}

FEATURES: tuple[str, ...] = (
    "mom_12_1",
    "mom_6_1",
    "rev_1m",
    "off_high",
    "vol_60",
    "beta",
    "resid_vol",
    "drawdown",
    "turnover",
    "no_trade",
    "illiquidity",
    *NEWS_GROUPS,
    "insider_net",
    "corp_actions",
)
STATE_FEATURES: tuple[str, ...] = (
    "garch_vol",
    "kalman_beta",
    "bond_beta",
    "resid_mom",
    "surprise_20",
    "signal_effect",
)
EVENT_FEATURES: tuple[str, ...] = ("earn_drift", "abn_turnover")
FUNDAMENTAL_FEATURES: tuple[str, ...] = (
    "earnings_yield",
    "profitability",
    "asset_growth",
    "accruals",
)
ALL_FEATURES: tuple[str, ...] = (
    *FEATURES,
    *STATE_FEATURES,
    *EVENT_FEATURES,
    *FUNDAMENTAL_FEATURES,
)
EARN_WINDOW = 60  # sessions a periodic report's reaction stays a feature
EARN_REACTION = 2  # sessions of reaction: the report's session and the next
ABN_SHORT = 5
ABN_LONG = 60
FUND_STALE_DAYS = 550  # a fiscal year end older than this (about 18 months) is too old
_FUND_COLUMNS = ("eps_pln", "profitability", "asset_growth", "accruals")
_CLOSE_LOCAL = time(17, 5)  # the session's close, Warsaw time
STATE_FILE = "market_state.parquet"
STATE_COLUMNS = (
    "sigma_20",
    "beta_wig",
    "beta_tbsp",
    "resid",
    "surprise",
    "cost",
    "regime_stress",
    "signal_effect",
)


@dataclass(frozen=True)
class PickInputs:
    """Point-in-time inputs for the pick: main-market prices, WIG and signal events."""

    as_of: datetime
    prices: pl.DataFrame  # isin, trade_date, ticker, close, adj_ret, value_pln, ca, known_at
    benchmark: pl.DataFrame  # trade_date, wig_ret, known_at
    events: pl.DataFrame  # isin, event_date, signal_key, insider_value, known_at
    state: pl.DataFrame | None = None  # isin, trade_date, STATE_COLUMNS, known_at
    periodic: pl.DataFrame | None = None  # isin, event_date, known_at
    fundamentals: pl.DataFrame | None = None  # esef.snapshots: isin, known_at, ...
    sectors: pl.DataFrame | None = None  # indicators_gpw: isin, trade_date, sector, known_at


@dataclass
class Panel:
    """Stocks × sessions arrays built from :class:`PickInputs`."""

    cal: list[date]
    seg: npt.NDArray[np.int64]
    isins: list[str]
    tickers: list[str]
    ret: FloatArray  # daily adjusted return, NaN where unknown
    close: FloatArray  # raw close, NaN where no row
    turnover: FloatArray  # zł, 0 where no trade or no row
    mkt: FloatArray  # WIG daily return
    cum: FloatArray  # stocks × (T+1) prefix sums of log(1 + ret), unknown days as 0
    cum_mkt: FloatArray  # (T+1) prefix sums of log(1 + WIG)
    n_ret: npt.NDArray[np.int64]  # stocks × (T+1) prefix counts of known returns
    news: dict[str, FloatArray]  # feature → stocks × (T+1) prefix sums of daily counts
    insider_value: FloatArray  # stocks × (T+1) prefix sums of signed insider value
    corp: FloatArray  # stocks × (T+1) prefix sums of corporate-action days
    # from the market state; all NaN when the inputs carry none
    sigma_20: FloatArray  # forecast σ of the next 20 sessions' return
    beta_wig: FloatArray
    beta_tbsp: FloatArray
    cost: FloatArray  # round-trip cost
    resid: FloatArray  # stocks × (T+1) prefix sums of residual returns (unknown as 0)
    n_resid: npt.NDArray[np.int64]
    surprise: FloatArray  # stocks × (T+1) prefix sums of surprises
    n_surprise: npt.NDArray[np.int64]
    regime: FloatArray  # per session: filtered probability of the stress regime
    signal_effect: FloatArray  # what the stock's running reports are expected to add
    # session of the latest periodic report up to each session (-1 before the first)
    last_periodic: npt.NDArray[np.int64]
    fund: dict[str, FloatArray]  # _FUND_COLUMNS and fy_end (ordinal), forward-filled
    adj_close: FloatArray | None = None  # adjusted close (NaN where missing)
    quarantined: BoolArray | None = None  # True on unverified >35% ex-date moves
    major_seg: npt.NDArray[np.int64] | None = None  # breaks only at real holes (> MAX_HOLE_DAYS)
    sector: npt.NDArray[np.object_] | None = None  # stocks × sessions GPW sector (forward-filled)


def load_inputs(duckdb_file: Path, as_of: datetime, data_dir: Path | None = None) -> PickInputs:
    """Read the gold tables and cut them at ``as_of`` by ``known_at``."""
    import duckdb

    con = duckdb.connect(str(duckdb_file))
    try:
        prices = con.sql(
            "select isin, trade_date, ticker, close, adj_close, adj_ret, "
            "coalesce(value_pln, 0) as value_pln, (factor_source is not null)::int as ca, "
            "coalesce(quarantined, false) as quarantined, known_at from adjusted_prices "
            "where market = 'GPW'"
        ).pl()
        bench = con.sql(
            "select b.trade_date, b.wig_ret, s.known_at from benchmark_returns b "
            "join benchmark s using (trade_date) where b.wig_ret is not null"
        ).pl()
        ev_cols = {
            r[0]
            for r in con.sql(
                "select column_name from information_schema.columns where table_name = 'events'"
            ).fetchall()
        }
        ccy_expr = (
            "insider_currency"
            if "insider_currency" in ev_cols
            else "cast(null as varchar) as insider_currency"
        )
        events = con.sql(
            f"select isin, event_date, signal_type, subtype, insider_side, insider_value, "
            f"{ccy_expr}, known_at from events where isin is not null and event_date is not null"
        ).pl()
        tables = {
            r[0] for r in con.sql("select table_name from information_schema.tables").fetchall()
        }
        periodic = (
            con.sql(
                "select isin, event_date, known_at from periodic_reports "
                "where event_date is not null"
            ).pl()
            if "periodic_reports" in tables
            else None
        )
        facts = con.sql("select * from fundamentals").pl() if "fundamentals" in tables else None
    finally:
        con.close()
    from undercurrent import esef, indicators, lake

    fundamentals = esef.snapshots(facts) if facts is not None else None
    state_file = duckdb_file.parent / "gold" / STATE_FILE
    state = (
        pl.read_parquet(
            state_file, columns=["isin", "trade_date", *STATE_COLUMNS, "known_at", "market"]
        )
        .filter(pl.col("market") == "GPW")
        .drop("market")
        if state_file.exists()
        else None
    )
    sectors: pl.DataFrame | None = None
    if data_dir is not None:
        ind_df = lake.read_table(data_dir, "bronze", indicators.TABLE)
        if ind_df is not None and ind_df.height:
            sectors = ind_df.select("isin", "trade_date", "sector", "known_at").filter(
                pl.col("isin").is_not_null() & pl.col("sector").is_not_null()
            )
    return cut_inputs(prices, bench, events, as_of, state, periodic, fundamentals, sectors)


def cut_inputs(
    prices: pl.DataFrame,
    benchmark: pl.DataFrame,
    events: pl.DataFrame,
    as_of: datetime,
    state: pl.DataFrame | None = None,
    periodic: pl.DataFrame | None = None,
    fundamentals: pl.DataFrame | None = None,
    sectors: pl.DataFrame | None = None,
) -> PickInputs:
    """Keep rows known by ``as_of`` and give events their signal key."""
    ts = pl.lit(as_of).cast(pl.Datetime("us", "UTC"))

    def cut(df: pl.DataFrame) -> pl.DataFrame:
        return df.with_columns(pl.col("known_at").cast(pl.Datetime("us", "UTC"))).filter(
            pl.col("known_at") <= ts
        )

    ev = cut(events)
    if "signal_key" not in ev.columns:
        ev = ev.with_columns(
            pl.struct("signal_type", "subtype", "insider_side")
            .map_elements(
                lambda s: signal_key(s["signal_type"], s["subtype"], s["insider_side"]),
                return_dtype=pl.String,
            )
            .alias("signal_key")
        )
    if "insider_value" not in ev.columns:
        ev = ev.with_columns(pl.lit(None, dtype=pl.Float64).alias("insider_value"))
    if "insider_currency" not in ev.columns:
        ev = ev.with_columns(pl.lit(None, dtype=pl.String).alias("insider_currency"))
    return PickInputs(
        as_of=as_of,
        prices=cut(prices).sort(["isin", "trade_date"]),
        benchmark=cut(benchmark).sort("trade_date"),
        events=ev.select(
            "isin", "event_date", "signal_key", "insider_value", "insider_currency", "known_at"
        ),
        state=None if state is None else cut(state).sort(["isin", "trade_date"]),
        periodic=None if periodic is None else cut(periodic).sort(["isin", "event_date"]),
        fundamentals=(
            None if fundamentals is None else cut(fundamentals).sort(["isin", "known_at"])
        ),
        sectors=None if sectors is None else cut(sectors).sort(["isin", "trade_date"]),
    )


def assert_point_in_time(inputs: PickInputs) -> None:
    """Raise :class:`study.LookAheadError` if any row is known after ``as_of``."""
    for name, df in (
        ("prices", inputs.prices),
        ("benchmark", inputs.benchmark),
        ("events", inputs.events),
        ("state", inputs.state if inputs.state is not None else pl.DataFrame()),
        ("periodic", inputs.periodic if inputs.periodic is not None else pl.DataFrame()),
        (
            "fundamentals",
            inputs.fundamentals if inputs.fundamentals is not None else pl.DataFrame(),
        ),
        ("sectors", inputs.sectors if inputs.sectors is not None else pl.DataFrame()),
    ):
        if df.height and df["known_at"].max() > inputs.as_of:  # type: ignore[operator]
            raise LookAheadError(f"{name} has rows known after {inputs.as_of.isoformat()}")


def _prefix(a: FloatArray) -> FloatArray:
    """Prefix sums along sessions with a leading zero column: sum(lo..hi) = p[hi+1] - p[lo]."""
    out = np.zeros((a.shape[0], a.shape[1] + 1))
    np.cumsum(a, axis=1, out=out[:, 1:])
    return out


def build_panel(inputs: PickInputs) -> Panel:
    """Arrange the inputs on the session calendar (WIG's trading days)."""
    assert_point_in_time(inputs)
    cal = inputs.benchmark["trade_date"].to_list()
    idx = {d: i for i, d in enumerate(cal)}
    t_n = len(cal)
    mkt = inputs.benchmark["wig_ret"].to_numpy().astype(np.float64)
    isins = sorted(set(inputs.prices["isin"].to_list()))
    pos = {s: i for i, s in enumerate(isins)}
    n = len(isins)
    ret = np.full((n, t_n), np.nan)
    close = np.full((n, t_n), np.nan)
    adj_close = np.full((n, t_n), np.nan)
    quarantined = np.zeros((n, t_n), dtype=bool)
    turnover = np.zeros((n, t_n))
    corp = np.zeros((n, t_n))
    tickers = ["" for _ in isins]
    p = inputs.prices
    has_adj_close = "adj_close" in p.columns
    has_quar = "quarantined" in p.columns
    adj_closes = p["adj_close"].to_list() if has_adj_close else [None] * p.height
    quars = p["quarantined"].to_list() if has_quar else [False] * p.height
    for isin, d, tk, cl, acl, r, v, ca, qflag in zip(
        p["isin"].to_list(),
        p["trade_date"].to_list(),
        p["ticker"].to_list(),
        p["close"].to_list(),
        adj_closes,
        p["adj_ret"].to_list(),
        p["value_pln"].to_list(),
        p["ca"].to_list(),
        quars,
        strict=True,
    ):
        j = idx.get(d)
        if j is None:
            continue
        i = pos[isin]
        tickers[i] = tk or tickers[i]
        if cl is not None and math.isfinite(cl):
            close[i, j] = cl
        if acl is not None and math.isfinite(acl) and acl > 0:
            adj_close[i, j] = acl
        if r is not None and math.isfinite(r):
            ret[i, j] = r
        if qflag:
            quarantined[i, j] = True
        turnover[i, j] = v or 0.0
        corp[i, j] = ca or 0
    news_daily = {name: np.zeros((n, t_n)) for name in NEWS_GROUPS}
    key_to_feature = {k: name for name, keys in NEWS_GROUPS.items() for k in keys}
    insider = np.zeros((n, t_n))
    e = inputs.events
    ev_ccys = (
        e["insider_currency"].to_list() if "insider_currency" in e.columns else [None] * e.height
    )
    for isin, d, key, val, ccy in zip(
        e["isin"].to_list(),
        e["event_date"].to_list(),
        e["signal_key"].to_list(),
        e["insider_value"].to_list(),
        ev_ccys,
        strict=True,
    ):
        row, j = pos.get(isin), idx.get(d)
        if row is None or j is None:
            continue
        feat = key_to_feature.get(key)
        if feat:
            news_daily[feat][row, j] += 1
        if (
            val is not None
            and (ccy is None or ccy.upper() == "PLN")
            and key in ("insider_tx:buy", "insider_tx:sell")
        ):
            insider[row, j] += val if key.endswith("buy") else -val
    seg = calendar_segments(cal)
    major_seg = _major_segments(cal)
    lr = np.where(np.isfinite(ret), np.log1p(np.where(np.isfinite(ret), ret, 0.0)), 0.0)
    if has_adj_close:
        # Fill multi-session moves across single-stock non-trading days or 1-2 day glitches
        # inside the same major segment, never across major lake holes or quarantined days.
        for i in range(n):
            prev_acl = math.nan
            prev_seg = -1
            for j in range(t_n):
                if major_seg[j] != prev_seg:
                    prev_acl = math.nan
                    prev_seg = int(major_seg[j])
                if quarantined[i, j]:
                    lr[i, j] = 0.0
                    prev_acl = adj_close[i, j] if math.isfinite(adj_close[i, j]) else math.nan
                    continue
                acl_j = adj_close[i, j]
                if math.isfinite(acl_j):
                    if not math.isfinite(ret[i, j]) and math.isfinite(prev_acl) and prev_acl > 0:
                        lr[i, j] = math.log(acl_j / prev_acl)
                    prev_acl = acl_j
    cum_mkt = np.concatenate([[0.0], np.cumsum(np.log1p(mkt))])
    n_ret = np.zeros((n, t_n + 1), dtype=np.int64)
    np.cumsum(np.isfinite(ret), axis=1, out=n_ret[:, 1:])
    st = _state_arrays(inputs.state, idx, pos, (n, t_n))
    sec_grid = _sector_grid(inputs.sectors, cal, pos, (n, t_n))
    return Panel(
        cal=cal,
        seg=seg,
        isins=isins,
        tickers=tickers,
        ret=ret,
        close=close,
        turnover=turnover,
        mkt=mkt,
        cum=_prefix(lr),
        cum_mkt=cum_mkt,
        n_ret=n_ret,
        news={k: _prefix(v) for k, v in news_daily.items()},
        insider_value=_prefix(insider),
        corp=_prefix(corp),
        sigma_20=st["sigma_20"],
        beta_wig=st["beta_wig"],
        beta_tbsp=st["beta_tbsp"],
        cost=st["cost"],
        resid=_prefix(np.where(np.isfinite(st["resid"]), st["resid"], 0.0)),
        n_resid=_count_prefix(st["resid"]),
        surprise=_prefix(np.where(np.isfinite(st["surprise"]), st["surprise"], 0.0)),
        n_surprise=_count_prefix(st["surprise"]),
        regime=_per_session(st["regime_stress"]),
        signal_effect=st["signal_effect"],
        last_periodic=_last_periodic(inputs.periodic, idx, pos, (n, t_n)),
        fund=_fund_arrays(inputs.fundamentals, cal, pos, (n, t_n)),
        adj_close=adj_close if has_adj_close else None,
        quarantined=quarantined if has_quar else None,
        major_seg=major_seg,
        sector=sec_grid,
    )


def _major_segments(cal: list[date]) -> npt.NDArray[np.int64]:
    """Segment numbers breaking only at multi-week lake holes (> MAX_HOLE_DAYS calendar days)."""
    out = np.zeros(len(cal), dtype=np.int64)
    for i in range(1, len(cal)):
        out[i] = out[i - 1] + ((cal[i] - cal[i - 1]).days > MAX_HOLE_DAYS)
    return out


def _sector_grid(
    sectors: pl.DataFrame | None,
    cal: list[date],
    pos: dict[str, int],
    shape: tuple[int, int],
) -> npt.NDArray[np.object_] | None:
    """Point-in-time GPW sector group per stock × session, strictly forward-filled."""
    if sectors is None or not sectors.height or not cal:
        return None
    from undercurrent.valuation import sector_group

    grid = np.full(shape, "", dtype=object)
    for isin, d, sec in zip(
        sectors["isin"].to_list(),
        sectors["trade_date"].to_list(),
        sectors["sector"].to_list(),
        strict=True,
    ):
        i = pos.get(isin)
        grp = sector_group(sec)
        if i is None or not grp:
            continue
        j = bisect.bisect_left(cal, d)
        if j < shape[1]:
            grid[i, j:] = grp
    return grid


def _last_periodic(
    periodic: pl.DataFrame | None,
    idx: dict[date, int],
    pos: dict[str, int],
    shape: tuple[int, int],
) -> npt.NDArray[np.int64]:
    """For every stock and session, the session of its latest periodic report so far."""
    out = np.full(shape, -1, dtype=np.int64)
    if periodic is None:
        return out
    for isin, d in zip(periodic["isin"].to_list(), periodic["event_date"].to_list(), strict=True):
        i, j = pos.get(isin), idx.get(d)
        if i is not None and j is not None:
            out[i, j] = j
    return np.maximum.accumulate(out, axis=1)


def first_session_after(known_at: datetime, cal: list[date]) -> int:
    """Position of the first session whose close (17:05 Warsaw) is after ``known_at``."""
    local = known_at.astimezone(WARSAW)
    day = local.date() if local.time() < _CLOSE_LOCAL else local.date() + timedelta(days=1)
    return bisect.bisect_left(cal, day)


def _fund_arrays(
    snaps: pl.DataFrame | None, cal: list[date], pos: dict[str, int], shape: tuple[int, int]
) -> dict[str, FloatArray]:
    """Each snapshot's values from its first session on, until the next snapshot."""
    out = {c: np.full(shape, np.nan) for c in (*_FUND_COLUMNS, "fy_end")}
    if snaps is None or not snaps.height:
        return out
    for r in snaps.sort(["isin", "known_at"]).iter_rows(named=True):
        i = pos.get(r["isin"])
        j = first_session_after(r["known_at"], cal)
        if i is None or j >= shape[1]:
            continue
        fy_ord = float(r["fiscal_year_end"].toordinal())
        # Never let a late-arriving filing for an older fiscal year overwrite a newer one.
        if math.isfinite(out["fy_end"][i, j]) and fy_ord < out["fy_end"][i, j]:
            continue
        out["fy_end"][i, j:] = fy_ord
        for c in _FUND_COLUMNS:
            out[c][i, j:] = np.nan if r[c] is None else r[c]
    return out


def _per_session(a: FloatArray) -> FloatArray:
    """A value that is the same for every stock on a session (NaN where none has it)."""
    known = np.isfinite(a)
    out = np.full(a.shape[1], np.nan)
    has = known.any(axis=0)
    first = np.argmax(known, axis=0)
    out[has] = a[first[has], np.nonzero(has)[0]]
    return out


def _count_prefix(a: FloatArray) -> npt.NDArray[np.int64]:
    out = np.zeros((a.shape[0], a.shape[1] + 1), dtype=np.int64)
    np.cumsum(np.isfinite(a), axis=1, out=out[:, 1:])
    return out


def _state_arrays(
    state: pl.DataFrame | None, idx: dict[date, int], pos: dict[str, int], shape: tuple[int, int]
) -> dict[str, FloatArray]:
    """The market state's columns on the panel grid (NaN where it has no value)."""
    out = {c: np.full(shape, np.nan) for c in STATE_COLUMNS}
    if state is None or not state.height:
        return out
    keep = state.filter(pl.col("isin").is_in(list(pos)) & pl.col("trade_date").is_in(list(idx)))
    if not keep.height:
        return out
    rows = np.array([pos[s] for s in keep["isin"].to_list()], dtype=np.int64)
    cols = np.array([idx[d] for d in keep["trade_date"].to_list()], dtype=np.int64)
    for c in STATE_COLUMNS:
        if c in keep.columns:  # an older state table may lack a newer column
            out[c][rows, cols] = keep[c].cast(pl.Float64).fill_null(np.nan).to_numpy()
    return out


def rebalance_positions(panel: Panel) -> list[int]:
    """Calendar positions of the first session of every ISO week."""
    out = []
    for t, d in enumerate(panel.cal):
        if t == 0 or panel.cal[t - 1].isocalendar()[:2] != d.isocalendar()[:2]:
            out.append(t)
    return out


def _excess_log(panel: Panel, lo: int, hi: int) -> FloatArray:
    """Stock minus WIG log return over sessions lo..hi (inclusive), per stock."""
    stock = panel.cum[:, hi + 1] - panel.cum[:, lo]
    market = panel.cum_mkt[hi + 1] - panel.cum_mkt[lo]
    return np.asarray(stock - market, dtype=np.float64)


def eligible(panel: Panel, t: int) -> BoolArray:
    """Stocks that can be scored at ``t``: a year of continuous history, liquid enough."""
    n = len(panel.isins)
    mseg = getattr(panel, "major_seg", None)
    seg_ref = mseg if mseg is not None else panel.seg
    if t < HISTORY - 1 or seg_ref[t - HISTORY + 1] != seg_ref[t]:
        return np.zeros(n, dtype=bool)
    known = panel.n_ret[:, t + 1] - panel.n_ret[:, t + 1 - YEAR]
    ok = known >= MIN_RETURNS
    lo = t - LIQ + 1
    for i in np.nonzero(ok)[0]:
        ok[i] = buyable(
            panel.close[i, lo : t + 1], panel.turnover[i, lo : t + 1], MIN_TURNOVER_PICK
        )
    return np.asarray(ok, dtype=bool)


def raw_features(panel: Panel, t: int) -> FloatArray:
    """Stocks × ALL_FEATURES at session ``t`` (meaningful only for eligible stocks)."""
    n = len(panel.isins)
    out = np.full((n, len(ALL_FEATURES)), np.nan)
    col = {f: k for k, f in enumerate(ALL_FEATURES)}
    out[:, col["mom_12_1"]] = _excess_log(panel, t - YEAR + 1, t - 21)
    out[:, col["mom_6_1"]] = _excess_log(panel, t - 125, t - 21)
    out[:, col["rev_1m"]] = _excess_log(panel, t - 19, t)
    log_p = panel.cum[:, t - YEAR + 1 : t + 2]  # 253 log-price levels spanning the YEAR returns
    out[:, col["off_high"]] = log_p[:, -1] - log_p.max(axis=1)
    run_max = np.maximum.accumulate(log_p, axis=1)
    out[:, col["drawdown"]] = (run_max - log_p).max(axis=1)
    r60 = panel.ret[:, t - LIQ + 1 : t + 1]
    with np.errstate(invalid="ignore"):
        out[:, col["vol_60"]] = np.nanstd(r60, axis=1)
    y = panel.ret[:, t - YEAR + 1 : t + 1]
    x = panel.mkt[t - YEAR + 1 : t + 1]
    m = np.isfinite(y) & np.isfinite(x)[None, :]
    cnt = m.sum(axis=1)
    xs = np.where(m, x, 0.0)
    ys = np.where(m, y, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        mx, my = xs.sum(1) / cnt, ys.sum(1) / cnt
        cov = (xs * ys).sum(1) / cnt - mx * my
        var = (xs * xs).sum(1) / cnt - mx * mx
        beta = cov / var
        resid = np.where(m, y - beta[:, None] * x, np.nan)
        out[:, col["beta"]] = beta
        out[:, col["resid_vol"]] = np.nanstd(resid, axis=1)
    tv = panel.turnover[:, t - LIQ + 1 : t + 1]
    med_tv = np.median(tv, axis=1)
    out[:, col["turnover"]] = np.log1p(med_tv)
    out[:, col["no_trade"]] = (tv <= 0).mean(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where((tv > 0) & np.isfinite(r60), np.abs(r60) / tv, np.nan)
        out[:, col["illiquidity"]] = np.log1p(np.nanmean(ratio, axis=1) * 1e6)
    for name, pre in panel.news.items():
        out[:, col[name]] = pre[:, t + 1] - pre[:, t + 1 - LIQ]
    net = panel.insider_value[:, t + 1] - panel.insider_value[:, t + 1 - HORIZON]
    with np.errstate(invalid="ignore", divide="ignore"):
        out[:, col["insider_net"]] = np.where(med_tv > 0, net / med_tv, 0.0)
    out[:, col["corp_actions"]] = panel.corp[:, t + 1] - panel.corp[:, t + 1 - LIQ]
    out[:, col["garch_vol"]] = panel.sigma_20[:, t]
    out[:, col["kalman_beta"]] = panel.beta_wig[:, t]
    out[:, col["bond_beta"]] = panel.beta_tbsp[:, t]
    out[:, col["signal_effect"]] = panel.signal_effect[:, t]
    lo, hi = t - YEAR + 1, t - 21  # 12-1 months, like mom_12_1
    n_res = panel.n_resid[:, hi + 1] - panel.n_resid[:, lo]
    res = panel.resid[:, hi + 1] - panel.resid[:, lo]
    out[:, col["resid_mom"]] = np.where(n_res >= MIN_STATE_DAYS_YEAR, res, np.nan)
    n_s = panel.n_surprise[:, t + 1] - panel.n_surprise[:, t + 1 - HORIZON]
    s = panel.surprise[:, t + 1] - panel.surprise[:, t + 1 - HORIZON]
    with np.errstate(invalid="ignore", divide="ignore"):
        out[:, col["surprise_20"]] = np.where(
            n_s >= MIN_STATE_DAYS_MONTH, s / np.sqrt(np.maximum(n_s, 1)), np.nan
        )
    _event_features(panel, t, out, col, tv)
    _fundamental_features(panel, t, out, col)
    return out


def _event_features(
    panel: Panel, t: int, out: FloatArray, col: dict[str, int], tv: FloatArray
) -> None:
    """Earnings drift and abnormal turnover at ``t`` (see the module docstring)."""
    rows = np.arange(len(panel.isins))
    j0 = panel.last_periodic[:, t]
    lo = np.maximum(j0, 0)
    ok = (j0 >= 0) & (t - j0 <= EARN_WINDOW) & (panel.seg[lo] == panel.seg[t])
    hi = np.minimum(lo + EARN_REACTION - 1, t) + 1  # exclusive, in prefix-sum positions
    s = panel.surprise[rows, hi] - panel.surprise[rows, lo]
    k = panel.n_surprise[rows, hi] - panel.n_surprise[rows, lo]
    with np.errstate(invalid="ignore", divide="ignore"):
        out[:, col["earn_drift"]] = np.where(ok & (k > 0), s / np.sqrt(np.maximum(k, 1)), np.nan)
    recent = tv[:, -ABN_SHORT:].mean(axis=1)
    before = panel.turnover[:, t - ABN_SHORT - ABN_LONG + 1 : t - ABN_SHORT + 1].mean(axis=1)
    out[:, col["abn_turnover"]] = np.log1p(recent) - np.log1p(before)


def _fundamental_features(panel: Panel, t: int, out: FloatArray, col: dict[str, int]) -> None:
    """The latest annual report's ratios known at ``t``, missing once they are too old."""
    fy_ord = panel.fund["fy_end"][:, t]
    fresh = panel.cal[t].toordinal() - fy_ord <= FUND_STALE_DAYS
    eps = panel.fund["eps_pln"][:, t]
    if panel.adj_close is not None:
        # Adjust EPS for splits/corporate actions between the fiscal year end and session t:
        # eps_adj = eps * (adj_close[fy] / close[fy]) / (adj_close[t] / close[t]),
        # so eps_adj / close[t] = eps * (adj_close[fy] / close[fy]) / adj_close[t].
        cal_ords = np.array([d.toordinal() for d in panel.cal], dtype=np.int64)
        adj_ratio = np.ones(len(panel.isins), dtype=np.float64)
        for i in np.nonzero(fresh & np.isfinite(eps))[0]:
            j_fy = int(np.searchsorted(cal_ords, int(fy_ord[i]), side="right")) - 1
            if (
                j_fy >= 0
                and panel.quarantined is not None
                and bool(panel.quarantined[i, j_fy + 1 : t + 1].any())
            ):
                adj_ratio[i] = np.nan
            elif (
                j_fy >= 0
                and panel.seg[j_fy] == panel.seg[t]
                and math.isfinite(panel.adj_close[i, j_fy])
                and math.isfinite(panel.close[i, j_fy])
                and panel.close[i, j_fy] > 0
                and math.isfinite(panel.adj_close[i, t])
                and panel.adj_close[i, t] > 0
                and math.isfinite(panel.close[i, t])
                and panel.close[i, t] > 0
            ):
                f_fy = panel.adj_close[i, j_fy] / panel.close[i, j_fy]
                f_t = panel.adj_close[i, t] / panel.close[i, t]
                adj_ratio[i] = f_fy / f_t
        with np.errstate(invalid="ignore", divide="ignore"):
            ey = eps * adj_ratio / panel.close[:, t]
    else:
        with np.errstate(invalid="ignore", divide="ignore"):
            ey = eps / panel.close[:, t]
    out[:, col["earnings_yield"]] = np.where(fresh, ey, np.nan)
    for c in ("profitability", "asset_growth", "accruals"):
        out[:, col[c]] = np.where(fresh, panel.fund[c][:, t], np.nan)


def rank_normal(x: FloatArray) -> FloatArray:
    """Column-wise rank → standard normal scores; NaN becomes 0 (the cross-sectional middle)."""
    out = np.zeros_like(x)
    n = x.shape[0]
    if n == 0:
        return out
    for k in range(x.shape[1]):
        v = x[:, k]
        ok = np.isfinite(v)
        if ok.sum() < 2:
            continue
        r = sps.rankdata(v[ok])
        out[ok, k] = sps.norm.ppf((r - 0.5) / ok.sum())
    return out


def forward_excess(panel: Panel, t: int, h: int = HORIZON) -> FloatArray:
    """Compounded stock minus WIG return over the ``h`` sessions after the entry close.

    The entry is ``ENTRY_LAG`` sessions after the rebalance ``t``, so the return runs over
    sessions ``t+ENTRY_LAG+1 .. t+ENTRY_LAG+h``. Bridges single-stock non-trading days via
    ``adj_close`` (when available), and returns NaN across calendar holes, quarantined
    corporate-action jumps, or delistings (no price at/after exit ``b``).
    """
    n = len(panel.isins)
    a, b = t + ENTRY_LAG, t + ENTRY_LAG + h
    if b >= len(panel.cal) or panel.seg[b] != panel.seg[t]:
        return np.full(n, np.nan)
    stock = np.exp(panel.cum[:, b + 1] - panel.cum[:, a + 1]) - 1
    market = math.exp(panel.cum_mkt[b + 1] - panel.cum_mkt[a + 1]) - 1
    acl = getattr(panel, "adj_close", None)
    if acl is not None:
        has_entry = np.isfinite(acl[:, : a + 1]).any(axis=1)
        has_exit = np.isfinite(acl[:, b:]).any(axis=1)
        quar = getattr(panel, "quarantined", None)
        bad_q = quar[:, a + 1 : b + 1].any(axis=1) if quar is not None else np.zeros(n, dtype=bool)
        ok = has_entry & has_exit & ~bad_q
    else:
        known = panel.n_ret[:, b + 1] - panel.n_ret[:, a + 1]
        ok = known == h
    return np.where(ok, stock - market, np.nan)


def hold_excess(panel: Panel, i: int, t: int, t2: int) -> float:
    """Stock ``i`` minus WIG, compounded, while held for the picks made on ``t`` and ``t2``.

    A pick made on the close of ``t`` is bought at the entry close ``ENTRY_LAG`` sessions
    later and sold at the entry close of the next pick, made on ``t2`` (or at the last close
    known, for a holding still open). NaN before the entry, across a hole, or if the holding
    spans a quarantined corporate-action jump or a delisting (no price at/after exit).
    """
    last = len(panel.cal) - 1
    a, b = t + ENTRY_LAG, min(t2 + ENTRY_LAG, last)
    if t2 <= t or b <= a or panel.seg[b] != panel.seg[t]:
        return math.nan
    quar = getattr(panel, "quarantined", None)
    if quar is not None and bool(quar[i, a + 1 : b + 1].any()):
        return math.nan
    acl = getattr(panel, "adj_close", None)
    if acl is not None and not np.isfinite(acl[i, b:]).any():
        return math.nan
    stock = math.exp(panel.cum[i, b + 1] - panel.cum[i, a + 1]) - 1
    market = math.exp(panel.cum_mkt[b + 1] - panel.cum_mkt[a + 1]) - 1
    return float(stock - market)
