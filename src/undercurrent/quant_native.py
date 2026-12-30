"""Optional native Blood ``uc_quant`` FFI bridge with 100% graceful Python fallback.

Discovers ``libuc_quant.so`` (or ``.dylib`` on macOS) via ``UNDERCURRENT_QUANT_LIB`` or
``<repo>/blood/build/libuc_quant.{so,dylib}``. When absent or unloadable on the current
platform, every public function transparently delegates to the pure-Python/NumPy reference
implementations in :mod:`undercurrent.vol`, :mod:`undercurrent.beta`, and
:mod:`undercurrent.study`.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from undercurrent import beta, study, vol

FloatArray = npt.NDArray[np.float64]
IntArray = npt.NDArray[np.int64]

_LIB_CACHE: dict[str, ctypes.CDLL | None] = {}
_C_DOUBLE_P = ctypes.POINTER(ctypes.c_double)
_C_INT64_P = ctypes.POINTER(ctypes.c_int64)


def _repo_root() -> Path:
    """Return the repository root inferred from this module's path."""
    return Path(__file__).resolve().parents[2]


def find_library() -> Path | None:
    """Locate the compiled Blood ``uc_quant`` shared library, if available."""
    env_lib = os.environ.get("UNDERCURRENT_QUANT_LIB")
    if env_lib:
        candidate = Path(env_lib)
        return candidate if candidate.is_file() else None
    build_dir = _repo_root() / "blood" / "build"
    names = (
        ("libuc_quant.dylib", "libuc_quant.so")
        if sys.platform == "darwin"
        else ("libuc_quant.so", "libuc_quant.dylib")
    )
    for name in names:
        candidate = build_dir / name
        if candidate.is_file():
            return candidate
    return None


def _configure_cdll(lib: ctypes.CDLL) -> ctypes.CDLL:
    """Bind exact C ABI ``argtypes`` and ``restype`` matching ``uc_quant.h``."""
    lib.uc_garch_fit_filter.argtypes = [
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_INT64_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        ctypes.c_int32,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.c_double,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
    ]
    lib.uc_garch_fit_filter.restype = ctypes.c_int32

    lib.uc_ewma_filter.argtypes = [
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_INT64_P,
        ctypes.c_size_t,
        ctypes.c_double,
        _C_DOUBLE_P,
        ctypes.c_size_t,
    ]
    lib.uc_ewma_filter.restype = ctypes.c_int32

    lib.uc_kalman_run.argtypes = [
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_INT64_P,
        ctypes.c_size_t,
        ctypes.c_double,
        ctypes.c_double,
        ctypes.c_double,
        ctypes.c_uint64,
        ctypes.c_uint64,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_DOUBLE_P,
    ]
    lib.uc_kalman_run.restype = ctypes.c_int32

    lib.uc_bootstrap_ci.argtypes = [
        _C_DOUBLE_P,
        ctypes.c_size_t,
        _C_INT64_P,
        ctypes.c_size_t,
        ctypes.c_uint64,
        _C_INT64_P,
        ctypes.c_size_t,
        ctypes.c_uint64,
        ctypes.c_int32,
        ctypes.c_uint64,
        ctypes.c_double,
        ctypes.c_uint64,
        _C_DOUBLE_P,
        ctypes.c_size_t,
    ]
    lib.uc_bootstrap_ci.restype = ctypes.c_int32

    if hasattr(lib, "blood_last_trap_code"):
        lib.blood_last_trap_code.argtypes = []
        lib.blood_last_trap_code.restype = ctypes.c_int32
    if hasattr(lib, "blood_last_trap_msg"):
        lib.blood_last_trap_msg.argtypes = []
        lib.blood_last_trap_msg.restype = ctypes.c_char_p
    return lib


def _load_library() -> ctypes.CDLL | None:
    """Lazily load and cache the Blood ``uc_quant`` library, returning ``None`` on failure."""
    path = find_library()
    if path is None:
        return None
    key = str(path.resolve())
    if key in _LIB_CACHE:
        return _LIB_CACHE[key]
    try:
        lib = _configure_cdll(ctypes.CDLL(key))
    except (OSError, AttributeError):
        _LIB_CACHE[key] = None
        return None
    _LIB_CACHE[key] = lib
    return lib


