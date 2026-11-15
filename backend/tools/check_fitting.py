#!/usr/bin/env python3
'Afterglow fitting subsystem end-to-end verification script. Flow: 1. prepare_data(GRB201103B) data summary. 2. config_schema / validate_config on valid and invalid combinations (vegas_unified, 8 cases). 3. test_client through the full API flow: log in → engines → submit a small-scale fit (fs + tophat + ism + smc extinction, nsteps=400 nburn=200 npool=4) → poll → details → the three product files → DELETE. 4. Physical plausibility checks: E_iso ∈ [1e50, 1e55], p ∈ [2, 3], A_V ∈ [0, 2], chi2 finite. Usage: python tools/check_fitting.py [--skip-fit]'
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# This script is an internal end-to-end check tool strongly coupled to this machine's database: it hard-depends on GRB201103B
# (z=1.105, multi-band with upper limits) existing in the catalog; confirm that source is present before running in a new environment.
TRANSIENT = 'GRB201103B'
FIT_CONFIG = {
    'model': 'fs', 'jet': 'tophat', 'medium': 'ism', 'extinction': 'smc',
    'sampler': {'nsteps': 400, 'nburn': 200, 'top_k': 10, 'npool': 4},
}
POLL_INTERVAL = 10
POLL_TIMEOUT = 1800  # A 30-minute cap

failures = []


def check(name, cond, detail=''):
    tag = 'PASS' if cond else 'FAIL'
    print(f'[{tag}] {name}' + (f'  {detail}' if detail else ''))
    if not cond:
        failures.append(name)


def _case_name(model, jet='tophat', medium='ism', extinction='none'):
    "Four axes → case name (same rule as the engine's _case_name)"
    parts = [model]
    if jet != 'tophat':
        parts.append(jet)
    if medium == 'wind':
        parts.append('wind')
    if extinction != 'none':
        parts.append(extinction)
    return '_'.join(parts)


