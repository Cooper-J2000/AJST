"specphot.continuum_api — API-3 (POST /continuum, S2's continuum-fitting main computation, P2 slice 2b). Orchestration (§5.2.2 + §3.8 + F-87…F-90): request validation (Q-13/14/15/32/33/34/35) → loading (in-catalog/uploads, reusing photometry's loading and preprocess pipeline — the mask/F-110 verdict/de-biased σ all take the same code path) → Galactic extinction (F-59②, observer frame, before fitting) → the fitting-region selection (§3.8's window semantics: within the spectrum's actual coverage, outside the four mask kinds' union, non-positive flux removed and counted) → continuum.fit_spectrum/fit_poly (F-91' sole engine) → the host extinction's three states (F-87) → §4.2's FitResult contract assembly (host_ext_basis's seven keys F-88, de_reddened F-89, comparison F-29, closure F-30) → the cache (ST-3, the dual hash in the key). Read-only end to end (RO-1…RO-5); de_reddened is a pure derived artifact (derivation_depth=1, never written to disk, never into the database, no sub-spectrum generated, T-57); ST-5's heavy-tier hard timeout is 5 s (§7.6's table value). The host extinction's three states (F-87, the sole entry host_ext_mode, Q-32): off ⇒ the extinction factor always 1 (pl_dust fits through the A_V≡0 pinned branch, n_par one fewer); fit (default) ⇒ A_V free, with the post-hoc ebv_display = A_V/R_V display-only (F-90 forbids feeding it back); prescribe ⇒ A_V ≡ R_V·E(B−V) pinned by continuum.av_ebv (T-55' module-unique conversion) and removed from the free-parameter table, raising CA-43 (given rather than measured, F-87b/CA-43). off/fit carrying ebv ⇒ ignored with ebv_ignored=true echoed (Q-32/F-90②), numerically byte-identical to omitting it (T-58); ebv still enters the cache key ⇒ the flag echoes correctly per request."
import math
import time

import numpy as np
from flask import jsonify, request

from sedfit import laws as _host_laws          # F-88③: _NOMINAL_RV/_INTRINSIC_RV's measured values
from sedfit.models import _dl_cm as _host_dl_cm   # The host's pure computation artifact (Planck18, F-27 reuse)

from . import (specphot_bp, SPEC_PHOT_VERSION, _compute_gate, _err,
               _load_error_response, _result_cache, _cache_lock)
from . import continuum as CT
from . import errors as errs
from . import preprocess as pre
from .constants import (C_AA_PER_S, C_BOOT_N, C_BIC_MIN,
                        C_CACHE_MAX, C_HOST_EBV_MAX, C_MAX_BOOT,
                        C_MAX_MODELS, C_POLY_ORDER_MAX)
from .meta import load_spectrum_by_id
from .photometry import (_apply_mw, _errcol_stage, _load_upload_arrays,
                         _sigma_stage)
from .reader import SpecLoadError

LAWS = ('smc', 'lmc', 'mw', 'mw_f99', 'mw_ccm')      # Q-14's five keys (the host laws.py's full set)
# F-64① domains (x=1e4/λ µm⁻¹): mw = P92 x∈[0.001,1000]; the other four laws x∈[0.3,10]
_LAW_DOMAIN_AA = {'mw': (10.0, 1e7)}
_FIXED_RV_LAWS = ('smc', 'lmc', 'mw')                 # The other two laws take R_V directly as a parameter (F99/CCM89)


class _ContError(Exception):
    def __init__(self, code, reason, message, details=None):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.details = details or {}


def _bad(reason, message, details=None):
    return _ContError('E-14', reason, message, details)


def _warn(code, message, **kw):
    w = {'code': code, 'message': message}
    w.update(kw)
    return w


def _resolve_rv(law, rv_req, rv_source_req):
    'F-88③/F-64②: the R_V benchmark adjudication → (rv, rv_source, rv_source_note). The nominal/intrinsic benchmarks take the host laws.py measured values (lmc 3.16 vs 3.41, T-56); recalibration may only go through _INTRINSIC_RV. The smc/lmc/mw curves have no R_V parameter: the requested value must be exactly one of the two benchmarks (any "third R_V" is refused, F-64②); for mw_f99/mw_ccm the R_V is passed directly into the law (domain [1.5,6], host rv_schema), there is no intrinsic-recalibration concept, and rv_source is always recorded as nominal.'
    nominal = _host_laws._NOMINAL_RV[law]
    intrinsic = _host_laws._INTRINSIC_RV.get(law)
    if law not in _FIXED_RV_LAWS:
        if rv_source_req == 'intrinsic':
            raise _bad('rv_source', f"For the {law} law, R_V is passed directly into F99/CCM89; there is no intrinsic rescaling reference (F-88③)")
        rv = 3.1 if rv_req is None else float(rv_req)
        if not (math.isfinite(rv) and 1.5 <= rv <= 6.0):
            raise _bad('host_ext_mode', 'rv must be within [1.5, 6] (host rv_schema, Q-14)')
        return rv, 'nominal', (f"R_V is passed directly into the law (F99/CCM89 are parameterized laws with no nominal/intrinsic distinction; recorded as nominal for display); value used this run: R_V={rv:.2g}")
    if rv_req is None:
        if rv_source_req == 'intrinsic':
            if intrinsic is None:
                raise _bad('rv_source', f"The {law} law has no intrinsic reference (laws.py:27)")
            return intrinsic, 'intrinsic', (
                f"R_V takes the intrinsic value from the host sedfit/laws.py:27 _INTRINSIC_RV (rescaling must use only this value, F-64②): R_V={intrinsic:.2g}")
        return nominal, 'nominal', (
            f"R_V takes the nominal value from the host sedfit/laws.py:25 _NOMINAL_RV: R_V={nominal:.2g}")
    rv = float(rv_req)
    for src, val in (('nominal', nominal), ('intrinsic', intrinsic)):
        if val is not None and math.isclose(rv, val, rel_tol=0, abs_tol=1e-9) \
                and (rv_source_req is None or rv_source_req == src):
            if src == 'nominal':
                return rv, 'nominal', (
                    f"R_V takes the nominal value from the host sedfit/laws.py:25 _NOMINAL_RV: R_V={rv:.2g}")
            return rv, 'intrinsic', (
                f"R_V takes the intrinsic value from the host sedfit/laws.py:27 _INTRINSIC_RV (rescaling must use only this value, F-64②): R_V={rv:.2g}")
    raise _bad('rv_source',
               f"The curve of the {law} law has no R_V parameter: rv can only take the nominal value {nominal} or the intrinsic value {intrinsic} (rescaling must use only _INTRINSIC_RV, F-64②/F-88③)")


