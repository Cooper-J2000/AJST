"The template library × K-correction P1 acceptance: API-2/3/6 contracts, T-05..T-17, T-30..T-33. Anchors (all first measured by calling the engine directly, then written into asserts): - golden: sn2006aj B z=0.05 rest[6,9]d ⇒ mag_AB [18.968803668841545, 18.945926115416185] (bit-identical to chromashift USAGE_zh.md §3.2); - sn2006aj's surface t_valid ≈ [0.0026, 34.81] rest-day (load_surface measured); - at2017gfo Ks z=0.4 ⇒ mode=band, absolute_mag_reference=out-of-coverage, finite mag, M/K=NaN (engine direct-call measured); - sn2006aj F098M z=0.05 auto ⇒ mode=mono downgrade (engine direct-call measured); - the Δμ seven values: psql + engine re-verification (sn2002ap +0.2920 / at2017gfo −0.1530 over CA-13). HTTP contract cases go through a Flask test_client (create_app connects to the catalog for init_db; the whole group skips when the catalog is unreachable — the same strategy as test_tmplib_p0.py). T-14/T-15' Δμ/offset numbers depend on the in-catalog counterpart source rows (gext_distmod/t0), likewise asserted only when the client is available. T-26 (stale semantics under concurrency) is reserved for after P2 opens surface building; T-29 (the existing two modes' behavior unchanged) is proven by all the old tests staying green."
import os
import re
import sys

import pytest

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_ROOT = os.path.join(os.path.dirname(_BACKEND), 'catadata', 'tmplibrary')
_NO_ABS = re.compile(r'/home/|/Users/|/root/')   # T-30: responses must not leak absolute paths

# : golden anchors (bitwise-equal to direct engine calls; if the engine version or library files change, this test must go red first)
GOLDEN = {
    'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
    'times_rest_days': [6, 9],
    'mag_AB': [18.968803668841545, 18.945926115416185],
    'M_abs_AB': [-17.90735642861005, -17.932602852203793],
    'K_mag': [0.0686482186014743, 0.07101708876985668],
    'distance_modulus': 36.80751187885012,
}

# : Δμ reconciliation anchors (01 §E.1; db cases): tid → (delta, whether CA-13)
MU_EXPECT = {
    'sn2002ap': (0.2920, True),
    'at2017gfo': (-0.1530, True),
    'sn2006aj': (-0.0406, False),
    'sn1998bw': (-0.0355, False),
    'sn2010bh': (-0.0344, False),
    'ep250108a': (-0.0055, False),
    'ep260321a': (0.0061, False),
}

# : the nine templates' time_origin.kind classification (API-3 time_origin_defaults; each verified in practice)
ORIGIN_KIND = {
    'epoch-zero-value': {'at2018cow', 'sn2010bh'},
    'table-first-row': {'sn2002ap', 'sn2006aj'},
    'epoch-zero-source': {'at2017gfo', 'at2025ulz', 'ep250108a',
                          'ep260321a', 'sn1998bw'},
}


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


def _post(client, body):
    return client.post('/api/tmplib/predict', json=body)


# API-2: the template list

def test_templates_list_contract(client):
    r = client.get('/api/tmplib/templates')
    assert r.status_code == 200
    assert _NO_ABS.search(r.get_data(as_text=True)) is None       # T-30
    body = r.get_json()
    assert body['code'] == 'TL_OK'
    tpls = body['templates']
    assert len(tpls) == 9
    for t in tpls:
        assert t['state'] == 'fresh', t['id']
        assert t['stale_because']['engine_inputs'] == [], t['id']
        assert set(t['stale_because']) == {'engine_inputs', 'catalog_rows',
                                           'filter_vendor'}
        assert t['bands'] and t['t_valid_days'] and t['z'] is not None
        # IA-4: the list contains no on-the-fly sha and no mu (only the detail endpoint provides them)
        assert 'mu' not in t and 'rows_sha256' not in t
    ids = {t['id'] for t in tpls}
    assert ids == {'at2017gfo', 'at2018cow', 'at2025ulz', 'ep250108a',
                   'ep260321a', 'sn1998bw', 'sn2002ap', 'sn2006aj', 'sn2010bh'}


