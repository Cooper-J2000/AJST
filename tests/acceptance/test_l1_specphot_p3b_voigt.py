'L1: specphot P3b/P3c\'s pure-function layer — the voigt profile (F-39/F-40) + sky subtraction (F-86). P3b · voigt (§9\'s P3b row / F-39 / F-40 / T-22): - _voigt_profile\'s analytic properties: the gauss limit (γ→0), the lorentz limit (σ→0), the Olivero–Longbothum FWHM approximation checked point by point against the numerical FWHM (<0.1%), peak normalization (the line-center value = 1), and A\'s semantics under unit peaks consistent with gauss/lorentz. - The gate (this phase\'s delivery form): the whole catalog lacks R (r_source=\'none\', M-4 unfinished) ⇒ the voigt refusal stands (E-14, reason=voigt_disabled_no_r, copy aligned with F-39\'s original + TXT-8); with R available (a synthetic fixture\'s user-side R) ⇒ the numeric path recovers (center/EW/FWHM). - F-40: never integrating the VoigtFit package itself — a static scan confirms lines.py contains no VoigtFit string, and voigt goes through scipy.special (an existing dependency, zero new, ST-6/ST-14). P3c · sky_subtract (F-86 / U-31=\'subtract\' / CA-37 / F-58 / T-51\' last branch): - The true-unlock verdict: depends only on the C_MASK_EMIS_TABLE constant and the spectrum data (not on M-6\'s line-table frames/f values) ⇒ the real implementation per the original; atmospheric absorption bands are always masked (F-72①). - A synthetic sky line (the [O I] 5577 nominal center) is successfully subtracted: the residual RMS ratio < C_SKY_RESID_FLOOR, sky_subtracted=True, the subtracted segment out of the mask, and the science line\'s EW recovered. - No sky line / co-located with the science line ⇒ fall back to the mask + reverted=True (the caller raises CA-37, never claiming "subtracted"). - The read-only discipline: the input arrays are byte-for-byte unchanged. Meta-criteria (§10.1): seed = 20260927; pure functions, runnable without the database, read-only. Geometric discipline same as test_l1_specphot_lines.py: synthetic spectra avoid the atmospheric absorption bands.'
import math
import os
import sys

import numpy as np
import pytest

from specphot import lines as LN
from specphot.constants import (C_MASK_ABS_TABLE, C_MASK_EMIS_TABLE,
                                C_SKY_RESID_FLOOR)

SEED = 20260927


def _lam(lo=6300.0, hi=6700.0, n=2000):
    return np.linspace(lo, hi, n)


# P3b · voigt: _voigt_profile's analytic properties

def test_voigt_limits_gauss_and_lorentz():
    'Limit properties: γ→0 degenerates to a Gaussian, σ→0 to a Lorentzian (the same peak-normalization convention).'
    x = np.linspace(-6.0, 6.0, 12001)
    v_g = LN._voigt_profile(x, 0.5, 1e-10)
    g = np.exp(-0.5 * (x / 0.5) ** 2)
    assert float(np.max(np.abs(v_g - g))) < 1e-6
    v_l = LN._voigt_profile(x, 1e-10, 1.0)
    lo = 1.0 / (1.0 + x ** 2)
    assert float(np.max(np.abs(v_l - lo))) < 1e-6


def test_voigt_fwhm_olivero_longbothum_numeric():
    'The O-L approximate FWHM vs the numerically computed full width at half maximum: point-by-point <0.1% across the γ/σ ratio grid (a numerical-algebra property derivable in place, not an extrapolation from literature values).'
    x = np.linspace(-60.0, 60.0, 240001)
    for sig, gam in ((1.0, 1e-3), (1.0, 0.3), (1.0, 1.0), (1.0, 3.0),
                     (0.2, 1.0), (3.0, 0.1)):
        v = LN._voigt_profile(x, sig, gam)
        above = x[v >= 0.5]
        fwhm_num = float(above[-1] - above[0])
        rel = abs(LN._voigt_fwhm_u(sig, gam) - fwhm_num) / fwhm_num
        assert rel < 1e-3, (sig, gam, rel)


