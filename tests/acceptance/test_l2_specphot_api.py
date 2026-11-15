"L2: specphot's HTTP contract (a Flask test_client; read-only paths + POST contracts with a faked session). Coverage (02 §5): A-3/A-5: not-yet-due endpoints jsonify explicitly (501/E-13); all responses carry spec_phot_version + warnings[]. API-1 meta: no spectrum_id ⇒ requires_spectrum + spectrum-level nulls; with an id ⇒ the two convention keys / flux_median_cgs/lambda_frame/read_stats/n_catalog_anchors; a bad id ⇒ 404. API-5 curve/<id>: point sets peak-normalized, Å ascending, curve_kind via the registry; unknown/curve-less bands ⇒ E-14/E-04. API-6 health: deps' three keys + the gate slack + the cache entry count (M-7). API-7 parse: shape/unit verdicts/the format_hint gate (F-76)/a busy gate ⇒ 429 (ST-1/ST-12). API-8 ebv: invalid coordinates ⇒ E-14 bad_coordinates with the copy containing an example; an unavailable map ⇒ 200 + CA-23 (A-8); T-46: HMS and decimal degrees give the same E(B−V) (4 decimals). Auth: since 2026-10-05 the five POST endpoints (parse/ebv/photometry/continuum/line) are open to unauthenticated visitors (read-only computation end to end); what visitors hit is parameter validation, not 401 (API-2's contract body is in test_l2_specphot_photometry.py). No database writes; ebv goes only through the host extinction's read-only query (Q-30)."
import json

import pytest

from app import create_app

import extinction
import specphot
from specphot import registry


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    assert resp.headers.get('Content-Type', '').startswith('application/json'), \
        f"{resp.request.path} is not a JSON response"
    return json.loads(resp.get_data(as_text=True))


def _login(client):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'contract-tester'
        s['role'] = 'user'


def _logout(client):
    'The login state of the module-level client leaks across cases; it must be explicitly cleared before guest (not-logged-in) cases.'
    with client.session_transaction() as s:
        s.clear()


VALID_TEXT = ('# wavelength_unit: angstrom\n# redshift: 0.5\n'
              + '\n'.join(f'{4000 + i * 10} {1e-15 * (1 + i * 0.01)}' for i in range(12)))


# A-5 / T-26 (subset): responses always carry spec_phot_version and warnings

def test_a5_every_response_carries_version_and_warnings(client):
    _login(client)
    responses = [
        client.get('/api/specphot/health'),
        client.get('/api/specphot/meta'),
        client.get('/api/specphot/curve/V'),
        client.get('/api/specphot/meta?spectrum_id=99999'),          # 404 error responses are held to the same requirement
        client.post('/api/specphot/parse', json={'text': VALID_TEXT}),
        client.post('/api/specphot/parse', json={'text': '1 2'}),    # 400 error responses are held to the same requirement
        client.post('/api/specphot/photometry', json={}),            # 400 validation errors are held to the same requirement
    ]
    for r in responses:
        d = _json(r)
        assert 'spec_phot_version' in d, r.request.path
        assert isinstance(d.get('warnings'), list), r.request.path


# ─── API-6：health ──────────────────────────────────────────────────────

def test_api6_health_shape(client):
    d = _json(client.get('/api/specphot/health'))
    assert d['spec_phot_version']
    # M-7: the three deps keys must match the measured environment key by key (on this machine all three of burst_advocate are importable)
    assert set(d['deps']) == {'astropy', 'dust_extinction', 'dustmaps'}
    assert all(isinstance(v, bool) for v in d['deps'].values())
    assert d['gate']['max'] == 1 and d['gate']['free'] in (0, 1)
    assert d['cache']['entries'] >= 0 and d['cache']['max'] == 200


# ─── API-1：meta ────────────────────────────────────────────────────────

def test_api1_meta_without_spectrum_id(client):
    d = _json(client.get('/api/specphot/meta'))
    assert d['requires_spectrum'] is True
    assert d['spectrum'] is None
    assert d['bands'] and isinstance(d['bands'], list)
    for b in d['bands']:
        assert {'id', 'wavelength', 'has_curve', 'curve_kind'} <= set(b)
    cov = d['curve_coverage']
    assert cov['n_bands'] == len(d['bands'])
    assert cov['n_with_curve'] == sum(1 for b in d['bands'] if b['has_curve'])
    # M-1 self-consistency: the 29 ids of registry correspond one-to-one with the bands that have curves in the DB
    assert cov['n_registered'] == len(registry.CURVE_REGISTRY)
    assert cov['unregistered_with_curve'] == []
    assert cov['registry_fingerprint'] == registry.registry_fingerprint()


