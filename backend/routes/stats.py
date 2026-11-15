'Statistics endpoints. GET /api/stats/overview — whole-catalog overview. GET /api/stats/redshifts — redshift distribution. GET /api/stats/bands — band coverage statistics. GET /api/stats/tags — tag / sub-tag target counts. GET /api/stats/hosts — host-galaxy coverage and parameter distributions'
from flask import Blueprint, jsonify, request
from sqlalchemy import func, distinct, text, select
from app import get_session
from models import (Transient, Lightcurve, FilterDef, HostGalaxy,
                    distance_modulus, prewarm_distance_modulus)
from extinction import correct_host_phot, filter_meta
import hashlib

stats_bp = Blueprint('stats', __name__)


@stats_bp.route('/overview', methods=['GET'])
def overview():
    sess = get_session()
    try:
        n_transients = sess.query(func.count(Transient.id)).scalar()
        n_lc = sess.query(func.count(Lightcurve.id)).scalar()
        n_with_z = sess.query(func.count(Transient.id)).filter(Transient.redshift.isnot(None)).scalar()
        # Band count
        n_bands = sess.query(func.count(distinct(Lightcurve.band))).scalar()
        # The telescope count
        n_tels = sess.query(func.count(distinct(Lightcurve.telescope))).scalar()
        # The tag distribution
        return jsonify({
            'n_transients': n_transients,
            'n_lightcurves': n_lc,
            'n_with_redshift': n_with_z,
            'n_bands': n_bands,
            'n_telescopes': n_tels,
            'n_hosts': sess.query(func.count(HostGalaxy.id)).scalar(),
        })
    finally:
        sess.close()


@stats_bp.route('/redshifts', methods=['GET'])
def redshift_distribution():
    sess = get_session()
    try:
        rows = sess.query(Transient.redshift).filter(
            Transient.redshift.isnot(None)
        ).order_by(Transient.redshift).all()
        values = [r[0] for r in rows]
        return jsonify({'values': values, 'n': len(values)})
    finally:
        sess.close()


@stats_bp.route('/bands', methods=['GET'])
def band_coverage():
    sess = get_session()
    try:
        rows = sess.query(
            Lightcurve.band,
            func.count(Lightcurve.id).label('cnt')
        ).group_by(Lightcurve.band).order_by(func.count(Lightcurve.id).desc()).all()
        return jsonify([{'band': r.band, 'count': r.cnt} for r in rows])
    finally:
        sess.close()


def _hosts_data_etag(sess):
    'Host-statistics data version token (ETag). Composed from the updated_at extremes and row counts of hosts/transients, the filter count, and every attribute affecting the output (3 cheap aggregate queries); any write affecting the /api/stats/hosts output changes it; repeated browser requests can get 304.'
    a = sess.execute(select(func.count(HostGalaxy.id),
                            func.max(HostGalaxy.updated_at))).one()
    b = sess.execute(select(func.count(Transient.id),
                            func.max(Transient.updated_at))).one()
    # The filters table has no updated_at, so every output-participating column must enter the token individually:
    # the entry count (additions/removals), gext_coeff (A_λ), vega2ab (the Vega→AB conversion), and wavelength
    # (A_λ is computed on the fly from the wavelength when gext_coeff is NULL). A missed item lets clients get a stale 304 —
    # measured: after changing vega2ab the response body changed while the ETag did not.
    c = sess.execute(select(func.count(FilterDef.id),
                            func.sum(FilterDef.gext_coeff),
                            func.sum(FilterDef.vega2ab),
                            func.sum(FilterDef.wavelength))).one()
    return hashlib.sha1('|'.join(str(x) for x in (*a, *b, *c)).encode()).hexdigest()