def test_voigt_peak_normalized_and_fwhm_grad():
    'Peak-normalized (line center = 1); the O-L gradient agrees with the central difference (the delta_method Jacobian convention of fwhm_err, F-95①).'
    assert float(LN._voigt_profile(0.0, 0.5, 0.8)) == 1.0
    w, g, h = 0.047, 0.041, 1e-7
    fd_w = (LN._voigt_fwhm_u(w + h, g) - LN._voigt_fwhm_u(w - h, g)) / (2 * h)
    fd_g = (LN._voigt_fwhm_u(w, g + h) - LN._voigt_fwhm_u(w, g - h)) / (2 * h)
    ana_w, ana_g = LN._voigt_fwhm_u_grad(w, g)
    assert abs(ana_w - fd_w) / abs(fd_w) < 1e-6
    assert abs(ana_g - fd_g) / abs(fd_g) < 1e-6


def test_voigt_not_voitfit_integration_f40():
    'F-40: integrating VoigtFit itself is forbidden — the lines.py source contains no VoigtFit mention (scipy.special is an existing dependency, zero additions).'
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    with open(os.path.join(root, 'backend', 'specphot', 'lines.py'),
              encoding='utf-8') as f:
        src = f.read()
    code = '\n'.join(line.split('#', 1)[0] for line in src.splitlines())
    assert 'VoigtFit' not in code
    assert 'scipy.special.voigt_profile' in src


# P3b · voigt: the gate's two states (F-39/T-22's backend half)

def _voigt_spec(seed=SEED, r_resolution=5000.0):
    'A synthetic voigt emission line (σ_u=4e-4, γ_u=2e-4 @6500 Å) + white noise.'
    lam = _lam()
    rng = np.random.default_rng(seed)
    u = np.log(lam)
    prof = LN._voigt_profile(u - math.log(6500.0), 4e-4, 2e-4)
    flux = 100.0 + 20.0 * prof + rng.normal(0, 0.5, lam.size)
    return lam, flux, np.full(lam.size, 0.5)


def test_voigt_gate_no_r_reject_f39_t22():
    "Gated state: no R ⇒ E-14 voigt_disabled_no_r (the copy aligned with F-39's original text: observed width + TXT-8); this is the only reachable branch under the whole-catalog status quo (r_source='none', M-4 not completed), and also T-22's backend half."
    lam, flux, sg = _voigt_spec()
    with pytest.raises(LN.LineError) as ei:
        LN.measure_line(lam, flux, sg, 6500.0, 'emission', profile='voigt')
    assert ei.value.code == 'E-14'
    assert ei.value.details['reason'] == 'voigt_disabled_no_r'
    assert 'observed width' in ei.value.reason.lower() and 'TXT-8' in ei.value.reason
    assert 'F-39' in ei.value.reason


def test_voigt_with_r_recovers_line():
    'Unlocked state (a synthetic R, a fixture rather than in-catalog data): center/width/amplitude recovery; the width still reported as the observed width (F-39: no deconvolution — the TXT-8 footnote key remains); θ has 4 parameters per component (w+g).'
    lam, flux, sg = _voigt_spec()
    res = LN.measure_line(lam, flux, sg, 6500.0, 'emission', profile='voigt',
                          r_resolution=5000.0, n_boot=0)
    assert res['profile'] == 'voigt'
    assert abs(res['lambda_obs_vac_aa'] - 6500.0) < 0.5
    fwhm_true = 6500.0 * LN._voigt_fwhm_u(4e-4, 2e-4)
    assert abs(res['fwhm_obs_aa'] - fwhm_true) / fwhm_true < 0.1
    assert set(res['params']) >= {'A0', 'u00', 'w0', 'g0'}
    assert res['width_note'] == LN._TXT8            # The width is still the observed width (F-39)


# P3c · sky_subtract (F-86): two states + read-only

def _sky_win(lam_center=5500.0, half=60.0):
    win = LN.select_window(_lam(4900.0, 6200.0, 2600), lam_center, 'emission',
                           half_width=half)
    return win


def _sky_spec(with_sky=True, sky_at_sci=False, seed=SEED):
    lam = _lam(4900.0, 6200.0, 2600)
    rng = np.random.default_rng(seed)
    sci_c = 5577.0 if sky_at_sci else 5500.0
    sci = 3e-15 * np.exp(-0.5 * ((lam - sci_c) / 12.0) ** 2)
    sky = (8e-15 * np.exp(-4 * math.log(2) * ((lam - 5577.3) / 2.2) ** 2)
           if with_sky else 0.0)
    flux = 1e-14 + sci + sky + rng.normal(0, 2e-17, lam.size)
    return lam, flux, np.full(lam.size, 2e-17) * 1.5


