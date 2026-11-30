'L2: HTTP-layer smoke tests (Flask test_client; no ports opened, no database writes, no network). Why test_client rather than a temporary port: backend/app.py has the factory create_app(), and test_client runs the complete route stack directly (URL mapping → views → jsonify), testing exactly the "HTTP contract" layer without port conflicts, without racing to start/stop services, and with tracebacks directly visible on failure. The service process\'s own health is group 6 of scripts/preflight.sh\'s job; the two complement each other. This file sends GET only. Write paths (POST/PUT/DELETE under /api/*) are never touched — write paths would touch the production database, belong to manual/dedicated acceptance, and are outside smoke scope. Coverage is set by the design spec as the "downgraded version": **status codes + JSON shapes + a few cross-layer invariants**, no whole-database numeric assertions. Several invariants are this file\'s focus (all shapes of pitfalls already hit): 1. /api/* always returns strictly parseable JSON — historically closure\'s NaN/Infinity made browsers\' JSON.parse fail outright (Flask\'s jsonify outputs illegal JSON by default), so a parse_constant hook enforces it rather than plain json.loads (which tolerates NaN by default). 2. Auth-gated endpoints must return 401 JSON, never a 500 or an HTML login page. 3. Not logged in, bad parameters, and nonexistent ids must all be structured JSON errors (an error key). 4. /api/sed/closure_relations must match the on-disk backend/sedfit/closure_relations.json item by item — guarding against an interface cache/another copy letting L1\'s locked conventions leak at the HTTP layer. 5. /api/stats/overview\'s n_lightcurves / n_transients must equal the catalog\'s actual row counts. 6. All GET endpoints are swept once; 5xx is never allowed.'
import json
import os

import pytest

from app import create_app

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CLOSURE_JSON = os.path.join(_REPO, 'backend', 'sedfit', 'closure_relations.json')


def _reject(const):
    raise AssertionError(
        f"The response contains an invalid JSON constant {const}: Flask jsonify emits NaN/Infinity as-is, and the browser's JSON.parse fails (the closure endpoint had this form historically)"
    )


@pytest.fixture(scope='module')
def client():
    'TESTING=True: uncaught exceptions in views propagate straight into the test (with traceback) instead of being swallowed into a 500 — smoke tests want exactly this "loud explosion".'
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    assert resp.headers.get('Content-Type', '').startswith('application/json'), \
        f"The Content-Type of {resp.request.path} is {resp.headers.get('Content-Type')!r}; it should be JSON"
    return json.loads(resp.get_data(as_text=True), parse_constant=_reject)


# Public read endpoints: status codes + top-level shape
# (path, top-level type, required keys)

PUBLIC_READS = [
    ('/api/transients?per_page=3',  dict, {'items', 'page', 'per_page', 'total'}),
    ('/api/transients/meta',        dict, {'items'}),
    ('/api/transients/tags',        dict, {'tags'}),
    ('/api/transients/sub_tags',    dict, {'sub_tags'}),
    ('/api/lightcurves?per_page=3', dict, {'items', 'total'}),
    ('/api/stats/overview',         dict, {'n_lightcurves', 'n_transients', 'n_bands'}),
    ('/api/stats/hosts',            dict, {'n_hosts', 'n_transients'}),
    ('/api/stats/bands',            list, None),
    ('/api/stats/redshifts',        dict, {'n', 'values'}),
    ('/api/stats/tags',             dict, {'tags'}),
    ('/api/filters',                list, None),
    ('/api/tags',                   list, None),
    ('/api/articles',               list, None),
    ('/api/spectra',                list, None),
    ('/api/sed/models',             dict, {'models', 'laws', 'defaults', 'series'}),
    ('/api/sed/closure_relations',  dict, {'_meta', 'relations'}),
    ('/api/relations',              dict, {'relations', 'coverage'}),
    ('/api/hostfit/config',         dict, {'pcigale', 'prospector'}),
    ('/api/auth/status',            dict, {'authenticated'}),
    ('/api/extinction/status',      dict, {'available', 'dust_map'}),
    ('/api/gcn/status',             dict, {'count', 'latest_id'}),
    ('/api/gcn/ids',                dict, {'ids'}),
]


