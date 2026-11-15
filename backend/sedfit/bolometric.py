"M5: the pseudo-Bolometric light curve (pseudo-bolometric light curve; design spec §3-M5). For each epoch, call sedfit.builder.build_sed for the SED points and produce three quantities: L_obs — the trapezoidal integral of F_λ over the observer-frame 3000–24000 Å (≈U–K) window × 4πD_L² (Nicholl 2018's definition; no extrapolation, no K-correction; radio/X-ray points outside the window are excluded, lest trapezoid areas spanning frequency gaps inflate the luminosity; the actual integral coverage is recorded per result in lambda_lobs_range_a); L_bb — the single-blackbody quick fit (a χ² grid over T + a linear least squares for (R/D)², no MCMC, speed first) extrapolated to 0–∞: L_bb = 4πR²σT⁴. Given only when z is available and ≥3 detected bands fall in the optical window (1500–30000 Å); L_bc — the Lyman, Bersier & James 2014 (MNRAS 437, 3848) color→BC empirical cross-check (coefficients in _BC_FITS, each taken from that paper's arXiv:1311.1946 source file's Eqs. 3–4 and Tables 2–4, never second-hand transcribed). BC_x = M_bol − M_x (x is the color's leading band, the Vega system; BC is the full-Boltzmann correction including the UV contribution). When a color falls outside the fit range it is still computed but flagged bc_extrapolated with a warning. Without z: L_obs/L_bb/L_bc are all None, noted in warnings (§4.3's convention)."
import math

import numpy as np

from models import Transient, FilterDef, distance_modulus
from sedfit import builder as sed_builder
from sedfit.models import planck_nu

_C_AA_PER_S = 2.99792458e18     # The speed of light [Å/s]
_MJY_CGS = 1e-26                # 1 mJy = 1e-26 erg/s/cm²/Hz
_PC_CM = 3.085677581e18
_SIGMA_SB = 5.670374419e-5      # [erg/cm²/s/K⁴]
_L_SUN_BOL = 3.828e33           # The Sun's bolometric luminosity [erg/s] (IAU 2015)
_M_SUN_BOL = 4.74               # The Sun's bolometric absolute magnitude
_LN10 = math.log(10.0)
_AB_ZP_MJY = 16.4               # The AB zeropoint (in mJy units, AJST's single global convention)

# The blackbody fit's observer-frame optical window (Å): radio/X-ray points outside the window do not take part in the blackbody fit
_BB_WL_MIN_A, _BB_WL_MAX_A = 1500.0, 30000.0

# L_obs integration's default observer-frame window (Å, ≈U–K): pseudo-bolometric's very meaning is
# integrating only the optical/NIR-covered segment; if radio/X points outside the window entered the trapezoidal integration, trapezoid areas spanning the huge
# frequency gaps would severely inflate the luminosity
_LOBS_WL_MIN_A, _LOBS_WL_MAX_A = 3000.0, 24000.0

# Lyman, Bersier & James 2014 (MNRAS 437, 3848) BC coefficient table
# Source: that paper's arXiv:1311.1946 LaTeX source (the original values of Tables 2/3/4 and Eqs. 3/4).
# BC_x = c0 + c1·(x−y) + c2·(x−y)² (the Vega system; both color and magnitude need extinction correction).
# Each entry: (the color's leading band x, c0, c1, c2, rms, the color lower bound, the color upper bound)
# 'all' is the full-sample fit (the radiative/recombination-powered phases, Eqs. 3–4); 'se'/'ii' are that paper's
# Table 2/3 per-type fits; 'cooling' is the SBO cooling-phase fit (Table 4, shared by both types).
_BC_FITS = {
    'all': {
        'B-I': ('B', -0.057, -0.219, -0.169, 0.053, -0.4, 2.8),
        # The g−r color upper bound was truncated in the paper-text extraction; the upper bound takes the union of the SE/II sample ranges, 1.3
        'g-r': ('g', 0.055, -0.219, -0.629, 0.070, -0.3, 1.3),
    },
    'se': {  # SE SNe (Ib/Ic/IIb), Table 2's BC columns
        'B-I': ('B', -0.055, -0.240, -0.154, 0.061, -0.4, 2.3),
        'B-V': ('B', -0.083, -0.139, -0.691, 0.109, 0.0, 1.3),
        'g-r': ('g', 0.054, -0.195, -0.719, 0.076, -0.3, 1.0),
    },
    'ii': {  # SNe II, Table 3's BC columns
        'B-I': ('B', 0.004, -0.297, -0.149, 0.026, 0.0, 2.8),
        'B-V': ('B', -0.138, -0.013, -0.649, 0.094, 0.0, 1.6),
        'g-r': ('g', 0.053, -0.089, -0.736, 0.036, -0.2, 1.3),
    },
    'cooling': {  # The SBO cooling phase, Table 4 (shared by both types, BC only)
        'B-I': ('B', -0.473, 0.830, -1.064, 0.072, -0.2, 0.8),
        'B-V': ('B', -0.393, 0.786, -2.124, 0.089, -0.2, 0.5),
        'g-r': ('g', -0.146, 0.479, -2.257, 0.078, -0.3, 0.3),
    },
}
_BC_REF = 'Lyman, Bersier & James 2014, MNRAS 437, 3848 (arXiv:1311.1946)'
# The color-usage priority (B−I is that paper's lowest-scatter Johnson-system relation)
_BC_COLOR_PRIORITY = ('B-I', 'B-V', 'g-r')