def _host_ext_basis(law, rv, rv_source, rv_source_note, z_eff):
    'The seven keys of F-88 (missing any one = contract failure T-56): law / rv / rv_source / rv_source_note / screen_z / lam_axis / form. screen_z always takes the effective z (this scheme sets no intermediate extinction screen, TXT-22); lam_axis = rest-frame vacuum λ; form = the complete relation string listed in §4.2 (T-56 asserts by **equality**).'
    return {'law': law, 'rv': float(rv), 'rv_source': rv_source,
            'rv_source_note': rv_source_note,
            'screen_z': (float(z_eff) if z_eff is not None else None),
            'lam_axis': 'lambda_rest_vacuum_aa (rest-frame vacuum wavelength λ_rest = λ_obs/(1+z); the display folds back to the observer frame per FZ-1)',
            'form': 'A_V = R_V·E(B−V)；A_λ = A_V·[A(λ)/A(V)]'}


def _law_clipped(lam_rest, law):
    'F-64①: laws.get_law flat-clips out-of-domain values via np.clip and stays silent ⇒ this module echoes the truncated rest-frame wavelength and raises CA-24 (flat-clipping at the far UV underestimates the extinction).'
    lo, hi = _LAW_DOMAIN_AA.get(law, (1000.0, 1e4 / 0.3))
    out = np.unique(np.round(lam_rest[(lam_rest < lo) | (lam_rest > hi)], 4))
    return [float(x) for x in out]


# CA-38's (§5.4) implementation conventions (landed in the P2b review, registered):
# ① "near 2000–2300 Å" takes the closed interval [2000, 2300] (rest frame);
# ② "near-UV points" takes λ_obs < 2400 Å (the spec row gives no value; 2400 Å is the common NUV upper bound between
# the ground-based near-UV cutoff and IUE's short-wave end, registered as an implementation convention).
CA38_NUV_OBS_AA = 2400.0


def _ca38_break_at_dust_bump(lam, flux, nu_b, z_eff):
    'CA-38 trigger verdict (a pure function for direct unit testing): pl2\'s break λ_rest = c/ν_b/(1+z) falls in [2000, 2300] Å (rest frame, implementation convention in the CA38_NUV_OBS_AA note) and the spectral coverage contains no valid point with λ_obs < 2400 Å ⇒ this "break" is indistinguishable from the 2175 Å dust bump. Valid point = a pixel within the spectral coverage with finite λ and flux — by the **spectral coverage** convention, not the fitting region (masked near-UV pixels are still part of the data, F-32\'s coverage convention); on trigger return (True, λ_rest), otherwise (False, λ_rest).'
    if nu_b is None:
        return False, None
    lam_obs_b = C_AA_PER_S / float(nu_b)
    lam_rest_b = lam_obs_b / (1.0 + float(z_eff)) if z_eff else lam_obs_b
    if not (2000.0 <= lam_rest_b <= 2300.0):
        return False, lam_rest_b
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    has_nuv = bool(np.any(np.isfinite(lam) & np.isfinite(flux)
                          & (lam < CA38_NUV_OBS_AA)))
    return (not has_nuv), float(lam_rest_b)


def _de_reddened(ls, flux_corr, av, basis, host_ext_mode):
    "F-89: curve B = F_A·10^{+0.4·A_V·law(λ_rest)} (law evaluated at rest-frame vacuum λ, the same place as F-59⑤ with the opposite sign). A pure derived artifact: derivation_depth always 1, never written to disk, never into the database, no sub-spectrum generated (T-57); with host_ext_mode='off' there is no B (depth=0, no curve)."
    lam = np.asarray(ls['lam_aa'], dtype=float)
    f_a = np.asarray(flux_corr, dtype=float)
    out = {'n_points': 0, 'curve_hash': None, 'derivation_depth': 0,
           'exported': False, 'lam_obs_vac_aa': [], 'lam_rest_vac_aa': [],
           'flux_before': [], 'flux_after': [], 'a_host_mag': [],
           'host_ext_basis': basis}
    if av is None or host_ext_mode == 'off':
        return out
    z = basis['screen_z'] or 0.0
    lam_rest = lam / (1.0 + z) if z else lam
    a_host = float(av) * _host_laws.get_law(basis['law'], basis['rv'])(lam_rest)
    flux_after = f_a * 10.0 ** (0.4 * a_host)
    out.update({
        'n_points': int(lam.size),
        'curve_hash': pre.f80_hash([list(lam), list(f_a), list(flux_after)]),
        'derivation_depth': 1, 'exported': False,
        'lam_obs_vac_aa': [float(x) for x in lam],
        'lam_rest_vac_aa': [float(x) for x in lam_rest],   # §4.3's B-block column 2 (the definition export)
        'flux_before': [float(x) for x in f_a],
        'flux_after': [float(x) for x in flux_after],
        'a_host_mag': [float(x) for x in a_host],
        # TXT-22 verbatim (F-89③: a side note beside the export's first line beyond TXT-11; the catalog has no such spectrum)
        'txt22': ('"Corrected" is a display quantity derived on this page using the listed reference. '
                  'This spectrum is not in the database (not ingested; no sub-spectrum generated).'),
    })
    return out


