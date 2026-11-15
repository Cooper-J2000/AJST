'L1: specphot\'s **P1 response baseline freeze** (T-75①\' comparison baseline, 02b §3.14 / F-113③). Before P1b starts, this file archives the current P1 implementation\'s API-2 responses to a fixed set of golden requests byte for byte (tests/acceptance/golden_specphot_p1/*.json, rebuilt by tests/acceptance/regen_specphot_golden.py actually running **the current phase\'s code** at each phase\'s close; the current snapshot = P1b\'s closing state, 2026-09-30; it must not be rebuilt again before P2\'s numeric path starts). After P1b\'s changes land, the live responses must be byte-identical to the archive **within the comparison domain** — the executable form of T-75①\' "the identity state\'s numbers and existing keys are byte-identical to an implementation without §3.14". The golden request set (API-2, four items): 1. upload_direct — an uploaded file directly (λ 4000–4100 Å, avoiding all mask tables\' coverage). 2. cat83_anchored — in-catalog spectrum_id=83 (5976–9197 Å) + manually added anchors, anchored. 3. cat112 — in-catalog spectrum_id=112 (4723–6743 Å). 4. cat116 — in-catalog spectrum_id=116 (2952–7358 Å). **The comparison domain\'s discretion (this file\'s core registration, restated in P1b\'s report)**: - F-113③ already excludes the `preprocess{}` subtree that "§3.14 adds and keeps always present" and TXT-27\'s always-present items from the identity comparison domain — the three in-catalog cases\' `preprocess{}` does not enter the comparison domain at all. - P1b makes F-107①\' four-kind mask union **genuinely effective for the first time** (the constants table has been in constants.py since P0, with no consumer; after P1b\'s preprocess.py lands, C_MASK_ABS_TABLE / C_MASK_EMIS_TABLE are removed by default per F-72①② and merged into the mask) ⇒ 83/112/116\'s wavelength domains hit the tables, so the spectrum-level `mask_hash` (the hash of the boolean array\'s run-length encoding, necessarily changed by the automatic tables) and the row-level `n_masked_pixels` (counted over passband coverage; the golden bands deliberately avoid the table regions so the numbers are unchanged, but the keys belong to the same new-behavior family) enter the comparison-domain exclusion. The reason: these keys\' value changes are F-107①\' four-kind union — **P1b\'s new behavior itself** — and keeping them in the comparison domain would amount to demanding "P1b does not implement F-107①". - Likewise excluded is the **echo face** of `n_outlier_flagged`: warnings[] entries with reason ∈ {outlier_flagged, outlier_frac_over} (F-111② orders candidates to be "laid out in the warnings area"; it is the same echo face as preprocess.n_outlier_flagged; 83/112\'s real spectra have spike features, so being flagged as candidates after P1b is expected behavior — flagged ≠ removed, the mask unchanged, tested separately per T-79③). The remaining warnings[] entries (including existing codes like CA-14) are still compared item by item. - Apart from the above keys/entries + the `preprocess{}` subtree, every other key (including the full results table, warnings[] item by item, and meta/mw/s_anchor/read_stats etc.) is byte-identical. - upload_direct\'s wavelength domain completely avoids the C_MASK_ABS/C_MASK_EMIS coverage (5537–5617 / 6260–6403 / 6867–6884 / 7550–7700 Å and the host\'s tell groups), so the automatic masks hit zero times and there are no outlier candidates ⇒ that case takes the **whole response strictly byte for byte** (including preprocess{} and mask_hash), with no exemptions. The in-catalog three cases\' bands are deliberately chosen via custom_curves **outside** the automatic tables\' coverage (83: 6000–6200, 112: 4800–5400, 116: 3000–3400 Å) ⇒ the passband integration\'s pixel sets are unchanged ⇒ mag and all other numbers are byte-identical to P1; differences can only appear in the exempted keys (a test failure means an unexpected key change appeared, and the implementation should be fixed rather than the exemptions widened). The tests are all read-only: the golden archive is a static file committed with this test, and the test process only reads, never writes (T-24\'s snapshot domain catadata/ + backend/ is unrelated to this directory).'
import json
import os

import pytest

from app import create_app

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GOLDEN_DIR = os.path.join(_REPO_ROOT, 'tests', 'acceptance', 'golden_specphot_p1')

# The warning-area echo surface of n_outlier_flagged (F-111②): comparison-domain exemption (the module docstring's discretion ③)
WARN_EXCL = {'outlier_flagged', 'outlier_frac_over'}