# API-3: the template detail

def test_template_detail_contract(client):
    r = client.get('/api/tmplib/templates/sn2006aj')
    assert r.status_code == 200
    assert _NO_ABS.search(r.get_data(as_text=True)) is None       # T-30
    b = r.get_json()
    assert b['code'] == 'TL_OK' and b['id'] == 'sn2006aj'
    assert b['state'] == 'fresh'
    assert b['manifest']['schema'] == 'chromashift-template-1'
    assert b['manifest']['z'] == pytest.approx(0.0331)
    assert b['manifest']['time']['epoch_zero']['kind'] == 'first_point'
    assert b['qc'] is not None                                    # the QC full text passed through
    assert b['surface']['bands']                                  # surface readable ⇒ the node list
    assert b['surface']['t_valid_days'][0] < 0.01
    assert b['surface']['t_valid_days'][1] == pytest.approx(34.81, abs=0.01)
    mu = b['mu']
    assert mu['ok'] is True and mu['counterpart_id'] == 'GRB060218A'
    assert b['time_origin_defaults']['kind'] == 'table-first-row'
    # IA-1: the detail endpoint does not reject on stale (here the field completeness of the fresh path is verified)
    assert set(b['stale_because']) == {'engine_inputs', 'catalog_rows',
                                       'filter_vendor'}


def test_template_detail_unknown_404(client):
    r = client.get('/api/tmplib/templates/nope123')
    assert r.status_code == 404
    b = r.get_json()
    assert b['code'] == 'TL_TEMPLATE_UNKNOWN'
    assert 'available' in b
    r = client.get('/api/tmplib/templates/Bad%20Id')
    assert r.status_code == 404
    assert r.get_json()['code'] == 'TL_TEMPLATE_UNKNOWN'


def test_time_origin_classification(client):  # T-14
    "the nine templates' time_origin.kind fall exactly into the three established classes; sn2002ap's offset from the library t0 ≈ +1.17 d (first table row 52304.17 − transients.t0 52303.0, a db case)."
    seen = {}
    for tid in sorted({t for v in ORIGIN_KIND.values() for t in v}):
        r = client.get(f'/api/tmplib/templates/{tid}')
        assert r.status_code == 200, tid
        to = r.get_json()['time_origin_defaults']
        seen[tid] = to['kind']
        # ST-17: suggested values must carry a source annotation and are never backfilled into value_mjd
        if to['suggested_mjd'] is not None:
            assert to['suggested_source']
        assert to['value_mjd'] is None
    for kind, tids in ORIGIN_KIND.items():
        assert {t for t, k in seen.items() if k == kind} == tids, (kind, seen)
    r = client.get('/api/tmplib/templates/sn2002ap')
    off = r.get_json()['time_origin_defaults'].get('offset_vs_catalog_t0_days')
    assert off == pytest.approx(1.17, abs=0.05)                   # the db reconciliation


def test_mu_reconciliation(client):  # T-15
    "Δμ = μ_engine − μ_catalog, a seven-value reconciliation; those exceeding 0.15 (the engine's colour-term cap, T-46) carry CA-13; the two templates without a matching source have ok=False and never report 0 (E-25)."
    for tid, (delta, big) in MU_EXPECT.items():
        r = client.get(f'/api/tmplib/templates/{tid}')
        assert r.status_code == 200, tid
        mu = r.get_json()['mu']
        assert mu['ok'] is True, (tid, mu)
        assert mu['delta'] == pytest.approx(delta, abs=0.002), tid
        assert ('alert' in mu and mu['alert'] == 'CA-13') is big, tid
        assert mu['cause'] and mu['engine'] is not None and mu['catalog'] is not None
    for tid in ('at2018cow', 'at2025ulz'):
        mu = client.get(f'/api/tmplib/templates/{tid}').get_json()['mu']
        assert mu['ok'] is False
        assert mu['code'] == 'TL_NO_COUNTERPART'
        assert 'delta' not in mu                                  # no comparison ≠ 0


