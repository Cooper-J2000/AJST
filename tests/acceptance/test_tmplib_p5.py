"The template library × K-correction P5 acceptance: API-14's metadata editing + API-2's T0 convention column. Anchors (all first re-verified on the real machine, then written into asserts): - at2017gfo.yaml is a shipped manifest; API-14 rewrites it directly (the whole file rewritten, history carried by AJST-Data's git), changing the label while leaving the other fields untouched; - sn2006aj is a first_point zero; at2017gfo is a fixed relative zero + the in-catalog counterpart GRB170817A's t0; - the edit validation shares the template-making wizard's conventions (Q-12's pairing, U-22, F-18/F-47), all first verified by calling tmplib.edit.validate_edit directly. Disk-write cases always go through an isolated catalog root with AJST_TMPLIB_DIR pointing at tmp_path (the same discipline as P2: production tmplibrary allows writes only on real API request paths). The edit+rebuild case really walks API-14 once (including the surface build, ~2 s); API-2's T0-column cases read the real catalog only."
import json
import os
import re
import shutil
import sys

import pytest
import yaml

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_ROOT = os.path.join(os.path.dirname(_BACKEND), 'catadata', 'tmplibrary')
_NO_ABS = re.compile(r'/home/|/Users/|/root/')   # T-30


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


def _login(c, role='admin', username='p5-acc'):
    with c.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = username
        s['role'] = role


def _logout(c):
    with c.session_transaction() as s:
        s.clear()


# tmp library root: a real API-5 build of one wizard template + a copy of one commented factory manifest

@pytest.fixture(scope='module')
def built(client, tmp_path_factory):
    'tmp library root: API-5 builds the EP250108a template + copies in at2017gfo.yaml (with comments) and its index entry. Yields (root_path, wizard-template id).'
    root = tmp_path_factory.mktemp('tmplib-p5')
    (root / 'templates').mkdir()
    (root / 'data' / 'raw').mkdir(parents=True)
    (root / 'data' / 'surfaces').mkdir(parents=True)
    shutil.copytree(os.path.join(_ROOT, 'data', 'filters'),
                    root / 'data' / 'filters')
    old = os.environ.get('AJST_TMPLIB_DIR')
    os.environ['AJST_TMPLIB_DIR'] = str(root)
    try:
        from tmplib import engine
        engine.reset_caches()
        _login(client)
        decl = {
            'id': 'p5acc-ep250108a', 'transient_id': 'EP250108a',
            'object_class': 'GRB afterglow',
            'redshift': {'value': 0.176, 'source': 'the in-library redshift_ref (the P5 anchor)'},
            'distance': {'kind': 'cosmological'},
            'rowset': 'raw', 'null_system_policy': 'drop',
            'require_min_bands': 2,
        }
        r = client.post('/api/tmplib/templates', json=decl)
        assert r.status_code == 200, r.get_data(as_text=True)[:500]
        tid = r.get_json()['id']
        # the commented factory manifest: the file + the index entry (shadow entry, origin=shipped)
        shutil.copy2(os.path.join(_ROOT, 'templates', 'at2017gfo.yaml'),
                     root / 'templates' / 'at2017gfo.yaml')
        lib = json.loads((root / 'library.json').read_text(encoding='utf-8'))
        shipped_entry = json.loads(
            open(os.path.join(_ROOT, 'library.json'), encoding='utf-8')
            .read())['templates']['at2017gfo']
        lib['templates']['at2017gfo'] = shipped_entry
        (root / 'library.json').write_text(
            json.dumps(lib, ensure_ascii=False, indent=1), encoding='utf-8')
    finally:
        if old is None:
            os.environ.pop('AJST_TMPLIB_DIR', None)
        else:
            os.environ['AJST_TMPLIB_DIR'] = old
        from tmplib import engine
        engine.reset_caches()
    return root, tid


@pytest.fixture
def tmp_env(built):
    'during the request the library root points at the tmp root and is restored when the function ends (the same discipline as P2).'
    root, _ = built
    old = os.environ.get('AJST_TMPLIB_DIR')
    os.environ['AJST_TMPLIB_DIR'] = str(root)
    yield root
    if old is None:
        os.environ.pop('AJST_TMPLIB_DIR', None)
    else:
        os.environ['AJST_TMPLIB_DIR'] = old
    from tmplib import engine
    engine.reset_caches()


