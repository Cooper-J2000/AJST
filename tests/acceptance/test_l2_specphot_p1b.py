"L2: specphot's **P1b closing acceptance** (02b §3.14 / §9's P1b row: preprocessing and robustness · the two read-side slices). Coverage (T-75/T-78/T-79' P1b-measurable halves + Q-33/W-36/W-37' server halves): T-75① is carried by test_l1_specphot_p1b_baseline.py (the golden byte-for-byte, with the comparison domain per F-113③ + the mask/outlier new-behavior-family discretion); not repeated here. T-75②: preprocess_hash is recomputable: the same encoding rules computed twice independently give the same string, non-empty, unchanged across requests in the identity state; preprocess.identity=true. T-75③: the cache key's dual hash (F-107③/ST-3): the key sequence contains mask_hash and preprocess_hash; the same spectrum differing only by factor ⇒ different keys for sure; smooth_px in no hash key set. T-78: errcol_verdict's six-value closed set with a unique verdict order, stopping on first hit (five injections each landing in place, with constant and flat_relative never crossing); has_err and the verdict echo independently; non-ok ⇒ the either/or of fallback/keep (CA-47①②), with errcol_accepted echoed faithfully. T-79① the static scan (AST): no least_squares call in all of backend/specphot's source carries loss=/f_scale (F-111①); ③ outlier candidates only echo n_outlier_flagged, with n_masked_pixels and mask_hash unchanged before U-52's confirmation. Q-33: preprocess{}'s form validation (the factor closed set/ranges/smooth/errcol_choice); factor>1 and smooth ⇒ E-13(501 phase='P2'). W-36: U-13's box selection and U-50's hand entry over the same segment ⇒ n_masked_pixels does not double after the boolean union; the automatic tables (F-72①②) are removed by default and merged into the mask and mask_hash. Discipline: read-only end to end; no randomized criteria among the seeds (the corpus all explicitly constructed); uploads never written to disk."
import ast
import json
import math
import os
import re

import pytest

from app import create_app
import specphot
from specphot import preprocess as pre
from specphot.constants import C_ERRCOL_REL_SPREAD_TOL, C_MASK_ABS_TABLE
from specphot.reader import SpecLoadError

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ERRCOL_VERDICTS = ('ok', 'all_zero', 'constant', 'nonfinite', 'negative',
                   'flat_relative')

# Corpus (40 points ≥ 30: the relative-scatter step is in its decidable domain; λ avoids all mask-table coverage regions)
LAMS = [4000.0 + 2.5 * i for i in range(40)]
F0 = 1e-14
CC = {'band': 'p1b-r', 'lam_aa': [3990.0, 4050.0, 4110.0],
      't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'}
ANCHOR = [{'band': 'p1b-r', 'mag': 18.0, 'mag_system': 'AB', 'mag_err': 0.05}]


def _flux40():
    return [F0 * (1.0 + 0.3 * math.sin(i * 1.7)) for i in range(40)]      # Non-flat spectrum


def _body(flux=None, flux_err=None, **over):
    body = {'spectrum': {'lam_aa': list(LAMS), 'flux': list(flux or _flux40()),
                         'flux_err': flux_err, 'meta': {}},
            'bands': ['p1b-r'], 'custom_curves': [dict(CC)],
            'weighting': 'photon', 'anchor_rows': [dict(ANCHOR[0])]}
    body.update(over)
    return body


def _body_lam(lams, flux=None, flux_err=None, curve=None, **over):
    'Equal-length axis-swap corpus: flux/flux_err are trimmed to lams, with the passband given accordingly (avoiding E-04).'
    n = len(lams)
    body = _body(flux=(flux or _flux40())[:n], flux_err=flux_err, **over)
    body['spectrum']['lam_aa'] = list(lams)
    if curve is not None:
        body['custom_curves'] = [dict(curve)]
    return body


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture(scope='module', autouse=True)
def _login(client):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'p1b-tester'
        s['role'] = 'user'


def _json(resp):
    return json.loads(resp.get_data(as_text=True))


def _post(client, body):
    return _json(client.post('/api/specphot/photometry', json=body))


# T-75②: preprocess_hash is recomputable + the identity state does not vary with the request

