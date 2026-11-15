'L1: specphot\'s lines.py (S3\'s line-measurement pure-function layer, 02 §3.9 + §3.9.3, P3 slice 1). Covered clauses: T-19 gauss1\'s synthetic Gaussian: center/width/flux recovery; the EW closed form (the analytic Gaussian kernel) agreeing with numerical integration to <1%; lorentz/gauss2 recovered the same way. T-20: the two mask kinds act separately: a line center in C_MASK_ABS_TABLE / C_MASK_EMIS_TABLE ⇒ refused; in-window hit segments\' wording "excluded due to atmospheric absorption" / "excluded due to sky emission" never mixed. T-21 air/vacuum (always via the host\'s wavconvert): 6300.21(vac)⇒6298.468(air), 0.9247@3200 / 2.1998@8000, round trips < 1e-6 Å, <2000 Å returned as-is; the line-center table\'s item-by-item check against NIST ASD belongs to M-6 ⇒ skip (the reason is in the test body). T-65: the EW term decomposition and the two-method comparison: ew_err_form=\'two_term\'; all three keys present; the continuum term grows monotonically with (Δλ−W) (doubling the window > 1.4×); a missing baseline term without the bootstrap ⇒ E-15; the baseline coefficients enter the same θ (checking CA-44⑤\' reachability by injecting the sideband placement covariance in reverse); a closed-form vs bootstrap difference > 2× ⇒ CA-44⑥ with both listed. T-66-lite: the same input+seed is byte-for-byte reproducible; changing the seed changes the bootstrap column but not the closed-form column. CA-44\'s per-line tiers: ① convergence ④ the snr gate ⑤ coherent>3× ⑥ the two-method difference (② boundary-hit/rank deficiency is reused via _cov_from_jac and already covered by the continuum-side tests; this verifies the EW fallback path). F-67: an absorption line\'s line_flux always null (the error keys null too) and an emission line\'s depth always null. F-68: the snr_res gate: no fitting + a 3σ upper limit + CA-44④ + null error keys. F-71: the curve of growth: linear-domain N recovery with σ_N/N=σ_W/W; saturation ⇒ a lower limit + CA-27; the coefficient 1.1296e17 pinned by recomputing in place from scipy.constants (F-71\'s "never copy second-hand values"); EW=0 lines stay out of the column-density family (a division-by-zero guard). P0 _sideband_idx\'s direction regression: sidebands strictly outside the window; EW recovery under coarse sampling (Δλ≈4 Å) + wide lines (gauss FWHM=30 / lorentz FWHM=40); E-04\'s sideband gate genuinely triggered. P1-3 F-41/F-55\' correlation inflation: an AR(1) spectrum (ρ≈0.5) has the closed form\'s photon/total terms ×√((1+ρ)/(1−ρ)). P1-4: the non-detection upper limit = 3·√(photon²+continuum²) (§3.9.3.1\'s total term). P1-5 F-62③: cond_2 over the limit auto-reduces order + CA-20; still over at order 0 ⇒ E-14. P2: CA-44\'s reason signatures (closed_fallback_bootstrap / depth_err_unavailable), fwhm/depth\'s delta_method non-finite guards, and CA-27 ∈ the error family pinned in source. Meta-criteria (§10.1): randomized criteria use seed = 20260927; pure functions, runnable without the database, read-only. Geometric discipline: synthetic spectra\'s wavelength axes avoid C_MASK_ABS_TABLE / C_MASK_EMIS_TABLE (except the mask use cases themselves); line windows and sidebands must not hit sky/atmospheric masks, otherwise select_window\'s F-72③ will (correctly) refuse.'
import json
import math

import numpy as np
import pytest

from specphot import lines as LN
from specphot.constants import (C_LINE_SNR_MIN, C_LINE_WIN, C_MAX_COMPONENTS)

SEED = 20260927
ENGINE_KEYS = {'scipy_version', 'x_scale', 'diff_step', 'nfev', 'njev',
               'optimality', 'status', 'active_mask', 'n_starts'}   # F-91⑦'s nine keys


def _axis(lo=6380.0, hi=6620.0, n=900):
    return np.linspace(lo, hi, n)


def _gauss_spec(lam, center=6500.0, c0=100.0, A=20.0, s_lnl=8e-4, noise=1.0,
                seed=SEED, kind='emission', depth=0.4):
    rng = np.random.default_rng(seed)
    u = np.log(lam)
    shape = np.exp(-0.5 * ((u - math.log(center)) / s_lnl) ** 2)
    if kind == 'emission':
        clean = c0 + A * shape
    else:
        clean = c0 * (1.0 - depth * shape)
    sig = np.full(lam.size, noise)
    return clean + rng.normal(0.0, noise, lam.size), sig


# ① T-19: three line-shape recoveries + the EW closed form vs numerical integration

