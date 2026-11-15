'specphot.photometry — API-2 (POST /photometry, S1\'s synthetic-photometry main computation). Orchestration: request validation (§5.2.1\'s Q-*) → loading (an in-catalog spectrum_id / the upload array, one of the two, Q-23) → per-point Galactic extinction correction (F-59: observer frame, before integration) → per-band band_integrals (F-46) → measured-point pairing (F-24/F-61) → the AnchorSet merge (F-78) → the mode verdict (F-13/F-14) → anchored\'s closed-form GLS (F-49…F-52) → §4.2\'s contract assembly. Read-only end to end (RO-1…RO-5); cache ST-3/F-107③; gates ST-1/ST-12. The error order discipline (F-97①②): the proxy σ̂ is first divided by k_proxy(ρ, j_used) to de-bias (fixing the estimator itself), then enters propagate_band_sigma\'s AR(1) inflation (fixing the propagation); the error column (measured values) is not de-biased. Settled conventions (implementation agreements where the spec does not pin items, re-review points for P1b/later phases): - Source-category derivation: no category column in the catalog ⇒ Transient.tags containing \'grb\' gives \'grb_afterglow\', containing \'sn\' gives \'sn_platform\', otherwise \'other\' (grb_early has no usable phase criterion; registered as pending clarification). - Magnitude rows: flux_density_unit ∈ (\'mag\',\'magnitude\') (the host extinction.MAG_UNITS convention); a NULL mag_system is treated as AB; with gext_corr=True and mag_gextcor present, take the corrected AB value, echoing gext_corr per point in anchor_provenance. - Anchored participating bands\' mag_err_cal² = max(varκ − 2·h_i·σ_stat_i², 0) (expanding the flux-space GLS\'s Cov(f_i, κ̂) = −κ·h_i·σ_syn_i²/f_i, the same source as F-56\'s delta_m × (1−h_i) shrinkage); non-participating bands = mag_err_cal_nonparticipant (F-56). - Non-anchored (direct/automatic downgrade) leaves σ_cal unevaluable ⇒ mag_err_cal=null, err_source.mag_err_cal=\'none\' with a written reason (§3.5\'s σ_cal direct row / TXT-23: what is marked none is not 0); then f_err_mjy and delta_m_err\'s err_scope=\'stat\'. - Q-31 semantics: custom_curves merged first, then checked for absence; the original does not forbid overwriting registered bands ⇒ allowed, with whether an overwrite happened discernible from the result\'s curve_source=\'upload\' echo (never silent). - ST-5: the light tier\'s hard timeout C_ENDPOINT_TIMEOUT_S does elapsed checks at computation-phase boundaries, returning E-11 (504) on timeout; it does not interrupt running numpy computations, only releasing the gate for the response as soon as possible (§8.2). - Registered, not fixed (not pinned item by item by the spec; later-phase re-review): used=False anchor rows still serve as comparison rows (F-78② only withdraws them from anchoring; comparison rows kept); when the spectrum lacks mjd, the median-epoch point is taken for magnitude anchoring (F-77); the cache query comes after spectrum loading (ckey depends on spec_hash/mask_hash, so loading must come first); mw.correct\'s request switch itself is not echoed (the application\'s result is echoed through mw{}\'s full keys); missing keys default to true (§5.2.1\'s canonical default, aligned on both ends per T-8; an explicit false still does not correct); curve_coverage\'s with_curve includes this run\'s custom_curves while registered includes only the in-catalog registry, mixing two scopes. - The F-80 serialization helpers of mask_hash/preprocess_hash have moved to preprocess.py (F-113⑤\' single-carrier discipline; this file only imports and consumes them, behavior byte-identical). P1b wiring (02b §3.14 / §9\'s P1b row): non-identity preprocess options enter preprocess.py\'s mask merging (F-107①\' four-kind union, with the automatic tables removed by default per F-72①②) and the error-column degradation verdict (F-110\' six-value closed set) after Q-33 validation; when verdict≠ok, U-53\'s errcol_choice either/or applies (falling back to the proxy ⇒ CA-47②, keeping the original column ⇒ sigma_method=\'spec_err\'+CA-47①), with errcol_accepted, the verdict, the final sigma_method, and the CA-47 tier co-occurring in three places; outliers are only searched as candidates (F-111②③, T-79③: the mask unchanged before U-52\'s confirmation); factor>1/smoothing on ⇒ E-13 (501 phase=\'P2\'). The reduction order F-108⑦ (second_diff_degraded overriding the fallback) holds as a rule-note slot this phase: P1b has no coaddition, factor is always 1, and only P2\'s factor>1 could trigger that order. P2c wiring (02b §3.12 / §9\'s P2c row): the diagnostics\' first three keys\' real implementations (diagnostics.py, F-105⑥\' zero new infrastructure) — resp_perturb (F-83: σ_resp switches to the passband-shape perturbation scatter convention, changing only the mag_err_resp/resp_method columns + diagnostics{} + CA-39), beta_matrix (F-82: the measured-vs-synthetic color β upper-triangle cell set into diagnostics{}, with CA-40 reachable), anchor_reinsert (F-84: anchor residuals re-inserted into the spectrum per band ⇒ the m_syn_local diagnostic-mirror column, causal_use=\'diagnostic_only\', the main mag column untouched). When off, no computation path is entered ⇒ T-48①\' byte-identical identity holds; the last three keys (z_from_lines/frame_probe/sky_subtract) stay at 501 phase=\'P3c\'. P2 slice 2b (model calibration unlocked, §3.3\'s model row + Q-9/Q-10/Q-34): when mode=\'model\' or auto falls to model, **replace the observed spectrum with the S2 continuum model curve** for the band integrations (out-of-coverage may extrapolate ⇒ extrapolated=true + CA-12; "calibrate flux against the model reference spectrum", L-38⚠️). The model arrives via use_model (Q-9: it must carry mask_hash/frame/flux_transform_applied and the mask_hash must equal this run\'s mask; Q-34: a default preprocess_hash ⇒ treated as the identity state); S2-side CA-44 fits must not be consumed (F-91⑦; use_model.comparable=false ⇒ E-14). The model path without use_model stays 501 (phase=\'P2\'). Propagation of S2 parameter errors to band fluxes is out of scope this phase ⇒ under model calibration, mag_err_stat/f_err_mjy/delta_m_err emit as null with a written reason (TXT-23), err_source=\'none\'.'
import math
import time

import numpy as np
from flask import jsonify, request

from app import get_session
from models import FilterDef, Lightcurve, Transient
import coords
import extinction
import wavconvert

from . import (specphot_bp, SPEC_PHOT_VERSION, _compute_gate, _err,
               _load_error_response, _result_cache, _cache_lock)
from . import registry, response, fluxcal, errors as errs
from . import diagnostics as _diag
from . import preprocess as pre
from . import continuum as _cont
from .constants import (C_MAX_BANDS, C_MAX_EXCLUDE, C_MAX_ANCHORS,
                        C_DT_TOL_TABLE, C_DT_TOL_D, C_DT_INTERP_D,
                        C_MAG_SANITY_LO, C_MAG_SANITY_HI, C_MAG_SANITY_WINDOW,
                        C_EXT_BANDAVG_EPS, C_CURVE_PX_PER_FWHM_MIN,
                        C_MIN_UPLOAD_POINTS, C_OVERLAP_MIN, C_CACHE_MAX,
                        C_ENDPOINT_TIMEOUT_S, C_RHO_MIN, C_SIGMA_STRIDE,
                        C_CLIP_MAX_FRAC, C_AA_PER_S, C_XLINK_MASK_MAX)
from .meta import load_spectrum_by_id
from .reader import (SpecLoadError, _normalize_rows, _new_stats, _assemble,
                     _to_float, WL_MIN, WL_MAX, _norm_lambda_frame)

MAG_UNITS = ('mag', 'magnitude')          # The same value as the host's extinction.MAG_UNITS


# The upload array → LoadedSpectrum (A-7: the request carries all inputs; the same criteria as Q-26)

def _parse_upload_coords(m_in):
    'Q-24: if ra_deg/dec_deg are provided, they must be parseable by the host\'s coords.parse_ra/parse_dec. Invalid format/domain ⇒ E-14 bad_coordinates (must not be swallowed by a bare except of the downstream extinction path into CA-23; missing coordinates still take F-77/CA-23\'s "emit as uncorrected" default matrix, and are not refused here).'
    ra_raw, dec_raw = m_in.get('ra_deg'), m_in.get('dec_deg')
    if ra_raw is None and dec_raw is None:
        return None, None
    try:
        ra = coords.parse_ra(ra_raw) if ra_raw is not None else None
        dec = coords.parse_dec(dec_raw) if dec_raw is not None else None
    except (ValueError, TypeError):
        raise SpecLoadError('E-14', f"Coordinates cannot be parsed (ra_deg={ra_raw!r}, dec_deg={dec_raw!r}; decimal degrees or sexagesimal text both work, dec ∈ [-90,90])", reason='bad_coordinates')
    if (ra_raw is not None and ra is None) or (dec_raw is not None and dec is None):
        raise SpecLoadError('E-14', f"Coordinates cannot be parsed (ra_deg={ra_raw!r}, dec_deg={dec_raw!r})", reason='bad_coordinates')
    if ra is None or dec is None:
        raise SpecLoadError('E-14', 'ra_deg and dec_deg must be provided as a pair',
                            reason='bad_coordinates')
    return ra, dec


def _load_upload_arrays(spec):
    lam, flux, ferr = spec.get('lam_aa'), spec.get('flux'), spec.get('flux_err')
    if spec.get('spec_hash') and not (isinstance(lam, list) and isinstance(flux, list)):
        # T-43/A-7②: spec_hash is allowed only for result-cache hits; fetching a spectrum with a bare hash ⇒
        # always E-01 (404; §5.3 has no reason closed set ⇒ message only). The normal paths lacking spec_hash
        # (plain-array uploads) are unaffected.
        raise SpecLoadError('E-01',
                            'Only spec_hash is carried without the spectrum array: the upload is not written to disk and the server has no spectrum to retrieve, so spec_hash cannot serve as the identity of the spectrum (A-7②/T-43)',
                            status=404)
    if not isinstance(lam, list) or not isinstance(flux, list) \
            or len(lam) != len(flux) or len(lam) < C_MIN_UPLOAD_POINTS:
        raise SpecLoadError('E-14', f"spectrum.lam_aa and spectrum.flux must be arrays of equal length with ≥ {C_MIN_UPLOAD_POINTS} points", reason='bad_row')
    has_err = isinstance(ferr, list) and len(ferr) == len(lam)
    # V-3a: JSON raw values (numeric strings/None) pass through reader._to_float's normalization value by value — otherwise
    # raw values entering _normalize_rows directly would TypeError at math.isfinite ⇒ 500.
    # Unparseable λ/flux rows are counted and dropped per the read side's same discipline (CA-10); an unparseable third value is treated as no error column
    # (the host's convention of reader.parse_text_spectrum).
    rows, stats, warnings = [], _new_stats(), []
    n_dropped = 0
    for i, x in enumerate(lam):
        lx, fx = _to_float(x), _to_float(flux[i])
        if lx is None or fx is None:
            n_dropped += 1
            continue
        if not (WL_MIN < lx < WL_MAX):        # V-20: λ's valid domain (the same criteria as the reader); out of range refused
            raise SpecLoadError('E-14',
                                f"Wavelength {lx} Å is outside the reasonable range ({WL_MIN}-{WL_MAX} Å)",
                                reason='wavelength_out_of_range')
        row = [lx, fx]
        if has_err:
            ex = _to_float(ferr[i])
            if ex is not None:
                row.append(ex)
        rows.append(row)
    if n_dropped:
        stats['n_dropped'] += n_dropped
        warnings.append({'code': 'CA-10', 'message': f"Dropped {n_dropped} non-numeric data rows"})
    if len(rows) < C_MIN_UPLOAD_POINTS:       # Q-26: after normalization/dropping the minimum point count must still be met
        raise SpecLoadError('E-14',
                            f"Too few parseable data points ({len(rows)} < {C_MIN_UPLOAD_POINTS})",
                            reason='too_few_points')
    lam, flux, ferr = _normalize_rows(rows, stats, warnings)
    m_in = spec.get('meta') or {}
    if not isinstance(m_in, dict):            # P1 input hardening: a non-dict meta ⇒ E-14, never 500
        raise SpecLoadError('E-14', 'spectrum.meta must be a JSON object', reason='bad_enum')
    mjd_raw, z_raw = m_in.get('mjd'), m_in.get('z')
    mjd = _to_float(mjd_raw) if mjd_raw is not None else None
    if mjd is None and mjd_raw is not None:
        raise SpecLoadError('E-14', f"spectrum.meta.mjd={mjd_raw!r} cannot be converted to a number",
                            reason='bad_enum')
    z = _to_float(z_raw) if z_raw is not None else None
    if z is None and z_raw is not None:
        raise SpecLoadError('E-14', f"spectrum.meta.z={z_raw!r} cannot be converted to a number",
                            reason='bad_enum')
    ra_deg, dec_deg = _parse_upload_coords(m_in)
    # F-79②: lambda_frame's three states (vacuum/air/unknown), the same implementation as reader.load_upload_text
    # (the _norm_lambda_frame same vocabulary); air ⇒ wavconvert converts to vacuum exactly once.
    frame = _norm_lambda_frame(m_in.get('lambda_frame'))
    prov_frame = 'user' if frame is not None else 'default'
    if frame is None:
        frame = 'vacuum'
    lambda_frame_converted, n_below_convert = None, 0
    if frame == 'air':
        # F-79②③: count first (the verdict quantity is the input side's air λ) then convert; points below CONVERT_MIN_A are not converted
        n_below_convert = sum(1 for x in lam if x < wavconvert.CONVERT_MIN_A)
        lam = [wavconvert.air_to_vacuum(x) if x >= wavconvert.CONVERT_MIN_A else x
               for x in lam]
        lambda_frame_converted = 'air_to_vac'
        if n_below_convert:
            warnings.append({'code': 'CA-34',
                             'message': f"{n_below_convert} points below {wavconvert.CONVERT_MIN_A:.0f} Å were not air→vacuum converted: this spectrum is a mixed frame"})
    elif frame == 'unknown':
        warnings.append({'code': 'CA-34',
                         'message': 'lambda_frame=unknown: no frame assumption is made; velocity outputs (vel_* / z_fit) will be disabled'})
    elif prov_frame == 'default':
        warnings.append({'code': 'CA-34',
                         'message': 'lambda_frame not declared: treated as vacuum (assumed value, TXT-21)'})
    tp = (0.5 if mjd == int(mjd) else 1e-5) if mjd is not None else None   # F-61
    meta = {'ra_deg': ra_deg, 'dec_deg': dec_deg,
            'z': z if z is not None else 0.0,
            'category': m_in.get('category') or 'other',
            'mjd': mjd, 'time_precision_d': tp,
            # F-79②: after air→vacuum the axis is already vacuum ⇒ echo vacuum (same as reader.load_upload_text)
            'lambda_frame': 'vacuum' if frame == 'air' else frame,
            'already_gext_corrected': False,
            'flux_type': None, 'u_fluxes': m_in.get('flux_unit'),
            'flux_unit_assumed': False}
    prov = {'ra_deg': 'user' if ra_deg is not None else 'default',
            'dec_deg': 'user' if dec_deg is not None else 'default',
            'z': 'user' if z is not None else 'default',
            'category': 'user' if m_in.get('category') else 'default',
            'mjd': 'user' if mjd is not None else 'default',
            'lambda_frame': prov_frame}
    ls = _assemble('upload', None, None, lam, flux, ferr, meta, prov,
                   stats, warnings, lambda_frame_converted, n_below_convert)
    if spec.get('spec_hash') and spec['spec_hash'] != ls['spec_hash']:
        ls['warnings'].append({'code': 'CA-10',
                               'message': 'The spec_hash carried by the request does not match the recomputed value; the recomputed value prevails'})
    return ls


