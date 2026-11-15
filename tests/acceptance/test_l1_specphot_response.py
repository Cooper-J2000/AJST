"L1: specphot's response.py (S1-a's band averaging + S1-b's zeropoints/units + S1-d's curve convention). Covered clauses: T-1: F_ν=const ⇒ Eq.(1)=Eq.(2) (F-2's boundary). T-2: F_λ=const × top-hat [1,2] ⇒ the ratio 1.08202, a difference of 0.0856 mag (F-3's counterexample). T-3: the AB zeropoint's bookkeeping convention (m_AB(3631 Jy) = −6.5622e-5, writing ==0 forbidden) + the f_mjy round trip. T-4: multiplying the curve by a constant ⇒ all outputs unchanged (F-1). T-5: the narrow-band limit (Δλ/λ₀=1e-4 top-hat @5500 Å, F_ν∝ν⁻¹). T-27: the exact form vs numerical integration <1e-9; the second-order approximation's deviation grows monotonically, <0.13% at r=2 (F-2/F-3). T-30: Eq.(3)⇔Eq.(4) cross-checked at 1e-12; substituting pivot into (4) must disagree (F-47). T-52: ST's merged constant term-by-term equal; misusing C_AB_LAM_ZERO deviates by exactly §7.1's pinned value (F-8). T-12: a mask covering the whole passband ⇒ E-04, no −∞ magnitudes. T-13: non-positive-flux pixels removed locally (V-6); a residual < C_MIN_PIXELS ⇒ E-04. F-46: the curve-node convention (FWHM endpoints linearly interpolated, the peak point excluded, px_per_fwhm). F-16: no curve ⇒ E-04(curve_missing) / mono with explicit authorization. F-53: the overlap gate (<0.5 ⇒ E-04 no_overlap; [0.5,0.95) ⇒ CA-05 with results still emitted). All pure functions, runnable without the database (db_cur forbidden); goldens always inlined."
import math

import numpy as np
import pytest

from specphot import response as R
from specphot.constants import (C_AA_PER_S, C_AB_ZERO, C_AB_LAM_ZERO,
                                C_ST_ZERO, C_ST_LAM_CONST, C_MIN_PIXELS)
from specphot.reader import SpecLoadError

C_CGS = C_AA_PER_S  # 2.99792458e18 Å/s


def _tophat(lo, hi, n=20001):
    lam = np.linspace(lo, hi, n)
    return lam, np.ones(n)


def _flat_flambda_spec(lo, hi, n=20001, value=1e-16):
    lam = np.linspace(lo, hi, n)
    return lam, np.full(n, value)


# T-1: F_ν=const ⇒ the two formulas equal (relative difference < 1e-12)

def test_t1_constant_fnu_photon_equals_energy():
    cl, ct = _tophat(4000.0, 7000.0)
    lam = np.linspace(4000.0, 7000.0, 40001)
    fl = C_CGS * 1e-15 / lam**2          # F_ν = 1e-15 ⇒ F_λ = c·F_ν/λ²
    rp = R.band_integrals(lam, fl, cl, ct, weighting='photon')
    re_ = R.band_integrals(lam, fl, cl, ct, weighting='energy')
    assert abs(rp['fnu_cgs'] / re_['fnu_cgs'] - 1.0) < 1e-12
    assert rp['fnu_cgs'] == pytest.approx(1e-15, rel=1e-9)


# T-2 / T-27: the exact ratio and the second-order approximation for F_λ=const × top-hat

def _ratio_on_tophat(r, n=200001):
    'F_λ=const × top-hat [1,r]: the ⟨Fν⟩ ratio between the photon/energy two weightings (numerical integration).'
    cl, ct = _tophat(1.0, r, n)
    lam = np.linspace(1.0, r, n)
    fl = np.ones(n)
    rp = R.band_integrals(lam, fl, cl, ct, weighting='photon')
    re_ = R.band_integrals(lam, fl, cl, ct, weighting='energy')
    return rp['fnu_cgs'] / re_['fnu_cgs']


def test_t2_flat_flambda_tophat_12_ratio_and_mag():
    ratio = _ratio_on_tophat(2.0)
    assert ratio == pytest.approx(1.08202, rel=1e-5)
    assert 2.5 * math.log10(ratio) == pytest.approx(0.0856, abs=1e-4)