def test_t19_gauss1_recovery_and_ew_closed_vs_numeric():
    lam = _axis()
    flux, sig = _gauss_spec(lam)
    r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                        err_seed=SEED)
    assert abs(r['lambda_obs_vac_aa'] / 6500.0 - 1.0) < 0.001    # Center recovery
    fwhm_true = 6500.0 * 2.3548200700252868 * 8e-4               # The λ-space form of 2.3548·c·σ_u
    assert abs(r['fwhm_obs_aa'] / fwhm_true - 1.0) < 0.05        # Width recovery <5%
    # T-19: the EW closed form (analytic Gauss kernel) and numerical integration (per-pixel model integration) agree to <1%
    # (axis uses the fitting-region normalized axis echoed in the response, the same coordinate system as u0/w)
    axis = r['baseline']['axis']
    u0 = float(r['params']['u00'])
    w = float(r['params']['w0'])
    A_fit = float(r['params']['A0'])
    analytic = A_fit * LN._ew_analytic_gauss(u0, w, axis)
    dl = LN._grad(lam)
    win = LN.select_window(lam, 6500.0, 'emission')
    widx = np.flatnonzero(LN._window_mask(lam, win))
    u_norm = LN._u_of(lam[widx], axis)
    numeric = float(np.sum(A_fit * LN._shape_gauss(u_norm, u0, w) * dl[widx]))
    assert abs(numeric / analytic - 1.0) < 0.01
    # EW/flux recovery (the data-driven form, with noise tolerance)
    ew_true = 20.0 * 6500.0 * math.sqrt(2.0 * math.pi) * 8e-4 / 100.0
    assert abs(r['ew_obs_aa'] / ew_true - 1.0) < 0.10
    lf_true = ew_true * 100.0
    assert abs(r['line_flux'] / lf_true - 1.0) < 0.10
    assert r['engine'] == 'least_squares.trf'
    assert ENGINE_KEYS <= set(r['engine_status'])                # F-91⑦'s nine keys
    assert r['ew_err_form'] == 'two_term'
    assert set(r['ew_err_terms']) == {'photon', 'continuum',
                                      'continuum_coherent'}      # T-65's three keys all present
    assert r['detected'] and r['depth'] is None                  # F-67 emission side


def test_t19_lorentz_and_gauss2_recovery():
    lam = _axis()
    u = np.log(lam)
    rng = np.random.default_rng(SEED)
    sig = np.full(lam.size, 1.0)
    # lorentz：FWHM_lnλ = 2γ
    fl = 100.0 + 20.0 / (1.0 + ((u - math.log(6500.0)) / 4e-4) ** 2) \
        + rng.normal(0.0, 1.0, lam.size)
    r = LN.measure_line(lam, fl, sig, 6500.0, 'emission', profile='lorentz',
                        n_boot=0, err_seed=SEED)
    assert abs(r['lambda_obs_vac_aa'] / 6500.0 - 1.0) < 0.002
    assert abs(r['fwhm_obs_aa'] / (6500.0 * 2.0 * 4e-4) - 1.0) < 0.10
    # gauss2: two-component
    fl2 = 100.0 + 15.0 * np.exp(-0.5 * ((u - math.log(6470.0)) / 1e-4) ** 2) \
        + 10.0 * np.exp(-0.5 * ((u - math.log(6530.0)) / 1e-4) ** 2) \
        + rng.normal(0.0, 1.0, lam.size)
    r2 = LN.measure_line(lam, fl2, sig, 6500.0, 'emission', profile='gauss2',
                         n_boot=0, err_seed=SEED)
    assert r2['detected']
    centers = sorted((float(r2['params']['u00']), float(r2['params']['u01'])))
    lam_lo, lam_hi = (math.exp(_u_inv(cn, r2)) for cn in centers)
    assert abs(lam_lo / 6470.0 - 1.0) < 0.02 and abs(lam_hi / 6530.0 - 1.0) < 0.03


def _u_inv(u_norm, res):
    'Normalized u → lnλ (the test side inverts axis in place; axis is stored in the baseline).'
    a = res['baseline']['axis'][0]
    b = res['baseline']['axis'][1]
    return a + (u_norm + 1.0) * b / 2.0


def test_t19_absorption_depth_recovery_f67_nulls():
    lam = _axis()
    flux, sig = _gauss_spec(lam, kind='absorption', depth=0.4)
    r = LN.measure_line(lam, flux, sig, 6500.0, 'absorption', n_boot=20,
                        err_seed=SEED)
    assert abs(r['depth'] / 0.4 - 1.0) < 0.10                    # Depth recovery
    assert r['depth_err_lo'] is not None and r['depth_err_hi'] is not None
    assert r['line_flux'] is None and r['line_flux_err'] is None  # F-67 absorption side
    assert r['err_source']['line_flux'] == 'none'
    assert r['ew_signed_aa'] < 0 and abs(r['ew_obs_aa'] - abs(r['ew_signed_aa'])) \
        < 1e-12                                                  # F-67's sign convention
    assert r['depth'] is not None                                # The absorption-side depth is present
    # The emission-line side's mirror assertion is in ①: depth is None
    ew_abs_true = 0.4 * 6500.0 * math.sqrt(2.0 * math.pi) * 8e-4   # ∫r dλ
    assert abs(r['ew_obs_aa'] / ew_abs_true - 1.0) < 0.15


# ② T-20: the dual masks' wording never mixed + F-72③ refusing the measurement

def test_t20_mask_wording_and_rejection():
    lam = _axis(6200.0, 6950.0, 1500)
    flux, sig = _gauss_spec(lam, center=6363.0, noise=1.0)
    # Sky-emission wording: the window (6363±60) intersects the [O I] airglow segment, yet with the line center outside the segment there is no refusal
    win = LN.select_window(lam, 6363.0, 'emission', half_width=60.0)
    reasons = [s['reason'] for s in win['excluded']]
    assert reasons and all(r.startswith('Excluded due to sky emission') for r in reasons)
    # Atmospheric-absorption wording: the window (6820±60) intersects the O2 A/B bands, yet with the line center outside the segment there is no refusal
    win2 = LN.select_window(lam, 6820.0, 'emission', half_width=60.0)
    reasons2 = [s['reason'] for s in win2['excluded']]
    assert reasons2 and all(r.startswith('Excluded due to atmospheric absorption') for r in reasons2)
    for a, b in zip(reasons, reasons2):
        assert not a.startswith(b.split('：')[0])  # The two wordings are never mixed with each other (T-20)
    # F-72③: an emission line's center falling inside an atmospheric absorption band ⇒ E-14
    with pytest.raises(LN.LineError) as ei:
        LN.select_window(lam, 6875.0, 'emission', half_width=20.0)
    assert ei.value.code == 'E-14'
    assert ei.value.details['reason'] == 'line_center_in_abs_band'
    assert 'atmospheric absorption' in str(ei.value)
    # F-72③: an absorption line's center falling on an airglow line ⇒ E-14 (the wording distinguishable from the former)
    with pytest.raises(LN.LineError) as ei2:
        LN.select_window(lam, 6363.0, 'absorption', half_width=20.0)
    assert ei2.value.details['reason'] == 'line_center_in_skyline'
    assert 'sky emission' in str(ei2.value)
    # measure_line's full chain reachable the same way (emission × absorption band)
    with pytest.raises(LN.LineError):
        LN.measure_line(lam, flux, sig, 6875.0, 'emission', n_boot=0)