def test_api1_meta_with_spectrum_id(client):
    sid = _json(client.get('/api/spectra?per_page=1'))[0]['id']
    d = _json(client.get(f'/api/specphot/meta?spectrum_id={sid}'))
    assert d['requires_spectrum'] is False
    sp = d['spectrum']
    assert sp['spectrum_id'] == sid
    assert sp['lambda_frame'] == 'vacuum'                  # F-79①: in-database spectra are already vacuum
    assert sp['lambda_frame_converted'] == 'host'
    assert sp['flux_median_cgs'] is not None               # V-17 echo
    assert 'flux_type' in sp and 'u_fluxes' in sp          # The two convention keys (the M-3 file side)
    assert sp['read_stats']['n_points'] == sp['n_points']
    assert isinstance(sp['n_catalog_anchors'], int) and sp['n_catalog_anchors'] >= 0
    assert sp['spec_hash']


def test_api1_meta_unknown_spectrum_id_is_404(client):
    r = client.get('/api/specphot/meta?spectrum_id=99999999')
    d = _json(r)
    assert r.status_code == 404
    assert d['code'] == 'spectrum_not_found'


# ─── API-5：curve/<id> ─────────────────────────────────────────────────

def test_api5_curve_shape_and_normalization(client):
    d = _json(client.get('/api/specphot/curve/V'))
    assert d['curve_kind'] == registry.curve_kind('V') == 'transmission'
    assert d['source_note']
    lam, t = d['lam_aa'], d['t']
    assert d['n_points'] == len(lam) == len(t)
    assert all(lam[i + 1] > lam[i] for i in range(len(lam) - 1))   # Ascending Å
    assert max(t) == pytest.approx(1.0)                            # Peak normalization
    assert all(x >= 0 for x in t)


def test_api5_curve_unknown_filter(client):
    r = client.get('/api/specphot/curve/no-such-filter')
    d = _json(r)
    assert r.status_code == 400
    assert d['code'] == 'bad_request_state' and d['reason'] == 'curve_invalid'


def test_api5_curve_filter_without_curve(client):
    meta = _json(client.get('/api/specphot/meta'))
    no_curve = next(b['id'] for b in meta['bands'] if not b['has_curve'])
    r = client.get(f'/api/specphot/curve/{no_curve}')
    d = _json(r)
    assert r.status_code == 400
    assert d['code'] == 'band_unusable' and d['reason'] == 'curve_missing'


# ─── API-7：parse ───────────────────────────────────────────────────────

def test_api7_open_to_guest(client):
    '2026-10-05 opening: not-logged-in guests may parse uploaded/pasted material (the first link of the read-only computation chain).'
    _logout(client)
    r = client.post('/api/specphot/parse', json={'text': VALID_TEXT})
    d = _json(r)
    assert r.status_code == 200 and d['ok'] is True


def test_api7_parse_shape(client):
    _login(client)
    d = _json(client.post('/api/specphot/parse', json={'text': VALID_TEXT}))
    assert d['ok'] is True
    for k in ('spec_hash', 'n_points', 'lam_aa', 'flux', 'flux_err', 'columns',
              'flux_unit', 'flux_unit_assumed', 'meta', 'meta_provenance',
              'read_stats', 'flux_median_cgs'):
        assert k in d, k
    assert d['n_points'] == 12 == len(d['lam_aa']) == len(d['flux'])
    assert d['columns'] == 2 and d['flux_err'] is None
    assert d['flux_unit_assumed'] is True
    assert d['meta']['z'] == 0.5 and d['meta_provenance']['z'] == 'file'
    assert d['read_stats']['n_points'] == 12


def test_api7_three_columns(client):
    _login(client)
    text = '# wavelength_unit: angstrom\n' + '\n'.join(
        f'{4000 + i * 10} {1e-15} {1e-16}' for i in range(12))
    d = _json(client.post('/api/specphot/parse', json={'text': text}))
    assert d['columns'] == 3
    assert d['flux_err'] == [1e-16] * 12
    assert d['read_stats']['has_err'] is True


def test_api7_format_hint_gate(client):
    'After P2+ of F-76 the closed set is {txt, fits, ecsv}; values outside the table still give E-14 upload_format_unsupported.'
    _login(client)
    r = client.post('/api/specphot/parse', json={'text': VALID_TEXT, 'format_hint': 'hdf5'})
    d = _json(r)
    assert r.status_code == 400
    assert d['reason'] == 'upload_format_unsupported'


# API-7: FITS/ECSV branches (P2+, F-76/T-81; the carriers are fabricated in memory, not written to disk)

