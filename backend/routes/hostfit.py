'Host-galaxy fitting endpoints (pcigale / prospector dual engine). GET /api/hostfit/config — default configuration/available bands per engine (public). POST /api/hostfit/jobs — submit a fitting job (login required; config.engine selects the engine). GET /api/hostfit/jobs?transient_id= — job list (public). GET /api/hostfit/jobs/<id> — job details (public, with parameters). GET /api/hostfit/jobs/<id>/files/<kind> — products (results | sed_png | best_model | corner | log). DELETE /api/hostfit/jobs/<id> — delete a job (admins only)'
import os

from flask import Blueprint, jsonify, request, abort, send_file

from app import get_session, require_auth, require_admin, current_username
from models import Transient, FilterDef, FittingResult
from hostfit import jobs as hostfit_jobs

hostfit_bp = Blueprint('hostfit', __name__)

_engine_versions_cache = None


def _engine_versions():
    'Installed versions of the two engines (importlib.metadata; unavailable engines omit the key). Results cached in-process: versions do not change per request, avoiding a metadata scan on every config request.'
    global _engine_versions_cache
    if _engine_versions_cache is not None:
        return _engine_versions_cache
    import importlib.metadata
    versions = {}
    for key, dist in (('pcigale', 'pcigale'), ('prospector', 'astro-prospector')):
        try:
            versions[key] = importlib.metadata.version(dist)
        except Exception:
            pass
    _engine_versions_cache = versions
    return versions

_FILE_KINDS = {
    'results':    (os.path.join('out', 'results.txt'), 'text/plain', False),
    'sed_png':    ('sed.png', 'image/png', False),
    'best_model': (os.path.join('out', 'host_best_model.fits'),
                   'application/octet-stream', True),
    'corner':     ('corner.png', 'image/png', False),
    'log':        ('run.log', 'text/plain', False),
}
# prospector's results are at the job_dir root (results.txt), pcigale's under out/;
# job_file uniformly takes the relative path registered in extra_data.files, with _FILE_KINDS kept only as
# mimetype/download-method metadata (the registered path is authoritative, see job_file).

_DEFAULTS = {
    'tau_main': [1000, 3000, 5000],
    # age_main's default must cover to the universe's age: pcigale normalizes χ² by absolute-error weighting,
    # and when the grid is all young models the faintest band (e.g. NUV) pins the overall scaling, distorting the mass scale
    # with a terrible χ² (the 2026-09-18 hostfit_32 investigation). Models exceeding the universe's age are
    # set to NaN automatically by pcigale, safe at high redshift.
    'age_main': [100, 1000, 5000, 13000],
    'Av_ISM': [0.0, 0.3, 1.0],
    'z_min': 0.0, 'z_max': 2.0, 'z_step': 0.05,
}
_MODULES_BASE = 'sfhdelayed+bc03+dustatt_modified_CF00+redshifting'
# The frontend-tickable optional modules (config key → pcigale module name)
_OPTIONAL_MODULES = {'use_nebular': 'nebular', 'use_dl2014': 'dl2014'}

# prospector's default configuration (priors: mass[M☉] LogUniform / tau[Gyr] LogUniform /
# tage[Gyr], dust2[5500Å optical depth], logzsol TopHat)
_PROSPECTOR_DEFAULTS = {
    'priors': {
        'mass': [1e8, 1e12],
        'tage': [0.05, 13.0],
        'tau': [0.1, 30.0],
        'dust2': [0.0, 2.0],
        'logzsol': [-2.0, 0.19],
    },
    'sampler': 'dynesty',
    'dynesty': {'nlive': 100},
    'emcee': {'nwalkers': 32, 'niter': 3000, 'nburn': 500},
    'z_min': 0.0, 'z_max': 2.0,
}
_PROSPECTOR_OPTIONAL = {'use_nebular': 'nebular (nebular emission lines + continuum)',
                        'use_duste': 'dust_emission (infrared dust re-emission)',
                        'use_igm': 'IGM absorption (on by default)'}
_PROSPECTOR_SAMPLERS = ('dynesty', 'emcee')
_DYNESTY_NLIVE_MAX = 500
_DYNESTY_NLIVE_MIN = 10
_EMCEE_NWALKERS_MIN = 8
_EMCEE_NWALKERS_MAX = 128
_EMCEE_NITER_MIN = 100
_EMCEE_NITER_MAX = 20000

_MAG_SYSTEMS = ('ab', 'vega', 'st', 'stmag', '', None)


