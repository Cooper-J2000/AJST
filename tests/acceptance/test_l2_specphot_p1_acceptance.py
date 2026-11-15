"L2: specphot's **P1 closing acceptance** addendum (02 §9's P1 row / §10's post-audit gap landings, concentrated). This file only adds the T-* entries that the existing specphot tests (test_l1_specphot_*, test_l2_specphot_*) were found **missing** after audit; already-covered entries are not repeated here (the mapping table is in P1's closing report): T-8: the frontend buildPhotometryRequest's defaults table compared item by item against the server photometry.py's defaults table. T-10: the ST zeropoint convention: marked skip per §10's original text (not run before M-5, the reason inlined). T-11: FZ-1's P1-measurable half: S1 always integrates in the observer frame ⇒ changing z only echoes without changing numbers (CA-07 / frame.x / kcorr / flux_transform_applied echoes; T-36's P1 echo half is here too). T-23: error/warning codes: no off-table codes at the source level + the E codes' wire mapping and English copy + P1-triggerable CA codes each triggered with non-empty copy (§5.3/§5.4's P1 subset). T-25 concurrency: a gate occupied ⇒ the slow side gets E-12(429); two threads submitting simultaneously ⇒ no 500s, no deadlocks. T-38 IA-8's tiering: every CA code the backend can emit has a tier in the frontend's groupOf (never falling to 'other'). T-41's upload-gate addendum: the byte gate's exact boundary (exactly 2,000,000 B accepted / 2,000,001 B refused) + the HTTP layer's 413/400 split (§5.3: body_too_big/too_many_points ⇒ 413, the rest 400). T-42 AnchorSet's server half: a same-band conflict ⇒ E-14(band_conflict) listing both rows; unticking ⇒ out of n_bands_used without triggering E-10; only 1 ticked band left ⇒ CA-14. T-43: taking only the hash without the array ⇒ an explicit 4xx (never 500, never silently emitting numbers); different hashes never hit each other's cache. T-47 uploads leave zero residue: catadata/ + backend/'s file counts and per-file mtimes, and the DB's three tables' row counts and max(id), all identical before/after (T-24's same snapshot convention, carrying its own READ ONLY connection); the in-process result cache holds no spectrum arrays (ST-3/ST-12/RO-5 asserted at the code level). T-48 the diagnostics' six switches: any one on ⇒ 501 feature_disabled; all off ({} with all six keys false) byte-identical to the baseline response without a diagnostics key (each recomputed independently after cache clearing, then compared). T-61: proxy de-biasing = the estimator itself: σ̂/σ_true ≈ k_proxy(ρ,j) (1%), recovering 1% after de-biasing; k_proxy's literature anchors 0.6455/0.8292/0.2646 (F-97①). T-62: the dual-j stability's estimator-level criterion: under white noise j=1/j=2 indistinguishable (<3%); under AR(1), j=C_SIGMA_STRIDE's estimate runs systematically larger (the take-the-larger semantics, F-97⑤). T-63/T-64' P1 structural scans: err_source{}'s vocabulary, err_scope{}'s vocabulary, 'none' ⇒ the key's value is JSON null + a written reason (never 0/''/NaN stand-ins), and every error key has its paired value key. Discipline: the db_cur fixture never used; T-47 carries its own psycopg2 read-only connection (READ ONLY + statement_timeout; unreachable is judged incomplete per T-24's letter, never skip); randomized criteria use seed = 20260927 (§10.1' meta-criteria); read-only end to end, uploads never written to disk."
import json
import math
import os
import re
import threading

import numpy as np
import pytest
from scipy.signal import lfilter

from app import create_app

import specphot
from specphot import errors as ER
from specphot import reader
from specphot.constants import C_MAX_UPLOAD_BYTES, C_SIGMA_STRIDE
from specphot.reader import SpecLoadError, load_upload_text

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FRONT_SPECPHOT = os.path.join(_REPO_ROOT, 'frontend', 'js', 'specphot')

ERR_SEED = 20260927          # §10.1 meta-criterion ②

# §3.12 / U-44: the six diagnostics enhancement switches (F-81…F-86); in P1 all are rendered but disabled
DIAG_SIX = ['z_from_lines', 'beta_matrix', 'resp_perturb',
            'anchor_reinsert', 'frame_probe', 'sky_subtract']

E_UNIVERSE = {f'E-{i:02d}' for i in range(1, 16)}
CA_UNIVERSE = {f'CA-{i:02d}' for i in range(1, 50)}

# F-94① err_source vocabulary (quantity-value channels beyond the pairing-exempt channels count/metadata/none)
ERR_SOURCE_WORDS = {'covariance', 'covariance_approx', 'delta_method',
                    'bootstrap', 'closed_form', 'profile', 'proxy'}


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


def _login(client, name='p1-acceptance-tester'):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = name
        s['role'] = 'user'


def _clear_result_cache():
    with specphot._cache_lock:
        specphot._result_cache.clear()


def _has_english(s):
    return bool(re.search(r'[A-Za-z]', s or '')) and not re.search(r'[\u3400-\u9fff]', s or '')


# Synthetic data (golden inline, the same convention as test_l2_specphot_photometry)

