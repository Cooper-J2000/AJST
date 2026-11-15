'Transient CRUD + search/filter. GET /api/transients — list (supports search, z_min, z_max, tag, page, per_page, sort, order). POST /api/transients — create. GET /api/transients/<id> — single-source details. PUT /api/transients/<id> — update. DELETE /api/transients/<id> — delete'
from flask import Blueprint, request, jsonify
from sqlalchemy import cast, String, or_, func, select, text
from sqlalchemy.orm import defer
from app import get_session, require_auth, require_admin
from models import (Transient, HostGalaxy, Lightcurve, Spectrum, utcnow,
                    prewarm_distance_modulus, refresh_distmod, distance_modulus,
                    t0_to_mjd)
from routes.tags import register_tags
from coords import parse_ra, parse_dec
from datetime import datetime, timedelta
import re
import extinction

transients_bp = Blueprint('transients', __name__)

# Sortable columns (a whitelist)
SORTABLE = {'id', 'ra', 'dec', 'redshift', 't0'}

# The new-source id format (matching the frontend create.js's pattern)
ID_PATTERN = re.compile(r'^[A-Za-z0-9]{1,32}$')


def _escape_like(s):
    'Escape LIKE/ILIKE wildcards (PostgreSQL defaults to backslash escaping)'
    return s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _float_arg(name):
    'Safely parse a float query parameter: missing/empty/invalid → None'
    raw = request.args.get(name)
    if raw is None or raw.strip() == '':
        return None
    try:
        return float(raw)
    except ValueError:
        return None