def _filter_has_curve(f):
    c = ((f.extra_data or {}).get('transmission')) or {}
    return bool(c.get('wl') and c.get('tr'))


def _job_brief(row):
    ed = row.extra_data or {}
    return {
        'id': row.id,
        'transient_id': row.transient_id,
        'engine': ed.get('engine') or ('prospector' if row.model_name == 'prospector_host'
                                       else 'pcigale'),
        'status': ed.get('status'),
        'mode': (ed.get('config') or {}).get('mode'),
        'chi_squared': row.chi_squared,
        'created_at': row.created_at.isoformat() if row.created_at else None,
    }


def _job_detail(row):
    ed = row.extra_data or {}
    d = _job_brief(row)
    d.update({
        'model_name': row.model_name,
        'config': ed.get('config'),
        'parameters': row.parameters or {},
        'error': ed.get('error'),
        'runtime_s': ed.get('runtime_s'),
        'warnings': ed.get('warnings') or [],
        'created_by': ed.get('created_by'),
        'files': {kind: f'/api/hostfit/jobs/{row.id}/files/{kind}'
                  for kind in (ed.get('files') or {})},
    })
    return d


@hostfit_bp.route('/config', methods=['GET'])
def get_config():
    'Default configuration + available band list per engine. pcigale available bands = has pcigale_name; prospector available bands = has a transmission curve.'
    sess = get_session()
    try:
        all_filters = sess.query(FilterDef).all()
        bands_pcg = sorted(f.id for f in all_filters
                           if (f.extra_data or {}).get('pcigale_name'))
        bands_prs = sorted(f.id for f in all_filters if _filter_has_curve(f))
    finally:
        sess.close()
    return jsonify({
        'pcigale': {'defaults': _DEFAULTS, 'modules': _MODULES_BASE,
                    'optional_modules': _OPTIONAL_MODULES,
                    'available_bands': bands_pcg},
        'prospector': {'defaults': _PROSPECTOR_DEFAULTS,
                       'optional_modules': _PROSPECTOR_OPTIONAL,
                       'available_bands': bands_prs},
        'versions': _engine_versions(),
    })


def _validate_photometry(config, sess, engine, errors):
    'Photometric-point validation shared by the two engines. Returns invalid_points (non-empty means 400). pcigale checks pcigale_name; prospector checks transmission-curve existence.'
    photometry = config.get('photometry')
    if not isinstance(photometry, list) or not photometry:
        errors.append('photometry must be a non-empty array [{band, mag, mag_err, mag_sys, source}]')
        photometry = []

    filters = {f.id: f for f in sess.query(FilterDef).all()}
    invalid_points = []
    seen_bands = set()
    for i, p in enumerate(photometry):
        if not isinstance(p, dict):
            invalid_points.append({'index': i, 'reason': 'Not an object.'})
            continue
        band = p.get('band')
        filt = filters.get(band)
        if engine == 'prospector':
            usable = filt is not None and _filter_has_curve(filt)
            if not usable:
                invalid_points.append({'index': i, 'band': band,
                                       'reason': 'Band has no transmission curve (prospector fitting not supported)'})
                continue
        else:
            pcg = (filt.extra_data or {}).get('pcigale_name') if filt else None
            if not pcg:
                invalid_points.append({'index': i, 'band': band,
                                       'reason': 'Band has no pcigale_name (pcigale fitting not supported)'})
                continue
        try:
            float(p.get('mag'))
        except (TypeError, ValueError):
            invalid_points.append({'index': i, 'band': band, 'reason': 'mag missing/invalid'})
            continue
        mag_sys = p.get('mag_sys')
        if isinstance(mag_sys, str):
            mag_sys = mag_sys.strip().lower()
        if mag_sys not in _MAG_SYSTEMS:
            invalid_points.append({'index': i, 'band': band,
                                   'reason': f"Invalid mag_sys: {p.get('mag_sys')!r}"})
            continue
        if p.get('mag_err') is not None:
            try:
                float(p['mag_err'])
            except (TypeError, ValueError):
                invalid_points.append({'index': i, 'band': band, 'reason': 'Invalid mag_err'})
                continue
        seen_bands.add(band)
    if len(seen_bands) < 4:
        errors.append(f"Fewer than 4 valid photometric bands (currently {len(seen_bands)})")
    return invalid_points