def _f80(v):
    'An **independent** test implementation of F-80①–④ (same rules as preprocess.f80_val, different implementation).'
    if v is None:
        return 'null'
    if v is True:
        return 'true'
    if v is False:
        return 'false'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return '"NaN"'
        if math.isinf(v):
            return '"Infinity"' if v > 0 else '"-Infinity"'
        return repr(float('%.12g' % v))
    if isinstance(v, str):
        return '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return '[' + ','.join(_f80(x) for x in v) + ']'


def test_t75_2_preprocess_hash_recomputable_identity_true(client):
    from specphot import SPEC_PHOT_VERSION
    d = _post(client, _body())
    pp = d['preprocess']
    assert pp['identity'] is True and pp['errcol_verdict'] == 'ok' \
        and pp['errcol_accepted'] is False
    # Independent recomputation: the key order = {factor, mask_hash, errcol_verdict, errcol_accepted,
    # spec_hash, the version stamp} (the §4.2 preprocess{} row = the sole carrier)
    seq = '[' + ','.join(_f80(x) for x in
                         [1, d['mask_hash'], 'ok', False, d['spec_hash'],
                          SPEC_PHOT_VERSION]) + ']'
    import hashlib
    h = hashlib.sha256(seq.encode('utf-8')).hexdigest()[:12]
    assert pp['preprocess_hash'] == h and h
    # The identity state does not vary with the request: the same spectrum with a different passband (different ckey, independent recomputation) ⇒ the same string
    cc2 = dict(CC, band='p1b-b', lam_aa=[4000.0, 4060.0, 4120.0])
    d2 = _post(client, _body(bands=['p1b-b'], custom_curves=[cc2],
                             anchor_rows=[{'band': 'p1b-b', 'mag': 18.0,
                                           'mag_system': 'AB', 'mag_err': 0.05}]))
    assert d2['preprocess']['preprocess_hash'] == h


def test_t75_3_cache_key_contains_both_hashes(client):
    'Cache-key dual hashes (F-107③): the key sequence contains the two items mask_h and pp_h (source level); two preprocess_hashes differing only in factor must differ (⇒ the cache keys must differ), and smooth_px does not enter the preprocess_hash key set (F-109⑤; its literal is not in the preprocess_hash input sequence).'
    src = open(os.path.join(_REPO_ROOT, 'backend', 'specphot', 'photometry.py'),
               encoding='utf-8').read()
    assert re.search(r'mask_h,\s*pp_h,', src), 'The ST-3 cache key is missing the dual-hash items'
    # smooth_px does not enter the preprocess_hash key set (F-109⑤): judged on the AST fragment of that function
    pp_src = open(os.path.join(_REPO_ROOT, 'backend', 'specphot', 'preprocess.py'),
                  encoding='utf-8').read()
    tree = ast.parse(pp_src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
              and n.name == 'preprocess_hash')
    ret = next(n for n in ast.walk(fn) if isinstance(n, ast.Return))
    assert 'smooth' not in ast.unparse(ret.value), \
        'smooth_px must not enter preprocess_hash'
    # Structural level: differing only in factor ⇒ the two strings must differ (two such requests for the same spectrum must not hit the same cache entry)
    mask_h, sh = 'abcdef123456', '0123456789abcdef'
    assert pre.preprocess_hash(mask_h, 1, 'ok', False, sh) \
        != pre.preprocess_hash(mask_h, 2, 'ok', False, sh)
    # mask_hash changes ⇒ preprocess_hash changes with it (the union of the four kinds is its input)
    assert pre.preprocess_hash('a' * 12, 1, 'ok', False, sh) \
        != pre.preprocess_hash('b' * 12, 1, 'ok', False, sh)


# T-78: the six-value closed set of error-column degeneracy, the verdict order, and the either-or confirmation

def test_t78_1_verdict_closed_set_six_values():
    assert pre.ERRCOL_VERDICTS == ERRCOL_VERDICTS
    assert len(ERRCOL_VERDICTS) == 6
    assert pre.ERRCOL_CHOICES == ('auto', 'proxy', 'as_provided')