@stats_bp.route('/hosts', methods=['GET'])
def host_stats():
    "Host-galaxy statistics: coverage, redshift-type counts, the M*/SFR distributions, and host-photometry absolute-magnitude points. abs_mag_points: [{tid, band, z, mag(AB), abs_mag, mag_err, err_assumed, upperlimit, gext_applied, gext_Alambda, mag_raw, mag_corr, mag_sys, gext_corr}]. M = m_AB − μ(z_host), with μ taken from `host_galaxies.gext_distmod` (persisted since v2.19.3), falling back to `models.distance_modulus` (astropy Planck18, batch-warmed) when missing; Vega magnitudes are converted to AB first via the filters table's vega2ab; non-upper-limit points without errors take 0.2 mag (flagged err_assumed, not persisted). Galactic extinction: rows with gext_corr not true are first corrected with CSFD+Rv3.1+P92 (mag −= A_λ, consistent with the light-curve table's logic; extinction.correct_host_phot computes without writing) before computing M; gext_applied marks whether the row had the correction applied, and gext_Alambda is the applied extinction amount. Coordinates come from the host ra/dec, falling back to the transient's coordinates by default; when both are missing (or dependencies unavailable/the band has no wavelength), the raw values are used with gext_applied=false. mag_raw is the catalog's original magnitude (the original magnitude system), and mag_corr the magnitude after Galactic extinction but before magnitude-system conversion, so the frontend's CSV export can give both pre- and post-correction columns. m_star_points / sfr_points: [{tid, z, m_star|sfr}], one point per row for hosts with derived values; a null z means the host has no redshift (skipped in the frontend scatter, kept as empty in the CSV export)."
    sess = get_session()
    try:
        etag = _hosts_data_etag(sess)
        if request.if_none_match.contains(etag):
            # Data unchanged: return 304 directly, with no computation/serialization
            return '', 304, {'ETag': '"%s"' % etag, 'Cache-Control': 'no-cache'}
        # An explicit ORDER BY: rows returned by the host's unordered queries follow the heap's physical order (one write changes it),
        # making the same data's abs_mag_points / m_star_points arrays ordered differently across two requests (the frontend's CSV export would jitter)
        hosts = sess.query(HostGalaxy).order_by(HostGalaxy.transient_id).all()
        n_hosts = len(hosts)
        n_transients = sess.query(func.count(Transient.id)).scalar()
        n_spec = sum(1 for h in hosts if h.redshift_type == 'spec')
        n_phot = sum(1 for h in hosts if h.redshift_type == 'phot')
        m_star, sfr = [], []
        # One row per host of (tid, z, value): z None means the host has no redshift (skipped in scatter plots, kept as empty in CSV export)
        m_star_points, sfr_points = [], []
        for h in hosts:
            d = h.derived or {}
            z = h.redshift if (h.redshift is not None and h.redshift > 0) else None
            if d.get('m_star') is not None:
                m_star.append(d['m_star'])
                m_star_points.append({'tid': h.transient_id, 'z': z, 'm_star': d['m_star']})
            if d.get('sfr') is not None:
                sfr.append(d['sfr'])
                sfr_points.append({'tid': h.transient_id, 'z': z, 'sfr': d['sfr']})
        # Host photometry → absolute magnitudes (needs the host redshift)
        # Filter metadata uses the in-process cache (extinction.filter_meta, avoiding decoding transmission every time)
        filters = filter_meta(sess)

        def _vega2ab(band):
            f = filters.get(band) or filters.get(str(band).lower())
            return (f['vega2ab'] or 0.0) if f else 0.0

        # Transient coordinates + the E(B-V) cache: prefetched in one shot, avoiding per-row sess.get(Transient) (N+1)
        t_rows = {r.id: r for r in sess.execute(
            select(Transient.id, Transient.ra, Transient.dec, Transient.gext_ebv)
            .where(Transient.id.in_([h.transient_id for h in hosts]))).all()}

        def _coords(h):
            if h.ra is not None and h.dec is not None:
                return h.ra, h.dec
            t = t_rows.get(h.transient_id)
            return (t.ra, t.dec) if t is not None else (None, None)

        def _ebv(h):
            "E(B-V) cache: must share the same coordinate source as _coords(h) returns, avoiding cross-coordinate-system lookups. Host ra/dec both present → cache on the host row (when NULL, correct_host_phot queries the dust map on the fly with the host coordinates); only when coordinates fall back to the transient → use the transient's row cache."
            if h.ra is not None and h.dec is not None:
                return h.gext_ebv
            t = t_rows.get(h.transient_id)
            return None if t is None else t.gext_ebv

        abs_mag_points = []
        # Distance-modulus batch warm-up (missed z vectorized in one call), after which every row's query hits the cache
        prewarm_distance_modulus([h.redshift for h in hosts])
        for h in hosts:
            z = h.redshift
            if z is None or z <= 0:
                continue
            dm = h.gext_distmod if h.gext_distmod is not None else distance_modulus(z)
            if dm is None:
                continue
            phot = h.photometry or []
            # When uncorrected rows exist, compute the correction once for the whole set (E(B-V)/filter coefficients already cached; no dust-map or filters-table re-queries)
            corr = None
            if any(isinstance(p, dict) and not p.get('gext_corr', False) for p in phot):
                ra, dec = _coords(h)
                res = correct_host_phot(sess, ra, dec, phot, ebv=_ebv(h))
                if res.get('ok'):
                    corr = res['rows']
            for idx, p in enumerate(phot):
                if not isinstance(p, dict):
                    continue
                band, mag = p.get('band'), p.get('mag')
                if not band or mag is None:
                    continue
                try:
                    mag = float(mag)
                except (TypeError, ValueError):
                    continue
                mag_raw = mag
                row_mag_sys = str(p.get('mag_sys') or 'AB')
                row_gext_corr = bool(p.get('gext_corr', False))
                # Galactic extinction correction (subtract A_λ before the magnitude-system conversion; magnitudes are additive, so the order is commutable)
                gext_applied = False
                gext_alambda = None
                if corr is not None and corr[idx]['applied']:
                    mag = corr[idx]['mag_corr']
                    gext_applied = True
                    gext_alambda = round(corr[idx]['A_lambda'], 4)
                mag_corr = mag
                mag_sys = row_mag_sys.strip().lower()
                if mag_sys == 'vega':
                    mag += _vega2ab(band)
                elif mag_sys not in ('ab', ''):
                    continue  # Other magnitude systems such as ST are not converted yet
                ul = bool(p.get('upperlimit'))
                err = p.get('mag_err')
                try:
                    err = float(err) if err is not None else None
                except (TypeError, ValueError):
                    err = None
                err_assumed = False
                if not ul and (err is None or err <= 0):
                    err, err_assumed = 0.2, True  # The default error 0.2 mag (returned only, never persisted)
                abs_mag_points.append({
                    'tid': h.transient_id, 'band': band, 'z': z,
                    'mag': round(mag, 4), 'abs_mag': round(mag - dm, 4),
                    'mag_err': err, 'err_assumed': err_assumed, 'upperlimit': ul,
                    'gext_applied': gext_applied, 'gext_Alambda': gext_alambda,
                    'mag_raw': round(mag_raw, 4), 'mag_corr': round(mag_corr, 4),
                    'mag_sys': row_mag_sys, 'gext_corr': row_gext_corr,
                })
        resp = jsonify({
            'n_hosts': n_hosts,
            'n_transients': n_transients,
            'coverage': (n_hosts / n_transients) if n_transients else 0,
            'n_with_spec_z': n_spec,
            'n_with_phot_z': n_phot,
            'm_star': m_star,
            'sfr': sfr,
            'm_star_points': m_star_points,
            'sfr_points': sfr_points,
            'abs_mag_points': abs_mag_points,
        })
        resp.set_etag(etag)
        resp.cache_control.no_cache = True   # Each request re-validates with If-None-Match; a hit returns 304 immediately
        return resp
    finally:
        sess.close()