def test_sky_subtract_success_recovers_ew():
    "Success branch: the synthetic [O I] 5577 sky line is subtracted (RMS ratio < C_SKY_RESID_FLOOR), the subtracted segment leaves the mask, and the science line's EW is recovered (checked against the mask path and the analytic truth)."
    lam, flux, sg = _sky_spec()
    win = LN.select_window(lam, 5500.0, 'emission', half_width=60.0)
    flux_out, win_new, info = LN.sky_subtract(lam, flux, sg, win)
    assert info['sky_subtracted'] and not info['reverted']
    assert info['rms_ratio'] < C_SKY_RESID_FLOOR
    assert info['n_sky_lines'] == 1
    kept = {s['reason'] for s in win['excluded'] if 'sky emission' in s['reason']}
    left = {s['reason'] for s in win_new['excluded'] if 'sky emission' in s['reason']}
    assert left < kept                                   # The subtracted segment leaves the mask
    # EW check: the subtraction path recovers the analytic truth amp·√(2π)·σ/C0 = 9.02 Å
    res_s = LN.measure_line(lam, flux, sg, 5500.0, 'emission', half_width=60.0,
                            sky_handling='subtract', n_boot=0)
    res_m = LN.measure_line(lam, flux, sg, 5500.0, 'emission', half_width=60.0,
                            sky_handling='mask', n_boot=0)
    assert abs(res_s['ew_obs_aa'] - 9.02) < 0.5
    assert res_s['sky_subtract']['sky_subtracted'] is True
    assert abs(res_s['ew_obs_aa'] - 9.02) <= abs(res_m['ew_obs_aa'] - 9.02) + 0.2


def test_sky_subtract_no_skyline_reverts_ca37():
    'T-51\'s last branch: calling subtract on a spectrum with no artificial sky lines ⇒ nothing to subtract ⇒ fall back to the mask + reverted=True (CA-37 hung by the measure_line caller), and it must not be claimed "already subtracted".'
    lam, flux, sg = _sky_spec(with_sky=False)
    win = LN.select_window(lam, 5500.0, 'emission', half_width=60.0)
    flux_out, win_new, info = LN.sky_subtract(lam, flux, sg, win)
    assert info['reverted'] and not info['sky_subtracted']
    assert np.array_equal(flux_out, flux)                # Returned as-is
    res = LN.measure_line(lam, flux, sg, 5500.0, 'emission', half_width=60.0,
                          sky_handling='subtract', n_boot=0)
    codes = [w['code'] for w in res['warnings']]
    assert 'CA-37' in codes
    assert any('must not be described' in w['message'].lower() and 'CA-37' in w['message']
               for w in res['warnings'] if w['code'] == 'CA-37')


def test_sky_subtract_sci_line_coincident_kept_masked():
    "The science line center within <5 Å of the [O I] nominal center (source and sky co-located, inseparable) ⇒ the segment conservatively keeps the mask, and the science line is not absorbed into the subtraction model (F-86's last sentence: using the subtraction result to back out the source's line flux is forbidden)."
    lam, flux, sg = _sky_spec(sky_at_sci=True)
    win = LN.select_window(lam, 5577.0, 'emission', half_width=60.0)
    _f, _w, info = LN.sky_subtract(lam, flux, sg, win)
    assert info['reverted'] and not info['sky_subtracted']


def test_sky_subtract_readonly_inputs():
    'RO discipline: sky_subtract does not modify the input arrays (success branch).'
    lam, flux, sg = _sky_spec()
    win = LN.select_window(lam, 5500.0, 'emission', half_width=60.0)
    f0, w0 = flux.copy(), {k: (list(v) if isinstance(v, list) else v)
                           for k, v in win.items()}
    LN.sky_subtract(lam, flux, sg, win)
    assert np.array_equal(flux, f0)
    assert all(s in w0['excluded'] for s in win['excluded'])


def test_abs_band_never_subtracted():
    'F-72①: atmospheric-absorption-band segments are not on the sky_subtract pathway — when the line window contains abs segments (no emis segments), nothing to subtract falls back to the mask, and the abs segments stay in excluded as-is (the wording untouched).'
    lam = _lam(6600.0, 7000.0, 800)                     # The window [6710,6890] contains the O₂ B band
    flux = np.full(lam.size, 1e-14)
    sg = np.full(lam.size, 2e-17)
    win = LN.select_window(lam, 6800.0, 'emission', half_width=90.0)
    assert any('atmospheric absorption' in s['reason'] for s in win['excluded'])
    _f, win_new, info = LN.sky_subtract(lam, flux, sg, win)
    assert info['reverted'] and not info['sky_subtracted']
    assert any('atmospheric absorption' in s['reason'] for s in win_new['excluded'])
    assert not any('sky emission' in s['reason'] for s in win_new['excluded'])
