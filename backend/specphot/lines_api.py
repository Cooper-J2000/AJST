'specphot.lines_api — API-4 (POST /line, S3\'s line-measurement main computation, P3 slice 2). Orchestration (§5.2.3 + §3.9 + F-34…F-42/F-66…F-72): request validation (Q-18/20/21/22 + Q-23\'s two-way source choice + Q-15\'s n_boot/baseline order + Q-27\'s diagnostic booleans + Q-35\'s err_seed) → loading (in-catalog/uploads, reusing photometry\'s loading and preprocess pipeline — merge_masks/the F-110 verdict/de-biased σ/the dual hash all take the same code path, same source as API-2/3) → Galactic extinction (F-59②, observer frame, before measurement) → line-center conversion (λ_obs = λ_rest·(1+z), z from the request or the spectrum record) → lines.select_window/measure_line (F-34…F-42 + §3.9.3\'s full set, the pure-function layer\'s sole entry) → §4.2\'s LineResult key-set assembly (F-94⑤\' key completion + F-67\' mutually exclusive empties + snr_res) → the cache (ST-3, the dual hash in the key). Read-only end to end (RO-1…RO-5). The reconciliation decision for Q-20 vs F-72③\' mask-conflict reason (registered in P3 slice 2; this file is the sole landing site): - Q-20\'s original: "a candidate line center (including after the z shift) landing in a C_MASK_ABS_TABLE or C_MASK_EMIS_TABLE hit zone ⇒ refuse this measurement and state which kind (the two kinds are handled differently; the wordings must never be mixed, F-72) | E-14 (reason mask_conflict)" — the wire reason is pinned to \'mask_conflict\', and it requires "stating which kind". - F-72③\' original: "judged an emission line with the center inside an absorption band, or judged an absorption line with the center on an airglow line ⇒ refuse the measurement (E-14) and state the reason" — the two mask kinds\' **category and wording** must be distinguishable (T-20: the wordings must never be mixed). - lines.select_window already emits the dual reasons per F-72③ (line_center_in_abs_band / line_center_in_skyline), registering the literal tension with Q-20 there. - **The reconciliation decision: the wire reason maps uniformly back to Q-20\'s \'mask_conflict\'** (one face for the outward contract), with category distinguishability carried not by the reason but by (a) the message copy keeping F-72③\'s two wordings verbatim ("atmospheric absorption band"/"sky emission line", never mixed) and (b) details gaining the two machine-readable keys mask_conflict_kind ∈ {abs_band, skyline} and f72_reason (the original dual reasons passed through as-is). That is: Q-20\'s literal reason and F-72③/T-20\'s category distinguishability both hold, sacrificing neither; neither document is revised. - The assertion carrier: test_l2_specphot_lines_api.py\'s reconciliation tests (reason/kind/message each asserted against their source document, with the two messages mutually different). The frame gates (W-25\'s two, never merged into one statement; vel_*/z_fit always null this phase (M-6), with the gate structure in place first, enabled by P3c\'s M-6 re-verified line table): ① the line-table side (Q-22/W-25①): the request carries velocity_output=true (the vel_* family\'s "strong submission" switch, an implementation-side discretion registered — the spec gives no key name; this key is the minimal interface making Q-22 triggerable) while line_frame is not in {\'air\',\'vacuum\'} (not M-6-verified) ⇒ E-14, reason=\'line_frame_unverified\', with the copy saying the **line table** is unverified (the 82–87 km/s systematic difference). ② the spectrum level (W-25②/F-79②/U-39): velocity_output=true while the spectrum-level lambda_frame==\'unknown\' ⇒ E-14, reason=\'lambda_frame_unknown\', with the copy saying the **spectrum\'s wavelength axis** declares no frame. The two branches\' reasons/copy differ mutually and neither may be mixed with mask_conflict; ② is judged after ① (when one strong submission violates both, report the line-table side — F-38\'s systematic difference is per-line and more fundamental).'
import math
import time

import numpy as np
from flask import jsonify, request


from . import (specphot_bp, SPEC_PHOT_VERSION, _compute_gate, _err,
               _load_error_response, _result_cache, _cache_lock)
from . import diagnostics as _diag
from . import lines as LN
from . import preprocess as pre
from . import registry as _reg
from .constants import (C_ABS_DETECT_SIGMA, C_AOD_SAMP_MIN, C_AOD_SNR_RES_MIN,
                        C_BOOT_N, C_BOOT_N_BUDGET, C_CACHE_MAX, C_LINE_WIN,
                        C_MASK_ABS_TABLE, C_MASK_EMIS_TABLE, C_MAX_BOOT,
                        C_POLY_ORDER_MAX, C_BASE_ITER, C_BASE_SIDE,
                        C_SAT_DEPTH_FLOOR, C_WING_RED_KMS, C_WING_SPREAD_DEX,
                        C_XLINK_MASK_MAX)
from .meta import load_spectrum_by_id
from .photometry import (_apply_mw, _errcol_stage, _load_upload_arrays,
                         _sigma_stage)
from .reader import SpecLoadError

_PROFILES = ('gauss1', 'gauss2', 'lorentz', 'voigt')   # U-26 (voigt refused with Q-21)
_LINE_FRAMES = ('air', 'vacuum')                       # F-38: filled after the user verifies


class _LineApiError(Exception):
    def __init__(self, code, reason, message, details=None):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.details = details or {}


def _bad(reason, message, details=None):
    return _LineApiError('E-14', reason, message, details)


def _e09(reason, message, details=None):
    'The Q-18 family: required metadata missing (§5.3 E-09 = metadata_required, 400).'
    return _LineApiError('E-09', reason, message, details)


def _warn(code, message, **kw):
    w = {'code': code, 'message': message}
    w.update(kw)
    return w


# The sole mapping table of the Q-20/F-72③ reconciliation (see the module docstring's reconciliation decision)
_MASK_KIND_OF = {'line_center_in_abs_band': 'abs_band',
                 'line_center_in_skyline': 'skyline'}