def main():
    skip_fit = '--skip-fit' in sys.argv

    # ── 1. prepare_data ──
    print('== 1. prepare_data ==')
    from fitting.jobs import prepare_data
    d = prepare_data(TRANSIENT)
    print(f"z={d['z']}  n_points={d['n_points']}  bands={len(d['bands'])}")
    for b in d['bands']:
        print(f"  {b['band']:8s} nu={b['nu']:.3e}  n={len(b['t'])} "
              f"(UL {sum(b['is_ul'])})")
    print('warnings:', d['warnings'])
    check('Redshift is 1.105', abs(d['z'] - 1.105) < 1e-9)
    check('Number of data points > 50', d['n_points'] > 50, f"n={d['n_points']}")
    check('Multiple bands', len(d['bands']) >= 5)
    check('Contains upper-limit points', any(any(b['is_ul']) for b in d['bands']))
    check('Detection-point fluxes are positive', all(f > 0 for b in d['bands']
                              for f, ul in zip(b['f'], b['is_ul']) if not ul))
    check('Upper-limit points have f=0', all(f == 0 for b in d['bands']
                          for f, ul in zip(b['f'], b['is_ul']) if ul))

    # 2. schema / validation
    print('== 2. config_schema / validate_config ==')
    from fitting.engines import get_engine, list_engines
    eng = get_engine('vegas_unified')
    check('The engine is registered', eng is not None)
    check('vegas_fs is retired', get_engine('vegas_fs') is None)
    check('Only vegas_unified is registered',
          [e.name for e in list_engines()] == ['vegas_unified'])
    schema = eng.config_schema()
    json.dumps(schema)
    check('The schema is JSON-serializable', True)
    opts = schema['options']
    check('The four physical axes', set(opts) == {'model', 'jet', 'medium', 'extinction'},
          str({k: len(v) for k, v in opts.items()}))
    check('The schema contains default priors', 'E_iso' in schema['default_config']['priors'])

    # Combination coverage: exactly 8 of the 224 four-axis combinations are unavailable, those with fs_inject+powerlaw_wing
    import itertools
    pbc = schema['priors_by_case']
    missing = [_case_name(m, j, md, e)
               for m, j, md, e in itertools.product(
                   opts['model'], opts['jet'], opts['medium'], opts['extinction'])
               if _case_name(m, j, md, e) not in pbc]
    check('Available combinations 216 = 224 - 8', len(pbc) == 216 and len(missing) == 8,
          f"Missing: {missing}")
    check('The missing combinations are all fs_inject+powerlaw_wing',
          all(n.startswith('fs_inject_powerlaw_wing') for n in missing))

    # All 216 combinations' default configurations are valid
    bad = {n: eng.validate_config({'case': n}) for n in pbc}
    bad = {n: e for n, e in bad.items() if e}
    check('All combinations have valid default configurations', not bad, str(dict(list(bad.items())[:3])))
    check('Valid combination fs+tophat+ism+smc (host extinction)',
          eng.validate_config(dict(FIT_CONFIG)) == [])
    errs = eng.validate_config({'model': 'fs_inject', 'jet': 'powerlaw_wing',
                                'medium': 'ism', 'extinction': 'none'})
    check('Unsupported combination → explicit error', len(errs) > 0 and 'Not supported' in errs[0],
          errs[0][:70] if errs else '')
    errs = eng.validate_config({'model': 'fs', 'jet': 'warp'})
    check('Unknown jet → error', len(errs) > 0, errs[0][:60])
    check('The old alias two_comp_fs is compatible',
          eng.validate_config({'case': 'two_comp_fs'}) == [])
    errs = eng.validate_config({'case': 'fs',
                                'priors': {'L0': {'min': 1e46, 'max': 1e52,
                                                  'scale': 'log'}}})
    check('Magnetar parameters stuffed into an fs configuration → error', len(errs) > 0, errs[0][:60])
    errs = eng.validate_config({'case': 'fs',
                                'priors': {'E_iso': {'min': -1, 'max': 1e55,
                                                     'scale': 'log'}}})
    check('log prior with min<=0 → error', len(errs) > 0)
    # Constraint dispatch: two_component jets and the frs_plus_fs topology take the custom wrapper
    ci = schema['case_info']
    check('The two_component combination goes through custom',
          ci['fs_two_component']['engine'] == 'custom' and
          ci['fs_two_component']['constraint'])
    check('The frs_plus_fs combination goes through custom',
          ci['frs_plus_fs']['engine'] == 'custom' and
          ci['frs_plus_fs']['constraint'])
    check('Ordinary combinations go through the fitter', ci['fs_gaussian_wind_lmc']['engine'] == 'fitter')
    # magnetar=true but the prior lacks L0: handed straight to the package's own rules for validation
    from VegasAfterglow import Fitter, ParamDef, Scale
    f = Fitter(z=1.0, lumi_dist=1e28, jet='tophat', medium='ism', magnetar=True)
    try:
        f.validate_parameters([ParamDef('E_iso', 1e51, 1e54, Scale.log)])
        check('magnetar missing L0 → error', False)
    except ValueError as e:
        check('magnetar missing L0 → error', 'L0' in str(e))

    # 3. The full API flow
    print('== 3. API 路由 ==')
    from app import create_app
    app = create_app()
    client = app.test_client()

    r = client.get('/api/fitting/engines')
    check('GET /engines', r.status_code == 200)
    check('engines contains vegas_unified',
          any(e['name'] == 'vegas_unified' for e in (r.get_json() or [])))
    check('engines does not contain vegas_fs',
          not any(e['name'] == 'vegas_fs' for e in (r.get_json() or [])))

    r = client.post('/api/fitting/jobs', json={
        'transient_id': TRANSIENT, 'engine': 'vegas_unified',
        'config': FIT_CONFIG})
    check('Submit without logging in → 401', r.status_code == 401)

    with client.session_transaction() as s:
        s['authenticated'] = True
        s['role'] = 'admin'   # DELETE /jobs needs an admin
    r = client.post('/api/fitting/jobs', json={
        'transient_id': 'NO_SUCH_GRB', 'engine': 'vegas_unified',
        'config': FIT_CONFIG})
    check('Nonexistent source → 404', r.status_code == 404)
    r = client.post('/api/fitting/jobs', json={
        'transient_id': TRANSIENT, 'engine': 'vegas_unified',
        'config': {'model': 'fs', 'jet': 'warp'}})
    check('Invalid config → 400', r.status_code == 400)

    if skip_fit:
        print('== 4. 端到端拟合（--skip-fit 跳过） ==')
        _report_failures()
        return

    print('== 4. 端到端小规模拟合（分钟级，请耐心等待） ==')
    t0 = time.time()
    r = client.post('/api/fitting/jobs', json={
        'transient_id': TRANSIENT, 'engine': 'vegas_unified',
        'config': FIT_CONFIG})
    check('Submit a job', r.status_code == 200, r.get_data(as_text=True)[:200])
    if r.status_code != 200:
        _report_failures()
        sys.exit(1)
    job_id = (r.get_json() or {}).get('id')
    if not job_id:
        check('Submitting a job returns an id', False, r.get_data(as_text=True)[:200])
        _report_failures()
        sys.exit(1)
    print(f"job_id = {job_id}, starting to poll…")

    status = None
    while time.time() - t0 < POLL_TIMEOUT:
        time.sleep(POLL_INTERVAL)
        r = client.get(f'/api/fitting/jobs/{job_id}')
        detail = r.get_json() or {}   # Non-JSON responses (e.g. 500 HTML) treated as empty
        status = detail.get('status')
        print(f'  [{time.time()-t0:6.0f}s] status={status}')
        if status in ('done', 'failed', 'interrupted'):
            break
    check('Job completes', status == 'done',
          f"status={status} error={detail.get('error')}")
    if status != 'done':
        _report_failures()
        sys.exit(1)

    # The details fields
    cfg = detail.get('config', {})
    check('Details contain config', cfg.get('model') == 'fs' and cfg.get('extinction') == 'smc')
    check('Details contain the files link', set(detail.get('files', {})) >=
          {'h5', 'corner', 'lc_model'}, str(detail.get('files')))
    check('The warnings field exists', isinstance(detail.get('warnings'), list))

    # Physical plausibility
    params = detail['parameters']
    e_iso = params['E_iso']['v']
    p_val = params['p']['v']
    a_v = params['A_V']['v']
    chi2 = detail.get('chi2')
    print(f"E_iso = {e_iso:.3e} erg, p = {p_val:.3f}, A_V = {a_v:.3f} mag, "
          f"chi2 = {chi2:.3g}, dof = {detail.get('dof')}, "
          f"runtime = {detail.get('runtime_s'):.1f}s")
    for k, v in params.items():
        print(f"  {k:10s} = {v['v']:.4g} ± {v['err']:.3g}")
    check('E_iso ∈ [1e50, 1e55]', 1e50 <= e_iso <= 1e55)
    check('p ∈ [2, 3]', 2.0 <= p_val <= 3.0)
    check('A_V ∈ [0, 2]', 0.0 <= a_v <= 2.0)
    check('chi2 is finite', chi2 is not None and math.isfinite(chi2))

    # The product files
    r = client.get(f'/api/fitting/jobs/{job_id}/files/h5')
    check('h5 download', r.status_code == 200 and len(r.data) > 1000,
          f'{len(r.data)} bytes')
    r = client.get(f'/api/fitting/jobs/{job_id}/files/corner')
    check('corner.png', r.status_code == 200 and r.data[:4] == b'\x89PNG')
    r = client.get(f'/api/fitting/jobs/{job_id}/files/lc_model')
    check('lc_model.json', r.status_code == 200)
    lc = r.get_json() or {}
    check('lc_model structure', lc.get('unit') == 'mJy' and
          all({'band', 't', 'f_med', 'f_lo', 'f_hi'} <= set(b)
              for b in lc.get('bands', [])))
    check('lc_model has 60 points per band', all(len(b['t']) == 60 for b in lc['bands']))
    check('lc_model values are positive', all(f > 0 for b in lc['bands'] for f in b['f_med']))

    # The job list
    r = client.get(f'/api/fitting/jobs?transient_id={TRANSIENT}')
    check('The job list contains this job', any(j['id'] == job_id for j in (r.get_json() or [])))

    # Deletion (done jobs can be deleted)
    r = client.delete(f'/api/fitting/jobs/{job_id}')
    check('DELETE a completed job', r.status_code == 200, r.get_data(as_text=True))
    r = client.get(f'/api/fitting/jobs/{job_id}')
    check('Details after deletion → 404', r.status_code == 404)

    _report_failures()


def _report_failures():
    print()
    if failures:
        print(f"{len(failures)} failures in total: {failures}")
        sys.exit(1)
    print('All checks passed')


if __name__ == '__main__':
    main()