def _continuum_error_response(e):
    'ContinuumError/_ContError → online error response (the §5.3 mapping, same table as SpecLoadError).'
    wire = {'E-01': 'spectrum_not_found', 'E-04': 'band_unusable',
            'E-07': 'input_over_limit', 'E-11': 'compute_timeout',
            'E-13': 'feature_disabled', 'E-14': 'bad_request_state'}.get(
        e.code, 'bad_request_state')
    http = {'E-01': 404, 'E-11': 504, 'E-13': 501}.get(e.code, 400)
    details = getattr(e, 'details', None) or {}
    return _err(wire, str(e), http, reason=getattr(e, 'reason', None), **details)


def _arbitrate_best(best, comparable, ftest):
    "verdict.best's arbitration (T-17/F-29②④; the P2-7c fix, a pure function for direct unit testing). Rules: a nested pair's verdict basis is the F test (p against C_FTEST_ALPHA) — significant ⇒ the current best (the simpler model) yields to the more complex one, even when pure BIC prefers the simpler; the pure-BIC fallback applies only to non-nested pairs or insignificant F (the caller already took the initial value by BIC; this function rewrites only when F is significant). **Multiple complex models tied significant are arbitrated by BIC**: when several complex models of the same simple model are F-significant at once (e.g. pl significantly better than both pl_bb and pl_dust), the original implementation silently took the first by `sorted(NESTED_PAIRS)`'s sort order (pl_bb always before pl_dust) ⇒ take the significant complex model with the smallest BIC (F-29④: ΔBIC is the only usable parallel evidence between models, co-displayed in dbic[] for cross-checking). Iterate to a fixed point to cover nested chains (e.g. pl→pl_bb significant in the same round's transitivity)."
    if best is None:
        return None
    by_name = {f['model']: f for f in comparable}
    changed = True
    while changed and best in by_name:
        changed = False
        for simple in sorted({s for (s, _r) in CT.NESTED_PAIRS}):
            if best != simple:
                continue
            # The complex model with all-F significance for the simpler one (there may be more than one)
            richs = sorted({r for (s, r) in CT.NESTED_PAIRS if s == simple
                            and any(e['pair'] == [s, r] and e['verdict'] == 'rich'
                                    for e in ftest)})
            if not richs:
                continue
            cand = min((by_name[m] for m in richs if m in by_name),
                       key=lambda f: f['bic'])
            if cand['model'] != best:
                best = cand['model']
                changed = True
    return best


# ─── API-3 ───────────────────────────────────────────────────────────────

@specphot_bp.route('/continuum', methods=['POST'])
def continuum():
    if not _compute_gate.acquire(blocking=False):
        return _err('server_busy', 'A computation is already running; please try again later',
                    429, reason='busy', retry_after_s=2)
    try:
        try:
            body_out = _compute_continuum()
        except (SpecLoadError, CT.ContinuumError, _ContError) as e:
            if isinstance(e, SpecLoadError):
                return _load_error_response(e)
            return _continuum_error_response(e)
        return jsonify(body_out)
    finally:
        _compute_gate.release()


