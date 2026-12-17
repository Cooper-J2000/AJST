'STDWeb → AJST photometry ingest API. GET /api/ingest/resolve — resolve the target source (name/alias exact + coordinate cone, query only, never create). POST /api/ingest/photometry — upload photometric points (auth → resolve source → map → dedupe → single-transaction ingest → extinction recompute). Auth: coexists with the existing session authentication; this module only accepts `Authorization: Bearer <AJST_INGEST_TOKEN>`. Design goal: seamless connection with the STDpipe/STDweb photometry pipeline (configuring the upload endpoint on the STDweb side suffices); agents may also assist the integration following the interface conventions in this file.'
import hmac
import math
from datetime import datetime
from functools import wraps

from flask import Blueprint, current_app, request, jsonify

from app import get_session
from models import Transient, Lightcurve, FilterDef
from routes.lightcurves import _apply_lc_fields, _lc_exact_key
import extinction

ingest_bp = Blueprint('ingest', __name__)


def _ingest_action(bucket, lc):
    if any(_lc_exact_key(old) == _lc_exact_key(lc) for old in bucket):
        return 'skip'
    if any(old.mjd == lc.mjd for old in bucket):
        return 'conflict'
    return 'insert'


def ang_dist(ra1, dec1, ra2, dec2):
    'Angular distance (degrees, small-angle approximation)'
    d = math.radians((dec1 + dec2) / 2)
    return math.hypot((ra1 - ra2) * math.cos(d), dec1 - dec2)


# Bearer token authentication
def require_ingest_token(f):
    'ingest-specific: constant-time Bearer token comparison. AJST_INGEST_TOKEN unconfigured → 503; token missing/mismatched → 401.'
    @wraps(f)
    def decorated(*args, **kwargs):
        token = current_app.config.get('AJST_INGEST_TOKEN')
        if not token:
            return {'error': 'ingest API disabled'}, 503
        auth = request.headers.get('Authorization', '')
        parts = auth.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != 'bearer' \
                or not hmac.compare_digest(parts[1], token):
            return {'error': 'invalid ingest token'}, 401
        return f(*args, **kwargs)
    return decorated


# Source-matching helpers
def _name_match(t, name):
    'Exact name match against id or aliases (case-insensitive)'
    n = name.strip().lower()
    if not n:
        return False
    if (t.id or '').lower() == n:
        return True
    return any(str(a).lower() == n for a in (t.aliases or []))


def _distance_arcsec(ra, dec, t):
    "Angular distance to the source's coordinates (arcsec); None when either side lacks coordinates"
    if ra is None or dec is None or t.ra is None or t.dec is None:
        return None
    return ang_dist(ra, dec, t.ra, t.dec) * 3600.0


def _find_by_name(sess, name):
    # TODO(growth point): whole-table load with per-row matching should be pushed down to SQL once sources exceed ten thousand
    # (id ILIKE + aliases JSONB queries); acceptable at the current scale (hundreds of sources)
    return [t for t in sess.query(Transient).all() if _name_match(t, name)]


def _cone_search(sess, ra, dec, radius_arcsec):
    'Coordinate cone search (small-angle approximation, reuses ang_dist), returns [(transient, dist_arcsec)] ascending by distance'
    # TODO(growth point): ditto, once sources are many, do an SQL-side lat/lon box prefilter before the precise angular-distance computation
    hits = []
    for t in sess.query(Transient).all():
        d = _distance_arcsec(ra, dec, t)
        if d is not None and d <= radius_arcsec:
            hits.append((t, d))
    hits.sort(key=lambda x: x[1])
    return hits


def _candidate_dict(t, dist_arcsec=None):
    return {
        'id': t.id,
        'ra': t.ra,
        'dec': t.dec,
        't0': t.t0.isoformat() if t.t0 else None,
        'aliases': t.aliases or [],
        'distance_arcsec': dist_arcsec,
    }


