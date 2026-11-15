"Filter definitions. GET /api/filters — list. POST /api/filters — create (login required; the body may carry curve to fetch a transmission curve). PUT /api/filters/<id> — update (admins only). DELETE /api/filters/<id> — delete (admins only + the body carries the admin password for a second check). POST /api/filters/<id>/curve — add/replace an existing filter's transmission curve (admins only). GET /api/filters/pcigale_builtin — the pcigale built-in filter name list (login required). POST /api/filters/parse_curve — validate the uploaded curve text (login required, nothing persisted). GET /api/filters/svo_search?q= — SVO FPS fuzzy search (login required). POST /api/filters/svo_fetch — preview-fetch an SVO curve (login required, nothing persisted or registered)."
from flask import Blueprint, jsonify, request, session
from app import get_session, require_auth, require_admin
from models import FilterDef, User
import extinction
import filtercurves

filters_bp = Blueprint('filters', __name__)


@filters_bp.route('', methods=['GET'])
def list_filters():
    sess = get_session()
    try:
        sort = request.args.get('sort', 'wavelength')
        order = request.args.get('order', 'asc')
        sort_col = getattr(FilterDef, sort, FilterDef.wavelength)
        if order == 'desc':
            sort_col = sort_col.desc()
        filters = sess.query(FilterDef).order_by(sort_col).all()
        return jsonify([f.to_dict() for f in filters])
    finally:
        sess.close()


@filters_bp.route('', methods=['POST'])
@require_auth
def create_filter():
    sess = get_session()
    try:
        body = request.get_json(force=True)
        if not body or 'id' not in body:
            return {'error': 'id is required'}, 400
        existing = sess.query(FilterDef).filter(FilterDef.id == body['id']).first()
        if existing:
            return {'error': f'Filter {body["id"]} already exists'}, 409
        f = FilterDef(id=body['id'], wavelength=float(body.get('wavelength', 0)),
                      gext_coeff=extinction.dust_coeff(body.get('wavelength', 0)))
        if 'filter_type' in body: f.filter_type = body['filter_type']
        if 'vega2ab' in body: f.vega2ab = float(body['vega2ab'])
        if 'description' in body: f.description = body['description']
        extra = {}
        if 'extra_data' in body and isinstance(body['extra_data'], dict):
            extra = dict(body['extra_data'])
        # Optional: fetch the transmission curve along with creation (curve.kind: pcigale_builtin / upload / svo)
        warning = None
        if isinstance(body.get('curve'), dict):
            try:
                curve_ed, warning = filtercurves.build_curve_extra(body['id'], body['curve'])
            except filtercurves.CurveError as e:
                return {'error': 'curve validation failed', 'message': str(e)}, 400
            except Exception as e:
                sess.rollback()
                return {'error': 'curve fetch failed', 'message': str(e)}, 502
            extra.update(curve_ed)
        if extra:
            f.extra_data = extra
        sess.add(f)
        sess.commit()
        extinction.invalidate_filter_meta()
        resp = f.to_dict()
        if warning:
            resp['warning'] = warning
        return jsonify(resp), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@filters_bp.route('/<fid>', methods=['PUT'])
@require_admin
def update_filter(fid):
    sess = get_session()
    try:
        f = sess.query(FilterDef).filter(FilterDef.id == fid).first()
        if not f:
            return {'error': 'Not found'}, 404
        body = request.get_json(force=True)
        old_wl, old_v2a = f.wavelength, f.vega2ab
        for field in ('wavelength', 'vega2ab'):
            if field in body and body[field] is not None:
                setattr(f, field, float(body[field]))
        for field in ('filter_type', 'description'):
            if field in body:
                setattr(f, field, str(body[field]) if body[field] is not None else None)
        if 'extra_data' in body and isinstance(body['extra_data'], dict):
            # A shallow merge; a new dict must be constructed, otherwise in-place JSONB mutation is not tracked by SQLAlchemy and never persists
            merged = dict(f.extra_data or {})
            merged.update(body['extra_data'])
            f.extra_data = merged
        # A wavelength change → recompute the Galactic extinction coefficient k = A_λ/E(B-V) too (0 for out-of-domain bands such as radio)
        if f.wavelength != old_wl:
            f.gext_coeff = extinction.dust_coeff(f.wavelength)
        # A wavelength/Vega2AB change → all of the band's already-corrected data points recompute automatically
        if f.wavelength != old_wl or f.vega2ab != old_v2a:
            extinction.recompute_band(sess, fid)
        sess.commit()
        extinction.invalidate_filter_meta()
        return jsonify(f.to_dict())
    finally:
        sess.close()