# Band and curve loading (a DB short session; Q-31's custom passbands merged in)

def _load_band_defs(bands, custom_curves):
    defs = {}
    sess = get_session()
    try:
        for r in sess.query(FilterDef).filter(FilterDef.id.in_(bands)).all():
            tr = (r.extra_data or {}).get('transmission') or {}
            has = bool(tr.get('wl') and tr.get('tr'))
            sn = registry.source_note(r.id)
            defs[r.id] = {'lam': tr.get('wl'), 't': tr.get('tr'),
                          'vega2ab': r.vega2ab, 'wavelength': r.wavelength,
                          'curve_kind': registry.curve_kind(r.id) if has else None,
                          # §4.2's curve_source vocabulary pcigale|svo|upload|none:
                          # routed by the registry's per-band provenance notes (a cheap P2 item)
                          'curve_source': ('svo' if sn and sn.upper().startswith('svo')
                                           else 'pcigale') if has else 'none'}
        n_total = sess.query(FilterDef).count()
    finally:
        sess.close()
    # Q-31: custom_curves are **merged first, then checked for absence** — if "no curve means E-04" ran first, unregistered
    # bands' custom passbands would never be usable (Q-31's merge semantics idling). The original only constrains that "after merging the total
    # passband count still respects C_MAX_BANDS (Q-1)" and requires echoing curve_source='upload' + the node count,
    # never forbidding overwriting registered bands ⇒ overwriting is allowed, but discernible from the result echo (not a silent replacement).
    if custom_curves is not None and not isinstance(custom_curves, list):
        raise SpecLoadError('E-14', 'custom_curves must be an array', reason='bad_enum')
    for cc in (custom_curves or []):
        if not isinstance(cc, dict):
            raise SpecLoadError('E-14', 'Each custom_curves element must be an object (Q-31)',
                                reason='curve_invalid')
        b, lam, t = cc.get('band'), cc.get('lam_aa'), cc.get('t')
        kind = cc.get('curve_kind') or 'unknown'
        try:
            ok = (b and isinstance(lam, list) and isinstance(t, list)
                  and len(lam) == len(t) and len(lam) >= 2
                  and kind in ('transmission', 'throughput', 'unknown')
                  and all(math.isfinite(float(v)) and 100.0 <= float(v) <= 1e7
                          for v in lam)
                  and all(float(lam[i + 1]) > float(lam[i])
                          for i in range(len(lam) - 1))
                  and all(math.isfinite(float(v)) and float(v) >= 0.0 for v in t))
        except (TypeError, ValueError):    # P1 input hardening: non-numeric nodes ⇒ E-14, never 500
            ok = False
        if not ok:
            raise SpecLoadError('E-14', f"Custom passband {b!r} is non-compliant (Q-31: ≥2 nodes, λ strictly increasing, [100,1e7] Å, t finite and ≥0, the three-state curve_kind)",
                                reason='curve_invalid', details={'band': b})
        defs[b] = {'lam': lam, 't': t, 'vega2ab': None, 'wavelength': None,
                   'curve_kind': kind, 'curve_source': 'upload'}
    for b in bands:
        if b not in defs:   # Only bands still lacking curves after the merge raise E-04
            raise SpecLoadError('E-04', f"Band {b!r} has no response curve (not registered); using the mono monochromatic approximation requires explicit authorization", reason='curve_missing')
    cov = {'filters_total': n_total,
           'with_curve': sum(1 for d in defs.values() if d['lam']),
           'registered': len(registry.CURVE_REGISTRY),
           'unknown': sum(1 for d in defs.values()
                          if d['lam'] and d['curve_kind'] in (None, 'unknown')),
           'without_curve': n_total - len(registry.CURVE_REGISTRY)}
    return defs, cov


# Measured-point pairing (F-24/F-61; a short session; AB magnitudes out)

