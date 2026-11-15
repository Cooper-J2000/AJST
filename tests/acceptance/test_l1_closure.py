'L1: the closure-relation coefficient table + α–β diagnostics (sedfit/closure.py + closure_relations.json). Convention Fν ∝ t^(−α) ν^(−β); each relation α_pred = a·β + b. This file\'s assertions come in two kinds, **of different provenance; do not mix them**: [theoretical] directly derivable from standard closure relations, independent physical truths: ISM slow cooling ν_m<ν<ν_c : α = (3β)/2 → a=1.5, b=0; ISM slow cooling ν>ν_c : α = (3β−1)/2 → a=1.5, b=−0.5; ISM fast cooling ν>ν_m : α = (3β−1)/2 → a=1.5, b=−0.5; wind slow cooling ν_m<ν<ν_c : α = (3β+1)/2 → a=1.5, b=+0.5; post-jet-break ν>ν_c : α = 2β → a=2.0, b=0. Substituting β=p/2 or (p−1)/2 gives the textbook forms (Sari+1998; Granot & Sari 2002 Table 1). [theoretical·verified against the original] The fast-cooling ν_c<ν<ν_m segment: β fixed at 1/2, α = 1/4 (ISM and wind alike). The derivation (Sari, Piran & Narayan 1998, ApJL 497, L17; the equation/figure numbers belong to that paper): Eq. (7): this segment has Fν ∝ (ν/ν_c)^(−1/2)·Fν,max. Eq. (11): under an adiabatic ISM, ν_c ∝ t^(−1/2) and Fν,max = constant ⟹ Fν ∝ t^(−1/4) ⟹ α = 1/4, β = 1/2. Fig. 2a labels this segment (Fig. 1a\'s segment C) directly as t^(−1/4) [t^(−4/7) for full radiativity], while the ν<ν_c segment is labeled t^(+1/6) — the two are easily confused and must never be applied to each other. Wind: the spectral shape unchanged, switching to the wind-medium scalings ν_c ∝ t^(+1/2) and Fν,max ∝ t^(−1/2) (Gao, Lei, Zou, Wu & Zhang 2013, NewAR 57, 141 = arXiv:1310.2181\'s body; see also Zhang 2019 "The Physics of Gamma-Ray Bursts" chapter 8) ⟹ likewise α = 1/4. Gao+2013\'s tables also record this segment as β=1/2, α=1/4, α=β/2. Note: since this segment\'s β is constantly 1/2, the two entries\' "slopes" carry no physical meaning; the only meaningful quantity is the value at β=1/2, α_pred = 1/4.'
import json

import pytest

from sedfit import closure

EXPECTED_IDS = {
    'ism_sc_mc', 'ism_sc_above_c', 'ism_fc_above_m', 'ism_fc_cm',
    'wind_sc_mc', 'wind_sc_above_c', 'wind_fc_above_m', 'wind_fc_cm',
    'jetbreak_above_c', 'jetbreak_mc',
    'ism_sc_mc_inject', 'ism_sc_above_c_inject', 'ism_fc_cm_inject',
    'ism_fc_above_m_inject', 'wind_sc_mc_inject', 'wind_sc_above_c_inject',
    'wind_fc_cm_inject', 'wind_fc_above_m_inject',
}

REQUIRED_FIELDS = {'id', 'medium', 'regime', 'injection', 'segment',
                   'label', 'alpha', 'beta', 'p', 'ref'}

# [theory] independently derived from the standard closure relations
ALPHA_FROM_THEORY = {
    'ism_sc_mc':        (1.5, 0.0),
    'ism_sc_above_c':   (1.5, -0.5),
    'ism_fc_above_m':   (1.5, -0.5),
    'wind_sc_mc':       (1.5, 0.5),
    'jetbreak_above_c': (2.0, 0.0),
}

# [theory, checked against the original text] see the module docstring; both give α = 1/4 at β=1/2
ALPHA_LOCKED_CURRENT = {
    'ism_fc_cm':   (0.5, 0.0),
    'wind_fc_cm':  (-0.5, 0.5),
}


@pytest.fixture(scope='module')
def table():
    return {r['id']: r for r in closure.load_table()['relations']}


# Table structure

def test_relation_set_is_the_expected_one(table):
    assert set(table) == EXPECTED_IDS
    assert len(table) == 18


@pytest.mark.parametrize('rid', sorted(EXPECTED_IDS))
def test_every_relation_has_the_required_fields(table, rid):
    r = table[rid]
    assert REQUIRED_FIELDS <= set(r), f"{rid} missing fields {REQUIRED_FIELDS - set(r)}"
    assert isinstance(r['label'], str) and r['label']
    assert isinstance(r['ref'], str) and r['ref']
    assert isinstance(r['medium'], str) and r['medium']