@transients_bp.route('', methods=['GET'])
def list_transients():
    'Search / filter / pagination / sort list'
    sess = get_session()
    try:
        q = sess.query(Transient)
        # Search
        search = request.args.get('search', '').strip()
        if search:
            like = f'%{_escape_like(search)}%'
            q = q.filter(
                or_(
                    Transient.id.ilike(like),
                    cast(Transient.aliases, String).ilike(like),
                    Transient.redshift_ref.ilike(like),
                    Transient.pos_ref.ilike(like),
                    Transient.trigger_instrument.ilike(like),
                )
            )
        # The redshift range
        z_min = _float_arg('z_min')
        z_max = _float_arg('z_max')
        if z_min is not None:
            q = q.filter(Transient.redshift >= z_min)
        if z_max is not None:
            q = q.filter(Transient.redshift <= z_max)
        # Tags
        tag = request.args.get('tag', '').strip()
        if tag:
            q = q.filter(Transient.tags.contains([tag]))
        sub_tag = request.args.get('sub_tag', '').strip()
        if sub_tag:
            q = q.filter(Transient.sub_tag.contains([sub_tag]))
        # The T0 date range (UTC; a date-typed right endpoint includes that day, i.e. < the next day's 00:00)
        def _parse_t0_arg(raw, end_of_day=False):
            if not raw:
                return None
            try:
                dt = datetime.fromisoformat(raw.strip().replace('Z', '+00:00'))
                if dt.tzinfo is not None:
                    dt = dt.replace(tzinfo=None)
                if end_of_day and len(raw.strip()) <= 10:
                    dt = dt + timedelta(days=1)
                return dt
            except (ValueError, TypeError):
                return None
        t0_from = _parse_t0_arg(request.args.get('t0_from', '').strip())
        t0_to = _parse_t0_arg(request.args.get('t0_to', '').strip(), end_of_day=True)
        if t0_from is not None:
            q = q.filter(Transient.t0 >= t0_from)
        if t0_to is not None:
            q = q.filter(Transient.t0 < t0_to)
        # The RA/Dec ranges
        ra_min = _float_arg('ra_min')
        ra_max = _float_arg('ra_max')
        dec_min = _float_arg('dec_min')
        dec_max = _float_arg('dec_max')
        if ra_min is not None: q = q.filter(Transient.ra >= ra_min)
        if ra_max is not None: q = q.filter(Transient.ra <= ra_max)
        if dec_min is not None: q = q.filter(Transient.dec >= dec_min)
        if dec_max is not None: q = q.filter(Transient.dec <= dec_max)
        # Whether it has a redshift
        has_z = request.args.get('has_z')
        if has_z == 'true':
            q = q.filter(Transient.redshift.isnot(None))
        elif has_z == 'false':
            q = q.filter(Transient.redshift.is_(None))
        # Whether it has host-galaxy information
        has_host = request.args.get('has_host')
        if has_host == 'true':
            q = q.filter(Transient.id.in_(
                sess.query(HostGalaxy.transient_id)))
        elif has_host == 'false':
            q = q.filter(Transient.id.notin_(
                sess.query(HostGalaxy.transient_id)))
        # Whether it has spectrum data (secondary-product corrected spectra excluded)
        has_spectra = request.args.get('has_spectra')
        if has_spectra == 'true':
            q = q.filter(Transient.id.in_(
                sess.query(Spectrum.transient_id)
                    .filter(Spectrum.parent_id.is_(None))))
        elif has_spectra == 'false':
            q = q.filter(Transient.id.notin_(
                sess.query(Spectrum.transient_id)
                    .filter(Spectrum.parent_id.is_(None))))
        # Sort
        sort = request.args.get('sort', 't0')
        if sort not in SORTABLE:
            sort = 't0'
        order = request.args.get('order', 'desc')
        sort_col = getattr(Transient, sort)
        if order == 'desc':
            sort_col = sort_col.desc().nullslast()  # NULL values sort last
        q = q.order_by(sort_col)
        # Pagination
        try:
            page = max(1, int(request.args.get('page', 1)))
            per_page = min(10000, max(1, int(request.args.get('per_page', 50))))
        except ValueError:
            page, per_page = 1, 50
        # The list does not need comment/extra_data (brief serialization): lazy loading, avoiding shipping a whole
        # 8MB+ text row back from PG (the details endpoint queries the full record separately)
        q = q.options(defer(Transient.comment), defer(Transient.extra_data))
        total = q.count()
        items = q.offset((page - 1) * per_page).limit(per_page).all()
        # Batch-prefetch the current page's sources' light-curve/spectrum point counts and host existence (3 aggregate queries instead of per-row N+1)
        ids = [t.id for t in items]
        prefetched = {}
        if ids:
            lc_counts = {tid: n for tid, n in sess.execute(
                select(Lightcurve.transient_id, func.count())
                .where(Lightcurve.transient_id.in_(ids))
                .group_by(Lightcurve.transient_id)).all()}
            sp_counts = {tid: n for tid, n in sess.execute(
                select(Spectrum.transient_id, func.count())
                # Secondary products (extinction-corrected spectra etc., non-null parent_id) are not counted into the list badges
                .where(Spectrum.transient_id.in_(ids), Spectrum.parent_id.is_(None))
                .group_by(Spectrum.transient_id)).all()}
            host_ids = {tid for (tid,) in sess.execute(
                select(HostGalaxy.transient_id)
                .where(HostGalaxy.transient_id.in_(ids))).all()}
            prefetched = {
                tid: {'lc_count': lc_counts.get(tid, 0),
                      'spectra_count': sp_counts.get(tid, 0),
                      'has_host': tid in host_ids}
                for tid in ids
            }
        # Distance-modulus batch warm-up: to_dict's distmod then all hits the in-process cache (avoiding per-row astropy calls)
        prewarm_distance_modulus([t.redshift for t in items])
        return jsonify({
            'total': total,
            'page': page,
            'per_page': per_page,
            'items': [t.to_dict(include_relations=True,
                                prefetched=prefetched.get(t.id),
                                brief=True)
                      for t in items],
        })
    finally:
        sess.close()