def _validate_prospector(config, errors):
    'prospector-engine-specific validation (sampler/sampling parameter caps/priors ranges/photoz z interval).'
    mode = config.get('mode', 'fixed')
    if mode == 'photoz':
        try:
            z_min, z_max = float(config['z_min']), float(config['z_max'])
            if not (z_max > z_min >= 0):
                raise ValueError
            config['z_min'], config['z_max'] = z_min, z_max
        except (KeyError, TypeError, ValueError):
            errors.append("mode='photoz' requires valid z_min/z_max (z_max > z_min >= 0)")

    sampler = config.get('sampler') or 'dynesty'
    if sampler not in _PROSPECTOR_SAMPLERS:
        errors.append(f"sampler must be one of {'/'.join(_PROSPECTOR_SAMPLERS)}")
        sampler = 'dynesty'
    config['sampler'] = sampler

    if sampler == 'dynesty':
        dyn = config.get('dynesty') or {}
        try:
            nlive = int(dyn.get('nlive') or _PROSPECTOR_DEFAULTS['dynesty']['nlive'])
            if not (_DYNESTY_NLIVE_MIN <= nlive <= _DYNESTY_NLIVE_MAX):
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"dynesty.nlive must be an integer in {_DYNESTY_NLIVE_MIN}~{_DYNESTY_NLIVE_MAX}")
            nlive = _PROSPECTOR_DEFAULTS['dynesty']['nlive']
        config['dynesty'] = {'nlive': nlive}
    else:
        em = config.get('emcee') or {}
        dft = _PROSPECTOR_DEFAULTS['emcee']
        try:
            nwalkers = int(em.get('nwalkers') or dft['nwalkers'])
            niter = int(em.get('niter') or dft['niter'])
            nburn = int(em.get('nburn') if em.get('nburn') is not None
                        else dft['nburn'])
            if not (_EMCEE_NWALKERS_MIN <= nwalkers <= _EMCEE_NWALKERS_MAX
                    and _EMCEE_NITER_MIN <= niter <= _EMCEE_NITER_MAX
                    and 0 <= nburn < niter):
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"Invalid emcee parameters (nwalkers {_EMCEE_NWALKERS_MIN}~{_EMCEE_NWALKERS_MAX}, niter {_EMCEE_NITER_MIN}~{_EMCEE_NITER_MAX}, 0 <= nburn < niter)")
            nwalkers, niter, nburn = dft['nwalkers'], dft['niter'], dft['nburn']
        config['emcee'] = {'nwalkers': nwalkers, 'niter': niter, 'nburn': nburn}

    priors = config.get('priors') or {}
    if not isinstance(priors, dict):
        errors.append('priors must be an object {参数名: [lo, hi]}')
        priors = {}
    dft_pr = _PROSPECTOR_DEFAULTS['priors']
    out_priors = {}
    for name, dft in dft_pr.items():
        pr = priors.get(name)
        if pr is None:
            out_priors[name] = list(dft)
            continue
        try:
            lo, hi = float(pr[0]), float(pr[1])
            if not (lo < hi and hi > 0):
                raise ValueError
        except (TypeError, ValueError, IndexError):
            errors.append(f"priors.{name} must be [lo, hi] with lo < hi and hi > 0")
            out_priors[name] = list(dft)
            continue
        out_priors[name] = [lo, hi]
    config['priors'] = out_priors

    # Optional component switches (nebular / duste / igm); igm on by default
    config['use_nebular'] = bool(config.get('use_nebular'))
    config['use_duste'] = bool(config.get('use_duste'))
    config['use_igm'] = bool(config.get('use_igm', True))