@stats_bp.route('/tags', methods=['GET'])
def tag_counts():
    'Tag target counts + per-tag sub-tag target counts (tags/sub_tag are JSONB arrays)'
    sess = get_session()
    try:
        tag_rows = sess.execute(text(
            "SELECT t.tag, count(*) FROM transients,"
            " jsonb_array_elements_text(tags) AS t(tag) GROUP BY t.tag ORDER BY count(*) DESC"
        )).all()
        sub_rows = sess.execute(text(
            "SELECT t.tag, s.sub, count(*) FROM transients,"
            " jsonb_array_elements_text(tags) AS t(tag),"
            " jsonb_array_elements_text(sub_tag) AS s(sub)"
            " GROUP BY t.tag, s.sub ORDER BY t.tag, count(*) DESC"
        )).all()
        # Target counts without sub-tags (per tag), letting the frontend add "untagged"
        nosub_rows = sess.execute(text(
            "SELECT t.tag, count(*) FROM transients,"
            " jsonb_array_elements_text(tags) AS t(tag)"
            " WHERE (sub_tag IS NULL OR sub_tag = '[]'::jsonb) GROUP BY t.tag"
        )).all()
        sub_by_tag = {}
        for tag, sub, cnt in sub_rows:
            sub_by_tag.setdefault(tag, []).append({'sub_tag': sub, 'count': cnt})
        return jsonify({
            'tags': [{'tag': r[0], 'count': r[1]} for r in tag_rows],
            'sub_by_tag': sub_by_tag,
            'no_sub': {r[0]: r[1] for r in nosub_rows},
        })
    finally:
        sess.close()