@ingest_bp.route('/resolve', methods=['GET'])
@require_ingest_token
def resolve():
    'Resolve the target source: name/alias exact match + ra,dec,radius cone search. Query only, never create.'
    name = request.args.get('name', '').strip()
    try:
        ra = float(request.args.get('ra')) if request.args.get('ra') not in (None, '') else None
        dec = float(request.args.get('dec')) if request.args.get('dec') not in (None, '') else None
    except ValueError:
        return {'error': 'ra/dec must be numbers (degrees)'}, 400
    try:
        radius = float(request.args.get('radius', 5.0))
        if radius <= 0:
            raise ValueError
    except ValueError:
        return {'error': 'radius must be a positive number (arcsec)'}, 400
    if not name and (ra is None or dec is None):
        return {'error': 'provide name or ra,dec'}, 400

    sess = get_session()
    try:
        found = {}  # id -> (transient, distance_arcsec)
        if name:
            for t in _find_by_name(sess, name):
                found[t.id] = (t, _distance_arcsec(ra, dec, t))
        if ra is not None and dec is not None:
            for t, d in _cone_search(sess, ra, dec, radius):
                if t.id not in found:
                    found[t.id] = (t, d)
        candidates = sorted(
            (_candidate_dict(t, d) for t, d in found.values()),
            key=lambda c: (c['distance_arcsec'] is None, c['distance_arcsec']),
        )
        return jsonify({'candidates': candidates})
    finally:
        sess.close()


# Lenient band normalization
def _normalize_band(band, known_ids):
    'Lowercase normalization → query the filters table → common variants (strip uvot-/gaia:: prefixes, case-insensitive match). Returns (final band, warning or None); unmatched names are accepted as-is with only a warning, not blocking.'
    b = str(band).strip().lower()
    if not b:
        return b, None
    if b in known_ids:
        return b, None
    variants = [b]
    for prefix in ('gaia::', 'uvot-'):
        if b.startswith(prefix):
            variants.append(b[len(prefix):])
    lowered = {fid.lower(): fid for fid in known_ids}
    for v in variants:
        if v in lowered:
            return lowered[v], None
    return b, f"band '{b}' not in filters table"


def _parse_t0(value):
    'ISO string → naive UTC datetime; returns None when invalid'
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).replace(tzinfo=None)
    except ValueError:
        return None