def _line_error_response(e):
    "LineError/_LineApiError → online error response (the §5.3 mapping, same table as API-3). E-09 ⇒ wire 'metadata_required' (400); E-15 ⇒ wire 'err_key_missing' (500, a server-side contract defect). The Q-20/F-72③ reconciliation lands here: the reason maps back to 'mask_conflict', with the category into details (the docstring reconciliation decision). Note that lines.LineError's reason slot is human-readable text and the machine reason sits in details['reason'] (see the interception note in _compute_line); here, unintercepted LineErrors uniformly take the machine value."
    wire = {'E-01': 'spectrum_not_found', 'E-04': 'band_unusable',
            'E-07': 'input_over_limit', 'E-09': 'metadata_required',
            'E-11': 'compute_timeout', 'E-13': 'feature_disabled',
            'E-14': 'bad_request_state', 'E-15': 'err_key_missing'}.get(
        e.code, 'bad_request_state')
    http = {'E-01': 404, 'E-11': 504, 'E-13': 501, 'E-15': 500}.get(e.code, 400)
    reason = getattr(e, 'reason', None)
    details = dict(getattr(e, 'details', None) or {})
    if isinstance(e, LN.LineError):
        mreason = details.pop('reason', None)
        if mreason:
            reason = mreason
    if reason in _MASK_KIND_OF:
        # The Q-20/F-72③ reconciliation (the module docstring): wire reason=mask_conflict;
        # the category (mask_conflict_kind) and F-72③'s original reason (f72_reason) go into details,
        # with the message keeping F-72③'s two kinds of wording verbatim (the wordings must never be mixed, T-20).
        details['mask_conflict_kind'] = _MASK_KIND_OF[reason]
        details['f72_reason'] = reason
        reason = 'mask_conflict'
    return _err(wire, str(e), http, reason=reason, **details)


# U-48 / P3d absorber-system assembly (F-98…F-104; the numerics live in diagnostics, this side only orchestrates)

def _metal_entry(m6, lam_rest):
    "Match the requested line center against the M-6 line table's metal lines (the nearest within ±1 Å; implementation discretion, registered in TECHNICAL). The Lyα entry does not participate (it is the wing's rest-frame line center, not a metal-line route for z_abs)."
    if not m6 or lam_rest is None:
        return None
    best = None
    for e in m6:
        if 'ly' in str(e.get('species', '')).lower():
            continue
        d = abs(float(e['lambda0_rest_aa']) - float(lam_rest))
        if d <= 1.0 and (best is None or d < best[0]):
            best = (d, e)
    return best[1] if best else None


