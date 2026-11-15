'specphot — the backend package of the "spectrum × filter" tool (#/tools/specphot). The design authority: `Workplace_Agent/AJST-enrich/spec_x_filter_fuction_design_review/02_精简版_核心规格.md` (clause IDs: F-*/V-*/C_* etc.). This package is read-only end to end: it never writes the database and never persists uploads to disk. This file lands 02 §6.1: the specphot_bp blueprint + the version stamp + the computation gate (ST-1/ST-12) + dependency-availability probing (API-6 / ST-14) + the result-cache skeleton (ST-3) + the unified error outlet (A-3/A-5). Mounting in app.py = 2 lines (import + register_blueprint, url_prefix=\'/api/specphot\', A-2). The routes live in the modules (meta.py: API-1/5/6/8; upload.py: API-7; photometry.py: API-2; continuum_api.py: API-3; lines_api.py: API-4, P3 slice 2), imported at the end of this file to trigger the decorator registration.'
import threading
from collections import OrderedDict

from flask import Blueprint, jsonify

from .constants import C_SPEC_PHOT_VERSION, C_CACHE_MAX

specphot_bp = Blueprint('specphot', __name__)

SPEC_PHOT_VERSION = C_SPEC_PHOT_VERSION

# ST-1 / ST-12: an in-process computation gate, acquired non-blockingly; upload parsing (API-7) and the computation endpoints
# (API-2/3/4, landing with the phases) share the same semaphore, with E-12 (429) immediately when unavailable
_compute_gate = threading.BoundedSemaphore(1)

# ST-14: dependency availability is probed once when first needed (a delayed in-function import + a double-checked lock),
# with the result consumed by API-6's deps{} and M-7's self-check; per-request try/except probing is forbidden
_deps = {}
_deps_lock = threading.Lock()

# ST-3 / A-4: the result cache (LRU, capped at C_CACHE_MAX). Keys contain spec_hash and the request digest,
# caching only results that are cheap to recompute; no server session state is included (A-7).
# The computation endpoints land with the phases; this phase has only health echoing the entry count.
_result_cache = OrderedDict()
_cache_lock = threading.Lock()


def probe_deps():
    'deps{astropy, dust_extinction, dustmaps} availability (probed once, then cached).'
    if _deps:
        return dict(_deps)
    with _deps_lock:
        if not _deps:
            for mod in ('astropy', 'dust_extinction', 'dustmaps'):
                try:
                    __import__(mod)
                    _deps[mod] = True
                except Exception:  # noqa: BLE001 - a missing package means unavailable, not classified
                    _deps[mod] = False
    return dict(_deps)


def gate_status():
    'Gate slack (a non-blocking try-acquire-then-release; does not change the gate state).'
    free = _compute_gate.acquire(blocking=False)
    if free:
        _compute_gate.release()
    return {'free': 1 if free else 0, 'max': 1}


def cache_stats():
    with _cache_lock:
        return {'entries': len(_result_cache), 'max': C_CACHE_MAX}


# The unified error outlet (A-3: the host has no 501/504 handlers, so always jsonify explicitly;
# A-5: error responses also carry spec_phot_version and warnings[])

def _err(code, message, http=400, reason=None, **extra):
    body = {'error': message, 'code': code,
            'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': []}
    if reason is not None:
        body['reason'] = reason
    body.update(extra)
    return jsonify(body), http


# reader/fluxcal's SpecLoadError → §5.3's online code/HTTP/reason mapping
_WIRE_CODE = {
    'E-01': 'spectrum_not_found',
    'E-02': 'wavelength_not_sorted',
    'E-03': 'not_absolute_flux',
    'E-04': 'band_unusable',
    'E-07': 'input_over_limit',
    'E-08': 'vega_or_st_unavailable',
    'E-10': 'anchor_unavailable',
    'E-11': 'compute_timeout',
    'E-13': 'feature_disabled',
    'E-14': 'bad_request_state',
}
_HTTP_CODE = {'E-01': 404, 'E-10': 409, 'E-11': 504, 'E-13': 501}   # The rest default to 400 (E-07 subdivided per the table below)
_E07_413_REASONS = {'too_many_points', 'body_too_big'}   # §5.3's E-07: these two are 413, the rest 400
_REASON_MAP = {
    # reader's internal reasons → §5.3/Q-*'s online reasons (unmapped ones pass through as-is)
    'empty': 'upload_unparseable',
    'bad_row': 'upload_unparseable',
    'ragged_columns': 'upload_unparseable',          # With first_bad_line attached (E-22's reserved field)
    'wavelength_out_of_range': 'upload_unparseable',
    'bad_wavelength_unit': 'wavelength_unit_suspect',
    'unsupported_format': 'upload_format_unsupported',
    # F-76 P2+ (FITS/ECSV): corrupted-carrier kinds go to upload_unparseable; format-gate kinds like
    # upload_format_unsupported；ambiguous_hdu/ambiguous_columns/missing_column/
    # bad_hdu/no_lambda_axis/nonlinear_wcs pass through as-is — they are the actionable exits of
    # please specify the extension/column names (T-81②), echoing the candidate list from details.
    'bad_base64': 'upload_unparseable',
    'missing_content_b64': 'upload_unparseable',
    'bad_fits': 'upload_unparseable',
    'bad_ecsv': 'upload_unparseable',
    'no_data_hdu': 'upload_unparseable',
    'unsupported_fits_shape': 'upload_unparseable',
}


def _load_error_response(e):
    'SpecLoadError → online error response (the merged code + reason closed set of §5.3).'
    wire = _WIRE_CODE.get(e.code, 'bad_request_state')
    reason = _REASON_MAP.get(e.reason, e.reason)
    if e.code == 'E-07':
        http = 413 if reason in _E07_413_REASONS else 400
    else:
        http = _HTTP_CODE.get(e.code, 400)
    return _err(wire, str(e), http, reason=reason, **(e.details or {}))


# Trigger each module's @specphot_bp.route registration (placed at the end to avoid circular imports)
from . import meta as _meta_routes        # noqa: E402,F401  API-1/5/6/8
from . import photometry as _photometry_routes  # noqa: E402,F401  API-2
from . import continuum_api as _continuum_routes  # noqa: E402,F401  API-3
from . import lines_api as _lines_routes  # noqa: E402,F401 API-4 (P3 slice 2)
from . import upload as _upload_routes    # noqa: E402,F401  API-7

# A-3: the host has no 501/504 handlers ⇒ this module's SpecLoadError (including ST-5 timeouts' E-11/504)
# is uniformly jsonify'd here as a backstop; views that already converted in place never reach this.
from .reader import SpecLoadError as _SpecLoadError   # noqa: E402


@specphot_bp.errorhandler(_SpecLoadError)
def _specload_error(e):
    return _load_error_response(e)

__all__ = ['specphot_bp', 'SPEC_PHOT_VERSION', 'probe_deps', 'gate_status',
           'cache_stats']
