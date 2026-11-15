'L2: specphot P2b — API-3\'s pl2 vocabulary + the Davies parameterized bootstrap assembly + W-24\' echo. Covered clauses: Q-13: the model vocabulary contains pl2 (an alias, not the host class name powerlaw_2seg — using the class name ⇒ refused); powerlaw_3seg stays refused (§3.8.1: not admitted to the S2 model set). F-29③: a request containing pl+pl2 ⇒ verdict.davies[] evaluates the parameterized bootstrap in place (p_method=\'parametric_bootstrap\', the p_chi2mix side evidence, dk=3), with that pair emitting no F-test fields; verdict.p_method echoed in sync. W-24\' domain visible: the spectrum extending below 1000 Å (rest frame) ⇒ pl2\'s fit card echoes law_clipped_lam_a with the top level raising CA-23 (reason=law_clipped); grid_boundary_params\' echo keys present (the grid endpoints\' "boundary value" annotations). Q-32/F-87: pl2\'s three states: off ⇒ A_V≡0 pinned (n_par one fewer); prescribe ⇒ A_V=R_V·E(B−V) pinned + CA-43; fit ⇒ ebv_display = A_V/R_V display-only. CA-38: pl2\'s break λ_rest∈[2000,2300] Å (the implementation convention\'s closed interval) and no λ_obs<2400 Å points within the spectral coverage (the near-UV threshold an implementation convention) ⇒ CA-38 raised on both the top level and pl2\'s model card (reason=nuv_gap, the conservative copy); with near-UV points in the coverage ⇒ not raised. Uploads never written to disk; no database writes.'
import json
import os
import sys

import numpy as np
import pytest

from app import create_app
from specphot import _result_cache, _cache_lock
from specphot.constants import C_AA_PER_S, C_FTEST_ALPHA
from specphot.continuum import NU0_DEFAULT, MODEL_SPECS

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))

SEED = 20260927
LAM = [4000.0 + 33.9 * i for i in range(120)]    # 120 px，4000–8000 Å
NUB_TRUE = C_AA_PER_S / 5500.0


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    return json.loads(resp.get_data(as_text=True))


def _login(client):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'p2b-pl2-tester'
        s['role'] = 'user'


def _clear_cache():
    with _cache_lock:
        _result_cache.clear()


def _broken_spec_body(dbeta=2.0, noise=0.005, av=0.0, lam=None, z=0.0, nub=None):
    'Upload: a true-value broken power law (Fλ cgs, A=1 mJy normalized at ν0), host dust optional.'
    lam = np.asarray(lam if lam is not None else LAM)
    nu = C_AA_PER_S / lam
    th = {'A': 1.0, 'beta1': 0.5, 'dbeta': dbeta,
          'nu_b': nub if nub is not None else NUB_TRUE, 'Av': av}
    flam = MODEL_SPECS['pl2']['fnu'](th, nu, {'nu0': NU0_DEFAULT, 'z': z or None,
                                              'law': 'smc', 'rv': 2.74}) \
        * 1e-26 * C_AA_PER_S / lam ** 2
    rng = np.random.default_rng(SEED)
    flux = flam * (1.0 + rng.standard_normal(lam.size) * noise)
    return {'lam_aa': [float(x) for x in lam], 'flux': [float(x) for x in flux],
            'flux_err': [float(x) for x in flam * noise],
            'meta': {'z': z}}


def _cont_body(spec, **over):
    body = {'spectrum': spec, 'models': ['pl', 'pl2'], 'mw': {'correct': False}}
    body.update(over)
    return body


def _post_cont(client, body):
    _clear_cache()
    r = client.post('/api/specphot/continuum', json=body)
    assert r.status_code == 200, _json(r)
    return _json(r)


# 1. Q-13: the model vocabulary