# The golden upload corpus: 12 points, λ∈[4000,4100] (avoiding all mask tables), a non-flat spectrum with an estimable proxy σ
LAMS = [4000.0 + 10.0 * i for i in range(12)]
F0 = 1e-14
NOISE = [0.5, 1.3, 0.8, 1.6, 0.9, 1.4, 0.7, 1.2, 1.0, 0.6, 1.1, 0.75]

CC_G = {'band': 'sp-golden-r', 'lam_aa': [3990.0, 4045.0, 4100.0],
        't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'}
# The three in-catalog examples' custom passbands (avoiding the automatic tables' coverage, see the module docstring)
CURVES_CAT = {
    83: {'band': 'sp-golden-83', 'lam_aa': [6000.0, 6100.0, 6200.0],
         't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'},
    112: {'band': 'sp-golden-112', 'lam_aa': [4800.0, 5100.0, 5400.0],
          't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'},
    116: {'band': 'sp-golden-116', 'lam_aa': [3000.0, 3200.0, 3400.0],
          't': [0.0, 1.0, 0.0], 'curve_kind': 'transmission'},
}


def _golden_requests():
    '{name: (body, exclude_keys, exclude_subtrees)}; an empty exclude = strict on the full response.'
    up = {'spectrum': {'lam_aa': list(LAMS), 'flux': [F0 * m for m in NOISE],
                       'flux_err': None, 'meta': {'flux_unit': 'erg/s/cm^2/Angstrom'}},
          'bands': ['sp-golden-r'], 'custom_curves': [dict(CC_G)],
          'weighting': 'photon'}
    cat = {}
    for sid, cc in CURVES_CAT.items():
        cat[sid] = {'spectrum_id': sid, 'bands': [cc['band']],
                    'custom_curves': [dict(cc)], 'weighting': 'photon',
                    'mode': 'anchored',
                    'anchor_rows': [{'band': cc['band'], 'mag': 18.0,
                                     'mag_system': 'AB', 'mag_err': 0.05}]}
    # The three in-catalog examples: the mask's new-behavior family exempted (see the module docstring's discretion and rationale)
    excl = ({'mask_hash'}, ('preprocess',))   # n_masked_pixels tightened back into the comparison domain (the golden bands avoid the table area; both sides are constantly 0)
    return {
        'upload_direct': (up, set(), ()),
        'cat83_anchored': (cat[83], *excl),
        'cat112_anchored': (cat[112], *excl),
        'cat116_anchored': (cat[116], *excl),
    }


def _prune_safe(obj, keys, subtrees, path=()):
    "Deep-copy removal: delete dict entries whose key ∈ keys (at any depth); delete whole subtrees whose path is prefixed by one of subtrees; delete the warnings[] entries whose reason ∈ WARN_EXCL (the echo surface of n_outlier_flagged, see the module docstring's comparison-domain discretion)."
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            p = path + (k,)
            if k in keys or any(p[:len(st)] == st for st in
                                (s if isinstance(s, tuple) else (s,)
                                 for s in subtrees)):
                continue
            out[k] = _prune_safe(v, keys, subtrees, p)
        return out
    if isinstance(obj, list):
        items = []
        for v in obj:
            if (isinstance(v, dict) and path[-1:] == ('warnings',)
                    and v.get('reason') in WARN_EXCL):
                continue
            items.append(_prune_safe(v, keys, subtrees, path))
        return items
    return obj


def _canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      indent=1)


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
        s['username'] = 'p1b-baseline'
        s['role'] = 'user'


@pytest.mark.parametrize('name', ['upload_direct', 'cat83_anchored',
                                  'cat112_anchored', 'cat116_anchored'])
def test_t75_p1_baseline_byte_identical(client, name):
    'T-75①: the live response and the P1 archive are byte-identical within the comparison domain.'
    body, keys, subtrees = _golden_requests()[name]
    golden_path = os.path.join(GOLDEN_DIR, name + '.json')
    assert os.path.exists(golden_path), \
        f"golden archive missing: {golden_path} (for how to generate it see this file's module docstring)"
    with open(golden_path, encoding='utf-8') as f:
        archived = json.load(f)
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 200, r.get_data(as_text=True)
    live = json.loads(r.get_data(as_text=True))
    a_canon = _canon(_prune_safe(archived, keys, subtrees))
    l_canon = _canon(_prune_safe(live, keys, subtrees))
    assert l_canon == a_canon, 'The response is inconsistent with the P1 baseline within the comparison domain (check the implementation first, then whether an exemption is being abused)'