# ③ T-21: air/vacuum (the host wavconvert as the only pathway)

def test_t21_air_vac_via_host_wavconvert():
    import wavconvert as WV                      # The host module (read-only call)
    # Spec numbers: λ_vac=6300.21 ⇒ λ_air=6298.468 (offset 1.742 Å ≡ 82.9 km/s)
    got = WV.vacuum_to_air(6300.21)
    assert abs(got - 6298.468) < 0.02            # T-21 tolerance 0.02 Å
    assert abs((6300.21 - got) / 6300.21 * 299792.458 - 82.9) < 0.5   # ≡82.9 km/s
    d3200 = 3200.0 - WV.vacuum_to_air(3200.0)
    d8000 = 8000.0 - WV.vacuum_to_air(8000.0)
    assert abs(d3200 - 0.9247) < 0.01 and abs(d8000 - 2.1998) < 0.01
    rt = WV.air_to_vacuum(WV.vacuum_to_air(6300.21))
    assert abs(rt - 6300.21) < 1e-6              # Round-trip residual < 1e-6 Å
    assert WV.vacuum_to_air(1999.0) == 1999.0    # Below 2000 Å both directions return as-is
    assert WV.air_to_vacuum(1999.0) == 1999.0


@pytest.mark.skip(reason="Checking T-21's line-center table entry by entry against NIST ASD belongs to M-6 (the line-table frame review): the host's 29 fixed line tables are all integer Å with no frame marked, and until M-6 is completed that check carries no criterion force (F-38②); vel_*/z_from_lines are accordingly disabled before P3c, with lines.py keeping only the interface slot")
def test_t21_nist_line_table_crosscheck_m6_pending():
    raise AssertionError('M-6 not completed')


# ④ T-65: term decomposition, the window factor, E-15, CA-44⑤/⑥

def _clean_line(seed=3, order=0):
    lam = _axis()
    u = np.log(lam)
    sig = np.full(lam.size, 1.0)
    line = 20.0 * np.exp(-0.5 * ((u - math.log(6500.0)) / 8e-4) ** 2)
    rng = np.random.default_rng(seed)
    return lam, 100.0 + line + rng.normal(0.0, 1.0, lam.size), sig


def test_t65_window_factor_monotone():
    # The continuum term increases monotonically with (Δλ−W): doubling the integration window ⇒ > 1.4× (the in-window continuum and
    # coherent follow the same formula and value; at order=0 the two are always identical, cross-checking that the window factor lands)
    prev = None
    for hw in (30.0, 60.0):
        lam, flux, sig = _clean_line()
        r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                            err_seed=SEED, baseline_order=0, half_width=hw)
        t = r['ew_err_terms']
        assert t['continuum'] is not None and t['continuum'] > 0
        assert abs(t['continuum'] - t['continuum_coherent']) \
            <= 0.05 * t['continuum']             # order=0: per-pixel ≈ global shift
        if prev is not None:
            assert t['continuum'] / prev > 1.4   # T-65's original threshold
        prev = t['continuum']


def test_t65_photon_term_matches_analytic_propagation():
    # Pure photon-noise spectrum (continuum exactly known): the photon term = the analytic propagation √(Σ(Δλσ/C)²)
    lam = _axis()
    u = np.log(lam)
    rng = np.random.default_rng(SEED)
    noise = 1.0
    fl = 100.0 + 20.0 * np.exp(-0.5 * ((u - math.log(6500.0)) / 8e-4) ** 2) \
        + rng.normal(0.0, noise, lam.size)
    sig = np.full(lam.size, noise)
    r = LN.measure_line(lam, fl, sig, 6500.0, 'emission', n_boot=0,
                        err_seed=SEED, baseline_order=0)
    win = LN.select_window(lam, 6500.0, 'emission')
    widx = np.flatnonzero(LN._window_mask(lam, win))
    dl = LN._grad(lam)[widx]
    analytic = math.sqrt(float(np.sum((dl * noise / 100.0) ** 2)))
    assert abs(r['ew_err_terms']['photon'] / analytic - 1.0) < 0.05
    # photon-dominated (an ordering check that the joint term is not swamped by the photon term under weak baseline noise)
    assert r['ew_err_aa'] >= r['ew_err_terms']['photon']


def test_t65_ca445_coherent_dominance_reachable():
    # CA-44⑤ (coherent/continuum > 3×): F-96③ states in plain text that "the expected magnitude of the ratio of the two is
    # O(1)" ⇒ > 3 is the pathological tier; natural spectrum examples cannot construct it reliably; with the same "reverse injection" approach as T-67③,
    # injecting a pathological term decomposition through the _ew_terms gap, verifying the triggered branch's full chain is reachable and the copy carries
    # baseline.order / Δλ / W（F-96③/TXT-23）。
    lam, flux, sig = _clean_line()
    orig = LN._ew_terms

    def patched(win, lam_, flux_, sigma_, base, dlam):
        t = orig(win, lam_, flux_, sigma_, base, dlam)
        t['continuum'] = 0.01 * t['continuum']   # pathological: the per-pixel term flattened
        return t

    LN._ew_terms = patched
    try:
        r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                            err_seed=SEED)
    finally:
        LN._ew_terms = orig
    t = r['ew_err_terms']
    assert t['continuum_coherent'] / t['continuum'] > 3.0
    msg = [w for w in r['warnings']
           if w['code'] == 'CA-44' and 'coherent' in w['message']]
    assert msg and '3' in msg[0]['message']
    assert str(r['baseline']['order']) in msg[0]['message']
    assert 'Δλ' in msg[0]['message'] and 'W=' in msg[0]['message']