def test_t78_2_all_zero_column_verdict_and_has_err_independent(client):
    "All three columns present but all 0 ⇒ has_err=true and verdict='all_zero' (step 3 hits first; 0/0 is never evaluated and must not be constant); the two keys are echoed together without displacing each other (T-78③)."
    d = _post(client, _body(flux_err=[0.0] * 40))
    assert d['read_stats']['has_err'] is True
    assert d['preprocess']['errcol_verdict'] == 'all_zero'
    assert d['preprocess']['errcol_accepted'] is False
    # Not ok ⇒ fall back to the F-54 proxy (F-110②) + CA-47②; sigma_method returns to the V-8 vocabulary
    assert d['results'][0]['sigma_method'] in ('second_diff', 'mad_window', 'mixed')
    ca47 = [w for w in d['warnings'] if w['code'] == 'CA-47']
    assert ca47 and '2' in ca47[0].get('reason', '') and 'all_zero' in ca47[0]['message']


def test_t78_2_negative_first_even_with_half_nonfinite(client):
    'Half non-finite and containing one negative value ⇒ negative (step 1 hits first; it does not fall to nonfinite).'
    ferr = [None] * 20 + [-1e-15] + [1e-15] * 19
    d = _post(client, _body(flux_err=ferr))
    assert d['preprocess']['errcol_verdict'] == 'negative'


def test_t78_2_nonfinite_over_half(client):
    ferr = [None] * 30 + [1e-15] * 10
    d = _post(client, _body(flux_err=ferr))
    assert d['preprocess']['errcol_verdict'] == 'nonfinite'


def test_t78_2_constant_column(client):
    'σ ≡ c (c>0) ⇒ constant; outside verdict=ok, both the insist and fall-back branches are reachable.'
    d = _post(client, _body(flux_err=[1e-15] * 40))
    assert d['preprocess']['errcol_verdict'] == 'constant'
    assert d['results'][0]['sigma_method'] in ('second_diff', 'mad_window')
    # User insists (as_provided) ⇒ sigma_method='spec_err' + CA-47① persistent +
    # errcol_accepted=true（F-110③）
    d2 = _post(client, _body(flux_err=[1e-15] * 40,
                             preprocess={'errcol_choice': 'as_provided'}))
    assert d2['preprocess']['errcol_verdict'] == 'constant'
    assert d2['preprocess']['errcol_accepted'] is True
    assert d2['results'][0]['sigma_method'] == 'spec_err'
    ca47 = [w for w in d2['warnings'] if w['code'] == 'CA-47']
    assert ca47 and '1' in ca47[0].get('reason', '')
    assert d2['results'][0]['err_source']['mag_err_stat'] == 'closed_form'


def test_t78_2_flat_relative_column(client):
    "σ = 0.05·|F| (F smoothed) ⇒ flat_relative (step 4 does not hit: σ itself has large scatter; step 5's relative scatter of r < the tolerance)."
    flux = [F0 * (1.0 + 0.01 * i) for i in range(40)]
    ferr = [0.05 * f for f in flux]
    d = _post(client, _body(flux=flux, flux_err=ferr))
    assert d['preprocess']['errcol_verdict'] == 'flat_relative'


def test_t78_2_flat_flux_constant_sigma_is_constant_not_flat_relative(client):
    'F flat and σ ≡ c ⇒ constant (fixed order, conservative; not confused with flat_relative).'
    flux = [F0] * 40
    d = _post(client, _body(flux=flux, flux_err=[1e-15] * 40))
    assert d['preprocess']['errcol_verdict'] == 'constant'


def test_t78_2_ok_column_varied(client):
    'A normally discrete error column ⇒ ok; each injection echoes exactly one verdict value (a single-valued enum key).'
    ferr = [1e-15 * (1.0 + 0.7 * math.sin(i * 2.3)) for i in range(40)]
    d = _post(client, _body(flux_err=ferr))
    assert d['preprocess']['errcol_verdict'] == 'ok'
    assert d['preprocess']['errcol_accepted'] is False
    # The value set is exactly the closed set: the enum keys in the response are single-valued strings
    assert d['preprocess']['errcol_verdict'] in ERRCOL_VERDICTS


def test_t78_2_n_err_below_30_ok_still_needs_ca21(client):
    'n_err<30: the relative-scatter step is skipped and the final ok also carries CA-21 (the point-count general rule, F-110①).'
    lams = [4000.0 + 10.0 * i for i in range(12)]
    ferr = [1e-15 * (1.0 + 0.5 * math.sin(i * 2.1)) for i in range(12)]
    d = _post(client, _body_lam(lams, flux_err=ferr))
    assert d['preprocess']['errcol_verdict'] == 'ok'
    ca21 = [w for w in d['warnings'] if w['code'] == 'CA-21']
    assert any('error column' in w['message'] and '< 30' in w['message'] for w in ca21)