@pytest.mark.parametrize('r', [1.2, 1.5, 2.0, 3.0])
def test_t27_exact_formula_matches_numeric_integration(r):
    exact = (r * r - 1.0) / (2.0 * r * math.log(r))
    assert _ratio_on_tophat(r) == pytest.approx(exact, rel=1e-9)


def test_t27_second_order_approx_deviation_monotonic():
    'exp(α·σ²_lnl) (α=2) deviates from the exact formula monotonically increasing with r; at r=2 it is < 0.13% (in inequality form)'
    devs = []
    for r in (1.2, 1.5, 2.0, 3.0):
        exact = (r * r - 1.0) / (2.0 * r * math.log(r))
        sigma2 = (math.log(r))**2 / 12.0     # The top-hat σ²_lnl closed form
        devs.append(math.exp(2.0 * sigma2) / exact - 1.0)
    assert all(d2 > d1 for d1, d2 in zip(devs, devs[1:]))
    assert devs[2] < 0.0013                  # r=2：0.12454% ⇒ < 0.13%


def test_t27_sigma2_lnl_tophat_closed_form():
    'σ²_lnl must be defined as Var_p(ln λ) (the measure T·dλ/λ): top-hat [1,r] ⇒ (ln r)²/12'
    cl, ct = _tophat(1.0, 2.0, 200001)
    assert R.sigma2_lnl(cl, ct) == pytest.approx((math.log(2.0))**2 / 12.0,
                                                 rel=1e-6)


# T-3: the AB zeropoint and the f_mjy round trip

def test_t3_ab_zero_point_bookkeeping_value():
    'With C_AB_ZERO=48.60, m_AB(3631 Jy) computes to −6.5622e-5 (bookkeeping convention; == 0 forbidden)'
    m = R.ab_mag_from_fnu(3631e-23)
    assert m == pytest.approx(-6.5622e-5, abs=1e-9)
    assert m != 0.0


def test_t3_f_mjy_round_trip():
    for m in (15.0, 20.0, 25.7):
        f = R.ab_mag_to_f_mjy(m)
        assert R.f_mjy_to_ab_mag(f) == pytest.approx(m, abs=1e-9)
    # Zeropoint 16.4: m=16.4 ⇒ 1 mJy (same value as the host's bands.js / extinction.py, F-7)
    assert R.ab_mag_to_f_mjy(16.4) == pytest.approx(1.0, rel=1e-12)


# T-4: multiplying the whole curve by a constant ⇒ the output unchanged (F-1)

def test_t4_curve_constant_factor_invariance():
    cl, ct = _tophat(5000.0, 6000.0)
    lam = np.linspace(4500.0, 6500.0, 20001)
    fl = 1e-16 * (lam / 5500.0)**0.7     # A non-flat spectrum, guarding against degeneracy
    a = R.band_integrals(lam, fl, cl, ct, weighting='photon')
    b = R.band_integrals(lam, fl, cl, 7.3 * ct, weighting='photon')
    assert (R.ab_mag_from_fnu(a['fnu_cgs'])
            == pytest.approx(R.ab_mag_from_fnu(b['fnu_cgs']), abs=1e-12))
    for k in ('fnu_cgs', 'flambda_cgs', 'lambda_pivot_aa', 'lambda_phot_aa',
              'lambda_iso_aa', 'overlap'):
        assert a[k] == pytest.approx(b[k], rel=1e-12)


# T-5: the narrow-band limit

def test_t5_narrowband_limit_tophat_5500():
    'Δλ/λ₀ = 1e-4 top-hat @5500 Å, F_ν ∝ ν⁻¹ ⇒ relative difference from F_ν(λ₀) < 1e-6'
    lam0 = 5500.0
    half = lam0 * 1e-4 / 2.0
    cl, ct = _tophat(lam0 - half, lam0 + half, 2001)
    lam = np.linspace(lam0 - 5 * half, lam0 + 5 * half, 20001)
    fl = 1.0 / lam                       # F_ν ∝ ν⁻¹ ⇒ F_λ = F_ν·c/λ² ∝ 1/λ
    r = R.band_integrals(lam, fl, cl, ct, weighting='photon')
    fnu0 = lam0 / C_CGS                  # F_ν(λ₀) = A·λ₀/c，A=1
    assert abs(r['fnu_cgs'] / fnu0 - 1.0) < 1e-6