def _check_call(lib: ctypes.CDLL, rc: int, fn_name: str) -> None:
    """Raise ``RuntimeError`` if a Blood FFI call trapped or returned an error status."""
    if hasattr(lib, "blood_last_trap_code"):
        trap = int(lib.blood_last_trap_code())
        if trap != 0:
            msg_bytes: bytes | None = None
            if hasattr(lib, "blood_last_trap_msg"):
                msg_bytes = lib.blood_last_trap_msg()
            detail = msg_bytes.decode("utf-8", errors="replace") if msg_bytes else "unknown trap"
            raise RuntimeError(f"{fn_name} trapped (code={trap}): {detail}")
    if rc != 0:
        raise RuntimeError(f"{fn_name} returned error code {rc}")


def _f64_ptr(arr: FloatArray) -> Any:
    """Return a ``double *`` pointer for ``arr``, or ``None`` (NULL) when empty."""
    return arr.ctypes.data_as(_C_DOUBLE_P) if arr.size > 0 else None


def _i64_ptr(arr: IntArray) -> Any:
    """Return an ``int64_t *`` pointer for ``arr``, or ``None`` (NULL) when empty."""
    return arr.ctypes.data_as(_C_INT64_P) if arr.size > 0 else None


def is_available() -> bool:
    """Return ``True`` if the native Blood ``uc_quant`` shared library is loaded."""
    return _load_library() is not None


def garch_fit_filter(
    ret: FloatArray,
    seg: IntArray,
    lo: int,
    hi: int,
    filter_hi: int,
    floor: float = vol.VAR_FLOOR,
    rv: FloatArray | None = None,
) -> tuple[vol.GarchParams, FloatArray]:
    """Fit GARCH(1,1) / GARCH-X parameters on ``[lo, hi)`` and filter ``[lo, filter_hi)``.

    Uses Blood ``uc_garch_fit_filter`` per stock when available and falls back to
    :func:`undercurrent.vol.fit_garch` and :func:`undercurrent.vol._garch_path`.
    """
    lib = _load_library()
    ret_c = np.ascontiguousarray(ret, dtype=np.float64)
    seg_c = np.ascontiguousarray(seg, dtype=np.int64)
    rv_c = np.ascontiguousarray(rv, dtype=np.float64) if rv is not None else None
    if lib is None:
        prm = vol.fit_garch(ret_c, seg_c, lo, hi, floor, rv_c)
        h_path = vol._garch_path(ret_c, seg_c, prm, lo, filter_hi, floor, rv_c)
        return prm, h_path

    if ret_c.ndim != 2 or seg_c.ndim != 1 or ret_c.shape[1] != seg_c.shape[0]:
        raise ValueError("ret must be (n_stocks, n_sessions) matching seg length")
    if rv_c is not None and rv_c.shape != ret_c.shape:
        raise ValueError("rv must match ret shape when provided")
    n, t_n = ret_c.shape
    if not (0 <= lo <= hi <= t_n and lo <= filter_hi <= t_n):
        raise ValueError("invalid lo/hi/filter_hi bounds")

    span = filter_hi - lo
    alpha = np.full(n, np.nan, dtype=np.float64)
    beta_arr = np.full(n, np.nan, dtype=np.float64)
    target = np.full(n, np.nan, dtype=np.float64)
    weight = np.full(n, np.nan, dtype=np.float64)
    rv_scale = np.full(n, np.nan, dtype=np.float64)
    h_out = np.full((n, span), np.nan, dtype=np.float64)
    params_buf = np.empty(6, dtype=np.float64)

    seg_ptr = _i64_ptr(seg_c)
    seg_len = ctypes.c_size_t(seg_c.shape[0])
    has_rv = 1 if rv_c is not None else 0
    for i in range(n):
        row = np.ascontiguousarray(ret_c[i], dtype=np.float64)
        rv_row = np.ascontiguousarray(rv_c[i], dtype=np.float64) if rv_c is not None else None
        out_row = np.empty(span, dtype=np.float64)
        rc = int(
            lib.uc_garch_fit_filter(
                _f64_ptr(row),
                ctypes.c_size_t(t_n),
                seg_ptr,
                seg_len,
                _f64_ptr(rv_row) if rv_row is not None else None,
                ctypes.c_size_t(t_n if rv_row is not None else 0),
                ctypes.c_int32(has_rv),
                ctypes.c_uint64(lo),
                ctypes.c_uint64(hi),
                ctypes.c_uint64(filter_hi),
                ctypes.c_double(floor),
                _f64_ptr(out_row),
                ctypes.c_size_t(span),
                _f64_ptr(params_buf),
                ctypes.c_size_t(6),
            )
        )
        _check_call(lib, rc, "uc_garch_fit_filter")
        h_out[i] = out_row
        if params_buf[0] != 0.0:
            alpha[i] = params_buf[1]
            beta_arr[i] = params_buf[2]
            target[i] = params_buf[3]
            weight[i] = params_buf[4]
            rv_scale[i] = params_buf[5]

    return vol.GarchParams(alpha, beta_arr, target, weight, rv_scale), h_out


