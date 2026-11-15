"The transient SED analysis endpoints (the structure copied from routes/hostfit.py). GET /api/sed/epochs?transient_id=&min_bands=&dt_frac= — epoch suggestions (public, synchronous). POST /api/sed/build — build an SED synchronously (public). GET /api/sed/models — the model list + parameter schema (public). POST /api/sed/jobs — submit a fitting job (login required). GET /api/sed/jobs?transient_id= — the job list (public). GET /api/sed/jobs/<id> — job details (public, with parameters). GET /api/sed/jobs/<id>/files/<kind> — product files (public). POST /api/sed/jobs/<id>/stop — interrupt a job (login required, only pending/running). DELETE /api/sed/jobs/<id> — delete a job (admins only). POST /api/sed/closure — M3 closure-relation diagnostics (public, synchronous; optional q injection index). POST /api/sed/closure_plot — the M3 α–β diagnostic plot PNG (public, synchronous; optional q). GET /api/sed/closure_relations — M3's coefficient table JSON (public). POST /api/sed/bolometric — M5's pseudo-Boltzmann light curve (public, synchronous)."
import math
import os

from flask import Blueprint, jsonify, request, abort, send_file, Response

from app import get_session, require_auth, require_admin, current_username
from models import Transient, FittingResult
from sedfit import builder as sed_builder
from sedfit import jobs as sed_jobs
from sedfit import laws as sed_laws
from sedfit import models as sed_models
from sedfit import closure as sed_closure
from sedfit import bolometric as sed_bolometric

sedfit_bp = Blueprint('sedfit', __name__)

_FILE_KINDS = {
    'sed_png':    ('sed.png', 'image/png', False),
    'corner':     ('corner.png', 'image/png', False),
    'result':     ('result.json', 'application/json', False),
    'sed_csv':    ('sed.csv', 'text/csv', True),
    'series_csv': ('series.csv', 'text/csv', True),
    'trl_png':    ('trl.png', 'image/png', False),
    'series_png': ('series.png', 'image/png', False),
    'h5':         ('chain_record.h5', 'application/octet-stream', True),
    'log':        ('run.log', 'text/plain', False),
}

_SED_LIKE = 'sed\\_%'


def _sed_query(sess):
    return (sess.query(FittingResult)
            .filter(FittingResult.model_name.like(_SED_LIKE, escape='\\')))


def _job_brief(row):
    ed = row.extra_data or {}
    return {
        'id': row.id,
        'transient_id': row.transient_id,
        'model_name': row.model_name,
        'status': ed.get('status'),
        't_sel': (ed.get('config') or {}).get('t_sel'),
        'chi_squared': row.chi_squared,
        'created_at': row.created_at.isoformat() if row.created_at else None,
    }


def _job_detail(row):
    ed = row.extra_data or {}
    d = _job_brief(row)
    d.update({
        'config': ed.get('config'),
        'parameters': row.parameters or {},
        'error': ed.get('error'),
        'runtime_s': ed.get('runtime_s'),
        'dof': ed.get('dof'), 'bic': ed.get('bic'), 'aic': ed.get('aic'),
        'warnings': ed.get('warnings') or [],
        'epochs': ed.get('epochs'),
        'lambda_coverage': ed.get('lambda_coverage'),
        'result_meta': ed.get('result_meta'),
        'derived': ed.get('derived'),
        'created_by': ed.get('created_by'),
        'files': {kind: f'/api/sed/jobs/{row.id}/files/{kind}'
                  for kind in (ed.get('files') or {})},
    })
    return d


def _get_sed_job(sess, job_id):
    row = sess.get(FittingResult, job_id)
    if row is None or not (row.model_name or '').startswith(
            sed_models.MODEL_NAME_PREFIX):
        abort(404, description='Job not found')
    return row