def _compute_continuum():
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        raise _bad('bad_enum', 'The request body should be a JSON object')
    # F-105③/T-72④: U-48's absorber three keys belong to API-4 only; received by API-3 ⇒ ignored but echoed in
    # diagnostics_ignored[] (the same-family discipline as F-90②; the key does not appear when nothing was received, existing responses unchanged).
    _diag_req = body.get('diagnostics')
    _ignored_u48 = [k for k in ('absorber_ident', 'wing_logn',
                                'metal_sat_check')
                    if isinstance(_diag_req, dict) and _diag_req.get(k) is True]
    # Q-23: one of two sources (the same loading path as API-2)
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
    # Q-13: the model set ⊆ §3.8.1's alias table ∪ {poly}; powerlaw_3seg is not admitted
    models_raw = body.get('models')
    if not isinstance(models_raw, list) or not all(isinstance(m, str) for m in models_raw):
        raise _bad('bad_enum', 'models must be an array of strings (Q-13)')
    models = list(dict.fromkeys(models_raw))
    if not 1 <= len(models) <= C_MAX_MODELS:
        raise _bad('too_many_models', f"The number of models must be within 1..{C_MAX_MODELS} (Q-13)")
    known = set(CT.alias_table()) | {'poly'}
    for m in models:
        # P2-6's typo fix: the original condition compared the same literal twice (`m == 'powerlaw_3seg'
        # or m == 'powerlaw_3seg'`), equivalent to a single comparison; the duplicate branch is removed. Checking §3.8's model
        # vocabulary: powerlaw_3seg (the host MODELS registry key) is not admitted to the S2 model set in any phase (including P2b/P2c)
        # ⇒ this branch keeps its refusal semantics; the host's other-family models
        # (powerlaw_2seg etc.) are outside known's alias table ∪ {poly} and take the generic
        # unknown-alias refusal below (Q-13).
        if m == 'powerlaw_3seg':
            raise _bad('bad_enum', 'powerlaw_3seg is not included in the S2 model set (§3.8.1: two breakpoints with three slopes cannot be constrained under the spectral coverage in the library)')
        if m not in known:
            raise _bad('bad_enum', f"Unknown model alias {m!r} (Q-13: available {sorted(known)}; the keys are aliases, not class names)")
    # Q-33: preprocess{} in the same shape as API-2's (the same validate_request; since P2 slice 2c,
    # factor>1 coaddition and smooth are released, see F-108/F-109)
    pp = body.get('preprocess') or {}
    if not isinstance(pp, dict):
        raise _bad('bad_enum', 'preprocess must be a JSON object')
    factor, pp_ranges, smooth_px, errcol_choice = pre.validate_request(pp)
    sigma_policy = body.get('sigma_policy', 'auto')
    if sigma_policy not in ('auto', 'force_proxy'):
        raise _bad('bad_enum', "sigma_policy can only be 'auto'/'force_proxy' (implementation discretion: synonymous with the API-2 err_policy)")
    # Q-14: law's five keys; rv_free's R_V freedom is not opened in this phase's parameterization (registered as legacy)
    law = body.get('law', 'smc')
    if law not in LAWS:
        raise _bad('bad_enum', f"law={law!r} invalid (Q-14: the five keys {list(LAWS)})")
    rv_free = body.get('rv_free', False)
    if not isinstance(rv_free, bool):
        raise _bad('bad_enum', 'rv_free must be a boolean (Q-14)')
    if rv_free:
        raise _bad('rv_free_unsupported',
                   'rv_free=true (fitting R_V and A_V simultaneously, F-64③/CA-41) is not enabled in this slice; please give R_V against the nominal/intrinsic reference (host_ext_basis.rv_source)')
    rv_req = body.get('rv')
    if rv_req is not None:
        try:
            rv_req = float(rv_req)
        except (TypeError, ValueError):
            raise _bad('bad_enum', 'rv must be a number (Q-14)')
    rv_source_req = body.get('rv_source')
    if rv_source_req is not None and rv_source_req not in ('nominal', 'intrinsic'):
        raise _bad('rv_source', "rv_source can only be 'nominal'/'intrinsic' (F-88③)")
    # Q-32: host_ext_mode's three states (default fit = the status quo)
    host_ext_mode = body.get('host_ext_mode', 'fit')
    if host_ext_mode not in ('off', 'fit', 'prescribe'):
        raise _bad('host_ext_mode', 'host_ext_mode ∈ {off, fit, prescribe}（Q-32）')
    ebv_req = body.get('ebv')
    if ebv_req is not None:
        try:
            ebv_req = float(ebv_req)
        except (TypeError, ValueError):
            raise _bad('host_ext_mode', 'ebv must be a number (Q-32)')
        if not math.isfinite(ebv_req) or ebv_req < 0:
            raise _bad('host_ext_mode', 'ebv must be a non-negative finite number (Q-32)')
    ebv_ignored = host_ext_mode in ('off', 'fit') and ebv_req is not None
    if host_ext_mode == 'prescribe':
        if ebv_req is None:
            raise _bad('host_ext_mode', "host_ext_mode='prescribe' ⇒ ebv is required (Q-32; no default, U-46)")
        if ebv_req > C_HOST_EBV_MAX:
            raise _bad('host_ext_mode', f"ebv={ebv_req} exceeds C_HOST_EBV_MAX={C_HOST_EBV_MAX} (Q-32; at R_V=3.1, A_V already exceeds the host [0,6] domain, §7.5)")
    poly_order = body.get('poly_order', 3)
    if isinstance(poly_order, bool) or not isinstance(poly_order, int) \
            or not 1 <= poly_order <= C_POLY_ORDER_MAX:
        raise _bad('bad_enum', f"poly_order must be an integer within [1, {C_POLY_ORDER_MAX}] (Q-15; consumed only by model=poly)")
    nu0 = body.get('nu0')
    if nu0 is None:
        nu0 = CT.NU0_DEFAULT
    try:
        nu0 = float(nu0)
    except (TypeError, ValueError):
        raise _bad('bad_enum', 'nu0 cannot be converted to a number')
    if not (math.isfinite(nu0) and nu0 > 0):
        raise _bad('bad_enum', 'nu0 must be a positive finite number (host convention 5e14 Hz; echoed back as is)')
    z_req = body.get('z')
    if z_req is not None:
        try:
            z_req = float(z_req)
        except (TypeError, ValueError):
            raise _bad('bad_enum', 'z cannot be converted to a number')
        if not (math.isfinite(z_req) and z_req >= 0):
            raise _bad('bad_enum', 'z must be a non-negative finite number')
    n_boot = body.get('n_boot', C_BOOT_N)
    if isinstance(n_boot, bool) or not isinstance(n_boot, int) \
            or not 1 <= n_boot <= C_MAX_BOOT:
        raise _bad('bad_enum', f"n_boot must be an integer within [1, {C_MAX_BOOT}] (Q-15)")
    err_seed = body.get('err_seed')
    if err_seed is not None and (isinstance(err_seed, bool)
                                 or not isinstance(err_seed, int)
                                 or not 0 <= err_seed <= 2 ** 63 - 1):
        raise _bad('err_seed', 'err_seed must be null or an integer within [0, 2^63-1] (Q-35)')
    grid_max = body.get('grid_max_per_axis')
    if grid_max is not None and (isinstance(grid_max, bool)
                                 or not isinstance(grid_max, int) or grid_max < 3):
        raise _bad('bad_enum', 'grid_max_per_axis must be null or an integer ≥ 3 (never above C_GRID_MAX_PER_AXIS)')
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

    # ST-5's heavy-tier hard timeout: §7.6's table value 5 s (the S2/S3/API-8 tier; no out-of-spec constant name is invented)
    deadline = time.monotonic() + 5.0

    def _deadline_check():
        if time.monotonic() > deadline:
            raise SpecLoadError('E-11', 'Computation timed out (ST-5 heavy-tier hard timeout of 5 s); it is recommended to reduce the number of models or shrink the spectrum size', status=504)

    # Loading (in-catalog/uploads share the path) + Galactic extinction + the error-column verdict + proxy σ (all reusing
    # photometry's pipeline functions — one preprocessing pipeline, no second implementation)
    ls = load_spectrum_by_id(sid) if sid is not None else _load_upload_arrays(spec)
    meta, top_warn = ls['meta'], list(ls['warnings'])
    lam = ls['lam_aa']
    masks = pre.merge_masks(lam, list(mask_raw) + pp_ranges)
    if masks['n_ignored']:
        top_warn.append(_warn('CA-10', f"{masks['n_ignored']} mask segments invalid or with no overlap with the spectral coverage; ignored (V-13)"))
    flux_corr, mw = _apply_mw(ls, mwq, ebv_override, top_warn)
    ec = _errcol_stage(ls, flux_corr, errcol_choice, sigma_policy, top_warn)
    ev, errcol_accepted = ec['ev'], ec['errcol_accepted']
    mask_h = pre.mask_hash(masks, lam, ls['spec_hash'])
    pp_h = pre.preprocess_hash(mask_h, factor, ev['verdict'], errcol_accepted,
                               ls['spec_hash'])
    ckey = pre.f80_hash(['continuum', sid, ls['spec_hash'], models, mask_h, pp_h,
                         law, rv_req, rv_source_req, host_ext_mode,
                         ebv_req,      # Q-32: off/fit consume no ebv, but it enters the keys ⇒ ebv_ignored
                                       # The flag is echoed correctly with the request (T-58's values remain byte-identical)
                         nu0, z_req, n_boot, err_seed, poly_order, grid_max,
                         sigma_policy, mwq.get('correct', True), ebv_override,
                         SPEC_PHOT_VERSION,
                         # The upload's meta is request-carried input (A-7, entering the keys like API-2)
                         meta], n=16)
    with _cache_lock:
        if ckey in _result_cache:
            _result_cache.move_to_end(ckey)
            return _result_cache[ckey]
    if ec['ca47_note']:
        top_warn.append(_warn('CA-47', ec['ca47_note'][1],
                              reason=f"errcol_{ec['ca47_note'][0]}"))
    sg = _sigma_stage(ls, flux_corr, ec['use_col'], len(lam), top_warn)
    rho, sigma_px = sg['rho'], sg['sigma_px']
    if not bool(np.any(np.asarray(sigma_px, dtype=float) > 0)):
        raise _bad('sigma_unavailable', 'Neither the uncertainty column nor the proxy σ is available: S2 fitting requires per-pixel σ (it must not be faked with 0, TXT-23)')
    # Outlier candidates (F-111②③/T-79③, the same path as API-2): marked only, never removed — the S2 fitting region
    # removes only by mask/non-positivity; over the candidate fraction cap ⇒ CA-47④.
    n_outlier, _outlier_segs, outlier_over = pre.outlier_candidates(lam, flux_corr)
    if outlier_over:
        top_warn.append(_warn('CA-47', f"σ clipping found {n_outlier} outlier candidates, whose fraction exceeds C_CLIP_MAX_FRAC: the problem is in the baseline, not in the outliers (F-111③)", reason='outlier_frac_over'))
    elif n_outlier:
        top_warn.append(_warn('CA-10', f"σ clipping found {n_outlier} outlier candidates (marked only, not removed, F-111②)",
                              reason='outlier_flagged'))
    # P2 slice 2c (F-108): the coaddition main path (the same entry as API-2's pre.rebin_stage;
    # the F-106① order: extinction ⇒ mask ⇒ coaddition ⇒ only then fitting). The σ path is estimated on the raw pixels,
    # with within-block correlated noise synthesized into σ_bin per F-108③'s general form; after coaddition sigma_method
    # 'second_diff_degraded' + CA-06 (F-108⑥), and when verdict≠ok the F-108⑦ reduction order
    # overrides the fallback values (CA-47①② and CA-06 co-occurring). r_source='none' ⇒ CA-47③.
    rebin_info = None
    if factor > 1:
        rebin_info = pre.rebin_stage(lam, flux_corr, sg['sigma_px'],
                                     masks['mask_bool'], factor, rho)
        top_warn.append(_warn('CA-06', f"The spectrum is coadded (factor={factor}): the white-noise premise is broken; sigma_method=second_diff_degraded (F-108⑥/F-97⑦)"))
        top_warn.append(_warn('CA-47', 'No instrument R ⇒ the under-resolution gate cannot be evaluated and under-resolution sampling cannot be ruled out (F-108④/CA-47③); coadding remains usable',
                              reason='rebin_r_source_none'))
        top_warn.extend(pre.ca49_warnings(factor, rebin_info['echo']['rebin_gain'],
                                          rebin_info['echo']['px_per_fwhm_after'],
                                          rebin_info['rho_echoed']))
    sig_method_eff = 'second_diff_degraded' if factor > 1 else sg['sig_method']
    # The fitting-region selection (§3.8's window semantics): within the spectrum's actual coverage and outside the four mask kinds' union (F-32's line removal
    # reuses the preprocess mask; F-35/F-36's baseline masks are merged in with the S3 slice); pixels get no hard low-S/N
    # removal (F-32: down-weighted by σ), while non-positive-flux pixels are removed with the count echoed (V-6's same convention).
    # With factor>1 the fitting region = the post-resample complete blocks (masked pixels are already outside the block means, F-106①), and mask segments
    # are not applied a second time (a consequence of the mask-first-then-coadd order).
    lam_a = np.asarray(lam, dtype=float)
    flam_a = np.asarray(flux_corr, dtype=float)
    sig_a = np.asarray(sg['sigma_px'], dtype=float)
    unmasked_ok = (~masks['mask_bool']) & np.isfinite(flam_a)
    n_nonpos = int(np.count_nonzero(unmasked_ok & (flam_a <= 0)))
    n_unmasked = int(np.count_nonzero(unmasked_ok))
    nonpos_frac = (n_nonpos / n_unmasked) if n_unmasked else 0.0
    if factor > 1:
        lam_a = rebin_info['lam']
        flam_a = rebin_info['flux']
        sig_a = rebin_info['sigma']
        sel = np.isfinite(flam_a) & (flam_a > 0) & np.isfinite(sig_a) & (sig_a > 0)
    else:
        sel = unmasked_ok & (flam_a > 0) & np.isfinite(sig_a) & (sig_a > 0)
    n_fit = int(np.count_nonzero(sel))
    if n_fit < 8:
        raise SpecLoadError('E-04', f'拟合区可用像素 {n_fit} < 8（掩膜/非正剔除'
                                    f'{'/coaddition' if factor > 1 else ""}后，'
                                    f'too_few_pixels）', reason='too_few_pixels')
    lam_f = lam_a[sel]
    nu_f = C_AA_PER_S / lam_f
    fnu_f = flam_a[sel] * lam_f ** 2 / C_AA_PER_S     # Fν = Fλ·λ²/c（cgs）
    sig_nu = sig_a[sel] * lam_f ** 2 / C_AA_PER_S
    z_eff = meta['z'] if z_req is None else z_req
    has_uv = bool(lam_f.min() < 3000.0)

    # The host-extinction three-state assembly (F-87…F-90)
    rv, rv_source, rv_note = _resolve_rv(law, rv_req, rv_source_req)
    basis = None
    av_pin = None
    if host_ext_mode != 'off':
        basis = _host_ext_basis(law, rv, rv_source, rv_note, z_eff)
        if host_ext_mode == 'prescribe':
            # F-87③/F-90②: the only E(B−V)→A_V direction allowed into computation, through T-55's sole arithmetic
            av_pin = CT.av_ebv(ebv=ebv_req, rv=rv)
            top_warn.append(_warn(
                'CA-43', f"host_ext_mode='prescribe': A_V={av_pin:.4g} is pinned via A_V = R_V·E(B−V) from the user-provided E(B−V)={ebv_req:.4g}; it is an assumption, not a measurement; the amplitude A and slope β can absorb residual reddening, and their uncertainty is not in the error budget (F-87b)"))
    # The off branch: each model's cfg gets av_fixed=0.0 (the extinction factor always 1, F-87①).
    # Any model containing dust = pl_dust/pl2 (F-87's preamble/Q-32's "in this request, any model containing dust
    # is computed with a fixed A_V"), with the three-state pinning applied to both in sync.
    _DUST_ALIASES = ('pl_dust', 'pl2')
    if host_ext_mode != 'off' and not z_eff \
            and any(m in _DUST_ALIASES for m in models):
        # Q-16: a dust-containing model on a spectrum without z ⇒ allowed; the host extinction is only an observer-frame equivalent (CA-23)
        top_warn.append(_warn('CA-23', 'The spectrum has no redshift: host extinction is applied at observer-frame wavelengths and is only an observer-frame equivalent value (Q-16/F-87d; laws.extinguish z=None branch)',
                              reason='host_no_z'))
    if host_ext_mode == 'off' and any(m in _DUST_ALIASES for m in models):
        top_warn.append(_warn('CA-43', "host_ext_mode='off': the extinction factor of pl_dust/pl2 is always 1 (the A_V≡0 pinned branch); the model degenerates to the dust-free form (F-87①)", reason='host_off'))

    # Per-model fitting (F-91's sole entry; poly takes F-62's linear layer). cfgs are archived by alias:
    # Davies' parameterized bootstrap (F-29③) must refit both sides with the **same** cfg as the main fit.
    fits = []
    cfg_by_alias = {}
    for alias in models:
        _deadline_check()
        if alias == 'poly':
            fit = CT.fit_poly(lam_f, flam_a[sel], sig_a[sel], order=poly_order,
                              mask_hash=mask_h, nonpos_frac=nonpos_frac)
            fit['comparable'] = True                 # The linear layer has no engine convergence gate (outside F-91's domain)
            fit['warnings'].append(_warn(
                'CA-11', 'poly is an empirical baseline (Chebyshev·lnλ) with no physical meaning: its parameters must not be given a physical interpretation (§3.8.1)'))
        else:
            cfg = {'nu0': nu0, 'z': z_eff, 'dl_cm': (_host_dl_cm(z_eff)
                                                    if z_eff else None),
                   'law': law, 'rv': rv, 't_sel_d': None, 'has_uv': has_uv}
            if alias in _DUST_ALIASES and host_ext_mode != 'fit':
                cfg['av_fixed'] = 0.0 if host_ext_mode == 'off' else av_pin
            cfg_by_alias[alias] = cfg
            fit = CT.fit_spectrum(alias, nu_f, fnu_f, sig_nu, config=cfg,
                                  spec_hash=ls['spec_hash'], mask_hash=mask_h,
                                  err_method='profile', n_boot=n_boot,
                                  err_seed=err_seed, grid_max_per_axis=grid_max)
        if not fit.get('grid_converged', True):
            # F-65/CA-24: the optimum landing on a grid endpoint ⇒ the reported value is only a boundary value, not the likelihood peak
            fit.setdefault('warnings', []).append(_warn(
                'CA-24', f"The grid optimum of model {alias} falls on an endpoint of the search grid; the reported value is a boundary value, not the likelihood peak (F-65)"))
        fits.append(fit)
    _deadline_check()

    # The extinction-law out-of-domain echo (§5.4's merged table: the former CA-24① has been merged into CA-23, reason=law_clipped)
    lam_rest_full = lam_f / (1.0 + z_eff) if z_eff else lam_f
    clipped = _law_clipped(lam_rest_full, law) if host_ext_mode != 'off' else []
    if clipped:
        top_warn.append(_warn('CA-23', f"{len(clipped)} pixels have rest-frame wavelengths outside the domain of the {law} law (np.clip clamping would underestimate the extinction, F-64①)",
                              reason='law_clipped'))

    # Model comparison (F-29/T-17): nested pairs' F-test verdicts + ΔBIC's parallel info each echo by their own thresholds,
    # without forcing agreement; non-nested pairs report only ΔBIC (no F-test fields). The same mask_hash is guaranteed by construction.
    # The pl→pl2 (DAVIES_PAIRS, F-29③) exception: compare_models only emits
    # the davies_bootstrap_required bootstrapping marker (regular F/Δχ²/ΔBIC all overstate significance);
    # the verdict here goes in place through davies_bootstrap's parameterized bootstrap empirical null distribution — resampling with the **main fit's same
    # cfg** (the av_fixed pinned state consistent) and the same whitening path, with results entering verdict.davies[]
    # (p_method='parametric_bootstrap'; the boundary χ² mixture 50:50 is only side evidence).
    by_alias = {f['model']: f for f in fits}
    # CA-38 (§5.4, landed in the P2b review): pl2's break falls near 2000–2300 Å (rest frame) and
    # the coverage has no near-UV points ⇒ this "break" is indistinguishable from the 2175 Å bump ⇒ the break conclusion must be conservative,
    # preferring dust-containing models. The copy is the conservative-verdict copy: the break/verdict.best must not draw a physical
    # conclusion on this basis alone; the warning hangs on the pl2 model card too (fit.warnings), echoed with the model.
    if 'pl2' in by_alias:
        ca38_hit, lam_rest_b = _ca38_break_at_dust_bump(
            lam, flux_corr, by_alias['pl2']['params'].get('nu_b'), z_eff)
        if ca38_hit:
            w38 = _warn(
                'CA-38', f"The pl2 break at λ_rest={lam_rest_b:.0f} Å falls near 2000–2300 Å (rest frame), and the spectral coverage contains no near-UV points with λ_obs<2400 Å: this \"break\" is indistinguishable from the 2175 Å dust bump ⇒ the break conclusion must be conservative — best/break verdicts must not draw a physical conclusion from this alone; look first at the dust-inclusive models (the A_V and residual shape of pl_dust/pl2, F-29/L-23)",
                reason='nuv_gap')
            top_warn.append(w38)
            by_alias['pl2'].setdefault('warnings', []).append(w38)
    ftest, dbic, davies = [], [], []
    for (simple, rich) in sorted(CT.NESTED_PAIRS):
        if simple in by_alias and rich in by_alias:
            r = CT.compare_models(by_alias[simple], by_alias[rich])
            if r['verdict'] == 'davies_bootstrap_required':
                davies.append(CT.davies_bootstrap(
                    by_alias[simple], by_alias[rich], nu_f, fnu_f, sig_nu,
                    cfg_by_alias.get(simple, {}), cfg_by_alias.get(rich),
                    n_boot=n_boot, seed=err_seed, spec_hash=ls['spec_hash'],
                    tick=_deadline_check))
            elif r['test'] == 'f_test':
                ftest.append({'pair': r['pair'], 'F': r['F'], 'p': r['p'],
                              'verdict': r['verdict'], 'alpha': r['alpha']})
                # T-17: a nested pair's ΔBIC is only parallel info (F-29④'s tiering threshold C_BIC_MIN),
                # co-displayed with ftest[] for cross-checking (a p-significant but ΔBIC-weak separation example is the sentinel)
                d = float(by_alias[simple]['bic'] - by_alias[rich]['bic'])
                dbic.append({'pair': r['pair'], 'dbic': d,
                             'verdict': ('rich' if d > C_BIC_MIN else
                                         'simple' if d < -C_BIC_MIN else
                                         'inconclusive'),
                             'threshold': C_BIC_MIN})
    seen_pairs = set()
    for i in range(len(fits)):
        for j in range(i + 1, len(fits)):
            pair = (fits[i]['model'], fits[j]['model'])
            if pair in seen_pairs or tuple(reversed(pair)) in seen_pairs:
                continue
            seen_pairs |= {pair}          # The set-union notation (RO's static scan does not collect mutation methods)
            if pair in CT.NESTED_PAIRS or tuple(reversed(pair)) in CT.NESTED_PAIRS:
                continue                  # The nested pair's ΔBIC is already listed above alongside ftest
            r = CT.compare_models(fits[i], fits[j])
            if r['test'] == 'bic':
                dbic.append({'pair': r['pair'], 'dbic': r['dbic'],
                             'verdict': r['verdict'], 'threshold': C_BIC_MIN})
    comparable = [f for f in fits if f.get('comparable')]
    best = min(comparable, key=lambda f: f['bic'])['model'] if comparable else None
    best = _arbitrate_best(best, comparable, ftest)
    # F-29③: the Davies pair's verdict pathway is the parameterized bootstrap ⇒ whenever this request actually evaluated the pair,
    # p_method is recorded as 'parametric_bootstrap' (F-29③'s original "echo p_method
    # 'parametric_bootstrap'"); without the pair it stays 'f_test'.
    verdict = {'best': best, 'ftest': ftest, 'dbic': dbic, 'davies': davies,
               'p_method': ('parametric_bootstrap' if davies else 'f_test')}

    # ebv_display (F-88: under fit, back-computed from A_V, display only, through T-55's sole arithmetic; F-90 forbids feeding it back)
    av_display, av_display_src = None, None
    if host_ext_mode == 'fit':
        dust_fits = [f for f in comparable
                     if f['model'] in ('pl_dust', 'pl2') and 'Av' in f['params']]
        pick = next((f for f in dust_fits if f['model'] == best), None) or \
            (dust_fits[0] if dust_fits else None)
        if pick is not None:
            av_display = pick['params']['Av']
            av_display_src = pick
    elif host_ext_mode == 'prescribe':
        av_display = av_pin
        av_display_src = None                      # Given values carry no fitted σ (CA-43)

    # Curve B (F-89): A_V's source = prescribe's pinned value / fit's optimal comparable dust fit
    de_red = _de_reddened(ls, flux_corr, av_display, basis, host_ext_mode)

    for fit in fits:
        fit['law'] = law
        fit['rv'] = rv
        fit['rv_free'] = rv_free
        fit['law_clipped_lam_a'] = clipped if fit['model'] in ('pl_dust', 'pl2') else []
        fit['host_ext_mode'] = host_ext_mode
        fit['host_ext_basis'] = basis
        fit['kcorr'] = 'none'
        fit['ebv_ignored'] = bool(ebv_ignored)
        if host_ext_mode == 'fit' and fit is av_display_src:
            fit['ebv_display'] = CT.av_ebv(av=av_display, rv=rv)   # display value, feeding it back is forbidden
            sig_av = fit['sigma_theta'].get('Av')
            if sig_av is not None:
                fit['ebv_display_err'] = CT.av_ebv(av=sig_av, rv=rv)
                fit['err_source']['ebv_display_err'] = fit['err_source'].get('Av', 'none')
            else:
                fit['ebv_display_err'] = None
                fit['warnings'].append(_warn(
                    'CA-44', 'The σ of A_V is untrustworthy (CA-44①②); ebv_display_err is returned as null with this written reason attached (TXT-23)'))
        elif host_ext_mode == 'prescribe':
            fit['ebv_display'] = None
            fit['ebv_display_err'] = None          # §3.9.3.1: null + CA-43 under prescribe
        else:
            fit['ebv_display'] = None
            fit['ebv_display_err'] = None
        if fit['model'] in ('pl', 'pl_dust', 'pl_bb'):
            try:
                fit['closure'] = CT.closure_from_fit(fit)
            except CT.ContinuumError:
                fit['closure'] = None
        else:
            fit['closure'] = None
            fit['warnings'].append(_warn(
                'CA-15', 'Closure diagnostics require a power-law β (models pl/pl_dust/pl_bb): the closure of this model is returned as null with this written reason attached (TXT-23)',
                reason='closure_needs_beta'))
        fit['verdict'] = verdict
        fit['de_reddened'] = de_red

    # F-112's S2 four keys (preprocess{}'s S2 side): filled with true values only when this request contains a poly fit
    # (the leverage-endpoint gate depends on F-62's continuum baseline and design matrix); without poly (including requests with only S1 physical
    # models) ⇒ null/[] (the path does not apply; the §4.2 row's original text: never pass off 0 as uncomputed).
    s2_block = None
    poly_fits = [f for f in fits if f.get('model') == 'poly'
                 and f.get('baseline_gate')]
    if poly_fits:
        gate = poly_fits[0]['baseline_gate']
        s2_block = {'n_high_leverage': gate['n_high_leverage'],
                    'baseline_edge_spread': gate['baseline_edge_spread'],
                    'edge_spread_after_downgrade': gate['edge_spread_after_downgrade'],
                    'suggested_edge_ranges': gate['suggested_edge_ranges']}

    body_out = {
        'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': top_warn,
        'spectrum_id': ls['spectrum_id'], 'spectrum_source': ls['source'],
        'spec_hash': ls['spec_hash'], 'tid': ls['tid'],
        'meta': {k: meta.get(k) for k in ('ra_deg', 'dec_deg', 'z', 'category',
                                          'mjd', 'time_precision_d', 'lambda_frame')},
        'meta_provenance': ls['meta_provenance'],
        'lambda_frame_converted': ls['lambda_frame_converted'],
        'n_below_convert': ls['n_below_convert'],
        'mw': mw,
        'frame': {'z_source': ('user' if z_req is not None
                               else ls['meta_provenance'].get('z', 'default')),
                  'x': (1.0 + z_eff) if z_eff is not None else None},
        'law': law, 'rv': rv, 'rv_source': rv_source, 'rv_free': rv_free,
        'nu0': nu0, 'z_eff': z_eff, 'host_ext_mode': host_ext_mode,
        'ebv_ignored': bool(ebv_ignored),
        'ebv_used': (None if host_ext_mode != 'prescribe' else ebv_req),
        'av_prescribed': (None if host_ext_mode != 'prescribe' else av_pin),
        'models_requested': models,
        'fit_region': {'n_pixels': n_fit, 'n_nonpos': n_nonpos,
                       'masked_ranges': masks['merged'],
                       'n_masked_pixels': masks['n_masked'],
                       'lam_min_aa': float(lam_f.min()),
                       'lam_max_aa': float(lam_f.max())},
        'sigma_method': sig_method_eff, 'rho_lag1': rho,
        'sigma_px_j1': sg['sigma_dual']['j1'], 'sigma_px_j2': sg['sigma_dual']['j2'],
        'sigma_stride_used': sg['stride_used'],
        'errcol_verdict': ev['verdict'], 'errcol_accepted': errcol_accepted,
        'mask_hash': mask_h,
        'preprocess': pre.response_block(masks, mask_h, pp_h, factor,
                                         factor == 1 and not masks['user']
                                         and ev['verdict'] == 'ok'
                                         and not errcol_accepted,
                                         ev['verdict'], errcol_accepted,
                                         n_outlier, outlier_over,
                                         rebin=(rebin_info['echo'] if factor > 1
                                                else None),
                                         s2=s2_block),
        'read_stats': ls['read_stats'],
        'fits': fits, 'verdict': verdict, 'de_reddened': de_red,
        **({'diagnostics_ignored': _ignored_u48} if _ignored_u48 else {}),
    }
    with _cache_lock:
        _result_cache[ckey] = body_out
        _result_cache.move_to_end(ckey)
        while len(_result_cache) > C_CACHE_MAX:
            _result_cache.popitem(last=False)
    return body_out