def test_t65_missing_baseline_term_e15():
    # Missing continuum/baseline term and the bootstrap unavailable ⇒ E-15's d) class (F-94③/F-96⑥)
    lam, flux, sig = _clean_line()
    orig = LN.baseline_fit

    def patched(*a, **k):
        b = orig(*a, **k)
        b['cov'] = None                          # The simulated sideband covariance rank-deficient/unavailable
        return b

    LN.baseline_fit = patched
    try:
        with pytest.raises(LN.LineError) as ei:
            LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                            err_seed=SEED)
        assert ei.value.code == 'E-15'
        assert ei.value.details['reason'] == 'ew_err_baseline_term_missing'
        # When the bootstrap is available it changes to a fallback instead of E-15 (F-95②'s main path promoted)
        r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=10,
                            err_seed=SEED)
        assert r['err_source']['ew_obs_aa'] == 'bootstrap'
        assert r['ew_err_aa'] is not None and r['ew_err_aa'] > 0
    finally:
        LN.baseline_fit = orig


def test_t65_closed_vs_bootstrap_ca446_both_listed():
    lam, flux, sig = _clean_line()
    orig_boot = LN._bootstrap

    def patched(*a, **k):                        # Reverse injection: the bootstrap spread compressed to 1/10
        out = orig_boot(*a, **k)
        th = 0.5 * (float(np.percentile(out['ew'], 84))
                    - float(np.percentile(out['ew'], 16)))
        mid = 0.5 * (float(np.percentile(out['ew'], 84))
                     + float(np.percentile(out['ew'], 16)))
        out['ew'] = np.array([mid - 0.05 * th, mid + 0.05 * th])
        return out

    LN._bootstrap = patched
    try:
        r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=12,
                            err_seed=SEED)
    finally:
        LN._bootstrap = orig_boot
    msgs = [w for w in r['warnings']
            if w.get('reason') == 'closed_vs_bootstrap']
    assert len(msgs) == 1 and msgs[0]['code'] == 'CA-44'
    # Both listed: the closed-form σ_W and the bootstrap quantile endpoints on the same screen
    assert r['ew_err_aa'] is not None
    assert r['ew_boot_lo_aa'] is not None and r['ew_boot_hi_aa'] is not None
    assert 'closed-form' in msgs[0]['message'] and 'bootstrap' in msgs[0]['message']


def test_t65_reproducibility_and_seed_isolation():
    # T-66-lite: same input + same seed ⇒ byte-identical; changing the seed ⇒ the bootstrap column changes, the closed-form column does not
    lam, flux, sig = _clean_line(seed=SEED)
    kw = dict(n_boot=12, err_seed=SEED)
    r1 = LN.measure_line(lam, flux, sig, 6500.0, 'emission', **kw)
    r2 = LN.measure_line(lam, flux, sig, 6500.0, 'emission', **kw)
    assert json.dumps(r1, sort_keys=True) == json.dumps(r2, sort_keys=True)
    assert r1['rng_algo'] == 'pcg64' and r1['n_boot'] == 12
    r3 = LN.measure_line(lam, flux, sig, 6500.0, 'emission',
                         n_boot=12, err_seed=SEED + 1)
    assert r3['ew_boot_lo_aa'] != r1['ew_boot_lo_aa']      # The bootstrap column changes
    for k in ('ew_err_aa', 'ew_err_terms', 'lambda_obs_vac_aa', 'fwhm_obs_aa'):
        assert r1[k] == r3[k]                              # The closed-form/covariance columns unchanged


# ⑤ CA-44 line-side tiers: ④ the snr gate / ① convergence / the budget fallback

def test_ca44_4_snr_gate_nondetection():
    lam = _axis()
    u = np.log(lam)
    rng = np.random.default_rng(SEED)
    sig = np.full(lam.size, 100.0)               # SNR_res ≈ 1.7 < the threshold 3
    fl = 100.0 + 20.0 * np.exp(-0.5 * ((u - math.log(6500.0)) / 8e-4) ** 2) \
        + rng.normal(0.0, 100.0, lam.size)
    r = LN.measure_line(lam, fl, sig, 6500.0, 'emission', n_boot=0,
                        err_seed=SEED)
    assert r['detected'] is False                # Not fitted (F-68)
    assert r['snr_res'] < C_LINE_SNR_MIN
    assert r['upper_limit_3sigma'] > 0           # 3σ upper limit (count exempt from the pairable-rows requirement)
    # §3.9.3.1's "σ_W takes the total term of F-41/F-96": in the nodetect case the continuum is available ⇒
    # upper limit = 3·√(photon² + continuum²) (no longer the single 3·photon term)
    win = LN.select_window(lam, 6500.0, 'emission')
    t0 = LN._ew_terms(win, lam, fl, sig,
                      LN.baseline_fit(lam, fl, sig,
                                      LN._sideband_idx(lam, win),
                                      np.arange(lam.size), 1),
                      LN._grad(lam))
    ul_expect = 3.0 * math.sqrt(t0['photon'] ** 2 + t0['continuum'] ** 2)
    assert abs(r['upper_limit_3sigma'] / ul_expect - 1.0) < 1e-12
    assert r['upper_limit_3sigma'] > 3.0 * t0['photon']   # The total term > the photon term alone
    assert r['err_source']['upper_limit_3sigma'] == 'count'
    for k in ('ew_obs_aa', 'ew_err_aa', 'lambda_obs_vac_aa', 'line_flux'):
        assert r[k] is None                      # The error keys/value keys null + CA-44④
    assert r['err_source']['ew_obs_aa'] == 'none'
    assert any(w['code'] == 'CA-44' and w.get('reason') == 'snr_res_below_gate'
               for w in r['warnings'])
    assert r['null_reason'] and 'not detected' in r['null_reason'].lower()