@sedfit_bp.route('/epochs', methods=['GET'])
def epochs():
    'Epoch suggestions: list available epochs by (min_bands, dt_frac) (§3-M1 auxiliary endpoint)'
    transient_id = request.args.get('transient_id')
    if not transient_id:
        abort(400, description='Missing transient_id')
    try:
        min_bands = int(request.args.get('min_bands', 3))
        dt_frac = float(request.args.get('dt_frac', 0.1))
        max_epochs = int(request.args.get('max_epochs', 20))
    except (TypeError, ValueError):
        abort(400, description='Invalid min_bands/dt_frac/max_epochs parameters')
    sess = get_session()
    try:
        if sess.get(Transient, transient_id) is None:
            abort(404, description=f"Transient does not exist: {transient_id}")
        return jsonify({'transient_id': transient_id,
                        'epochs': sed_builder.suggest_epochs(
                            sess, transient_id, min_bands=min_bands,
                            dt_frac=dt_frac, max_epochs=max_epochs)})
    finally:
        sess.close()


@sedfit_bp.route('/build', methods=['POST'])
def build():
    'M1 synchronous build: body {transient_id, t_sel, dt?, mode?, bands?, use_gext?, upperlimits?, k_correct?, z_override?}, returns the SED table + metadata'
    payload = request.get_json(force=True, silent=True) or {}
    transient_id = payload.get('transient_id')
    if not transient_id:
        abort(400, description='Missing transient_id')
    try:
        t_sel = float(payload.get('t_sel'))
    except (TypeError, ValueError):
        abort(400, description='t_sel is required and must be a number (days, relative to t0)')
    if t_sel <= 0:
        abort(400, description='t_sel must be > 0')
    sess = get_session()
    try:
        if sess.get(Transient, transient_id) is None:
            abort(404, description=f"Transient does not exist: {transient_id}")
        try:
            result = sed_builder.build_sed(
                sess, transient_id, t_sel, dt=payload.get('dt'),
                mode=payload.get('mode', 'window'),
                bands=payload.get('bands'),
                use_gext=payload.get('use_gext', True),
                upperlimits=payload.get('upperlimits', 'exclude'),
                k_correct=payload.get('k_correct', False),
                z_override=payload.get('z_override'))
        except ValueError as e:
            abort(400, description=str(e))
        return jsonify(result)
    finally:
        sess.close()


@sedfit_bp.route('/models', methods=['GET'])
def model_list():
    'Model list + parameter schema (for the frontend to render forms dynamically)'
    return jsonify({
        'models': [sed_models.describe(k) for k in sed_models.MODELS],
        'series': {'key': sed_models.SERIES_KEY,
                   'model_name': sed_models.model_name_of(sed_models.SERIES_KEY),
                   'label': 'Multi-epoch single-blackbody batch (T/R/L(t) time series)',
                   'config_options': {
                       'epochs': "a list of t_days or 'auto'",
                       'n_epochs': "when 'auto', the number of epochs taken at equal logarithmic spacing (default 12)",
                       'min_bands': "when 'auto', the minimum number of bands per epoch (default 3)",
                       'series_nsteps': 'number of MCMC steps per epoch (default 2000)',
                       'series_nburn': 'burn-in per epoch (default 800)',
                   }},
        'laws': sed_laws.list_laws(),
        'defaults': {'nsteps': 5000, 'nburn': 2000, 'n_workers': 4,
                     'mode': 'window', 'upperlimits': 'exclude',
                     'use_gext': True, 'bandpass': True},
    })


# The sampling-parameter caps (aligned with fitting/engines/vegas_unified.py's _NSTEPS_MAX/_NPOOL_MAX:
# a single-worker serial queue, and unbounded nsteps would occupy the queue for days)
_NSTEPS_MAX = 200000
_NWORKERS_MAX = 8


def _pos_int(config, key):
    'config[key] (if present) must be a positive integer; returns int or None; invalid → abort 400'
    v = config.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) \
            or not math.isfinite(v) or int(v) != v or v < 1:
        abort(400, description=f"{key} must be a positive integer, got {v!r}")
    return int(v)


