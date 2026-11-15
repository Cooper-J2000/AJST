'specphot S1-a/S1-b/S1-d: band averaging (Eqs. 1/2), zeropoints and units, and the response-curve convention. Discipline (02 §3.1/3.2/3.4): - Integration is always trapezoidal quadrature on the spectrum\'s **native λ grid** (F-5), with the curve T only linearly interpolated onto the spectrum grid (F-46, echoing interp=\'linear_T_on_spec\' fixedly; reverse interpolation forbidden). - Both formulas are zero-order homogeneous in T\'s absolute normalization (F-1) ⇒ peak-normalized curves are used directly. - Representative wavelengths report all three of pivot/phot/iso (F-18); reporting only one "mean λ" is forbidden; the curve-side wavelengths (pivot/phot) are recomputed over the effective passband after clipping+masking (F-53). - lambda_iso_aa = sqrt(c·⟨Fν⟩/⟨Fλ⟩): ⟨Fλ⟩ takes the band average of the **same measure** as ⟨Fν⟩ (photon ⇒ the measure T·dλ/λ, energy ⇒ T·dλ/λ²), so Eq.(4) is Eq.(3)\'s identical rewrite (F-47); substituting pivot/eff into (4) must disagree (T-30). - lambda_eff_aa needs a Vega reference spectrum, which P1 lacks ⇒ always null + CA-15 (F-19). - Values are float()\'d before entering integration; air→vacuum is never converted twice (the reader already guarantees vacuum, F-79).'
import math

import numpy as np

from .constants import (
    C_AA_PER_S, C_AB_ZERO, C_AB_LAM_ZERO, C_AB_MJY_ZERO, C_ST_LAM_CONST,
    C_MIN_PIXELS, C_OVERLAP_REJECT, C_OVERLAP_MIN,
)
from .reader import SpecLoadError

LN10_OVER_25 = math.log(10.0) / 2.5  # d m / d ln f (the magnitude↔flux propagation factor)


def _warn(code, message):
    return {'code': code, 'message': message}


# Zeropoints and units (S1-b, Eqs. 3/4/4'/5; the constants' full-precision values' sole carrier is constants.py)

def ab_mag_from_fnu(fnu_cgs):
    'Equation (3): ⟨Fν⟩[erg s⁻¹ cm⁻² Hz⁻¹] → m_AB.'
    return -2.5 * math.log10(float(fnu_cgs)) - C_AB_ZERO


def ab_mag_from_flambda(flam_cgs, lam_iso_aa):
    'Equation (4): the ⟨Fλ⟩-space formulation (for cross-checking only; the sole computation path is equation (3), F-47).'
    return (-2.5 * math.log10(float(flam_cgs))
            - 5.0 * math.log10(float(lam_iso_aa)) - C_AB_LAM_ZERO)


def st_mag_from_flambda(flam_st, lam_eff_st_aa):
    "Equation (4')'s merged-constant formulation; ⟨Fλ⟩_ST is the third weighting, T·λ dλ (F-8). ST is always refused at P1 (E-08, no Vega reference spectrum in the catalog, F-48); this function is kept only for T-52 self-checks and a later unlock, and must never emit through the API."
    return (-2.5 * math.log10(float(flam_st))
            - 5.0 * math.log10(float(lam_eff_st_aa)) - C_ST_LAM_CONST)


def ab_mag_to_fnu_cgs(mag):
    return 10.0 ** (-0.4 * (float(mag) + C_AB_ZERO))


def ab_mag_to_f_mjy(mag):
    "Equation (5), with zeropoint 16.4, the same value as the host's bands.js / extinction.py (F-7)."
    return 10.0 ** ((C_AB_MJY_ZERO - float(mag)) / 2.5)


def f_mjy_to_ab_mag(f_mjy):
    return C_AB_MJY_ZERO - 2.5 * math.log10(float(f_mjy))


# The curve convention (S1-d: F-46's node convention, F-2's σ²_lnl)

