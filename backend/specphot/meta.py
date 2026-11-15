'specphot.meta — API-1 (first-screen meta) / API-5 (curve point sets) / API-6 (health) / API-8 (E(B−V) lookup by coordinates). API-4\'s not-yet-due placeholder was removed with P3 slice 2 (the real implementation moved to lines_api.py\'s POST /line; API-2=photometry.py and API-3=continuum_api.py follow the same precedent). In-catalog spectrum loading goes through reader.load_catalog_spectrum: this file is only responsible for assembling "Spectrum record + file" into a payload equivalent to the host\'s GET /api/spectra/<id> (string-row cleaning + wavconvert.to_vacuum_points to vacuum, using only the host\'s public functions), always with short DB sessions (the ST-1 discipline).'
import json
import os
import time

from flask import jsonify, request

from app import get_session
from models import Spectrum, FilterDef, Lightcurve, Transient
import coords
import extinction
import wavconvert

from . import (specphot_bp, SPEC_PHOT_VERSION, _compute_gate, _err,
               _load_error_response, probe_deps, gate_status, cache_stats)
from . import registry
from .reader import load_catalog_spectrum, SpecLoadError

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPECTRA_DIR_PREFIX = os.path.join(PROJECT_ROOT, 'catadata', 'spectra') + os.sep


# The in-catalog spectrum payload assembly (equivalent to the host routes/spectra.py's GET path)

def _read_spectrum_payload(rec):
    "Spectrum record → {'meta': rec.to_dict(), 'data': <清洗+转真空后的文件 JSON>}. The same two steps as the host's GET: ① float() cleaning of data rows (the same convention as _coerce_spec_data; the n_dropped count is not re-tallied here — reader's V-3 count targets raw rows, and the GET path is already cleaned); ② wavconvert.to_vacuum_points converts to vacuum per wavelength_type (the sole conversion point of F-79①)."
    path = os.path.normpath(os.path.join(PROJECT_ROOT, rec.file_path))
    if not path.startswith(SPECTRA_DIR_PREFIX) or not os.path.exists(path):
        raise SpecLoadError('E-01', f"Spectrum file missing: {rec.file_path}", status=404)
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    for obj in data.values():
        sp = obj.get('spectra') if isinstance(obj, dict) else None
        if not sp or 'data' not in sp:
            continue
        rows = []
        for d in sp['data']:
            try:
                row = [float(d[0]), float(d[1])]
                if len(d) > 2 and d[2] not in (None, ''):
                    row.append(float(d[2]))
                rows.append(row)
            except (TypeError, ValueError, IndexError):
                continue
        sp['data'], _ = wavconvert.to_vacuum_points(
            rows, rec.wavelength_type, sp.get('u_wavelengths'))
    return {'meta': rec.to_dict(), 'data': data}


def load_spectrum_by_id(spectrum_id):
    'In-catalog spectrum → LoadedSpectrum (with the source record); missing/unreadable ⇒ SpecLoadError(E-01).'
    sess = get_session()
    try:
        rec = sess.query(Spectrum).filter(Spectrum.id == spectrum_id).first()
        if rec is None:
            raise SpecLoadError('E-01', f"Spectrum {spectrum_id} does not exist", status=404)
        t = sess.query(Transient).filter(Transient.id == rec.transient_id).first()
        source_record = None
        if t is not None:
            source_record = {'tid': t.id, 'ra': t.ra, 'dec': t.dec,
                             'redshift': t.redshift}
    finally:
        sess.close()
    payload = _read_spectrum_payload(rec)
    return load_catalog_spectrum(payload, source_record=source_record)


# API-1: the first-screen meta

def _bands_payload():
    'All bands + curve registration conventions (DB short session; curve_kind goes through the code-side registry, M-1).'
    sess = get_session()
    try:
        rows = sess.query(FilterDef).order_by(FilterDef.wavelength).all()
        items = []
        for r in rows:
            tr = (r.extra_data or {}).get('transmission') or {}
            has_curve = bool(tr.get('wl') and tr.get('tr'))
            items.append({
                'id': r.id, 'wavelength': r.wavelength, 'filter_type': r.filter_type,
                'vega2ab': r.vega2ab, 'gext_coeff': r.gext_coeff,
                'description': r.description, 'has_curve': has_curve,
                'curve_kind': registry.curve_kind(r.id) if has_curve else None,
                'source_note': registry.source_note(r.id) if has_curve else None,
            })
    finally:
        sess.close()
    coverage = {
        'n_bands': len(items),
        'n_with_curve': sum(1 for b in items if b['has_curve']),
        'n_registered': len(registry.CURVE_REGISTRY),
        'unregistered_with_curve': [b['id'] for b in items
                                    if b['has_curve'] and b['curve_kind'] is None],
        'registry_fingerprint': registry.registry_fingerprint(),
    }
    return items, coverage


def _n_catalog_anchors(transient_id):
    "The number of pairable anchors (anchor_origin='catalog'): non-upper-limit, non-discarded magnitude points within the bands of this source that have curves. F-24's time pairing is refined by the photometry slice; this only gives the first-screen count."
    if not transient_id:
        return 0
    sess = get_session()
    try:
        return (sess.query(Lightcurve)
                .filter(Lightcurve.transient_id == transient_id,
                        Lightcurve.flux_density_unit == 'mag',
                        Lightcurve.discard.is_(False),
                        Lightcurve.upperlimit.is_(False),
                        Lightcurve.band.in_(registry.registered_filter_ids()))
                .count())
    finally:
        sess.close()


