import csv
import importlib.util
import json
import math
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from models import Lightcurve
from routes.ingest import _ingest_action
from routes.lightcurves import _lc_exact_key, _finite_float
from fitting.jobs import _raw_to_mjy

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / 'catadata'


def _lc(**kw):
    values = dict(transient_id='T', time=10.0, time_err=15.0, time_unit='s',
                  mjd=60000.0, band='r', flux_density=19.0,
                  flux_density_err=0.1, flux_density_unit='magnitude',
                  mag_system='AB', upperlimit=False, telescope='T1',
                  instrument='I', reference='R')
    values.update(kw)
    return Lightcurve(**values)


def test_exact_dedup_normalizes_database_defaults():
    new = _lc(time_unit=None)
    existing = _lc(weights=1.0, gext_corr=False, discard=False)
    assert _lc_exact_key(new) == _lc_exact_key(existing)
    assert _ingest_action([existing], new) == 'skip'


def test_ingest_rejects_same_epoch_conflict_and_allows_new_epoch():
    existing = _lc(weights=1.0, gext_corr=False, discard=False)
    conflict = _lc(flux_density=19.1)
    independent = _lc(time=20.0, mjd=60001.0)
    assert _ingest_action([existing], conflict) == 'conflict'
    assert _ingest_action([existing], independent) == 'insert'


def _rows(sid):
    with (DATA / 'lc' / f'{sid}.csv').open(newline='', encoding='utf-8-sig') as fh:
        return list(csv.DictReader(fh))


def test_ztf_vor_is_the_only_default_version():
    rows = _rows('ZTF20abtxwfx')
    early = [r for r in rows if r['reference'] == 'GCN28305']
    published = [r for r in rows if r['reference'] == 'Andreoni+2021']
    assert len(early) == 12
    assert all(r['discard'] == 'y' for r in early)
    assert all(r['discard'] == 'n' for r in published)
    assert all('不同管线' not in r['comment'] for r in published)


def test_atlas_official_limits_and_exposure_midpoints():
    rows = [r for r in _rows('GRB260708A') if r['reference'] == 'GCN45295']
    assert len(rows) == 96
    detections = [r for r in rows if r['upperlimit'] == 'n']
    limits = [r for r in rows if r['upperlimit'] == 'y']
    assert (len(detections), len(limits)) == (43, 53)
    assert all(float(r['time_err']) == 15 for r in rows)
    assert all(float(r['flux_density']) > 0 and not r['flux_density_err'] for r in limits)
    assert all(float(r['flux_density']) > 0 for r in detections)
    last = rows[-1]
    assert float(last['time']) == pytest.approx(2371414.193)
    assert float(last['mjd']) == pytest.approx(61256.8714246)
    assert float(last['flux_density']) == 3924
    assert '原始强制测光flux=-1268±1308' in last['comment']
    info = json.loads((DATA / 'info' / 'GRB260708A.json').read_text())
    t0 = datetime.fromisoformat(info['T0'].replace('Z', '+00:00')).timestamp() / 86400 + 40587
    for row in rows:
        assert abs((float(row['mjd']) - t0) * 86400 - float(row['time'])) < 5e-3


def test_frontend_nonpositive_flux_and_atlas_ab_golden():
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    script = """
import assert from 'node:assert/strict';
import { pointToMJy, mJyToMagAB } from './frontend/js/bands.js';
const converted = pointToMJy({flux_density: -1268, flux_density_err: 1308,
  flux_density_unit: 'uJy', band: 'atlas-orange'}, false);
assert.equal(converted.clipped, true);
assert.ok(Math.abs(mJyToMagAB(3.924) - 14.91567750323022) < 1e-12);
"""
    subprocess.run(['node', '--input-type=module', '-e', script], cwd=ROOT, check=True)
    detail = (ROOT / 'frontend/js/pages/detail_lcchart.js').read_text()
    compare = (ROOT / 'frontend/js/pages/compare.js').read_text()
    fitting = (ROOT / 'frontend/js/pages/fitting_tab.js').read_text()
    assert '(AB —)' in detail and '(AB —)' in compare
    assert detail.count('_rawPoints') >= 3
    assert '!p.clipped' in detail and '!p.clipped' in compare
    assert 'conv.clipped' in fitting