def test_ca44_1_nonconvergence_flagged():
    # Hitting max_nfev ⇒ status=0 ⇒ CA-44① (reverse injection by squeezing C_NFEV_MAX down to 1)
    lam, flux, sig = _clean_line()
    orig = LN.C_NFEV_MAX
    LN.C_NFEV_MAX = 1
    try:
        r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                            err_seed=SEED)
        assert r['engine_status']['status'] == 0
        assert any(w['code'] == 'CA-44' and 'did not converge' in w['message'].lower()
                   for w in r['warnings'])
    finally:
        LN.C_NFEV_MAX = orig


def test_budget_fallback_boot_budget_applied():
    lam, flux, sig = _clean_line()
    r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=10 ** 6,
                        budget_left=12, err_seed=SEED)
    assert r['n_boot'] == 12 and r['n_boot'] < 10 ** 6
    assert r['boot_budget_applied'] is True       # F-95③ fallback + CA-44③
    assert any(w.get('reason') == 'boot_budget' for w in r['warnings'])


def test_voigt_disabled_and_bad_kind():
    lam, flux, sig = _clean_line()
    with pytest.raises(LN.LineError) as ei:
        LN.measure_line(lam, flux, sig, 6500.0, 'emission', profile='voigt',
                        n_boot=0)
    assert ei.value.details['reason'] == 'voigt_disabled_no_r'   # F-39/T-22
    with pytest.raises(LN.LineError):
        LN.measure_line(lam, flux, sig, 6500.0, None, n_boot=0)  # F-66 required
    assert C_MAX_COMPONENTS >= 2                                 # gauss2 accommodates it


def test_velocity_family_slots_p3c():
    lam, flux, sig = _clean_line()
    r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                        err_seed=SEED)
    for k in ('vel_fwhm_kms', 'vel_shift_kms', 'fwhm_intr_aa', 'z_fit'):
        assert r[k] is None                       # M-6: the velocity family left as a slot for P3c
    assert 'M-6' in r['velocity_family_note']
    assert 'TXT-8' in r['width_note']             # Footnote that the observed width is not the intrinsic width


# ⑥ F-71 curve of growth

def test_f71_n_coef_derived_not_copied():
    # Derived in place, no copying secondhand values: m_e c²/(π e²) recomputed from scipy.constants (cgs)
    # × the Å↔cm conversion (W_mÅ→1e-11 cm, λ0²→1e-16 cm²) pins N_COEF_CGS
    from scipy.constants import c, e, m_e
    me_g, c_cms = m_e * 1e3, c * 1e2
    e_esu = e * 2.99792458e9                      # C → statC（c_m/s ×10）
    k_cgs = me_g * c_cms ** 2 / (math.pi * e_esu ** 2)   # cm⁻¹
    assert abs(k_cgs * 1e5 / LN.N_COEF_CGS - 1.0) < 1e-3


def test_f71_linear_regime_and_sigma_scaling():
    ew, ew_err = 1.0, 0.1
    g = LN.growth_curve([{'species': 'mg_ii', 'lambda0_rest_aa': 2796.0,
                          'f_osc': 0.3, 'ew_obs_aa': ew, 'ew_err_aa': ew_err}])
    n_expect = LN.N_COEF_CGS * ew * 1e3 / (2796.0 ** 2 * 0.3)
    assert abs(g['column_density'] / n_expect - 1.0) < 1e-12
    assert abs(g['column_density_err'] / (n_expect * ew_err / ew) - 1.0) < 1e-12
    assert g['err_source'] == 'delta_method' and not g['saturated']
    # f missing ⇒ only EW reported (a written reason in the note, no passing off)
    g2 = LN.growth_curve([{'species': 'x', 'lambda0_rest_aa': 3000.0,
                           'f_osc': None, 'ew_obs_aa': 0.5,
                           'ew_err_aa': 0.05}])
    assert g2['column_density'] is None and g2['err_source'] == 'none'
    assert 'oscillator strength' in g2['per_line'][0]['note'].lower()


def test_f71_saturation_lower_bound_ca27():
    # The mutual difference of the N inferred from two lines of the same ion > C_COG_TOL_RATIO ⇒ saturated: only a lower limit reported, σ null
    lines = [{'species': 'mg_ii', 'lambda0_rest_aa': 2796.0, 'f_osc': 0.3,
              'ew_obs_aa': 1.0, 'ew_err_aa': 0.05},
             {'species': 'mg_ii', 'lambda0_rest_aa': 2803.0, 'f_osc': 0.15,
              'ew_obs_aa': 2.4, 'ew_err_aa': 0.05}]
    g = LN.growth_curve(lines)
    assert g['saturated'] is True
    assert g['column_density'] is None and g['column_density_err'] is None
    n1 = LN.N_COEF_CGS * 1.0e3 / (2796.0 ** 2 * 0.3)
    n2 = LN.N_COEF_CGS * 2.4e3 / (2803.0 ** 2 * 0.15)
    assert (max(n1, n2) - min(n1, n2)) / min(n1, n2) > 0.3
    assert abs(g['column_density_lower_bound'] / min(n1, n2) - 1.0) < 1e-12
    assert any(w['code'] == 'CA-27' for w in g['warnings'])
    assert g['ca27'] and 'lower limit' in g['ca27'].lower()