# API-6: the golden anchors and the point-value convention

def test_predict_golden_anchor(client):  # T-06 + golden
    'sn2006aj B z=0.05 rest[6,9]d: bitwise-consistent with direct engine calls / USAGE_zh §3.2; observer-frame epochs = rest × (1+z) (F-22).'
    r = _post(client, {k: v for k, v in GOLDEN.items()
                       if k in ('template_id', 'band', 'z', 'times_rest_days')})
    assert r.status_code == 200
    assert _NO_ABS.search(r.get_data(as_text=True)) is None       # T-30
    b = r.get_json()
    assert b['code'] == 'TL_OK'
    c = b['curve']
    assert c['points']['mag_AB'] == GOLDEN['mag_AB']              # bitwise
    assert c['points']['M_abs_AB'] == GOLDEN['M_abs_AB']
    assert c['points']['K_mag'] == GOLDEN['K_mag']
    assert c['distance_modulus'] == GOLDEN['distance_modulus']
    for got, rest in zip(c['points']['time_obs_days'], [6, 9]):
        assert got == pytest.approx(rest * 1.05, abs=1e-9)        # T-06
    assert len(c['meta']) == 21                                   # T-10 (21 keys measured)
    # sn2006aj's table extinction history unknown (CA-05) and the zeropoint being the first table row (CA-14) ⇒ F-25 rates it extrapolation-grade
    d = c['domain']
    assert d['state'] == 'extrapolated'
    assert 'absolute-mag-not-intrinsic' in d['reasons'] and 'CA-05' in d['alerts']
    assert 'time-origin-not-event' in d['reasons'] and 'CA-14' in d['alerts']
    assert c['time_origin']['kind'] == 'table-first-row'
    assert 'time_rel_s' not in c['points']                        # no reference given ⇒ that key not emitted
    prov = b['provenance']
    assert prov['engine_version'] and len(prov['engine_code_sha256']) == 64
    assert prov['cosmology'] == 'Planck18'


def test_predict_explicit_obs_times_clip(client):  # T-08 / F-27
    'explicit times_obs_days containing out-of-window points ⇒ 200: the overlapping segment point-for-point equal to a direct engine call, the out-of-window points listed in clipped_epochs (CA-03), the request not rejected as a whole.'
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
                       'times_obs_days': [-50.0, 6.3, 9.45, 200.0]})
    assert r.status_code == 200
    c = r.get_json()['curve']
    assert c['points']['time_obs_days'] == [pytest.approx(6.3),
                                            pytest.approx(9.45)]
    assert c['points']['mag_AB'] == GOLDEN['mag_AB']              # the overlapping segment, bitwise
    assert c['domain']['clipped_epochs'] == [-50.0, 200.0]
    assert 'clipped-epochs' in c['domain']['reasons']
    assert 'CA-03' in c['domain']['alerts']
    # clipping no longer adds degradation: the status still decided by CA-05/CA-14 (table extinction history unknown + first-row zeropoint)
    assert c['domain']['state'] == 'extrapolated'
    # all points out of window ⇒ 409 (not a 200 clipped to an empty array)
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
                       'times_obs_days': [500.0, 600.0]})
    assert r.status_code == 409
    assert r.get_json()['code'] == 'TL_OUT_OF_DOMAIN'


def test_predict_out_of_coverage_edge_band(client):  # T-07 / CA-04
    'at2017gfo Ks z=0.4: an edge band of the surface — m can be given while M/K are all null by definition; domain reports out-of-coverage (not a program error).'
    r = _post(client, {'template_id': 'at2017gfo', 'band': 'Ks', 'z': 0.4,
                       'n_times': 20})
    assert r.status_code == 200
    c = r.get_json()['curve']
    assert c['mode'] == 'band'
    assert all(v is not None for v in c['points']['mag_AB'])      # finite after F-55
    assert all(v is None for v in c['points']['M_abs_AB'])
    assert all(v is None for v in c['points']['K_mag'])
    d = c['domain']
    assert d['state'] == 'extrapolated'
    assert 'out-of-coverage' in d['reasons']
    assert 'CA-04' in d['alerts']
    assert d['absolute_mag_reference'] == 'out-of-coverage'