def test_detail_chart_discard_toggle_defaults_off_and_separates_points():
    detail = (ROOT / 'frontend/js/pages/detail_lcchart.js').read_text()
    assert '_lcShowDiscarded = false' in detail
    assert 'id="lcShowDiscarded"' in detail
    assert 'if (ds._isDiscard && !_lcShowDiscarded) vis = false;' in detail
    assert 'pts.filter(p => !p.discard && !p.upperlimit)' in detail
    assert 'bands[band].filter(p => p.discard && !p.upperlimit)' in detail
    assert "pointStyle: isUpperLimit ? 'triangle' : 'crossRot'" in detail
    assert '_isDiscard: true' in detail
    panel = detail[detail.index('function buildBandPanel'):detail.index('// ─── 1σ 置信带')]
    assert 'border-start' not in panel


def _data_validator():
    spec = importlib.util.spec_from_file_location('ajst_data_validate', DATA / 'tools' / 'validate.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _info(sid):
    return json.loads((DATA / 'info' / f'{sid}.json').read_text())


def test_orphan_narrow_semantics_and_reanchor():
    assert _info('ZTF20abtxwfx')['tag'] == ['grb']
    assert all(a['name'] != 'Li+2025' for a in _info('ZTF20abtxwfx')['articles'])
    ztf19 = _info('ZTF19abvizsw')
    assert ztf19['Trigger_Instrument'] == 'ZTF'
    assert ztf19['extra_data']['t0_basis'] == 'discovery_date'
    ztf21 = _info('ZTF21aayokph')
    assert ztf21['T0'] == '2021-05-04T05:34:48Z'
    assert ztf21['Trigger_Instrument'] == 'ZTF'
    rows = _rows('ZTF21aayokph')
    assert len(rows) == 21
    assert all(abs((float(r['mjd']) - 59338.2325) * 86400 - float(r['time'])) < 0.0011
               for r in rows)


def test_orphan_validator_warns_only_on_cross_field_review_flags():
    validator = _data_validator()
    base = {'tag': ['grb', 'orphan-afterglow'], 'alias': [], 'extra_data': {}}
    assert validator.orphan_semantic_flags(base) == []
    flagged = dict(base, alias=['GRB200817A'], Trigger_Instrument='Fermi/GBM',
                   extra_data={'t0_basis': 'meta_trigger'})
    assert len(validator.orphan_semantic_flags(flagged)) == 3
    assert validator.orphan_semantic_flags({'tag': ['grb'], 'alias': ['GRB200817A']}) == []


def test_njy_conversion_and_adaptive_formatting():
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    script = """
import assert from 'node:assert/strict';
import { toMJy } from './frontend/js/bands.js';
import { fmtMeasurement } from './frontend/js/utils.js';
assert.equal(toMJy(272.225, 'nJy'), 0.000272225);
assert.equal(fmtMeasurement(0.000272225), '2.72e-4');
assert.equal(fmtMeasurement(0.000012407), '1.24e-5');
assert.equal(fmtMeasurement(0.01735727), '0.017');
assert.equal(fmtMeasurement(19.23456), '19.235');
assert.equal(fmtMeasurement(0), '0.000');
assert.equal(Number('2.72225e-4'), 0.000272225);
assert.equal(Number.isFinite(Number('1e-3abc')), false);
assert.equal(Number.isFinite(Number('NaN')), false);
assert.equal(Number.isFinite(Number('Infinity')), false);
"""
    subprocess.run(['node', '--input-type=module', '-e', script], cwd=ROOT, check=True)
    point = _lc(flux_density=272.225, flux_density_err=12.407, flux_density_unit='nJy')
    flux, err = _raw_to_mjy(point, None)
    assert flux == pytest.approx(0.000272225)
    assert err == pytest.approx(0.000012407)
    assert 'nJy' in _data_validator().LC_UNITS


def test_numeric_inputs_must_be_finite():
    assert _finite_float('2.72225e-4', 'flux_density') == pytest.approx(0.000272225)
    for bad in ('1e-3abc', 'NaN', 'Infinity', '-Infinity', None):
        with pytest.raises(ValueError):
            _finite_float(bad, 'flux_density')
    validator = _data_validator()
    assert validator._is_num(1e-4)
    assert not validator._is_num(float('nan'))
    assert not validator._is_num(float('inf'))


def test_grb210204_table6_version_block_and_timebase():
    rows = _rows('GRB210204A')
    assert len(rows) == 175
    andreoni = [r for r in rows if r['reference'] == 'Andreoni+2021']
    assert len(andreoni) == 29
    assert all(r['discard'] == 'n' for r in andreoni)
    assert sum(r['discard'] == 'y' for r in rows) == 29
    early = [r for r in rows if r['band'] == 'g' and r['upperlimit'] == 'y'
             and abs(float(r['mjd']) - 59249.2180556) < 0.001]
    assert any(r['flux_density'] == '18.3' and r['discard'] == 'n' for r in early)
    assert any(r['flux_density'] == '18.74' and r['discard'] == 'y' for r in early)
    close_epochs = [r for r in andreoni if r['band'] == 'g' and r['upperlimit'] == 'y'
                    and r['flux_density'] == '20.7']
    assert len(close_epochs) == 2
    info = _info('GRB210204A')
    t0 = datetime.fromisoformat(info['T0'].replace('Z', '+00:00')).timestamp() / 86400 + 40587
    assert all(abs((float(r['mjd']) - t0) * 86400 - float(r['time'])) < 0.0011 for r in rows)
    names = {a['name'] for a in info['articles']}
    assert {'Andreoni+2021', 'Ho+2022', 'Gupta+2024'} <= names
    assert 'Gupta+2023' not in names


def test_grb140226_cenko_block_and_metadata():
    rows = _rows('GRB140226A')
    assert len(rows) == 77
    cenko = [r for r in rows if r['reference'] == 'Cenko+2015']
    optical = [r for r in cenko if r['flux_density_unit'] == 'magnitude']
    radio = [r for r in cenko if r['flux_density_unit'] != 'magnitude']
    assert len(cenko) == 44 and len(optical) == 40 and len(radio) == 4
    assert all(r['Gext_corr'] == 'y' and r['mag_system'] == 'AB' for r in optical)
    assert all(not r['mag_Gextcor'] and not r['flux_density_Gextcor'] for r in cenko)
    first = optical[0]
    assert float(first['mjd']) == 56714.379
    assert first['upperlimit'] == 'y' and float(first['time_err']) == 30
    second = optical[1]
    assert float(second['mjd']) == 56714.429
    assert float(second['flux_density']) == 18.16 and float(second['time_err']) == 30
    assert any(r['band'] == 'R' and r['flux_density'] == '24.7' for r in optical)
    assert any(r['band'] == 'R' and r['flux_density'] == '24.64' for r in optical)
    assert {(r['band'], r['flux_density'], r['flux_density_unit']) for r in radio} == {
        ('6GHz', '45.0', 'uJy'), ('22GHz', '153.0', 'uJy'),
        ('6GHz', '16.0', 'uJy'), ('95GHz', '0.75', 'mJy')}
    info = _info('GRB140226A')
    assert info['alias'] == ['iPTF14yb']
    assert info['redshift'] == 1.9733 and info['redshift_type'] == 'spec'
    assert info['pos_error'] == 0.08 and 'GCN 15888' in info['T0_ref']
    for paper in ('andreoni2021', 'ho2022', 'barna2025'):
        text = (DATA / 'audit' / 'leads' / 'papers' / f'{paper}.md').read_text()
        assert 'ZTF21aagwbjr, GRB' not in text
        assert '/ ZTF21aagwbjr /' not in text


def test_duplicate_sources_removed_with_denied_records():
    assert not (DATA / 'info' / 'ZTF21aagwbjr.json').exists()
    assert not (DATA / 'lc' / 'ZTF21aagwbjr.csv').exists()
    assert not (DATA / 'info' / 'iPTF14yb.json').exists()
    denied = (DATA / 'audit' / 'denied.tsv').read_text()
    for sid, kept in [('ZTF21aagwbjr', 'GRB210204A'), ('iPTF14yb', 'GRB140226A')]:
        line = next(line for line in denied.splitlines() if line.startswith(sid + '\t'))
        assert '\tduplicate\t' in line and kept in line and '独立子代理复核通过' in line