def _absorber_stage(lam, flux, sig, flags, z_eff, z_explicit, r_res, r_source,
                    row, line_in, budget_left):
    "The absorber-system grid assembly when U-48 is on (F-98…F-104 + F-102/F-105①). Missing prerequisites ⇒ the downgrade semantics all come from the spec's original text: M-6 missing ⇒ Lyα/metal lines have no input source, the gate cell (value keys null + a written reason, F-94③); z explicit ⇒ the user_z route (metadata, empty z_err + a reason, §3.9.3.1's z_abs row); b takes engineering_default (C_WING_B_KMS, F-99②' third path). Returns (systems, cross_link_gate, forest_reasons). cross_link_gate's key set = §4.2's original {bands_masked_frac[], n_bands_over_gate, n_lines_in_masked_absorbers, blue_side_igm_masked, b_source, z_source, note} (aligned in the P3d review's P1-1: this endpoint has no band integration ⇒ bands_masked_frac always empty and n_bands_over_gate always 0; b_source/z_source echo this cell's pinned route, null when undecided); enabled/bands_ca46 are implementation-appended keys (registered in docs/TECHNICAL.md). F-103①' band-fraction verdict quantity lives on the API-2/S1 side (diagnostics.cross_link_band_fracs, the same convention as band_integrals' n_masked/used)."
    forest = _diag.forest_stats_reasons(r_source)
    gate = {'enabled': True, 'bands_masked_frac': [], 'bands_ca46': [],
            'n_bands_over_gate': 0, 'n_lines_in_masked_absorbers': 0,
            'blue_side_igm_masked': None, 'b_source': None, 'z_source': None,
            'note': ('API-4 does no band integration: the band-fraction verdict quantity of F-103① lives on the S1 side (diagnostics.cross_link_band_fracs uses the same methodology as the n_masked/used of band_integrals); this endpoint handles ② line centers falling in masked regions and ④ the blue-end statement')}
    if not flags['absorber_ident']:
        gate = {'enabled': False, 'bands_masked_frac': [], 'bands_ca46': [],
                'n_bands_over_gate': 0, 'n_lines_in_masked_absorbers': 0,
                'blue_side_igm_masked': None, 'b_source': None,
                'z_source': None,
                'note': 'Not enabled (all three U-48 switches are off, F-105①: the verdict quantity takes the "not enabled" value)'}
        return [], gate, forest
    lya = _diag.lya_entry(_reg.M6_LINE_TABLE)
    if lya is None or lya[1] is None:
        why = _diag._ABS_GATE_NOTE if lya is None else \
            ('The Lyα entry of the M-6 line table lacks f_osc: the wing-profile τ calibration (∫σdν = πe²f/(m_ec)) has no f input (F-98①/F-99)')
        e = _diag.absorber_gate_entry(reason=why)
        e['notes'].append(why)
        return [e], gate, forest
    lam0_lya, f_lya, _lya_row = lya
    # z_abs's three routes (§3.9.3.1's z_abs row): metal_lines (M-6 + this request's measured metal-line rows)
    # → user_z (an explicit z) → the gate cell (no input source)
    z_abs = z_err = z_source = None
    metal = _metal_entry(_reg.M6_LINE_TABLE, line_in.get('lambda_rest_aa'))
    metal_ids = []
    if metal is not None and row.get('detected') \
            and row.get('lambda_obs_vac_aa'):
        lam0_m = float(metal['lambda0_rest_aa'])
        if metal.get('line_frame') == 'air':
            import wavconvert
            lam0_m = wavconvert.air_to_vacuum(lam0_m)
        lam_obs = float(row['lambda_obs_vac_aa'])
        z_abs = lam_obs / lam0_m - 1.0
        z_err = ((1.0 + z_abs) * float(row['lambda_err_aa']) / lam_obs
                 if row.get('lambda_err_aa') else None)
        z_source = 'metal_lines'
        metal_ids = [metal.get('species')]
    elif z_explicit and float(z_eff) > 0:
        # The user_z route requires an explicit z>0: an upload/record-backfilled z=0.0 is Q-12's default, not a user-declared
        # systemic redshift ⇒ it does not impersonate user_z (a z=0 Lyα wing has no physical meaning either)
        z_abs, z_source = float(z_eff), 'user_z'
    if z_abs is None:
        why = ("z_abs has no input source: the metal-line route requires the M-6-reviewed line table plus this request's metal-line rows, and the user_z route requires an explicit z (the request z or the spectrum record); both are missing (F-98①)")
        e = _diag.absorber_gate_entry(reason=why)
        e['notes'].append(why)
        return [e], gate, forest
    b_kms, b_source = _diag.b_pin(r_res=r_res)      # F-99②' three-route priority
    gate['b_source'] = b_source                     # F-103③: the single-error-path declaration
    gate['z_source'] = z_source
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sig)
          & (sig > 0))
    ident = _diag.absorber_ident_numeric(
        lam, flux, sig, z_abs=z_abs, lambda_rest_lya_vac_aa=lam0_lya,
        f_osc=f_lya, b_kms=b_kms, r_res=r_res, ok=ok,
        do_fit=bool(flags['wing_logn']), budget_left=budget_left)
    wf = ident.get('wing_fit') or {}
    e = _diag.absorber_gate_entry(
        system_id='abs-1', z_abs=z_abs, z_err=z_err, z_source=z_source,
        lambda_rest_lya_vac_aa=lam0_lya,
        wing_b_assumption_kms=b_kms, b_source=b_source,
        cont_family_a=wf.get('cont_family_a'),
        cont_family_b=wf.get('cont_family_b'),
        wing_snr_res=ident.get('wing_snr_res'),
        wing_n_pixels=ident.get('wing_n_pixels'),
        detect_sigma=ident.get('detect_sigma'),
        intervening_or_host=ident.get('intervening_or_host'),
        metal_line_ids=metal_ids)
    e['class_thresholds_dex'] = _diag.class_thresholds_dex()
    es = {'wing_snr_res': 'count', 'wing_n_pixels': 'count',
          'detect_sigma': 'count', 'class': 'metadata',
          'class_thresholds_dex': 'metadata', 'intervening_or_host': 'metadata',
          'b_source': 'metadata', 'wing_b_assumption_kms': 'metadata',
          'cont_family_a': 'metadata', 'cont_family_b': 'metadata'}
    esc = dict.fromkeys(es, 'metadata')
    esc.update({'wing_snr_res': 'stat', 'wing_n_pixels': 'stat',
                'detect_sigma': 'stat'})
    if z_source == 'metal_lines':
        es['z_abs'] = 'covariance'
    else:
        es['z_abs'] = 'none'
        e['notes'].append(
            'z_source=user_z: z_abs is an input ⇒ it goes through the metadata row, z_err null plus this written reason, and the wing route no longer computes a profile for it (§3.9.3.1 z_abs row/F-103③)')
    # err_scope['z_abs'] is always 'stat' (orthogonal to err_source): err_scope describes the quantity's
    # error **convention family** (the random term's magnitude), while err_source describes **whether this path gives an error** —
    # the user_z route's err_source='none' (value null + a written reason, TXT-23) does not change the scope word;
    # the metal_lines route's err_source='covariance' (λ_err change of variables, §3.9.3.1's z_abs row).
    esc['z_abs'] = 'stat'
    # The blue-side IGM (F-103④): the mask segments were already merged as the fifth kind before measurement; this cell re-derives per z_abs
    # for re-verification (when the metal-refined z differs from z_eff, say so; both verdict quantities are re-checkable)
    lam_a = lam0_lya * (1.0 + float(z_abs))
    lo_b = lam_a * (1.0 - C_WING_RED_KMS / _diag.C_C_KMS)
    if float(np.min(lam)) <= lam_a:
        e['masked_ranges'] = [[max(lo_b, float(np.min(lam))), lam_a]]
        e['blue_side_igm_masked'] = True
        gate['blue_side_igm_masked'] = True
        if z_source == 'metal_lines' and abs(float(z_abs) - float(z_eff)) > 1e-4:
            e['notes'].append(
                'The blue-side segments of the fifth mask class are placed using the pre-measurement z_eff=%.5f (F-106①: masking precedes measurement); the masked_ranges of this cell are re-derived at z_abs=%.5f for review (F-103①)'
                % (float(z_eff), float(z_abs)))
    else:
        e['blue_side_igm_masked'] = False      # The spectrum does not cover Lyα ⇒ the blue side cannot participate
        gate['blue_side_igm_masked'] = False
    # F-98②: the detection significance answers only "is it detected"
    if ident.get('detected') is False:
        e['notes'].append(
            'Detection significance %.1f < C_ABS_DETECT_SIGMA=%s: the absorption feature is not detected; this threshold answers only whether it is detected, not whether the column density is good (F-98②)'
            % (ident.get('detect_sigma') or 0.0, C_ABS_DETECT_SIGMA))
    # F-99/F-100: the wing fitting (only with wing_logn on)
    if not flags['wing_logn']:
        e['notes'].append('The wing_logn switch is off: no fitting; the whole wing_logn family is null (U-48 linkage; the classification-threshold scheme requires N ⇒ class is also null, F-98③)')
    elif ident.get('verdict') != 'ok' or not wf or wf.get('verdict') != 'ok':
        why = ident.get('reason') or wf.get('reason') or 'Wing fitting was not executed'
        e['notes'].append(why)
    else:
        e.update({'wing_logn': wf['wing_logn'],
                  'wing_logn_err_lo': wf['wing_logn_err_lo'],
                  'wing_logn_err_hi': wf['wing_logn_err_hi'],
                  'wing_logn_alt': wf['wing_logn_alt'],
                  'wing_logn_alt_err_lo': wf['wing_logn_alt_err_lo'],
                  'wing_logn_alt_err_hi': wf['wing_logn_alt_err_hi'],
                  'wing_spread_dex': wf['wing_spread_dex']})
        es['wing_logn'] = es['wing_logn_alt'] = 'profile'
        esc['wing_logn'] = esc['wing_logn_alt'] = 'stat'
        e['class'] = _diag.classify_logn(wf['wing_logn'])
        if e['class'] is None:
            e['notes'].append('log N does not reach the C_ABS_CLASS_LLS threshold ⇒ class is null (not a class name; the strings none/other are forbidden, F-98③)')
        if wf.get('ca44'):
            e['warnings'].append(_warn('CA-44', wf['ca44'],
                                       reason='zero_width_err'))
        # F-100③/CA-45: the two families' difference over threshold ⇒ interval wording (quadrature synthesis forbidden)
        if (wf.get('wing_spread_dex') or 0.0) > C_WING_SPREAD_DEX:
            e['warnings'].append(_warn(
                'CA-45', 'The log N difference between the two continuum families is %.3f > C_WING_SPREAD_DEX=%s: the dominant term is the continuum placement, and it must not be read as 1σ (F-100③); both values and all four interval endpoints are listed, and adding wing_spread_dex in quadrature into the error bar is forbidden'
                % (wf['wing_spread_dex'], C_WING_SPREAD_DEX)))
        # F-104④: the b envelope (sensitivity display only, not into err_source; charged to the C_BOOT_N_BUDGET pool)
        env, env_reason = _diag.b_envelope(
            lam, flux, sig, z_abs=z_abs, lambda_rest_lya_vac_aa=lam0_lya,
            f_osc=f_lya, ok=ok,
            budget_left=(None if budget_left is None
                         else budget_left - (wf.get('n_profile_evals') or 0)))
        if env:
            e['notes'].append(
                'b 包络（C_WING_B_GRID_KMS，只作灵敏度展示、不进 err_source，'
                '三次固定-b 重拟合计入 C_BOOT_N_BUDGET 同一预算池，F-104④/'
                'F-95③）：' + '；'.join('b=%.0f km/s ⇒ logN=%.2f'
                                       % (r['b_kms'], r['wing_logn'])
                                       for r in env))
        elif env_reason:
            e['notes'].append('b 包络：' + env_reason)
        # F-99①: the z-window sensitivity (wired in the P3d review's P1-4, the sole consumption point of C_WING_Z_WIN_SIGMA) —
        # z refits logN at three points within the metal lines' ±C_WING_Z_WIN_SIGMA·σ_z, echoing
        # logn_spread_over_z (an appended key, sensitivity display only; z's error still goes through z_err's
        # covariance path, F-103③); charged to the shared C_BOOT_N_BUDGET pool too (when the b envelope was already
        # billed, deduct per its need=3×110, so the two envelopes never double-bill the same allowance).
        _z_budget = (None if budget_left is None
                     else budget_left - (wf.get('n_profile_evals') or 0)
                     - (3 * 110 if env else 0))
        zenv, zenv_reason = _diag.z_envelope(
            lam, flux, sig, z_abs=z_abs, z_err=z_err,
            lambda_rest_lya_vac_aa=lam0_lya, f_osc=f_lya, b_kms=b_kms, ok=ok,
            budget_left=_z_budget)
        if zenv:
            e['logn_spread_over_z'] = (max(r['wing_logn'] for r in zenv)
                                       - min(r['wing_logn'] for r in zenv))
            e['notes'].append(
                'z 窗口灵敏度（F-99①：z 只在金属线 ±C_WING_Z_WIN_SIGMA·σ_z 窗口'
                '内变、不作自由参；三点重拟只作灵敏度展示、不是 z 的误差——'
                'z_err 另走 covariance 一条）：' + '；'.join(
                    'z=%.5f ⇒ logN=%.2f' % (r['z_abs'], r['wing_logn'])
                    for r in zenv))
        elif zenv_reason:
            e['notes'].append('z 窗口灵敏度：' + zenv_reason)
    # F-104: metal_sat_check (sat_flag is derived only from the linked line rows' depth/depth_err;
    # this family introduces no new sat_*_err columns, T-74④)
    if flags['metal_sat_check']:
        e['notes'].append(
            'Single-cloud assumption (standing note of F-104⑤): the column density obtained with the same b is strictly correct only for a single absorbing cloud; multi-component/bimodal optical-depth distributions underestimate the metal column density')
        if metal is not None and row.get('detected') \
                and row.get('depth') is not None:
            ratio = 1.0 - float(row['depth'])      # The line-center flux ratio F/C
            e['sat_flag'] = ('saturated' if ratio < C_SAT_DEPTH_FLOOR
                             else 'unsaturated')
            e['metal_sat_flags'] = [{'species': metal.get('species'),
                                     'sat_flag': e['sat_flag']}]
            br = []
            if row.get('snr_res') is None \
                    or float(row['snr_res']) < C_AOD_SNR_RES_MIN:
                br.append('Signal-to-noise per resolution element %s < C_AOD_SNR_RES_MIN=%s'
                          % (row.get('snr_res'), C_AOD_SNR_RES_MIN))
            if row.get('n_pix_per_res') is None \
                    or float(row['n_pix_per_res']) < C_AOD_SAMP_MIN:
                br.append('Sampling per resolution element %s < C_AOD_SAMP_MIN=%s'
                          % (row.get('n_pix_per_res'), C_AOD_SAMP_MIN))
            if br:
                e['notes'].append(
                    'Na(v) 互比不适用（' + '；'.join(br) + '）：sat_flag 退回 '
                    'C_SAT_DEPTH_FLOOR 单一判据，并写明是哪一支不满足（F-104①）')
            else:
                e['notes'].append(
                    'The AOD applicability conditions are met (both branches pass: snr_res ≥ C_AOD_SNR_RES_MIN=%s and n_pix_per_res ≥ C_AOD_SAMP_MIN=%s); this request has a single linked line ⇒ it still falls back to the single C_SAT_DEPTH_FLOOR criterion (the strong/weak doublet cross-comparison of the same ion needs a second line in the same line region, same reason as the §3.9.3.1 ratio row, F-104①)'
                    % (C_AOD_SNR_RES_MIN, C_AOD_SAMP_MIN))
            e['notes'].append(
                'The AOD effects cancel in both directions (F-104②; reporting only one is a bias): noise biases the Na(v) integral high (over-estimated by less than 10% for S/N per resolution element ≳7, L-55①); unresolved deep lines bias the apparent column density low (underestimate the true column density at high line depths, L-55④, the opposite direction)')
        else:
            e['notes'].append(
                'metal_sat_check is on but there are no linked measured metal-line rows (the M-6 match is missing or the line is not detected) ⇒ sat_flag is null plus this written reason (F-94③)')
    # F-103②: a candidate line center inside an absorber-system mask segment ⇒ the line row raises CA-46 and counts
    lc = row.get('lambda_center_input_aa')
    for seg in e['masked_ranges']:
        if lc is not None and seg[0] <= float(lc) <= seg[1]:
            gate['n_lines_in_masked_absorbers'] += 1
            row.setdefault('warnings', []).append(_warn(
                'CA-46', 'The candidate line center %.2f Å falls inside the absorber mask segment [%.2f, %.2f]: S1 band quantities and S3 wing quantities must not be placed side by side for physical comparison (the same mask_hash is already inconsistent, F-103②/CA-46); the EW/flux of this line must not be compared side by side with the wing_logn of the same source'
                % (float(lc), seg[0], seg[1])))
            break
    e['err_source'] = es
    e['err_scope'] = esc
    return [e], gate, forest


