"specphot S1-c: the calibration-mode verdict (F-13/14) + anchored's flux-space closed-form solution (Eqs. 6–8) + AnchorSet. Discipline (02 §3.3): - The dual-key cross-check: uncal_kind must read both flux_type and u_fluxes (the file side, never extra_data; T-54's read-side half is already pinned in reader); off-table values prefer judging contradictory and echoing the originals over guessing (F-13). - direct's two magnitude gates: the first median(|F|) (V-17, before pairing); the second crosses with the measured points, with the band-selection rule in closed order — the most pairable points, ties by the smallest λ (F-14, T-37). - anchored solves a single scale factor in **flux space** (Eqs. 6–8; taking a mean in magnitude space is forbidden, F-11); the scaling direction is fixed to scales_spectrum: F_spectrum ← κ*·F_spectrum, mag = m_syn − 2.5·log10 κ* (F-49). - The band covariance C cannot be assumed diagonal (F-50): with cond > C_COND_MAX switch to pinv and echo s_anchor.cov_method ∈ {chol, pinv} (a different axis from the top-level cov_method vocabulary; writing one into the other is forbidden)."
import math

import numpy as np
import scipy.linalg

from .constants import (C_AB_ZERO, C_COND_MAX, C_FLUX_MEDIAN_MAX_CGS, C_MAX_ANCHORS)
from .reader import SpecLoadError

_ABS_UNITS = {'erg/s/cm^2/angstrom'}
_MODES = ('direct', 'anchored', 'model', 'auto')


def _warn(code, message):
    return {'code': code, 'message': message}


def _norm(v):
    return ' '.join(str(v).strip().lower().split()) if v is not None else None


def classify_flux_calibration(flux_type, u_fluxes, source='catalog'):
    "F-13's dual-key verdict → uncal_kind ∈ {absolute, uncalibrated, contradictory, unknown}. With source='upload', the flux_unit header key stands in for u_fluxes and flux_type is treated as missing: only (missing, absolute unit) can be judged absolute; the catalog path must have both keys consistent to judge absolute (etl.py:358 defaults to labeling uncalibrated spectra as absolute ⇒ single-key labels are untrustworthy)."
    ft, uf = _norm(flux_type), _norm(u_fluxes)
    raw = {'flux_type': flux_type, 'u_fluxes': u_fluxes}
    warnings = []
    if (ft is not None and ft != 'absolute') or \
            (uf is not None and uf not in _ABS_UNITS and uf != 'uncalibrated'):
        kind = 'contradictory'   # Off-table values (including synonymous spellings): prefer judging contradictory over guessing
    elif ft == 'absolute' and uf in _ABS_UNITS:
        kind = 'absolute'
    elif ft == 'absolute' and uf == 'uncalibrated':
        kind = 'contradictory'
    elif uf == 'uncalibrated':
        kind = 'uncalibrated'
    elif source == 'upload' and ft is None and uf in _ABS_UNITS:
        kind = 'absolute'
    else:
        kind = 'unknown'         # A single absolute-unit key / both keys missing / only flux_type=absolute
    if kind == 'contradictory':
        warnings.append(_warn(
            'CA-03', f"Calibration labels contradictory or off-list (flux_type={flux_type!r}, u_fluxes={u_fluxes!r}); downgraded to anchored/model"))
    return {'uncal_kind': kind, 'warnings': warnings, 'raw': raw}


def first_gate_suspect(flux_median_cgs):
    "F-14's first magnitude gate (V-17, before pairing): median(|F|) landing in the high cluster ⇒ the magnitude is untrustworthy."
    return flux_median_cgs is not None and float(flux_median_cgs) > C_FLUX_MEDIAN_MAX_CGS


def pick_mag_sanity_band(candidates):
    "F-14's second gate's closed-order band selection: the band with the most pairable points, ties broken by the smallest λ. candidates = [{'band', 'n_pairable', 'lambda_pivot_aa'}, …]; empty ⇒ None."
    if not candidates:
        return None
    return min(candidates,
               key=lambda c: (-int(c['n_pairable']), float(c['lambda_pivot_aa'])))