LAMS = [4000.0 + 10.0 * i for i in range(12)]                  # 12 points: <30 ⇒ CA-21
F0 = 1e-14
NOISE = [0.5, 1.3, 0.8, 1.6, 0.9, 1.4, 0.7, 1.2, 1.0, 0.6, 1.1, 0.75]
FLUX = [F0 * m for m in NOISE]
CC = {'band': 'test-custom-r', 'lam_aa': [3990.0, 4045.0, 4100.0],
      't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}           # pivot ≈ 4045 Å
CB = {'band': 'test-custom-b', 'lam_aa': [4010.0, 4065.0, 4120.0],
      't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}           # pivot ≈ 4065 Å
NL = {'band': 'test-narrow-r', 'lam_aa': [4010.0, 4060.0, 4110.0],
      't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}           # pivot ≈ 4060 Å
ANCHOR18 = [{'band': 'test-custom-r', 'mag': 18.0, 'mag_system': 'AB',
             'mag_err': 0.05}]


def _upload_body(flux=None, meta=None, anchor_rows=None, bands=None,
                 custom_curves=None, **over):
    body = {'spectrum': {'lam_aa': list(LAMS), 'flux': list(flux or FLUX),
                         'flux_err': None, 'meta': meta or {}},
            'bands': list(bands or ['test-custom-r']),
            'custom_curves': [dict(c) for c in (custom_curves or [CC])],
            'weighting': 'photon'}
    if anchor_rows is not None:
        body['anchor_rows'] = anchor_rows
    body.update(over)
    return body


def _post(client, body):
    return _json(client.post('/api/specphot/photometry', json=body))


def _up_text(n=12):
    return '# wavelength_unit: angstrom\n' + '\n'.join(
        f'{4000 + i * 10} 1e-15' for i in range(n))


# T-8: front-end defaults table ⇔ API-2 server-side defaults table, compared item by item

def _js_source(name):
    with open(os.path.join(FRONT_SPECPHOT, name), encoding='utf-8') as f:
        return f.read()


def test_t8_frontend_defaults_match_server_defaults():
    'T-8: the front-end defaults (workbench.js params initial values + results.js request-body assembly) are identical item by item to the server-side body.get(..., default) in photometry.py; the key set sent by the front end ⊆ the key set the server recognizes (keys that are missing have server-side defaults). golden line numbers noted per the current state of this repo.'
    wb = _js_source('workbench.js')
    m = re.search(r"params: \{([^}]*)\}", wb)
    assert m, 'The workbench.js params initial values were not found'
    pairs = dict(re.findall(r"(\w+):\s*('(?:[^']*)'|true|false|[\d.]+)", m.group(1)))
    mono = pairs['allow_mono'] == 'true'
    fe = {
        'weighting': pairs['weighting'].strip("'"),
        'band_mode': 'mono' if mono else 'integrated',   # results.js: band_mode = allow_mono ? 'mono' : 'integrated'
        'allow_mono': mono,
        'mag_system': pairs['mag_system'].strip("'"),
        'mode': pairs['mode'].strip("'"),
        'err_policy': pairs['err_policy'].strip("'"),
        'mask': [],                                       # workbench.js:40 maskRanges: []
        'redshift': None,                                 # results.js: redshift = nOr(...) ⇒ an empty form is null
        'dt_tol_d': None if pairs['dt_tol_d'] == "''" else float(pairs['dt_tol_d']),
        'ebv_override': None if pairs['ebv_override'] == "''" else float(pairs['ebv_override']),
        'diagnostics': {},                                # results.js:56 diagnostics: {}
        'preprocess': {},                                 # results.js:57 preprocess: {}
        'mw_correct': pairs['mw_correct'] == 'true',
    }
    # Server-side defaults golden table (backend/specphot/photometry.py; line numbers per the current state of this repo):
    server = {
        'weighting': 'photon',        # :437 body.get('weighting', 'photon')
        'band_mode': 'integrated',    # :437 body.get('band_mode', 'integrated')
        'allow_mono': False,          # :458 mono is admitted only when allow_mono is explicitly True
        'mag_system': 'AB',           # :438
        'mode': 'auto',               # :438
        'err_policy': 'auto',         # :439
        'mask': [],                   # :461 body.get('mask') or []
        'redshift': None,             # :472 body.get('redshift', None)
        'dt_tol_d': None,             # :474
        'ebv_override': None,         # :471 mwq.get('ebv') is None ⇒ None
        'diagnostics': {},            # :419 diag = diag or {} (always present; an empty object when not enabled)
        'preprocess': {},             # P1b: front-end defaults omit keys ⇒ the server-side identity state (Q-33)
        'mw_correct': True,           # mwq.get('correct', True): a missing key defaults to true (the §5.2.1 canonical default)
    }
    # Key set: the keys sent by the front-end buildPhotometryRequest ⊆ the keys the server reads (missing keys have server-side defaults)
    rs = _js_source('results.js')
    # Display fix (2026-10-02): mono is used only when mono is on and a band without a curve is selected — pure-curve bands stay
    # integrated (CA-04 is flagged only on rows that really take the monochromatic approximation); bands without curves become selectable once mono is on
    assert re.search(r"const useMono = S\.params\.allow_mono === true && anyNoCurve", rs)
    assert re.search(r"band_mode: useMono \? 'mono' : 'integrated'", rs)
    # P1b: preprocess changed from an identity literal to assembling by non-default keys (errcol_choice etc.; omitting keys
    # by default = the server-side identity state); the Q-33 shape and the T-8 defaults semantics unchanged
    # P2c: diagnostics changed from an identity literal to assembling only the ticked items per diagFlags (Q-27 accepts only
    # booleans; all off by default ⇒ empty object, the same shape as the server-side diag = diag or {} default state)
    assert "Object.entries(S.diagFlags" in rs
    assert re.search(r"body\.preprocess = pp;", rs)
    assert re.search(r"if \(S\.params\.errcol_choice\) pp\.errcol_choice", rs)
    assert re.search(r"mask:\s*S\.maskRanges\.map", rs)
    assert re.search(r"redshift:\s*nOr\(S\.metaForm\.z\)", rs)
    assert re.search(r"mw:\s*\{\s*correct:\s*S\.params\.mw_correct === true", rs, re.S)
    src = open(os.path.join(_REPO_ROOT, 'backend', 'specphot', 'photometry.py'),
               encoding='utf-8').read()
    for k in ('bands', 'weighting', 'band_mode', 'allow_mono', 'mag_system', 'mode',
              'err_policy', 'mask', 'mw', 'redshift', 'dt_tol_d', 'diagnostics',
              'preprocess', 'anchor_rows', 'anchor_bands', 'spectrum_id', 'spectrum'):
        assert f"body.get('{k}'" in src, k
    for k, v in server.items():
        assert fe[k] == v, k


# T-10: the ST zeropoint convention (skipped per the explicit §10 original text)

@pytest.mark.skip(reason='T-10 runs only after M-5 (ingesting the Vega reference spectrum): in P1 there is no Vega spectrum in the database and ST requests are already explicitly rejected with E-08/400 (see test_l2_specphot_photometry.test_f48_mag_system_st_rejected and test_l1_specphot_fluxcal.test_f48_st_rejected_in_p1). Only after the Vega spectrum is ingested can this case assert m_ST ≈ 0.03 (tolerance 0.05).')
def test_t10_st_zero_point_with_vega_reference():
    raise AssertionError('Must not run before M-5 is complete (see the skip reason)')


# T-11 (the P1 half of FZ-1) + the echo half of T-36

def test_t11_p1_observatory_frame_invariance_and_frame_echo(client):
    'The S1 of P1 always integrates in the observer frame (the photometry.py Q-12 note): changing z only enters the echo and CA-07, and must not alter any synthetic photometry numbers (the rest-frame shift equivalence of FZ-1 is a P1 leftover; until that leftover is done, "z does not change numbers" is the decidable form for this cycle). At the same time it pins the P1 echo half of T-36: kcorr=\'none\' and flux_transform_applied=\'none\'.'
    _login(client)
    d0 = _post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    dz = _post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom', 'z': 0.5}))
    assert dz['frame']['x'] == pytest.approx(1.5)            # (1+z) echoed value by value
    assert dz['frame']['z_source'] == 'user'
    assert d0['results'] == dz['results']                    # z changes no result values
    assert dz['kcorr'] == 'none' and dz['flux_transform_applied'] == 'none'   # T-36 P1 half
    ca07 = [w for w in dz['warnings'] if w['code'] == 'CA-07'
            and w.get('reason') == 'band_shift_only']
    assert ca07 and '0.5' in ca07[0]['message']
    assert not any(w['code'] == 'CA-07' for w in d0['warnings'])


# T-23: the P1 subset covered by the contract (no out-of-table codes + wire mapping + per-case triggering + English messages)

def _emitted_codes():
    pat = re.compile(r"'((?:E|CA)-\d{2})'")
    out = set()
    root = os.path.join(_REPO_ROOT, 'backend', 'specphot')
    for fn in sorted(os.listdir(root)):
        if fn.endswith('.py'):
            with open(os.path.join(root, fn), encoding='utf-8') as f:
                out |= set(pat.findall(f.read()))
    return out


def test_t23_no_codes_outside_the_closed_universe():
    'The server-side form of the T-23 reverse spot-check: every code emitted by backend/specphot falls within the closed sets of E-01…E-15 in §5.3 and CA-01…CA-49 in §5.4 (no invented codes).'
    emitted = _emitted_codes()
    assert emitted <= (E_UNIVERSE | CA_UNIVERSE), emitted - (E_UNIVERSE | CA_UNIVERSE)


def test_t23_e_wire_mapping_http_and_english_wording(client):
    '§5.3 E-01…E-15 (the ten wire codes already live in P1): the code/HTTP mapping is correct and the message is non-empty English. E-07 is split into 413/400 by reason (body_too_big/too_many_points ⇒ 413).'
    app = client.application
    cases = [
        ('E-01', 'spectrum_not_found', 404, None),
        ('E-02', 'wavelength_not_sorted', 400, None),
        ('E-03', 'not_absolute_flux', 400, 'flux_scale_suspect'),
        ('E-04', 'band_unusable', 400, 'curve_missing'),
        ('E-07', 'input_over_limit', 413, 'body_too_big'),
        ('E-07', 'input_over_limit', 413, 'too_many_points'),
        ('E-07', 'input_over_limit', 400, 'too_many_masks'),
        ('E-08', 'vega_or_st_unavailable', 400, 'st_unavailable'),
        ('E-10', 'anchor_unavailable', 409, None),
        ('E-11', 'compute_timeout', 504, None),
        ('E-13', 'feature_disabled', 501, 'phase_pending'),
        ('E-14', 'bad_request_state', 400, 'bad_enum'),
    ]
    with app.test_request_context():
        for code, wire, http, reason in cases:
            kw = {} if reason is None else {'reason': reason}
            e = SpecLoadError(code, f"The English error message injected by the test ({code})", **kw)
            resp, st = specphot._load_error_response(e)
            d = json.loads(resp.get_data(as_text=True))
            assert st == http and d['code'] == wire, (code, reason)
            assert _has_english(d['error']), code


def test_t23_ca_codes_triggered_with_nonempty_english(client):
    'T-23 P1 per-case triggering: every CA code the P1 implementation can emit is triggered at least once, and message is non-empty English (§5.4). CA-30 goes through the in-database spectrum read side (reader level, no database writes).'
    _login(client)
    seen = {}

    def collect(d):
        for w in list(d.get('warnings', [])):
            seen.setdefault(w['code'], w['message'])
        for r in d.get('results', []):
            for w in r.get('warnings', []):
                seen.setdefault(w['code'], w['message'])

    # 1. Basic anchored (custom curve, 12 points): CA-01/02/06/14/15/21/34
    collect(_post(client, _upload_body(anchor_rows=ANCHOR18)))
    # 2. Completely non-overlapping rows: CA-05 (row_rejected_no_overlap)
    far = {'band': 'test-far-uv', 'lam_aa': [9000.0, 9050.0, 9100.0],
           't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}
    collect(_post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom'},
                                       bands=['test-custom-r', 'test-far-uv'],
                                       custom_curves=[CC, far])))
    # 3. m_syn outside the sane domain: CA-03 (magnitude 1e-20 ⇒ m_syn≈29.6 > C_MAG_SANITY_HI,
    # the mag family is emitted as null). The CA-03 from contradictory calibration dual keys is already triggered at L1
    # (test_t33_uncal_kind_matrix); on the upload path flux_type is always read from the file side,
    # and the HTTP layer cannot produce a contradictory pair (the very discipline of T-54③).
    collect(_post(client, _upload_body(flux=[1e-20] * 12,
                                       meta={'flux_unit': 'erg/s/cm^2/Angstrom'})))
    # 4. The **premise branch** of the monochromatic approximation CA-04: no curve + allow_mono ⇒ band_integrals
    # goes band_mode='mono' (F-16). In the current database state all 29/29 registered bands have curves,
    # and unregistered bands are rejected first by E-04(curve_missing) ⇒ CA-04 is unreachable via the API (a data state,
    # not a code state); here the function-level branch is pinned + the source-level message presence (see the assertion below).
    import numpy as np
    import specphot.response as R
    out = R.band_integrals(np.asarray(LAMS), np.asarray([1e-14] * 12),
                           None, None, weighting='photon', mask_ranges=[],
                           allow_mono=True, mono_lam_ref=4045.0)
    assert out['band_mode'] == 'mono' and out['fnu_cgs'] > 0
    # 5. Read-side discard: CA-10
    flux = list(FLUX)
    flux[3] = None
    collect(_post(client, _upload_body(flux=flux, anchor_rows=ANCHOR18)))
    # 6. z>0.05 without rest-frame correction: CA-07(band_shift_only)
    collect(_post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom',
                                            'z': 0.5})))
    # 7. Missing coordinates while Galactic extinction correction is requested: CA-23(ext_no_coords)
    collect(_post(client, _upload_body(anchor_rows=ANCHOR18, mw={'correct': True})))
    # 8. κ* extrapolation: CA-19 (the anchor band pivot 4060 is inside the anchor color domain, the target band 4045 is outside it)
    collect(_post(client, _upload_body(bands=['test-custom-r', 'test-narrow-r'],
                                       custom_curves=[CC, NL],
                                       anchor_rows=[{'band': 'test-narrow-r', 'mag': 18.0,
                                                     'mag_system': 'AB', 'mag_err': 0.05}])))
    expected = {'CA-01', 'CA-02', 'CA-03', 'CA-05', 'CA-06', 'CA-07',
                'CA-10', 'CA-14', 'CA-15', 'CA-19', 'CA-21', 'CA-23', 'CA-34'}
    missing = expected - set(seen)
    assert not missing, missing
    for c, msg in seen.items():
        assert _has_english(msg), c
    # CA-04: present at source level with a non-empty English message (API-level triggering is limited by the current database state, see above)
    src = open(os.path.join(_REPO_ROOT, 'backend', 'specphot', 'photometry.py'),
               encoding='utf-8').read()
    m_ca04 = re.search(r"'code': 'CA-04', 'message': '([^']+)'", src)
    assert m_ca04 and _has_english(m_ca04.group(1))
    # CA-30: the gext secondary spectrum (the server-side evidence of V-16 / W-22)
    payload = {'meta': {'id': 9, 'transient_id': 'T1', 'wavelength_type': None,
                        'gext_corr': True, 'gext_ebv': '0.0247', 'gext_rv': '3.1',
                        'parent_filename': 'parent.dat'},
               'data': {'O': {'spectra': {'u_wavelengths': 'Angstrom',
                                          'data': [[4000.0, 1e-15]]}}}}
    ls = reader.load_catalog_spectrum(payload)
    ca30 = next(w for w in ls['warnings'] if w['code'] == 'CA-30')
    assert _has_english(ca30['message'])