def test_t78_2_judgment_order_all_zero_before_constant(client):
    'The verdict order itself is testable (direct injection at function level): an all-0 column hits at step 3; the tolerances take the same values as the constants table.'
    import numpy as np
    flux = [1e-14] * 40
    out = pre.errcol_verdict(flux, [0.0] * 40)
    assert out['verdict'] == 'all_zero'
    out = pre.errcol_verdict(flux, [1e-15] * 40)
    assert out['verdict'] == 'constant'
    # Half NaN + negative values (constructed and injected directly, not going through the read-side V-9 σ>0 gate)
    out = pre.errcol_verdict(flux, [None] * 20 + [-1e-15] + [1e-15] * 19)
    assert out['verdict'] == 'negative'
    # median(|F|) = 0 (half the fluxes zero) ⇒ step 5 does not hit and it lands directly on ok (must not be falsely judged degenerate;
    # the σ scatter keeps step 4 from hitting too)
    flux_half0 = [0.0] * 20 + [1e-14 * (1.0 + 0.01 * i) for i in range(20)]
    ferr_var = [1e-15 * (1.0 + 0.5 * math.sin(i * 1.3)) for i in range(40)]
    out = pre.errcol_verdict(flux_half0, ferr_var)
    assert out['verdict'] == 'ok'
    # No column ⇒ ok (F-110⑤: the proxy is the default path to begin with)
    assert pre.errcol_verdict(flux, None) == {'verdict': 'ok', 'n_err': 0,
                                              'ca21': False}
    assert C_ERRCOL_REL_SPREAD_TOL == 1e-3


def test_t78_3_as_provided_rejected_when_verdict_ok(client):
    'Q-33: as_provided is allowed only when the verdict is not ok; when verdict=ok ⇒ E-14.'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'errcol_choice': 'as_provided'}))
    assert r.status_code == 400 and _json(r)['reason'] == 'errcol_choice'


def test_t78_3_errcol_choice_closed_set(client):
    for bad in ('keep_column', 'force_proxy', 'yes'):
        r = client.post('/api/specphot/photometry',
                        json=_body(preprocess={'errcol_choice': bad}))
        assert r.status_code == 400 and _json(r)['reason'] == 'bad_enum', bad


# Q-33: preprocess{} shape validation + the phase gate

def test_q33_factor_closed_set_then_phase_gate(client):
    'From P2 slice 2c the coaddition arithmetic lands (F-108): factor=2 is admitted (the original E-13 phase gate removed); 5 outside the closed set is still E-14 rebin_factor. The numeric correctness of factor>1 is carried by test_l1_specphot_preprocess_p2.py / test_l2_specphot_p2c.py.'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'factor': 5}))
    assert r.status_code == 400 and _json(r)['reason'] == 'rebin_factor'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'factor': 2}))
    assert r.status_code == 200, _json(r)
    d = _json(r)
    assert d['preprocess']['factor'] == 2
    assert d['preprocess']['n_rebinned_pixels'] == 20      # ⌊40/2⌋
    assert d['preprocess']['identity'] is False


def test_q33_ranges_shape_and_limit(client):
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'ranges': [[4100.0, 4000.0]]}))
    assert r.status_code == 400 and _json(r)['reason'] == 'preprocess_range'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'ranges': [['a', 'b']]}))
    assert r.status_code == 400 and _json(r)['reason'] == 'preprocess_range'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'ranges': [[4000.0, 4001.0]] * 33}))
    assert r.status_code in (400, 413) and _json(r)['reason'] == 'too_many_masks'


def test_q33_smooth_shape_and_phase_gate(client):
    'From P2 slice 2c smoothing is admitted (F-109): out-of-range 8 is still E-14; the boolean true is not in the Q-33 closed set {false} ∪ [1, 7] ⇒ E-14 (the original E-13 phase gate removed; the on value only gets shape validation, is not consumed by the server, and the response is byte-identical).'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'smooth': 8}))
    assert r.status_code == 400 and _json(r)['reason'] == 'bad_enum'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'smooth': True}))
    assert r.status_code == 400 and _json(r)['reason'] == 'bad_enum'
    r = client.post('/api/specphot/photometry',
                    json=_body(preprocess={'smooth': 3}))
    assert r.status_code == 200, _json(r)
    d = _json(r)
    assert d['preprocess']['smooth_px'] == 0          # Not consumed by the server (implementation registration)
    assert d['preprocess']['identity'] is True        # Smoothing changes no values (F-109⑤)