_UP_ROWS = [[4000.0 + i * 10, 1e-15 * (1 + i * 0.01), 1e-16] for i in range(12)]


def _up_fits_b64():
    import io
    import base64
    import numpy as np
    from astropy.io import fits
    hdu = fits.BinTableHDU.from_columns(
        [fits.Column(name='wavelength', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in _UP_ROWS])),
         fits.Column(name='flux', format='D',
                     array=np.array([r[1] for r in _UP_ROWS])),
         fits.Column(name='flux_err', format='D',
                     array=np.array([r[2] for r in _UP_ROWS]))], name='SPECTRUM')
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    return base64.b64encode(buf.getvalue()).decode('ascii')


def _up_ecsv_text():
    import io
    import numpy as np
    import astropy.units as u
    from astropy.table import Table
    t = Table({'wavelength': np.array([r[0] for r in _UP_ROWS]) * u.AA,
               'flux': np.array([r[1] for r in _UP_ROWS]),
               'flux_err': np.array([r[2] for r in _UP_ROWS])})
    t.meta['redshift'] = 0.5
    buf = io.StringIO()
    t.write(buf, format='ascii.ecsv')
    return buf.getvalue()


def test_api7_fits_upload_via_content_b64(client):
    _login(client)
    r = client.post('/api/specphot/parse',
                    json={'format_hint': 'fits', 'content_b64': _up_fits_b64()})
    d = _json(r)
    assert r.status_code == 200 and d['ok'] is True
    assert d['format'] == 'fits'
    assert d['n_points'] == 12 and d['columns'] == 3
    assert d['flux_unit_assumed'] is True
    assert d['flux'] == [r[1] for r in _UP_ROWS]
    assert d['read_stats']['has_err'] is True


def test_api7_fits_sniffed_without_hint(client):
    _login(client)
    r = client.post('/api/specphot/parse', json={'content_b64': _up_fits_b64()})
    d = _json(r)
    assert r.status_code == 200 and d['format'] == 'fits'      # magic bytes detection


def test_api7_ecsv_upload_via_text(client):
    _login(client)
    r = client.post('/api/specphot/parse', json={'text': _up_ecsv_text()})
    d = _json(r)
    assert r.status_code == 200 and d['format'] == 'ecsv'      # '# %ECSV' header detection
    assert d['n_points'] == 12 and d['meta']['z'] == 0.5
    assert d['meta_provenance']['z'] == 'file'
    assert d['flux_err'] == [r[2] for r in _UP_ROWS]


def test_api7_format_mismatch_is_rejected(client):
    _login(client)
    r = client.post('/api/specphot/parse',
                    json={'text': VALID_TEXT, 'format_hint': 'ecsv'})
    d = _json(r)
    assert r.status_code == 400
    assert d['reason'] == 'upload_format_unsupported'           # The detection result disagrees with the hint
    r = client.post('/api/specphot/parse',
                    json={'format_hint': 'fits', 'text': VALID_TEXT})
    d = _json(r)
    assert r.status_code == 400
    assert d['reason'] == 'upload_unparseable'                  # fits missing content_b64


def test_api7_bad_base64_and_bad_magic(client):
    _login(client)
    r = client.post('/api/specphot/parse',
                    json={'format_hint': 'fits', 'content_b64': '!!!not-b64!!!'})
    d = _json(r)
    assert r.status_code == 400 and d['reason'] == 'upload_unparseable'
    import base64
    r = client.post('/api/specphot/parse',
                    json={'format_hint': 'fits',
                          'content_b64': base64.b64encode(b'NOTAFITS').decode()})
    d = _json(r)
    assert r.status_code == 400
    assert d['reason'] == 'upload_format_unsupported'           # Missing SIMPLE magic


def test_api7_fits_ambiguous_hdu_names_candidates(client):
    'T-81② over HTTP: multiple extensions ⇒ E-14 and the error names the candidate extensions, without picking one for the user.'
    import io
    import base64
    import numpy as np
    from astropy.io import fits
    cols = [fits.Column(name='wavelength', format='D', unit='Angstrom',
                        array=np.array([r[0] for r in _UP_ROWS])),
            fits.Column(name='flux', format='D',
                        array=np.array([r[1] for r in _UP_ROWS]))]
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(),
                  fits.BinTableHDU.from_columns(cols, name='OBS'),
                  fits.BinTableHDU.from_columns(cols, name='MODEL')]).writeto(buf)
    r = client.post('/api/specphot/parse',
                    json={'format_hint': 'fits',
                          'content_b64': base64.b64encode(buf.getvalue()).decode()})
    d = _json(r)
    assert r.status_code == 400
    assert d['reason'] == 'ambiguous_hdu'
    assert 'OBS' in d['error'] and 'MODEL' in d['error'] and 'hdu' in d['error']
    # Passes once the user specifies hdu
    r = client.post('/api/specphot/parse',
                    json={'format_hint': 'fits',
                          'content_b64': base64.b64encode(buf.getvalue()).decode(),
                          'hdu': 'MODEL'})
    d = _json(r)
    assert r.status_code == 200 and d['ok'] is True and d['n_points'] == 12