# T-25: concurrency (the slow side of the gate is E-12; no 500, no deadlock)

def test_t25_gate_held_slow_request_gets_e12(client):
    _login(client)
    assert specphot._compute_gate.acquire(blocking=False)
    try:
        r = client.post('/api/specphot/photometry',
                        json=_upload_body(anchor_rows=ANCHOR18))
        assert r.status_code == 429
        d = _json(r)
        assert d['code'] == 'server_busy' and 'retry_after_s' in d   # E-12: no queueing
    finally:
        specphot._compute_gate.release()


def test_t25_two_concurrent_computes_no_500_no_deadlock(client):
    "S1 × S1 submitted simultaneously: status ∈ {200, 429}, at least one side succeeds, both sides return (a join timeout = the deadlock criterion). Cross-endpoint concurrency with sedfit is host-side behavior; P1 validates it through this module's own gate (a discretionary item of the close-out report)."
    _login(client)
    results = {}

    def worker(i):
        with client.application.test_client() as c:
            with c.session_transaction() as s:
                s['authenticated'] = True
                s['username'] = f'conc-{i}'
                s['role'] = 'user'
            body = _upload_body(flux=[F0 * (1.0 + 1e-7 * i) * m for m in NOISE],
                                anchor_rows=ANCHOR18)
            r = c.post('/api/specphot/photometry', json=body)
            results[i] = r.status_code

    threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads), 'A concurrent request did not return (suspected deadlock)'
    assert set(results.values()) <= {200, 429}, results      # no 500
    assert 200 in results.values(), results