def test_predict_auto_downgrades_to_mono(client):  # T-09 / CA-02
    'sn2006aj F098M (a band with no curve on the surface) auto ⇒ mono degradation + CA-02.'
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'F098M', 'z': 0.05,
                       'n_times': 20})
    assert r.status_code == 200
    c = r.get_json()['curve']
    assert c['mode'] == 'mono'
    d = c['domain']
    assert d['state'] == 'extrapolated'
    assert 'mode-downgraded-to-mono' in d['reasons']
    assert 'CA-02' in d['alerts']


def test_predict_low_z_requires_distance(client):  # T-05 / F-24 / E-11
    'z=0.01 < 0.02 and relocated ⇒ 409 TL_LOW_Z_DISTANCE; an explicit mu taking over the distance ⇒ 200 with distance_modulus == mu.'
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.01,
                       'n_times': 10})
    assert r.status_code == 409
    b = r.get_json()
    assert b['code'] == 'TL_LOW_Z_DISTANCE'
    assert b['z'] == pytest.approx(0.01) and b['low_z'] == pytest.approx(0.02)
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.01,
                       'mu': 31.0, 'n_times': 10})
    assert r.status_code == 200
    assert r.get_json()['curve']['distance_modulus'] == pytest.approx(31.0)
    # allow_low_z=true explicitly allowing it ⇒ 200, with the distance modulus = the engine cosmology's distmod at z
    # (the allow flag must enter the engine with the distance object; otherwise the host-side validation is a dead switch)
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.01,
                       'allow_low_z': True, 'n_times': 10})
    assert r.status_code == 200
    from astropy.cosmology import Planck18
    assert r.get_json()['curve']['distance_modulus'] == \
        pytest.approx(Planck18.distmod(0.01).value, abs=1e-6)
    # the template's own z with cosmological declared likewise requires the declaration (z=0.0331 does not trigger; the control case)
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'n_times': 10})
    assert r.status_code == 200


def test_predict_non_node_band(client):  # the target band not limited to measured nodes
    "sn2006aj was never observed in g, but g's rest-frame frequency falls inside the surface coverage ⇒ computable (interpolated on the surface), mode=band (g has a measured transmission curve), ref=ok. An out-of-domain band still rejects the whole request (the control)."
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'g', 'z': 0.05,
                       'times_rest_days': [6, 9]})
    assert r.status_code == 200
    c = r.get_json()['curve']
    assert c['mode'] == 'band'
    assert c['domain']['absolute_mag_reference'] == 'ok'
    r = _post(client, {'template_id': 'sn1998bw', 'band': 'g', 'z': 0.3,
                       'times_rest_days': [6, 9]})
    assert r.status_code == 409
    assert r.get_json()['code'] == 'TL_OUT_OF_DOMAIN'


def test_predict_quota_refusal(client):  # T-11 / Q-5
    '513 explicit epochs ⇒ 400 TL_QUOTA (no truncation); zero engine calls is covered by T-33.'
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
                       'times_rest_days': list(range(1, 514))})
    assert r.status_code == 400
    b = r.get_json()
    assert b['code'] == 'TL_QUOTA'
    assert b['limit'] == 512 and b['got'] == 513


def test_predict_n_times_clamped_with_note(client):  # F-44
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
                       'n_times': 5000})
    assert r.status_code == 200
    b = r.get_json()
    assert 0 < len(b['curve']['points']['time_obs_days']) <= 1200  # the engine grid further clipped to the window
    assert any('n_times' in n for n in b['notes'])                # the clamping surfaced
    assert b['provenance']['host_n_times_applied'] == 1200        # the host clamping takes effect