def test_f71_bootstrap_quantiles_curved_branch():
    # The curved segment: symmetric forbidden ⇒ the bootstrap's 16/84 quantiles (the boot_ews replica interface)
    lines = [{'species': 'mg_ii', 'lambda0_rest_aa': 2796.0, 'f_osc': 0.3,
              'ew_obs_aa': 1.0, 'ew_err_aa': 0.1}]
    boot = [np.random.default_rng(SEED).normal(1.0, 0.1, 200)]
    g = LN.growth_curve(lines, boot_ews=boot)
    assert g['err_source'] == 'bootstrap'
    assert g['column_density_err_lo'] >= 0 and g['column_density_err_hi'] > 0


# ⑧ P0 regression: _sideband_idx's sideband direction (F-36's "C_BASE_SIDE points on each side of the line region")

def _coarse_wide_spec(profile, fwhm_aa, center=6700.0, A=20.0, c0=100.0,
                      dlam=4.0, seed=SEED):
    "Coarse sampling (Δλ≈4 Å) + a broad-line synthetic spectrum. Wavelength axis 6540–6848 Å: each side has ≥C_BASE_SIDE unmasked points outside the window (avoiding C_MASK_ABS_TABLE's 6867+ and the airglow table). Returns (lam, flux, sig, ew_trunc_true): ew_trunc_true = A/c0·∫_win shape dλ (the analytic truth truncated to the line window — F-36's measure is the in-window integral; the infinite-wing analytic EW is not a measurable target, and F-96④ explicitly preserves the window-width-dependent behavior)"
    lam = np.arange(6540.0, 6852.0, dlam)
    u = np.log(lam)
    if profile == 'gauss':
        s = fwhm_aa / (2.3548200700252868 * center)
        shape = np.exp(-0.5 * ((u - math.log(center)) / s) ** 2)
    else:
        g = fwhm_aa / (2.0 * center)
        shape = 1.0 / (1.0 + ((u - math.log(center)) / g) ** 2)
    rng = np.random.default_rng(seed)
    flux = c0 + A * shape + rng.normal(0.0, 1.0, lam.size)
    sig = np.full(lam.size, 1.0)
    win = LN.select_window(lam, center, 'emission')
    widx = np.flatnonzero(LN._window_mask(lam, win))
    ew_trunc = (A / c0) * float(np.sum(shape[widx] * LN._grad(lam)[widx]))
    return lam, flux, sig, ew_trunc


def test_p0_sideband_idx_strictly_outside_window():
    # A single-point pin for the direction regression: the lo side's sideband all outside the window (λ < win.lo), the hi side all λ > win.hi
    lam = _axis()
    win = LN.select_window(lam, 6500.0, 'emission')
    idx = LN._sideband_idx(lam, win, n_side=10)   # Returns the concatenated list: the first 10 lo, the last 10 hi
    lo_idx, hi_idx = idx[:10], idx[-10:]
    assert np.all(lam[lo_idx] < win['lo']) and np.all(lam[hi_idx] > win['hi'])


def test_p0_coarse_sampling_wide_line_ew_recovery():
    # Before the fix (the lo edge scanned inward into the window, the sideband pressed onto the line wing): gauss FWHM=30 ⇒ EW −52%,
    # lorentz FWHM=40 ⇒ −84% (measured reproduction in this repo); after the fix gauss recovers to <5%.
    lam, flux, sig, ew_true = _coarse_wide_spec('gauss', 30.0)
    r = LN.measure_line(lam, flux, sig, 6700.0, 'emission', profile='gauss1',
                        n_boot=0, err_seed=SEED)
    assert abs(r['fwhm_obs_aa'] / 30.0 - 1.0) < 0.10      # Width recovery
    assert abs(r['ew_obs_aa'] / ew_true - 1.0) < 0.05     # Measured −1.4% after the fix

    # lorentz FWHM=40: after-fix vs truncated-window truth residual −14% (measured in this repo). Root cause
    # (registered under the §10.1 meta-criterion, not hand-waving): the lorentz broad wings (γ=20 Å) extend beyond F-36's line window and
    # mix into the fixed sideband (wing remainder +4.0 ≈ 4σ at the window edge, sideband mean +1.29 ≈ 1.3σ); the sideband's
    # poly baseline is systematically raised by ~1.5% ⇒ amplified by the (Δλ−W) leverage into −14%. This is F-36's
    # fixed-sideband design's physical limit as an estimator for Lorentzian wings (F-96④ explicitly preserves the window-width-dependent behavior),
    # not a direction defect; the tolerance is 20% from the residual ×1.5. The infinite-wing analytic EW (12.57 Å) is not
    # a measurable target of this measure and is not used as a comparison baseline.
    lam2, flux2, sig2, ew_true2 = _coarse_wide_spec('lorentz', 40.0)
    r2 = LN.measure_line(lam2, flux2, sig2, 6700.0, 'emission', profile='lorentz',
                         n_boot=0, err_seed=SEED)
    assert abs(r2['fwhm_obs_aa'] / 40.0 - 1.0) < 0.10
    assert abs(r2['ew_obs_aa'] / ew_true2 - 1.0) < 0.20   # Measured −14.0%