@pytest.mark.parametrize('rid', sorted(EXPECTED_IDS))
def test_alpha_is_either_ab_or_injection_form(table, rid):
    a = table[rid]['alpha']
    if table[rid].get('injection') is True:
        assert {'a0', 'qa', 'b0', 'qb'} <= set(a), f"{rid} injected-entry structure wrong: {a}"
    else:
        assert {'a', 'b'} <= set(a), f"{rid} non-injected-entry structure wrong: {a}"


# Coefficient values

@pytest.mark.parametrize('rid,ab', sorted(ALPHA_FROM_THEORY.items()))
def test_alpha_coefficients_match_theory(table, rid, ab):
    assert (table[rid]['alpha']['a'], table[rid]['alpha']['b']) == ab


@pytest.mark.parametrize('rid,ab', sorted(ALPHA_LOCKED_CURRENT.items()))
def test_fast_cooling_cm_coefficients(table, rid, ab):
    'Coefficient values checked against the original text (derivation and sources in the module docstring)'
    assert (table[rid]['alpha']['a'], table[rid]['alpha']['b']) == ab
    assert table[rid]['beta']['fixed'] == 0.5


@pytest.mark.parametrize('rid', sorted(ALPHA_LOCKED_CURRENT))
def test_fast_cooling_cm_predicts_alpha_one_quarter(table, rid):
    'The only physically meaningful quantity in this segment: α_pred = 1/4 (SPN98 Eq. 7 + Eq. 11, Fig. 2a)'
    r = table[rid]
    a, b = r['alpha']['a'], r['alpha']['b']
    assert a * r['beta']['fixed'] + b == pytest.approx(0.25)


def test_injection_entries_are_the_expected_eight(table):
    inj = {rid for rid, r in table.items() if r.get('injection') is True}
    assert len(inj) == 8
    assert all(rid.endswith('_inject') for rid in inj)


# p(β) mapping

def test_p_from_expr():
    assert closure._p_from_expr('2*beta+1', 0.5) == pytest.approx(2.0)
    assert closure._p_from_expr('2*beta', 0.6) == pytest.approx(1.2)


# diagnose behavior

def test_diagnose_ranks_the_true_relation_first():
    'At β=0.5, ism_sc_mc predicts α=0.75; feed an observed value falling exactly on it'
    out = closure.diagnose(0.75, 0.05, 0.5, 0.01)
    assert out['ranking'][0]['id'] == 'ism_sc_mc'
    assert out['ranking'][0]['sigma_dev'] == pytest.approx(0.0, abs=1e-12)
    assert out['best']['id'] == 'ism_sc_mc'


def test_diagnose_predicts_the_relation_value():
    out = closure.diagnose(0.75, 0.05, 0.5, 0.01)
    assert out['ranking'][0]['alpha_pred'] == pytest.approx(0.75)


def test_diagnose_without_errors_gives_point_estimate_only():
    'Denominator 0 → sigma_dev = null + note, with abs_dev given instead'
    top = closure.diagnose(0.75, 0, 0.5, 0)['ranking'][0]
    assert top['sigma_dev'] is None
    assert top['note'] == 'No uncertainties provided; only point-estimate deviations are given'
    assert top['abs_dev'] == pytest.approx(0.0)


def test_injection_entries_excluded_without_q():
    out = closure.diagnose(0.75, 0.05, 0.5, 0.01)
    assert len(out['ranking']) == 10
    assert all(r.get('injection') is not True for r in out['ranking'])


def test_injection_entries_included_with_q():
    'When 0 ≤ q < 1, the injected relation joins the ranking'
    out = closure.diagnose(0.75, 0.05, 0.5, 0.01, q=0.5)
    assert len(out['ranking']) == 18
    assert any(r.get('injection') is True for r in out['ranking'])


@pytest.mark.parametrize('bad_q', [-0.1, 1.0, 1.5])
def test_q_out_of_range_is_rejected(bad_q):
    with pytest.raises(ValueError):
        closure.diagnose(0.75, 0.05, 0.5, 0.01, q=bad_q)


def test_diagnose_output_is_json_safe():
    'The return value must contain no NaN/Infinity (Flask jsonify would emit invalid JSON)'
    for q in (None, 0.0, 0.5):
        for args in [(0.75, 0.05, 0.5, 0.01), (0.0, 0, 0.0, 0), (5.0, None, 2.0, None)]:
            s = json.dumps(closure.diagnose(*args, q=q), allow_nan=False)
            assert 'NaN' not in s and 'Infinity' not in s
