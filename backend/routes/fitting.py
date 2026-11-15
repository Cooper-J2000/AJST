'The afterglow fitting endpoints. GET /api/fitting/engines — the engine list (with configuration schemas, no auth needed). POST /api/fitting/jobs — submit a fitting job (login required). GET /api/fitting/jobs?transient_id= — the job list. GET /api/fitting/jobs/<id> — job details (config/parameters/warnings/file links). GET /api/fitting/jobs/<id>/files/<kind> — product files (kind = h5 | corner | lc_model | lc_plot | lc_ratio | metrics). POST /api/fitting/jobs/<id>/stop — interrupt a job (login required, only pending/running). DELETE /api/fitting/jobs/<id> — delete a job (login required, only done/failed/interrupted).'
import os

from flask import Blueprint, jsonify, request, abort, send_file

from app import get_session, require_auth, require_admin, current_username
from models import Transient, FittingResult
from fitting.engines import get_engine, list_engines
from fitting import jobs as fitting_jobs

fitting_bp = Blueprint('fitting', __name__)

_FILE_KINDS = {
    'h5': ('chain_record.h5', 'application/octet-stream'),
    'corner': ('corner.png', 'image/png'),
    'lc_model': ('lc_model.json', 'application/json'),
    'lc_plot': ('lc_plot.png', 'image/png'),
    'lc_ratio': ('lc_ratio_plot.png', 'image/png'),
    'metrics': ('metrics.txt', 'text/plain; charset=utf-8'),
}


def _job_brief(row):
    'Job list item'
    ed = row.extra_data or {}
    return {
        'id': row.id,
        'transient_id': row.transient_id,
        'model_name': row.model_name,
        'status': ed.get('status'),
        'chi2': row.chi_squared,
        'runtime_s': ed.get('runtime_s'),
        'created_at': row.created_at.isoformat() if row.created_at else None,
    }


def _job_detail(row):
    'Job details: config, result parameters, warnings, file links'
    ed = row.extra_data or {}
    d = _job_brief(row)
    d.update({
        'engine': ed.get('engine'),
        'config': ed.get('config'),
        'parameters': row.parameters or {},
        'error': ed.get('error'),
        'dof': ed.get('dof'),
        'bic': ed.get('bic'),
        'aic': ed.get('aic'),
        'warnings': ed.get('warnings') or [],
        'created_by': ed.get('created_by'),
        'files': {kind: f'/api/fitting/jobs/{row.id}/files/{kind}'
                  for kind in (ed.get('files') or {})},
    })
    return d


@fitting_bp.route('/engines', methods=['GET'])
def engines():
    "Engine list + each engine's configuration schema (model options/prior templates/sampling defaults)"
    return jsonify([{'name': e.name, 'label': e.label, 'schema': e.config_schema(),
                     'version': getattr(e, 'version', None)}
                    for e in list_engines()])


@fitting_bp.route('/jobs', methods=['POST'])
@require_auth
def submit_job():
    'Submit a fitting job: {transient_id, engine, config}'
    payload = request.get_json(force=True, silent=True) or {}
    transient_id = payload.get('transient_id')
    engine_name = payload.get('engine', 'vegas_unified')
    config = payload.get('config') or {}
    if not transient_id:
        abort(400, description='Missing transient_id')
    engine = get_engine(engine_name)
    if engine is None:
        abort(400, description=f"Unknown engine: {engine_name}")

    sess = get_session()
    try:
        if sess.get(Transient, transient_id) is None:
            abort(404, description=f"Transient does not exist: {transient_id}")
    finally:
        sess.close()

    # Configuration validity (model combination + priors)
    errors = engine.validate_config(config)
    if errors:
        return jsonify({'error': 'config is invalid.', 'details': errors}), 400

    # Data validation: has a redshift + has usable data points
    try:
        data = fitting_jobs.prepare_data(transient_id, config.get('data_selection'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    if data['n_points'] == 0:
        return jsonify({'error': 'No usable data points.', 'warnings': data['warnings']}), 400

    job_id = fitting_jobs.create_job(
        transient_id, engine_name, config,
        warnings=data['warnings'], created_by=current_username())
    return jsonify({'id': job_id})


@fitting_bp.route('/jobs', methods=['GET'])
def list_jobs():
    'Job list, filterable by transient_id (descending)'
    transient_id = request.args.get('transient_id')
    sess = get_session()
    try:
        q = sess.query(FittingResult)
        # Only afterglow fitting jobs are given (model_name shaped like engine:...); colon-less jobs like
        # sed_*/pcigale_host have their own tabs and are always filtered, with or without transient_id
        q = q.filter(FittingResult.model_name.like('%:%'))
        if transient_id:
            q = q.filter_by(transient_id=transient_id)
        rows = q.order_by(FittingResult.id.desc()).all()
        return jsonify([_job_brief(r) for r in rows
                        if (r.extra_data or {}).get('status')])
    finally:
        sess.close()


@fitting_bp.route('/jobs/<int:job_id>', methods=['GET'])
def job_detail(job_id):
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None or not (row.extra_data or {}).get('status'):
            abort(404, description='Job not found')
        return jsonify(_job_detail(row))
    finally:
        sess.close()


@fitting_bp.route('/jobs/<int:job_id>/files/<kind>', methods=['GET'])
def job_file(job_id, kind):
    'Product file download/view: h5 (download), corner (PNG), lc_model (JSON)'
    if kind not in _FILE_KINDS:
        abort(404, description=f"Unknown file type: {kind}")
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None:
            abort(404, description='Job not found')
        transient_id = row.transient_id
        files = (row.extra_data or {}).get('files') or {}
    finally:
        sess.close()
    if kind not in files:
        abort(404, description='This product does not exist (the job is not finished or generation failed)')
    fname, mimetype = _FILE_KINDS[kind]
    path = os.path.join(fitting_jobs.job_dir(transient_id, job_id), fname)
    if not os.path.exists(path):
        abort(404, description='File is missing')
    return send_file(path, mimetype=mimetype,
                     as_attachment=(kind == 'h5'), download_name=fname)


@fitting_bp.route('/jobs/<int:job_id>/stop', methods=['POST'])
@require_auth
def stop_job(job_id):
    'Interrupt an in-progress (pending/running) job: the status flips to interrupted immediately, sampling exits coroutine-style, no further computation, product files kept. Jobs whose model_name contains no colon (sed_*/pcigale_host etc.) do not belong to this endpoint; a 404 routes to their own subsystems.'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None or not (row.extra_data or {}).get('status'):
            abort(404, description='Job not found')
        if ':' not in (row.model_name or ''):
            abort(404, description='Job not found')
    finally:
        sess.close()
    if not fitting_jobs.stop_job(job_id):
        return jsonify({'error': 'The job has already finished and cannot be interrupted.'}), 409
    return jsonify({'status': 'ok', 'id': job_id})


@fitting_bp.route('/jobs/<int:job_id>', methods=['DELETE'])
@require_admin
def remove_job(job_id):
    ok, msg = fitting_jobs.delete_job(job_id)
    if not ok:
        code = 404 if msg == 'Job not found' else 400
        return jsonify({'error': msg}), code
    return jsonify({'status': 'ok', 'message': msg})