# API-14: the permission gate

def test_edit_requires_auth(client, tmp_env):
    _logout(client)   # the built fixture has logged in; an explicit logout guarantees anonymity
    r = client.patch('/api/tmplib/templates/p5acc-ep250108a',
                     json={'label': 'x'})
    assert r.status_code == 401


def test_edit_requires_admin(client, tmp_env):
    _login(client, role='user', username='p5-nonadmin')
    try:
        r = client.patch('/api/tmplib/templates/p5acc-ep250108a',
                         json={'label': 'x'})
        assert r.status_code == 403
    finally:
        _logout(client)


# API-14: the validation battery (the same convention as Q-2/Q-12/U-22/F-18/F-47; all 400, zero disk writes)

def test_edit_validation_battery(client, tmp_env):
    _login(client)
    try:
        tid = 'p5acc-ep250108a'
        before = open(os.path.join(
            str(tmp_env), 'templates', f'{tid}.yaml'), encoding='utf-8').read()
        cases = [
            ({'redshift': {'value': -0.5}}, 'z<0'),
            ({'redshift': {'error': 0.001}}, 'error without kind (Q-12)'),
            ({'distance': {'kind': 'measured'}}, 'measured without mu/d_L (U-22)'),
            ({'validity': {'require_min_bands': 1}}, 'rmb<2（F-47）'),
            ({'validity': {'require_min_bands': 3, 'notes': ''}}, 'rmb>2 with notes emptied (F-47)'),
            ({'bands': ['g']}, 'a field outside the allowlist'),
            ({'epoch_zero': {'kind': 'column'}}, 'the column zeropoint does not go through web editing'),
            ({'epoch_zero': {'unit': 'hour'}}, 'an illegal epoch_zero.unit'),
        ]
        for body, tag in cases:
            r = client.patch(f'/api/tmplib/templates/{tid}', json=body)
            assert r.status_code == 400, f'{tag}: {r.status_code} {r.get_json()}'
            assert r.get_json()['code'] == 'TL_DECLARE_MISSING', tag
        after = open(os.path.join(
            str(tmp_env), 'templates', f'{tid}.yaml'), encoding='utf-8').read()
        assert before == after          # all validation failures ⇒ not a single byte written
    finally:
        _logout(client)


def test_edit_no_change_400(client, tmp_env):
    _login(client)
    try:
        tid = 'p5acc-ep250108a'
        cur = yaml.safe_load(open(os.path.join(
            str(tmp_env), 'templates', f'{tid}.yaml'), encoding='utf-8'))
        r = client.patch(f'/api/tmplib/templates/{tid}',
                         json={'label': cur['label']})
        assert r.status_code == 400
        assert r.get_json()['code'] == 'TL_INCONSISTENT_ARGS'
    finally:
        _logout(client)


# API-14: direct rewrite of the factory manifest (rebuild=false, no surface build)

def test_edit_direct_rewrite_shipped(client, tmp_env):
    _login(client)
    try:
        path = os.path.join(str(tmp_env), 'templates', 'at2017gfo.yaml')
        r = client.patch('/api/tmplib/templates/at2017gfo', json={
            'label': 'AT 2017gfo / GW170817 (kilonova, the direct-rewrite test)',
            'rebuild': False})
        assert r.status_code == 200, r.get_data(as_text=True)[:500]
        body = r.get_json()
        assert body['code'] == 'TL_OK'
        assert body['rebuilt'] is False and body['state'] == 'stale'
        assert body['changed'] == ['label']
        assert _NO_ABS.search(r.get_data(as_text=True)) is None
        after = open(path, encoding='utf-8').read()
        data = yaml.safe_load(after)
        assert data['label'].endswith('direct-rewrite test)')
        assert data['redshift']['value'] == pytest.approx(0.009783)  # everything else untouched
        # direct rewrite: no templates/.bak backup layer generated
        assert not os.path.isdir(os.path.join(str(tmp_env), 'templates', '.bak'))
        # the index label synced
        lib = json.loads(open(os.path.join(str(tmp_env), 'library.json'),
                              encoding='utf-8').read())
        assert lib['templates']['at2017gfo']['label'].endswith('direct-rewrite test)')
        assert lib['templates']['at2017gfo']['state'] == 'stale'
        assert 'history' not in lib                    # the lineage has been removed
    finally:
        _logout(client)