def resolve_mode(mode_requested, uncal_kind, *, flux_scale_suspect=False,
                 anchors_available=0, model_available=False):
    "Mode adjudication. Explicit direct failing the gate ⇒ hard refusal E-03 (F-14, no silent downgrade); auto judges in the direct → anchored → model order and echoes the actual mode (the §3.3 table). The model path (P2 slice 2b): model_available=True means the request carried a use_model (the S2 fit result) that passed Q-9/Q-34 validation ⇒ effective when mode='model' or auto falls to model; otherwise E-13 remains (501 phase='P2', the path without an S2 fit stays closed)."
    if mode_requested not in _MODES:
        raise SpecLoadError('E-14', f"mode can only be {'/'.join(_MODES)}, got {mode_requested!r}", reason='bad_enum')
    direct_ok = uncal_kind == 'absolute' and not flux_scale_suspect
    if mode_requested == 'direct':
        if uncal_kind != 'absolute':
            raise SpecLoadError('E-03', f"The spectrum calibration label is not absolute flux (uncal_kind={uncal_kind}); direct is unavailable",
                                reason='label_not_absolute')
        if flux_scale_suspect:
            raise SpecLoadError('E-03', 'The flux scale does not match the absolute calibration label (median(|F|) falls in the high cluster or |Δm| is outside the window)',
                                reason='flux_scale_suspect')
        return {'mode_effective': 'direct', 'warnings': []}
    if mode_requested == 'auto':
        if direct_ok:
            return {'mode_effective': 'direct', 'warnings': []}
        if anchors_available >= 1:
            mode_requested = 'anchored'
        elif model_available:
            mode_requested = 'model'
        else:
            # auto has nowhere to go: falling through to model raised E-13 feature_disabled (501),
            # with copy still in phase-gate wording, leaving the user nothing to do. Changed to E-10/409 stating the viable next step.
            raise SpecLoadError('E-10', 'No available path for auto calibration: the spectrum is not absolute flux (or its flux scale is untrustworthy), there are no pairable measured anchors, and it does not carry S2 use_model either — add anchors manually or run the S2 continuum fit first',
                                status=409, reason='auto_no_calibration_path')
    if mode_requested == 'anchored':
        if anchors_available < 1:
            raise SpecLoadError('E-10', 'No pairable measured points; anchored requires at least 1 anchor',
                                status=409)
        return {'mode_effective': 'anchored', 'warnings': []}
    # model: §3.3's model row — replace the observed spectrum with the S2 model curve; without use_model ⇒ not opened
    if not model_available:
        raise SpecLoadError('E-13', 'model calibration requires use_model (the S2 fit results)',
                            details={'phase': 'P2'})
    return {'mode_effective': 'model', 'warnings': []}


class AnchorSet:
    "F-78: the anchor row set (catalog-table rows with origin='catalog' and manually added rows with origin='manual' are equally weighted but distinguishable). Row structure: {band, mag, mag_system='AB', mjd=None, mag_err=None, anchor_origin, note='', used=True}. T-42: two rows in the same band (any source combination) ⇒ E-14 and both conflicting rows are listed (the extra fields band_conflict/conflict_rows); unchecked rows do not enter n_bands_used."

    def __init__(self, rows):
        rows = list(rows or [])
        if len(rows) > C_MAX_ANCHORS:
            raise SpecLoadError('E-14', f"The number of anchor rows {len(rows)} exceeds the upper limit {C_MAX_ANCHORS}",
                                reason='anchor_set_invalid')
        self.rows = []
        for i, r in enumerate(rows):
            row = dict(r)
            row.setdefault('mag_system', 'AB')
            row.setdefault('mjd', None)
            row.setdefault('mag_err', None)
            row.setdefault('note', '')
            row.setdefault('used', True)
            if row.get('anchor_origin') not in ('catalog', 'manual'):
                raise SpecLoadError('E-14', f"Anchor row {i} is missing anchor_origin (catalog/manual)",
                                    reason='anchor_set_invalid')
            if row.get('mag') is None or row.get('band') in (None, ''):
                raise SpecLoadError('E-14', f"Anchor row {i} is missing band/mag",
                                    reason='anchor_set_invalid')
            self.rows.append(row)
        seen = {}
        for row in self.rows:
            b = row['band']
            if b in seen:
                raise SpecLoadError(
                    'E-14', f"Band {b} has two anchor rows (conflict within the same band)",
                    reason='anchor_set_invalid',
                    details={'band_conflict': True,
                             'conflict_rows': [seen[b], row]})
            seen[b] = row

    def used_rows(self):
        return [r for r in self.rows if r['used']]

    def used_bands(self):
        return [r['band'] for r in self.used_rows()]