# T-38: IA-8 tier completeness (P1 emittable codes × the front-end groupOf)

def test_t38_frontend_grouping_covers_every_emitted_ca_code():
    "During P1 the front end is the only presentation layer for CA codes (IA-8): every CA code the back-end specphot source can emit must have an explicit tier in results.js's groupOf (CA-07 branches by reason and must also be explicitly present) and must not fall into the 'other' fallback; the tier key set ⊆ the tiers defined by GROUPS."
    rs = _js_source('results.js')
    gmap = dict(re.findall(r"'(CA-\d{2})':\s*'(\w+)'", rs))
    assert set(gmap) <= CA_UNIVERSE
    emitted = {c for c in _emitted_codes() if c.startswith('CA-')}
    ungrouped = {c for c in emitted if c not in gmap and c != 'CA-07'}
    assert not ungrouped, ungrouped
    assert "w.code === 'CA-07'" in rs                        # The reason-branching arm is present
    groups = set(re.findall(r"\['(\w+)',\s*'[^']*',\s*'\w+'\]", rs))
    assert {'input', 'anchor', 'approx', 'cover', 'err', 'readq', 'time',
            'z', 'interp', 'other'} <= groups
    assert set(gmap.values()) <= groups


# T-41 (addendum): the exact byte-gate boundary + the HTTP-layer 413/400 split