@ingest_bp.route('/photometry', methods=['POST'])
@require_ingest_token
def photometry():
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return {'error': 'JSON body required'}, 400
    points = body.get('points')
    if not isinstance(points, list) or not points:
        return {'error': 'points must be a non-empty list'}, 400

    sess = get_session()
    try:
        # 1. Resolve the transient
        transient = None
        resolved_dist = None
        tid = (body.get('transient_id') or '').strip() if body.get('transient_id') else ''
        if tid:
            hits = _find_by_name(sess, tid)
            if hits:
                transient = hits[0]
                resolved_dist = _distance_arcsec(body.get('ra'), body.get('dec'), transient)
        else:
            ra, dec = body.get('ra'), body.get('dec')
            if ra is None or dec is None:
                return {'error': 'transient_id or ra,dec required'}, 400
            radius = float(body.get('resolve_radius', 5.0))
            hits = _cone_search(sess, float(ra), float(dec), radius)
            if hits:  # Multiple hits → take the nearest (_cone_search already sorts ascending by distance)
                transient, resolved_dist = hits[0]

        created_transient = False
        if transient is None:
            if not body.get('create_if_missing'):
                return {'error': 'transient not found'}, 404
            nt = body.get('new_transient') or {}
            nid = str(nt.get('id') or '').strip()
            if not nid:
                return {'error': 'new_transient.id is required and must be non-empty'}, 400
            if nt.get('ra') is None or nt.get('dec') is None or nt.get('t0') is None:
                return {'error': 'new_transient requires id, ra, dec, t0'}, 400
            t0 = _parse_t0(nt.get('t0'))
            if t0 is None:
                return {'error': 'new_transient.t0 is not a valid ISO datetime'}, 400
            if sess.query(Transient).filter(Transient.id == nid).first():
                return {'error': f'transient {nid} already exists'}, 400
            extra = dict(nt.get('extra_data') or {})
            extra['ingest_source'] = 'stdweb'
            transient = Transient(id=nid, ra=float(nt['ra']), dec=float(nt['dec']),
                                  t0=t0, aliases=list(nt.get('aliases') or []),
                                  extra_data=extra)
            sess.add(transient)
            extinction.refresh_ebv(transient)   # Coordinates created → compute the E(B-V) cache
            sess.flush()
            created_transient = True

        # 2. The t0 check (no implicit guessing)
        if transient.t0 is None:
            sess.rollback()
            return {'error': 'transient has no t0, cannot convert MJD'}, 422
        from astropy.time import Time
        t0_mjd = Time(transient.t0).mjd

        # 3. Process point by point (a single transaction; any point's validation failure rolls back the whole batch)
        known_ids = {r[0] for r in sess.query(FilterDef.id).all()}
        buckets = {}
        for lc in sess.query(Lightcurve).filter(
                Lightcurve.transient_id == transient.id).all():
            buckets.setdefault(lc.band, []).append(lc)

        inserted, skipped = [], 0
        warnings = []
        conflicts = []
        for i, p in enumerate(points):
            if not isinstance(p, dict):
                sess.rollback()
                return {'error': f'points[{i}] must be an object'}, 400
            try:
                mjd = float(p.get('mjd'))
                if not math.isfinite(mjd):
                    raise ValueError
            except (TypeError, ValueError):
                sess.rollback()
                return {'error': f'points[{i}]: mjd missing or invalid'}, 400
            band_raw = p.get('band')
            if band_raw in (None, ''):
                sess.rollback()
                return {'error': f'points[{i}]: band is required'}, 400

            mag, mag_err = p.get('mag'), p.get('mag_err')
            limiting_mag = p.get('limiting_mag')
            if mag is None and limiting_mag is None:
                sess.rollback()
                return {'error': f'points[{i}]: mag and limiting_mag both missing'}, 400
            upperlimit = mag is None

            band, warn = _normalize_band(band_raw, known_ids)
            if warn and warn not in warnings:
                warnings.append(warn)

            t_sec = (mjd - t0_mjd) * 86400.0
            value = limiting_mag if upperlimit else mag
            try:
                value = float(value)
                if not math.isfinite(value):
                    raise ValueError
            except (TypeError, ValueError):
                sess.rollback()
                return {'error': f'points[{i}]: mag/limiting_mag invalid'}, 400

            lc = Lightcurve(transient_id=transient.id)
            fields = {
                'time': t_sec,
                'mjd': mjd,              # MJD is the authoritative time and time its T0-relative cache
                'time_unit': 's',
                'band': band,
                'flux_density': value,
                'flux_density_unit': 'magnitude',
                'upperlimit': upperlimit,
            }
            if not upperlimit and mag_err is not None:
                fields['flux_density_err'] = mag_err
            if p.get('mag_system'):
                fields['mag_system'] = str(p['mag_system'])
            for f in ('telescope', 'instrument', 'reference'):
                if p.get(f):
                    fields[f] = p[f]
            _apply_lc_fields(lc, fields)

            bucket = buckets.setdefault(band, [])
            action = _ingest_action(bucket, lc)
            if action == 'skip':
                skipped += 1
                continue
            same_epoch = [old for old in bucket if old.mjd == lc.mjd]
            if action == 'conflict':
                conflicts.append({
                    'index': i, 'mjd': mjd, 'band': band,
                    'existing_ids': [old.id for old in same_epoch if old.id is not None],
                    'reason': 'same MJD but different measurement fields',
                })
                continue

            lc.source = str(body.get('source') or 'ingest-api')  # The data source: the ingest channel
            sess.add(lc)
            sess.flush()
            bucket.append(lc)
            inserted.append(lc)

        if conflicts:
            sess.rollback()
            return jsonify({
                'error': 'photometry conflicts require review',
                'transient_id': transient.id,
                'conflicts': conflicts,
            }), 409

        # 4. Extinction recompute (exceptions only log a warning, never rolling back the ingestion)
        for lc in inserted:
            try:
                extinction.recompute_point(sess, lc)
            except Exception as e:
                warnings.append(f'extinction recompute failed for point: {e}')

        sess.commit()
        return jsonify({
            'transient_id': transient.id,
            'created_transient': created_transient,
            'resolved': {'id': transient.id, 'distance_arcsec': resolved_dist},
            'inserted': len(inserted),
            'skipped_duplicates': skipped,
            'warnings': warnings,
            'points': [{'id': lc.id, 'time': lc.time, 'band': lc.band,
                        'upperlimit': lc.upperlimit} for lc in inserted],
        })
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()
