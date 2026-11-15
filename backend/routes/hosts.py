'Host-galaxy data endpoints. GET /api/hosts/<transient_id> — query the host (public; 404 without a record). PUT /api/hosts/<transient_id> — upsert host data (login required; the transient must exist). DELETE /api/hosts/<transient_id> — delete the host record (admins only)'
import math

from flask import Blueprint, jsonify, request, abort

from app import get_session, require_auth, require_admin, current_username
from models import Transient, HostGalaxy, refresh_distmod
from coords import parse_ra, parse_dec
import extinction

hosts_bp = Blueprint('hosts', __name__)

# PUT-writable fields (photometry replaced wholesale; derived shallow-merged; the rest assigned directly; ra/dec go through coordinate parsing separately)
_SCALAR_FIELDS = ('redshift', 'redshift_err', 'comment')
_REDSHIFT_TYPES = ('spec', 'phot', None)


@hosts_bp.route('/<transient_id>', methods=['GET'])
def get_host(transient_id):
    sess = get_session()
    try:
        host = (sess.query(HostGalaxy)
                .filter_by(transient_id=transient_id).first())
        if host is None:
            return jsonify({'error': 'no host data'}), 404
        return jsonify(host.to_dict())
    finally:
        sess.close()


@hosts_bp.route('/<transient_id>', methods=['PUT'])
@require_auth
def upsert_host(transient_id):
    body = request.get_json(force=True, silent=True) or {}

    if 'redshift_type' in body and body['redshift_type'] not in _REDSHIFT_TYPES:
        abort(400, description="redshift_type must be 'spec' / 'phot' / null")
    if 'photometry' in body and not isinstance(body['photometry'], list):
        abort(400, description='photometry must be an array [{band, mag, mag_err, mag_sys, source, upperlimit, gext_corr}]')
    if isinstance(body.get('photometry'), list):
        for i, p in enumerate(body['photometry']):
            if not isinstance(p, dict) or not p.get('band') or p.get('mag') is None:
                abort(400, description='each photometry item must contain band and mag')
            # gext_corr (whether this row already had Galactic extinction correction) cannot be empty and must be an explicit true/false;
            # legacy rows missing this key in the database are treated as false (uncorrected) downstream
            if not isinstance(p.get('gext_corr'), bool):
                abort(400, description=(
                    f"photometry row {i + 1} (band={p.get('band')}) is missing gext_corr: whether this row has already been corrected for Galactic extinction must be marked explicitly (true/false)"))
            # upperlimit defaults to false; mag_err may be empty (downstream handling as 0.2 mag, not persisted)
            p['upperlimit'] = bool(p.get('upperlimit'))
            if p.get('mag_err') is not None:
                try:
                    p['mag_err'] = float(p['mag_err'])
                except (TypeError, ValueError):
                    abort(400, description=f"Band {p.get('band')}: invalid mag_err")
    if 'derived' in body and not isinstance(body['derived'], dict):
        abort(400, description='derived must be an object')
    # redshift/redshift_err numeric validation (invalid values like strings would become a 500 at the DB layer)
    for field in ('redshift', 'redshift_err'):
        if field in body and body[field] is not None:
            try:
                v = float(body[field])
            except (TypeError, ValueError):
                abort(400, description=f"{field} must be a number or null")
            if not math.isfinite(v):
                abort(400, description=f"{field} must be a finite number")
            body[field] = v

    sess = get_session()
    try:
        if sess.get(Transient, transient_id) is None:
            abort(404, description=f"Transient does not exist: {transient_id}")
        host = (sess.query(HostGalaxy)
                .filter_by(transient_id=transient_id).first())
        created = host is None
        if created:
            host = HostGalaxy(transient_id=transient_id)
            sess.add(host)

        for field in _SCALAR_FIELDS:
            if field in body:
                setattr(host, field, body[field])
        # Coordinates accept decimal degrees or HMS strings, uniformly converted to degrees for storage
        try:
            if 'ra' in body:
                host.ra = parse_ra(body['ra'])
            if 'dec' in body:
                host.dec = parse_dec(body['dec'])
        except ValueError as e:
            abort(400, description=str(e))
        if 'ra' in body or 'dec' in body:
            extinction.refresh_ebv(host)   # Coordinates created/changed → refresh the E(B-V) cache
        if 'redshift' in body:
            refresh_distmod(host)          # Redshift created/changed → refresh the distance-modulus cache
        if 'redshift_type' in body:
            host.redshift_type = body['redshift_type']
        if 'photometry' in body:
            host.photometry = body['photometry']          # Wholesale replacement
        if 'derived' in body:
            merged = dict(host.derived or {})             # Shallow merge
            merged.update(body['derived'])
            host.derived = merged
        host.source = current_username()

        sess.commit()
        return jsonify(host.to_dict()), (201 if created else 200)
    finally:
        sess.close()


@hosts_bp.route('/<transient_id>', methods=['DELETE'])
@require_admin
def delete_host(transient_id):
    sess = get_session()
    try:
        host = (sess.query(HostGalaxy)
                .filter_by(transient_id=transient_id).first())
        if host is None:
            return jsonify({'error': 'no host data'}), 404
        sess.delete(host)
        sess.commit()
        return jsonify({'status': 'ok', 'message': 'Deleted.'})
    finally:
        sess.close()