# The Lyman relation's bands' id aliases + effective wavelength windows (Å), double-matched,
# preventing id collisions (e.g. 'v'/'R' case differences, near-kin bands like Rc sneaking in)
_BAND_MATCH = {
    'B': ({'B', 'b', 'bessell-b', 'bessell_b', 'johnson-b'}, (4100.0, 4700.0)),
    'V': ({'V', 'v', 'bessell-v', 'bessell_v', 'johnson-v'}, (5200.0, 5800.0)),
    'g': ({'g', 'sdss-g', "g'", 'ztf-g', 'ps1-g', 'sloan-g'}, (4300.0, 5100.0)),
    'r': ({'r', 'sdss-r', "r'", 'ztf-r', 'ps1-r', 'sloan-r'}, (5900.0, 6800.0)),
    # The catalog's 'I' effective wavelength is 8657 Å (slightly redder than Bessell I; the window widened to 9000 Å;
    # a small systematic difference against Lyman+2014's I-band zeropoint, an acceptable approximation)
    'I': ({'I', 'bessell-i', 'bessell_i', 'cousins-i', 'johnson-i'},
          (7500.0, 9000.0)),
}


def _dl_cm(z):
    "Luminosity distance [cm] (Planck18, reusing models.distance_modulus's binned cache)"
    mu = distance_modulus(z)
    if mu is None:
        return None
    return 10.0 ** (mu / 5.0 + 1.0) * _PC_CM


def _integrate_obs(det, dl):
    'Trapezoidal integration of F_λ over the observed bands → (L_obs, L_obs_err) [erg/s]. det: the detected-point list (with wavelength_a/f_mjy/ferr_mjy). Errors are propagated independently with per-point half-width weights (trapezoid weight w_i = 0.5·(λ_{i+1}−λ_{i−1}), endpoints take half-width).'
    pts = sorted(det, key=lambda p: p['wavelength_a'])
    lam = np.array([p['wavelength_a'] for p in pts], dtype=float)
    flam = np.array([p['f_mjy'] * _MJY_CGS * (_C_AA_PER_S / p['wavelength_a']) ** 2
                     / _C_AA_PER_S for p in pts])  # = Fν·ν²/c [erg/s/cm²/Å]
    flam_err = np.array([p['ferr_mjy'] * _MJY_CGS
                         * (_C_AA_PER_S / p['wavelength_a']) ** 2 / _C_AA_PER_S
                         for p in pts])
    _trapz = getattr(np, 'trapezoid', None) or np.trapz  # numpy 2 / 1.x compatibility
    flux = float(_trapz(flam, lam))  # [erg/s/cm²]
    n = len(pts)
    if n >= 2:
        w = np.empty(n)
        w[1:-1] = 0.5 * (lam[2:] - lam[:-2])
        w[0] = 0.5 * (lam[1] - lam[0])
        w[-1] = 0.5 * (lam[-1] - lam[-2])
        flux_err = float(np.sqrt(np.sum((flam_err * w) ** 2)))
    else:
        flux_err = float('nan')
    area = 4.0 * math.pi * dl * dl
    return flux * area, flux_err * area