@pytest.mark.parametrize('path,kind,keys', PUBLIC_READS)
def test_public_read_endpoint(client, path, kind, keys):
    resp = client.get(path)
    assert resp.status_code == 200, f'{path} → {resp.status_code}'
    body = _json(resp)
    assert isinstance(body, kind), f"The top level of {path} should be {kind.__name__} but is {type(body).__name__}"
    if keys:
        assert keys <= set(body), f"{path} is missing keys {keys - set(body)}"


def test_pagination_per_page_is_honoured(client):
    'per_page is a contract: at most as many items as requested are returned (guards against pagination parameters being silently ignored)'
    for path, key in [('/api/transients?per_page=5', 'items'),
                      ('/api/lightcurves?per_page=7', 'items')]:
        body = _json(client.get(path))
        assert len(body[key]) <= int(path.split('per_page=')[1].split('&')[0])
        assert body['total'] >= len(body[key])
        assert body['total'] > 0, f"{path} has a total of 0 — the database may be empty (preflight would also report)"


# Authentication gate: when not logged in, must be a JSON 401

AUTH_GATED = [
    '/api/admin/users',
    '/api/export/transients',
    '/api/export/lightcurves/GRB221009A',
    '/api/export/host_photometry/GRB221009A',
    '/api/filters/pcigale_builtin',
    '/api/filters/svo_search?q=SDSS+r',
    '/api/ingest/resolve',
]


@pytest.mark.parametrize('path', AUTH_GATED)
def test_auth_gated_endpoint_returns_json_401(client, path):
    resp = client.get(path)
    assert resp.status_code == 401, f"{path} → {resp.status_code} (should be 401)"
    body = _json(resp)
    assert 'error' in body


# Error shape: both 400 / 404 must be structured JSON

def test_missing_required_param_is_400(client):
    '/api/sed/epochs without transient_id → 400 + error (not 500)'
    resp = client.get('/api/sed/epochs')
    assert resp.status_code == 400
    assert 'error' in _json(resp)


@pytest.mark.parametrize('path', [
    '/api/transients/__NO_SUCH_TRANSIENT__',
    '/api/hosts/__NO_SUCH_TRANSIENT__',
    '/api/spectra/99999999',
    '/api/sed/jobs/99999999',
    '/api/nope-not-a-route',
])
def test_unknown_resource_is_structured_404(client, path):
    resp = client.get(path)
    assert resp.status_code == 404, f"{path} → {resp.status_code} (should be 404)"
    assert 'error' in _json(resp), f"The 404 of {path} has no error key"


# Cross-layer invariants

def test_closure_relations_endpoint_matches_the_file(client):
    'The HTTP layer must match the L1-locked table item by item (guards against the API keeping another copy)'
    served = {r['id']: r for r in _json(client.get('/api/sed/closure_relations'))['relations']}
    on_disk = {r['id']: r for r in json.load(open(_CLOSURE_JSON))['relations']}
    assert set(served) == set(on_disk)
    for rid, r in on_disk.items():
        assert served[rid]['alpha'] == r['alpha'], f"The alpha coefficients of {rid} disagree"
        assert served[rid]['beta'] == r['beta'], f"The beta definitions of {rid} disagree"
        assert served[rid]['ref'] == r['ref'], f"The ref of {rid} disagrees"


def test_stats_overview_counts_match_the_database(client, db_cur):
    '/api/stats/overview is the entry point of host statistics — the counts must match the actual row counts in the database'
    db_cur.execute('SELECT count(*) AS n FROM lightcurves')
    n_lc = db_cur.fetchone()['n']
    db_cur.execute('SELECT count(*) AS n FROM transients')
    n_tr = db_cur.fetchone()['n']
    body = _json(client.get('/api/stats/overview'))
    assert body['n_lightcurves'] == n_lc, f"API {body['n_lightcurves']} ≠ in-database {n_lc}"
    assert body['n_transients'] == n_tr, f"API {body['n_transients']} ≠ in-database {n_tr}"


def test_transient_detail_round_trip(client):
    'Take a real id from the list → fetch the details; the fields and the id must match up'
    first = _json(client.get('/api/transients?per_page=1'))['items'][0]
    tid = first['id']
    detail = _json(client.get(f'/api/transients/{tid}'))
    assert detail['id'] == tid
    for k in ('ra', 'dec', 'lc_count', 'pos_error_confidence'):
        assert k in detail, f"Details missing field {k}"
    assert detail['lc_count'] == first['lc_count']