# API-14: edit + immediate rebuild (a real surface build); predictions follow the new z

def test_edit_and_rebuild_then_predict(client, tmp_env):
    _login(client)
    try:
        tid = 'p5acc-ep250108a'
        r = client.patch(f'/api/tmplib/templates/{tid}', json={
            'redshift': {'value': 0.18},
            'epoch_zero': {'source': "EP250108a's trigger epoch (the P5 edit anchor)"},
            'citation_append': 'the P5 acceptance appended reference',
            'rebuild': True})
        assert r.status_code == 200, r.get_data(as_text=True)[:600]
        body = r.get_json()
        assert body['code'] == 'TL_OK' and body['rebuilt'] is True
        assert body['state'] == 'fresh', body.get('stale_because')
        assert set(body['changed']) == {'redshift.value', 'epoch_zero.source',
                                        'citation_append'}
        data = yaml.safe_load(open(os.path.join(
            str(tmp_env), 'templates', f'{tid}.yaml'), encoding='utf-8'))
        assert data['redshift']['value'] == pytest.approx(0.18)
        assert data['photometry']['time']['epoch_zero']['source'] == \
            "EP250108a's trigger epoch (the P5 edit anchor)"
        assert data['provenance']['citations'][-1] == 'the P5 acceptance appended reference'
        # the prediction's default z follows the new declaration (Q-4: z not passed = the template's own z); bands take the nodes actually present on the surface
        rl = client.get('/api/tmplib/templates')
        bands = [t for t in rl.get_json()['templates']
                 if t['id'] == tid][0]['bands']
        r2 = client.post('/api/tmplib/predict',
                         json={'template_id': tid, 'band': bands[0],
                               'n_times': 8})
        assert r2.status_code == 200, r2.get_data(as_text=True)[:400]
        assert r2.get_json()['curve']['z'] == pytest.approx(0.18)
    finally:
        _logout(client)


def test_edit_lowz_guard(client, tmp_env):
    'z<0.02 + cosmological without the allow ⇒ 400; allowed through once allow_low_z is ticked (F-18).'
    _login(client)
    try:
        tid = 'p5acc-ep250108a'
        r = client.patch(f'/api/tmplib/templates/{tid}', json={
            'redshift': {'value': 0.01}, 'rebuild': False})
        assert r.status_code == 400
        assert 'distance.allow_low_z' in r.get_json().get('missing', [])
        r = client.patch(f'/api/tmplib/templates/{tid}', json={
            'redshift': {'value': 0.01},
            'distance': {'allow_low_z': True}, 'rebuild': False})
        assert r.status_code == 200, r.get_data(as_text=True)[:400]
        data = yaml.safe_load(open(os.path.join(
            str(tmp_env), 'templates', f'{tid}.yaml'), encoding='utf-8'))
        assert data['distance']['allow_low_z'] is True
        assert data['redshift']['value'] == pytest.approx(0.01)
    finally:
        _logout(client)


# API-2: the T0 convention column (the real database, read-only)

def test_templates_list_t0_fields(client):
    r = client.get('/api/tmplib/templates')
    assert r.status_code == 200
    assert _NO_ABS.search(r.get_data(as_text=True)) is None
    tpls = {t['id']: t for t in r.get_json()['templates']}
    for tid, t in tpls.items():
        assert 'epoch_zero' in t and 'catalog_t0' in t and 'counterpart' in t, tid
        if t['epoch_zero'] is not None:
            assert t['epoch_zero']['kind'] in ('fixed', 'first_point', 'column')
    assert tpls['sn2006aj']['epoch_zero']['kind'] == 'first_point'
    assert tpls['at2017gfo']['epoch_zero']['kind'] == 'fixed'
    assert tpls['at2017gfo']['counterpart'] == 'GRB170817A'
    assert tpls['at2017gfo']['catalog_t0']            # GRB170817A has a t0 in the database