# T-30: Eq.(3) ⇔ Eq.(4); λ_iso distinguishable from pivot/eff

def test_t30_eq3_eq4_cross_check_and_lambda_iso_distinct():
    cl, ct = _tophat(5000.0, 7000.0)
    lam = np.linspace(4500.0, 7500.0, 60001)
    fl = 1e-16 * (lam / 6000.0)**1.3     # Non-flat spectrum: iso ≠ pivot
    for w in ('photon', 'energy'):
        r = R.band_integrals(lam, fl, cl, ct, weighting=w)
        m3 = R.ab_mag_from_fnu(r['fnu_cgs'])
        m4 = R.ab_mag_from_flambda(r['flambda_cgs'], r['lambda_iso_aa'])
        assert abs(m3 - m4) < 1e-12                       # Identity rewriting (F-47)
        # λ_iso = sqrt(c⟨Fν⟩/⟨Fλ⟩) mutually inferred from the two bands' averages (same-measure pairing)
        assert r['lambda_iso_aa'] == pytest.approx(
            math.sqrt(C_CGS * r['fnu_cgs'] / r['flambda_cgs']), rel=1e-12)
        # Substituting pivot into (4) necessarily fails to equate (the three are distinguishable; for this spectrum the difference is of order ~1e-3 mag)
        m4_wrong = R.ab_mag_from_flambda(r['flambda_cgs'], r['lambda_pivot_aa'])
        assert abs(m4_wrong - m3) > 1e-5


# T-52: the ST merged-constant self-check (the P1 API refuses ST; the formula layer must still be self-consistent)

def test_t52_st_merged_constant_consistency_and_mislabel_bias():
    cl, ct = _tophat(5000.0, 7000.0)
    lam = np.linspace(4500.0, 7500.0, 60001)
    fl = 1e-16 * (lam / 6000.0)**0.4
    fst = R.st_band_average(lam, fl, cl, ct)   # ⟨Fλ⟩_ST = ∫FλTλdλ/∫Tλdλ (the third weighting)
    lam_ref = 6000.0
    m_merged = R.st_mag_from_flambda(fst, lam_ref)
    m_split = (-2.5 * math.log10(fst)
               - 5.0 * math.log10(lam_ref / 5556.0) - C_ST_ZERO)
    assert m_merged == pytest.approx(m_split, rel=1e-9)
    # Mistaking C_AB_LAM_ZERO for the ST constant ⇒ an offset of exactly §7.1's pinned value (C_AB_LAM_ZERO−C_ST_LAM_CONST)
    m_wrong = (-2.5 * math.log10(fst) - 5.0 * math.log10(lam_ref) - C_AB_LAM_ZERO)
    bias = C_AB_LAM_ZERO - C_ST_LAM_CONST
    assert abs((m_merged - m_wrong) - bias) < 1e-12
    assert bias == pytest.approx(0.03175943, abs=1e-8)   # Displays 0.0318


# T-12/T-13: masks and non-positive pixels

def test_t12_mask_covering_whole_band_raises_e04_no_neg_inf_mag():
    cl, ct = _tophat(5000.0, 6000.0)
    lam, fl = _flat_flambda_spec(4500.0, 6500.0)
    with pytest.raises(SpecLoadError) as ei:
        R.band_integrals(lam, fl, cl, ct, mask_ranges=[[4500.0, 6500.0]])
    assert ei.value.code == 'E-04' and ei.value.reason == 'too_few_pixels'


def test_t13_nonpos_pixels_excluded_locally():
    cl, ct = _tophat(5000.0, 6000.0)
    lam, fl = _flat_flambda_spec(4500.0, 6500.0, n=2001)
    fl[800:810] = -1e-16                 # 10 non-positive pixels inside the passband
    r = R.band_integrals(lam, fl, cl, ct)
    assert r['n_nonpos'] == 10
    assert any(w['code'] == 'CA-10' for w in r['warnings'])
    assert r['fnu_cgs'] > 0.0            # Normal output after local removal (the whole spectrum not voided)
    # Removing until the remainder < C_MIN_PIXELS ⇒ E-04, and −∞ magnitudes must not be output
    fl2 = np.full(2001, 1e-16)
    fl2[:] = -1e-16
    fl2[900:905] = 1e-16                 # Only 5 positive pixels remain inside the passband < 8
    with pytest.raises(SpecLoadError) as ei:
        R.band_integrals(lam, fl2, cl, ct)
    assert ei.value.code == 'E-04' and ei.value.reason == 'too_few_pixels'
    assert C_MIN_PIXELS == 8