# W-36: mask merging (U-13/U-50 the same array, automatic-table default removal)

def test_w36_user_mask_counts_pixels_once(client):
    'A segment entered by hand in U-50 (preprocess.ranges) and box-selected in U-13 (body.mask) ⇒ after the boolean union n_masked_pixels does not double (F-107①③).'
    seg = [4040.0, 4050.0]                       # λ step 2.5 ⇒ i=16..20, exactly 5 pixels
    d1 = _post(client, _body(mask=[seg]))
    d2 = _post(client, _body(mask=[seg], preprocess={'ranges': [seg]}))
    assert d1['preprocess']['n_masked_pixels'] == 5
    assert d2['preprocess']['n_masked_pixels'] == 5       # not doubled
    assert d1['mask_hash'] == d2['mask_hash']


def test_w36_auto_tables_enter_mask_and_hash(client):
    'F-72①②/ F-107①: automatic-table coverage regions are removed by default and merged into the mask (with no user action ⇒ the user segments are empty while mask_ranges contains the table segments; mask_hash and preprocess_hash change accordingly).'
    clean = _post(client, _body())
    lams = [6800.0 + 2.5 * i for i in range(40)]          # Hitting the O₂ B band 6867–6884
    curve = {'band': 'p1b-r', 'lam_aa': [6790.0, 6840.0, 6900.0],
             't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'}
    d = _post(client, _body_lam(lams, curve=curve))
    pp = d['preprocess']
    assert [6867.0, 6884.0] in pp['mask_ranges']
    n_abs = sum(1 for x in lams if 6867.0 <= x <= 6884.0)
    assert pp['n_masked_pixels'] == n_abs
    assert pp['mask_ranges'] != [] and pp['n_masked_pixels'] > 0
    assert pp['mask_hash'] != clean['preprocess']['mask_hash']
    assert pp['preprocess_hash'] != clean['preprocess']['preprocess_hash']
    assert [6867.0, 6884.0] in [s[:2] for s in C_MASK_ABS_TABLE]


def test_w36_user_mask_changes_hash_and_band_counts(client):
    'User mask ⇒ mask_hash/preprocess_hash change and the row-level n_masked_pixels is echoed truthfully (F-107④: a third party can rebuild the pixel set that entered the integration from the export header).'
    d = _post(client, _body(mask=[[4040.0, 4050.0]]))
    pp = d['preprocess']
    assert pp['n_masked_pixels'] == 5
    assert d['results'][0]['n_masked_pixels'] == 5
    assert pp['mask_ranges'] == [[4040.0, 4050.0]]
    assert pp['identity'] is False


# T-79①③: the robust-loss disabled scan + outliers only flagged

def test_t79_1_static_scan_no_loss_or_f_scale():
    'All backend/specphot source: least_squares calls carry no loss=/f_scale keywords (AST criterion, F-111①; the only legal form = the F-91① allowlist keywords).'
    root = os.path.join(_REPO_ROOT, 'backend', 'specphot')
    hits = []
    for fn in sorted(os.listdir(root)):
        if not fn.endswith('.py'):
            continue
        with open(os.path.join(root, fn), encoding='utf-8') as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fname = node.func
            name = fname.attr if isinstance(fname, ast.Attribute) else \
                (fname.id if isinstance(fname, ast.Name) else '')
            if name != 'least_squares':
                continue
            for kw in node.keywords:
                if kw.arg in ('loss', 'f_scale'):
                    hits.append((fn, kw.arg))
    assert not hits, hits