def test_q13_pl2_vocabulary(client):
    _login(client)
    # pl2 enters the vocabulary as an alias: usable in normal requests (the vocabulary assertion is independent of the point count ⇒ a shortened spectrum dodges the ST-5 5s
    # wall-clock's occasional overrun under external CPU contention; registered in the 05 leftover list)
    lam80 = [4000.0 + 50.0 * i for i in range(80)]
    d = _post_cont(client, _cont_body(_broken_spec_body(dbeta=1.5, lam=lam80)))
    assert {f['model'] for f in d['fits']} == {'pl', 'pl2'}
    assert d['models_requested'] == ['pl', 'pl2']
    # The host registry keys follow the class-name convention, not aliases ⇒ reject (Q-13: the key is an alias, not the class name)
    _clear_cache()
    r = client.post('/api/specphot/continuum', json=_cont_body(
        _broken_spec_body(), models=['pl', 'powerlaw_2seg']))
    assert r.status_code == 400
    e = _json(r)
    assert e['code'] == 'bad_request_state'
    assert 'Q-13' in json.dumps(e, ensure_ascii=False)
    assert 'the keys are aliases, not class names' in json.dumps(e, ensure_ascii=False)
    # powerlaw_3seg stays rejected (§3.8.1)
    _clear_cache()
    r = client.post('/api/specphot/continuum', json=_cont_body(
        _broken_spec_body(), models=['pl', 'powerlaw_3seg']))
    assert r.status_code == 400
    assert 'powerlaw_3seg' in json.dumps(_json(r), ensure_ascii=False)


# 2. F-29③: verdict.davies[] assembly (the parametric bootstrap in place)

def test_api_davies_bootstrap_block(client):
    _login(client)
    d = _post_cont(client, _cont_body(_broken_spec_body(dbeta=2.0), n_boot=40))
    v = d['verdict']
    assert v['p_method'] == 'parametric_bootstrap'      # The F-29③ original-text echo
    assert len(v['davies']) == 1
    e = v['davies'][0]
    assert e['pair'] == ['pl', 'pl2']
    assert e['p_method'] == 'parametric_bootstrap'
    assert e['stat_name'] == 'delta_chi2' and e['stat_obs'] >= 0.0
    assert e['dk'] == 3 and e['n_boot'] == 40
    assert e['p'] < C_FTEST_ALPHA and e['verdict'] == 'rich'
    assert 0.0 <= e['p_chi2mix'] <= 1.0
    assert 'must not be used as the basis for the verdict' in e['note']
    assert isinstance(e['err_seed'], int) and e['rng_algo'] == 'pcg64'
    # This pair emits no F-test fields (F-29③: the ordinary F overestimates significance and must not appear as a verdict)
    assert not any(set(p) == {'pl', 'pl2'} for p in
                   (x['pair'] for x in v['ftest']))
    # A request with only pl (no pl2) ⇒ no davies block and p_method stays f_test
    _clear_cache()
    r = client.post('/api/specphot/continuum', json={
        'spectrum': _broken_spec_body(), 'models': ['pl'], 'mw': {'correct': False}})
    v2 = _json(r)['verdict']
    assert v2['p_method'] == 'f_test' and v2['davies'] == []


# 3. W-24: the definition domain visible (law_clipped_lam_a + the boundary-value echo)

def test_w24_law_clipped_pl2(client):
    _login(client)
    lam = [1500.0 + 54.2 * i for i in range(120)]       # 1500–8000 Å, z=2 ⇒ rest frame
    d = _post_cont(client, _cont_body(
        _broken_spec_body(dbeta=1.5, lam=lam, z=2.0), law='smc'))
    assert any(w['code'] == 'CA-23' and w.get('reason') == 'law_clipped'
               for w in d['warnings'])
    f2 = next(f for f in d['fits'] if f['model'] == 'pl2')
    assert f2['law_clipped_lam_a']                     # The echo of rest-frame λ<1000 Å
    assert min(f2['law_clipped_lam_a']) < 1000.0
    # The server-side echo of W-24 "when the grid optimum lands on an endpoint, mark the boundary value beside the reported value"
    assert 'grid_boundary_params' in f2 and 'grid_converged' in f2


# 4. Q-32/F-87: the three host-extinction states of pl2