# F-53: the overlap gate

def test_f53_overlap_reject_below_half():
    cl, ct = _tophat(5000.0, 6000.0)
    lam, fl = _flat_flambda_spec(5800.0, 7000.0)   # Covers only ~20% of the passband tail
    with pytest.raises(SpecLoadError) as ei:
        R.band_integrals(lam, fl, cl, ct)
    assert ei.value.code == 'E-04' and ei.value.reason == 'no_overlap'


def test_f53_partial_overlap_keeps_result_with_ca05():
    cl, ct = _tophat(5000.0, 6000.0)
    lam, fl = _flat_flambda_spec(5100.0, 7000.0)   # ~90% coverage ⇒ CA-05 but results still emitted
    r = R.band_integrals(lam, fl, cl, ct)
    assert 0.5 <= r['overlap'] < 0.95
    assert any(w['code'] == 'CA-05' for w in r['warnings'])
    assert r['band_lo_aa'] >= 5100.0 and r['fnu_cgs'] > 0.0


# F-46: the curve-node convention

def test_f46_curve_metrics_triangle_curve():
    'Triangle curve: base [5000,6000], peak 5500 ⇒ FWHM=500 (linear interpolation at the endpoints); a 10 Å grid ⇒ 51 sampled points inside the half-maximum interval, minus the peak point ⇒ 50; px_per_fwhm = 500/10'
    cl = np.arange(5000.0, 6001.0, 10.0)
    ct = np.maximum(0.0, 1.0 - np.abs(cl - 5500.0) / 500.0)
    m = R.curve_metrics(cl, ct)
    assert m['fwhm_aa'] == pytest.approx(500.0, rel=1e-9)
    assert m['curve_nodes'] == 50
    assert m['curve_px_per_fwhm'] == pytest.approx(50.0, rel=1e-9)


def test_f46_sparse_curve_px_per_fwhm_low():
    'A miniature of the V-band precedent: only 3 nodes inside the half-maximum width (peak deducted) ⇒ px_per_fwhm = FWHM/node spacing'
    cl = np.array([5000.0, 5300.0, 5500.0, 5700.0, 6000.0])
    ct = np.array([0.0, 0.5, 1.0, 0.5, 0.0])
    m = R.curve_metrics(cl, ct)
    assert m['curve_nodes'] == 2           # Sampled points inside the half-maximum width {5300,5500,5700} with the peak deducted ⇒ 2
    assert m['curve_px_per_fwhm'] < 8      # ⇒ CA-01 (the assembly layer judges by C_CURVE_PX_PER_FWHM_MIN)


# F-16: bands without curves

def test_f16_missing_curve_requires_explicit_mono():
    lam, fl = _flat_flambda_spec(4500.0, 6500.0)
    with pytest.raises(SpecLoadError) as ei:
        R.band_integrals(lam, fl, None, None)
    assert ei.value.code == 'E-04' and ei.value.reason == 'curve_missing'
    r = R.band_integrals(lam, fl, None, None, allow_mono=True,
                         mono_lam_ref=5500.0)
    assert r['band_mode'] == 'mono'
    assert r['fnu_cgs'] == pytest.approx(1e-16 * 5500.0**2 / C_CGS, rel=1e-12)


# Propagation weights (errors.py's interface contract)

def test_weights_reconstruct_fnu_linearly():
    'The ∂⟨Fν⟩/∂F_p sparse weights: for the same spectrum, ⟨Fν⟩ = Σ w_p F_p is reconstructed (a linearity self-check)'
    cl, ct = _tophat(5000.0, 6000.0)
    lam = np.linspace(4500.0, 6500.0, 4001)
    fl = 1e-16 * (lam / 5500.0)**0.9
    r = R.band_integrals(lam, fl, cl, ct, weighting='photon')
    recon = float(np.sum(r['weights_val'] * fl[r['weights_idx']]))
    assert recon == pytest.approx(r['fnu_cgs'], rel=1e-12)
    assert len(r['weights_idx']) == r['n_used_pixels']
