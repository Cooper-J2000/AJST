"The template library × K-correction P3 acceptance: API-8 (K-corrected measured points, S3), T-27/T-28, the partial-success protocol (A-6), quotas (Q-8), and the kcorr mode's pure functions. Anchors (all first measured against the catalog/engine, then written into asserts): - GRB060218A: 5373 rows, 26 discards, 42 upper limits, 1377 magnitude rows (T-28); - EP250108a: 328 rows, 0 discards, 10 upper limits, 326 magnitude rows; the surface's B band at t_obs=12 d predicts mag=20.789275379464158, M=-19.169345850596393, K=0.2461682427126064, μ=39.712452987347945, with mag−μ−K equal to M bit for bit (T-27, the measured difference 0.0); - GRB260321A: really exists but has no template (an empty shell, CA-12), taking TL_NO_TEMPLATE_FOR_SOURCE. T-34 (error_budget's error_kind semantics) is skipped this phase per the task note: the budget endpoint belongs to P4, to be asserted then that only line-precision/line-scatter enter the budget."
import os
import sys

import pytest

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_ROOT = os.path.join(_BACKEND, 'tmplibrary')

from tmplib import compare as tl_compare  # noqa: E402
from tmplib import engine, paths  # noqa: E402

# : T-27 golden (measured against direct engine calls; if the engine version or library files change, this test must go red first)
GOLD_B = {'band': 'B', 't_obs_days': 12.0,
          'mag': 20.789275379464158, 'M': -19.169345850596393,
          'K': 0.2461682427126064, 'mu': 39.712452987347945}


@pytest.fixture(scope='module')
def client():
    try:
        from app import create_app
        app = create_app()
    except Exception as e:
        pytest.skip(f"the application factory unavailable (most likely the database unreachable): {type(e).__name__}: {e}")
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _compare(client, body):
    return client.post('/api/tmplib/compare', json=body)


# T-27: the M_meas round-trip identity (F-21')

def test_m_meas_roundtrip_bit_identical():  # T-27
    "let m_meas := the surface's predicted mag at the same epoch ⇒ M_meas is bitwise-identical to the engine's absolute_mag (the engine's K = mag_clean − ref − dm and, under default reddening, mag == mag_clean; the server-side M_meas = m_AB − μ_engine − K is the same subtraction, the measured difference 0.0)."
    root = paths.library_root()
    cs = engine.require()
    spec = cs.TemplateSpec.from_yaml(paths.template_yaml(root, 'ep250108a'))
    surf = engine.load_surface_cached('ep250108a', root)
    bank = engine.bank_cached(root)
    import numpy as np
    pred = cs.predict(surf, bank, spec.distance_obj(), GOLD_B['band'],
                      z=float(spec.z),
                      times_obs_days=np.asarray([GOLD_B['t_obs_days']]),
                      mode='band')
    assert float(pred.mag[0]) == GOLD_B['mag']           # golden precondition self-verification
    assert float(pred.absolute_mag[0]) == GOLD_B['M']

    row = {'band': 'B', 'time': GOLD_B['t_obs_days'] * 86400.0,
           'flux_density': GOLD_B['mag'], 'flux_density_err': 0.05,
           'flux_density_unit': 'magnitude', 'mag_system': 'AB',
           'gext_corr': True, 'mag_gextcor': None, 'mag_gextcor_err': None,
           'upperlimit': False, 'discard': False}
    transient = {'id': 'EP250108a', 'redshift': 0.176, 'gext_distmod': 39.718,
                 'redshift_ref': None, 'aliases': []}
    cu = tl_compare.kcorrected_measured(
        'EP250108a', 'ep250108a', transient=transient, rows=[row], root=root)
    d = cu['points']['detections']
    assert len(d) == 1 and not cu['points']['failed']
    assert d[0]['m_AB'] == GOLD_B['mag']                 # zero offset in the AB system
    assert d[0]['K'] == GOLD_B['K']
    assert d[0]['M_meas'] == GOLD_B['M']                 # bitwise (not approx)
    assert cu['distance_modulus_engine'] == GOLD_B['mu']


# T-28: the discard/upper-limit convention and count reporting (db)