def test_pl2_host_ext_three_states(client):
    _login(client)
    # off: A_V≡0 pinned ⇒ n_par one fewer (free state 5 → 4)
    d_fit = _post_cont(client, {'spectrum': _broken_spec_body(dbeta=1.5),
                                'models': ['pl2'], 'mw': {'correct': False}})
    f_fit = d_fit['fits'][0]
    assert f_fit['model'] == 'pl2' and f_fit['n_par'] == 5
    assert 'Av' in f_fit['params'] and 'Av' in f_fit['err_low']
    d_off = _post_cont(client, {'spectrum': _broken_spec_body(dbeta=1.5),
                                'models': ['pl2'], 'host_ext_mode': 'off',
                                'mw': {'correct': False}})
    f_off = d_off['fits'][0]
    assert f_off['n_par'] == 5 - 1 and f_off['params']['Av'] == 0.0
    assert 'Av' not in f_off['err_low']
    # prescribe: A_V = R_V·E(B−V) pinned + CA-43; ebv_display emitted as null (CA-43)
    d_pre = _post_cont(client, {'spectrum': _broken_spec_body(dbeta=1.5, av=1.37),
                                'models': ['pl2'], 'host_ext_mode': 'prescribe',
                                'ebv': 0.5, 'mw': {'correct': False}})
    f_pre = d_pre['fits'][0]
    assert f_pre['n_par'] == 4
    assert f_pre['params']['Av'] == pytest.approx(d_pre['rv'] * 0.5, rel=1e-12)
    assert f_pre['ebv_display'] is None and f_pre['ebv_display_err'] is None
    assert any(w['code'] == 'CA-43' for w in d_pre['warnings'])
    assert d_pre['av_prescribed'] == pytest.approx(d_pre['rv'] * 0.5, rel=1e-12)
    # fit: ebv_display = A_V/R_V, display only (F-88/F-90②; pl2 is also a dust-bearing model)
    assert f_fit.get('ebv_display') is not None
    assert f_fit['ebv_display'] == pytest.approx(
        f_fit['params']['Av'] / d_fit['rv'], rel=1e-9)


# 5. CA-38 (landed in the P2b review): the break falls in 2000–2300 Å (rest frame) and there are no near-UV points

def test_ca38_break_near_2175_without_nuv(client):
    'Trigger case: z=1, break true value λ_rest=2175 Å (λ_obs=4350 Å within coverage), spectral coverage 4000–8000 Å (no points with λ_obs<2400 Å — the near-UV threshold 2400 Å is an implementation convention) ⇒ this "break" and the 2175 Å bump are indistinguishable ⇒ top-level CA-38 (reason=nuv_gap) and the pl2 model card carries the same warning (the conservative verdict wording follows the model; no physical conclusion may be drawn from the break alone).'
    _login(client)
    d = _post_cont(client, _cont_body(
        _broken_spec_body(dbeta=1.5, z=1.0, nub=C_AA_PER_S / 4350.0),
        z=1.0, n_boot=40))
    w = next(x for x in d['warnings'] if x['code'] == 'CA-38')
    assert w.get('reason') == 'nuv_gap'
    assert '2175' in w['message'] and 'conservative' in w['message']
    f2 = next(f for f in d['fits'] if f['model'] == 'pl2')
    assert any(x['code'] == 'CA-38' for x in f2['warnings'])
    lam_rest_b = (C_AA_PER_S / f2['params']['nu_b']) / (1.0 + 1.0)
    assert 2000.0 <= lam_rest_b <= 2300.0        # Trigger domain (the implementation-convention closed interval)


def test_ca38_not_triggered_with_nuv_coverage(client):
    'Non-trigger case: the same rest-frame break (λ_rest≈2175 Å) but the spectral coverage includes near-UV points (λ_obs minimum 2200 < the 2400 Å implementation convention) ⇒ the break and the 2175 Å bump are distinguishable ⇒ CA-38 is not attached (absent from both the top level and the model card).'
    _login(client)
    lam = [2200.0 + 48.3 * i for i in range(120)]          # 2200–8000 Å
    d = _post_cont(client, _cont_body(
        _broken_spec_body(dbeta=1.5, z=1.0, nub=C_AA_PER_S / 4350.0, lam=lam),
        z=1.0, n_boot=40))
    assert not any(x['code'] == 'CA-38' for x in d['warnings'])
    assert not any(x['code'] == 'CA-38'
                   for f in d['fits'] for x in f.get('warnings', []))