def test_t41_byte_gate_exact_boundary():
    'Exactly C_MAX_UPLOAD_BYTES bytes are accepted; 2,000,001 B ⇒ E-07(body_too_big).'
    head = '# wavelength_unit: angstrom\n'
    rows = ''.join(f'{4000 + i * 10} 1e-15\n' for i in range(12))
    pad_len = C_MAX_UPLOAD_BYTES - len(head) - len(rows) - len('# pad: \n')
    assert pad_len > 0
    text = head + rows + '# pad: ' + 'x' * pad_len + '\n'
    assert len(text.encode('utf-8')) == C_MAX_UPLOAD_BYTES
    ls = load_upload_text(text)
    assert ls['read_stats']['n_points'] == 12
    with pytest.raises(SpecLoadError) as ei:
        load_upload_text(text + 'x')                         # 2,000,001 B
    assert ei.value.code == 'E-07' and ei.value.reason == 'body_too_big'


def test_t41_http_413_vs_400_split(client):
    '§5.3 E-07: body_too_big / too_many_points ⇒ 413; a ragged column count ⇒ 400 (the E-14 family upload_unparseable, with first_bad_line attached).'
    _login(client)
    too_many = '# wavelength_unit: angstrom\n' + '\n'.join(
        f'{4000 + i} 1e-15' for i in range(20001))           # <2 MB ⇒ the point-count gate goes first
    r = client.post('/api/specphot/parse', json={'text': too_many})
    d = _json(r)
    assert r.status_code == 413 and d['code'] == 'input_over_limit'
    assert d['reason'] == 'too_many_points'
    ragged = ('# wavelength_unit: angstrom\n' + '4000 1e-15\n' * 5
              + '4050 1e-15 1e-16\n' + '4060 1e-15\n' * 6)
    r2 = client.post('/api/specphot/parse', json={'text': ragged})
    d2 = _json(r2)
    assert r2.status_code == 400 and d2['code'] == 'bad_request_state'
    assert d2['reason'] == 'upload_unparseable'


# T-42 (server-side half): AnchorSet

def test_t42_band_conflict_lists_both_rows(client):
    'F-78①: source table / manually added (here the two manually added entries share the same shape) on the same band ⇒ E-14(reason=band_conflict) listing the two conflicting rows; the server must not pick one for the user. The front-end CA-33 is already covered by the GUI walkthrough.'
    _login(client)
    rows = [{'band': 'test-custom-r', 'mag': 18.0, 'mag_system': 'AB', 'mag_err': 0.05},
            {'band': 'test-custom-r', 'mag': 19.0, 'mag_system': 'AB', 'mag_err': 0.05}]
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=rows))
    d = _json(r)
    assert r.status_code == 400 and d['reason'] == 'band_conflict'
    assert len(d['conflict_rows']) == 2
    assert {row['mag'] for row in d['conflict_rows']} == {18.0, 19.0}


def test_t42_deselected_band_excluded_without_e10(client):
    'F-78②: unticked rows do not enter n_bands_used, stay in the table counting into n_anchor_excluded, and do not trigger E-10 (pairing failure is a different matter).'
    _login(client)
    rows = [{'band': 'test-custom-r', 'mag': 18.0, 'mag_system': 'AB', 'mag_err': 0.05},
            {'band': 'test-custom-b', 'mag': 19.0, 'mag_system': 'AB', 'mag_err': 0.05}]
    d = _post(client, _upload_body(bands=['test-custom-r', 'test-custom-b'],
                                   custom_curves=[CC, CB], anchor_rows=rows,
                                   anchor_bands=['test-custom-r']))
    assert d['mode_effective'] == 'anchored'                 # 200 ⇒ no E-10
    assert d['s_anchor']['n_bands_used'] == 1
    assert d['n_anchor_excluded'] == 1
    used = {r['band']: r['used'] for r in d['anchor_rows']}
    assert used == {'test-custom-r': True, 'test-custom-b': False}


def test_t42_single_checked_band_gives_ca14_not_pairing_failure(client):
    _login(client)
    d = _post(client, _upload_body(bands=['test-custom-r', 'test-custom-b'],
                                   custom_curves=[CC, CB],
                                   anchor_rows=[{'band': 'test-custom-b', 'mag': 18.0,
                                                 'mag_system': 'AB', 'mag_err': 0.05}],
                                   anchor_bands=['test-custom-b']))
    assert d['mode_effective'] == 'anchored'                 # not a pairing failure (E-10)
    assert d['s_anchor']['n_bands_used'] == 1
    assert d['s_anchor']['chi2'] is None                     # F-12: a single band has no consistency check
    assert any(w['code'] == 'CA-14' for w in d['warnings'])


# T-43 (addendum): hash-only rejection + different hashes do not hit each other's cache