@transients_bp.route('/meta', methods=['GET'])
def list_transients_meta():
    'Lightweight full metadata (dedicated to the statistics/comparison pages, replacing the per_page=10000 full pull). Each item carries only {id, ra, dec, redshift, tags, aliases, distmod, lc_count} — covering all data needs of these two pages; only SELECTs the needed columns (no comment/extra_data or other large fields).'
    sess = get_session()
    try:
        rows = sess.execute(
            select(Transient.id, Transient.ra, Transient.dec, Transient.redshift,
                   Transient.tags, Transient.aliases, Transient.gext_distmod,
                   Transient.t0)
            .order_by(Transient.id)).all()
        # The full light-curve point count aggregated in one shot (for the comparison page's event list), instead of per-source counts
        lc_counts = dict(sess.execute(
            select(Lightcurve.transient_id, func.count())
            .group_by(Lightcurve.transient_id)).all())
        # Distance-modulus batch warm-up (missed z vectorized in one call); per row only the persisted value/cache is hit
        prewarm_distance_modulus([t.redshift for t in rows])
        items = [{
            'id': t.id,
            'ra': t.ra,
            'dec': t.dec,
            'redshift': t.redshift,
            't0': t.t0.isoformat() if t.t0 else None,
            'tags': t.tags or [],
            'aliases': t.aliases or [],
            'lc_count': lc_counts.get(t.id, 0),
            'distmod': (t.gext_distmod if t.gext_distmod is not None
                        else distance_modulus(t.redshift)),
        } for t in rows]
        return jsonify({'items': items})
    finally:
        sess.close()


@transients_bp.route('/tags', methods=['GET'])
def list_transient_tags():
    "The deduplicated union of all sources' tags (free-string JSONB arrays), for the list page's filter dropdown."
    sess = get_session()
    try:
        rows = sess.execute(text(
            "SELECT DISTINCT elem FROM transients, LATERAL "
            "jsonb_array_elements_text(tags) elem "
            "WHERE jsonb_typeof(tags) = 'array' ORDER BY 1")).fetchall()
        return jsonify({'tags': [r[0] for r in rows]})
    finally:
        sess.close()


@transients_bp.route('/sub_tags', methods=['GET'])
def list_transient_sub_tags():
    "The deduplicated union of all sources' sub_tag (secondary tags), for the list page's secondary-tag filter dropdown."
    sess = get_session()
    try:
        rows = sess.execute(text(
            "SELECT DISTINCT elem FROM transients, LATERAL "
            "jsonb_array_elements_text(sub_tag) elem "
            "WHERE jsonb_typeof(sub_tag) = 'array' ORDER BY 1")).fetchall()
        return jsonify({'sub_tags': [r[0] for r in rows]})
    finally:
        sess.close()


@transients_bp.route('/<tid>', methods=['GET'])
def get_transient(tid):
    sess = get_session()
    try:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        if not t:
            return {'error': 'Not found'}, 404
        data = t.to_dict()
        data['lc_count'] = t.lightcurves.count()
        return jsonify(data)
    finally:
        sess.close()


@transients_bp.route('', methods=['POST'])
@require_auth
def create_transient():
    'Create a transient'
    body = request.get_json(force=True)
    if not body or 'id' not in body:
        return {'error': 'id is required'}, 400
    # The id format validation (matching the frontend's ^[A-Za-z0-9]+$; ids with spaces/slashes would break routes and export filenames)
    if not isinstance(body['id'], str) or not ID_PATTERN.match(body['id']):
        return {'error': 'id allows only letters and digits (1-32 characters)'}, 400
    sess = get_session()
    try:
        existing = sess.query(Transient).filter(Transient.id == body['id']).first()
        if existing:
            return {'error': f'Transient {body["id"]} already exists'}, 409
        t = Transient(id=body['id'])
        _apply_transient_fields(t, body)
        sess.add(t)
        # A new source's tags auto-register into the index table (primary/secondary layers; descriptions left empty, to be filled)
        register_tags(sess, t.tags, 'main')
        register_tags(sess, t.sub_tag, 'sub')
        extinction.refresh_ebv(t)      # Coordinates created → compute the E(B-V) cache (None without coordinates)
        sess.commit()
        return jsonify(t.to_dict()), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@transients_bp.route('/<tid>', methods=['PUT'])