def _validate_sampler(config):
    'Sampling-parameter bounds validation: nsteps/series_nsteps ≤ _NSTEPS_MAX, n_workers ≤ 8, nburn ≥100 and < nsteps (series short chains relax to series_nburn ≥50).'
    nsteps = _pos_int(config, 'nsteps')
    nburn = _pos_int(config, 'nburn')
    n_workers = _pos_int(config, 'n_workers')
    s_nsteps = _pos_int(config, 'series_nsteps')
    s_nburn = _pos_int(config, 'series_nburn')
    if nsteps is not None and nsteps > _NSTEPS_MAX:
        abort(400, description=f"nsteps exceeds the upper limit {_NSTEPS_MAX} (single-worker serial queue; oversized jobs would block the queue)")
    if s_nsteps is not None and s_nsteps > _NSTEPS_MAX:
        abort(400, description=f"series_nsteps exceeds the upper limit {_NSTEPS_MAX} (single-worker serial queue; oversized jobs would block the queue)")
    if n_workers is not None and n_workers > _NWORKERS_MAX:
        abort(400, description=f"n_workers exceeds the upper limit {_NWORKERS_MAX}")
    eff_nsteps = nsteps if nsteps is not None else 5000
    if nburn is not None:
        if nburn < 100:
            abort(400, description='nburn must be ≥ 100 (samples are untrustworthy when burn-in is too short)')
        if nburn >= eff_nsteps:
            abort(400, description=f"nburn ({nburn}) must be less than nsteps ({eff_nsteps}), otherwise no samples remain after burn-in")
    eff_s_nsteps = s_nsteps if s_nsteps is not None else 2000
    if s_nburn is not None:
        if s_nburn < 50:
            abort(400, description='series_nburn must be ≥ 50 (lower limit relaxed for short series chains)')
        if s_nburn >= eff_s_nsteps:
            abort(400, description=f"series_nburn ({s_nburn}) must be less than series_nsteps ({eff_s_nsteps})")


def _validate_job(payload, sess):
    'Submission validation: source exists, model known, sampling parameter caps, epochs with ≥3 valid bands, all-upper-limit epochs refused'
    transient_id = payload.get('transient_id')
    if not transient_id:
        abort(400, description='Missing transient_id')
    if sess.get(Transient, transient_id) is None:
        abort(404, description=f"Transient does not exist: {transient_id}")

    config = payload.get('config')
    if not isinstance(config, dict):
        config = {k: v for k, v in payload.items() if k != 'transient_id'}
    config = dict(config)

    model_key = config.get('model', 'powerlaw_dust')
    if model_key != sed_models.SERIES_KEY and model_key not in sed_models.MODELS:
        abort(400, description=f"Unknown model: {model_key} (available: {sorted(sed_models.MODELS)} or {sed_models.SERIES_KEY})")
    law = (config.get('law') or 'smc').lower()
    if law not in {l['name'] for l in sed_laws.list_laws()}:
        abort(400, description=f"Unknown extinction law: {law}")

    _validate_sampler(config)
    # An explicitly empty bands list = the user selected no bands; refuse submission (distinct from the default None = unrestricted)
    if config.get('bands') is not None:
        if not isinstance(config['bands'], list):
            abort(400, description='bands must be a list of band names')
        if not config['bands']:
            abort(400, description='Select at least one band')

    if model_key == sed_models.SERIES_KEY:
        epochs = config.get('epochs', 'auto')
        if epochs != 'auto':
            if (not isinstance(epochs, list) or not epochs
                    or any(not isinstance(e, (int, float)) or e <= 0
                           for e in epochs)):
                abort(400, description="epochs must be a list of positive t_days or 'auto'")
            config['epochs'] = [float(e) for e in epochs]
        return model_key, config

    # Single epoch: actually build once for data validation (synchronous, millisecond-scale)
    try:
        t_sel = float(config.get('t_sel'))
    except (TypeError, ValueError):
        abort(400, description='for single-epoch jobs, config.t_sel is required and must be a number (days)')
    if t_sel <= 0:
        abort(400, description='t_sel must be > 0')
    try:
        sed = sed_builder.build_sed(
            sess, transient_id, t_sel, dt=config.get('dt'),
            mode=config.get('mode', 'window'), bands=config.get('bands'),
            use_gext=config.get('use_gext', True),
            upperlimits=config.get('upperlimits', 'exclude'),
            z_override=config.get('z_override'))
    except ValueError as e:
        abort(400, description=str(e))
    det = [p for p in sed['points'] if not p['is_ul']]
    if not det:
        abort(400, description='This epoch consists entirely of upper-limit points; cannot fit')
    if len({p['band'] for p in det}) < 3:
        abort(400, description=f"Fewer than 3 valid detection bands (currently {len({p['band'] for p in det})})")
    # The degrees-of-freedom pre-check: detected points must outnumber free parameters (the blackbody parameter set changes with z's presence,
    # so assemble a temporary config from the build result's actual z to compute it)
    cfg = dict(config)
    cfg['z'] = sed.get('z')
    n_free = len(sed_models.MODELS[model_key].param_defs(cfg))
    if len(det) < n_free + 1:
        abort(400, description=f"Not enough detection points: {len(det)} points vs {n_free} free parameters (zero degrees of freedom, cannot fit); please switch to GP interpolation mode, widen the time window, or add bands")
    return model_key, config