def test_t43_hash_without_arrays_explicitly_rejected(client):
    'A-7 "spec_hash is not the identity": computing with only the hash and no array ⇒ always E-01 (404 spectrum_not_found), no 500, no silent numbers (the T-43 original convention).'
    _login(client)
    body = _upload_body()
    body['spectrum'] = {'spec_hash': '0123456789abcdef'}
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 404
    d = _json(r)
    assert d['code'] == 'spectrum_not_found'


def test_t43_distinct_hash_never_cross_hits_cache(client):
    _login(client)
    d1 = _post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    d2 = _post(client, _upload_body(
        flux=[F0 * (m + 0.017) for m in NOISE],
        meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    assert d1['spec_hash'] != d2['spec_hash']
    assert abs(d1['results'][0]['mag'] - d2['results'][0]['mag']) > 1e-3


# T-47: zero residue of uploads (the same snapshot convention as T-24)

def _dsn():
    'The T-24 DSN chain: AJST_TEST_DATABASE_URL → DATABASE_URL → production configuration defaults (the same chain as test_l3_db_invariants; no separate connection string is written).'
    import os as _os
    for var in ('AJST_TEST_DATABASE_URL', 'DATABASE_URL'):
        v = _os.environ.get(var)
        if v:
            return re.sub(r'^postgresql\+\w+://', 'postgresql://', v)
    from config import DB_URL
    return re.sub(r'^postgresql\+\w+://', 'postgresql://', DB_URL)


def _db_snapshot():
    '(snapshot, error). Read-only transaction + statement_timeout; never writes.'
    try:
        import psycopg2
        cn = psycopg2.connect(_dsn(), connect_timeout=5)
    except Exception as e:      # noqa: BLE001 - the out-of-database outcome is handled by the caller per T-24
        return None, f'{type(e).__name__}: {e}'
    try:
        cn.set_session(readonly=True, autocommit=False)
        with cn.cursor() as c:
            c.execute("SET statement_timeout = '10s'")
            out = {}
            for t in ('spectra', 'filters', 'lightcurves'):
                c.execute(f'SELECT COUNT(*), COALESCE(MAX(id)::text, \'\') FROM {t}')
                out[t] = tuple(c.fetchone())
        cn.rollback()           # Read-only transaction; the rollback only releases
        return out, None
    finally:
        cn.close()


def _fs_snapshot(root):
    'File count + per-file mtime_ns (the __pycache__ bytecode cache is not part of the data domain and is excluded).'
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            snap[os.path.relpath(p, root)] = os.stat(p).st_mtime_ns
    return snap


def test_t47_upload_leaves_zero_residue(client):
    'RO-5 / ST-12: after one pass each of API-7 parsing + API-2 computation, the file counts and per-file mtimes of catadata/ and backend/, and the row counts and max(id) of the three DB tables, are unchanged item by item; the in-process result cache holds no spectrum arrays (ST-3 caches only results). If the DB cannot be reached ⇒ judged incomplete per the T-24 explicit text (not skipped).'
    _login(client)
    cat = os.path.join(_REPO_ROOT, 'catadata')
    bak = os.path.join(_REPO_ROOT, 'backend')
    fs0 = (_fs_snapshot(cat), _fs_snapshot(bak))
    db0, err0 = _db_snapshot()
    if db0 is None:
        pytest.fail(f"T-47: database unreachable ({err0}) ⇒ db_snapshot_status=\"absent\"; this item is treated as incomplete and must not be claimed green (the T-24 explicit text)")
    # One pass: API-7 parsing + API-2 computation (the upload path)
    r = client.post('/api/specphot/parse', json={'text': _up_text()})
    assert r.status_code == 200
    d = _post(client, _upload_body(anchor_rows=ANCHOR18))
    assert d['spectrum_source'] == 'upload'
    # Snapshot compared item by item
    fs1 = (_fs_snapshot(cat), _fs_snapshot(bak))
    db1, err1 = _db_snapshot()
    assert db1 is not None, err1
    assert fs1 == fs0, 'The file set or mtimes of catadata/ or backend/ changed'
    assert db1 == db0, 'DB row counts or max(id) changed'
    # Neither the response nor the result cache carries spectrum arrays (ST-3/ST-12: arrays are held only within the request cycle)
    assert 'lam_aa' not in d and 'flux' not in d
    forbidden = {'lam_aa', 'flux', 'flux_err', 'flux_flambda_cgs'}

    def _scan(o):
        if isinstance(o, dict):
            hit = set(o) & forbidden
            assert not hit, f"The result cache contains the spectrum-array key {hit}"
            for v in o.values():
                _scan(v)
        elif isinstance(o, list):
            for v in o:
                _scan(v)

    with specphot._cache_lock:
        cached = list(specphot._result_cache.values())
    for body in cached:
        _scan(body)
    h = _json(client.get('/api/specphot/health'))
    assert h['cache']['entries'] == len(specphot._result_cache)


# T-48: the general rule of the diagnostics switches (U-44)

def test_t48_all_off_is_byte_identical_to_baseline(client):
    'The response with all six off (diagnostics={} and all six keys false) is byte-identical to the baseline response "as if these six were never implemented". diagnostics{} is always present (an empty object when not enabled); to rule out result-cache short-circuiting, the cache is cleared before each request and each is recomputed independently before comparison.'
    _login(client)
    body = _upload_body(anchor_rows=ANCHOR18)
    _clear_result_cache()
    base = client.post('/api/specphot/photometry', json=body)
    assert base.status_code == 200
    assert _json(base)['diagnostics'] == {}
    _clear_result_cache()
    off_empty = client.post('/api/specphot/photometry',
                            json=dict(body, diagnostics={}))
    _clear_result_cache()
    off_false = client.post('/api/specphot/photometry',
                            json=dict(body, diagnostics={k: False for k in DIAG_SIX}))
    assert off_empty.status_code == off_false.status_code == 200
    assert off_empty.get_data(as_text=True) == base.get_data(as_text=True)
    assert off_false.get_data(as_text=True) == base.get_data(as_text=True)


def test_t48_each_switch_on_phase_gates(client):
    "From P2c the first three keys (F-82/F-83/F-84) are unlocked and go through the real implementation (200, diagnostics emitting the corresponding subkeys; see T-49/T-50 in test_l2_specphot_diagnostics_p2c.py for details). The P3c settled state of the last three keys: z_from_lines/frame_probe go through the real implementation but behind the M-6 gate (200 + a null gate block, keys always present, F-94③; the two states and values are in test_l2_specphot_p3bc.py); the consumer of sky_subtract is U-31 in S3 step 1 (F-86) ⇒ this path is 501 phase='P3c' (points the way, does not pass off)."
    _login(client)
    for k in DIAG_SIX:
        r = client.post('/api/specphot/photometry',
                        json=dict(_upload_body(anchor_rows=ANCHOR18),
                                  diagnostics={k: True}))
        d = _json(r)
        if k in ('beta_matrix', 'resp_perturb', 'anchor_reinsert'):
            assert r.status_code == 200, k
            assert d['diagnostics'].get(k) is not None, k
        elif k == 'sky_subtract':
            assert r.status_code == 501, k
            assert d['code'] == 'feature_disabled' and d.get('phase') == 'P3c', k
        else:
            assert r.status_code == 200, k
            blk = d['diagnostics'].get(k)
            assert blk is not None and blk['verdict'] if k == 'z_from_lines' \
                else blk is not None and blk['frame_suggestion'] == 'inconclusive', k


# T-61 / T-62: estimator-layer criteria for the proxy de-biasing (F-97①) and the dual-j cross-check (F-97⑤)
# Convention note (a discretionary item of the P1 close-out report): the "pipeline-level de-biasing" of F-97① (σ̂/k_proxy taking effect before entering F-55
# propagation) and the response-layer dual-j echo keys (both σ_px with the chosen one echoed) are, in the current implementation,
# refined along with the preprocessing slices (stated explicitly in the errors.rho_lag1 docstring); this test group pins **the estimator itself
# and the literature anchors** — when pipeline de-biasing lands, both sets of criteria must keep holding at the same time.

def _k_proxy(rho, j):
    'F-97①: k_proxy(ρ,j) = sqrt((6 − 8ρ^j + 2ρ^{2j})/6) (the formula from the specification original text).'
    return math.sqrt((6.0 - 8.0 * rho ** j + 2.0 * rho ** (2 * j)) / 6.0)


def _ar1(rho, n, seed=ERR_SEED):
    rng = np.random.default_rng(seed)
    eps = rng.normal(0.0, 1.0, n)
    return lfilter([math.sqrt(1.0 - rho * rho)], [1.0, -rho], eps)


@pytest.mark.parametrize('rho,j', [(0.2, 1), (0.2, 2), (0.2, 3),
                                   (0.5, 1), (0.5, 2), (0.5, 3),
                                   (0.9, 1), (0.9, 2), (0.9, 3)])
def test_t61_second_diff_estimator_matches_k_proxy(rho, j):
    'T-61: on a synthetic AR(1) series (σ_true known), σ̂/σ_true agrees with k_proxy(ρ,j) to 1%; after de-biasing (σ̂/k_proxy), σ_true is recovered to within 1%.'
    sigma_true = 1.3
    series = _ar1(rho, 400_003) * sigma_true
    est = ER.sigma_second_diff(series, j=j)
    assert est is not None
    assert est / sigma_true == pytest.approx(_k_proxy(rho, j), rel=0.01)
    assert est / _k_proxy(rho, j) == pytest.approx(sigma_true, rel=0.01)   # Recovery after de-biasing


def test_t61_k_proxy_literature_anchors():
    'The three numeric anchors pinned by F-97① (4 decimal places).'
    assert abs(_k_proxy(0.5, 1) - 0.6455) < 1e-4
    assert abs(_k_proxy(0.5, 2) - 0.8292) < 1e-4
    assert abs(_k_proxy(0.9, 1) - 0.2646) < 1e-4


def test_t62_white_noise_dual_j_indistinguishable():
    'The white-noise half of T-62 (paired with T-34): under true white noise the j=1 and j=C_SIGMA_STRIDE estimates are indistinguishable (<3%), and either one recovers σ.'
    rng = np.random.default_rng(ERR_SEED)
    series = rng.normal(0.0, 1.3, 400_003)
    j1 = ER.sigma_second_diff(series, j=1)
    j2 = ER.sigma_second_diff(series, j=C_SIGMA_STRIDE)
    assert abs(j1 - j2) < 0.03 * max(j1, j2)
    assert abs(j1 - 1.3) < 0.01 * 1.3


def test_t62_correlated_stride_estimate_systematically_larger():
    'The correlated half of T-62: when |ρ|>C_RHO_MIN the larger-stride estimate is systematically larger (estimator-layer evidence for the take-the-larger semantics of the implementation); the ratio ≈ k_proxy(ρ,2)/k_proxy(ρ,1).'
    series = _ar1(0.5, 400_003)
    j1 = ER.sigma_second_diff(series, j=1)
    j2 = ER.sigma_second_diff(series, j=C_SIGMA_STRIDE)
    assert j2 > j1
    assert j2 / j1 == pytest.approx(_k_proxy(0.5, 2) / _k_proxy(0.5, 1), rel=0.03)


# The pipeline-level criteria of F-97①⑤ (response layer; the estimator-layer criteria are in the two cases above)

def _body_n(n, series):
    # flux_unit declared on an absolute scale ⇒ the F-14 dual gate judges direct (otherwise auto with no anchor falls to model ⇒ 501)
    body = _upload_body(flux=[F0 * (5.0 + s) for s in series],
                        meta={'flux_unit': 'erg/s/cm^2/Angstrom'})
    body['spectrum']['lam_aa'] = [4000.0 + 5.0 * i for i in range(n)]
    return body


def test_f97_pipeline_correlated_debias_dual_j_echo_and_ca06(client):
    'F-97①⑤ pipeline level (API-2 response layer): correlated uploads with |ρ̂|>C_RHO_MIN — ① σ̂ is first de-biased by k_proxy(ρ̂, j_used) before entering F-55 propagation (after de-biasing both j recover σ_true); ⑤ the top level echoes sigma_px_j1/sigma_px_j2/sigma_stride_used, and CA-06 presents the two values and the one taken.'
    _login(client)
    n = 120
    d = _post(client, _body_n(n, _ar1(0.5, n, seed=ERR_SEED)))
    assert d['spectrum_source'] == 'upload'
    rho = d['results'][0]['rho_lag1']
    assert rho is not None and abs(rho) > 0.2            # Correlated branch (AR(1) ρ=0.5)
    assert d['sigma_stride_used'] == 2                   # T-62: correlated ⇒ the larger one taken = stride
    j1, j2 = d['sigma_px_j1'], d['sigma_px_j2']
    assert j1 is not None and j2 is not None
    assert j1 == pytest.approx(F0, rel=0.05)             # σ_true=F0 recovered after de-biasing
    assert j2 == pytest.approx(F0, rel=0.05)
    # The echoed values are de-biased: after restoring the original estimates the stride branch is still systematically larger (the pipeline-side evidence of T-62)
    assert j2 * _k_proxy(rho, 2) > j1 * _k_proxy(rho, 1)
    w = next(w for w in d['results'][0]['warnings'] if w['code'] == 'CA-06')
    assert 'j=1:' in w['message'] and 'j=2:' in w['message'] and 'taking j=2' in w['message']


def test_f97_pipeline_white_noise_j1_exemption(client):
    'The T-62 white-noise exemption branch (|ρ̂|≤C_RHO_MIN ⇒ j=1 allowed): stride_used=1, the dual-j echo is present and consistent for the same spectrum. Precision recovery (<1%) is a 400k-point estimator-layer criterion (the two cases above, T-34/T-62); the sampling scatter of the median estimator at n=120 is ~15%, so this case judges only the mechanism and the order of magnitude.'
    _login(client)
    rng = np.random.default_rng(ERR_SEED + 1)
    n = 120
    d = _post(client, _body_n(n, rng.normal(0.0, 1.0, n)))
    rho = d['results'][0]['rho_lag1']
    assert rho is not None and abs(rho) <= 0.2
    assert d['sigma_stride_used'] == 1
    j1, j2 = d['sigma_px_j1'], d['sigma_px_j2']
    assert j1 is not None and j2 is not None
    assert abs(j1 - j2) < 0.10 * max(j1, j2)     # Dual j for the same spectrum (after de-biasing) agree
    assert j1 == pytest.approx(F0, rel=0.25)


# T-63 / T-64 (P1 structure scan): the S1 side of the F-94 full-coverage contract

def test_t63_err_source_scope_word_list_and_pairing(client):
    'F-94①② (mechanical scan of the S1 result rows): err_source{} values ⊆ the vocabulary; err_scope{} values ⊆ {stat, stat+cal}; every err_source/err_scope key has a same-named quantity-value key present (error-only columns are forbidden); error keys on non-pairing-exempt channels must have non-null values in this response.'
    _login(client)
    d = _post(client, _upload_body(anchor_rows=ANCHOR18))
    assert d['results']
    for row in d['results']:
        es, sc = row['err_source'], row['err_scope']
        assert set(es) == set(sc)                            # The two mappings share the same key set
        for k, v in es.items():
            assert v in (ERR_SOURCE_WORDS | {'count', 'metadata', 'none'}), (k, v)
            assert k in row, f"The error key {k} has no paired quantity-value key"
            if v in ERR_SOURCE_WORDS:
                assert row[k] is not None, (k, v)            # ② the value-domain keys must not be absent
        for k, v in sc.items():
            assert v in ('stat', 'stat+cal'), (k, v)
        # Bookkeeping keys must not pass off as quantity-value channels
        for book in ('sigma_method', 'weighting', 'band_mode', 'mag_system'):
            assert book not in es


def test_t64_none_is_never_impersonated(client):
    "F-94③ / TXT-23: err_source[k]='none' ⇒ k_err is JSON null (not 0, an empty string, or NaN) and a written-reason warning is present in the same place."
    _login(client)
    d = _post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    assert d['mode_effective'] == 'direct'
    row = d['results'][0]
    assert row['err_source']['mag_err_cal'] == 'none'
    assert row['mag_err_cal'] is None                        # not 0 / '' / NaN
    assert any('written reason' in w.get('message', '') for w in row['warnings'])
    # NaN passing off is impossible already at the JSON serialization layer: the response parses unambiguously as json and the key is null
    raw = json.loads(json.dumps(row, allow_nan=False))
    assert raw['mag_err_cal'] is None


# Close-out self-check: the specphot module itself produces no write path against host data

def test_p1_specphot_source_has_no_write_calls():
    'Code-level sentinel: the backend/specphot source must contain no write call sites such as commit/INSERT/UPDATE/DELETE/ session.add (the static half of RO-1…RO-5; the dynamic half is carried by the T-47 snapshot).'
    pat = re.compile(r"\.(commit|rollback|add|merge|delete)\(|"
                     r"INSERT INTO|UPDATE\s+\w+\s+SET|DELETE FROM")
    root = os.path.join(_REPO_ROOT, 'backend', 'specphot')
    for fn in sorted(os.listdir(root)):
        if not fn.endswith('.py'):
            continue
        with open(os.path.join(root, fn), encoding='utf-8') as f:
            hits = [ln for ln, line in enumerate(f.read().splitlines(), 1)
                    if pat.search(line)]
        assert not hits, (fn, hits)