def ewma_filter(
    ret: FloatArray,
    seg: IntArray,
    floor: float = vol.VAR_FLOOR,
) -> FloatArray:
    """Compute RiskMetrics EWMA variance forecasts across all stocks and sessions.

    Uses Blood ``uc_ewma_filter`` per stock when available and falls back to
    :func:`undercurrent.vol.ewma_path`.
    """
    lib = _load_library()
    ret_c = np.ascontiguousarray(ret, dtype=np.float64)
    seg_c = np.ascontiguousarray(seg, dtype=np.int64)
    if lib is None:
        return vol.ewma_path(ret_c, seg_c, floor)

    if ret_c.ndim != 2 or seg_c.ndim != 1 or ret_c.shape[1] != seg_c.shape[0]:
        raise ValueError("ret must be (n_stocks, n_sessions) matching seg length")
    n, t_n = ret_c.shape
    out = np.empty((n, t_n), dtype=np.float64)
    seg_ptr = _i64_ptr(seg_c)
    seg_len = ctypes.c_size_t(t_n)
    for i in range(n):
        row = np.ascontiguousarray(ret_c[i], dtype=np.float64)
        out_row = np.empty(t_n, dtype=np.float64)
        rc = int(
            lib.uc_ewma_filter(
                _f64_ptr(row),
                ctypes.c_size_t(t_n),
                seg_ptr,
                seg_len,
                ctypes.c_double(floor),
                _f64_ptr(out_row),
                ctypes.c_size_t(t_n),
            )
        )
        _check_call(lib, rc, "uc_ewma_filter")
        out[i] = out_row
    return out


def kalman_run(
    ret: FloatArray,
    h_pred: FloatArray,
    factors: FloatArray,
    factor_h_pred: FloatArray,
    seg: IntArray,
    q: float,
    ratio: float,
    corr01: float,
    lo: int,
    hi: int,
) -> tuple[FloatArray, FloatArray, FloatArray, float]:
    """Run the 2-factor Kalman beta filter on sessions ``[lo, hi)``.

    Uses Blood ``uc_kalman_run`` per stock when available and falls back to
    :func:`undercurrent.beta._run`. Returns ``(beta, resid, resid_var, log_likelihood)``.
    """
    lib = _load_library()
    ret_c = np.ascontiguousarray(ret, dtype=np.float64)
    h_c = np.ascontiguousarray(h_pred, dtype=np.float64)
    f_c = np.ascontiguousarray(factors, dtype=np.float64)
    hf_c = np.ascontiguousarray(factor_h_pred, dtype=np.float64)
    seg_c = np.ascontiguousarray(seg, dtype=np.int64)
    if lib is None:
        corr_mat = np.array([[1.0, corr01], [corr01, 1.0]], dtype=np.float64)
        b, v, s, ll, _ = beta._run(
            ret_c,
            h_c,
            f_c,
            hf_c,
            seg_c,
            np.array([q], dtype=np.float64),
            ratio,
            lo,
            hi,
            corr=corr_mat,
        )
        return b[:, 0], v[:, 0], s[:, 0], float(ll[0])

    if ret_c.ndim != 2 or h_c.shape != ret_c.shape:
        raise ValueError("ret and h_pred must share shape (n_stocks, n_sessions)")
    if f_c.ndim != 2 or f_c.shape[1] != 2 or hf_c.shape != f_c.shape:
        raise ValueError("factors and factor_h_pred must have shape (n_sessions, 2)")
    n, t_n = ret_c.shape
    if f_c.shape[0] != t_n or seg_c.shape != (t_n,):
        raise ValueError("factors, factor_h_pred, and seg must match n_sessions")
    if not (0 <= lo <= hi <= t_n):
        raise ValueError("invalid lo/hi bounds")

    span = hi - lo
    f0 = np.ascontiguousarray(f_c[:, 0], dtype=np.float64)
    f1 = np.ascontiguousarray(f_c[:, 1], dtype=np.float64)
    hf0 = np.ascontiguousarray(hf_c[:, 0], dtype=np.float64)
    hf1 = np.ascontiguousarray(hf_c[:, 1], dtype=np.float64)

    beta_out = np.empty((n, span, 2), dtype=np.float64)
    v_out = np.empty((n, span), dtype=np.float64)
    s_out = np.empty((n, span), dtype=np.float64)
    ll_total = 0.0
    ll_cell = ctypes.c_double(0.0)
    t_len = ctypes.c_size_t(t_n)
    span_len = ctypes.c_size_t(span)

    for i in range(n):
        ret_row = np.ascontiguousarray(ret_c[i], dtype=np.float64)
        h_row = np.ascontiguousarray(h_c[i], dtype=np.float64)
        b0 = np.empty(span, dtype=np.float64)
        b1 = np.empty(span, dtype=np.float64)
        v_row = np.empty(span, dtype=np.float64)
        s_row = np.empty(span, dtype=np.float64)
        ll_cell.value = 0.0
        rc = int(
            lib.uc_kalman_run(
                _f64_ptr(ret_row),
                t_len,
                _f64_ptr(h_row),
                t_len,
                _f64_ptr(f0),
                t_len,
                _f64_ptr(f1),
                t_len,
                _f64_ptr(hf0),
                t_len,
                _f64_ptr(hf1),
                t_len,
                _i64_ptr(seg_c),
                t_len,
                ctypes.c_double(q),
                ctypes.c_double(ratio),
                ctypes.c_double(corr01),
                ctypes.c_uint64(lo),
                ctypes.c_uint64(hi),
                _f64_ptr(b0),
                span_len,
                _f64_ptr(b1),
                span_len,
                _f64_ptr(v_row),
                span_len,
                _f64_ptr(s_row),
                span_len,
                ctypes.byref(ll_cell),
            )
        )
        _check_call(lib, rc, "uc_kalman_run")
        beta_out[i, :, 0] = b0
        beta_out[i, :, 1] = b1
        v_out[i] = v_row
        s_out[i] = s_row
        ll_total += float(ll_cell.value)

    return beta_out, v_out, s_out, ll_total