def _pair_catalog(tid, bands, spec_mjd, tp, dt_tol_eff):
    '({band: {mag(AB), mag_err, mjd_obs, kind, dt_obs_d, gext_corr}}, warnings); a spectrum without mjd ⇒ no_time.'
    warns = []
    if not tid:
        return {}, warns
    sess = get_session()
    try:
        v2a = {r.id: r.vega2ab for r in
               sess.query(FilterDef.id, FilterDef.vega2ab).filter(FilterDef.id.in_(bands))}
        rows = (sess.query(Lightcurve)
                .filter(Lightcurve.transient_id == tid,
                        Lightcurve.flux_density_unit.in_(MAG_UNITS),
                        Lightcurve.discard.is_(False),
                        Lightcurve.upperlimit.is_(False),
                        Lightcurve.band.in_(bands)).all())
    finally:
        sess.close()
    pts = {}
    n_vega_dropped = 0
    for lc in rows:
        if lc.gext_corr and lc.mag_gextcor is not None:
            mag, merr = lc.mag_gextcor, lc.mag_gextcor_err
        elif lc.flux_density is not None:
            mag, merr = lc.flux_density, lc.flux_density_err
        else:
            continue
        if lc.mag_system == 'Vega':
            if v2a.get(lc.band) is None:
                n_vega_dropped += 1               # F-9: NULL ⇒ that point is unusable, no longer silently dropped
                continue
            mag = mag + float(v2a[lc.band])       # Vega → AB
        if lc.mjd is not None:
            pts.setdefault(lc.band, []).append(
                (float(lc.mjd), float(mag),
                 float(merr) if merr and merr > 0 else None, bool(lc.gext_corr)))
    out = {}
    if n_vega_dropped:
        warns.append({'code': 'CA-01',
                      'message': f"{n_vega_dropped} Vega-magnitude points excluded from pairing: their bands have no registered vega2ab, so they cannot be converted to AB"})
    for b, arr in pts.items():
        arr.sort()
        if spec_mjd is None:                       # F-77: magnitude comparison only (taking the median-epoch point)
            mid = sorted(p[0] for p in arr)[len(arr) // 2]
            p = min(arr, key=lambda q: abs(q[0] - mid))
            out[b] = {'mag': p[1], 'mag_err': p[2], 'mjd_obs': p[0],
                      'kind': 'no_time', 'dt_obs_d': None, 'gext_corr': p[3]}
            continue
        p = min(arr, key=lambda q: abs(q[0] - spec_mjd))
        if abs(p[0] - spec_mjd) <= dt_tol_eff:
            out[b] = {'mag': p[1], 'mag_err': p[2], 'mjd_obs': p[0], 'kind': 'nearest',
                      'dt_obs_d': max(abs(p[0] - spec_mjd), tp), 'gext_corr': p[3]}
            continue
        lo = max((q for q in arr if q[0] < spec_mjd), default=None)
        hi = min((q for q in arr if q[0] > spec_mjd), default=None)
        if lo and hi and (hi[0] - lo[0]) <= C_DT_INTERP_D:   # Extrapolation forbidden (F-24)
            w = (spec_mjd - lo[0]) / (hi[0] - lo[0])
            out[b] = {'mag': lo[1] + w * (hi[1] - lo[1]),
                      'mag_err': (lo[2] + w * (hi[2] - lo[2])
                                  if lo[2] is not None and hi[2] is not None else None),
                      'mjd_obs': spec_mjd, 'kind': 'interpolated',
                      'dt_obs_d': tp, 'gext_corr': lo[3] or hi[3]}
    return out, warns


def _category_from_tags(tid):
    "Source-category derivation (the convention is fixed in the docstring): no category column in the catalog ⇒ query Transient.tags once: containing 'grb' → 'grb_afterglow', containing 'sn' → 'sn_platform', otherwise 'other' (grb_early has no usable phase criterion; registered as pending clarification). Without tid ⇒ 'other'."
    if not tid:
        return 'other'
    sess = get_session()
    try:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        tags = [str(x).lower() for x in (t.tags or [])] if t is not None else []
    finally:
        sess.close()
    if any('grb' in x for x in tags):
        return 'grb_afterglow'
    if any('sn' in x for x in tags):
        return 'sn_platform'
    return 'other'


# The shared pipeline (one code path for API-2 / API-3, moved out of the views in slice 2b; behavior byte-identical)

def _apply_mw(ls, mwq, ebv_override, top_warn):
    'Galactic extinction (F-59: observer frame, point by point, before integration; Q-11). Returns (flux_corr, mw).'
    meta = ls['meta']
    lam, flux = ls['lam_aa'], ls['flux_flambda_cgs']
    mw = {'applied': False, 'available': False, 'ebv': None, 'ebv_source': None,
          'alambda_ref': None,
          'already_corrected': bool(meta.get('already_gext_corrected')),
          'corrected_ebv': meta.get('mw_corrected_ebv'), 'rv_used': 3.1}
    flux_corr = list(flux)
    if mw['already_corrected']:
        top_warn.append({'code': 'CA-30',
                         'message': 'The spectrum file already carries host-side Galactic extinction correction; not applied again (Q-11)'})
    elif mwq.get('correct', True):     # T-8/§5.2.1: missing keys default to true (an explicit false does not correct)
        ebv, src = ebv_override, 'user' if ebv_override is not None else None
        if ebv is None:
            if meta.get('ra_deg') is None or meta.get('dec_deg') is None:
                top_warn.append({'code': 'CA-23', 'reason': 'ext_no_coords',
                                 'message': 'Missing coordinates and no E(B−V) override; Galactic extinction not applied'})
            else:
                try:
                    if extinction.status()['available']:
                        ebv, src = extinction.get_ebv(meta['ra_deg'],
                                                      meta['dec_deg']), 'computed'
                except Exception:  # noqa: BLE001 - an unavailable map emits as uncorrected (ST-11)
                    ebv = None
                if ebv is None:
                    top_warn.append({'code': 'CA-23', 'reason': 'ext_map_unavailable',
                                     'message': 'Dust map unavailable; Galactic extinction not applied'})
        if ebv is not None:
            flux_corr = [f * 10.0 ** (0.4 * ebv * (extinction.dust_coeff(x) or 0.0))
                         for f, x in zip(flux, lam)]
            kv = extinction.dust_coeff(5500.0)
            mw.update({'applied': True, 'available': True, 'ebv': ebv,
                       'ebv_source': src,
                       'alambda_ref': {'V': round(ebv * kv, 4)} if kv else None})
    return flux_corr, mw


def _errcol_stage(ls, flux_corr, errcol_choice, err_policy, top_warn):
    'F-110\'s error-column degradation verdict + U-53\'s either/or (one path for API-2/API-3). Returns dict(ev, errcol_accepted, ca47_note, use_col); ca47_note is appended by the caller after the cache query (preserving warning order). verdict=ok with choice=\'as_provided\' ⇒ SpecLoadError(E-14, reason=\'errcol_choice\') (Q-33: must not pretend to "insist" on a trusted column).'
    ev = pre.errcol_verdict(flux_corr, ls['flux_err'])
    if ev['ca21']:
        top_warn.append({'code': 'CA-21',
                         'message': f"Finite-σ row count in the error column {ev['n_err']} < 30; relative-scatter criteria cannot be evaluated (F-110① sample-size rule); no degeneracy detected ≠ verdict trustworthy"})
    errcol_accepted = False
    ca47_note = None
    if ev['verdict'] != 'ok':
        if errcol_choice == 'as_provided':
            # U-53's "keep this error column" ⇒ sigma_method='spec_err' (when the column is usable row by row;
            # partially unusable rows still go through _sigma_stage's mixed backfill) + CA-47① permanent
            errcol_accepted = True
            ca47_note = ('1', f"errcol_verdict={ev['verdict']}: this uncertainty column has been judged untrustworthy and the user chose to keep using it (CA-47①) — sigma_method='spec_err'; the values are still returned, with their untrustworthiness self-declared")
        else:
            # auto (the unconfirmed default) and proxy both take the fallback (F-110②): falling back to F-54's proxy,
            # with CA-47② (wording different from ①: the column did not take part in this result); the F-108⑦ reduction-order note:
            # with factor>1, second_diff_degraded will override this fallback (effective in P2)
            ca47_note = ('2', f"errcol_verdict={ev['verdict']}: the uncertainty column did not participate in this result and has fallen back to the F-54 proxy (CA-47②, errcol_choice={errcol_choice})")
    else:
        # verdict=ok: U-10's existing semantics unchanged; errcol_choice='proxy' and
        # err_policy='force_proxy' are synonymous (no CA-47② raised; its trigger domain is verdict≠ok)
        if errcol_choice == 'as_provided':
            raise SpecLoadError('E-14',
                                "errcol_choice='as_provided' is allowed only when errcol_verdict≠ok (Q-33; the verdict this time is ok)", reason='errcol_choice')
        use_col = (err_policy == 'auto' and errcol_choice != 'proxy'
                   and errs.usable_err_column(ls['flux_err']))
    if ev['verdict'] != 'ok':
        use_col = errcol_accepted        # ① insist ⇒ True; ② fall back ⇒ False
    return {'ev': ev, 'errcol_accepted': errcol_accepted,
            'ca47_note': ca47_note, 'use_col': use_col}


def _sigma_stage(ls, flux_corr, use_col, n_px, top_warn):
    'The per-pixel σ assembly of F-23/F-54/F-55/F-97 (one path for API-2/API-3). Returns dict(rho, sigma_dual (the de-biased dual j), sigma_px, sig_method, stride_used, sigma_incomplete).'
    rho, rho_warn = errs.rho_lag1(flux_corr)
    if rho_warn:
        top_warn.append(rho_warn)
    dual = errs.sigma_second_diff_dual(flux_corr)
    sigma_dual = {'j1': None, 'j2': None}   # The response echoes the de-biased dual j; unavailable ⇒ null
    sigma_proxy, sig_method, sigma_incomplete = None, 'spec_err', False
    stride_used = None
    if use_col:
        col = np.asarray(ls['flux_err'], dtype=float)
        ok_px = np.isfinite(col) & (col > 0)
        if not bool(ok_px.all()):
            # F-23: unparseable pixels of a mixed error column must not enter propagation as 0 ⇒ backfill the proxy and flag
            # sigma_method='mixed' (V-8/F-54's vocabulary); an unestimable proxy ⇒ never pass off 0
            # (TXT-23): sigma_incomplete is set and σ_stat emits as null (_row_result)
            sigma_proxy, stride_used, _m = _proxy_sigma(rho, dual, flux_corr,
                                                        sigma_dual)
            sigma_incomplete = sigma_proxy is None
            sig_method = 'mixed' if not sigma_incomplete else 'spec_err'
        if sigma_incomplete:
            top_warn.append({'code': 'CA-06',
                             'message': 'Error column partially unavailable and too few proxy points: bad pixels are not in the error budget (C_syn skews low when anchored); mag_err_stat emitted as null (F-23/TXT-23)'})
    else:
        sigma_proxy, stride_used, m = _proxy_sigma(rho, dual, flux_corr, sigma_dual)
        sig_method = m or 'mad_window'
    sigma_px = _sigma_px_array(ls['flux_err'], sigma_proxy, n_px, use_col)
    return {'rho': rho, 'sigma_dual': sigma_dual, 'sigma_px': sigma_px,
            'sig_method': sig_method, 'stride_used': stride_used,
            'sigma_incomplete': sigma_incomplete}


# model calibration (§3.3's model row: replace the observed spectrum with the S2 model curve; Q-9/Q-10/Q-34)

def _validate_use_model(um, mask_h, pp_h, masks, ec, z_eff):
    'The use_model validation of Q-9/Q-10/Q-34/F-91⑦, returning the normalized dict (the model curve\'s cfg). - All three keys present (mask_hash/frame/flux_transform_applied) ⇒ missing any is E-14 model_provenance_missing; a mask_hash differing from this run\'s mask ⇒ mask_mismatch. - P1 is always the observer frame (FZ-1\'s passband shifting belongs to later phases): any frame=\'obs\' value beyond flux_transform_applied=\'none\' ⇒ E-14 model_frame_unsupported (rest-frame model consumption comes with the FZ slice; no redshift arithmetic is guessed here). - comparable=false (S2-side CA-44) ⇒ E-14 fit_not_comparable (F-91⑦). - Q-34: a given preprocess_hash must equal this run\'s pp_h; the default ⇒ treated as the identity state (a non-identity preprocess this run ⇒ E-14 preprocess_mismatch; "default means ignore" is never allowed).'
    for k in ('mask_hash', 'frame', 'flux_transform_applied'):
        if um.get(k) is None:
            raise SpecLoadError('E-14', f"use_model is missing {k} (Q-9: the model curve is comparable to this data only under the same mask and the same frame)",
                                reason='model_provenance_missing')
    if um['mask_hash'] != mask_h:
        raise SpecLoadError('E-14', "use_model.mask_hash does not match this run's mask: the model curve and this data have different masks ⇒ the parameters and the spectrum are not comparable (Q-9)", reason='mask_mismatch')
    if um['frame'] != 'obs' or um['flux_transform_applied'] != 'none':
        raise SpecLoadError('E-14', "use_model accepts only frame='obs' with flux_transform_applied='none' (always the observer frame in P1, FZ-1; rest-frame consumption comes with the FZ slice, and converting twice is forbidden, Q-10)",
                            reason='model_frame_unsupported')
    if um.get('comparable', True) is not True:
        raise SpecLoadError('E-14', 'use_model.comparable=false: this S2 fit did not converge (CA-44) and must not be consumed by S1 with mode=model (F-91⑦)', reason='fit_not_comparable')
    if um.get('preprocess_hash') is not None:
        if um['preprocess_hash'] != pp_h:
            raise SpecLoadError('E-14', "use_model.preprocess_hash does not match this run's value (Q-34)", reason='preprocess_mismatch')
    elif masks['user'] or ec['ev']['verdict'] != 'ok' or ec['errcol_accepted']:
        raise SpecLoadError('E-14', "use_model lacks preprocess_hash and this run's preprocess is not the identity state: the provenance methodology of the model cannot be established (Q-34: carrying only mask_hash is treated as the identity state)",
                            reason='preprocess_mismatch')
    alias = um.get('model')
    if alias not in _cont.MODEL_SPECS:
        raise SpecLoadError('E-14', f"use_model.model={alias!r} is not in the S2 registry model set {sorted(_cont.MODEL_SPECS)} (the Chebyshev basis of poly depends on the fitting-window definition and cannot yet be consumed by S1)",
                            reason='model_unsupported')
    params = um.get('params')
    if not isinstance(params, dict) or not params:
        raise SpecLoadError('E-14', 'use_model.params must be a non-empty JSON object',
                            reason='model_params_invalid')
    for k, v in params.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not math.isfinite(float(v)):
            raise SpecLoadError('E-14', f"use_model.params[{k!r}] must be a finite number",
                                reason='model_params_invalid')
    nu0 = um.get('nu0')
    if nu0 is None:
        nu0 = _cont.NU0_DEFAULT
    try:
        nu0 = float(nu0)
    except (TypeError, ValueError):
        raise SpecLoadError('E-14', 'use_model.nu0 cannot be converted to a number',
                            reason='model_params_invalid')
    if not (math.isfinite(nu0) and nu0 > 0):
        raise SpecLoadError('E-14', 'use_model.nu0 must be a positive finite number',
                            reason='model_params_invalid')
    law = um.get('law') or 'smc'
    if law not in ('smc', 'lmc', 'mw', 'mw_f99', 'mw_ccm'):
        raise SpecLoadError('E-14', f"use_model.law={law!r} invalid (the five keys of Q-14)",
                            reason='bad_enum')
    rv = um.get('rv')
    if rv is None:
        rv = 3.1
    rv = float(rv)
    if not (math.isfinite(rv) and 1.5 <= rv <= 6.0):
        raise SpecLoadError('E-14', 'use_model.rv must be within [1.5, 6] (the host rv_schema)',
                            reason='model_params_invalid')
    z = z_eff
    if um.get('z') is not None:
        z = float(um['z'])
        if not (math.isfinite(z) and z >= 0):
            raise SpecLoadError('E-14', 'use_model.z must be a non-negative finite number',
                                reason='model_params_invalid')
    return {'model': alias, 'params': {k: float(v) for k, v in params.items()},
            'nu0': nu0, 'law': law, 'rv': rv, 'z': z}


def _model_curve(ls, defs, bands, um):
    "The S2 model curve (§3.3's model row): evaluate the model Fν on the spectrum's native λ grid, and merge into the grid the parts of each band's curve nodes falling **outside** the spectral coverage (the model may extrapolate analytically; out-of-coverage integration still goes through trapezoidal quadrature on the native grid), returning (lam_grid, flam_cgs, {band: extrapolated}). The extrapolation verdict = the passband coverage exceeds the measured coverage (extrapolated ⇒ row-level CA-12/TXT-6)."
    lam_obs = np.asarray(ls['lam_aa'], dtype=float)
    lo, hi = float(lam_obs[0]), float(lam_obs[-1])
    extra = []
    extrapolated = {}
    for b in bands:
        d = defs[b]
        cl = d.get('lam')
        out = False
        if cl:
            clo, chi = float(cl[0]), float(cl[-1])
            out = clo < lo - 1e-9 or chi > hi + 1e-9
            cl_a = np.asarray(cl, dtype=float)
            extra.extend(cl_a[(cl_a < lo) | (cl_a > hi)].tolist())
        extrapolated[b] = out
    grid = np.unique(np.concatenate([lam_obs, np.asarray(extra, dtype=float)])) \
        if extra else lam_obs
    nu = C_AA_PER_S / grid
    cfg = {'nu0': um['nu0'], 'z': um['z'], 'law': um['law'], 'rv': um['rv']}
    fnu = _cont.MODEL_SPECS[um['model']]['fnu'](dict(um['params']), nu, cfg)  # cgs Fν
    flam = fnu * C_AA_PER_S / grid ** 2        # Fλ = Fν·c/λ²（cgs）
    return grid, flam, extrapolated


# ─── API-2 ───────────────────────────────────────────────────────────────

@specphot_bp.route('/photometry', methods=['POST'])
def photometry():
    if not _compute_gate.acquire(blocking=False):
        return _err('server_busy', 'A computation is already running; please try again later',
                    429, reason='busy', retry_after_s=2)
    try:
        body = request.get_json(force=True, silent=True)
        if not isinstance(body, dict):
            return _err('bad_request_state', 'The request body should be a JSON object', 400, reason='bad_enum')
        sid, spec = body.get('spectrum_id'), body.get('spectrum')       # Q-23
        if (sid is None) == (spec is None):
            return _err('bad_request_state', 'Exactly one of spectrum_id and spectrum must be provided',
                        400, reason='source_ambiguous')
        if spec is not None and not isinstance(spec, dict):             # P1 input hardening
            return _err('bad_request_state', 'spectrum must be a JSON object',
                        400, reason='bad_enum')
        if sid is not None:
            # P1 input hardening: spectrum_id must be an int or a pure-numeric string (bool excluded);
            # 'abc'/1.5/float strings are always E-14, never letting int()'s ValueError become a 500
            if isinstance(sid, bool) or not (
                    isinstance(sid, int)
                    or (isinstance(sid, str) and sid.strip().isdigit())):
                return _err('bad_request_state',
                            f"Invalid spectrum_id type ({sid!r}): it must be an integer",
                            400, reason='bad_enum')
            sid = int(sid)
        diag = body.get('diagnostics')
        if diag is not None and not isinstance(diag, dict):             # P1 input hardening
            return _err('bad_request_state', 'diagnostics must be a JSON object',
                        400, reason='bad_enum')
        diag = diag or {}
        if any(not isinstance(v, bool) for v in diag.values()):         # Q-27: booleans only
            return _err('bad_request_state', 'The values of diagnostics can only be booleans (Q-27)',
                        400, reason='bad_enum')
        # P2c (§9's P2c row / Q-27): beta_matrix/resp_perturb/anchor_reinsert's three keys unlock the real implementation
        # (output always into the diagnostics{} sub-object + warnings[], T-48).
        # P3c (§9's P3c row): z_from_lines/frame_probe also switch to the real implementation — but the criteria hang on M-6
        # (the registry review tables, unsatisfied in the catalog) ⇒ behind the gate: an unknown frame ⇒ E-14 (T-51),
        # unverified ⇒ a gate block of null + a written reason (keys always present), assembled at diag_out's assembly site.
        # sky_subtract's (F-86) consumption point is S3 step 1's U-31 (sky_handling='subtract',
        # submitted with API-4); this S1/S2 photometry path does not consume it ⇒ still 501 (pointing the way, never impersonating an implementation).
        if diag.get('sky_subtract') is True:                              # Q-27
            return _err('feature_disabled',
                        "sky_subtract (F-86) ships with P3c, but its consumption point is U-31 in S3 step 1 (sky_handling='subtract', API-4); this S1/S2 photometry path does not accept that switch",
                        501, reason='sky_subtract_use_u31', phase='P3c')
        # P2 2b: model calibration unlocked (§3.3's model row). The model path without use_model
        # stays 501 (phase='P2'); with use_model present ⇒ the real implementation after Q-9/Q-34 validation.
        um = body.get('use_model')
        if um is None and body.get('mode') == 'model':
            return _err('feature_disabled',
                        'model calibration requires use_model (the S2 fit results plus the mask/frame declarations, Q-9); the path without an S2 fit is not open',
                        501, reason='phase_pending', phase='P2')
        if um is not None and not isinstance(um, dict):                 # P1 input hardening
            return _err('bad_request_state', 'use_model must be a JSON object (Q-9)',
                        400, reason='bad_enum')
        pp = body.get('preprocess') or {}
        if not isinstance(pp, dict):                                    # P1 input hardening
            return _err('bad_request_state', 'preprocess must be a JSON object',
                        400, reason='bad_enum')
        # Q-33's form validation: the factor closed set/ranges/smooth/errcol_choice. Since P2 slice 2c,
        # factor>1 (the F-108 coaddition arithmetic) and smooth (F-109's plotting smooth, pure frontend drawing) are released.
        try:
            factor, pp_ranges, smooth_px, errcol_choice = pre.validate_request(pp)
        except SpecLoadError as e:
            return _load_error_response(e)
        weighting, band_mode = body.get('weighting', 'photon'), body.get('band_mode', 'integrated')
        mag_system, mode = body.get('mag_system', 'AB'), body.get('mode', 'auto')
        err_policy = body.get('err_policy', 'auto')
        if (weighting not in ('photon', 'energy') or band_mode not in ('integrated', 'mono')
                or mag_system not in ('AB', 'ST', 'Vega')
                or mode not in ('auto', 'direct', 'anchored', 'model')
                or err_policy not in ('auto', 'force_proxy')):
            return _err('bad_request_state', 'Invalid enum value (weighting/band_mode/mag_system/mode/err_policy)', 400, reason='bad_enum')
        if mag_system == 'ST':                                          # F-48
            return _err('vega_or_st_unavailable', 'The ST magnitude system requires Vega reference spectra that the library does not have (disabled in P1)',
                        400, reason='st_unavailable')
        bands_raw = body.get('bands') or []
        if not isinstance(bands_raw, list) \
                or not all(isinstance(b, str) for b in bands_raw):      # P1 input hardening
            return _err('bad_request_state', 'bands must be an array of strings',
                        400, reason='bad_enum')
        bands = list(dict.fromkeys(bands_raw))
        if not 1 <= len(bands) <= C_MAX_BANDS:                          # Q-1
            return _err('input_over_limit', f"The number of bands must be within 1..{C_MAX_BANDS}",
                        400, reason='too_many_bands')
        if band_mode == 'mono' and body.get('allow_mono') is not True:  # Q-5
            return _err('band_unusable', "band_mode='mono' requires explicit allow_mono=true",
                        400, reason='curve_missing')
        mask_raw = body.get('mask') or []
        if not isinstance(mask_raw, list):                              # P1 input hardening
            return _err('bad_request_state', 'mask must be an array', 400, reason='bad_enum')
        if len(mask_raw) > C_MAX_EXCLUDE:                               # Q-2
            return _err('input_over_limit', f"The number of mask segments exceeds the upper limit {C_MAX_EXCLUDE}",
                        400, reason='too_many_masks')
        mwq = body.get('mw') or {}
        if not isinstance(mwq, dict):                                   # P1 input hardening
            return _err('bad_request_state', 'mw must be a JSON object', 400, reason='bad_enum')
        try:
            ebv_override = None if mwq.get('ebv') is None else float(mwq['ebv'])
            rz = body.get('redshift', None)
            z_user = None if rz in (None, 'none') else float(rz)
            dt_tol_user = None if body.get('dt_tol_d') is None else float(body['dt_tol_d'])
        except (TypeError, ValueError):
            return _err('bad_request_state', "Invalid type for redshift/mw.ebv/dt_tol_d (redshift ∈ null/'none'/number)", 400, reason='bad_enum')
        if ebv_override is not None and not (math.isfinite(ebv_override) and ebv_override >= 0):
            return _err('bad_request_state', 'mw.ebv must be a finite non-negative number', 400, reason='not_finite')
        if dt_tol_user is not None and (not math.isfinite(dt_tol_user)
                                        or dt_tol_user < 0):            # P1: a negative tolerance refused
            return _err('bad_request_state', 'dt_tol_d must be a non-negative finite number',
                        400, reason='bad_enum')
        # ST-5: the light tier's hard timeout (§7.6's C_ENDPOINT_TIMEOUT_S=2 s). The elapsed check happens at
        # computation-phase boundaries; on timeout E-11 (504); it does not interrupt running numpy computations, only releases the gate for the response as soon as possible.
        deadline = time.monotonic() + C_ENDPOINT_TIMEOUT_S

        def _deadline_check():
            if time.monotonic() > deadline:
                raise SpecLoadError('E-11',
                                    'Computation timed out (ST-5 hard timeout); it is recommended to reduce the number of bands or shrink the spectrum size',
                                    status=504)

        try:
            ls = load_spectrum_by_id(sid) if sid is not None else _load_upload_arrays(spec)
            defs, coverage = _load_band_defs(bands, body.get('custom_curves'))
        except SpecLoadError as e:
            return _load_error_response(e)
        if sid is not None:
            # Source-category derivation (the convention fixed in the docstring): in-catalog spectra query Transient.tags once,
            # 'grb'→grb_afterglow / 'sn'→sn_platform / otherwise other ⇒
            # C_DT_TOL_TABLE's three-tier tolerances genuinely take effect (the reader/meta return contract untouched).
            ls['meta']['category'] = _category_from_tags(ls['tid'])
        lam, flux = ls['lam_aa'], ls['flux_flambda_cgs']
        meta, top_warn = ls['meta'], list(ls['warnings'])
        if mag_system == 'Vega':                                        # Q-6 / F-9's three states
            miss = [b for b in bands if defs[b]['vega2ab'] is None]
            if miss:
                return _err('vega_or_st_unavailable',
                            f"vega2ab is not registered for band {miss}; Vega magnitudes cannot be converted",
                            400, reason='vega_unavailable')
            zero_bands = [b for b in bands if float(defs[b]['vega2ab']) == 0.0]
            if zero_bands:                     # F-9: 0.0 cannot be distinguished from a default ⇒ still computed but with CA-01
                top_warn.append({'code': 'CA-01', 'reason': 'vega2ab_is_zero',
                                 'message': f"The vega2ab registered value for band {zero_bands} is 0.0 (possibly a default); the Vega conversion was still performed"})
        _deadline_check()
        # P1b (F-107①): user segments (U-13's box-selected body['mask'] + U-50's hand-entered
        # preprocess.ranges, the same "user numeric segment" class) and the automatic tables (C_MASK_ABS_TABLE /
        # C_MASK_EMIS_TABLE removed by default per F-72①②) are merged into **one boolean flag array** before mask_hash is computed;
        # the absorber class belongs to P3d (F-103①' fifth kind): since the P3d review's P1-2,
        # the only half-branch of U-48's absorber_ident consumed at this endpoint = the mask gate — when M-6's line table gives
        # Lyα and z_eff>0, the blue-side IGM segments merge in **before** measurement/coaddition (the F-106① order,
        # mask_hash's 4th slot, the same diagnostics.absorber_mask_segs verdict as API-4);
        # missing prerequisites (M-6's empty-catalog status quo) ⇒ empty segments ⇒ a zero-cost identity (every slot byte-identical to the P3c baseline).
        # The identification/wing-fitting family results still only exist in API-4 (this endpoint produces no absorber_systems);
        # wing_logn/metal_sat_check are still ignored+echoed per F-105③ (see _ignored_u48).
        # Segment-level V-13 filtering/ignore counts and the post-union C_MAX_EXCLUDE gate all live in pre.merge_masks.
        # The z_eff verdict of redshift's three states (Q-12) happens before merge_masks: the absorber fifth-kind mask
        # (F-103①, wired in the P3d review's P1-2) needs it to place the Lyα blue-side segments — a single source of truth for the expression,
        # which the comparison block below reuses directly.
        z_eff = meta['z'] if rz is None else z_user
        absorber_segs = _diag.absorber_mask_segs(
            lam, z_eff, registry.M6_LINE_TABLE) \
            if diag.get('absorber_ident') is True else []
        # An order note (F-106①): merge_masks is called before Galactic extinction correction — the boolean flag mask and
        # the per-point multiplication by extinction commute exactly (the mask only decides "who participates", changing no values), with no numerical consequence;
        # the numeric path's order discipline (extinction → mask → coaddition → the error-column verdict) takes effect at F-110's verdict points.
        try:
            masks = pre.merge_masks(lam, list(mask_raw) + pp_ranges,
                                    absorber_ranges=absorber_segs)
        except SpecLoadError as e:
            return _load_error_response(e)
        if masks['n_ignored']:
            top_warn.append({'code': 'CA-10',
                             'message': f"{masks['n_ignored']} mask segments invalid or with no overlap with the spectral coverage; ignored (V-13)"})
        mask = masks['merged']          # The effective segments consumed by S1's integration (unioned, sorted)
        # Redshift's three states (Q-12; S1's P1 always integrates in the observer frame, FZ-1's passband shifting is a P1 remainder)
        z_warn = z_eff if z_eff is not None else meta['z']
        if z_warn and z_warn > 0.05:
            top_warn.append({'code': 'CA-07', 'reason': 'band_shift_only',
                             'message': f"z={z_warn} has no rest-frame correction applied (FZ-1 passband shifting not enabled); results are for reference only (FZ-3)"})
        z_src = ('none' if rz == 'none' else
                 ('user' if rz is not None else ls['meta_provenance'].get('z', 'default')))
        # Galactic extinction (F-59: observer frame, point by point, before integration; Q-11) — one path for API-2/API-3
        # (the helper keeps the original order: CA-30's verdict changed → CA-23 for missing coordinates/unavailable map).
        flux_corr, mw = _apply_mw(ls, mwq, ebv_override, top_warn)
        # P1b (F-110/V-22): the error-column degradation verdict (statistics taken on the finite-σ rows after V-3a's
        # normalization; positioned after the extinction correction in F-106①' order) + U-53's errcol_choice either/or.
        # CA-21 (F-110①' sample-size rule): a column present with n_err<30 ⇒ the relative-scatter step is undecidable, and the final ok
        # only means "no degeneracy detected"; CA-21 must also be raised (the same number and convention as F-55's sample-size rule).
        ec = _errcol_stage(ls, flux_corr, errcol_choice, err_policy, top_warn)
        ev, errcol_accepted, ca47_note = ec['ev'], ec['errcol_accepted'], ec['ca47_note']
        use_col = ec['use_col']
        # The hash and cache keys (F-107③: ST-3's keys contain both mask_hash and preprocess_hash).
        # With the verdict/choice settled ⇒ preprocess_hash is computable here; the verdict needs flux_corr (post-extinction)
        # ⇒ the cache query moves after the extinction block relative to P1, and what cache hits save is pure-function computation.
        mask_h = pre.mask_hash(masks, lam, ls['spec_hash'])
        pp_h = pre.preprocess_hash(mask_h, factor, ev['verdict'], errcol_accepted,
                                   ls['spec_hash'])
        um_rich = None
        if um is not None:
            # Q-9/Q-10/Q-34/F-91⑦: model calibration's model-provenance declaration must be validated before the cache query
            # (validation failure must never hit the cache), with the normalized result (nu0/law/rv/z) feeding _model_curve.
            um_rich = _validate_use_model(um, mask_h, pp_h, masks, ec, z_eff)
        ckey = pre.f80_hash([sid, ls['spec_hash'], sorted(bands), weighting,
                             band_mode,                     # ST-3
                             mag_system, mode, err_policy, dt_tol_user, z_user,
                             rz == 'none', mwq.get('correct', True), ebv_override,
                             mask_h, pp_h,
                             body.get('anchor_rows'), body.get('custom_curves'),
                             body.get('anchor_bands'), um, diag,
                             SPEC_PHOT_VERSION,
                             # The upload's meta is request-carried input (A-7): mjd/z/category affect
                             # dt_tol_eff and frame.x, and ra/dec/lambda_frame are echoed key by key
                             # ⇒ they must enter the cache key (F-80's dict serialization per (key,value) guarantees
                             # value sensitivity). An in-catalog spectrum's meta is uniquely determined by sid and does not change the keyspace.
                             meta], n=16)
        with _cache_lock:
            if ckey in _result_cache:
                _result_cache.move_to_end(ckey)
                return jsonify(_result_cache[ckey])
        if ca47_note:
            top_warn.append({'code': 'CA-47', 'reason': f'errcol_{ca47_note[0]}',
                             'message': ca47_note[1]})
        # The σ path (F-23/F-54/F-55/F-97; err_policy=force_proxy forces the proxy).
        # The order discipline (F-97①②): ρ is estimated first (both the de-biasing factor and the j adjudication need it); the second-difference/
        # sliding-MAD proxy is de-biased by k_proxy(ρ, j_used) first (fixing the estimator itself), then enters F-55's
        # integration inflation (fixing the propagation); the two factors never substitute for each other. The error column (use_col) is measured errors,
        # not a proxy ⇒ no de-biasing (F-97①' domain of applicability is proxy values). — One path for API-2/API-3.
        sg = _sigma_stage(ls, flux_corr, use_col, len(lam), top_warn)
        rho = sg['rho']
        sigma_dual = sg['sigma_dual']
        sig_method = sg['sig_method']
        sigma_incomplete = sg['sigma_incomplete']
        stride_used = sg['stride_used']
        sigma_px = sg['sigma_px']
        # P1b (F-111②③/T-79③): outliers are only searched as candidates, only echoing n_outlier_flagged;
        # the server never removes them automatically — before U-52's confirmation, n_masked_pixels and mask_hash
        # are unchanged by this block (candidate segments echo in the CA-10/outlier_flagged warnings, written into the user-mask class after U-52's
        # segment-by-segment confirmation). Over C_CLIP_MAX_FRAC ⇒ CA-47④ and no removal button is offered
        # (a spectrum needing a fifth of its pixels removed has a baseline problem, not an outlier problem).
        n_outlier, outlier_segs, outlier_over = pre.outlier_candidates(lam, flux_corr)
        if outlier_over:
            top_warn.append({'code': 'CA-47', 'reason': 'outlier_frac_over',
                             'message': f"σ clipping produced {n_outlier} outlier candidates, exceeding C_CLIP_MAX_FRAC={C_CLIP_MAX_FRAC}: no removal button is offered (CA-47④) — the problem is in the baseline, not in the outliers (F-111③)"})
        elif n_outlier:
            top_warn.append({'code': 'CA-10', 'reason': 'outlier_flagged',
                             'message': f"σ clipping found {n_outlier} outlier candidates (marked only, not removed, F-111②): they enter the user mask only after segment-by-segment confirmation (U-52)",
                             'segments': outlier_segs})
        # P2 slice 2c (F-108②③⑤⑥⑦ + F-109): the coaddition main path (factor>1).
        # The order (F-106①): extinction ⇒ mask ⇒ coaddition ⇒ only then S1; masked pixels take no part in block weights and
        # means. The σ path is estimated on the raw pixels (both F-55's rho_lag1 and F-54's proxy), with within-block
        # correlated noise synthesized into σ_bin per F-108③'s general form; after coaddition sigma_method='second_diff_degraded'
        # + CA-06 (F-108⑥), and when verdict≠ok the F-108⑦ reduction order overrides the fallback values (CA-47①②
        # co-occurring with CA-06; sigma_method has exactly one true value). r_source='none' (the whole-catalog status quo, F-69)
        # ⇒ the under-resolution gate cannot be evaluated ⇒ CA-47③ must be raised. — One entry for API-2/API-3, pre.rebin_stage.
        rebin_info = None
        if factor > 1:
            rebin_info = pre.rebin_stage(lam, flux_corr, sigma_px,
                                         masks['mask_bool'], factor, rho)
            top_warn.append({'code': 'CA-06',
                             'message': f"The spectrum is coadded (factor={factor}): the white-noise premise is broken; sigma_method=second_diff_degraded (F-108⑥/F-97⑦)"})
            top_warn.append({'code': 'CA-47', 'reason': 'rebin_r_source_none',
                             'message': 'No instrument R ⇒ the under-resolution gate cannot be evaluated and under-resolution sampling cannot be ruled out (F-108④/CA-47③); coadding remains usable'})
            top_warn.extend(pre.ca49_warnings(factor, rebin_info['echo']['rebin_gain'],
                                              rebin_info['echo']['px_per_fwhm_after'],
                                              rebin_info['rho_echoed']))
            # The reduction order (F-108⑦): the degraded state overrides the fallback values — the final sigma_method has exactly one true value
            sig_method = 'second_diff_degraded'
            # Post-resample propagation: the within-block correlation is already in σ_bin (F-108③'s general form), so the band level adds no further
            # F-55 inflation (avoiding double counting; discretion registered: cross-block residual correlation is carried by CA-06's downgrade declaration)
            rho_prop = None
            sigma_prop = rebin_info['sigma']
        else:
            rho_prop = rho
            sigma_prop = sigma_px
        # F-106④: PreprocessedSpectrum — the sole data entry of S1/S2/S3 (holding the post-resample grid when factor>1;
        # display_smoothed is F-109's structural bit, written only, never read, T-77①).
        ps = pre.build_spectrum(ls, flux_corr, masks, factor=factor,
                                rebin=rebin_info, smooth_px=smooth_px)
        # F-61' effective tolerance and pairing
        tp = meta.get('time_precision_d') or 0.0
        table = dt_tol_user if dt_tol_user is not None else C_DT_TOL_TABLE.get(
            meta.get('category'), C_DT_TOL_D)
        dt_tol_eff = max(table, 2.0 * tp)
        paired, pair_warns = _pair_catalog(ls['tid'], bands, meta.get('mjd'), tp, dt_tol_eff)
        top_warn.extend(pair_warns)
        _deadline_check()
        # The AnchorSet merge (F-78/Q-25)
        a_rows = [{'band': b, 'mag': p['mag'], 'mag_system': 'AB', 'mjd': p['mjd_obs'],
                   'mag_err': p['mag_err'], 'anchor_origin': 'catalog', 'note': '',
                   'gext_corr': p['gext_corr'], 'kind': p['kind'],
                   'dt_obs_d': p['dt_obs_d']} for b, p in paired.items()]
        manual = body.get('anchor_rows') or []
        if not isinstance(manual, list) or not all(isinstance(r, dict) for r in manual):
            return _err('bad_request_state', 'anchor_rows must be an array of objects',
                        400, reason='anchor_set_invalid')
        if len(manual) > C_MAX_ANCHORS:
            return _err('bad_request_state', f"The number of manually added anchor rows exceeds the upper limit {C_MAX_ANCHORS}",
                        400, reason='too_many_rows')
        try:
            for r in manual:
                if r.get('band') not in defs:
                    raise SpecLoadError('E-14', f"Anchor band {r.get('band')!r} is not registered",
                                        reason='band_unknown')
                try:
                    mag_r = float(r.get('mag'))
                    merr_r = None if r.get('mag_err') is None else float(r['mag_err'])
                except (TypeError, ValueError):   # P1 input hardening: non-numeric ⇒ E-14, never 500
                    raise SpecLoadError('E-14', 'The anchor mag/mag_err must be numbers',
                                        reason='not_finite')
                if not math.isfinite(mag_r) or (merr_r is not None
                                                and not math.isfinite(merr_r)):
                    raise SpecLoadError('E-14', 'The anchor mag/mag_err must be finite', reason='not_finite')
                mjd_r = r.get('mjd')
                if mjd_r is not None:
                    try:
                        mjd_r = float(mjd_r)      # Normalized before going down, so F-61's comparison no longer does a bare float()
                    except (TypeError, ValueError):
                        raise SpecLoadError('E-14', 'The anchor mjd must be a number', reason='bad_enum')
                ms = r.get('mag_system', 'AB')
                if ms not in ('AB', 'Vega', 'ST'):     # Q-25: the whitelist first (U-29's usable set)
                    raise SpecLoadError('E-14',
                                        f"Anchor mag_system={ms!r} invalid (AB/Vega/ST)",
                                        reason='bad_enum')
                if ms == 'ST' or (ms == 'Vega' and defs[r['band']]['vega2ab'] is None):
                    raise SpecLoadError('E-14', f"Anchor mag_system={ms} is currently unavailable",
                                        reason='mag_system_unavailable')
                a_rows.append({'band': r['band'], 'mag': mag_r, 'mag_system': ms,
                               'mjd': mjd_r, 'mag_err': merr_r,
                               'anchor_origin': 'manual', 'note': r.get('note') or '',
                               'gext_corr': False})
            aset = fluxcal.AnchorSet(a_rows)
        except SpecLoadError as e:
            if e.details.get('band_conflict'):
                e.reason = 'band_conflict'
            return _load_error_response(e)
        ab_req = body.get('anchor_bands')
        if ab_req is not None and (not isinstance(ab_req, list)
                                   or not all(isinstance(x, str) for x in ab_req)):
            return _err('bad_request_state', 'anchor_bands must be an array of strings',
                        400, reason='bad_enum')          # P1 input hardening
        ab_req = set(ab_req) if ab_req else {r['band'] for r in aset.rows}
        for r in aset.rows:
            # The used verdict: U-41's manual-row editor has no mag_err field (spec §2 U-41),
            # and the error table explicitly supports "m_obs from a manually added anchor without mag_err" (§4.2's delta_m row)
            # ⇒ manual rows set no σ_obs threshold (in the GLS such a row is constrained only through C_syn, F-51);
            # catalog-table rows still require mag_err > 0 (a measured point without error cannot be weighted in the GLS).
            r['used'] = (r['band'] in ab_req and r['band'] in bands
                         and (r['anchor_origin'] == 'manual'
                              or (r['mag_err'] is not None and float(r['mag_err']) > 0)))
        # The mode adjudication (F-13/F-14's dual gates)
        cls = fluxcal.classify_flux_calibration(meta.get('flux_type'), meta.get('u_fluxes'),
                                                'catalog' if sid is not None else 'upload')
        top_warn.extend(cls['warnings'])
        suspect = fluxcal.first_gate_suspect(ls['flux_median_cgs'])
        # §3.3's model row: mode='model' (explicit, use_model already through Q-9 validation) ⇒ integrate the
        # S2 model curve directly; other modes first integrate the observed spectrum (the auto gate and direct verdict need it),
        # and when auto falls to model, recompute with the model curve after resolve_mode.
        model_mode_req = (mode == 'model' and um_rich is not None)
        lam_model = flam_model = None
        model_extrap = {}
        # With factor>1: the observed-spectrum integration goes through the post-resample grid (F-106④' sole entry); the uncorrected flux uses the same
        # block weights (both delta_a comparison sides on the same grid, F-60). The model-calibration curve's analytic
        # form may extrapolate and is unaffected by coaddition, still evaluated on the native grid.
        lam_obs_eff = rebin_info['lam'] if factor > 1 else None
        flux_obs_eff = (pre.combine_blocks(flux, rebin_info['blocks'])
                        if factor > 1 else flux)
        try:
            if model_mode_req:
                lam_model, flam_model, model_extrap = _model_curve(ls, defs, bands,
                                                                   um_rich)
                res, dropped = _compute_bands(ls, defs, bands, flam_model, flux, mw,
                                              weighting, band_mode, mask,
                                              lam=lam_model, apply_mw=False)
                lam_int, flux_int = lam_model, flam_model
            else:
                res, dropped = _compute_bands(ls, defs, bands, list(ps.fit_array),
                                              flux_obs_eff, mw, weighting,
                                              band_mode, mask, lam=lam_obs_eff)
                # The diagnostics-enhancement (F-83/F-84) re-integration must use the same spectrum/grid as the main integration (only the same
                # convention is comparable): the post-resample grid when factor>1, otherwise the native grid.
                lam_int = lam_obs_eff if lam_obs_eff is not None else lam
                flux_int = list(ps.fit_array)
        except SpecLoadError as e:
            return _load_error_response(e)
        # P2c (F-83/U-44): resp_perturb — σ_resp switches to the perturbation-scatter convention. It changes only
        # the mag_err_resp / resp_method columns and the diagnostics{} sub-keys + warnings[]
        # (T-49 states it plainly; primary quantities like mag/f_mjy never enter this path). mono has no passband shape to perturb ⇒
        # not applicable (resp_method stays lower_bound).
        diag_out = {}
        # F-105③/T-72④ (U-48's wing_logn/metal_sat_check keys belong to API-4 only):
        # received by API-2 they are handled per F-90②' same-family discipline ⇒ ignored but echoed into diagnostics_ignored[],
        # never silently adopted, never 500; the keys do not appear when nothing was received (existing responses byte-identical, outside
        # T-72①' comparison domain). absorber_ident is not on this list: the P3d review's P1-2 ruled it consumed by API-2
        # (only as the fifth-kind mask/CA-46① band gate, see merge_masks and the S1 assembly below;
        # F-105③' revision of this half-branch is registered in docs/TECHNICAL.md's P3d review-fix section).
        _ignored_u48 = [k for k in ('wing_logn', 'metal_sat_check')
                        if diag.get(k) is True]
        resp_method = 'lower_bound'
        if diag.get('resp_perturb') and band_mode == 'integrated':
            spreads, rp_info = _diag.resp_perturb(
                lam_int, flux_int, defs, [b for b in bands if b in res],
                weighting=weighting, mask_ranges=mask,
                sigma_lnl={b: (res[b]['int'].get('sigma2_lnl') or 0.0)
                           for b in bands if b in res},
                seed_base=int(ls['spec_hash'][:8], 16), deadline=deadline)
            for b, spread in spreads.items():
                if spread is not None and b in res \
                        and res[b]['mag_err_resp'] is not None:
                    # T-49: the perturbation must never shrink the error (CA-39) ⇒ max(the perturbation scatter, the lower bound)
                    res[b]['mag_err_resp'] = max(res[b]['mag_err_resp'], spread)
            resp_method = 'perturbation'
            diag_out['resp_perturb'] = rp_info
            top_warn.append({'code': 'CA-39', 'reason': 'resp_perturb',
                             'message': 'σ_resp 换了口径（通带形状扰动散布，'
                                        f"perturb_n={rp_info['perturb_n']}"
                                        + (', downscaled after the budget cap was hit (Q-27)'
                                           if rp_info['downscaled'] else '')
                                        + '）；幅度 C_SHAPE_PERT_EPS 是工程假定'
                                        '（库内无一条曲线自带形状误差，F-83/§5.4）'})
        elif diag.get('resp_perturb') and band_mode == 'mono':
            top_warn.append({'code': 'CA-15', 'reason': 'resp_perturb_mono',
                             'message': 'resp_perturb does not apply under band_mode=mono: the monochromatic approximation has no passband shape to perturb (F-83); resp_method remains lower_bound (the reason extension is logged in the §7 log)'})
        _deadline_check()                       # ST-5: the phase boundary (integration complete)
        if mode in ('auto', 'direct') and not suspect:                   # F-14's second gate
            cands = [{'band': b, 'n_pairable': 1,
                      'lambda_pivot_aa': res[b]['int']['lambda_pivot_aa'] or 0.0}
                     for b in paired if b in res]
            cb = fluxcal.pick_mag_sanity_band(cands)
            if cb is not None:
                suspect = abs(res[cb['band']]['m_syn_ab']
                              - paired[cb['band']]['mag']) > C_MAG_SANITY_WINDOW
        try:
            mode_eff = fluxcal.resolve_mode(
                mode, cls['uncal_kind'], flux_scale_suspect=suspect,
                anchors_available=len(aset.used_rows()),
                model_available=um_rich is not None)['mode_effective']
        except SpecLoadError as e:
            return _load_error_response(e)
        model_mode = mode_eff == 'model'
        if model_mode and not model_mode_req:
            # auto falling to model (§3.3's auto row: direct → anchored → model):
            # recompute the integration with the S2 model curve (the observed-spectrum integration already served the gate verdicts above)
            lam_model, flam_model, model_extrap = _model_curve(ls, defs, bands, um_rich)
            try:
                res, dropped = _compute_bands(ls, defs, bands, flam_model, flux, mw,
                                              weighting, band_mode, mask,
                                              lam=lam_model, apply_mw=False)
                lam_int, flux_int = lam_model, flam_model
            except SpecLoadError as e:
                return _load_error_response(e)
        for b, reason, msg in dropped:
            # V-7/V-13: a row-level E-04 ⇒ that row yields no result; the warning hangs in the CA-05 family (the coverage·grid tier,
            # IA-8), with the message noting the E-04 reason — the reason closed set's extension is registered in the §7 log.
            top_warn.append({'code': 'CA-05', 'reason': f'row_rejected_{reason}',
                             'message': f"Band {b} produced no result: {msg} (E-04 {reason})"})
            for r in aset.rows:            # Anchors of dropped bands exit the GLS and the comparison
                if r['used'] and r['band'] == b:
                    r['used'] = False
                    top_warn.append({'code': 'CA-05', 'reason': 'anchor_band_rejected',
                                     'message': f"Anchor band {b} produced no result; this anchor row did not participate in this anchoring"})
        # P3d review P1-2: F-103①/CA-46①' band-fraction verdict (the sole production assembly site on the S1 side,
        # where diagnostics.cross_link_band_fracs is wired). The verdict quantity shares the same formula as band_integrals'
        # n_masked/(n_masked+n_used) (T-74①); the verdict grid = the mask's own native
        # grid (the fifth-kind mask is placed before coaddition/model re-integration, F-106①; the passband fractions of coaddition and model-calibration
        # requests are always computed on the native mask — discretion registered in docs/TECHNICAL.md). No absorber
        # mask segments ⇒ the whole block is skipped (a zero-cost identity; the S1 response is byte-identical to the P3c baseline).
        if absorber_segs:
            _xrows = _diag.cross_link_band_fracs(
                lam, masks['mask_bool'],
                [(b, defs[b]['lam'], defs[b]['t']) for b in bands if b in res])
            _over = [r for r in _xrows
                     if r['bands_masked_frac'] > C_XLINK_MASK_MAX]
            for r in _over:
                res[r['band']]['int']['warnings'].append({
                    'code': 'CA-46', 'reason': 'absorber_mask_frac_over',
                    'message': "Band %s passband has an absorption-system mask fraction %.2f > C_XLINK_MASK_MAX=%s: the S1 band quantity and the S3 wing quantity must not be compared side by side as physics (the same mask_hash is already inconsistent, F-103①/CA-46①; the fraction uses the same formula as n_masked/used of that band's band_integrals, T-74①)"
                               % (r['band'], r['bands_masked_frac'],
                                  C_XLINK_MASK_MAX)})
            diag_out['cross_link_gate'] = {
                'bands_masked_frac': [r['bands_masked_frac'] for r in _xrows],
                'n_bands_over_gate': len(_over),
                'n_lines_in_masked_absorbers': 0,
                'blue_side_igm_masked': True,
                'b_source': None, 'z_source': None,
                'note': ("The F-103① verdict quantity on the API-2/S1 side: the fraction of each request band's passband masked by the absorber (same formula as the n_masked/used of band_integrals, T-74①); the pinning bookkeeping of n_lines/b_source/z_source lives in API-4 (this endpoint has no absorber cells or candidate line rows)")}
        # The anchored closed-form GLS (F-49…F-52; C = C_obs ⊕ C_syn, F-50)
        s_anchor, h_map = None, {}
        if mode_eff == 'anchored':
            used = aset.used_rows()
            f, g, sig_g, wlists = [], [], [], []
            for r in used:
                gi, gw = fluxcal.anchor_mag_to_fnu_cgs(r['mag'], r['mag_system'],
                                                       defs[r['band']]['vega2ab'])
                top_warn.extend(gw)
                f.append(res[r['band']]['int']['fnu_cgs'])
                g.append(gi)
                sig_g.append(gi * (math.log(10.0) / 2.5)
                             * (float(r['mag_err']) if r['mag_err'] is not None else 0.0))
                wlists.append((res[r['band']]['int']['weights_idx'],
                               res[r['band']]['int']['weights_val']))
            # F-55/F-51 convention consistency: the mag_err_stat path multiplied corr_infl=√((1+r)/(1−r)) at the σ level through propagate_band_sigma;
            # C_syn is at the variance level (F-50's C_syn,ij = Σ w_i w_j σ_p²)
            # ⇒ multiply the whole thing by infl² (infl estimated from the same rho), otherwise anchored's σ_κ and
            # mag_err_stat would differ by a factor of √infl. With factor>1, the within-block correlation is already in σ_bin (F-108③'s general
            # form) ⇒ infl_syn takes 1 (rho_prop=None), avoiding double counting (registered in the rebin block above).
            infl_syn = errs.corr_inflation(rho_prop)
            c_syn = errs.cov_syn(wlists, sigma_prop) * (infl_syn ** 2)
            fit = fluxcal.anchored_fit(f, g, np.diag(np.square(sig_g)) + c_syn)
            top_warn.extend(fit.pop('warnings'))
            h_map = {r['band']: h for r, h in zip(used, fit.pop('leverage'))}
            piv = [res[r['band']]['int']['lambda_pivot_aa'] for r in used]
            piv = [p for p in piv if p]
            s_anchor = dict(fit)
            s_anchor['anchor_lambda_range_aa'] = [min(piv), max(piv)] if piv else None
            s_anchor['anchor_provenance'] = [
                {'band': r['band'], 'mjd_obs': r['mjd'], 'mag_obs': r['mag'],
                 'mag_err': r['mag_err'], 'anchor_origin': r['anchor_origin'],
                 'gext_corr': r['gext_corr']} for r in used]
        results = [_row_result(b, res[b], aset, defs[b], mag_system, mode_eff, s_anchor,
                               h_map, sig_method, use_col, rho, mw, dt_tol_eff, tp, ls,
                               sigma_prop,
                               sigma_incomplete=sigma_incomplete,
                               sigma_dual=sigma_dual, stride_used=stride_used,
                               rho_prop=rho_prop,
                               model_mode=model_mode, resp_method=resp_method,
                               extrapolated=model_extrap.get(b, False))
                   for b in bands if b in res]
        # P2c (F-82/U-44): beta_matrix — the upper-triangle cell set + each cell's dt/σ_β.
        # When enabled it only adds the diagnostics{}.beta_matrix sub-key and (when reachable) the CA-40 warning.
        if diag.get('beta_matrix'):
            var_kappa_mag = 0.0
            if mode_eff == 'anchored' and s_anchor and s_anchor.get('value'):
                # The shared κ*'s magnitude-space variance = mag_err_cal_nonparticipant squared
                # (F-56's fully correlated calibration term of non-participating bands) ⇒ β's κ* covariance term
                # (F-94⑤'s "−2Cov for the same band pair", signed by participation tier, see diagnostics)
                var_kappa_mag = (errs.MAG_PER_LN_FLUX * float(s_anchor['sigma'])
                                 / float(s_anchor['value'])) ** 2
            bm_rows = [{'band': r['band'], 'pivot_aa': r['lambda_pivot_aa'],
                        'mag': r['mag'], 'm_obs': r['m_obs'],
                        'm_obs_mjd': r['m_obs_mjd'],
                        'mag_err_stat': r['mag_err_stat'],
                        'mag_err_cal': r['mag_err_cal'],
                        'mag_err_resp': r['mag_err_resp'],
                        'delta_m_err': r['delta_m_err'],
                        # The participation verdict shares the channel with the anchored GLS (h_map is the GLS leverage table)
                        'participating': (mode_eff == 'anchored'
                                          and r['band'] in h_map)}
                       for r in results]
            bm_block, bm_ca40 = _diag.beta_matrix(bm_rows, meta.get('mjd'),
                                                  dt_tol_eff,
                                                  var_kappa_mag=var_kappa_mag)
            diag_out['beta_matrix'] = bm_block
            if bm_ca40:
                top_warn.append({'code': 'CA-40', 'reason': 'beta_matrix',
                                 'message': 'Off-diagonal β differences in beta_matrix are significantly larger than their σ_β (>3σ): the single-β assumption fails; but with color-term contamination of the synthetic photometry ⇒ a physical β must not be reported on this basis either (F-82/CA-40)'})
        # P2c (F-84/U-44): anchor_reinsert — anchor residuals re-inserted (the diagnostic mirror).
        # It fills only the m_syn_local column (an appended slot of §4.3's column set, always present, null when disabled) and
        # the diagnostics{} sub-keys; the primary mag/f_mjy/delta_m columns are never touched (F-11: the single global
        # scale factor must not be bypassed; T-50's second half). The residual g_i − κ*·f_i is inserted into the κ*·F spectrum (multiplied by
        # g_i/(κ*·f_i) within its support) ⇒ on the raw spectrum this is just multiplying by g_i/f_i (the common κ* mode cancels).
        if diag.get('anchor_reinsert'):
            ar_cells = []
            if mode_eff == 'anchored' and s_anchor and s_anchor.get('value'):
                kappa = float(s_anchor['value'])
                for r in results:
                    b = r['band']
                    ra = next((x for x in aset.rows if x['band'] == b), None)
                    if b not in h_map or ra is None or r['mag'] is None:
                        ar_cells.append({'band': b, 'm_syn_local': None,
                                         'delta_m_local': None,
                                         'shrink_1_minus_h': None,
                                         'reason': 'not_participating'})
                        continue
                    f_i = res[b]['int']['fnu_cgs']
                    g_i, _gw = fluxcal.anchor_mag_to_fnu_cgs(
                        ra['mag'], ra['mag_system'], defs[b]['vega2ab'])
                    # _gw (the Vega conversion warning) was already raised by the anchored GLS main path for the same batch of used
                    # rows ⇒ not re-raised here (warnings only append, never duplicate, T-48's prefix order)
                    if not (f_i > 0) or not (g_i > 0) or kappa <= 0:
                        ar_cells.append({'band': b, 'm_syn_local': None,
                                         'delta_m_local': None,
                                         'shrink_1_minus_h': 1.0 - h_map[b],
                                         'reason': 'nonpositive_flux'})
                        continue
                    m_loc_ab = _diag.anchor_reinsert_mag(
                        lam_int, flux_int, defs[b]['lam'], defs[b]['t'],
                        g_i / f_i, weighting=weighting,
                        mask_ranges=mask, allow_mono=(band_mode == 'mono'),
                        mono_lam_ref=defs[b]['wavelength'])
                    v2a = defs[b]['vega2ab']
                    m_loc = (m_loc_ab if mag_system == 'AB'
                             else (m_loc_ab - float(v2a))
                             if m_loc_ab is not None and v2a is not None
                             else None)
                    r['m_syn_local'] = m_loc
                    ar_cells.append({
                        'band': b, 'm_syn_local': m_loc,
                        'delta_m_local': (m_loc - r['m_obs']
                                          if m_loc is not None
                                          and r['m_obs'] is not None else None),
                        'shrink_1_minus_h': 1.0 - h_map[b]})
            ar_note = (f"This run's mode_effective={mode_eff}: F-84 presupposes the anchored κ*; the local correction does not apply (m_syn_local is always null)"
                       if mode_eff != 'anchored' else None)
            diag_out['anchor_reinsert'] = _diag.anchor_reinsert_block(
                ar_cells, note=ar_note)
        # P3c (F-81/F-85/U-44, the first two of the last three keys): z_from_lines / frame_probe.
        # The criteria hang on M-6 (registry.M6_LINE_TABLE / M6_FRAME_FEATURES, the in-catalog status quo unverified
        # ⇒ None): a spectrum-level lambda_frame='unknown' ⇒ E-14 (T-51, both refused);
        # missing review tables ⇒ a gate block of null + a written reason (§4.2's keys always present, F-94③'s none
        # semantics). The real implementation runs only after the reviews complete (once data preparation lands); the spectrum array uses the native grid
        # (lam/flux_corr/sigma_px — diagnostics are spectrum-level operations, unrelated to band integration's "same grid"
        # requirement; coaddition requests also work on the native grid, registered in docs/TECHNICAL.md).
        if diag.get('z_from_lines') or diag.get('frame_probe'):
            if meta.get('lambda_frame') == 'unknown':                 # F-81②/T-51
                return _err('bad_request_state',
                            "lambda_frame='unknown': the air/vacuum difference of 0.92–2.20 Å amounts to 82–87 km/s, enough to fake or erase a low z; the line-side diagnostic enhancements are disabled (F-81②/F-85/T-51)", 400,
                            reason='lambda_frame_unknown')
            if diag.get('z_from_lines'):
                if registry.m6_line_table_verified():
                    z_block = _diag.z_from_lines(
                        lam, flux_corr, sigma_px, z_used=z_eff,
                        line_table=registry.M6_LINE_TABLE)
                    diag_out['z_from_lines'] = z_block
                    if z_block.get('ca36'):
                        top_warn.append({'code': 'CA-36', 'reason': 'z_from_lines',
                                         'message': z_block['ca36']})
                else:
                    diag_out['z_from_lines'] = _diag.z_from_lines_gate_block()
            if diag.get('frame_probe'):
                if registry.m6_frame_features_verified():
                    diag_out['frame_probe'] = _diag.frame_probe(
                        lam, flux_corr, sigma_px,
                        features=registry.M6_FRAME_FEATURES)
                else:
                    diag_out['frame_probe'] = _diag.frame_probe_gate_block()
        _deadline_check()                       # ST-5: the phase boundary (assembly complete, cache not yet written)
        # F-106②/F-113③' identity-state conditions: factor=1, no user mask segments, smoothing off, and the error column judged ok
        # (the automatic tables being applied per F-72①② is the core spec's default behavior, not part of the identity definition; the mask itself is a
        # flag array unchanged point by point ⇒ automatic-table hits do not break the identity). errcol_accepted=true
        # (U-53 keeping the original column) likewise leaves the identity state.
        # smooth does not enter the identity (F-109⑤: smoothing is pure frontend drawing, byte-identical responses/exports,
        # never stale — the identity semantics = "this response is byte-identical to the no-preprocessing baseline", always true)
        identity = (factor == 1 and not masks['user']
                    and ev['verdict'] == 'ok' and not errcol_accepted)
        pp_out = pre.response_block(masks, mask_h, pp_h, factor, identity,
                                    ev['verdict'], errcol_accepted, n_outlier,
                                    outlier_over,
                                    rebin=(rebin_info['echo'] if factor > 1
                                           else None))
        body_out = {
            'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': top_warn,
            'spectrum_id': ls['spectrum_id'], 'spectrum_source': ls['source'],
            'spec_hash': ls['spec_hash'], 'tid': ls['tid'],
            'meta': {k: meta.get(k) for k in ('ra_deg', 'dec_deg', 'z', 'category', 'mjd',
                                              'time_precision_d', 'lambda_frame')},
            'meta_provenance': ls['meta_provenance'],
            'lambda_frame_converted': ls['lambda_frame_converted'],
            'n_below_convert': ls['n_below_convert'],
            'anchor_rows': [{k: r.get(k) for k in ('band', 'mag', 'mag_system', 'mjd',
                                                   'mag_err', 'anchor_origin', 'note', 'used')}
                            for r in aset.rows],
            'n_anchor_excluded': len(aset.rows) - len(aset.used_rows()),
            # §4.2: diagnostics{} always present, an empty object when disabled (T-48①: outside the byte-by-byte
            # comparison domain); since P2c the first three items (F-82/F-83/F-84) are real implementations per their switches.
            'diagnostics': diag_out, 'mode_requested': mode, 'mode_effective': mode_eff,
            **({'diagnostics_ignored': _ignored_u48} if _ignored_u48 else {}),
            'flux_kind': cls['uncal_kind'], 'flux_median_cgs': ls['flux_median_cgs'],
            'lambda_unit_assumed': 'AA', 'lambda_frame': meta.get('lambda_frame'),
            'frame': {'z_source': z_src, 'x': (1.0 + z_eff) if z_eff is not None else None},
            'flux_transform_applied': 'none', 'kcorr': 'none', 'mw': mw,
            # F-97⑤' dual-j echo (the two de-biased σ_px values and the stride taken; proxy unavailable/error column taken
            # ⇒ null, no passing off). The key names are registered in docs/TECHNICAL.md's specphot section.
            'sigma_px_j1': sigma_dual['j1'], 'sigma_px_j2': sigma_dual['j2'],
            'sigma_stride_used': stride_used,
            's_anchor': s_anchor, 'read_stats': ls['read_stats'], 'mask_hash': mask_h,
            # §4.2's preprocess{} 18 keys (the sole carrier of the key set and order is that row): real values since P1b
            # (the mask union/dual hashes/errcol_verdict/errcol_accepted/n_outlier_flagged),
            # with the P2-side keys emitted at that row's defaults (null/[], never passing off 0 as uncomputed, TXT-23).
            'preprocess': pp_out,
            'curve_coverage': coverage, 'results': results}
        with _cache_lock:
            _result_cache[ckey] = body_out
            _result_cache.move_to_end(ckey)
            while len(_result_cache) > C_CACHE_MAX:
                _result_cache.popitem(last=False)
        return jsonify(body_out)
    finally:
        _compute_gate.release()


def _proxy_sigma(rho, dual, flux_corr, sigma_dual):
    "The proxy σ assembly of F-97①③⑤ (de-biasing completes before entering F-55's propagation), returning (σ_px, j_used, method). The dual-j adjudication (T-62, comparing the pre-de-bias raw estimates): |ρ| ≤ C_RHO_MIN ⇒ the white-noise exemption branch allows j=1 (under true white noise the dual j differ <3%, paired with T-34; finite samples' measured differences are exposed through CA-06's dual-value presentation); ρ > C_RHO_MIN ⇒ take the larger of the dual j (with ρ>0 always the stride branch, consistent with F-97③); ρ < −C_RHO_MIN ⇒ keep the stride (the j=1 downgrade is permitted only by |ρ|≤C_RHO_MIN); ρ unestimable (None) ⇒ de-biasing cannot be done (k=1), likewise keeping the default stride j=C_SIGMA_STRIDE. The selected one is de-biased by k_proxy(ρ, j_used) before returning; sigma_dual writes the **post-de-bias** dual-j echo values in place (each divided by its own j's k_proxy; a j lacking enough points ⇒ that key null, no passing off). When the second difference is unestimable at the adjudicable stride ⇒ fall back to mad_window (likewise de-biased before propagation). method ∈ {'second_diff', 'mad_window', None} (None = neither branch estimable)."
    s1, s2 = dual['j1'], dual['j2']
    d1 = s1 / errs.k_proxy(rho, 1) if s1 is not None else None
    d2 = (s2 / errs.k_proxy(rho, C_SIGMA_STRIDE)) if s2 is not None else None
    sigma_dual['j1'], sigma_dual['j2'] = d1, d2

    def _mw():
        j_mw = 1 if (rho is not None and abs(rho) <= C_RHO_MIN) else C_SIGMA_STRIDE
        mw = errs.sigma_mad_window(flux_corr)
        if mw is None:
            return None, None, None
        return mw / errs.k_proxy(rho, j_mw), j_mw, 'mad_window'

    if rho is not None and abs(rho) <= C_RHO_MIN and s1 is not None:
        return d1, 1, 'second_diff'          # T-62's white-noise exemption branch (j=1)
    if s2 is None:
        # The default stride is unestimable: the white-noise branch already caught j=1 in the previous line; here with ρ unknown or correlated ⇒ the j=1
        # downgrade does not hold (F-97③), handed to mad_window (de-biased first as well)
        return _mw()
    if rho is None:
        return d2, C_SIGMA_STRIDE, 'second_diff'
    if rho > C_RHO_MIN:
        # T-62's correlated branch: take the larger of the dual j (raw estimates; with ρ>0 always the stride branch)
        return (d1, 1, 'second_diff') if (s1 is not None and s1 > s2) \
            else (d2, C_SIGMA_STRIDE, 'second_diff')
    return d2, C_SIGMA_STRIDE, 'second_diff'   # ρ < −C_RHO_MIN: do not downgrade to j=1


def _sigma_px_array(flux_err, sigma_proxy, n, use_col):
    "The per-pixel σ array (F-23): taken from the error column where usable; bad pixels of a mixed column and the whole-spectrum proxy path are both filled with sigma_proxy (the mixed semantics is flagged by the caller as sigma_method='mixed'), never participating in propagation as 0."
    e = np.full(n, sigma_proxy if sigma_proxy is not None else 0.0)
    if use_col and flux_err is not None:
        col = np.asarray(flux_err, dtype=float)
        ok = np.isfinite(col) & (col > 0)
        e[ok] = col[ok]
    return e


def _compute_bands(ls, defs, bands, flux_corr, flux_obs, mw, weighting,
                   band_mode, mask, *, lam=None, apply_mw=True):
    "Per-band integration: the main weighting + the other weighting (F-57's σ_resp lower bound) + the uncorrected flux (F-60's delta_a_band_mono). E-04's no_overlap/too_few_pixels are row-level (V-7/V-13: that row yields no result, the rest return normally) ⇒ caught per band into dropped; curve_missing etc. still refuse the whole request. Returns (out, dropped); when every band is dropped ⇒ raise E-04 as-is (400). model calibration (§3.3's model row): pass lam/flux_corr as the model curve's grid and Fλ with apply_mw=False — the model curve is on the Galactic-extinction-corrected frame of the S2-fitted data (F-59②) and must not be corrected again (Q-10 forbids double correction), and the delta_a comparison does not apply either."
    lam = ls['lam_aa'] if lam is None else lam
    other = 'energy' if weighting == 'photon' else 'photon'
    out, dropped = {}, []
    for b in bands:
        d = defs[b]
        kw = {'weighting': weighting, 'mask_ranges': mask,
              'allow_mono': band_mode == 'mono', 'mono_lam_ref': d['wavelength']}
        try:
            integ = response.band_integrals(lam, flux_corr, d['lam'], d['t'], **kw)
        except SpecLoadError as e:
            if e.code == 'E-04' and e.reason in ('no_overlap', 'too_few_pixels'):
                dropped.append((b, e.reason, str(e)))
                continue
            raise
        kw2 = dict(kw, weighting=other)
        integ_o = (response.band_integrals(lam, flux_corr, d['lam'], d['t'], **kw2)
                   if integ['band_mode'] == 'integrated' else integ)
        integ_raw = (response.band_integrals(lam, flux_obs, d['lam'], d['t'], **kw)
                     if (mw['applied'] and apply_mw) else integ)
        m_ab = response.ab_mag_from_fnu(integ['fnu_cgs'])
        delta_a = None
        if (apply_mw and mw['applied'] and integ_raw['fnu_cgs'] > 0
                and integ['lambda_pivot_aa']):
            delta_a = abs(2.5 * math.log10(integ['fnu_cgs'] / integ_raw['fnu_cgs'])
                          - mw['ebv'] * (extinction.dust_coeff(integ['lambda_pivot_aa']) or 0.0))
        out[b] = {'int': integ, 'm_syn_ab': m_ab,
                  'mag_err_resp': errs.sigma_resp_lower_bound(
                      m_ab, response.ab_mag_from_fnu(integ_o['fnu_cgs'])),
                  'delta_a': delta_a}
    if not out and dropped:
        raise SpecLoadError('E-04', dropped[0][2], reason=dropped[0][1])
    return out, dropped


def _row_result(b, rb, aset, d, mag_system, mode_eff, s_anchor, h_map,
                sig_method, use_col, rho, mw, dt_tol_eff, tp, ls, sigma_px,
                sigma_incomplete=False, sigma_dual=None, stride_used=None,
                rho_prop=None, model_mode=False, resp_method='lower_bound',
                extrapolated=False):
    "The full key assembly of §4.2's results[i] (F-94's err_source/err_scope paired discipline). rho is only echoed per row (rho_lag1 = F-55's estimate on the raw pixels); σ propagation/inflation always uses rho_prop — None when factor>1 (the within-block correlation is already in σ_bin, see the photometry coaddition block), equal to rho when factor=1 (behavior unchanged). model calibration (§3.3's model row): the synthetic quantities come from the S2 model curve, with no per-pixel σ; propagation of S2 parameter errors to band fluxes is out of scope for this phase ⇒ mag_err_stat/f_err_mjy/delta_m_err emitted as null with a written reason (TXT-23), err_source='none'; out-of-coverage integration is flagged extrapolated + CA-12 (TXT-6)."
    integ, warns = rb['int'], list(rb['int']['warnings'])
    m_ab, fnu = rb['m_syn_ab'], integ['fnu_cgs']
    # The κ* guard: the GLS closed form can give a non-positive κ* on ill-conditioned data (pathological synthetic/anchor flux signs or magnitudes),
    # leaving anchored nothing to emit — the mag family emits as null with a written explanation, never letting log10(κ*) become a 500.
    kappa_ok = (mode_eff == 'anchored' and s_anchor is not None
                and s_anchor.get('value') is not None
                and float(s_anchor['value']) > 0)
    if mode_eff == 'anchored' and s_anchor is not None and not kappa_ok:
        warns.append({'code': 'CA-03', 'reason': 'kappa_nonpositive',
                      'message': 'Anchoring scale factor κ* is non-positive; calibration unavailable: the mag family is emitted as null (negative/zero values are not passed off as results; F-49 fixes the direction to scales_spectrum)'})
    mag_ab = (fluxcal.anchored_mag(m_ab, s_anchor['value']) if kappa_ok else m_ab)
    # The plausibility gate judges the **post-mode-application magnitude**: under direct that is m_syn itself (F-14's original context);
    # under anchored the original scale is untrustworthy by definition (that is the very premise of the anchored mode), so the gate's object must be
    # the κ*-corrected mag — otherwise a normalized/alternatively-scaled spectrum would be killed wholesale under anchored
    # (review SP-A of 2026-10-05: 27/112 catalog spectra all-null under anchored for exactly this reason).
    sane = C_MAG_SANITY_LO <= mag_ab <= C_MAG_SANITY_HI
    mag_available = sane and (mode_eff != 'anchored' or kappa_ok)
    if not sane:
        what = 'Calibrated mag' if kappa_ok else 'm_syn'
        warns.append({'code': 'CA-03', 'message': f"{what}={mag_ab:.2f} falls outside the plausible range [{C_MAG_SANITY_LO},{C_MAG_SANITY_HI}]; the mag family is emitted as null"})
    if extrapolated:
        warns.append({'code': 'CA-12',
                      'message': 'This band contains beyond-coverage model extrapolation (TXT-6); the extrapolated interval is unreliable'})
    v2a = d['vega2ab']
    to_out = (lambda m: m if mag_system == 'AB' else m - float(v2a))
    if mag_system == 'Vega' and v2a is not None and float(v2a) == 0.0:
        # F-9: a registered value of exactly 0.0 cannot be distinguished from a default ⇒ still computed but with CA-01
        warns.append({'code': 'CA-01', 'reason': 'vega2ab_is_zero',
                      'message': 'The vega2ab registered value for this band is 0.0 (possibly a default)'})
    # σ_stat (F-54/F-55's closed-form propagation; proxy ⇒ CA-06)
    m_stat, infl = None, errs.corr_inflation(rho_prop)
    if model_mode:                             # The model curve has no per-pixel σ (TXT-23)
        pass
    elif sigma_incomplete:                     # TXT-23: bad pixels carry no information; σ_stat emits no number
        m_stat = None
    elif integ['weights_val'] is not None and (use_col or sigma_px[0] > 0):
        sp = sigma_px[np.asarray(integ['weights_idx'], dtype=int)]
        s_flux, infl = errs.propagate_band_sigma(integ['weights_val'], sp, rho_prop)
        m_stat = errs.mag_err_from_flux(fnu, s_flux) if mag_available and fnu > 0 else None
    if model_mode:
        warns.append({'code': 'CA-15', 'reason': 'model_mode_no_pixel_sigma',
                      'message': 'model calibration: the synthetic quantities come from the S2 model curve, with no per-pixel σ; propagation of S2 parameter errors to band fluxes is out of scope for this phase; mag_err_stat/f_err_mjy/delta_m_err emitted as null (TXT-23)'})
    elif not use_col or sig_method == 'mixed':      # CA-06: proxy values (including the mixed column's proxy backfill)
        dual = sigma_dual or {'j1': None, 'j2': None}
        if m_stat is not None and (dual['j1'] is not None or dual['j2'] is not None):
            # T-62: CA-06's presentation must show both dual-j values and echo the one taken
            def _fmt(v):
                return 'null' if v is None else f'{v:.4g}'
            warns.append({'code': 'CA-06',
                          'message': f"Uncertainties are proxy values, on the optimistic side (F-54): j=1:{_fmt(dual['j1'])},j=2:{_fmt(dual['j2'])}, taking j={stride_used} (F-97⑤ dual-j cross-check; de-biased by k_proxy before entering F-55 propagation)"})
        else:
            warns.append({'code': 'CA-06',
                          'message': 'Uncertainties are proxy values, on the optimistic side (F-54)' if m_stat is not None else
                          'Error column unavailable and too few proxy points; mag_err_stat emitted as null (0 is not passed off as a result)'})
    # Calibration (F-49…F-52/F-56)
    participating = mode_eff == 'anchored' and b in h_map
    v_kappa = 0.0
    if kappa_ok:
        v_kappa = errs.mag_err_cal_nonparticipant(s_anchor['sigma'], s_anchor['value']) ** 2
        m_cal = (math.sqrt(max(v_kappa - 2.0 * h_map[b] * (m_stat or 0.0) ** 2, 0.0))
                 if participating else math.sqrt(v_kappa))
        lo_hi = s_anchor['anchor_lambda_range_aa']
        piv = integ['lambda_pivot_aa']
        if lo_hi and piv is not None and not (lo_hi[0] <= piv <= lo_hi[1]):
            warns.append({'code': 'CA-19', 'message': "The target band's pivot lies outside the anchor color range; κ* is an extrapolation (F-52)"})
    else:
        # §3.5's σ_cal direct row / TXT-23: σ_cal unevaluable ⇒ null + a written reason, not 0
        m_cal = None
    mag = to_out(mag_ab) if mag_available else None
    f_mjy = response.ab_mag_to_f_mjy(mag_ab) if mag_available else None
    # The comparison (F-24: at most one row per band — AnchorSet already refused same-band conflicts; catalog rows carry their own pairing kind)
    row_a = next((r for r in aset.rows if r['band'] == b), None)
    m_obs = m_obs_mjd = dt_obs = d_m = d_m_err = m_kind = m_origin = None
    if row_a:
        m_origin, m_obs_mjd = row_a['anchor_origin'], row_a['mjd']
    if row_a and mag_available:
        if row_a['anchor_origin'] == 'catalog':
            m_kind, dt_obs = row_a['kind'], row_a['dt_obs_d']
        else:                                        # Manual rows take F-61's tolerance too (F-78④)
            spec_mjd = ls['meta'].get('mjd')
            if row_a['mjd'] is None or spec_mjd is None:
                m_kind = 'no_time'
            else:
                raw_dt = abs(float(row_a['mjd']) - spec_mjd)
                if raw_dt <= dt_tol_eff:
                    m_kind, dt_obs = 'nearest', max(raw_dt, tp)
        if m_kind == 'interpolated':
            warns.append({'code': 'CA-07', 'reason': 'dt_too_large',
                          'message': 'Measured points fall outside tolerance; compared via linear interpolation (extrapolation forbidden, F-24)'})
        if m_kind is not None:
            mag_obs_ab = row_a['mag']
            if row_a['mag_system'] == 'Vega':
                mag_obs_ab = mag_obs_ab + float(v2a)
            m_obs = to_out(mag_obs_ab)
            d_m = m_obs - mag
            var_in = (m_stat or 0.0) ** 2 + (float(row_a['mag_err'] or 0.0)) ** 2
            var = (errs.delta_m_var_anchored(var_in, h_map[b]) if participating
                   else var_in + v_kappa if mode_eff == 'anchored' else var_in)
            if var < 0:
                # The GLS leverage h_i = f_i(C⁻¹f)_i/(fᵀC⁻¹f) only guarantees Σh_i=1; under correlated noise an
                # individual h_i can exceed 1 ⇒ (1−h_i)·var_in goes negative: per TXT-23's discipline, null + a written
                # reason, never letting sqrt(negative) become a 500 nor passing off 0 (review SP-B of 2026-10-05).
                d_m_err = None
                warns.append({'code': 'CA-15', 'reason': 'delta_m_var_negative',
                              'message': 'delta_m variance is negative after leverage shrinkage (leverage h_i>1, possible under correlated noise): delta_m_err emitted as null, not passed off as 0 (TXT-23)'})
            else:
                d_m_err = math.sqrt(var)
            if row_a['mag_err'] is None:
                # §4.2's delta_m row: m_obs from a manually added anchor without mag_err ⇒ delta_m_err
                # contains only the synthetic-side term, stating the missing input σ (TXT-23).
                warns.append({'code': 'CA-15', 'reason': 'anchor_mag_err_absent',
                              'message': 'Anchor row lacks mag_err: delta_m_err contains only the synthetic-side term; the missing input σ is declared in writing (TXT-23)'})
    if m_cal is None and not model_mode:
        # §3.5/TXT-23: when not anchored, f_err_mjy contains only the stat term (err_scope aligned with 'stat').
        # The CA-15 family (derived quantities uncomputable for missing prerequisites ⇒ null + a written reason); the reason 'cal_not_anchored'
        # extends §5.4's CA-15 closed set {lambda_eff_no_vega, bb_no_vb}, registered in the §7 log.
        warns.append({'code': 'CA-15', 'reason': 'cal_not_anchored',
                      'message': 'σ_cal cannot be evaluated (mode_effective=' + mode_eff
                                + ', not anchored): mag_err_cal is emitted as null with this '
                                  'written reason attached, not passed off as 0 (§3.5 / TXT-23)'})
    if model_mode:
        d_m_err = None                          # The model-side σ cannot propagate (the row-leading CA-15 already declared it)
    total = math.sqrt((m_stat or 0.0) ** 2 + (m_cal or 0.0) ** 2)
    f_err = None if model_mode else \
        (f_mjy * (math.log(10.0) / 2.5) * total if f_mjy is not None else None)
    # read_stats.gaps' elements are [lo, hi] pairs (reader.py's gap loading), not dicts
    gaps = [g for g in (ls['read_stats'].get('gaps') or [])
            if integ['band_lo_aa'] is not None
            and integ['band_lo_aa'] <= g[0] and g[1] <= integ['band_hi_aa']]
    cm = (response.curve_metrics(d['lam'], d['t']) if d['lam'] else
          {'fwhm_aa': None, 'curve_nodes': None, 'curve_px_per_fwhm': None})
    if d['curve_kind'] in (None, 'unknown'):
        warns.append({'code': 'CA-01', 'reason': 'kind_unknown', 'message': 'Curve methodology not registered (TXT-2)'})
    if cm['curve_px_per_fwhm'] is not None and cm['curve_px_per_fwhm'] < C_CURVE_PX_PER_FWHM_MIN:
        warns.append({'code': 'CA-01', 'reason': 'px_per_fwhm_low', 'message': 'Curve sampling too sparse'})
    if integ['band_mode'] == 'integrated':
        # CA-02's copy is tiered by resp_method (§5.4): the perturbation convention is "the larger of the scatter and the lower bound"
        warns.append({'code': 'CA-02',
                      'message': ('σ_resp is the larger of the perturbation scatter and the lower bound of the difference between the two weightings (F-83)' if resp_method == 'perturbation'
                                  else 'σ_resp is the lower bound of the difference between the two weightings (F-57)')})
        warns.append({'code': 'CA-15', 'reason': 'lambda_eff_no_vega',
                      'message': 'lambda_eff requires a Vega reference spectrum; P1 emitted as null (F-19)'})
    else:
        warns.append({'code': 'CA-04', 'message': 'Monochromatic approximation; order-of-magnitude reference only (TXT-10)'})
    if rb['delta_a'] is not None and rb['delta_a'] > C_EXT_BANDAVG_EPS:
        warns.append({'code': 'CA-23', 'reason': 'ext_bandavg_mono',
                      'message': 'The difference between band-averaged and monochromatic extinction exceeds the threshold (F-60)'})
    return {'band': b, 'filter_id': b,
            'curve_kind': d['curve_kind'] or 'unknown', 'curve_source': d['curve_source'],
            'curve_px_per_fwhm': cm['curve_px_per_fwhm'],
            # §4.2: curve_nodes = the passband curve's node count; with curve_source='upload' it is the request body's
            # carried node count len(lam) (not the spectrum's pixel count)
            'curve_nodes': (len(d['lam']) if d['curve_source'] == 'upload'
                            else cm['curve_nodes']),
            'interp': 'linear_T_on_spec', 'weighting': integ['weighting'],
            'band_mode': integ['band_mode'], 'mag_system': mag_system,
            'mag': mag, 'f_mjy': f_mjy,
            'mag_err_stat': m_stat if mag_available else None,
            'mag_err_cal': m_cal if mag_available else None,
            'mag_err_resp': rb['mag_err_resp'] if mag_available else None, 'f_err_mjy': f_err,
            'sigma_method': sig_method, 'rho_lag1': rho, 'corr_infl': infl,
            'not_in_budget': list(errs.NOT_IN_BUDGET),
            'lambda_pivot_aa': integ['lambda_pivot_aa'],
            'lambda_eff_aa': integ['lambda_eff_aa'],
            'lambda_phot_aa': integ['lambda_phot_aa'],
            'lambda_iso_aa': integ['lambda_iso_aa'],
            'delta_a_band_mono': rb['delta_a'],
            'overlap': integ['overlap'], 'n_used_pixels': integ['n_used_pixels'],
            'n_masked_pixels': integ['n_masked_pixels'], 'n_nonpos': integ['n_nonpos'],
            'nonpos_frac': integ['nonpos_frac'], 'gap_bridged': bool(gaps),
            'n_dup_lam': ls['read_stats'].get('n_dup_lam', 0),
            # §4.2: with n_dup_lam>0, also echo the aggregation's relative scatter (an existing key of the reader stats)
            'dup_lam_rel_spread': ls['read_stats'].get('dup_lam_rel_spread'),
            'in_coverage': (integ['overlap'] is not None and integ['overlap'] >= C_OVERLAP_MIN),
            'extrapolated': bool(extrapolated),
            'm_obs': m_obs, 'm_obs_mjd': m_obs_mjd, 'dt_obs_d': dt_obs,
            'dt_tol_eff_d': dt_tol_eff, 'm_obs_origin': m_origin, 'm_obs_kind': m_kind,
            'time_precision_d': ls['meta'].get('time_precision_d'),
            'resp_method': resp_method, 'm_syn_local': None,
            'delta_m': d_m, 'delta_m_err': d_m_err,
            'err_source': ({'mag_err_stat': 'none', 'mag_err_cal': 'none',
                            'mag_err_resp': 'closed_form', 'f_err_mjy': 'none',
                            'delta_m_err': 'none'} if model_mode else
                           {'mag_err_stat': 'closed_form' if use_col else 'proxy',
                            # TXT-23: σ_cal unevaluable ⇒ 'none' (value null + a written reason), not 0
                            'mag_err_cal': 'closed_form' if m_cal is not None else 'none',
                            'mag_err_resp': 'closed_form',
                            'f_err_mjy': 'delta_method', 'delta_m_err': 'delta_method'}),
            # err_scope aligned with TXT-23: with no calibration term entering total, it holds only the random term ⇒ 'stat'
            'err_scope': {'mag_err_stat': 'stat', 'mag_err_cal': 'stat+cal',
                          'mag_err_resp': 'stat+cal',
                          'f_err_mjy': 'stat+cal' if m_cal is not None else 'stat',
                          'delta_m_err': 'stat+cal' if m_cal is not None else 'stat'},
            'warnings': warns}
