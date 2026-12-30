"""Unit and native parity tests for Blood quant FFI and static site auditor."""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from undercurrent import beta, quant_native, site_audit, study, vol


def _synthetic_returns(n_stocks: int = 3, t_n: int = 420) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(42)
    ret = rng.normal(0.0, 0.018, size=(n_stocks, t_n)).astype(np.float64)
    # Add volatility clustering spikes and a few missing sessions
    ret[:, 120:140] *= 3.0
    ret[0, 50] = np.nan
    ret[1, 300] = np.nan
    ret[2, :220] = np.nan  # shorter than MIN_FIT -> tests EWMA / unfitted path
    seg = np.zeros(t_n, dtype=np.int64)
    seg[260:] = 1
    return ret, seg


def _synthetic_rv(ret: np.ndarray) -> np.ndarray:
    rng = np.random.default_rng(123)
    noise = rng.uniform(0.6, 1.4, size=ret.shape)
    rv = np.where(np.isfinite(ret), (ret**2) * noise + 1e-5, np.nan)
    rv[0, 10] = np.nan
    return np.asarray(rv, dtype=np.float64)


def _write_valid_site(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        "<!doctype html><html><head><title>Undercurrent</title>"
        '<meta name="description" content="GPW radar"></head>'
        '<body><a href="owners.html#holder-nn">Owners</a>'
        '<a href="screener.html#preset=cheap">Screener</a></body></html>',
        encoding="utf-8",
    )
    (root / "owners.html").write_text(
        "<!doctype html><html><head><title>Owners</title>"
        '<meta name="description" content="Shareholders"></head>'
        '<body><section id="holder-nn">NN</section></body></html>',
        encoding="utf-8",
    )
    (root / "screener.html").write_text(
        "<!doctype html><html><head><title>Screener</title>"
        '<meta name="description" content="Valuation screener"></head>'
        "<body>Screener</body></html>",
        encoding="utf-8",
    )
    (root / "404.html").write_text(
        "<!doctype html><html><head><title>404</title>"
        '<meta name="description" content="Not found"></head>'
        '<body><a href="/undercurrent/index.html">Home</a></body></html>',
        encoding="utf-8",
    )
    (root / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    (root / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://example.com/undercurrent/index.html</loc></url>"
        "</urlset>\n",
        encoding="utf-8",
    )
    (root / "feed.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        "<title>Undercurrent</title>"
        "</feed>\n",
        encoding="utf-8",
    )
    (root / "calendar.ics").write_bytes(
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Undercurrent//PL\r\nEND:VCALENDAR\r\n"
    )
    (root / "data.json").write_text(json.dumps({"ok": True, "val": 1.25}), encoding="utf-8")


def test_quant_native_fallback_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNDERCURRENT_QUANT_LIB", "/nonexistent/libuc_quant.so")
    assert not quant_native.is_available()

    ret, seg = _synthetic_returns()
    rv = _synthetic_rv(ret)
    lo, hi, filter_hi = 0, 320, 420

    prm_fb, h_fb = quant_native.garch_fit_filter(ret, seg, lo, hi, filter_hi, vol.VAR_FLOOR, rv)
    prm_ref = vol.fit_garch(ret, seg, lo, hi, vol.VAR_FLOOR, rv)
    h_ref = vol._garch_path(ret, seg, prm_ref, lo, filter_hi, vol.VAR_FLOOR, rv)
    np.testing.assert_allclose(prm_fb.alpha, prm_ref.alpha, rtol=0, atol=0, equal_nan=True)
    np.testing.assert_allclose(prm_fb.beta, prm_ref.beta, rtol=0, atol=0, equal_nan=True)
    np.testing.assert_allclose(h_fb, h_ref, rtol=0, atol=0, equal_nan=True)

    ew_fb = quant_native.ewma_filter(ret, seg, vol.VAR_FLOOR)
    ew_ref = vol.ewma_path(ret, seg, vol.VAR_FLOOR)
    np.testing.assert_allclose(ew_fb, ew_ref, rtol=0, atol=0, equal_nan=True)

    rng = np.random.default_rng(7)
    t_n = ret.shape[1]
    factors = rng.normal(0.0, 0.01, size=(t_n, 2)).astype(np.float64)
    factor_h = np.full((t_n, 2), 1e-4, dtype=np.float64)
    h_pred = np.full_like(ret, 4e-4)
    b_fb, v_fb, s_fb, ll_fb = quant_native.kalman_run(
        ret, h_pred, factors, factor_h, seg, 0.005, 5.0, 0.15, 0, t_n
    )
    corr = np.array([[1.0, 0.15], [0.15, 1.0]], dtype=np.float64)
    b_ref, v_ref, s_ref, ll_ref, _ = beta._run(
        ret, h_pred, factors, factor_h, seg, np.array([0.005]), 5.0, 0, t_n, corr=corr
    )
    np.testing.assert_allclose(b_fb, b_ref[:, 0], rtol=0, atol=0, equal_nan=True)
    np.testing.assert_allclose(v_fb, v_ref[:, 0], rtol=0, atol=0, equal_nan=True)
    np.testing.assert_allclose(s_fb, s_ref[:, 0], rtol=0, atol=0, equal_nan=True)
    assert ll_fb == pytest.approx(float(ll_ref[0]), abs=0.0)

    vals = rng.normal(0.02, 0.04, size=60).astype(np.float64)
    g1 = [f"S{i % 10}" for i in range(60)]
    g2 = [f"2026-{(i % 6) + 1:02d}" for i in range(60)]
    ci_fb = quant_native.bootstrap_ci(vals, g1, "fallback-key", groups2=g2)
    ci_ref = study.bootstrap_ci_clustered(vals, g1, "fallback-key", groups2=g2)
    assert ci_fb == ci_ref


@pytest.mark.skipif(
    not os.environ.get("UNDERCURRENT_QUANT_LIB") or not quant_native.is_available(),
    reason="UNDERCURRENT_QUANT_LIB not set or unavailable",
)
def test_quant_native_parity_with_python() -> None:
    ret, seg = _synthetic_returns()
    rv = _synthetic_rv(ret)
    lo, hi, filter_hi = 0, 320, 420

    # Plain GARCH(1,1)
    prm_nat, h_nat = quant_native.garch_fit_filter(ret, seg, lo, hi, filter_hi, vol.VAR_FLOOR)
    prm_ref = vol.fit_garch(ret, seg, lo, hi, vol.VAR_FLOOR)
    h_ref = vol._garch_path(ret, seg, prm_ref, lo, filter_hi, vol.VAR_FLOOR)
    np.testing.assert_allclose(prm_nat.alpha, prm_ref.alpha, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(prm_nat.beta, prm_ref.beta, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(prm_nat.target, prm_ref.target, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(h_nat, h_ref, atol=1e-12, equal_nan=True)

    # GARCH-X with range variance
    prm_x_nat, h_x_nat = quant_native.garch_fit_filter(
        ret, seg, lo, hi, filter_hi, vol.VAR_FLOOR, rv
    )
    prm_x_ref = vol.fit_garch(ret, seg, lo, hi, vol.VAR_FLOOR, rv)
    h_x_ref = vol._garch_path(ret, seg, prm_x_ref, lo, filter_hi, vol.VAR_FLOOR, rv)
    np.testing.assert_allclose(prm_x_nat.alpha, prm_x_ref.alpha, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(prm_x_nat.beta, prm_x_ref.beta, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(prm_x_nat.weight, prm_x_ref.weight, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(prm_x_nat.rv_scale, prm_x_ref.rv_scale, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(h_x_nat, h_x_ref, atol=1e-12, equal_nan=True)

    # EWMA
    ew_nat = quant_native.ewma_filter(ret, seg, vol.VAR_FLOOR)
    ew_ref = vol.ewma_path(ret, seg, vol.VAR_FLOOR)
    np.testing.assert_allclose(ew_nat, ew_ref, atol=1e-12, equal_nan=True)

    # Kalman 2-factor filter
    rng = np.random.default_rng(7)
    t_n = ret.shape[1]
    factors = rng.normal(0.0, 0.01, size=(t_n, 2)).astype(np.float64)
    factor_h = np.column_stack(
        [np.full(t_n, 1.4e-4, dtype=np.float64), np.full(t_n, 6e-6, dtype=np.float64)]
    )
    h_pred = np.where(np.isfinite(ret), 4e-4, np.nan)
    b_nat, v_nat, s_nat, ll_nat = quant_native.kalman_run(
        ret, h_pred, factors, factor_h, seg, 0.005, 5.0, -0.2, 0, t_n
    )
    corr = np.array([[1.0, -0.2], [-0.2, 1.0]], dtype=np.float64)
    b_ref, v_ref, s_ref, ll_ref, _ = beta._run(
        ret, h_pred, factors, factor_h, seg, np.array([0.005]), 5.0, 0, t_n, corr=corr
    )
    np.testing.assert_allclose(b_nat, b_ref[:, 0], atol=1e-9, equal_nan=True)
    np.testing.assert_allclose(v_nat, v_ref[:, 0], atol=1e-9, equal_nan=True)
    np.testing.assert_allclose(s_nat, s_ref[:, 0], atol=1e-9, equal_nan=True)
    assert ll_nat == pytest.approx(float(ll_ref[0]), abs=1e-9)

    # Bootstrap CI (different PRNG stream -> statistical bounds match)
    vals = rng.normal(0.025, 0.03, size=80).astype(np.float64)
    g1 = [f"S{i % 16}" for i in range(80)]
    g2 = [f"2026-{(i % 8) + 1:02d}" for i in range(80)]
    lo_n, hi_n = quant_native.bootstrap_ci(vals, g1, "parity-key", groups2=g2, draws=4000)
    lo_r, hi_r = study.bootstrap_ci_clustered(vals, g1, "parity-key", groups2=g2)
    mean = float(vals.mean())
    assert lo_n <= mean <= hi_n
    assert lo_n == pytest.approx(lo_r, abs=0.01)
    assert hi_n == pytest.approx(hi_r, abs=0.01)


def test_site_audit_fallback_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNDERCURRENT_AUDIT_BIN", "/nonexistent/uc-audit")
    assert site_audit.find_binary() is None

    with pytest.raises(FileNotFoundError):
        site_audit.audit_site(tmp_path, require_native=True)

    clean = tmp_path / "clean"
    _write_valid_site(clean)
    rep = site_audit.audit_site(clean)
    assert rep["engine"] == "python-fallback"
    assert rep["ok"] is True
    assert rep["errors"] == 0

    bad = tmp_path / "bad"
    _write_valid_site(bad)
    (bad / "index.html").write_text(
        "<!doctype html><html><head><title>Bad</title>"
        '<meta name="description" content="Bad">'
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">'
        "</head><body>bad</body></html>",
        encoding="utf-8",
    )
    (bad / "bad.json").write_text('{"x": NaN}', encoding="utf-8")
    (bad / "calendar.ics").write_bytes(b"BEGIN:VCALENDAR\nEND:VCALENDAR\n")
    bad_rep = site_audit.audit_site(bad)
    codes = {f["code"] for f in bad_rep["findings"]}
    assert "external_asset" in codes
    assert "json_nonfinite" in codes
    assert "ics_crlf" in codes
    assert bad_rep["errors"] >= 3


@pytest.mark.skipif(
    not os.environ.get("UNDERCURRENT_AUDIT_BIN") or site_audit.find_binary() is None,
    reason="UNDERCURRENT_AUDIT_BIN not set or unavailable",
)
def test_site_audit_native_binary(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    _write_valid_site(clean)
    rep = site_audit.audit_site(clean, base_path="/undercurrent/", require_native=True)
    assert rep["engine"] == "blood"
    assert rep["ok"] is True
    assert rep["errors"] == 0

    bad = tmp_path / "bad"
    _write_valid_site(bad)
    (bad / "index.html").write_text(
        "<!doctype html><html><head><title>Bad</title>"
        '<meta name="description" content="Bad">'
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">'
        '</head><body><a href="missing.html">Broken</a>'
        '<a href="owners.html#nope">Bad anchor</a></body></html>',
        encoding="utf-8",
    )
    (bad / "bad.json").write_text('{"x": NaN}', encoding="utf-8")
    bad_rep = site_audit.audit_site(bad, base_path="/undercurrent/", require_native=True)
    codes = {f["code"] for f in bad_rep["findings"]}
    assert bad_rep["ok"] is False
    assert "broken_link" in codes
    assert "broken_anchor" in codes
    assert "external_asset" in codes
    assert "json_nonfinite" in codes