@sedfit_bp.route('/jobs', methods=['POST'])
@require_auth
def submit_job():
    payload = request.get_json(force=True, silent=True) or {}
    sess = get_session()
    try:
        model_key, config = _validate_job(payload, sess)
        transient_id = payload['transient_id']
    finally:
        sess.close()
    job_id = sed_jobs.create_job(transient_id, model_key, config,
                                 created_by=current_username())
    return jsonify({'id': job_id, 'transient_id': transient_id,
                    'model_name': sed_models.model_name_of(model_key),
                    'status': 'pending'}), 201


@sedfit_bp.route('/jobs', methods=['GET'])
def list_jobs():
    transient_id = request.args.get('transient_id')
    sess = get_session()
    try:
        q = _sed_query(sess)
        if transient_id:
            q = q.filter_by(transient_id=transient_id)
        rows = q.order_by(FittingResult.id.desc()).all()
        return jsonify([_job_brief(r) for r in rows])
    finally:
        sess.close()


@sedfit_bp.route('/jobs/<int:job_id>', methods=['GET'])
def job_detail(job_id):
    sess = get_session()
    try:
        return jsonify(_job_detail(_get_sed_job(sess, job_id)))
    finally:
        sess.close()


@sedfit_bp.route('/jobs/<int:job_id>/files/<kind>', methods=['GET'])
def job_file(job_id, kind):
    if kind not in _FILE_KINDS:
        abort(404, description=f"Unknown file type: {kind}")
    sess = get_session()
    try:
        row = _get_sed_job(sess, job_id)
        transient_id = row.transient_id
        files = (row.extra_data or {}).get('files') or {}
    finally:
        sess.close()
    if kind not in files:
        # run.log is written when the job starts (including failed jobs); when unregistered, fall back to disk existence
        if not (kind == 'log' and os.path.exists(
                os.path.join(sed_jobs.job_dir(transient_id, job_id), 'run.log'))):
            abort(404, description='This product does not exist (the job is not finished or generation failed)')
    rel, mimetype, as_attachment = _FILE_KINDS[kind]
    path = os.path.join(sed_jobs.job_dir(transient_id, job_id), rel)
    if not os.path.exists(path):
        abort(404, description='File is missing')
    return send_file(path, mimetype=mimetype,
                     as_attachment=as_attachment,
                     download_name=os.path.basename(rel))


@sedfit_bp.route('/jobs/<int:job_id>/stop', methods=['POST'])
@require_auth
def stop_job(job_id):
    'Interrupt an in-progress (pending/running) SED job: the status flips to interrupted immediately, sampling exits coroutine-style, no further computation, product files kept'
    sess = get_session()
    try:
        _get_sed_job(sess, job_id)   # Absent/not an SED job → 404
    finally:
        sess.close()
    if not sed_jobs.stop_job(job_id):
        return jsonify({'error': 'The job has already finished and cannot be interrupted.'}), 409
    return jsonify({'status': 'ok', 'id': job_id})


@sedfit_bp.route('/jobs/<int:job_id>', methods=['DELETE'])
@require_admin
def remove_job(job_id):
    ok, msg = sed_jobs.delete_job(job_id)
    if not ok:
        code = 404 if msg == 'Job not found' else 400
        return jsonify({'error': msg}), code
    return jsonify({'status': 'ok', 'message': msg})


# M3: closure-relation diagnostics (pure computation, synchronous, public)