@specphot_bp.route('/meta', methods=['GET'])
def meta():
    'API-1: available bands + curve_coverage + registry version; with spectrum_id, the spectrum-level conventions are appended.'
    bands, coverage = _bands_payload()
    body = {'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': [],
            'bands': bands, 'curve_coverage': coverage,
            'requires_spectrum': True, 'spectrum': None}
    sid = request.args.get('spectrum_id', type=int)
    if sid is None:
        return jsonify(body)
    try:
        ls = load_spectrum_by_id(sid)
    except SpecLoadError as e:
        return _load_error_response(e)
    body['requires_spectrum'] = False
    body['warnings'] = ls['warnings']
    body['spectrum'] = {
        'spectrum_id': sid, 'tid': ls['tid'], 'spec_hash': ls['spec_hash'],
        'lambda_frame': ls['meta']['lambda_frame'],
        'lambda_frame_converted': ls['lambda_frame_converted'],
        'flux_median_cgs': ls['flux_median_cgs'],
        'flux_type': ls['meta']['flux_type'], 'u_fluxes': ls['meta']['u_fluxes'],
        'n_points': ls['read_stats']['n_points'],
        'read_stats': ls['read_stats'],
        'meta': ls['meta'], 'meta_provenance': ls['meta_provenance'],
        'n_catalog_anchors': _n_catalog_anchors(ls['tid']),
    }
    return jsonify(body)


# API-5: curve point sets + the registration convention

@specphot_bp.route('/curve/<filter_id>', methods=['GET'])
def curve(filter_id):
    sess = get_session()
    try:
        rec = sess.query(FilterDef).filter(FilterDef.id == filter_id).first()
        tr = ((rec.extra_data or {}).get('transmission') or {}) if rec else {}
        wl, t = tr.get('wl'), tr.get('tr')
        wavelength = rec.wavelength if rec else None
    finally:
        sess.close()
    if rec is None:
        return _err('bad_request_state', f"Unknown band: {filter_id}",
                    400, reason='curve_invalid')
    if not wl or not t:
        return _err('band_unusable',
                    f"Band {filter_id} has no transmission curve (this band goes through the E-04/mono path)",
                    400, reason='curve_missing')
    return jsonify({'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': [],
                    'filter_id': filter_id, 'wavelength': wavelength,
                    'curve_kind': registry.curve_kind(filter_id),
                    'source_note': registry.source_note(filter_id),
                    'n_points': len(wl), 'lam_aa': wl, 't': t})


# ─── API-6：health ─────────────────────────────────────────────────────

@specphot_bp.route('/health', methods=['GET'])
def health():
    return jsonify({'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': [],
                    'deps': probe_deps(), 'gate': gate_status(),
                    'cache': cache_stats()})


# API-8: E(B−V) lookup by coordinates (A-8: the site's first coordinate-based extinction endpoint)

@specphot_bp.route('/ebv', methods=['POST'])
def ebv():
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return _err('bad_request_state', 'The request body should be a JSON object',
                    400, reason='bad_coordinates')
    try:
        ra = coords.parse_ra(body.get('ra'))
        dec = coords.parse_dec(body.get('dec'))
    except (ValueError, TypeError):
        ra = dec = None
    if ra is None or dec is None:
        return _err('bad_request_state',
                    'Coordinates cannot be parsed (examples: ra="12:34:56.7", dec="-05:06:07", or decimal degrees ra=188.7362, dec=-5.102)',
                    400, reason='bad_coordinates')

    # ST-15: the first call triggers the dust map's lazy loading (a cold start can take seconds; echoed only, never interrupting);
    # load failure/map unavailable ⇒ 200 + available=false + CA-23, never 500, never retried (A-8/ST-11)
    was_cold = extinction._csfd_query is None and extinction._import_error is None
    t0 = time.perf_counter()
    try:
        st = extinction.status()
        if not st['available']:
            raise _DustUnavailable(st.get('error'))
        value = extinction.get_ebv(ra, dec)
    except Exception as e:  # noqa: BLE001 - load/query failures always degrade, never leaking a traceback
        err_msg = e.msg if isinstance(e, _DustUnavailable) else type(e).__name__
        return jsonify({'spec_phot_version': SPEC_PHOT_VERSION,
                        'available': False, 'ebv': None, 'rv': 3.1, 'law': 'P92',
                        'alambda_ref': None, 'cold_start_ms': 0,
                        'detail': err_msg,
                        'warnings': [{'code': 'CA-23',
                                      'message': f"Dust map unavailable ({err_msg}); Galactic extinction can only be reported as uncorrected"}]})
    cold_ms = int((time.perf_counter() - t0) * 1000) if was_cold else 0

    # alambda_ref: the V band's A_λ = E(B−V) × k(λ_V), with k through the host's dust_coeff (P92)
    alambda_ref = None
    sess = get_session()
    try:
        vband = sess.query(FilterDef).filter(FilterDef.id == 'V').first()
        v_wl = vband.wavelength if vband else None
    finally:
        sess.close()
    if v_wl:
        k_v = extinction.dust_coeff(v_wl)
        if k_v:
            alambda_ref = {'V': round(value * k_v, 3)}
    return jsonify({'spec_phot_version': SPEC_PHOT_VERSION, 'warnings': [],
                    'available': True, 'ebv': round(value, 4), 'rv': 3.1, 'law': 'P92',
                    'alambda_ref': alambda_ref, 'cold_start_ms': cold_ms})


class _DustUnavailable(Exception):
    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg or 'unknown'