def test_discard_and_upperlimit_accounting(client):  # T-28
    "GRB060218A (26 discards, 42 upper limits): the API-8 point count = eligible rows − discards − upper limits, with the counts reported key by key (F-06')."
    r = _compare(client, {'sources': [{'transient_id': 'GRB060218A'}]})
    assert r.status_code == 200
    curves = [c for c in r.get_json()['curves'] if not c.get('state')]
    kc = next(c for c in curves if c['kind'] == 'kcorrected-measured')
    me = next(c for c in curves if c['kind'] == 'measured')
    for c in (kc, me):
        n = c['counts']
        assert n['discard'] == 26                        # a library-measured anchor
        csv_rows = (n['detections'] + n['upper_limits'] + n['discard']
                    + n.get('clipped', 0) + n.get('failed', 0))
        # kcorrected's clipped/failed are also detection points among the eligible rows
        assert csv_rows == n['rows_total'] - sum(
            v for k, v in n['rejected'].items() if k not in ('upperlimit', 'discard'))
        assert len(c['points']['detections']) == n['detections']
        assert len(c['points']['upper_limits']) == n['upper_limits']
    # upper limits in their own column: not mixed into the detections array (F-06')
    assert all(p['band'] for p in kc['points']['upper_limits'])


def test_split_rows_pure():  # the F-06' pure function: discards dropped, upper limits in their own column
    rows = [('B', 1.0, 19.0, 0.1, 'ab', False, False),
            ('B', 2.0, 20.0, 0.1, 'ab', True, False),
            ('B', 3.0, 21.0, 0.1, 'ab', False, True)]
    det, ul, n_discard = tl_compare._split_rows(rows)
    assert len(det) == 1 and len(ul) == 1 and n_discard == 1


# the API-8 contract: partial success / quota / always 200

def test_compare_partial_success_three_states(client):  # A-6 / F-23 / W-24
    '1 template curve + 1 source with a template + 1 source without one + 1 nonexistent source ⇒ all four states correct, always 200.'
    r = _compare(client, {
        'curves': [{'template_id': 'ep250108a', 'band': 'B', 'n_times': 10},
                   {'template_id': 'no-such-template', 'band': 'B'}],
        'sources': [{'transient_id': 'EP250108a'},
                    {'transient_id': 'GRB260321A'},      # really exists, no template
                    {'transient_id': 'NO_SUCH'}],
    })
    assert r.status_code == 200                          # always 200 (A-6)
    b = r.get_json()
    assert b['code'] == 'TL_OK'
    curves = b['curves']
    by_kind = {}
    for c in curves:
        by_kind.setdefault(c['kind'], []).append(c)
    # template curves: one good, one ✕
    tp = by_kind['template-prediction']
    ok = [c for c in tp if not c.get('state')]
    err = [c for c in tp if c.get('state') == 'error']
    assert len(ok) == 1 and ok[0]['points']['mag_AB']
    assert len(err) == 1 and err[0]['error']['code'] == 'TL_TEMPLATE_UNKNOWN'
    # the source with a template: the three kcorrected-measured key counts all present
    kc = next(c for c in by_kind['kcorrected-measured']
              if c.get('transient_id') == 'EP250108a')
    assert not kc.get('state')
    assert kc['counts']['detections'] > 0
    assert set(kc['points']) == {'detections', 'upper_limits', 'clipped', 'failed'}
    # the source without a template: ✕ entry by entry (F-23), measured points still given
    nt = next(c for c in by_kind['kcorrected-measured']
              if c.get('transient_id') == 'GRB260321A')
    assert nt['state'] == 'error'
    assert nt['error']['code'] == 'TL_NO_TEMPLATE_FOR_SOURCE'
    assert any(c['kind'] == 'measured' and c.get('transient_id') == 'GRB260321A'
               and not c.get('state') for c in curves)
    # the nonexistent source: measured ✕
    bad = next(c for c in by_kind['measured'] if c.get('transient_id') == 'NO_SUCH')
    assert bad['error']['code'] == 'TL_TRANSIENT_UNKNOWN'
    # provenance（§4.2）
    prov = b['provenance']
    assert prov['engine_version'] and len(prov['engine_code_sha256']) == 64
    assert prov['host_max_curves'] == 8 and prov['host_max_sources'] == 8