def test_t79_3_outliers_flagged_not_removed(client):
    'A +100σ spike (400 points, fraction < C_CLIP_MAX_FRAC) ⇒ n_outlier_flagged ≥ 1, but n_masked_pixels=0, the user segments are empty, and the mask is not changed automatically (T-79③); the candidate segments are echoed with CA-10/outlier_flagged (F-111② "placed in the warning area", the carrier of U-52).'
    n = 400
    lams = [4000.0 + 2.5 * i for i in range(n)]
    flux = [F0 * (1.0 + 0.3 * math.sin(i * 0.17)) for i in range(n)]
    flux[200] = flux[200] + 100.0 * 1e-14
    curve = {'band': 'p1b-r', 'lam_aa': [3990.0, 4500.0, 5010.0],
             't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'}
    d = _post(client, _body_lam(lams, flux=flux, curve=curve))
    assert d['preprocess']['n_outlier_flagged'] >= 1
    assert d['preprocess']['n_outlier_flagged'] * 20 <= n    # ≤ 5% ⇒ the button is present
    assert d['preprocess']['n_masked_pixels'] == 0
    assert d['preprocess']['mask_ranges'] == []
    assert d['preprocess']['identity'] is True
    w = next(x for x in d['warnings'] if x.get('reason') == 'outlier_flagged')
    assert w['segments'] and all(seg[0] <= seg[1] for seg in w['segments'])
    assert any(4000.0 <= seg[0] <= 5000.0 for seg in w['segments'])


def test_t79_3_outlier_over_frac_no_button_ca47_4(client):
    'Candidate fraction > C_CLIP_MAX_FRAC ⇒ CA-47④ (no removal button offered, no segments). On a 40-point spectrum one +100σ spike occupies ≥3 pixels in the second-difference domain (>5%) ⇒ it necessarily exceeds the threshold.'
    flux = _flux40()
    flux[20] = flux[20] + 100.0 * 1e-14
    d = _post(client, _body(flux=flux))
    assert d['preprocess']['n_outlier_flagged'] * 20 > 40
    ca47 = [w for w in d['warnings'] if w['code'] == 'CA-47'
            and w.get('reason') == 'outlier_frac_over']
    assert ca47 and 'CA-47④' in ca47[0]['message']
    assert not any(w.get('reason') == 'outlier_flagged' and w.get('segments')
                   for w in d['warnings'])


# P1b structural slot and the V-22 read-side placement

def test_preprocessed_spectrum_structure_p1b():
    'The P1b field set of F-106④: display_smoothed is a P2 structural slot (None on construction; within the AST scan domain of T-77① it appears in preprocess.py only as a write location).'
    import dataclasses
    names = {f.name for f in dataclasses.fields(pre.PreprocessedSpectrum)}
    assert {'lam_aa', 'flux', 'flux_err', 'mask_bool', 'factor', 'fit_array',
            'display_smoothed', 'hashes'} <= names
    import numpy as np
    ps = pre.build_spectrum({'lam_aa': [4000.0, 4001.0], 'flux_err': None},
                            [1e-14, 2e-14],
                            {'mask_bool': np.array([False, True])})
    assert ps.display_smoothed is None and ps.factor == 1
    assert ps.mask_bool.tolist() == [False, True]


def test_v22_parse_response_carries_errcol_verdict(client):
    'V-22/W-37: upload parsing echoes errcol_verdict immediately ⇒ the U-53 either-or choice is given before computing.'
    text = ('# wavelength_unit: angstrom\n'
            + '\n'.join(f'{4000 + i * 10} 1e-15 0' for i in range(12)))
    r = client.post('/api/specphot/parse', json={'text': text})
    assert r.status_code == 200
    assert _json(r)['errcol_verdict'] == 'all_zero'
    text_ok = ('# wavelength_unit: angstrom\n'
               + '\n'.join(f'{4000 + i * 10} 1e-15' for i in range(12)))
    r2 = client.post('/api/specphot/parse', json={'text': text_ok})
    assert _json(r2)['errcol_verdict'] == 'ok'


def test_v9_dup_lambda_sigma_zero_column_preserved():
    'Reader-level direct test (a P1b re-review registration item): column values with σ≤0 inside a duplicated-λ group are kept into ferr (they do not enter the inverse-variance weights but are visible in the all_zero/negative verdict domain) and are no longer erased into "no column".'
    from specphot.reader import load_upload_text
    text = ('# wavelength_unit: angstrom\n'
            '4000 1.2e-15 0\n'          # First row of a duplicated-λ group, σ=0 ⇒ the keep branch is taken (the first row's original value within the group)
            '4000 1e-15 1e-16\n'
            + '\n'.join(f'{4010 + i * 10} 1e-15 1e-16' for i in range(11)))
    ls = load_upload_text(text)
    ferr = ls['flux_err']
    assert ferr is not None and any(v is not None and float(v) == 0.0 for v in ferr), \
        'Column values with σ=0 erased by the read side ⇒ the all_zero verdict domain is unreachable (T-78②③ broken)'
    assert ls['meta']['u_fluxes'] or ls['spec_hash']
