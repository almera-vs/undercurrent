"""Regression tests for mathematical, point-in-time, and data-handling bug fixes."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from tests.study_fixtures import sessions
from undercurrent import (
    basket,
    beta,
    corp_calendar,
    esef,
    esef_bankier,
    forms,
    gpw_importer,
    indicators,
    lake,
    market_state,
    ownership,
    pick,
    pick_features,
    reactions,
    regime,
    risk,
    setups,
    signal_effect,
    stock_export,
    study,
    ta,
    valuation,
    vol,
)


def _utc(d: date, hour: int = 17) -> datetime:
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- corp_calendar


def test_drop_off_adjusts_for_nonzero_wig_with_correct_sign() -> None:
    """When WIG rises +2% and a 100 PLN stock pays 4 PLN (full drop), close = 98 -> ratio 1.0."""
    rows = [
        {
            "ex_date": date(2026, 6, 1 + i % 15),
            "prev_close": 100.0,
            "close": 100.0 * 1.02 - 4.0,  # full 1.0x drop on a +2% market day
            "dps": 4.0,
            "agrees": True,
            "yield_": 0.04,
        }
        for i in range(20)
    ]
    checked = pl.DataFrame(rows)
    bench = {d: 0.02 for d in checked["ex_date"]}
    got = corp_calendar.drop_off(checked, bench)
    assert got["n"] == 20
    assert got["median"] == pytest.approx(1.0, abs=1e-9)

    # Also verify a -2% market day: close = 98 - 4 = 94 -> ratio 1.0
    rows_down = [{**r, "close": 100.0 * 0.98 - 4.0} for r in rows]
    bench_down = {d: -0.02 for d in checked["ex_date"]}
    got_down = corp_calendar.drop_off(pl.DataFrame(rows_down), bench_down)
    assert got_down["median"] == pytest.approx(1.0, abs=1e-9)


# --------------------------------------------------------------------------- signal_effect & study


def test_effect_shrunk_is_bounded_between_common_and_mean() -> None:
    e = signal_effect.Effect(
        key="k",
        year=2025,
        n=100,
        stocks=30,
        mean=-0.01,
        se=0.01,
        pooled=0.05,
        common=0.02,
        shrink=0.5,
    )
    assert e.shrunk == pytest.approx(0.02 + 0.5 * (-0.01 - 0.02))
    assert min(e.common, e.mean) <= e.shrunk <= max(e.common, e.mean)


def test_zero_mean_signal_is_not_dropped_by_mean_se() -> None:
    cal = sessions(160, start=date(2024, 1, 2))
    evs = [
        signal_effect.Event(
            "k", f"S{i % 15}", (i * 2) % 120, (i * 2) % 120 + 20, -0.02 if i % 2 else 0.02
        )
        for i in range(60)
    ]
    res = signal_effect._mean_se(evs, cal)
    assert res is not None
    mean, se = res
    assert mean == pytest.approx(0.0, abs=1e-12)
    assert math.isfinite(se) and se > 0


def test_daily_effect_stops_at_calendar_hole() -> None:
    cal_a = sessions(280, start=date(2017, 1, 2))
    cal_b = sessions(50, start=date(2019, 1, 2))  # big hole between 2018 and 2019
    cal = cal_a + cal_b
    rng = np.random.default_rng(101)
    hist = [
        signal_effect.Event(
            k,
            f"S{i % 25}",
            10 + (i % 120),
            10 + (i % 120) + 20,
            float(rng.normal(0.03, 0.02)),
        )
        for k in ("a", "b", "c")
        for i in range(120)
    ]
    # Event 2 sessions before the hole (in 2018): fades on the pre-hole side, zero after the hole
    t_pre = len(cal_a) - 2
    ev = signal_effect.Event("a", "X", t_pre, t_pre + 20, math.nan)
    eff, _ = signal_effect.daily_effect([*hist, ev], cal, ["X"])
    assert eff[0, t_pre] != 0.0
    assert eff[0, len(cal_a)] == 0.0


def test_cluster_se_two_way_requires_at_least_two_clusters_in_second_dim() -> None:
    vals = np.linspace(-0.05, 0.05, 40)
    g1 = [f"S{i % 10}" for i in range(40)]
    g2_single = ["2025-01"] * 40
    se, n_cl = study.cluster_se(vals, g1, g2_single)
    assert math.isnan(se) and n_cl == 1


def test_two_way_bootstrap_ci_matches_cgm_se_without_pigeonhole_inflation() -> None:
    """On sparse i.i.d. data, two-way bootstrap half-width should match ~1.96 * CGM SE."""
    rng = np.random.default_rng(7)
    n = 400
    vals = rng.normal(0.01, 0.05, n)
    g1 = [f"S{i % 50}" for i in range(n)]
    g2 = [f"M{i % 40}" for i in range(n)]
    se, _ = study.cluster_se(vals, g1, g2)
    lo, hi = study.bootstrap_ci_clustered(vals, g1, "iid_test", groups2=g2)
    half = (hi - lo) / 2
    # Should be close to 1.96 * se (previously ~sqrt(3) * 1.96 * se ≈ 3.4 * se)
    assert 1.5 * se < half < 2.4 * se


def test_study_liquidity_counts_missing_sessions_as_zero_turnover() -> None:
    """A stock that trades on only 2 of 60 sessions must fail the liquidity filter."""
    cal = sessions(100, start=date(2024, 1, 2))
    bench = pl.DataFrame(
        {
            "trade_date": cal,
            "wig_ret": [0.001] * len(cal),
            "known_at": [_utc(d, 17) for d in cal],
        }
    )
    # Stock A trades every day; Stock B trades only on 3 days out of 100 (huge turnover on those 3)
    rows = []
    for i, d in enumerate(cal):
        rows.append(
            {
                "isin": "PLA",
                "trade_date": d,
                "adj_ret": 0.001 if i > 0 else None,
                "close": 20.0,
                "value_pln": 500_000.0,
                "known_at": _utc(d, 17),
            }
        )
        if i in (0, 50, 75):
            rows.append(
                {
                    "isin": "PLB",
                    "trade_date": d,
                    "adj_ret": None,
                    "close": 20.0,
                    "value_pln": 5_000_000.0,
                    "known_at": _utc(d, 17),
                }
            )
    ev = pl.DataFrame(
        {
            "report_id": ["rA", "rB"],
            "signal_type": ["insider_tx", "insider_tx"],
            "subtype": [None, None],
            "insider_side": ["buy", "buy"],
            "isin": ["PLA", "PLB"],
            "known_at": [_utc(cal[75], 12), _utc(cal[75], 12)],
            "event_date": [cal[75], cal[75]],
            "market": ["GPW", "GPW"],
        }
    )
    inp = study.cut_inputs(ev, pl.DataFrame(rows), bench, _utc(cal[-1], 23))
    ars = study.compute_event_ars(inp)
    assert [e.isin for e in ars] == ["PLA"]


def test_digest_window_empty_calendar_skips_polish_holidays() -> None:
    # 2026-11-12 is Thursday; 2026-11-11 is Polish Independence Day (closed), so prev is 2026-11-10
    lo, hi = study.digest_window(date(2026, 11, 12), [])
    assert lo.astimezone(study.WARSAW).date() == date(2026, 11, 10)
    assert hi.astimezone(study.WARSAW).date() == date(2026, 11, 12)


# ------------------------------------------------------- market_state, beta, vol, regime, risk


def test_market_state_preserves_point_in_time_nc_to_gpw_graduation() -> None:
    cal = sessions(40, start=date(2024, 1, 2))
    rows = []
    for j, d in enumerate(cal):
        mkt = "NC" if j < 20 else "GPW"
        rows.append(
            {
                "isin": "PLGRAD000001",
                "trade_date": d,
                "market": mkt,
                "close": 10.0,
                "adj_ret": 0.0 if j else None,
                "value_pln": 50_000.0,
                "volume": 5000.0,
                "high": 10.1,
                "low": 9.9,
                "ca": 0,
                "known_at": _utc(d, 17),
            }
        )
    idx = pl.DataFrame(
        {
            "name": ["WIG"] * len(cal),
            "trade_date": cal,
            "ret": [None] + [0.0] * (len(cal) - 1),
            "known_at": [_utc(d, 17) for d in cal],
        }
    )
    sess = pl.DataFrame({"trade_date": cal, "known_at": [_utc(d, 17) for d in cal]})
    grid = market_state.build_grid(
        market_state.cut_inputs(pl.DataFrame(rows), idx, sess, _utc(cal[-1], 23))
    )
    assert list(grid.market[0, :20]) == ["NC"] * 20
    assert list(grid.market[0, 20:]) == ["GPW"] * 20


def test_beta_resid_var_uses_factor_covariance() -> None:
    """With two negatively correlated factors, factor covariance raises residual variance."""
    rng = np.random.default_rng(12)
    t_n = 300
    f1 = rng.normal(0, 0.02, t_n)
    f = np.column_stack([f1, -f1])
    corr = beta._factor_corr(f, 0, t_n)
    assert corr[0, 1] == pytest.approx(-1.0, abs=1e-6)
    ret = rng.normal(0, 0.02, (1, 10))
    h_s = np.full((1, 10), 0.02**2)
    hf = np.full((10, 2), 0.02**2)
    seg = np.zeros(10, dtype=np.int64)
    st, _ = beta._prior(1, 1, 1.0)
    st.b[:] = np.array([[[1.0, 1.0]]])
    st.nobs[:] = beta.WARMUP
    _, _, s_diag, _, _ = beta._run(
        ret, h_s, f[:10], hf, seg, np.array([0.0]), 1.0, 0, 10, state=st, corr=np.eye(2)
    )
    _, _, s_cov, _, _ = beta._run(
        ret, h_s, f[:10], hf, seg, np.array([0.0]), 1.0, 0, 10, state=st, corr=corr
    )
    # With corr = -1 and b = [1, 1], factor_var = 0 so resid_var = h_s > R_FLOOR * h_s
    assert s_cov[0, 0, 0] > s_diag[0, 0, 0]


def test_regime_fit_hmm_handles_constant_series_without_crashing() -> None:
    x = np.zeros((400, 1))
    seg = np.zeros(400, dtype=np.int64)
    m = regime.fit_hmm(x, seg)
    if m is not None:
        assert (
            np.isfinite(m.mean).all()
            and np.isfinite(m.var).all()
            and np.isfinite(m.trans).all()
            and np.isfinite(m.start).all()
        )


def test_vol_garch_x_scales_range_variance_and_risk_respects_segments() -> None:
    rng = np.random.default_rng(19)
    n_t = 600
    r = rng.normal(0.0, 0.02, (2, n_t))
    seg = np.zeros(n_t, dtype=np.int64)
    # Range variance systematically 2x larger than r^2: rv_scale should compensate (~0.5)
    rv = 2.0 * (r**2 + 1e-6)
    p = vol.fit_garch(r, seg, 0, n_t, rv=rv)
    assert np.all((p.rv_scale > 0.35) & (p.rv_scale < 0.65))

    # Risk profile ignores pre-hole segment returns when fitting nu / vol_percentile
    ret = np.concatenate([rng.standard_t(3, 500) * 0.01, rng.normal(0, 0.02, 260)])
    sig = np.concatenate([np.full(500, 0.10), np.full(260, 0.02)])
    c = 100.0 * np.cumprod(1 + np.clip(ret, -0.5, 0.5))
    s = np.array([0] * 500 + [1] * 260, dtype=np.int64)
    prof = risk.profile(ret, sig, c, s)
    assert prof is not None
    # Pre-hole sigma=0.10 must not pull vol_percentile down: within current segment sigma is flat
    assert prof["vol_percentile"] == pytest.approx(1.0)


def test_reactions_returns_none_when_no_known_surprises_and_checks_min_clusters() -> None:
    cal = sessions(30, start=date(2025, 3, 3))
    reps = pl.DataFrame(
        {
            "report_id": ["r1"],
            "isin": ["PLA"],
            "signal_type": ["periodic"],
            "subtype": [None],
            "insider_side": [None],
            "known_at": [_utc(cal[5], 10)],
        }
    )
    # State has NaN surprise on day0 -> known == 0
    state = pl.DataFrame(
        {
            "isin": ["PLA"] * len(cal),
            "trade_date": cal,
            "surprise": [None] * len(cal),
            "resid": [None] * len(cal),
            "liquidity_tier": ["liquid"] * len(cal),
            "known_at": [_utc(d, 17) for d in cal],
        },
        schema={
            "isin": pl.String,
            "trade_date": pl.Date,
            "surprise": pl.Float64,
            "resid": pl.Float64,
            "liquidity_tier": pl.String,
            "known_at": pl.Datetime("us", "UTC"),
        },
    )
    reacts, _, _ = reactions.compute(reactions.cut(reps, cal, state, _utc(cal[-1], 23)))
    assert reacts.height == 1
    assert reacts["move"][0] is None and reacts["z"][0] is None

    # Many events from only 2 stocks (< MIN_CLUSTERS) must get verdict == "too_few"
    many = pl.DataFrame(
        {
            "signal_key": ["periodic"] * 60,
            "isin": ["PLA" if i % 2 else "PLB" for i in range(60)],
            "day0": [cal[i % 20] for i in range(60)],
            "z": [4.0] * 60,
            "move": [0.10] * 60,
            "k": [1] * 60,
            "complete": [True] * 60,
            "tier": ["liquid"] * 60,
        }
    )
    stats = reactions.kind_stats(many, {1: {"z2": 1.0, "move": 0.01, "big": 0.05}})
    assert stats["verdict"][0] == "too_few"


# ------------------------------------------------------------------ pick_features, basket, pick


def test_pick_features_hold_excess_bridges_missed_session_and_rejects_quarantine() -> None:
    cal = sessions(30, start=date(2024, 1, 2))
    bench = pl.DataFrame(
        {
            "trade_date": cal,
            "wig_ret": [0.0] * len(cal),
            "known_at": [_utc(d, 17) for d in cal],
        }
    )
    # Stock A skips session 12 (no trade); adj_close jumps +10% between 11 and 13
    # Stock B is quarantined on session 12 -> hold_excess across 12 must be NaN
    # Stock C is delisted at session 12 (no price after 11) -> hold_excess to 15 must be NaN
    rows = []
    for j, d in enumerate(cal):
        if j != 12:
            c = 10.0 if j < 12 else 11.0
            rows.append(
                {
                    "isin": "PLA",
                    "trade_date": d,
                    "ticker": "AAA",
                    "close": c,
                    "adj_close": c,
                    "adj_ret": 0.0 if j not in (0, 13) else None,
                    "value_pln": 500_000.0,
                    "ca": 0,
                    "quarantined": False,
                    "known_at": _utc(d, 17),
                }
            )
        rows.append(
            {
                "isin": "PLB",
                "trade_date": d,
                "ticker": "BBB",
                "close": 10.0 if j < 12 else 16.0,
                "adj_close": 10.0 if j < 12 else 16.0,
                "adj_ret": 0.0 if j not in (0, 12) else None,
                "value_pln": 500_000.0,
                "ca": 0,
                "quarantined": j == 12,
                "known_at": _utc(d, 17),
            }
        )
        if j < 12:
            rows.append(
                {
                    "isin": "PLC",
                    "trade_date": d,
                    "ticker": "CCC",
                    "close": 10.0,
                    "adj_close": 10.0,
                    "adj_ret": 0.0 if j > 0 else None,
                    "value_pln": 500_000.0,
                    "ca": 0,
                    "quarantined": False,
                    "known_at": _utc(d, 17),
                }
            )
    empty_ev = pl.DataFrame(
        schema={
            "report_id": pl.String,
            "isin": pl.String,
            "event_date": pl.Date,
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
            "known_at": pl.Datetime("us", "UTC"),
        }
    )
    panel = pick_features.build_panel(
        pick_features.cut_inputs(pl.DataFrame(rows), bench, empty_ev, _utc(cal[-1], 23))
    )
    idx = {s: i for i, s in enumerate(panel.isins)}
    assert pick_features.hold_excess(panel, idx["PLA"], 9, 15) == pytest.approx(0.10, abs=1e-6)
    assert math.isnan(pick_features.hold_excess(panel, idx["PLB"], 9, 15))
    assert math.isnan(pick_features.hold_excess(panel, idx["PLC"], 9, 15))


def test_pick_features_earnings_yield_adjusts_for_split_and_ignores_older_fy() -> None:
    cal = sessions(280, start=date(2024, 1, 2))
    bench = pl.DataFrame(
        {"trade_date": cal, "wig_ret": [0.0] * len(cal), "known_at": [_utc(d, 17) for d in cal]}
    )
    # 2:1 split happens at index 270: unadjusted close halves from 20 -> 10, adj_close stays 10
    prices = pl.DataFrame(
        {
            "isin": ["PLA"] * len(cal),
            "trade_date": cal,
            "ticker": ["AAA"] * len(cal),
            "close": [20.0] * 270 + [10.0] * 10,
            "adj_close": [10.0] * len(cal),
            "adj_ret": [None] + [0.0] * (len(cal) - 1),
            "value_pln": [500_000.0] * len(cal),
            "ca": [0] * len(cal),
            "known_at": [_utc(d, 17) for d in cal],
        }
    )
    empty_ev = pl.DataFrame(
        schema={
            "isin": pl.String,
            "event_date": pl.Date,
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
            "known_at": pl.Datetime("us", "UTC"),
        }
    )
    # FY 2024 EPS = 2.0 (pre-split), arrives at index 260; older FY 2023 arrives late at index 274
    snaps = pl.DataFrame(
        {
            "isin": ["PLA", "PLA"],
            "known_at": [_utc(cal[260], 10), _utc(cal[274], 10)],
            "fiscal_year_end": [date(2024, 12, 31), date(2023, 12, 31)],
            "eps_pln": [2.0, 99.0],
            "profitability": [0.1, 0.9],
            "asset_growth": [0.05, 0.5],
            "accruals": [0.0, 0.0],
        }
    )
    panel = pick_features.build_panel(
        pick_features.cut_inputs(prices, bench, empty_ev, _utc(cal[-1], 23), fundamentals=snaps)
    )
    ey_col = pick_features.ALL_FEATURES.index("earnings_yield")
    prof_col = pick_features.ALL_FEATURES.index("profitability")
    # Pre-split (index 265): EPS 2 / close 20 = 0.10
    assert pick_features.raw_features(panel, 265)[0, ey_col] == pytest.approx(0.10)
    # Post-split (index 272): EPS 2 * split factor 0.5 -> 1.0 / close 10 = 0.10 (not 0.20!)
    assert pick_features.raw_features(panel, 272)[0, ey_col] == pytest.approx(0.10)
    # Late-arriving older FY 2023 (index 276) must NOT overwrite FY 2024
    assert pick_features.raw_features(panel, 276)[0, prof_col] == pytest.approx(0.1)


def test_pick_with_hysteresis_picks_best_net_of_cost() -> None:
    stocks = np.array([0, 1])
    exp = np.array([0.05, 0.045])
    cost = np.array([0.04, 0.005])  # stock 0 net = 0.01, stock 1 net = 0.04
    picked, switched = pick.pick_with_hysteresis(None, stocks, exp, cost)
    assert picked.stock == 1 and switched


def test_basket_renormalizes_when_a_held_stock_return_is_nan() -> None:
    # Two equal-weight stocks (0.50 each -> invested=1.0): stock 0 returns +10%,
    # stock 1 is missing (NaN). Renormalizing within invested capital yields +10% (not +5%).
    class _FakePanel:
        def __init__(self) -> None:
            self.cal = sessions(30, start=date(2025, 1, 6))
            self.isins = ["A", "B"]
            self.tickers = ["A", "B"]
            self.seg = np.zeros(30, dtype=np.int64)
            self.cum = np.zeros((2, 31))
            self.cum[0, 6:] = math.log(1.10)
            self.cum_mkt = np.zeros(31)
            self.n_ret = np.zeros((2, 31), dtype=np.int64)
            self.n_ret[0, 1:] = np.arange(1, 31)
            self.close = np.ones((2, 30))
            self.close[1, :] = np.nan
            self.adj_close = self.close.copy()
            self.quarantined = None

    fc = basket.Forecast(
        t=0,
        day=date(2025, 1, 6),
        nxt=5,
        stocks=np.array([0, 1]),
        expected=np.array([0.05, 0.05]),
        cost=np.array([0.005, 0.005]),
        scale=np.array([0.05, 0.05]),
    )
    rows, _ = basket.walk(_FakePanel(), [fc])  # type: ignore[arg-type]
    assert rows[0]["invested"] == pytest.approx(1.0)
    assert rows[0]["gross"] == pytest.approx(0.10, abs=1e-6)


# ---------------------------------------------------------------- valuation, esef, gpw_importer


def test_valuation_revenue_contracts_stale_profit_implied_growth_and_peer_group() -> None:
    cur = {
        "revenue": None,
        "revenue_contracts": 1000.0,
        "gross_profit": 400.0,
        "operating_profit": 150.0,
        "net_profit": 100.0,
        "net_profit_parent": None,
        "operating_cash_flow": 120.0,
        "assets": 2000.0,
        "liabilities": 800.0,
        "equity": 1200.0,
        "equity_parent": None,
        "current_assets": 700.0,
        "current_liabilities": 350.0,
        "noncurrent_liabilities": 450.0,
        "retained_earnings": 500.0,
        "eps_basic": 2.0,
    }
    prev = {**cur, "revenue_contracts": 900.0, "gross_profit": 300.0, "assets": 1900.0}
    f = valuation.piotroski(cur, prev)
    assert f["tests"]["margin_up"] is True and f["tests"]["turnover_up"] is True
    assert valuation.altman(cur, 1000.0) is not None
    # Standalone fallbacks work when *_parent is None
    assert valuation.shares_from_report(cur) == pytest.approx(50.0)
    y_standalone = valuation.yields(20.0, None, {"cur": cur, "fiscal_year_end": date(2024, 12, 31)})
    assert y_standalone["ep"] == pytest.approx(100.0 / 1000.0)
    assert y_standalone["bp"] == pytest.approx(1200.0 / 1000.0)
    # Newer GPW indicators with pe=None (loss) must NOT fall back to stale positive annual profit
    gpw_loss = {
        "shares": 50.0,
        "pe": None,
        "report_date": date(2025, 9, 30),
        "book_value_pln": 1200.0,
    }
    y_loss = valuation.yields(20.0, gpw_loss, {"cur": cur, "fiscal_year_end": date(2024, 12, 31)})
    assert y_loss["ep"] is None
    # implied_growth returns None when r <= TERMINAL_GROWTH
    assert valuation.implied_growth(10.0, 100.0, valuation.TERMINAL_GROWTH) is None
    assert valuation.implied_growth(10.0, 100.0, 0.01) is None
    # peer_group reflects value_score pool, not only the first yield
    rows = [
        {
            "isin": f"S{i}",
            "sector_code": 1,
            "sector": "Tech - A",
            "ep": i / 10,
            "bp": None,
            "fcf_yield": None,
        }
        for i in range(6)
    ]
    rows[0]["bp"] = 0.5  # only 1 stock in sector 1 has value_score -> market pool for value_score!
    rows += [
        {
            "isin": f"M{i}",
            "sector_code": 2,
            "sector": "Other - B",
            "ep": 0.1,
            "bp": 0.5,
            "fcf_yield": None,
        }
        for i in range(6)
    ]
    valuation.percentiles(rows, valuation.VALUE_KEYS)
    assert rows[0]["peer_group"] == "market"


def test_esef_prefers_higher_decimals_and_bankier_resolves_unit_prefixes() -> None:
    filing = esef.Filing("f1", "LEI1", date(2025, 12, 31), _utc(date(2026, 4, 1)), "u", 0)
    doc = {
        "facts": {
            "coarse": {
                "value": "100000000",
                "decimals": -6,
                "dimensions": {
                    "concept": "ifrs-full:Revenue",
                    "period": "2025-01-01T00:00:00/2026-01-01T00:00:00",
                    "unit": "iso4217:PLN",
                },
            },
            "fine": {
                "value": "100456000",
                "decimals": -3,
                "dimensions": {
                    "concept": "ifrs-full:Revenue",
                    "period": "2025-01-01T00:00:00/2026-01-01T00:00:00",
                    "unit": "iso4217:PLN",
                },
            },
        }
    }
    df = esef.facts_from_json(doc, filing)
    assert df.height == 1 and df["value"][0] == pytest.approx(100_456_000.0)

    # iXBRL with non-standard currency prefix "curr" and a later subsequent-event cash fact
    ixbrl = b"""<?xml version="1.0" encoding="UTF-8"?>
    <html xmlns="http://www.w3.org/1999/xhtml"
          xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
          xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:curr="http://www.xbrl.org/2003/iso4217"
          xmlns:ifrs-full="https://xbrl.ifrs.org/taxonomy/2024-03-27/ifrs-full">
      <ix:header><ix:resources>
        <xbrli:context id="c_bs">
          <xbrli:entity><xbrli:identifier scheme="http://standards.iso.org/iso/17442">259400ABC00000000001</xbrli:identifier></xbrli:entity>
          <xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>
        </xbrli:context>
        <xbrli:context id="c_subseq">
          <xbrli:entity><xbrli:identifier scheme="http://standards.iso.org/iso/17442">259400ABC00000000001</xbrli:identifier></xbrli:entity>
          <xbrli:period><xbrli:instant>2026-02-15</xbrli:instant></xbrli:period>
        </xbrli:context>
        <xbrli:unit id="u_pln"><xbrli:measure>curr:PLN</xbrli:measure></xbrli:unit>
      </ix:resources></ix:header>
      <body>
        <ix:nonFraction name="ifrs-full:Assets" contextRef="c_bs" unitRef="u_pln"
                        decimals="-6" scale="6">50</ix:nonFraction>
        <ix:nonFraction name="ifrs-full:Assets" contextRef="c_bs" unitRef="u_pln"
                        decimals="-3" scale="3">50 123</ix:nonFraction>
        <ix:nonFraction name="ifrs-full:CashAndCashEquivalents" contextRef="c_subseq"
                        unitRef="u_pln" decimals="-3" scale="3">9 000</ix:nonFraction>
      </body>
    </html>"""
    lei, bdf = esef_bankier.facts_from_ixbrl(ixbrl, "b1", _utc(date(2026, 4, 1)))
    assert lei == "259400ABC00000000001"
    assets_row = bdf.filter(pl.col("concept") == "assets")
    assert assets_row["value"][0] == pytest.approx(50_123_000.0)
    assert assets_row["fiscal_period_end"][0] == date(2025, 12, 31)


def test_gpw_importer_preserves_self_consistent_report_and_reads_compacted_months(
    tmp_path: Path,
) -> None:
    # Self-consistent historical report must not be altered by a 10x post-split shares_hint
    sheet = gpw_importer.Sheet(
        values={
            "assets": (500_000_000.0, 450_000_000.0),
            "net_profit": (10_000_000.0, 8_000_000.0),
            "shares_weighted": (1_000_000.0, 1_000_000.0),
            "eps_basic": (10.0, 8.0),
        }
    )
    gpw_importer._check_scale(sheet, shares_hint=10_000_000.0)
    assert sheet.values["shares_weighted"][0] == pytest.approx(1_000_000.0)
    assert sheet.values["net_profit"][0] == pytest.approx(10_000_000.0)

    # Compacted month=* partitions are read by lake_candidates, share_hints, and listed_gpw
    d = date(2025, 4, 15)
    lake.append_partition(
        tmp_path,
        "bronze",
        "reports",
        d,
        pl.DataFrame(
            {
                "site": ["gpw"],
                "geru_id": [12345],
                "isin": ["PLCOMP000001"],
                "report_number": ["/2025"],
                "published_at": [_utc(d, 10)],
            }
        ),
    )
    lake.append_partition(
        tmp_path,
        "bronze",
        indicators.TABLE,
        d,
        pl.DataFrame({"isin": ["PLCOMP000001"], "shares": [2_500_000], "trade_date": [d]}),
    )
    lake.append_partition(
        tmp_path,
        "bronze",
        "prices_gpw",
        d,
        pl.DataFrame({"isin": ["PLCOMP000001"], "name": ["COMP"], "trade_date": [d]}),
    )
    for tbl in ("reports", indicators.TABLE, "prices_gpw"):
        lake.compact_month(tmp_path, "bronze", tbl, d)
    assert [c.geru_id for c in gpw_importer.lake_candidates(tmp_path, date(2025, 1, 1))] == [12345]
    assert gpw_importer.share_hints(tmp_path) == {"PLCOMP000001": 2_500_000.0}
    assert esef_bankier.listed_gpw(tmp_path) == [esef_bankier.Company("PLCOMP000001", "COMP")]


# ----------------------------------------------------------- forms, ownership, lake, ta, export


def test_forms_summarise_ignores_unpriced_volume_and_mixed_currency() -> None:
    f = forms.Form(
        lang="pl",
        person="Jan Nowak",
        transactions=[
            forms.Transaction(
                instrument="Akcje", isin="PLA", side="buy", volume=100.0, price=10.0, currency="PLN"
            ),
            forms.Transaction(
                instrument="Akcje", isin="PLA", side="buy", volume=100.0, price=None, currency="PLN"
            ),
            forms.Transaction(
                instrument="Akcje", isin="PLA", side="buy", volume=50.0, price=5.0, currency="EUR"
            ),
        ],
    )
    s = forms.summarise([f], "PLA")
    assert s["form_volume"] == pytest.approx(250.0)
    assert s["form_value"] == pytest.approx(1000.0)  # PLN only, not PLN + EUR
    assert s["form_avg_price"] == pytest.approx(10.0)  # divided by priced PLN volume (100), not 200


def test_ownership_register_clears_stale_sub5_stake_on_attachment_only_reentry() -> None:
    base = {
        "isin": "PLA",
        "source": "notice",
        "holder": "Fundusz X",
        "holder_key": "fundu x",
        "pct_before": None,
        "notes": None,
    }
    obs = pl.DataFrame(
        [
            base
            | {
                "report_id": "1",
                "published": date(2025, 1, 10),
                "pct_after": 4.5,
                "direction": "down",
                "threshold": 5.0,
            },
            base
            | {
                "report_id": "2",
                "published": date(2025, 6, 10),
                "pct_after": None,
                "direction": "up",
                "threshold": 5.0,
            },
        ],
        schema=ownership.OBS_SCHEMA,
    )
    reg = ownership.register(obs, date(2025, 7, 1))
    assert reg.height == 1
    assert reg["pct"][0] is None and reg["pct_as_of"][0] is None


def test_lake_compact_month_merges_late_daily_partition_into_existing_month(tmp_path: Path) -> None:
    d1, d2 = date(2025, 3, 10), date(2025, 3, 12)
    lake.append_partition(tmp_path, "bronze", "t", d1, pl.DataFrame({"id": [1]}))
    assert lake.compact_month(tmp_path, "bronze", "t", d1) is not None
    # Late arrival for another day in the same already-compacted month
    lake.append_partition(tmp_path, "bronze", "t", d2, pl.DataFrame({"id": [2]}))
    assert lake.compact_month(tmp_path, "bronze", "t", d2) is not None
    assert not list((tmp_path / "bronze" / "t").glob("date=*"))
    df = lake.read_table(tmp_path, "bronze", "t")
    assert df is not None and sorted(df["id"].to_list()) == [1, 2]


def test_ta_atr_empty_and_adx_exact_2n_length() -> None:
    empty = np.array([], dtype=np.float64)
    assert len(ta.atr(empty, empty, empty, 14)) == 0
    c = np.arange(1.0, 29.0)  # exactly 2 * 14 = 28 sessions
    adx, pdi, mdi = ta.adx(c + 0.5, c - 0.5, c, 14)
    assert adx[-1] == pytest.approx(100.0) and pdi[14] > 0 and mdi[14] == 0.0


def test_stock_export_market_summary_respects_holes_and_setups_segment_breaks() -> None:
    cal = [date(2024, 1, 2) + timedelta(days=i) for i in range(4)]
    seg = np.array([0, 0, 1, 1], dtype=np.int64)
    tool = stock_export.ToolData(day=cal[-1], staging=Path("."))
    wig = np.array([100.0, 102.0, 200.0, 202.0])
    reg = np.full(4, 0.1)
    # At index 2 (first session after hole), 1-day return across the hole must be None
    wig_at_2 = stock_export._market_summary(tool, cal[:3], {"WIG": wig[:3]}, reg[:3], seg[:3])
    assert wig_at_2["indices"][0]["r1"] is None
    summary = stock_export._market_summary(tool, cal, {"WIG": wig}, reg, seg)
    assert summary["indices"][0]["r1"] == pytest.approx(202.0 / 200.0 - 1)
    assert summary["indices"][0]["r20"] is None

    # Setups segment breaks on quarantined day and stock suspension > MAX_STOCK_GAP
    sseg = setups._stock_segments(
        [cal[0], cal[1], cal[2], cal[3]],
        dict.fromkeys(cal, 0),
        cal_pos={cal[0]: 0, cal[1]: 1, cal[2]: 15, cal[3]: 16},
        quarantined=np.array([False, True, False, False]),
    )
    assert sseg.tolist() == [0, 1, 2, 2]


# ------------------------------------------------------------ Stock of the Week audit fixes


def test_basket_sector_cap_limits_single_sector_and_falls_back_gracefully() -> None:
    stocks = np.arange(30)
    expected = np.linspace(0.10, -0.05, 30)
    # Top 10 stocks are all "Finanse", next 20 are spread across 5 other sectors
    sectors = tuple(["Finanse"] * 10 + [f"Sec{i % 5}" for i in range(20)])
    chosen = basket.choose({}, stocks, expected, sectors=sectors)
    assert len(chosen) == basket.N
    fin_count = sum(1 for s in chosen if sectors[s] == "Finanse")
    assert fin_count == basket.MAX_PER_SECTOR
    # Graceful fallback when only 1 sector exists: still stays fully invested at N names
    all_fin = tuple(["Finanse"] * 30)
    assert len(basket.choose({}, stocks, expected, sectors=all_fin)) == basket.N


def test_pick_features_eligible_survives_single_day_gap_and_drawdown_includes_first_day() -> None:
    cal = sessions(280, start=date(2024, 1, 2))
    # Drop one single session in the middle (1-day scraper glitch, NOT a multi-week hole)
    cal_glitched = [d for i, d in enumerate(cal) if i != 150]
    bench = pl.DataFrame(
        {
            "trade_date": cal_glitched,
            "wig_ret": [0.0] * len(cal_glitched),
            "known_at": [_utc(d, 17) for d in cal_glitched],
        }
    )
    # Stock drops -20% on the first session of the 252-day window
    t_test = len(cal_glitched) - 1  # 278; first return in window is 278 - 252 + 1 = 27
    first_in_win = t_test - pick_features.YEAR + 1
    rets = [0.0] * len(cal_glitched)
    rets[first_in_win] = -0.20
    acl = np.cumprod([1.0 + r for r in rets]) * 100.0
    prices = pl.DataFrame(
        {
            "isin": ["PLA"] * len(cal_glitched),
            "trade_date": cal_glitched,
            "ticker": ["AAA"] * len(cal_glitched),
            "close": acl.tolist(),
            "adj_close": acl.tolist(),
            "adj_ret": [None if i == 0 else rets[i] for i in range(len(cal_glitched))],
            "value_pln": [500_000.0] * len(cal_glitched),
            "ca": [0] * len(cal_glitched),
            "quarantined": [False] * len(cal_glitched),
            "known_at": [_utc(d, 17) for d in cal_glitched],
        }
    )
    empty_ev = pl.DataFrame(
        schema={
            "isin": pl.String,
            "event_date": pl.Date,
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
            "known_at": pl.Datetime("us", "UTC"),
        }
    )
    panel = pick_features.build_panel(
        pick_features.cut_inputs(prices, bench, empty_ev, _utc(cal_glitched[-1], 23))
    )
    # Single-day glitch must NOT wipe out eligibility for the whole year
    assert bool(pick_features.eligible(panel, t_test)[0]) is True
    raw = pick_features.raw_features(panel, t_test)
    dd_col = pick_features.ALL_FEATURES.index("drawdown")
    # Drawdown must capture the -20% drop on the first session of the window (log(1/0.8) ≈ 0.223)
    assert raw[0, dd_col] == pytest.approx(-math.log(0.80), abs=1e-6)


def test_forward_excess_bridges_single_stock_halt() -> None:
    cal = sessions(40, start=date(2024, 1, 2))
    bench = pl.DataFrame(
        {"trade_date": cal, "wig_ret": [0.0] * len(cal), "known_at": [_utc(d, 17) for d in cal]}
    )
    # Stock A is halted on session 10 (no row on session 10) and reopens +10% on session 11
    rows = []
    for j, d in enumerate(cal):
        if j == 10:
            continue
        c = 10.0 if j < 10 else 11.0
        rows.append(
            {
                "isin": "PLA",
                "trade_date": d,
                "ticker": "AAA",
                "close": c,
                "adj_close": c,
                "adj_ret": 0.0 if j not in (0, 11) else None,
                "value_pln": 500_000.0,
                "ca": 0,
                "quarantined": False,
                "known_at": _utc(d, 17),
            }
        )
    empty_ev = pl.DataFrame(
        schema={
            "isin": pl.String,
            "event_date": pl.Date,
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
            "known_at": pl.Datetime("us", "UTC"),
        }
    )
    panel = pick_features.build_panel(
        pick_features.cut_inputs(pl.DataFrame(rows), bench, empty_ev, _utc(cal[-1], 23))
    )
    fwd = pick_features.forward_excess(panel, 5, h=20)
    assert fwd[0] == pytest.approx(0.10, abs=1e-6)


def test_run_pick_records_monday_basket_and_freezes_midweek_without_crashing(
    tmp_path: Path,
) -> None:
    """Regression for ``record_basket(...) or basket_live`` DataFrame truthiness crash."""
    import duckdb

    from tests.unit.test_pick import market

    prices, bench, _, cal = market(n_stocks=25, n_sessions=620, drift=0.0015, seed=71)
    mondays = [
        d for k, d in enumerate(cal) if k and d.isocalendar()[:2] != cal[k - 1].isocalendar()[:2]
    ]
    monday = mondays[-2]
    mon_i = cal.index(monday)
    tuesday = cal[mon_i + 1]

    work = tmp_path / "work"
    (work / "gold").mkdir(parents=True)
    data = tmp_path / "data"
    db = work / "undercurrent.duckdb"
    con = duckdb.connect(str(db))
    try:
        px_df = prices.with_columns(
            pl.col("close").alias("adj_close"),
            pl.lit("GPW").alias("market"),
            pl.lit(None, dtype=pl.String).alias("factor_source"),
            pl.lit(False).alias("quarantined"),
        )
        con.register("px_df", px_df)
        con.execute("create table adjusted_prices as select * from px_df")
        con.register("b_df", bench)
        con.execute("create table benchmark_returns as select trade_date, wig_ret from b_df")
        con.execute("create table benchmark as select trade_date, known_at from b_df")
        con.execute(
            "create table events (isin varchar, event_date date, signal_type varchar, "
            "subtype varchar, insider_side varchar, insider_value double, known_at timestamptz)"
        )
    finally:
        con.close()

    # Monday: records live basket & writes pick_summary.parquet (used to raise TypeError)
    out_mon = pick.run_pick(db, work, data, monday)
    assert out_mon.exists()
    mon_basket = pl.read_parquet(work / "gold" / "pick_basket.parquet")
    assert mon_basket.height == basket.N
    mon_sum = pl.read_parquet(out_mon).row(0, named=True)
    assert mon_sum["headline_live"] is True and mon_sum["headline_since"] == monday

    # Tuesday: must NOT crash on existing basket_live DataFrame AND must freeze Monday's basket
    out_tue = pick.run_pick(db, work, data, tuesday)
    assert out_tue.exists()
    tue_basket = pl.read_parquet(work / "gold" / "pick_basket.parquet")
    assert tue_basket["isin"].to_list() == mon_basket["isin"].to_list()
    tue_sum = pl.read_parquet(out_tue).row(0, named=True)
    assert tue_sum["headline_isin"] == mon_sum["headline_isin"]
    assert tue_sum["headline_live"] is True and tue_sum["headline_since"] == monday


def test_pipeline_run_pick_clears_stale_files_and_template_reports_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    from undercurrent import pick, pipeline, publish

    work = tmp_path / "work"
    gold = work / "gold"
    gold.mkdir(parents=True)
    stale = gold / "pick_summary.parquet"
    stale.write_bytes(b"stale")
    res = pipeline.RunResult(
        run_date=date(2026, 11, 24),
        started_at=datetime(2026, 11, 24, 18, tzinfo=UTC),
    )

    def _boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(pick, "run_pick", _boom)
    pipeline._run_pick(work, tmp_path / "data", tmp_path / "db.duckdb", date(2026, 11, 24), res)
    assert not stale.exists()
    assert any("stock of the week not computed (RuntimeError)" in n for n in res.notes)

    ctx = publish.SiteContext(
        day=date(2026, 11, 24),
        generated_at=datetime(2026, 11, 24, 18, tzinfo=UTC),
        run={},
        counts={},
        worth=[],
        feed=[],
        stats={},
        summary={},
        events=[],
        runs=[],
        coverage={},
        health="ok",
        site_url="",
        pick=None,
    )
    html_en = (
        publish._env("en")
        .get_template("pick.html")
        .render(ctx=ctx, root="", assets="", other_lang_url="", other_lang="pl", page="pick")
    )
    assert "could not be computed" in html_en
    assert "pipeline.html" in html_en
    assert "Not enough continuous price history" not in html_en


def test_publish_pick_why_uses_empirical_percentile_for_sparse_features(tmp_path: Path) -> None:
    import duckdb

    from undercurrent import publish, transform

    work = tmp_path / "work"
    gold = work / "gold"
    gold.mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    day = date(2026, 11, 23)

    # Empty DuckDB prices table so _series / _spark_series run cleanly
    con = duckdb.connect(str(transform.duckdb_path(work)))
    try:
        con.execute(
            "create table adjusted_prices (isin varchar, trade_date date, adj_ret double, "
            "close double, adj_close double, quarantined boolean)"
        )
        con.execute("create table benchmark_returns (trade_date date, wig_ret double)")
    finally:
        con.close()

    pl.DataFrame(
        [
            {
                "as_of": day,
                "ready": True,
                "headline_isin": "PL0",
                "headline_ticker": "AAA",
                "headline_live": True,
                "headline_since": day,
                "headline_source": "basket",
                "variant": "state_all",
                "weeks": 100,
                "ic_mean": 0.05,
                "ic_t": 2.5,
                "sharpe": 0.8,
                "dsr": 0.9,
                "hit_rate": 0.55,
                "net_total": 0.25,
                "turnover": 0.1,
                "baseline_net": 0.10,
                "baseline_sharpe": 0.4,
                "verdict": "holds_up",
                "reason": None,
            }
        ]
    ).write_parquet(gold / "pick_summary.parquet")
    # 10 stocks: 9 have insider_buys = 0.0, 1 has 1.0 -> empirical share strictly below 0.0 is 0%
    pl.DataFrame(
        {
            "isin": [f"PL{i}" for i in range(10)],
            "ticker": [f"T{i}" for i in range(10)],
            "rank": list(range(1, 11)),
            "expected": [0.02 - i * 0.001 for i in range(10)],
            "cost": [0.005] * 10,
            "band_lo": [-0.02] * 10,
            "band_hi": [0.04] * 10,
            "f_insider_buys": [0.0] * 9 + [1.0],
            "c_insider_buys": [-0.002] * 9 + [0.018],
            "f_mom12": [float(10 - i) for i in range(10)],
            "c_mom12": [0.01] * 10,
        }
    ).write_parquet(gold / "pick_scores.parquet")
    pl.DataFrame(
        [
            {"feature": "insider_buys", "weight": 0.01, "penalty": 10.0, "intercept": 0.0},
            {"feature": "mom12", "weight": 0.01, "penalty": 10.0, "intercept": 0.0},
        ]
    ).write_parquet(gold / "pick_model.parquet")
    pl.DataFrame(
        schema={
            "day": pl.Date,
            "net": pl.Float64,
            "momentum_net": pl.Float64,
            "ic": pl.Float64,
        }
    ).write_parquet(gold / "pick_backtest.parquet")
    reports = pl.DataFrame(
        schema={
            "report_id": pl.String,
            "isin": pl.String,
            "issuer_name": pl.String,
            "published_at_local": pl.Datetime,
            "pub_date": pl.Date,
            "known_at": pl.Datetime("us", "UTC"),
            "signal_type": pl.String,
            "subtype": pl.String,
            "insider_side": pl.String,
        }
    )

    out = publish._pick_context(work, data, day, reports, {}, [])
    assert out is not None and out["pick"] is not None
    why = {w["feature"]: w for w in out["pick"]["why"]}
    assert why["insider_buys"]["above"] == 0
    assert why["mom12"]["above"] == 90