def test_predict_non_finite_params(client):  # T-12 / Q-3
    for bad in ('nan', 'inf', '-inf', float('nan'), float('inf')):
        r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': bad})
        assert r.status_code == 400, bad
        assert r.get_json()['code'] == 'TL_PARAM_NOT_FINITE', bad
    # the same parser handles the time_origin / mu / times lists
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B',
                       'time_origin': 'nan'})
    assert r.get_json()['code'] == 'TL_PARAM_NOT_FINITE'
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B',
                       'times_rest_days': [1.0, 'inf']})
    assert r.get_json()['code'] == 'TL_PARAM_NOT_FINITE'


def test_predict_time_origin_event_refusal(client):  # Q-11 / E-24
    'a first_point template + explicitly requesting event-t0 ⇒ 409 with an alternatives list; leaving it empty gives 200.'
    r = _post(client, {'template_id': 'sn2002ap', 'band': 'B',
                       'require_time_origin_kind': 'event-t0', 'n_times': 5})
    assert r.status_code == 409
    b = r.get_json()
    assert b['code'] == 'TL_TIME_ORIGIN_UNAVAILABLE'
    assert b['epoch_zero_kind'] == 'first_point'
    assert 'sn2002ap' not in b['alternatives'] and b['alternatives']
    # left empty ⇒ 200 with time_origin.kind=table-first-row + CA-14
    r = _post(client, {'template_id': 'sn2002ap', 'band': 'B', 'n_times': 5})
    assert r.status_code == 200
    c = r.get_json()['curve']
    assert c['time_origin']['kind'] == 'table-first-row'
    assert 'CA-14' in c['domain']['alerts']


def test_predict_user_time_origin_rel_seconds(client):  # ST-9 / F-05'
    'a reference MJD given ⇒ time_rel_s = (t_obs − (user − t_zero))·86400, computed server-side.'
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
                       'times_rest_days': [6, 9], 'time_origin': 53793.0})
    assert r.status_code == 200
    c = r.get_json()['curve']
    assert c['time_origin']['kind'] == 'user-supplied'
    tz = c['time_origin']['t_zero_mjd']
    assert tz is not None
    rel = c['points']['time_rel_s']
    for t_obs, rs in zip(c['points']['time_obs_days'], rel):
        assert rs == pytest.approx((t_obs - (53793.0 - tz)) * 86400.0, abs=1e-3)


def test_predict_deterministic(client):  # T-17
    body = {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
            'times_rest_days': [6, 9]}
    a = _post(client, body).get_data(as_text=True)
    b = _post(client, body).get_data(as_text=True)
    assert a == b                                                 # bitwise equal


# error codes not borrowed from one another (T-16/T-32) and leak prevention (T-30)

def test_error_codes_distinct_and_scrubbed(client):  # T-16 / T-32 / T-30
    cases = [
        ({'template_id': 'nope123', 'band': 'B'}, 404, 'TL_TEMPLATE_UNKNOWN'),
        ({'template_id': 'sn2006aj', 'band': 'b'}, 422, 'TL_BAND_UNKNOWN'),
        ({'template_id': 'at2017gfo', 'band': 'Ks', 'z': 0.05, 'n_times': 10},
         409, 'TL_OUT_OF_DOMAIN'),   # Ks on this surface only for z∈[0.293,1.512] (measured on the engine)
        ({'template_id': 'sn2006aj', 'band': 'B', 'z': 0.01, 'n_times': 10},
         409, 'TL_LOW_Z_DISTANCE'),
        ({'template_id': 'sn2006aj', 'band': 'B', 'z': 'nan'},
         400, 'TL_PARAM_NOT_FINITE'),
        ({'template_id': 'sn2006aj', 'band': 'B',
          'times_rest_days': list(range(1, 514))}, 400, 'TL_QUOTA'),
        ({'template_id': 'sn2006aj', 'band': 'B',
          'extrapolation': 'linear'}, 400, 'TL_INCONSISTENT_ARGS'),
        ({'template_id': 'sn2006aj', 'band': 'B',
          'reddening': {'law': 'powerlaw'}}, 400, 'TL_DECLARE_MISSING'),
    ]
    seen = set()
    for body, http, code in cases:
        r = _post(client, body)
        assert r.status_code == http, (code, r.status_code, r.get_json())
        b = r.get_json()
        assert b['code'] == code, (code, b)
        assert isinstance(b['error'], str) and b['error']
        assert _NO_ABS.search(r.get_data(as_text=True)) is None   # T-30
        seen.add(code)
    assert len(seen) == len(cases)                                # T-32: never borrowed from one another