def curve_metrics(curve_lam, curve_tr):
    "F-46: FWHM (endpoints fixed by linear interpolation at half maximum), the passband node count (sampled points in the interval minus the peak point), and curve_px_per_fwhm = FWHM ÷ the curve's median node spacing (< C_CURVE_PX_PER_FWHM_MIN ⇒ CA-01)."
    cl = np.asarray(curve_lam, dtype=float)
    ct = np.asarray(curve_tr, dtype=float)
    i_max = int(np.argmax(ct))
    half = 0.5 * float(ct[i_max])
    lo = hi = None
    for i in range(i_max, 0, -1):
        if ct[i - 1] < half <= ct[i]:
            lo = cl[i - 1] + (half - ct[i - 1]) * (cl[i] - cl[i - 1]) / (ct[i] - ct[i - 1])
            break
    for i in range(i_max, len(cl) - 1):
        if ct[i] >= half > ct[i + 1]:
            hi = cl[i] + (half - ct[i]) * (cl[i + 1] - cl[i]) / (ct[i + 1] - ct[i])
            break
    if lo is None or hi is None or hi <= lo:
        return {'fwhm_aa': None, 'curve_nodes': 0, 'curve_px_per_fwhm': 0.0}
    fwhm = float(hi - lo)
    nodes = int(np.count_nonzero((cl >= lo) & (cl <= hi))) - 1  # The peak point itself excluded (F-46)
    med_step = float(np.median(np.diff(cl)))
    px = fwhm / med_step if med_step > 0 else 0.0
    return {'fwhm_aa': fwhm, 'curve_nodes': max(nodes, 0), 'curve_px_per_fwhm': px}


def sigma2_lnl(curve_lam, curve_tr):
    "F-2's σ²_lnl ≡ Var_p(ln λ), with p's measure = T·dλ/λ (substituting (σ_λ/λ)² is forbidden)."
    cl = np.asarray(curve_lam, dtype=float)
    ct = np.asarray(curve_tr, dtype=float)
    w = ct / cl
    x = np.log(cl)
    den = np.trapezoid(w, cl)
    m1 = np.trapezoid(w * x, cl) / den
    m2 = np.trapezoid(w * x * x, cl) / den
    return float(max(m2 - m1 * m1, 0.0))


def _measure_t_dlam_over_lam(cl, ct, lo, hi):
    "∫T dλ/λ over [lo,hi], with linear interpolation at the endpoints (shared by the overlap-ratio convention's numerator/denominator)."
    if hi <= lo:
        return 0.0
    t_lo = float(np.interp(lo, cl, ct, left=0.0, right=0.0))
    t_hi = float(np.interp(hi, cl, ct, left=0.0, right=0.0))
    sel = (cl > lo) & (cl < hi)
    xs = np.concatenate(([lo], cl[sel], [hi]))
    ts = np.concatenate(([t_lo], ct[sel], [t_hi]))
    return float(np.trapezoid(ts / xs, xs))


# Band integration (Eqs. 1/2 + clipping/masks/non-positive removal + the representative wavelength + propagation weights)