@filters_bp.route('/<fid>', methods=['DELETE'])
@require_admin
def delete_filter(fid):
    "Deletion (double safeguard: after the frontend's second confirmation, the current admin's password must also be submitted in the body). A wrong password returns 403 (not 401): 401 would make the frontend api.js treat it as a logged-out state."
    body = request.get_json(silent=True) or {}
    password = body.get('password')
    if not password:
        return {'error': 'Forbidden', 'message': 'Deleting a filter requires the admin password.'}, 403
    sess = get_session()
    try:
        # Validate the currently logged-in admin's password with the same User.check_password as login
        user = sess.query(User).filter(User.username == session.get('username')).first()
        if not user or user.role != 'admin' or not user.check_password(password):
            return {'error': 'Forbidden', 'message': 'Admin password incorrect; deletion not performed.'}, 403
        f = sess.query(FilterDef).filter(FilterDef.id == fid).first()
        if not f:
            return {'error': 'Not found'}, 404
        sess.delete(f)
        sess.commit()
        extinction.invalidate_filter_meta()
        return {'status': 'deleted', 'id': fid}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@filters_bp.route('/<fid>/curve', methods=['POST'])
@require_admin
def add_filter_curve(fid):
    "Add/replace the transmission curve of an existing filter (edit-mode entry). body: {'curve': {'kind': 'pcigale_builtin'|'upload'|'svo', ...}} (same as POST /api/filters). Reuses filtercurves.build_curve_extra: upload/svo register into pcigale and write pcigale_name."
    sess = get_session()
    try:
        f = sess.query(FilterDef).filter(FilterDef.id == fid).first()
        if not f:
            return {'error': 'Not found'}, 404
        body = request.get_json(force=True)
        curve = body.get('curve') if isinstance(body, dict) else None
        if not isinstance(curve, dict):
            return {'error': 'curve is required'}, 400
        try:
            curve_ed, warning = filtercurves.build_curve_extra(fid, curve)
        except filtercurves.CurveError as e:
            return {'error': 'curve validation failed', 'message': str(e)}, 400
        except Exception as e:
            sess.rollback()
            return {'error': 'curve fetch failed', 'message': str(e)}, 502
        # A new dict must be constructed, otherwise in-place JSONB mutation is not tracked by SQLAlchemy and never persists
        merged = dict(f.extra_data or {})
        merged.update(curve_ed)
        f.extra_data = merged
        sess.commit()
        resp = f.to_dict()
        if warning:
            resp['warning'] = warning
        return jsonify(resp)
    finally:
        sess.close()


# Transmission-curve fetching (for new filters/later curve additions, never persisted)

@filters_bp.route('/pcigale_builtin', methods=['GET'])
@require_auth
def pcigale_builtin_list():
    'pcigale built-in filter name list (candidates for method 1).'
    try:
        return jsonify({'names': filtercurves.list_pcigale_builtin()})
    except Exception as e:
        return {'error': 'pcigale builtin list failed', 'message': str(e)}, 500


@filters_bp.route('/parse_curve', methods=['POST'])
@require_auth
def parse_curve():
    'Validate the uploaded curve text (method 2). On success returns the normalized curve without saving to the database.'
    body = request.get_json(force=True) or {}
    text = body.get('text') or ''
    if not text.strip():
        return {'error': 'empty curve', 'message': 'Curve text is empty.'}, 400
    try:
        wl, tr_raw = filtercurves.parse_curve_text(text)
        tr = filtercurves.normalize_tr(tr_raw)
    except filtercurves.CurveError as e:
        return {'error': 'invalid curve', 'message': str(e)}, 400
    return jsonify({'npoints': len(wl), 'wl_min': wl[0], 'wl_max': wl[-1],
                    'wl': wl, 'tr': tr})


@filters_bp.route('/svo_search', methods=['GET'])
@require_auth
def svo_search():
    'SVO FPS fuzzy search (method 3, step 1).'
    q = request.args.get('q', '')
    try:
        results = filtercurves.search_svo(q)
    except filtercurves.CurveError as e:
        return {'error': 'invalid query', 'message': str(e)}, 400
    except Exception as e:
        return {'error': 'svo search failed', 'message': str(e)}, 502
    return jsonify({'results': results})


@filters_bp.route('/svo_fetch', methods=['POST'])
@require_auth
def svo_fetch():
    'Preview-fetch the SVO curve (method 3, step 2; nothing saved to the database, no pcigale registration).'
    body = request.get_json(force=True) or {}
    svo_id = (body.get('svo_id') or '').strip()
    if not svo_id:
        return {'error': 'missing svo_id', 'message': 'svo_id is required.'}, 400
    try:
        wl, tr_raw = filtercurves.fetch_svo_transmission(svo_id)
        tr = filtercurves.normalize_tr(tr_raw)
    except filtercurves.CurveError as e:
        return {'error': 'invalid svo_id', 'message': str(e)}, 400
    except Exception as e:
        return {'error': 'svo fetch failed', 'message': str(e)}, 502
    return jsonify({'svo_id': svo_id, 'npoints': len(wl),
                    'wl_min': min(wl), 'wl_max': max(wl), 'wl': wl, 'tr': tr})
