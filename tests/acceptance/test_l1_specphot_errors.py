"L1: specphot errors.py (S1-e's three-way error decomposition + proxy errors + AR(1) inflation). Covered clauses: T-32 σ_cal branch discipline: bands taking part in anchoring get variance ×(1−h_i), those not taking part get (2.5/ln10·σ_κ/κ*)² added (F-56) T-34 consistency factor: the j=1/j=2 second differences and mad_window both recover σ to 1%; omitting the factor biases ~65% T-35 AR(1) inflation: r=0.31 ⇒ corr_infl=1.38 (1%); fewer than 30 points ⇒ CA-21, defaulting to r=0 not allowed F-23 an error column all 0 / all NaN / missing ⇒ treated as missing F-50 C_syn shared-pixel covariance (used jointly with fluxcal's T-29) F-57 the σ_resp lower bound = the difference of the two weightings Randomization-criterion seeds are uniformly 20260927 (§10.1 meta-criterion); pure functions, runnable without the database."
import math

import numpy as np
import pytest

from specphot import errors as ER
from specphot import fluxcal as FC
from specphot.constants import C_SCALE_2ND_DIFF, C_MAD_SCALE, C_RHO_MIN, C_SIGMA_STRIDE

SEED = 20260927


# T-34: the consistency factor (white-noise σ known)

def test_t34_second_diff_recovers_sigma_both_strides():
    rng = np.random.default_rng(SEED)
    noise = rng.normal(0.0, 1.3, 60000)
    for j in (1, C_SIGMA_STRIDE):
        est = ER.sigma_second_diff(noise, j=j)
        assert abs(est / 1.3 - 1.0) < 0.01
    assert C_SIGMA_STRIDE == 2


def test_t34_unfactored_median_overestimates_by_65pct():
    rng = np.random.default_rng(SEED)
    noise = rng.normal(0.0, 1.0, 60000)
    j = 2
    raw = float(np.median(np.abs(2.0 * noise[j:-j] - noise[:-2 * j] - noise[2 * j:])))
    assert raw / 1.0 == pytest.approx(1.0 / C_SCALE_2ND_DIFF, rel=0.01)  # ≈1.652


def test_t34_mad_window_recovers_sigma():
    rng = np.random.default_rng(SEED)
    noise = rng.normal(0.0, 1.3, 60000)
    est = ER.sigma_mad_window(noise)
    assert abs(est / 1.3 - 1.0) < 0.01
    # Mutually consistent with the second-difference branch on the same spectrum (both recover ⇒ their mutual difference is necessarily small too)
    assert abs(est / ER.sigma_second_diff(noise) - 1.0) < 0.02


def test_sigma_estimators_degenerate_inputs():
    assert ER.sigma_second_diff([1.0, 2.0, 3.0]) is None       # Fewer than 2j+1 points
    assert ER.sigma_mad_window(np.ones(10)) is None            # Fewer points than the window


# T-35: AR(1) inflation

def _ar1(rho, n, seed=SEED):
    rng = np.random.default_rng(seed)
    eps = rng.normal(0.0, 1.0, n)
    from scipy.signal import lfilter
    return lfilter([math.sqrt(1.0 - rho * rho)], [1.0, -rho], eps)


def test_t35_ar1_inflation_recovers_138():
    series = _ar1(0.31, 400000)
    rho, warn = ER.rho_lag1(series)
    assert warn is None
    assert rho == pytest.approx(0.31, abs=0.02)
    assert ER.corr_inflation(rho) == pytest.approx(1.38, rel=0.01)


def test_t35_short_series_ca21_not_silent_zero():
    rho, warn = ER.rho_lag1(np.arange(29.0))
    assert rho is None and warn is not None and warn['code'] == 'CA-21'
    # Not evaluable ⇒ no inflation, but CA-21 must follow (defaulting to r=0 and passing silently is not allowed)
    assert ER.corr_inflation(rho) == 1.0