def _fit_bb_fast(det, dl):
    'Single-blackbody quick fit: a χ² grid over T + linear least squares on (R/D)² (no MCMC). Returns a dict (T/R/L with approximate 1σ, χ², dof); returns None when bands < 3. σ_T takes the Δχ²=1 grid envelope (approximate); σ_R propagates the least-squares variance of s=(R/D)² at fixed T; σ_L ignores the T–s covariance (ln L = ln s + 4 ln T + const).'
    opt = [p for p in det
           if _BB_WL_MIN_A <= p['wavelength_a'] <= _BB_WL_MAX_A]
    if len({p['band'] for p in opt}) < 3:
        return None
    nu = np.array([p['nu_hz'] for p in opt], dtype=float)
    f = np.array([p['f_mjy'] * _MJY_CGS for p in opt])
    ferr = np.array([max(p['ferr_mjy'] * _MJY_CGS, 1e-30) for p in opt])
    w = 1.0 / ferr ** 2

    Ts = np.logspace(math.log10(2.0e3), math.log10(3.0e5), 240)
    best = None  # (chi2, T, s, s_err)
    chi2s = []
    for T in Ts:
        m = math.pi * planck_nu(nu, T)  # ×s gives the model flux
        s = float(np.sum(w * f * m) / np.sum(w * m * m))
        if s <= 0:
            chi2s.append(np.inf)
            continue
        chi2 = float(np.sum(w * (f - m * s) ** 2))
        chi2s.append(chi2)
        if best is None or chi2 < best[0]:
            best = (chi2, float(T), s)
    if best is None or not np.isfinite(best[0]):
        return None
    chi2_min, T_best, s_best = best
    # The Δχ²=1 envelope approximates σ_T (within grid resolution)
    i0 = int(np.argmin(chi2s))
    lo, hi = i0, i0
    while lo > 0 and chi2s[lo] < chi2_min + 1.0:
        lo -= 1
    while hi < len(Ts) - 1 and chi2s[hi] < chi2_min + 1.0:
        hi += 1
    T_err = max((Ts[hi] - Ts[lo]) / 2.0, Ts[min(i0 + 1, len(Ts) - 1)] - Ts[i0])
    m_best = math.pi * planck_nu(nu, T_best)
    s_err = float(math.sqrt(1.0 / np.sum(w * m_best * m_best)))

    R = math.sqrt(s_best) * dl
    R_err = 0.5 * R * s_err / s_best
    L = 4.0 * math.pi * R ** 2 * _SIGMA_SB * T_best ** 4
    lnL_err = math.sqrt((s_err / s_best) ** 2 + (4.0 * T_err / T_best) ** 2)
    return {'T_bb': T_best, 'T_bb_err': float(T_err),
            'R_bb': R, 'R_bb_err': R_err,
            'L_bb': L, 'L_bb_err': L * lnL_err,
            'chi2_bb': chi2_min, 'dof_bb': len(opt) - 2,
            'n_bb_points': len(opt),
            'bb_at_grid_edge': bool(i0 == 0 or i0 == len(Ts) - 1)}


def _match_band(band, wl_a):
    "Band id + effective-wavelength double match → Lyman standard band name ('B'/'V'/'g'/'r'/'I')"
    for std, (aliases, (lo, hi)) in _BAND_MATCH.items():
        if band in aliases and lo <= wl_a <= hi:
            return std
    return None


def _compute_bc(det, filters, mu, bc_sample):
    'Lyman+2014 color → BC. Returns a dict or None (color unavailable/sample unknown).'
    fits = _BC_FITS.get(bc_sample)
    if fits is None:
        return None
    mags = {}  # Standard bands -> (m_vega, sigma_mag)
    for p in det:
        std = _match_band(p['band'], p['wavelength_a'])
        if std is None or std in mags:
            continue
        filt = filters.get(p['band'])
        vega2ab = float(filt.vega2ab) if filt and filt.vega2ab else 0.0
        m_ab = _AB_ZP_MJY - 2.5 * math.log10(p['f_mjy'])
        sig = ((2.5 / _LN10) * p['ferr_mjy'] / p['f_mjy']
               if p['ferr_mjy'] and p['f_mjy'] > 0 else 0.1)
        mags[std] = (m_ab - vega2ab, sig)
    for color in _BC_COLOR_PRIORITY:
        if color not in fits:
            continue
        x_band, c0, c1, c2, rms, lo, hi = fits[color]
        b1, b2 = color.split('-')
        if b1 not in mags or b2 not in mags:
            continue
        col = mags[b1][0] - mags[b2][0]
        col_err = math.sqrt(mags[b1][1] ** 2 + mags[b2][1] ** 2)
        bc = c0 + c1 * col + c2 * col * col
        bc_err = math.sqrt(rms ** 2 + ((c1 + 2.0 * c2 * col) * col_err) ** 2)
        m_x = mags[x_band][0] - mu
        m_bol = m_x + bc
        L = _L_SUN_BOL * 10.0 ** (0.4 * (_M_SUN_BOL - m_bol))
        L_err = L * 0.4 * _LN10 * bc_err
        return {'L_bc': L, 'L_bc_err': L_err, 'bc_color': color,
                'bc_color_value': col, 'bc_value': bc, 'bc_err': bc_err,
                'bc_sample': bc_sample, 'bc_ref': _BC_REF,
                'bc_extrapolated': bool(col < lo or col > hi),
                'bc_color_range': [lo, hi]}
    return None