def anchor_mag_to_fnu_cgs(mag, mag_system='AB', vega2ab=None):
    "Anchor magnitudes → Fν[cgs]. F-9's three states: Vega with vega2ab None ⇒ E-08; exactly 0.0 ⇒ still computed but with CA-01 (possibly a default value); F-48/F-10: ST is always E-08 at P1."
    warnings = []
    if mag_system == 'AB':
        m_ab = float(mag)
    elif mag_system == 'Vega':
        if vega2ab is None:
            raise SpecLoadError('E-08', 'vega2ab is not registered for this band; Vega magnitudes cannot be converted',
                                reason='vega_unavailable')
        if float(vega2ab) == 0.0:
            warnings.append(_warn('CA-01', 'The registered vega2ab value for this band is 0.0 (possibly a default value; see the expanded card)'))
        m_ab = float(mag) + float(vega2ab)
    elif mag_system == 'ST':
        raise SpecLoadError('E-08', 'The ST magnitude system requires Vega reference spectra that the library does not have (disabled in P1)',
                            reason='st_unavailable')
    else:
        raise SpecLoadError('E-14', f"mag_system can only be AB/ST/Vega, got {mag_system!r}", reason='bad_enum')
    return 10.0 ** (-0.4 * (m_ab + C_AB_ZERO)), warnings


def anchored_mag(m_syn, kappa):
    'F-49: the direction is fixed to scales_spectrum ⇒ mag = m_syn − 2.5·log10 κ*.'
    return float(m_syn) - 2.5 * math.log10(float(kappa))


def anchored_fit(f, g, C):
    "Equations (6)–(8): the closed-form GLS solution in flux space. f = synthetic flux, g = measured flux, C = C_obs ⊕ C_syn. Returns s_anchor's key set: value/direction/sigma/sigma_infl/chi2/dof/n_bands_used/fit_space/cov_method/infl/leverage. n < 2 ⇒ chi2=None + CA-14 (F-12); χ²/dof > 1 ⇒ infl = sqrt(χ²/dof), and both σ_κ and σ_κ·infl are listed (F-51). leverage h_i = f_i·(C⁻¹f)_i/(fᵀC⁻¹f) (the source of F-56's cancellation factor)."
    f = np.asarray(f, dtype=float)
    g = np.asarray(g, dtype=float)
    C = np.asarray(C, dtype=float)
    n = int(f.size)
    warnings = []
    if n == 0:
        # An empty anchor set (e.g. all anchor bands dropped by row-level E-04) ⇒ a clean 409, never reaching a LinAlgError 500
        raise SpecLoadError('E-10', 'The anchor set is empty: no anchor band produced a result, so anchored cannot proceed',
                            status=409)
    if float(np.linalg.cond(C)) > C_COND_MAX:
        c_inv = np.linalg.pinv(C)
        cov_method = 'pinv'
        c_inv_f = c_inv @ f
        c_inv_g = c_inv @ g
    else:
        cho = scipy.linalg.cho_factor(C)
        c_inv = None
        c_inv_f = scipy.linalg.cho_solve(cho, f)
        c_inv_g = scipy.linalg.cho_solve(cho, g)
        cov_method = 'chol'
    a = float(f @ c_inv_f)
    if not math.isfinite(a) or a <= 0.0:
        # C singular to f·C⁻¹f=0 (e.g. both σ_obs and σ_syn unavailable) ⇒ the anchoring equation is degenerate,
        # refused cleanly rather than raising ZeroDivisionError (A-3: explicit error responses)
        raise SpecLoadError('E-10', "The anchoring equations are degenerate: both the anchor rows' σ_obs and the spectrum noise σ_syn are unavailable, C is singular, and anchoring cannot proceed",
                            status=409)
    kappa = float(f @ c_inv_g) / a
    sigma = a ** -0.5
    resid = g - kappa * f
    if n < 2:
        chi2, dof = None, 0
        warnings.append(_warn('CA-14', 'Single-band anchoring: no consistency to check (chi2_anchor=null)'))
    else:
        c_inv_r = (c_inv @ resid) if cov_method == 'pinv' \
            else scipy.linalg.cho_solve(cho, resid)
        chi2, dof = float(resid @ c_inv_r), n - 1
    infl = math.sqrt(chi2 / dof) if (chi2 is not None and chi2 / dof > 1.0) else 1.0
    leverage = (f * c_inv_f / a).tolist()
    return {'value': kappa, 'direction': 'scales_spectrum', 'sigma': sigma,
            'sigma_infl': sigma * infl, 'chi2': chi2, 'dof': dof,
            'n_bands_used': n, 'fit_space': 'flux', 'cov_method': cov_method,
            'infl': infl, 'leverage': leverage, 'warnings': warnings}