def test_p0_sideband_gate_e04_true_triggers():
    # The E-04 insufficient-sideband-points gate restored to a genuine trigger (before the fix, with the lo edge scanned inside the window that side never fired):
    # Fewer than C_BASE_SIDE points outside the window on each side ⇒ E-04
    lam = np.arange(6440.0, 6562.0, 4.0)   # Only ~5+5 points outside the window 6460–6540
    u = np.log(lam)
    flux = 100.0 + 20.0 * np.exp(-0.5 * ((u - math.log(6500.0)) / 1e-4) ** 2)
    sig = np.full(lam.size, 1.0)
    with pytest.raises(LN.LineError) as ei:
        LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0)
    assert ei.value.code == 'E-04'
    assert 'too few points in the baseline side band' in str(ei.value)


# ⑨ P1-3: F-41/F-55's adjacent-pixel-correlation inflation

def test_f41_correlated_pixels_inflate_closed_form():
    # The AR(1)(ρ≈0.5) synthetic spectrum vs the same spectrum with white noise: the closed-form photon and total terms must be multiplied by
    # √((1+ρ)/(1−ρ)) (F-41's "inflate per F-55 when adjacent pixels are correlated"; F-55's existing convention:
    # no inflation when ρ is not evaluable or ≤C_RHO_MIN). The same noise realization, with only its correlation structure changed.
    from specphot.constants import C_RHO_MIN
    lam = _axis()
    u = np.log(lam)
    shape = 20.0 * np.exp(-0.5 * ((u - math.log(6500.0)) / 8e-4) ** 2)
    rng = np.random.default_rng(SEED)
    eps = rng.normal(0.0, 1.0, lam.size)
    rho_true = 0.5
    ar = np.empty_like(eps)
    ar[0] = eps[0] / math.sqrt(1.0 - rho_true ** 2)
    for i in range(1, lam.size):                 # AR(1): σ constant at 1, lag-1 ρ=0.5
        ar[i] = rho_true * ar[i - 1] + eps[i]
    sig = np.full(lam.size, 1.0)
    r_w = LN.measure_line(lam, 100.0 + shape + eps, sig, 6500.0, 'emission',
                          n_boot=0, err_seed=SEED, baseline_order=0)
    r_a = LN.measure_line(lam, 100.0 + shape + ar, sig, 6500.0, 'emission',
                          n_boot=0, err_seed=SEED, baseline_order=0)
    infl_expect = math.sqrt((1.0 + rho_true) / (1.0 - rho_true))
    assert r_a['rho_used'] is not None and r_a['rho_used'] > C_RHO_MIN
    # The inflation factor is self-consistent with the echoed rho_used (rho_lag1 is estimated on the line-containing spectrum, where the line-containing signal's
    # correlation contributes — the same estimator as the whitening path's F-92; hence the assertion is against the echoed value, not the true value 0.5)
    infl_echo = math.sqrt((1.0 + r_a['rho_used']) / (1.0 - r_a['rho_used']))
    # The photon term's inflation visible (same noise power ⇒ the white-noise photon term is the baseline; C differs by <0.1%)
    assert abs(r_w['ew_err_terms']['photon']
               / (r_a['ew_err_terms']['photon'] / infl_echo) - 1.0) < 0.02
    assert infl_echo > infl_expect * 0.9               # The inflation direction and magnitude are correct
    assert r_a['ew_err_aa'] > r_w['ew_err_aa'] * 1.2      # The total term's inflation visible
    assert 'F-55' in (r_a.get('ew_err_note') or '')       # The note states the inflation
    # ρ ≤ C_RHO_MIN (white-noise spectrum) ⇒ no inflation, no note
    assert r_w['rho_used'] is None or r_w['rho_used'] <= C_RHO_MIN
    assert 'ew_err_note' not in r_w
    # line_flux (emission line) inflated by the same formula
    assert r_a['line_flux_err'] > r_w['line_flux_err'] * 1.2


# ⑩ P1-5: F-62③'s over-limit cond_2 order reduction / measurement refusal for the baseline

def _dup_lambda_sideband_spec():
    'Pathological sideband construction: massive repetition of sideband λ ⇒ the Chebyshev design matrix numerically rank-deficient (cond=inf > C_COND_MAX); recovered after reducing to a full-rank order. The window 6499.5–6500.5 does not hit the mask tables.'
    lam = np.sort(np.concatenate([
        np.repeat(6499.5 - np.arange(5) * 1e-3, 10),   # The left sideband has only 5 distinct λ
        np.linspace(6499.5, 6500.5, 30),
        np.repeat(6500.5 + np.arange(5) * 1e-3, 10)]))
    flux = np.full(lam.size, 100.0)
    sig = np.full(lam.size, 1.0)
    return lam, flux, sig


def test_f62_cond_max_order_reduction_ca20():
    from specphot.constants import C_COND_MAX
    lam, flux, sig = _dup_lambda_sideband_spec()
    r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', baseline_order=7,
                        half_width=0.5, n_boot=0, err_seed=SEED)
    assert r['baseline']['order'] < 7                   # The automatic order reduction happened
    assert r['baseline']['cond_2'] <= C_COND_MAX        # After reduction the cond meets the bar
    ca20 = [w for w in r['warnings'] if w['code'] == 'CA-20']
    assert ca20 and all('automatically downgraded' in w['message'] for w in ca20)
    assert r['detected'] and r['ew_err_aa'] is not None  # The order reduction does not block the measurement


def test_f62_cond_max_order_zero_still_over_rejects_e14():
    # Still over at order 0 (a constant baseline, cond always 1) ⇒ refuse the measurement with E-14 (F-62③'s last branch).
    # At order 0 the cond cannot numerically exceed 1e8; the branch's reachability is verified with the same threshold-squeezing injection approach as CA-44①.
    lam, flux, sig = _clean_line()
    orig = LN.C_COND_MAX
    LN.C_COND_MAX = 0.5
    try:
        with pytest.raises(LN.LineError) as ei:
            LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0)
    finally:
        LN.C_COND_MAX = orig
    assert ei.value.code == 'E-14'
    assert ei.value.details['reason'] == 'baseline_cond_max'