def _parse_closure_payload():
    'Parse/validate {alpha, alpha_err, beta, beta_err, q?}; invalid → abort 400. q is the optional energy-injection index (L∝t^q, 0≤q<1), default None (injection entries excluded).'
    payload = request.get_json(force=True, silent=True) or {}
    try:
        alpha = float(payload.get('alpha'))
        beta = float(payload.get('beta'))
    except (TypeError, ValueError):
        abort(400, description='alpha and beta are required and must be numbers')
    try:
        alpha_err = float(payload.get('alpha_err', 0.0) or 0.0)
        beta_err = float(payload.get('beta_err', 0.0) or 0.0)
    except (TypeError, ValueError):
        abort(400, description='alpha_err/beta_err must be numbers')
    if not all(math.isfinite(v) for v in (alpha, beta, alpha_err, beta_err)):
        abort(400, description='alpha/beta and their uncertainties must be finite numbers')
    if alpha_err < 0 or beta_err < 0:
        abort(400, description='Uncertainties must be ≥ 0')
    q = payload.get('q')
    if q is not None:
        try:
            q = float(q)
        except (TypeError, ValueError):
            abort(400, description='q (energy injection index) must be a number')
        if not math.isfinite(q) or not 0.0 <= q < 1.0:
            abort(400, description=f"q (energy injection index) must satisfy 0 ≤ q < 1, got {q}")
    return alpha, alpha_err, beta, beta_err, q


@sedfit_bp.route('/closure', methods=['POST'])
def closure_diagnose():
    'M3 closure-relation diagnostics: body {alpha, alpha_err, beta, beta_err, q?} → ranking table'
    alpha, alpha_err, beta, beta_err, q = _parse_closure_payload()
    return jsonify(sed_closure.diagnose(alpha, alpha_err, beta, beta_err, q=q))


@sedfit_bp.route('/closure_plot', methods=['POST'])
def closure_plot():
    'M3 α–β diagnostic plot: same body as closure → PNG (image/png)'
    alpha, alpha_err, beta, beta_err, q = _parse_closure_payload()
    png = sed_closure.make_plot(alpha, alpha_err, beta, beta_err, q=q)
    return Response(png, mimetype='image/png')


@sedfit_bp.route('/closure_relations', methods=['GET'])
def closure_relations():
    "M3 coefficient table JSON (for the frontend's review display)"
    return jsonify(sed_closure.load_table())


# M5: the pseudo-Boltzmann light curve (synchronous, public, capped by max_epochs)

@sedfit_bp.route('/bolometric', methods=['POST'])
def bolometric():
    'M5 pseudo-Boltzmann light curve: body {transient_id, epochs?, mode?, dt_frac?, z_override?, bc_sample?, max_epochs?}. epochs is a t_days list, default auto.'
    payload = request.get_json(force=True, silent=True) or {}
    transient_id = payload.get('transient_id')
    if not transient_id:
        abort(400, description='Missing transient_id')
    epochs = payload.get('epochs')
    if epochs is not None:
        if (not isinstance(epochs, list) or not epochs
                or any(not isinstance(e, (int, float)) or e <= 0
                       for e in epochs)):
            abort(400, description='epochs must be a non-empty list of positive t_days')
    try:
        dt_frac = float(payload.get('dt_frac', 0.1))
        max_epochs = int(payload.get('max_epochs', 30))
    except (TypeError, ValueError):
        abort(400, description='Invalid dt_frac/max_epochs parameters')
    if dt_frac <= 0:
        abort(400, description='dt_frac must be > 0')
    max_epochs = max(1, min(max_epochs, 30))  # Each epoch includes a grid fit; a hard cap of 30
    sess = get_session()
    try:
        if sess.get(Transient, transient_id) is None:
            abort(404, description=f"Transient does not exist: {transient_id}")
        try:
            result = sed_bolometric.pseudo_bolometric(
                sess, transient_id, epochs=epochs,
                mode=payload.get('mode', 'window'), dt_frac=dt_frac,
                z_override=payload.get('z_override'),
                bc_sample=payload.get('bc_sample', 'all'),
                max_epochs=max_epochs)
        except ValueError as e:
            abort(400, description=str(e))
        return jsonify(result)
    finally:
        sess.close()