def test_api7_too_few_points_e14(client):
    _login(client)
    text = '# wavelength_unit: angstrom\n' + '\n'.join(
        f'{4000 + i * 10} 1e-15' for i in range(9))
    r = client.post('/api/specphot/parse', json={'text': text})
    d = _json(r)
    assert r.status_code == 400
    assert d['code'] == 'bad_request_state' and d['reason'] == 'too_few_points'


def test_api7_gate_busy_is_429(client):
    _login(client)
    assert specphot._compute_gate.acquire(blocking=False)
    try:
        r = client.post('/api/specphot/parse', json={'text': VALID_TEXT})
        d = _json(r)
        assert r.status_code == 429
        assert d['code'] == 'server_busy'                       # ST-1/ST-12: no queueing
    finally:
        specphot._compute_gate.release()


# ─── API-8：ebv ─────────────────────────────────────────────────────────

def test_api8_open_to_guest(client):
    '2026-10-05 opening: not-logged-in guests may query E(B−V) (when the dust map is unavailable it still returns 200+CA-23, A-8).'
    _logout(client)
    r = client.post('/api/specphot/ebv', json={'ra': '12:34:56.7', 'dec': '-05:06:07'})
    d = _json(r)
    assert r.status_code == 200 and 'available' in d


def test_api8_bad_coordinates_e14_with_example(client):
    _login(client)
    r = client.post('/api/specphot/ebv', json={'ra': 'garbage', 'dec': 'also-bad'})
    d = _json(r)
    assert r.status_code == 400
    assert d['code'] == 'bad_request_state' and d['reason'] == 'bad_coordinates'
    assert '12:34:56.7' in d['error']                           # The message contains an example (T-46)


def test_api8_map_unavailable_is_200_ca23(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(extinction, 'status',
                        lambda: {'available': False, 'error': 'test-forced'})
    r = client.post('/api/specphot/ebv', json={'ra': '12:34:56.7', 'dec': '-05:06:07'})
    d = _json(r)
    assert r.status_code == 200                                 # A-8: not a 500
    assert d['available'] is False and d['ebv'] is None
    assert 'CA-23' in [w['code'] for w in d['warnings']]


_DUST_OK = extinction.status()['available']


@pytest.mark.skipif(not _DUST_OK, reason='Dust map unavailable (the M-7 environment lacks dustmaps data)')
def test_api8_hms_and_decimal_give_same_ebv(client):
    'T-46: one valid HMS and one decimal-degree example each ⇒ the same E(B−V) (4 decimal places, the host _ebv_cache convention)'
    _login(client)
    d1 = _json(client.post('/api/specphot/ebv', json={'ra': '12:34:56.7', 'dec': '-05:06:07'}))
    d2 = _json(client.post('/api/specphot/ebv', json={'ra': '188.7362', 'dec': '-5.102'}))
    assert d1['available'] is True
    assert d1['ebv'] == d2['ebv']
    assert d1['rv'] == 3.1 and d1['law'] == 'P92'
    assert isinstance(d1['ebv'], float) and d1['ebv'] >= 0
    assert 'V' in (d1['alambda_ref'] or {})
    assert isinstance(d1['cold_start_ms'], int)


# Computation endpoint authentication (opened to not-logged-in guests as of 2026-10-05; the whole chain is read-only computation)
# Historical note: the 501 placeholder contract tests for API-3/4 were retired with the real implementations (from P2 2b, API-3 is at
# backend/specphot/continuum_api.py, and from P3 slice 2 API-4 is at lines_api.py;
# the API-4 contract tests are in test_l2_specphot_lines_api.py, and the three U-48 diagnostics keys still go through the
# E-13/501 phase='P3d'）。

def test_compute_endpoints_open_to_guest(client):
    'three computation endpoints, which no longer return 401 to not-logged-in guests; empty body ⇒ 400 parameter validation (E-14 family).'
    _logout(client)
    for path in ('/api/specphot/photometry', '/api/specphot/continuum', '/api/specphot/line'):
        r = client.post(path, json={})
        assert r.status_code == 400, (path, r.status_code)