def test_t35_below_threshold_no_inflation():
    assert ER.corr_inflation(C_RHO_MIN - 0.01) == 1.0
    assert ER.corr_inflation(C_RHO_MIN) == 1.0
    assert ER.corr_inflation(None) == 1.0


# F-23: the degenerate error column

def test_f23_err_column_degenerate_equals_missing():
    assert ER.usable_err_column(None) is False
    assert ER.usable_err_column([0.0, 0.0, 0.0]) is False
    assert ER.usable_err_column([float('nan')] * 5) is False
    assert ER.usable_err_column([0.0, 0.1, 0.2]) is True


# Propagation and covariance

def test_propagate_band_sigma_linear_weights():
    w = np.array([0.1, -0.2, 0.3, 0.15])
    sigma, infl = ER.propagate_band_sigma(w, 2.0)
    assert sigma == pytest.approx(math.sqrt(np.sum((w * 2.0) ** 2)), rel=1e-12)
    assert infl == 1.0
    sigma2, infl2 = ER.propagate_band_sigma(w, 2.0, rho=0.5)
    assert infl2 == pytest.approx(math.sqrt(1.5 / 0.5), rel=1e-12)
    assert sigma2 == pytest.approx(sigma * infl2, rel=1e-12)


def test_f50_cov_syn_shared_pixels_only():
    idx1 = np.array([0, 1, 2])
    idx2 = np.array([2, 3, 4])
    w1 = np.array([0.5, 0.5, 0.5])
    w2 = np.array([0.25, 0.25, 0.25])
    C = ER.cov_syn([(idx1, w1), (idx2, w2)], 1e-16)
    assert C[0, 1] == pytest.approx(0.5 * 0.25 * 1e-32, rel=1e-12)  # Only pixel 2 shared
    assert C[0, 0] == pytest.approx(3 * 0.25 * 1e-32, rel=1e-12)
    idx3 = np.array([5, 6])
    C2 = ER.cov_syn([(idx1, w1), (idx3, w1[:2])], 1e-16)
    assert C2[0, 1] == 0.0                                           # No shared pixels


# T-32: σ_cal branch discipline (F-56)

def test_t32_sigma_cal_two_branches_not_one_factor():
    f = np.array([1e-15, 2e-15, 3e-15])
    sig = np.array([0.05, 0.02, 0.08]) * 2.5e-15      # Unequal weights ⇒ the h_i differ from one another
    g = 2.5 * f + np.array([0.01, -0.02, 0.015]) * 2.5e-15
    res = FC.anchored_fit(f, g, np.diag(sig**2))
    h = res['leverage']
    assert len(h) == 3
    assert all(0.0 < hi < 1.0 for hi in h)
    assert len(set(round(hi, 12) for hi in h)) == 3   # Unequal weights ⇒ distinct leverages
    var_in = 0.04
    vars_part = [ER.delta_m_var_anchored(var_in, hi) for hi in h]
    for hi, v in zip(h, vars_part):
        assert v == pytest.approx(var_in * (1.0 - hi), rel=1e-12)
    # Bands not taking part in anchoring: (2.5/ln10·σ_κ/κ*)² added (fully correlated, does not cancel)
    e_cal = ER.mag_err_cal_nonparticipant(res['sigma'], res['value'])
    assert e_cal == pytest.approx(
        (2.5 / math.log(10.0)) * res['sigma'] / res['value'], rel=1e-12)
    # An implementation applying one factor to all bands cannot pass: the factors differ among the participating bands, and it is not equivalent to the non-participating branch
    assert not all(v == pytest.approx(vars_part[0], rel=1e-9) for v in vars_part[1:])
    assert e_cal**2 != pytest.approx(var_in * (1.0 - h[0]), rel=0.5)


# F-57: the σ_resp lower bound

def test_f57_resp_lower_bound_is_two_weighting_diff():
    assert ER.sigma_resp_lower_bound(20.010, 19.990) == pytest.approx(0.020,
                                                                      rel=1e-12)
    assert ER.NOT_IN_BUDGET == ['wavecal', 'aperture', 'flux_calibration',
                                'sky_subtraction']