def test_host_detail_includes_distance_modulus(client, db_cur):
    'The host preview uses the host redshift and its own Planck18 distance modulus.'
    db_cur.execute('SELECT transient_id FROM host_galaxies ORDER BY transient_id LIMIT 1')
    row = db_cur.fetchone()
    if not row:
        pytest.skip('There are no host galaxies in the database yet')
    detail = _json(client.get(f"/api/hosts/{row['transient_id']}"))
    assert 'distmod' in detail
    if detail['redshift'] is not None and detail['redshift'] > 0:
        from models import distance_modulus
        assert detail['distmod'] == distance_modulus(detail['redshift'])
    else:
        assert detail['distmod'] is None


def test_pos_error_confidence_is_controlled(client):
    'v2.36: the localization uncertainty confidence level must appear in both list and details, with values restricted (90/68/3sigma/1sigma or null)'
    allowed = (None, '90', '68', '3sigma', '1sigma')
    items = _json(client.get('/api/transients?per_page=50'))['items']
    assert items, 'There are no sources in the database'
    for it in items:
        assert 'pos_error_confidence' in it, 'List missing pos_error_confidence field'
        assert it['pos_error_confidence'] in allowed, \
            f"The {it['id']} pos_error_confidence={it['pos_error_confidence']!r} is outside the controlled value set"
    detail = _json(client.get(f"/api/transients/{items[0]['id']}"))
    assert 'pos_error_confidence' in detail, 'Details missing pos_error_confidence field'


def test_spectrum_detail_and_download_round_trip(client):
    'Spectrum details + download: the details are JSON, the download is the raw file body (not JSON, not empty)'
    spectra = _json(client.get('/api/spectra'))
    if not spectra:
        pytest.skip('There are no spectra in the database yet')
    sid = spectra[0]['id']
    detail = _json(client.get(f'/api/spectra/{sid}'))
    assert {'data', 'meta'} <= set(detail)

    dl = client.get(f'/api/spectra/{sid}/download')
    assert dl.status_code == 200
    assert dl.get_data(), 'The download content is empty'
    assert not dl.headers.get('Content-Type', '').startswith('application/json'), \
        'The download endpoint must not return JSON (it should return the raw text file)'


# Full GET sweep: no endpoint may return 5xx

_SUBS = {'<int:cid>': '1', '<int:spec_id>': '1', '<int:job_id>': '1',
         '<transient_id>': 'GRB221009A', '<tid>': 'GRB221009A',
         '<kind>': 'log', '<name>': 'closure_relations'}


def _all_get_paths(client):
    paths = []
    for rule in client.application.url_map.iter_rules():
        if sorted(rule.methods - {'HEAD', 'OPTIONS'}) != ['GET']:
            continue
        if rule.rule.startswith('/static') or '<path:filename>' in rule.rule:
            continue
        p = rule.rule
        for k, v in _SUBS.items():
            p = p.replace(k, v)
        paths.append((rule.rule, p))
    return paths


def test_no_get_endpoint_returns_5xx(client):
    "Sweep all read-only endpoints (including auth gates / nonexistent ids); not a single 5xx is allowed. Note that under TESTING=True uncaught exceptions are raised directly, so this also covers the 'blowing up into a 500' kind."
    bad = []
    for rule, path in _all_get_paths(client):
        st = client.get(path).status_code
        if st >= 500:
            bad.append((rule, path, st))
    assert not bad, f"An endpoint returned 5xx: {bad}"
    assert len(_all_get_paths(client)) >= 40, 'Fewer than 40 read-only endpoints; the sweep coverage is suspect'


def test_api_error_paths_are_json_not_html(client):
    'That 2026-09 case where /api/stats was hit on a wrong path returned JSON instead of HTML — keep this behavior'
    for path in ('/api/stats', '/api/definitely-not-here'):
        resp = client.get(path)
        assert resp.status_code == 404
        assert resp.headers.get('Content-Type', '').startswith('application/json')
        assert 'error' in json.loads(resp.get_data(as_text=True))