def _validate(payload, sess):
    'Validate the submission body, return (config, error_response). payload = {transient_id, config: {...}}; config may also be flat (compatibility). config.engine ∈ pcigale | prospector (default pcigale).'
    transient_id = payload.get('transient_id')
    if not transient_id:
        abort(400, description='Missing transient_id')
    if sess.get(Transient, transient_id) is None:
        abort(404, description=f"Transient does not exist: {transient_id}")

    config = payload.get('config')
    if not isinstance(config, dict):
        config = {k: v for k, v in payload.items() if k != 'transient_id'}

    errors = []
    engine = config.get('engine') or 'pcigale'
    if engine not in hostfit_jobs.ENGINES:
        return None, (jsonify({'error': f"Unknown fitting engine: {engine!r} (options: {'/'.join(hostfit_jobs.ENGINES)})"}), 400)

    mode = config.get('mode', 'fixed')
    if mode not in ('fixed', 'photoz'):
        errors.append("mode must be 'fixed' or 'photoz'")

    if mode == 'fixed':
        z = config.get('redshift')
        try:
            z = float(z)
            if z <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("mode='fixed' requires redshift, which must be > 0")

    if engine == 'pcigale':
        grid = config.get('grid') or {}
        for key in ('tau_main', 'age_main', 'Av_ISM'):
            vals = grid.get(key)
            if (not isinstance(vals, list) or not vals
                    or any(not isinstance(v, (int, float)) for v in vals)):
                errors.append(f"grid.{key} must be a non-empty numeric array")
        if mode == 'photoz':
            try:
                z_min, z_max = float(grid['z_min']), float(grid['z_max'])
                z_step = float(grid['z_step'])
                if not (z_max > z_min >= 0) or z_step <= 0:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                errors.append("mode='photoz' requires valid z_min/z_max/z_step in grid (z_max > z_min >= 0, z_step > 0)")
    else:
        _validate_prospector(config, errors)

    invalid_points = _validate_photometry(config, sess, engine, errors)

    if invalid_points:
        return None, (jsonify({'error': 'There are invalid photometric points.',
                               'invalid_points': invalid_points}), 400)
    if errors:
        return None, (jsonify({'error': 'config is invalid.', 'details': errors}), 400)
    config['mode'] = mode
    config['engine'] = engine
    if engine == 'pcigale':
        # Optional module switches (nebular / dl2014), off by default
        for key in _OPTIONAL_MODULES:
            config[key] = bool(config.get(key))
    return config, None


@hostfit_bp.route('/jobs', methods=['POST'])
@require_auth
def submit_job():
    payload = request.get_json(force=True, silent=True) or {}
    sess = get_session()
    try:
        config, err = _validate(payload, sess)
        if err:
            return err
        transient_id = payload['transient_id']
    finally:
        sess.close()
    job_id = hostfit_jobs.create_job(transient_id, config,
                                     created_by=current_username(),
                                     engine=config['engine'])
    return jsonify({'id': job_id, 'transient_id': transient_id,
                    'engine': config['engine'], 'status': 'pending'}), 201


@hostfit_bp.route('/jobs', methods=['GET'])
def list_jobs():
    transient_id = request.args.get('transient_id')
    sess = get_session()
    try:
        q = (sess.query(FittingResult)
             .filter(FittingResult.model_name.in_(hostfit_jobs.MODEL_NAMES)))
        if transient_id:
            q = q.filter_by(transient_id=transient_id)
        rows = q.order_by(FittingResult.id.desc()).all()
        return jsonify([_job_brief(r) for r in rows])
    finally:
        sess.close()


@hostfit_bp.route('/jobs/<int:job_id>', methods=['GET'])
def job_detail(job_id):
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None or row.model_name not in hostfit_jobs.MODEL_NAMES:
            abort(404, description='Job not found')
        return jsonify(_job_detail(row))
    finally:
        sess.close()


@hostfit_bp.route('/jobs/<int:job_id>/files/<kind>', methods=['GET'])
def job_file(job_id, kind):
    if kind not in _FILE_KINDS:
        abort(404, description=f"Unknown file type: {kind}")
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None or row.model_name not in hostfit_jobs.MODEL_NAMES:
            abort(404, description='Job not found')
        transient_id = row.transient_id
        files = (row.extra_data or {}).get('files') or {}
    finally:
        sess.close()
    if kind not in files:
        abort(404, description='This product does not exist (the job is not finished or generation failed)')
    # Relative paths follow the job's registration (pcigale's results/best_model are under out/,
    # prospector's results.txt/corner.png at the job_dir root)
    _default_rel, mimetype, as_attachment = _FILE_KINDS[kind]
    rel = files[kind]
    if os.path.isabs(rel) or '..' in rel.split('/'):
        abort(404, description='Invalid product path')
    path = os.path.join(hostfit_jobs.job_dir(transient_id, job_id), rel)
    if not os.path.exists(path):
        abort(404, description='File is missing')
    return send_file(path, mimetype=mimetype,
                     as_attachment=as_attachment,
                     download_name=os.path.basename(rel))


@hostfit_bp.route('/jobs/<int:job_id>', methods=['DELETE'])
@require_admin
def remove_job(job_id):
    ok, msg = hostfit_jobs.delete_job(job_id)
    if not ok:
        code = 404 if msg == 'Job not found' else 400
        return jsonify({'error': msg}), code
    return jsonify({'status': 'ok', 'message': msg})