# ⑪ P2 highlights: CA-44 reason signatures / the NaN guard / the EW=0 guard / tiering pinned at source

def test_p2_ca44_reason_signs_and_nonfinite_guards():
    # ① Closed-form fallback to bootstrap: CA-44 carries reason='closed_fallback_bootstrap'
    lam, flux, sig = _clean_line()
    orig_bf = LN.baseline_fit

    def patched_bf(*a, **k):
        b = orig_bf(*a, **k)
        b['cov'] = None                          # The simulated sideband covariance unavailable
        return b

    LN.baseline_fit = patched_bf
    try:
        r = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=10,
                            err_seed=SEED)
    finally:
        LN.baseline_fit = orig_bf
    w1 = [x for x in r['warnings']
          if x.get('reason') == 'closed_fallback_bootstrap']
    assert len(w1) == 1 and w1[0]['code'] == 'CA-44'

    # ② fwhm_obs_err_aa's delta_method non-finite ⇒ null + CA-44②
    # (injecting a covariance with off-diagonal NaNs: the finite diagonal keeps the chained path reachable, and the quadratic form produces NaN)
    orig_cfj = LN._cov_from_jac

    def patched_cfj(M, dof):
        cov = np.eye(M.shape[1])
        if cov.shape[0] >= 2:
            cov[0, 1] = cov[1, 0] = np.nan
        return cov, None

    LN._cov_from_jac = patched_cfj
    try:
        r2 = LN.measure_line(lam, flux, sig, 6500.0, 'emission', n_boot=0,
                             err_seed=SEED)
    finally:
        LN._cov_from_jac = orig_cfj
    assert r2['fwhm_obs_err_aa'] is None        # NaN never escapes (F-93③)
    assert any(x.get('reason') == 'derived_err_nonfinite'
               for x in r2['warnings'])

    # ③ depth's delta_method non-finite (σ NaN) ⇒ null + CA-44②
    # (the depth_err_unavailable reason signature, P2b②)
    orig_dg = LN._depth_grad
    LN._depth_grad = lambda theta, *a, **k: np.full(np.asarray(theta).size,
                                                    np.nan)
    try:
        r3 = LN.measure_line(lam, flux, sig, 6500.0, 'absorption', n_boot=0,
                             err_seed=SEED)
    finally:
        LN._depth_grad = orig_dg
    assert r3['depth'] is not None              # The value key present, the error key null
    assert r3['depth_err_lo'] is None and r3['depth_err_hi'] is None
    w3 = [x for x in r3['warnings']
          if x.get('reason') == 'depth_err_unavailable']
    assert len(w3) == 1 and w3[0]['code'] == 'CA-44'


def test_f71_zero_ew_line_family_guard():
    # EW=0 (nondetection) lines do not enter the column-density family: before the fix the (max−min)/min division by zero crashed and
    # the inverse variance 1/σ_N² divided by zero; after the fix the line reports only EW + a written reason, and the family still emits numbers as usual
    lines = [{'species': 'mg_ii', 'lambda0_rest_aa': 2796.0, 'f_osc': 0.3,
              'ew_obs_aa': 0.0, 'ew_err_aa': 0.05},
             {'species': 'mg_ii', 'lambda0_rest_aa': 2803.0, 'f_osc': 0.15,
              'ew_obs_aa': 1.0, 'ew_err_aa': 0.1}]
    g = LN.growth_curve(lines)
    assert g['per_line'][0]['column_density'] is None
    assert 'does not enter the column-density family' in g['per_line'][0]['note'].lower()
    assert g['saturated'] is False
    n_expect = LN.N_COEF_CGS * 1.0e3 / (2803.0 ** 2 * 0.15)
    assert abs(g['column_density'] / n_expect - 1.0) < 1e-12


def test_p1_ca27_grouped_as_err_in_results_js():
    # §5.4's last tiering row: the error family = CA-06/21/22/27/44/47 ⇒ CA-27 ∈ 'err'
    # (P1-2 review fix: the original 'approx' classification violated the tiering authority row)
    import os
    p = os.path.join(os.path.dirname(__file__), '..', '..', 'frontend',
                     'js', 'specphot', 'results.js')
    with open(p, encoding='utf-8') as f:
        rs = f.read()
    assert "'CA-27': 'err'" in rs
    assert "'CA-27': 'approx'" not in rs


# ⑦ Constants and engine static discipline (the same source-level scan as T-79①/T-59, S3 side)

def test_engine_discipline_static_scan():
    # The same discipline as T-59/T-79① (S3 side): all least_squares calls are trf,
    # no loss=/f_scale/method='lm'/dogbox/curve_fit call sites (AST level)
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(LN))
    n_ls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, 'id', '') \
                == 'least_squares':
            n_ls += 1
            kws = {kw.arg for kw in node.keywords}
            assert 'method' in kws or any(
                isinstance(kw.value, ast.Constant) and kw.value.value == 'trf'
                for kw in node.keywords) or _has_trf_kwarg(node)
            assert 'loss' not in kws and 'f_scale' not in kws
    assert n_ls >= 2
    src = inspect.getsource(LN)
    assert "method='trf'" in src
    for bad in ("method='lm'", "method='dogbox'", 'curve_fit('):
        assert bad not in src


def _has_trf_kwarg(node):
    return any(kw.arg == 'method' and getattr(kw.value, 'value', None) == 'trf'
               for kw in node.keywords)


def test_default_window_constant_echo():
    assert C_LINE_WIN == 40.0          # §7.10's default half-width (F-35)
    lam = _axis()
    win = LN.select_window(lam, 6500.0, 'emission')
    assert win['lo'] == 6500.0 - C_LINE_WIN and win['hi'] == 6500.0 + C_LINE_WIN