def _union_segs(segs):
    'Interval union (after sorting, one merge pass over overlapping/abutting segments) — the value domain of absorber_system_masked: same source as absorber_systems[].masked_ranges (P3d review P1-3), no separate mask path.'
    out = []
    for lo, hi in sorted((float(s[0]), float(s[1])) for s in segs):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


# ─── API-4 ───────────────────────────────────────────────────────────────

@specphot_bp.route('/line', methods=['POST'])
def line():
    if not _compute_gate.acquire(blocking=False):
        return _err('server_busy', 'A computation is already running; please try again later',
                    429, reason='busy', retry_after_s=2)
    try:
        try:
            body_out = _compute_line()
        except (SpecLoadError, LN.LineError, _LineApiError) as e:
            if isinstance(e, SpecLoadError):
                return _load_error_response(e)
            return _line_error_response(e)
        return jsonify(body_out)
    finally:
        _compute_gate.release()


def _num_or_none(v):
    if v is None or v == '':
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _compute_line():
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        raise _bad('bad_enum', 'The request body should be a JSON object')
    # Q-23: one of two sources (the same loading path as API-2/3)
    sid, spec = body.get('spectrum_id'), body.get('spectrum')
    if (sid is None) == (spec is None):
        raise _bad('source_ambiguous', 'Exactly one of spectrum_id and spectrum must be provided')
    if spec is not None and not isinstance(spec, dict):
        raise _bad('bad_enum', 'spectrum must be a JSON object')
    if sid is not None:
        if isinstance(sid, bool) or not (
                isinstance(sid, int)
                or (isinstance(sid, str) and sid.strip().isdigit())):
            raise _bad('bad_enum', f"Invalid spectrum_id type ({sid!r}): it must be an integer")
        sid = int(sid)
    # Q-18: line_kind is required with no default (F-66; missing/invalid ⇒ E-09 line_kind_required,
    # never reaching step 3 — this endpoint is API-4's step-3 computation core, and a missing line kind refuses the whole request)
    line_kind = body.get('line_kind')
    if line_kind not in ('emission', 'absorption'):
        raise _e09('line_kind_required',
                   'line_kind is required and must be ∈ {emission, absorption}, no default (Q-18/F-66: the two line classes play opposite roles on the two sides of the continuum; without confirmation it must not advance to step 3)')
    # line{} (F-34's line-region candidate row): species/id_table are echo-only, lambda_rest_aa is required
    line_in = body.get('line') or {}
    if not isinstance(line_in, dict):
        raise _bad('bad_enum', 'line must be a JSON object')
    lam_rest = _num_or_none(line_in.get('lambda_rest_aa'))
    if lam_rest is None or lam_rest <= 0:
        raise _bad('line_center_missing',
                   'line.lambda_rest_aa is required and must be a positive finite number (F-34 line center; this scheme does no velocity back-inference, and the line center is always given by the caller)')
    half_width = body.get('window_halfwidth_aa')
    if half_width is None:
        half_width = C_LINE_WIN
    half_width = _num_or_none(half_width)
    if half_width is None or not 0 < half_width <= 10 * C_LINE_WIN:
        raise _bad('bad_enum', f"window_halfwidth_aa must be a finite number within (0, {10 * C_LINE_WIN:g}] (defaults to C_LINE_WIN)")
    # The baseline (F-36): order is consumed (lines.baseline_fit); side_px/iter's spec values
    # C_BASE_SIDE/C_BASE_ITER are pinned inside lines.py — a request giving other values ⇒ explicit refusal
    # (not silently adopted, not silently ignored; the implementation restriction is registered).
    base_in = body.get('baseline') or {}
    if not isinstance(base_in, dict):
        raise _bad('bad_enum', 'baseline must be a JSON object')
    b_order = base_in.get('order', 1)
    if isinstance(b_order, bool) or not isinstance(b_order, int) \
            or not 0 <= b_order <= C_POLY_ORDER_MAX:
        raise _bad('bad_enum', f"baseline.order must be an integer within [0, {C_POLY_ORDER_MAX}] (F-62④/Q-15)")
    b_side = base_in.get('side_px', C_BASE_SIDE)
    if b_side != C_BASE_SIDE:
        raise _bad('baseline_side_px_fixed',
                   f"baseline.side_px is pinned to C_BASE_SIDE={C_BASE_SIDE} this cycle (the side-band design of F-36; changing the value belongs to the U-25 manual-edit path of P3c)")
    b_iter = base_in.get('iter', C_BASE_ITER)
    if b_iter != C_BASE_ITER:
        raise _bad('baseline_iter_fixed',
                   f"baseline.iter is pinned to C_BASE_ITER={C_BASE_ITER} this cycle (F-36)")
    # Q-21/U-26: the profile vocabulary. voigt (P3b) follows F-39's gate: open only when R is available (r_source='user');
    # with the whole catalog lacking R (the in-catalog status quo, M-4 unfinished) ⇒ always refused (E-14, copy aligned with F-39's original).
    r_res = _num_or_none(body.get('R'))
    if body.get('R') is not None and (r_res is None or r_res <= 0):
        raise _bad('bad_enum', 'R must be a positive finite number or null (U-27; r_source is echoed accordingly)')
    r_source = 'user' if r_res is not None else 'none'     # F-69's vocabulary
    profile = body.get('profile', 'gauss1')
    if profile not in _PROFILES:
        raise _bad('bad_enum', f'profile ∈ {_PROFILES}（U-26）')
    if profile == 'voigt' and r_res is None:
        raise _bad('voigt_disabled_no_r',
                   "profile='voigt' but no instrument resolution R in the whole library (r_source='none', M-4 not completed): the width can only be reported as the observed width (TXT-8/CA-08), and voigt is disabled (F-39/U-26/T-22)")
    sky_handling = body.get('sky_handling', 'mask')
    if sky_handling not in ('mask', 'subtract'):
        raise _bad('bad_enum', "sky_handling ∈ {'mask', 'subtract'}（U-31）")
    if sky_handling == 'subtract':
        # F-86 (P3c's true unlock): depends only on the C_MASK_EMIS_TABLE constant and the spectrum data itself (not on
        # M-6's line-table frames/f values) ⇒ goes through lines.sky_subtract's real implementation; atmospheric absorption bands can
        # always only be masked (F-72①), with failure automatically falling back to mask + CA-37; sky_subtraction enters
        # not_in_budget[]（F-58/F-72②）。
        pass
    # W-25①: line_frame per line, filled after user verification (F-38/M-6); 'unknown' is not in its value domain
    line_frame = body.get('line_frame')
    if line_frame is not None and line_frame not in _LINE_FRAMES:
        raise _bad('bad_enum', f"line_frame ∈ {tuple(_LINE_FRAMES)} or null (F-38: filled in after user verification; independent of the spectrum-level lambda_frame)")
    z_req = _num_or_none(body.get('z'))
    if body.get('z') is not None and (z_req is None or z_req < 0):
        raise _bad('bad_enum', 'z must be a non-negative finite number or null (null = use the spectrum record/default)')
    n_boot = body.get('n_boot', C_BOOT_N)
    if isinstance(n_boot, bool) or not isinstance(n_boot, int) \
            or not 1 <= n_boot <= C_MAX_BOOT:
        raise _bad('bad_enum', f"n_boot must be an integer within [1, {C_MAX_BOOT}] (Q-15)")
    err_seed = body.get('err_seed')
    if err_seed is not None and (isinstance(err_seed, bool)
                                 or not isinstance(err_seed, int)
                                 or not 0 <= err_seed <= 2 ** 63 - 1):
        raise _bad('err_seed', 'err_seed must be null or an integer within [0, 2^63-1] (Q-35)')
    # W-25①②' strong-submission switches (implementation discretion: the spec gives no key names, see the module docstring)
    velocity_output = body.get('velocity_output', False)
    if not isinstance(velocity_output, bool):
        raise _bad('bad_enum', 'velocity_output must be a boolean')
    # U-48's diagnostics three keys (F-105③: only this endpoint accepts them; Q-27 accepts only booleans). P3d's real implementation:
    # linkage (W-35/U-48): wing_logn and metal_sat_check are disabled when absorber_ident is off
    # (dependencies laid bare, never silently enabled along with it) ⇒ E-14; missing M-4/M-6 prerequisites ⇒ the availability sub-gate
    # downgrades inside _absorber_stage (null + a written reason, never inventing semantics).
    diag = body.get('diagnostics') or {}
    if not isinstance(diag, dict):
        raise _bad('bad_enum', 'diagnostics must be a JSON object')
    if any(not isinstance(v, bool) for v in diag.values()):        # Q-27
        raise _bad('bad_enum', 'The values of diagnostics can only be booleans (Q-27)')
    d_flags = {'absorber_ident': bool(diag.get('absorber_ident', False)),
               'wing_logn': bool(diag.get('wing_logn', False)),
               'metal_sat_check': bool(diag.get('metal_sat_check', False))}
    if (d_flags['wing_logn'] or d_flags['metal_sat_check']) \
            and not d_flags['absorber_ident']:
        raise _bad('u48_requires_absorber_ident',
                   'U-48 linkage: wing_logn and metal_sat_check are disabled when absorber_ident is off (W-35: dependencies are laid out explicitly, not silently enabled along with it)')
    # Q-33: preprocess{} in the same shape as API-2/3's (the same F-113① block)
    pp = body.get('preprocess') or {}
    if not isinstance(pp, dict):
        raise _bad('bad_enum', 'preprocess must be a JSON object')
    factor, pp_ranges, smooth_px, errcol_choice = pre.validate_request(pp)
    mask_raw = body.get('mask') or []
    if not isinstance(mask_raw, list):
        raise _bad('bad_enum', 'mask must be an array')
    mwq = body.get('mw') or {}
    if not isinstance(mwq, dict):
        raise _bad('bad_enum', 'mw must be a JSON object')
    try:
        ebv_override = None if mwq.get('ebv') is None else float(mwq['ebv'])
    except (TypeError, ValueError):
        raise _bad('not_finite', 'Invalid mw.ebv type')
    if ebv_override is not None and not (math.isfinite(ebv_override)
                                         and ebv_override >= 0):
        raise _bad('not_finite', 'mw.ebv must be a finite non-negative number')

    # ST-5's heavy-tier hard timeout: §7.6's table value 5 s (the S2/S3/API-8 tier)
    deadline = time.monotonic() + 5.0

    def _deadline_check():
        if time.monotonic() > deadline:
            raise SpecLoadError('E-11', 'Computation timed out (ST-5 heavy-tier hard timeout of 5 s); it is recommended to narrow the line window or lower n_boot', status=504)

    # Loading (in-catalog/uploads share the path) + Galactic extinction + the error-column verdict + de-biased σ — the same batch of
    # photometry/preprocess functions as API-2/3, no second implementation (F-113①' same-source pipeline)
    ls = load_spectrum_by_id(sid) if sid is not None else _load_upload_arrays(spec)
    meta, top_warn = ls['meta'], list(ls['warnings'])
    lam = ls['lam_aa']
    # F-103①/F-106① order: absorber-system mask segments (the fifth kind) merge in **before** measurement — with U-48 on and
    # M-6's line table giving Lyα and z explicitly available, the Lyα blue-side IGM segments merge into merge_masks's
    # absorber slot (mask_hash's 4th slot); missing prerequisites ⇒ empty segments, byte-identical to the P3c baseline.
    z_explicit = (z_req is not None) or (meta or {}).get('z') is not None
    z_eff = (meta or {}).get('z') if z_req is None else z_req
    z_eff = z_eff or 0.0
    absorber_segs = _diag.absorber_mask_segs(lam, z_eff, _reg.M6_LINE_TABLE) \
        if d_flags['absorber_ident'] and z_explicit else []
    # The blue-side IGM segments' merge itself is not CA-46 (its closure trigger set's three items are in T-23/F-103, not extended);
    # the mask change is echoed via mask_hash (the 4th slot) and absorber_systems[].masked_ranges.
    masks = pre.merge_masks(lam, list(mask_raw) + pp_ranges,
                            absorber_ranges=absorber_segs)
    if masks['n_ignored']:
        top_warn.append(_warn('CA-10', f"{masks['n_ignored']} mask segments invalid or with no overlap with the spectral coverage; ignored (V-13)"))
    flux_corr, mw = _apply_mw(ls, mwq, ebv_override, top_warn)
    ec = _errcol_stage(ls, flux_corr, errcol_choice, 'auto', top_warn)
    mask_h = pre.mask_hash(masks, lam, ls['spec_hash'])
    pp_h = pre.preprocess_hash(mask_h, factor, ec['ev']['verdict'],
                               ec['errcol_accepted'], ls['spec_hash'])
    ckey = pre.f80_hash(['line', sid, ls['spec_hash'],
                         line_in, line_kind, half_width, base_in, profile,
                         (r_res, r_source), sky_handling, line_frame, z_req,
                         n_boot, err_seed, velocity_output, diag,
                         mask_h, pp_h, factor,
                         mwq.get('correct', True), ebv_override,
                         SPEC_PHOT_VERSION,
                         # The upload's meta is request-carried input (A-7, entering the keys like API-2/3)
                         meta], n=16)
    with _cache_lock:
        if ckey in _result_cache:
            _result_cache.move_to_end(ckey)
            return _result_cache[ckey]
    if ec['ca47_note']:
        top_warn.append(_warn('CA-47', ec['ca47_note'][1],
                              reason=f"errcol_{ec['ca47_note'][0]}"))
    sg = _sigma_stage(ls, flux_corr, ec['use_col'], len(lam), top_warn)
    if not bool(np.any(np.asarray(sg['sigma_px'], dtype=float) > 0)):
        raise _bad('sigma_unavailable', 'Neither the uncertainty column nor the proxy σ is available: S3 line measurement requires per-pixel σ (it must not be faked with 0, TXT-23)')
    # F-106①' order: extinction ⇒ mask ⇒ coaddition ⇒ only then measurement (the same rebin path as API-3)
    rebin_info = None
    if factor > 1:
        rebin_info = pre.rebin_stage(lam, flux_corr, sg['sigma_px'],
                                     masks['mask_bool'], factor, sg['rho'])
        top_warn.append(_warn('CA-06', f"The spectrum is coadded (factor={factor}): the white-noise premise is broken; sigma_method=second_diff_degraded (F-108⑥/F-97⑦)"))
        top_warn.extend(pre.ca49_warnings(factor, rebin_info['echo']['rebin_gain'],
                                          rebin_info['echo']['px_per_fwhm_after'],
                                          rebin_info['rho_echoed']))
    lam_a = np.asarray(rebin_info['lam'] if factor > 1 else lam, dtype=float)
    flam_a = np.asarray(rebin_info['flux'] if factor > 1 else flux_corr,
                        dtype=float)
    sig_a = np.asarray(rebin_info['sigma'] if factor > 1 else sg['sigma_px'],
                       dtype=float)
    ok = np.isfinite(lam_a) & np.isfinite(flam_a) & np.isfinite(sig_a) \
        & (sig_a > 0)
    lam_a, flam_a, sig_a = lam_a[ok], flam_a[ok], sig_a[ok]
    if lam_a.size < 8:
        raise SpecLoadError('E-04', f"Usable pixels {lam_a.size} < 8 (too_few_pixels)",
                            reason='too_few_pixels')

    # W-25①②' frame gates (triggered only on strong submission; the two reasons/wordings must not be merged, the module docstring)
    spec_frame = (meta or {}).get('lambda_frame')
    if velocity_output:
        if line_frame not in _LINE_FRAMES:                    # W-25① the line-table side
            raise _bad('line_frame_unverified',
                       "The line-table frame has not been reviewed by M-6 (line_frame not verified and filled in as air/vacuum): position lines serve only as markers, and any vel_* output is rejected — the air/vacuum ambiguity of the host's integer line tables is itself an 82–87 km/s systematic offset (Q-22/W-25①/F-38)")
        if spec_frame == 'unknown':                           # W-25② the spectrum level
            raise _bad('lambda_frame_unknown',
                       "Spectrum-level lambda_frame='unknown': the wavelength axis of this spectrum has no declared frame, so vel_*/z_fit are disabled (W-25②/F-79②/U-39); this and the line-table-side line_frame gate are two independent gates, and the wording must not be merged")
        top_warn.append(_warn(
            'CA-44', 'velocity_output=true: the M-6 line-table review is not completed this cycle, so vel_*/z_fit are still returned as null (for the reservation rationale see velocity_family_note)', reason='m6_pending'))

    # The line center (observer-frame vacuum Å) = λ_rest·(1+z); z_eff/z_explicit were already adjudicated after loading (Q-12)
    lam_center = lam_rest * (1.0 + z_eff)
    _deadline_check()
    try:
        row = LN.measure_line(
            lam_a, flam_a, sig_a, lam_center, line_kind,
            profile=profile, baseline_order=b_order, half_width=half_width,
            z=z_eff, r_resolution=r_res, n_boot=n_boot,
            budget_left=C_BOOT_N_BUDGET, err_seed=err_seed,
            spec_hash=ls['spec_hash'], sky_handling=sky_handling)
    except LN.LineError as e:
        # The Q-20/F-72③ reconciliation (the module docstring): lines.LineError's **machine reason sits in
        # e.details['reason']** (the e.reason slot is F-72③'s human copy — containing the two wordings "atmospheric absorption band/
        # sky emission line", which must never be mixed, T-20); only the two mask-conflict kinds are intercepted here,
        # with other LineErrors (too_few_pixels/baseline_cond_max etc.) raised as-is.
        mreason = (e.details or {}).get('reason')
        if mreason in _MASK_KIND_OF:
            raise _LineApiError(e.code, mreason, e.reason,
                                {k: v for k, v in (e.details or {}).items()
                                 if k != 'reason'})
        raise
    _deadline_check()

    # §4.2's LineResult key-set completion (F-94⑤: value and error keys in the same batch; F-67's mutually exclusive empties already
    # guaranteed by measure_line). This request is one line per row (§5.2.3's single line object); the line-ratio ratio
    # family needs multiple lines in the same line region (§3.9.3.1), so a single-row request ⇒ null + a written reason. The column-density family needs
    # M-6's oscillator-strength library (f_source), not yet prepared this phase ⇒ null + a written reason (F-71).
    notes = ['This request has a single line in one row: the line ratios ratio/ratio_ref/ratio_err require a second emission line in the same line region (§3.9.3.1); single-row requests are always null',
             'The column-density family (column_density/f_oscillator/f_source) requires the M-6-reviewed oscillator-strength library (F-71/L-26), which is not prepared this cycle ⇒ null (reserved; P3c)']
    row.update({
        'species': line_in.get('species'),
        'lambda_rest_vac_aa': lam_rest,
        'line_frame': line_frame,                 # F-38 echoed per line (null=unverified)
        'model': profile,                         # §4.2's LineResult.model = the profile
        'r_source': r_source,
        # F-72②/U-31/F-86: sky_handling='subtract''s real-implementation result (lines.sky_subtract;
        # a CA-37 fallback ⇒ False and it is not claimed as subtracted); 'mask' is always False.
        'sky_subtracted': bool((row.get('sky_subtract') or {})
                               .get('sky_subtracted')),
        # F-58: the error-budget-excluded components' lower-bound set (sky_subtraction always present —
        # whether or not this request subtracts, the sky background is outside the error budget; T-51's CA-37 branch is included likewise).
        'not_in_budget': ['wavecal', 'aperture', 'flux_calibration',
                          'sky_subtraction'],
        'mask_applied': {'abs_table': C_MASK_ABS_TABLE,
                         'emis_table': C_MASK_EMIS_TABLE},
        'baseline_type': row.get('baseline', {}).get('poly_basis'),
        'cond_G': None,   # §4.2's LineResult key set (F-94⑤); S3 establishes no design-matrix condition number —
                          # always a None placeholder, the same precedent as S2 (continuum.py's same key always None)
        'column_density': None, 'column_density_lower_bound': None,
        'column_density_err': None, 'f_oscillator': None, 'f_source': None,
        'ratio': None, 'ratio_ref': None, 'ratio_err': None,
        'notes': notes,
        'sky_handling': sky_handling,
        'lambda_frame_spec': spec_frame,          # The spectrum level (in a separate column from line_frame, F-38)
        'velocity_output_requested': velocity_output,
    })
    # F-94⑤' key-set completion (the velocity/deconvolution error families + the non-detection upper-limit columns): detected rows'
    # upper_limit_3sigma and the velocity family's three error keys are always null with err_source='none' and a written
    # reason = velocity_family_note (M-6's status quo) / "already detected" (F-94③ forbids passing off 0;
    # the non-detection branch brings its own count channel via lines._assemble_nodetect and is not overridden here).
    for _k in ('fwhm_intr_err_aa', 'vel_fwhm_err_kms', 'vel_shift_err_kms'):
        row[_k] = None
        row['err_source'][_k] = 'none'
        row['err_scope'][_k] = 'stat'
    row.setdefault('upper_limit_3sigma', None)
    if row['upper_limit_3sigma'] is None:
        row['err_source']['upper_limit_3sigma'] = 'none'
        row['err_scope']['upper_limit_3sigma'] = 'stat'
    # baseline{type, order, cond_2, n_nodes} (§4.2's shape): type=poly (F-36),
    # n_nodes=the per-side baseline point count (C_BASE_SIDE, lines._sideband_idx's fixed design value)
    bl = dict(row.get('baseline') or {})
    bl.setdefault('type', 'poly')
    bl['n_nodes'] = C_BASE_SIDE
    row['baseline'] = bl
    row.setdefault('warnings', [])
    row['warnings'].extend([])

    sig_method_eff = 'second_diff_degraded' if factor > 1 else sg['sig_method']
    # U-48/P3d: the absorber-family assembly (all off ⇒ empty arrays/always null/not-enabled gate; the three new keys +
    # cross_link_gate always present, F-105①/T-72①②; profile evaluations and the bootstrap share the budget pool, F-95③)
    systems, xlink_gate, forest_reasons = _absorber_stage(
        lam_a, flam_a, sig_a, d_flags, z_eff, z_explicit, r_res, r_source,
        row, line_in,
        budget_left=C_BOOT_N_BUDGET - int(row.get('n_boot') or 0))
    # absorber_system_masked[] (§4.2's key slot, completed in the P3d review's P1-3): this family's mask segments' union
    # (the same source as absorber_systems[].masked_ranges, no separate path — F-103①/F-107①' the same
    # mask_hash 4th slot); U-48 off/no segments ⇒ [] (the key always present, F-94④'s key-set discipline)
    sys_masked = _union_segs([s for e in systems
                              for s in (e.get('masked_ranges') or [])])
    body_out = {
        'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': top_warn,
        'spectrum_id': ls['spectrum_id'], 'spectrum_source': ls['source'],
        'spec_hash': ls['spec_hash'], 'tid': ls['tid'],
        'meta': {k: meta.get(k) for k in ('ra_deg', 'dec_deg', 'z', 'category',
                                          'mjd', 'time_precision_d',
                                          'lambda_frame')},
        'meta_provenance': ls['meta_provenance'],
        'lambda_frame_converted': ls['lambda_frame_converted'],
        'n_below_convert': ls['n_below_convert'],
        'mw': mw,
        'line_requested': {'species': line_in.get('species'),
                           'lambda_rest_aa': lam_rest,
                           'id_table': line_in.get('id_table')},
        'line_kind': line_kind, 'line_frame': line_frame,
        'r_source': r_source, 'sky_handling': sky_handling,
        'z_eff': z_eff, 'lambda_center_obs_aa': lam_center,
        'half_width_aa': half_width,
        # W-25' gate-structure echo (both present; vel_*/z_fit always null this phase, M-6)
        'frame_gates': {
            'w25_1_line_side': {'line_frame': line_frame,
                                'verified': line_frame in _LINE_FRAMES,
                                'reason': ('line_frame_unverified'
                                           if line_frame not in _LINE_FRAMES
                                           else None)},
            'w25_2_spectrum_side': {'lambda_frame': spec_frame,
                                    'blocked': spec_frame == 'unknown',
                                    'reason': ('lambda_frame_unknown'
                                               if spec_frame == 'unknown'
                                               else None)},
            'vel_outputs_enabled': False,      # M-6 unverified ⇒ P3c enabled
        },
        'mask_hash': mask_h,
        'preprocess': pre.response_block(
            masks, mask_h, pp_h, factor,
            factor == 1 and not masks['user'] and ec['ev']['verdict'] == 'ok'
            and not ec['errcol_accepted'],
            ec['ev']['verdict'], ec['errcol_accepted'],
            0, False,
            rebin=(rebin_info['echo'] if factor > 1 else None), s2=None),
        'read_stats': ls['read_stats'],
        'sigma_method': sig_method_eff, 'rho_lag1': sg['rho'],
        'errcol_verdict': ec['ev']['verdict'],
        'errcol_accepted': ec['errcol_accepted'],
        'lines': [row],
        # diagnostics（F-105①/T-72②：absorber_systems/forest_stats/
        # forest_stats_reasons + cross_link_gate's four keys always present; with U-48 all off, the first three are
        # empty arrays/always null/the closed-set reasons, cross_link_gate takes the "not enabled" value, and the numeric and existing keys are
        # byte-identical to the P3c baseline — T-72①' comparison domain excludes these four keys; the P3d review's P1-3 adds
        # absorber_system_masked (§4.2's key slot, always present, [] when empty))
        'diagnostics': {'absorber_systems': systems,
                        'forest_stats': None,
                        'forest_stats_reasons': forest_reasons,
                        'cross_link_gate': xlink_gate,
                        'absorber_system_masked': sys_masked},
    }
    with _cache_lock:
        _result_cache[ckey] = body_out
        _result_cache.move_to_end(ckey)
        while len(_result_cache) > C_CACHE_MAX:
            _result_cache.popitem(last=False)
    return body_out