def pseudo_bolometric(sess, transient_id, epochs=None, mode='window',
                      dt_frac=0.1, z_override=None, bc_sample='all',
                      max_epochs=30):
    'Pseudo-Boltzmann light-curve main function (synchronous). epochs: a t_days list (relative to t0, days); when None, suggested automatically by suggest_epochs (min_bands=3, dt_frac same window), capped at max_epochs. Returns {transient_id, z, z_source, bc_sample, epochs: [...], warnings} (epochs ascending in time; per-epoch λ coverage and whether extrapolated are recorded with the results, §4.4).'
    if bc_sample not in _BC_FITS:
        raise ValueError(f"bc_sample must be one of {sorted(_BC_FITS)}")
    t = sess.get(Transient, transient_id)
    if t is None:
        raise ValueError(f"Transient does not exist: {transient_id}")
    if z_override is not None:
        z, z_source = float(z_override), 'override'
    elif t.redshift:
        z, z_source = float(t.redshift), 'catalog'
    else:
        z, z_source = None, None
    dl = _dl_cm(z) if z else None

    top_warnings = []
    if epochs is None:
        sugg = sed_builder.suggest_epochs(sess, transient_id, min_bands=3,
                                          dt_frac=dt_frac,
                                          max_epochs=int(max_epochs))
        epochs = sorted(e['t_days'] for e in sugg)
    else:
        epochs = sorted(float(e) for e in epochs)
    if len(epochs) > int(max_epochs):
        top_warnings.append(f"The number of epochs {len(epochs)} exceeds the upper limit {max_epochs}; truncated")
        epochs = epochs[:int(max_epochs)]
    if not epochs:
        top_warnings.append('No epochs satisfy the criteria (need ≥3 detection bands within the same window)')
    if z is None:
        top_warnings.append('No redshift: L_obs/L_bb/L_bc are all uncomputable (only λ coverage metadata is available); entering the host redshift or using z_override is recommended')

    filters = {f.id: f for f in sess.query(FilterDef).all()}
    mu = distance_modulus(z) if z else None

    out_epochs = []
    for t_days in epochs:
        ew = []
        rec = {'t_days': t_days, 'n_bands': 0,
               'lambda_min_a': None, 'lambda_max_a': None,
               'lambda_lobs_range_a': None,
               'L_obs': None, 'L_obs_err': None,
               'T_bb': None, 'T_bb_err': None, 'R_bb': None, 'R_bb_err': None,
               'L_bb': None, 'L_bb_err': None, 'chi2_bb': None,
               'L_bc': None, 'L_bc_err': None, 'bc_color': None,
               'bc_extrapolated': None,
               'warnings': ew}
        sed = sed_builder.build_sed(sess, transient_id, t_days,
                                    dt=dt_frac * t_days, mode=mode,
                                    z_override=z_override)
        det = [p for p in sed['points'] if not p['is_ul']]
        rec['n_bands'] = len({p['band'] for p in det})
        rec['lambda_min_a'] = sed['meta']['lambda_min_a']
        rec['lambda_max_a'] = sed['meta']['lambda_max_a']
        ew.extend(sed['meta']['warnings'])
        if not det:
            ew.append('This epoch has no detection points; skipped')
            out_epochs.append(rec)
            continue
        # λ coverage credibility (no extrapolation at all; only the under-coverage risk is annotated)
        lam_min, lam_max = rec['lambda_min_a'], rec['lambda_max_a']
        if lam_min is not None and lam_min > 4000:
            ew.append(f"λ coverage lacks the blue end (λmin={lam_min:.0f} Å > 4000 Å): L_obs is clearly underestimated; L_bb is constrained by the Rayleigh-Jeans side")
        if lam_max is not None and lam_max < 8000:
            ew.append(f"λ coverage lacks the red end (λmax={lam_max:.0f} Å < 8000 Å): L_obs is underestimated; the infrared contribution is not included")

        if dl is None:
            ew.append('No redshift: L_obs/L_bb/L_bc are all None for this epoch')
            out_epochs.append(rec)
            continue

        rec['L_obs'], rec['L_obs_err'] = (None, None)
        det_obs = [p for p in det
                   if _LOBS_WL_MIN_A <= p['wavelength_a'] <= _LOBS_WL_MAX_A]
        rec['lambda_lobs_range_a'] = (
            [min(p['wavelength_a'] for p in det_obs),
             max(p['wavelength_a'] for p in det_obs)] if det_obs else None)
        n_excl = len(det) - len(det_obs)
        if n_excl:
            ew.append(f"{n_excl} detection points are outside the L_obs integration window ({_LOBS_WL_MIN_A:.0f}–{_LOBS_WL_MAX_A:.0f} Å) (radio/X-ray etc.) and are not included in the integral")
        if len(det_obs) < 2:
            ew.append('Fewer than 2 detection points within the L_obs integration window; L_obs is None')
        else:
            rec['L_obs'], rec['L_obs_err'] = _integrate_obs(det_obs, dl)

        bb = _fit_bb_fast(det, dl)
        if bb is None:
            ew.append(f"Fewer than 3 detection bands within the optical window ({_BB_WL_MIN_A:.0f}–{_BB_WL_MAX_A:.0f} Å); a blackbody cannot be fitted")
        else:
            rec.update({k: bb[k] for k in
                        ('T_bb', 'T_bb_err', 'R_bb', 'R_bb_err',
                         'L_bb', 'L_bb_err', 'chi2_bb')})
            if bb['bb_at_grid_edge']:
                ew.append(f"The blackbody temperature touches a grid boundary (T={bb['T_bb']:.0f} K); the results may be untrustworthy")
            if not 3e3 <= bb['T_bb'] <= 5e4:
                ew.append(f"T_bb={bb['T_bb']:.0f} K is outside the common SN-literature range of 3e3–5e4 K; please check whether a blackbody interpretation is appropriate")

        bc = _compute_bc(det, filters, mu, bc_sample)
        if bc is None:
            ew.append(f"The colors required by Lyman+2014 ({'/'.join(_BC_COLOR_PRIORITY)}) are unavailable, or sample {bc_sample} has no corresponding fit; L_bc is None")
        else:
            rec.update({k: bc[k] for k in
                        ('L_bc', 'L_bc_err', 'bc_color', 'bc_extrapolated')})
            if bc['bc_extrapolated']:
                ew.append(f"Color {bc['bc_color']}={bc['bc_color_value']:.2f} is outside the Lyman+2014 fit range {bc['bc_color_range']}; L_bc is an extrapolated value, use with caution")
        out_epochs.append(rec)

    if any(e.get('L_bc') is not None for e in out_epochs):
        top_warnings.append(
            'The Lyman+2014 BC relations require colors already corrected for host extinction; the current colors carry at most the Galactic extinction correction, so if host extinction is significant L_bc has systematic offsets (cross-checking against L_bb/L_obs is recommended)')
    return {'transient_id': transient_id, 'z': z, 'z_source': z_source,
            'bc_sample': bc_sample, 'bc_ref': _BC_REF,
            'epochs': out_epochs, 'warnings': top_warnings}


def bolometric_to_csv(result):
    'Pseudo-Boltzmann light-curve CSV serialization (metadata attached as # comment lines, §4.4)'
    lines = [
        '# AJST 伪玻尔兹曼光变（设计方案 M5）',
        f"# transient_id={result.get('transient_id')} z={result.get('z')} "
        f"z_source={result.get('z_source')} bc_sample={result.get('bc_sample')}",
        f"# bc_ref={result.get('bc_ref')}",
        't_days,n_bands,lambda_min_a,lambda_max_a,L_obs,L_obs_err,'
        'T_bb,T_bb_err,R_bb,R_bb_err,L_bb,L_bb_err,L_bc,L_bc_err,'
        'bc_color,bc_extrapolated',
    ]
    for e in result.get('epochs') or []:
        lines.append(','.join('' if e.get(k) is None else str(e.get(k))
                              for k in ('t_days', 'n_bands', 'lambda_min_a',
                                        'lambda_max_a', 'L_obs', 'L_obs_err',
                                        'T_bb', 'T_bb_err', 'R_bb', 'R_bb_err',
                                        'L_bb', 'L_bb_err', 'L_bc', 'L_bc_err',
                                        'bc_color', 'bc_extrapolated')))
    return '\n'.join(lines) + '\n'