def band_integrals(lam_aa, flux_flambda, curve_lam, curve_tr, *,
                   weighting='photon', mask_ranges=None, allow_mono=False,
                   mono_lam_ref=None):
    "Returns the band's synthetic flux and convention-echo keys; raises SpecLoadError('E-04', reason=…) when unavailable. curve_lam/curve_tr = None ⇒ no curve: with allow_mono and a mono_lam_ref, take the monochromatic approximation (band_mode='mono', F-16), otherwise E-04(curve_missing). The returned keys include weights_idx/weights_val (the sparse ∂⟨Fν⟩/∂F_p vector, the sole source of errors.py's σ_stat propagation and F-50's band covariance C_syn)."
    if weighting not in ('photon', 'energy'):
        raise SpecLoadError('E-14', f"weighting can only be photon/energy, got {weighting!r}",
                            reason='bad_enum')
    lam = np.asarray(lam_aa, dtype=float)
    flx = np.asarray(flux_flambda, dtype=float)
    warnings = []

    if curve_lam is None or curve_tr is None:
        if not allow_mono or mono_lam_ref is None:
            raise SpecLoadError('E-04', 'This band has no response curve; using the mono monochromatic approximation requires explicit authorization',
                                reason='curve_missing')
        lam0 = float(mono_lam_ref)
        f0 = float(np.interp(lam0, lam, flx))
        fnu = f0 * lam0 * lam0 / C_AA_PER_S
        return {'fnu_cgs': fnu, 'flambda_cgs': f0, 'band_mode': 'mono',
                'weighting': weighting, 'lambda_pivot_aa': lam0, 'lambda_phot_aa': None,
                'lambda_iso_aa': lam0, 'lambda_eff_aa': None, 'sigma2_lnl': 0.0,
                'overlap': None, 'n_used_pixels': None, 'n_masked_pixels': 0,
                'n_nonpos': 0, 'nonpos_frac': 0.0, 'weights_idx': None,
                'weights_val': None, 'band_lo_aa': lam0, 'band_hi_aa': lam0,
                'warnings': warnings}

    cl = np.asarray(curve_lam, dtype=float)
    ct = np.asarray(curve_tr, dtype=float)
    plo, phi = float(cl[0]), float(cl[-1])
    total = _measure_t_dlam_over_lam(cl, ct, plo, phi)
    covered = _measure_t_dlam_over_lam(cl, ct, max(plo, float(lam[0])),
                                       min(phi, float(lam[-1])))
    overlap = covered / total if total > 0 else 0.0
    if overlap < C_OVERLAP_REJECT:
        raise SpecLoadError('E-04', f"The passband-spectrum overlap fraction {overlap:.2f} < {C_OVERLAP_REJECT}",
                            reason='no_overlap')
    if overlap < C_OVERLAP_MIN:
        warnings.append(_warn('CA-05',
                              f"The passband coverage is incomplete (overlap={overlap:.3f}); the result is truncated"))

    sel = (lam >= plo) & (lam <= phi)
    n_band = int(np.count_nonzero(sel))
    idx = np.nonzero(sel)[0]
    if mask_ranges:
        keep = np.ones(len(idx), dtype=bool)
        for mlo, mhi in mask_ranges:
            keep &= ~((lam[idx] >= float(mlo)) & (lam[idx] <= float(mhi)))
        idx = idx[keep]
    n_masked = n_band - len(idx)
    pos = flx[idx] > 0.0
    n_nonpos = int(np.count_nonzero(~pos))
    if n_nonpos:
        warnings.append(_warn('CA-10',
                              f"{n_nonpos} pixels with non-positive flux inside the passband have been removed locally (V-6)"))
        idx = idx[pos]
    n_used = len(idx)
    if n_used < C_MIN_PIXELS:
        raise SpecLoadError('E-04',
                            f"Usable pixels inside the passband {n_used} < {C_MIN_PIXELS} (after clipping/masking/non-positive removal)",
                            reason='too_few_pixels')

    x = lam[idx]
    f = flx[idx]
    t = np.interp(x, cl, ct)          # F-46: the sole interpolation direction (T → the spectrum's native grid)
    dx = np.empty(n_used)             # The trapezoid cell width (mask gaps bridged naturally)
    dx[0], dx[-1] = (x[1] - x[0]) / 2.0, (x[-1] - x[-2]) / 2.0
    if n_used > 2:
        dx[1:-1] = (x[2:] - x[:-2]) / 2.0

    if weighting == 'photon':         # Equation (1): the measure T·dλ/λ
        kern = t / x
        fnu = float(np.sum(f * t * x * dx)) / (C_AA_PER_S * float(np.sum(kern * dx)))
        flam = float(np.sum(f * kern * dx)) / float(np.sum(kern * dx))
    else:                             # Equation (2): the measure T·dλ/λ²
        kern = t / (x * x)
        fnu = float(np.sum(f * t * dx)) / (C_AA_PER_S * float(np.sum(kern * dx)))
        flam = float(np.sum(f * kern * dx)) / float(np.sum(kern * dx))

    dfnu_df = (t * x * dx if weighting == 'photon' else t * dx)
    dfnu_df = dfnu_df / (C_AA_PER_S * float(np.sum(kern * dx)))
    lam_iso = math.sqrt(C_AA_PER_S * fnu / flam)  # F-47: the equal-flux wavelength (varies with the spectrum)

    # F-18/F-53: the curve side's representative wavelength recomputed over the effective passband (the same integrated interval after clipping+masking)
    lam_pivot = math.sqrt(float(np.sum(x * t * dx)) / float(np.sum(t / x * dx)))
    lam_phot = float(np.sum(t * x * x * dx)) / float(np.sum(t * x * dx))

    return {'fnu_cgs': fnu, 'flambda_cgs': flam, 'band_mode': 'integrated',
            'weighting': weighting, 'lambda_pivot_aa': lam_pivot,
            'lambda_phot_aa': lam_phot, 'lambda_iso_aa': lam_iso,
            'lambda_eff_aa': None,      # F-19: P1 has no Vega reference spectrum ⇒ null (CA-15 raised by the assembly layer)
            'sigma2_lnl': sigma2_lnl(cl, ct), 'overlap': overlap,
            'n_used_pixels': n_used, 'n_masked_pixels': n_masked,
            'n_nonpos': n_nonpos,
            'nonpos_frac': n_nonpos / n_band if n_band else 0.0,
            'weights_idx': idx, 'weights_val': dfnu_df,
            'band_lo_aa': float(x[0]), 'band_hi_aa': float(x[-1]),
            'warnings': warnings}


def st_band_average(lam_aa, flux_flambda, curve_lam, curve_tr):
    "Equation (4')'s ⟨Fλ⟩_ST = ∫Fλ·T·λ dλ ÷ ∫T·λ dλ (the third weighting, for T-52 self-checks only)."
    x = np.asarray(lam_aa, dtype=float)
    f = np.asarray(flux_flambda, dtype=float)
    t = np.interp(x, np.asarray(curve_lam, dtype=float),
                  np.asarray(curve_tr, dtype=float))
    return float(np.trapezoid(f * t * x, x)) / float(np.trapezoid(t * x, x))
