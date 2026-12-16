'L1: afterglow fitting regressions (extinction products, units, numerical defaults, and product isolation).'
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from fitting import jobs


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows

    def filter_by(self, **kwargs):
        return self

    def order_by(self, *args):
        return self


class _Session:
    def __init__(self, transient, filters, rows):
        self.transient = transient
        self.filters = filters
        self.rows = rows

    def get(self, model, object_id):
        return self.transient

    def query(self, model):
        if model.__name__ == 'FilterDef':
            return _Query(self.filters)
        return _Query(self.rows)

    def close(self):
        pass


def _point(mk_lc, ident, band, time, **kwargs):
    base = dict(
        id=ident, band=band, time=time, time_unit='s', mjd=None,
        gext_corr=False, upperlimit=False, weights=1.0,
        flux_density_gextcor=None, flux_density_gextcor_err=None,
        mag_gextcor=None, mag_gextcor_err=None,
    )
    base.update(kwargs)
    return mk_lc(**base)


def _prepare(monkeypatch, rows, filters=()):
    session = _Session(
        SimpleNamespace(id='TEST', redshift=1.0, t0=None),
        list(filters), list(rows))
    monkeypatch.setattr(jobs, 'get_session', lambda: session)
    return jobs.prepare_data('TEST')


def test_derived_extinction_products_do_not_depend_on_input_flag(mk_lc, monkeypatch):
    filt = SimpleNamespace(id='r', wavelength=6000.0, vega2ab=0.1)
    rows = [
        _point(mk_lc, 1, 'r', 100.0, flux_density=25.0,
               flux_density_err=0.2, flux_density_unit='magnitude',
               flux_density_gextcor=0.02, flux_density_gextcor_err=0.002),
        _point(mk_lc, 2, '1keV', 200.0, flux_density=2.0,
               flux_density_err=0.1, flux_density_unit='mJy', gext_corr=True),
    ]
    result = _prepare(monkeypatch, rows, [filt])
    assert result['n_points'] == 2
    assert result['warnings'] == []
    assert result['bands'][0]['f'] == [0.02]
    assert result['bands'][0]['ferr'] == [0.002]
    assert result['bands'][1]['f'] == [2.0]


def test_only_optical_raw_points_trigger_extinction_warning(mk_lc, monkeypatch):
    filt = SimpleNamespace(id='r', wavelength=6000.0, vega2ab=0.1)
    rows = [
        _point(mk_lc, 1, 'r', 100.0, flux_density=20.0,
               flux_density_err=0.1, flux_density_unit='magnitude'),
        _point(mk_lc, 2, '1keV', 200.0, flux_density=2.0,
               flux_density_err=0.1, flux_density_unit='mJy'),
    ]
    result = _prepare(monkeypatch, rows, [filt])
    assert result['n_points'] == 2
    assert len(result['warnings']) == 1
    assert result['warnings'][0].startswith('1 points have not been corrected')
    assert '0 points already use' in result['warnings'][0]


def test_mag_only_extinction_product_is_supported(mk_lc, monkeypatch):
    filt = SimpleNamespace(id='r', wavelength=6000.0, vega2ab=0.1)
    row = _point(mk_lc, 1, 'r', 100.0, flux_density=25.0,
                 flux_density_err=0.1, flux_density_unit='magnitude',
                 mag_gextcor=20.0, mag_gextcor_err=0.1)
    result = _prepare(monkeypatch, [row], [filt])
    expected = 10 ** ((16.4 - 20.0) / 2.5)
    assert result['bands'][0]['f'][0] == pytest.approx(expected)
    assert result['warnings'] == []


def test_energy_flux_density_conversion_matches_frontend(mk_lc):
    filt = SimpleNamespace(id='1keV', wavelength=None, vega2ab=None)
    lc = mk_lc(flux_density=1e-12, flux_density_err=1e-13,
               flux_density_unit='erg/cm2/s/keV')
    flux, err = jobs._raw_to_mjy(lc, filt)
    assert flux == pytest.approx(1e-12 * 4.135667696e8)
    assert err == pytest.approx(1e-13 * 4.135667696e8)


def test_all_default_priors_use_requested_physics_bounds():
    root = Path(jobs.__file__).parent / 'vegas_unified' / 'prior_configs'
    paths = list(root.glob('*.json'))
    assert len(paths) == 216
    for path in paths:
        for param in json.loads(path.read_text(encoding='utf-8'))['params']:
            if param['name'] == 'E_iso':
                assert (param['lower'], param['upper']) == (1e52, 1e54)
            elif param['name'] == 'eps_B':
                assert param['lower'] == 1e-3
            elif param['name'] == 'eps_e':
                assert param['lower'] == 1e-2


def test_custom_model_uses_mode_aware_fitter_resolution():
    from fitting.vegas_unified import custom_mcmc
    assert custom_mcmc.RESOLUTIONS is None


def test_plot_products_are_independent_and_only_ratio_is_written(tmp_path, monkeypatch):
    cm = pytest.importorskip('fitting.vegas_unified.custom_mcmc')
    pd = pytest.importorskip('pandas')
    va = pytest.importorskip('VegasAfterglow')
    defs = [va.ParamDef('p', 1.0, 3.0, va.Scale.linear)]
    data = pd.DataFrame({'t_sec': [1.0]})
    warnings = []

    def fail_corner(*args):
        raise RuntimeError('synthetic corner failure')

    def write_ratio(*args, **kwargs):
        Path(args[5]).write_text('ratio', encoding='utf-8')

    monkeypatch.setattr(cm, 'plot_corner', fail_corner)
    monkeypatch.setattr(cm, 'plot_lightcurve_with_ratio', write_ratio)
    monkeypatch.setattr(cm, 'plot_lightcurve',
                        lambda *args, **kwargs: pytest.fail('plain plot must not be generated'))
    cm.save_products(str(tmp_path), np.array([[1.0], [2.0]]), np.array([-2.0, -1.0]),
                     defs, ['p'], data, lambda *args: None, warning_list=warnings)
    assert (tmp_path / 'metrics.txt').exists()
    assert (tmp_path / 'lc_ratio_plot.png').read_text(encoding='utf-8') == 'ratio'
    assert not (tmp_path / 'lc_plot.png').exists()
    assert len(warnings) == 1 and 'synthetic corner failure' in warnings[0]