def bootstrap_ci(
    values: FloatArray,
    groups: list[str],
    key: str,
    alpha: float = 0.05,
    groups2: list[str] | None = None,
    draws: int = study.BOOTSTRAP_DRAWS,
) -> tuple[float, float]:
    """Compute a one- or two-way clustered percentile bootstrap confidence interval.

    Uses Blood ``uc_bootstrap_ci`` when available and falls back to
    :func:`undercurrent.study.bootstrap_ci_clustered`.
    """
    lib = _load_library()
    vals = np.ascontiguousarray(values, dtype=np.float64)
    if lib is None:
        return study.bootstrap_ci_clustered(vals, groups, key, alpha, groups2)

    if vals.ndim != 1 or len(groups) != vals.shape[0]:
        raise ValueError("values and groups must be 1-D with matching lengths")
    if groups2 is not None and len(groups2) != vals.shape[0]:
        raise ValueError("groups2 must match values length")

    g1, n_g1 = study._codes(groups)
    g1_c = np.ascontiguousarray(g1, dtype=np.int64)
    if groups2 is not None:
        g2, n_g2 = study._codes(groups2)
        g2_c: IntArray | None = np.ascontiguousarray(g2, dtype=np.int64)
        use_g2 = 1
    else:
        g2_c = None
        n_g2 = 0
        use_g2 = 0

    out_stats = np.empty(3, dtype=np.float64)
    seed = int(study._seed(key)) & ((1 << 64) - 1)
    rc = int(
        lib.uc_bootstrap_ci(
            _f64_ptr(vals),
            ctypes.c_size_t(vals.shape[0]),
            _i64_ptr(g1_c),
            ctypes.c_size_t(g1_c.shape[0]),
            ctypes.c_uint64(n_g1),
            _i64_ptr(g2_c) if g2_c is not None else None,
            ctypes.c_size_t(g2_c.shape[0] if g2_c is not None else 0),
            ctypes.c_uint64(n_g2),
            ctypes.c_int32(use_g2),
            ctypes.c_uint64(draws),
            ctypes.c_double(alpha),
            ctypes.c_uint64(seed),
            _f64_ptr(out_stats),
            ctypes.c_size_t(3),
        )
    )
    _check_call(lib, rc, "uc_bootstrap_ci")
    return float(out_stats[1]), float(out_stats[2])
