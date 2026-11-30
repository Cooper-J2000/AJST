"""L1: host-photometry preview conversions and filter-curve error bars."""
import shutil
import subprocess
from pathlib import Path

import pytest
from astropy.cosmology import Planck18

from models import HostGalaxy

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which('node')


def test_host_serialization_exposes_cached_or_computed_distmod():
    host = HostGalaxy(transient_id='TEST-HOST', redshift=0.1, gext_distmod=38.0)
    assert host.to_dict()['distmod'] == 38.0

    host.gext_distmod = None
    assert host.to_dict()['distmod'] == pytest.approx(
        round(Planck18.distmod(0.1).value, 3), abs=1e-12)

    host.redshift = None
    assert host.to_dict()['distmod'] is None


@pytest.mark.skipif(NODE is None, reason='Node.js is required for frontend numeric tests')
def test_frontend_host_photometry_conversions_and_fwhm():
    script = r"""
import assert from 'node:assert/strict';
import { ensureFilterCache, magABtoMJy, mJyToMagAB } from './frontend/js/bands.js';
import {
  transmissionFwhm, prepareHostPhotometry, hostFluxAxisRange, hostMagAxisRange,
} from './frontend/js/host_photometry.js';

const filters = [
  {id: 'test-r', wavelength: 6000, vega2ab: 0, extra_data: {transmission: {
    wl: [5000, 5500, 6000, 6600, 7000], tr: [0, 0.5, 1, 0.5, 0],
  }}},
  {id: 'test-v', wavelength: 5500, vega2ab: 0.2, extra_data: {}},
  {id: 'test-st', wavelength: 6000, vega2ab: 0, extra_data: {}},
];
ensureFilterCache(filters);
const fwhm = transmissionFwhm(filters[0].extra_data.transmission);
assert.equal(fwhm.low, 5500);
assert.equal(fwhm.high, 6600);
assert.equal(transmissionFwhm({wl: [1], tr: [1]}), null);

const host = {photometry: [
  {band: 'test-r', mag: 20, mag_err: 0.1, mag_sys: 'AB'},
  {band: 'test-r', mag: 20.5, mag_sys: 'AB'},
  {band: 'test-v', mag: 18, mag_sys: 'Vega'},
  {band: 'test-st', mag: 20, mag_err: 0.1, mag_sys: 'ST'},
  {band: 'test-r', mag: 21, mag_sys: 'AB', upperlimit: true},
  {band: 'unknown', mag: 20, mag_sys: 'AB'},
]};
const prepared = prepareHostPhotometry(host, filters);
assert.equal(prepared.points.length, 5);
assert.equal(prepared.curves.length, 1);
assert.equal(prepared.skipped, 1);
const rPoints = prepared.points.filter(point => point.band === 'test-r');
assert.deepEqual(rPoints[0].xRange, [5500, 6600]);
assert.equal(rPoints[0].magErr, 0.1);
assert.equal(rPoints[0].errAssumed, false);
assert.equal(rPoints[1].magErr, 0.2);
assert.equal(rPoints[1].errAssumed, true);
assert.equal(rPoints[2].magErr, null);
assert.equal(rPoints[2].err, null);
assert.equal(prepared.points.find(point => point.band === 'test-v').magAB, 18.2);
const st = prepared.points.find(point => point.band === 'test-st');
const stExpected = 10 ** (-0.4 * (20 + 21.10)) * (6000e-8) ** 2 / 2.99792458e10 * 1e26;
assert.ok(Math.abs(st.y / stExpected - 1) < 1e-12);
assert.ok(Math.abs(st.magAB - mJyToMagAB(stExpected)) < 1e-12);
assert.ok(Math.abs(rPoints[0].err - rPoints[0].y * Math.LN10 / 2.5 * 0.1) < 1e-12);

const fluxRange = hostFluxAxisRange(prepared.points);
assert.ok(fluxRange.min > 0 && fluxRange.max > fluxRange.min);
const observer = hostMagAxisRange(fluxRange);
const absolute = hostMagAxisRange(fluxRange, 40);
assert.ok(Math.abs(observer.min - mJyToMagAB(fluxRange.max)) < 1e-12);
assert.ok(Math.abs(observer.max - mJyToMagAB(fluxRange.min)) < 1e-12);
assert.equal(absolute.min, observer.min - 40);
assert.equal(absolute.max, observer.max - 40);
assert.ok(Math.abs(magABtoMJy(20) - 10 ** ((16.4 - 20) / 2.5)) < 1e-12);
"""
    result = subprocess.run(
        [NODE, '--experimental-default-type=module', '--input-type=module', '-'],
        input=script, cwd=ROOT, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