def test_validation_failures_never_touch_engine(client, monkeypatch):  # T-33
    "request-shape/quota/declaration-class validation failures must be rejected before the engine call (ST-2). (Band membership is a closed vocabulary of the engine's filter bank; E_FILTER is raised by the engine and is not part of this case's zero-call assertion.)"
    import chromashift
    calls = []
    def spy(*a, **kw):
        calls.append((a, kw))
        raise AssertionError("validation-failure paths must not reach the engine's predict_template")
    monkeypatch.setattr(chromashift, 'predict_template', spy)
    bad = [
        {'template_id': 'nope123', 'band': 'B'},                  # unknown template
        {'template_id': 'sn2006aj', 'band': 'B', 'z': 0.01},      # low z
        {'template_id': 'sn2006aj', 'band': 'B', 'z': 'nan'},     # non-finite
        {'template_id': 'sn2006aj', 'band': 'B',
         'times_rest_days': list(range(1, 514))},                 # quota
        {'template_id': 'sn2006aj', 'band': 'B',
         'times_rest_days': [1], 'times_obs_days': [1]},          # mutual exclusion
        {'template_id': 'sn2006aj', 'band': 'B',
         'extrapolation': 'linear'},                              # not acked
        {'template_id': 'sn2006aj', 'band': 'B',
         'reddening': {'law': 'powerlaw'}},                       # missing beta
        {'template_id': 'sn2002ap', 'band': 'B',
         'require_time_origin_kind': 'event-t0'},                 # Q-11
    ]
    for body in bad:
        r = _post(client, body)
        assert r.status_code in (400, 404, 409), r.get_json()
    assert calls == []


def test_predict_busy_429(client):  # T-31 / ST-4
    'the semaphore occupied ⇒ an immediate 429 TL_BUSY (no queuing); the 429 path does not consume the semaphore.'
    from routes.tmplib import _PREDICT_SEM
    assert _PREDICT_SEM.acquire(blocking=False)
    try:
        r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'n_times': 5})
        assert r.status_code == 429
        assert r.get_json()['code'] == 'TL_BUSY'
    finally:
        _PREDICT_SEM.release()
    # available immediately after release (the 429 branch neither over-releases nor under-releases)
    r = _post(client, {'template_id': 'sn2006aj', 'band': 'B', 'n_times': 5})
    assert r.status_code == 200


def test_manifest_error_kinds_disclosed(client):  # the T-33 second half / F-54 corroboration
    "the nine templates' manifest redshift.error_kind: those declaring error must carry a kind inside the closed enumeration; kinds with no declared error are likewise empty (not fabricated). Passed through verbatim by API-3."
    with_err = {'at2017gfo', 'ep250108a', 'sn2002ap', 'sn2006aj', 'sn2010bh'}
    for tid in sorted({t for v in ORIGIN_KIND.values() for t in v}):
        b = client.get(f'/api/tmplib/templates/{tid}').get_json()
        rz = b['manifest'].get('redshift') or {}
        if tid in with_err:
            assert rz.get('error') is not None, tid
            assert rz.get('error_kind') in ('line-precision', 'line-scatter',
                                            'unestablished'), (tid, rz)
        else:
            assert rz.get('error') is None and rz.get('error_kind') is None, \
                (tid, rz)