@require_admin
def update_transient(tid):
    'Update a transient'
    body = request.get_json(force=True)
    sess = get_session()
    try:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        if not t:
            return {'error': 'Not found'}, 404
        old_ra, old_dec = t.ra, t.dec
        old_z = t.redshift
        old_t0 = t.t0
        _apply_transient_fields(t, body)
        t.updated_at = utcnow()
        # Tag changes → auto-register into the index table (primary/secondary layers)
        register_tags(sess, t.tags, 'main')
        register_tags(sess, t.sub_tag, 'sub')
        # A T0 change → recompute all of the source's light-curve points' MJD (MJD is the authoritative time, linked to T0;
        # when T0 is cleared, MJD is blanked while the time cache column stays unchanged)
        if t.t0 != old_t0:
            new_mjd = t0_to_mjd(t.t0)
            for lc in sess.query(Lightcurve).filter(
                    Lightcurve.transient_id == tid).all():
                lc.mjd = (new_mjd + lc.time / 86400.0) if new_mjd is not None else None
        # A redshift change → refresh the distance-modulus cache
        if t.redshift != old_z:
            refresh_distmod(t)
        # A coordinate change → refresh the E(B-V) cache + all of the source's already-corrected data points recompute automatically
        # (cleared coordinates clear the correction)
        if t.ra != old_ra or t.dec != old_dec:
            extinction.refresh_ebv(t)
            extinction.recompute_transient(sess, tid)
        sess.commit()
        return jsonify(t.to_dict())
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@transients_bp.route('/<tid>', methods=['DELETE'])
@require_admin
def delete_transient(tid):
    sess = get_session()
    try:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        if not t:
            return {'error': 'Not found'}, 404
        sess.delete(t)
        sess.commit()
        return {'status': 'deleted', 'id': tid}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


def _apply_transient_fields(t, body):
    'Map request-body fields onto the model (extensible). Convention: passing null or an empty string = clear that field; omitting = keep unchanged.'
    for field in ('redshift', 'pos_error', 't0_offset'):
        if field in body:
            v = body[field]
            setattr(t, field, float(v) if v not in (None, '') else None)
    # Coordinates accept decimal degrees or HMS strings, uniformly converted to degrees for storage (invalid values raise ValueError → 400)
    if 'ra' in body:
        t.ra = parse_ra(body['ra'])
    if 'dec' in body:
        t.dec = parse_dec(body['dec'])
    for field in ('trigger_instrument', 'redshift_type', 'redshift_ref',
                  'pos_error_unit', 'pos_error_confidence', 'pos_ref',
                  't0_ref', 't0_offset_ref'):
        if field in body:
            v = body[field]
            setattr(t, field, str(v) if v not in (None, '') else None)
    if 't0' in body:
        if body['t0'] is None or (isinstance(body['t0'], str) and not body['t0'].strip()):
            t.t0 = None  # Explicit clearing
        else:
            # Always stored as UTC verbatim: even with a timezone marker only the time literal is taken, no conversion
            try:
                t.t0 = datetime.fromisoformat(body['t0'].replace('Z', '+00:00'))
                if t.t0.tzinfo is not None:
                    t.t0 = t.t0.replace(tzinfo=None)
            except (ValueError, TypeError):
                t.t0 = None
    if 'aliases' in body:
        t.aliases = body['aliases'] if isinstance(body['aliases'], list) else [body['aliases']]
    if 'tags' in body:
        t.tags = body['tags'] if isinstance(body['tags'], list) else [body['tags']]
    if 'sub_tag' in body:
        t.sub_tag = body['sub_tag'] if isinstance(body['sub_tag'], list) else [body['sub_tag']]
    if 'comment' in body:
        t.comment = str(body['comment']) if body['comment'] is not None else None
    if 'extra_data' in body and isinstance(body['extra_data'], dict):
        # A shallow merge; a new dict must be constructed, otherwise in-place JSONB mutation is not tracked by SQLAlchemy and never persists
        merged = dict(t.extra_data or {})
        merged.update(body['extra_data'])
        t.extra_data = merged
