"The host-galaxy fitting job system (pcigale / prospector dual engine, modeled on fitting/jobs.py). - Job records land in the fitting_results table: model_name = 'pcigale_host' | 'prospector_host' (f'{engine}_host'), parameters = {'best': {...}, 'bayes': {...}, 'bayes_err': {...}}, chi_squared = the reduced chi2, extra_data = {engine: 'pcigale'|'prospector', config, status, error, runtime_s, warnings, files: {...}, created_by}, status ∈ pending | running | done | failed | interrupted. - Product files are stored under backend/fitting_store/<transient_id>/hostfit_<job_id>/."
import os
import shutil
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from app import get_session
from models import FittingResult
from hostfit import runner

_STORE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'fitting_store')

MODEL_NAME = 'pcigale_host'  # Legacy reference; new code should use MODEL_NAMES
MODEL_NAMES = ('pcigale_host', 'prospector_host')
ENGINES = ('pcigale', 'prospector')

# The single-worker serial queue
_pool = ThreadPoolExecutor(max_workers=1)


def job_dir(transient_id, job_id):
    return os.path.join(_STORE_ROOT, str(transient_id), f'hostfit_{job_id}')


def _set_status(sess, row, status, **extra):
    'Update extra_data (JSONB needs full reassignment to be tracked)'
    ed = dict(row.extra_data or {})
    ed['status'] = status
    ed.update(extra)
    row.extra_data = ed
    sess.commit()


def create_job(transient_id, config, created_by=None, engine='pcigale'):
    'Create the job (pending) and enqueue it, returning the job id. The caller must have completed validation.'
    if engine not in ENGINES:
        raise ValueError(f"Unknown fitting engine: {engine!r}")
    sess = get_session()
    try:
        row = FittingResult(
            transient_id=transient_id,
            model_name=f'{engine}_host',
            parameters={},
            chi_squared=None,
            extra_data={
                'engine': engine,
                'config': config,
                'status': 'pending',
                'error': None,
                'runtime_s': None,
                'warnings': [],
                'files': {},
                'created_by': created_by,
            })
        sess.add(row)
        sess.commit()
        job_id = row.id
    finally:
        sess.close()
    _pool.submit(_run_job, job_id)
    return job_id


def _update_status(job_id, status, **extra):
    'Update job status with a fresh session (short-session mode: no connection held while pcigale runs)'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is not None:
            _set_status(sess, row, status, **extra)
    finally:
        sess.close()


def _fail_job(job_id, err):
    'Failure write-back: a fresh session writes failed; on failure again, fall back to writing interrupted'
    try:
        _update_status(job_id, 'failed', error=err)
        return
    except Exception:
        pass
    try:
        _update_status(job_id, 'interrupted',
                       error=err + '（failed 状态回写失败，按 interrupted 兜底）')
    except Exception:
        pass  # The database persistently unavailable; only service restart's mark_interrupted can clean up


def _run_job(job_id):
    'worker: pending → running → done/failed (short-session mode, same rationale as fitting/jobs)'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None or row.model_name not in MODEL_NAMES:
            return
        ed = dict(row.extra_data or {})
        transient_id = row.transient_id
        model_name = row.model_name
    finally:
        sess.close()
    # Dispatch to the right executor by extra_data.engine (default inferred from model_name)
    engine = ed.get('engine')
    if engine not in ENGINES:
        engine = 'prospector' if model_name == 'prospector_host' else 'pcigale'
    workdir = job_dir(transient_id, job_id)
    os.makedirs(workdir, exist_ok=True)
    t0 = time.time()
    with open(os.path.join(workdir, 'run.log'), 'a', encoding='utf-8') as lf:
        def log(msg):
            lf.write(str(msg) + '\n')
            lf.flush()
        log(f'===== hostfit job {job_id} (transient {transient_id}, '
            f'engine={engine}) 开始 =====')
        try:
            _update_status(job_id, 'running')
            if engine == 'prospector':
                from hostfit import runner_prospector as _runner
                files_kinds = (('results', 'results.txt'),
                               ('sed_png', 'sed.png'),
                               ('corner', 'corner.png'),
                               ('log', 'run.log'))
            else:
                _runner = runner
                files_kinds = (('results', os.path.join('out', 'results.txt')),
                               ('sed_png', 'sed.png'),
                               ('best_model', os.path.join('out', 'host_best_model.fits')),
                               ('log', 'run.log'))
            result = _runner.run(job_id, ed.get('config') or {}, log, workdir=workdir)
            files = {}
            for kind, rel in files_kinds:
                if os.path.exists(os.path.join(workdir, rel)):
                    files[kind] = rel
            sess = get_session()
            try:
                row = sess.get(FittingResult, job_id)
                if row is None:
                    return
                row.parameters = result['params']
                row.chi_squared = result['chi2']
                _set_status(sess, row, 'done',
                            runtime_s=round(time.time() - t0, 2),
                            warnings=result.get('warnings') or [],
                            files=files, error=None)
            finally:
                sess.close()
            log('===== 任务完成 =====')
        except Exception as e:
            log('\n===== 任务失败 =====\n' + traceback.format_exc())
            _fail_job(job_id, str(e))


def mark_interrupted():
    'Called at service startup: leftover running/pending jobs are all marked interrupted'
    sess = get_session()
    try:
        n = 0
        for row in sess.query(FittingResult).filter(
                FittingResult.model_name.in_(MODEL_NAMES)).all():
            ed = row.extra_data or {}
            if ed.get('status') in ('running', 'pending'):
                ed = dict(ed)
                ed['status'] = 'interrupted'
                ed['error'] = ed.get('error') or 'Service restarted; job interrupted'
                row.extra_data = ed
                n += 1
        if n:
            sess.commit()
        return n
    finally:
        sess.close()


def delete_job(job_id):
    'Delete a job (only done/failed/interrupted). Returns (ok, message).'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None or row.model_name not in MODEL_NAMES:
            return False, 'Job not found'
        status = (row.extra_data or {}).get('status')
        if status in ('pending', 'running'):
            return False, 'The job is queued/running and cannot be deleted'
        transient_id = row.transient_id
        sess.delete(row)
        sess.commit()
    finally:
        sess.close()
    d = job_dir(transient_id, job_id)
    shutil.rmtree(d, ignore_errors=True)
    parent = os.path.dirname(d)
    try:
        os.rmdir(parent)  # Clean up the source directory too when empty; skip when not
    except OSError:
        pass
    return True, 'Deleted.'