def test_compare_quota(client):  # Q-8 / E-04
    r = _compare(client, {'curves': [{'template_id': 'ep250108a', 'band': 'B'}] * 9})
    assert r.status_code == 400 and r.get_json()['code'] == 'TL_QUOTA'
    r = _compare(client, {'sources': [{'transient_id': 'EP250108a'}] * 9})
    assert r.status_code == 400 and r.get_json()['code'] == 'TL_QUOTA'
    r = _compare(client, {})
    assert r.status_code == 400 and r.get_json()['code'] == 'TL_INCONSISTENT_ARGS'
    r = _compare(client, {'sources': [{'template_id': 'ep250108a'}]})
    assert r.status_code == 400                        # sources[] missing transient_id


def test_compare_validate_pure():  # the validate_request pure-function battery
    with pytest.raises(tl_compare.tl_predict.TLError):
        tl_compare.validate_request(None)
    with pytest.raises(tl_compare.tl_predict.TLError):
        tl_compare.validate_request({'curves': [{'band': 'B'}]})
    req = tl_compare.validate_request({'sources': [{'transient_id': 'X'}]})
    assert req['include_measured'] is True
    req = tl_compare.validate_request({'sources': [{'transient_id': 'X'}],
                                       'include_measured': False})
    assert req['include_measured'] is False


def test_compare_mu_disclosure(client):  # POS-9: kcorrected curves carry the Δμ comparison
    r = _compare(client, {'sources': [{'transient_id': 'EP250108a'}],
                          'include_measured': False})
    kc = r.get_json()['curves'][0]
    assert kc['mu'] and kc['mu']['ok']
    assert kc['mu']['engine'] == pytest.approx(39.7125, abs=1e-3)
    assert kc['mu']['catalog'] == pytest.approx(39.718, abs=1e-3)
    assert kc['distance_modulus_engine'] == pytest.approx(39.7125, abs=1e-3)


def test_compare_explicit_pair_and_no_measured(client):
    'an explicit template_id+transient_id pair (no wizard entry required) + include_measured=false.'
    r = _compare(client, {'sources': [{'transient_id': 'EP250108a',
                                       'template_id': 'ep250108a'}],
                          'include_measured': False})
    curves = r.get_json()['curves']
    assert len(curves) == 1
    assert curves[0]['kind'] == 'kcorrected-measured'
    assert not curves[0].get('state')


def test_compare_ep250108a_counts(client):  # the row-ledger convention matches P2 (the same recipe as F-52)
    r = _compare(client, {'sources': [{'transient_id': 'EP250108a'}],
                          'include_measured': True})
    me = next(c for c in r.get_json()['curves'] if c['kind'] == 'measured')
    n = me['counts']
    assert n['rows_total'] == 328
    assert n['rejected']['nonmag'] == 2
    # of the library's 10 upperlimit rows, 7 lack a photometric system and are dropped first per F-10,
    # 3 counted separately as eligible (consistent with the P2 ledger.rejected.upperlimit)
    assert n['upper_limits'] == 3
    assert n['discard'] == 0
    # eligible rows = detections + upper limits (+ discards); measured has no clipped/failed
    assert n['detections'] + n['upper_limits'] + n['discard'] == \
        n['rows_total'] - sum(v for k, v in n['rejected'].items()
                              if k not in ('upperlimit', 'discard'))


def test_kcorr_frontend_static():
    'kcorr-mode frontend static assertions: the Y option registered, three line styles, TXT-9, allowNonPositive, toggling only redraws (extraction happens only when the key changes).'
    fe = os.path.join(os.path.dirname(_BACKEND), 'frontend')
    src = open(os.path.join(fe, 'js', 'pages', 'compare.js'),
               encoding='utf-8').read()
    assert 'value="kcorr"' in src                       # U-01: the third state of the Y dropdown
    assert 'TXT_ABSMAG' in src and '不含 K 改正' in src  # TXT-9
    assert "'transparent'" in src                       # IA-8 hollow points
    assert 'allowNonPositive' in src                    # IA-11
    assert src.count('compareTmplib({') == 1            # the sole extraction point
    assert 'lastKcorr.key !== key' in src               # key unchanged ⇒ redraw only
    api = open(os.path.join(fe, 'js', 'api.js'), encoding='utf-8').read()
    assert 'export const compareTmplib' in api
