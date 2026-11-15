'L1: specphot\'s upload FITS/ECSV branches (P2+, F-76; parsing acceptance T-81). Covered clauses (02b\'s appendix T-81 item by item + F-76\'s original): T-81① the cross-format invariant: the same spectrum uploaded via "the host\'s text grid" / ".ecsv" / ".fits table" ⇒ lam_aa/flux/flux_err point-identical (<1e-12; all three sides null without an error column), n_points identical in all three values, and the three spec_hash strings identical (F-80\' canonical encoding\'s cross-format invariant). Includes the lambda_frame=air variant (air→vacuum conversion in S0, the same batch of numbers on all three sides). T-81②: multiple extensions / multiple columns / a WCS not uniquely determinable ⇒ E-14 naming the extension and columns awaiting specification, with the server never choosing for the user; the user can pass via hdu/col_lambda/col_flux/col_err. T-81③: the two gates take the same values across the three formats: the point count C_MAX_SPECPOINTS and the per-file C_MAX_UPLOAD_BYTES; the request body\'s 32 MB (config.py:45, ST-13) must never be modified to bypass validation. T-81④: astropy available in the running interpreter (M-7) ⇒ module-level import in this file; unavailable ⇒ an explicit ImportError failure at collection, **never skip**. F-76: λ unit conversion always astropy.units (TUNIT um/nm/m → Å; forbidden line 5, no hand-written formulas); a wavelength column without TUNIT ⇒ E-14 (never guessed as Å, V-19\'s same discipline); header-key mapping aligned with the text path\'s header-key set (ra/dec/redshift/time/mjd/lambda_frame/name/instrument, including FITS\'s conventional aliases z→redshift, OBJECT→name). F-79②: the lambda_frame header key takes effect in FITS/ECSV carriers too (air ⇒ converted to vacuum exactly once). All FITS/ECSV are built in memory with astropy into BytesIO ⇒ parsed and recovered; zero disk writes (RO-5). The text path\'s regression lives in test_l1_specphot_reader.py and is unaffected by this branch.'
import base64
import io

import astropy.units as u
import numpy as np
import pytest
from astropy.io import fits
from astropy.table import Table

import wavconvert
from specphot.constants import C_MAX_SPECPOINTS, C_MAX_UPLOAD_BYTES
from specphot.reader import (SpecLoadError, load_upload_ecsv,
                             load_upload_fits, load_upload_text, spec_hash)

REL_TOL = 1e-12   # T-81①'s relative-difference ceiling (the spec's original text)


def _rows(n=12, start=4000.0, step=10.0, err=True):
    rows = [[start + i * step, 1e-15 * (1 + i * 0.01)] for i in range(n)]
    if err:
        rows = [r + [1e-16 * (1 + i * 0.02)] for i, r in enumerate(rows)]
    return rows


def _text_of(rows):
    lines = ['# wavelength_unit: angstrom']
    lines += [' '.join(str(v) for v in r) for r in rows]
    return '\n'.join(lines)


def _fits_of(rows, lam_unit='Angstrom', header=None, name='SPECTRUM'):
    cols = [fits.Column(name='wavelength', format='D', unit=lam_unit,
                        array=np.array([r[0] for r in rows])),
            fits.Column(name='flux', format='D',
                        array=np.array([r[1] for r in rows]))]
    if len(rows[0]) > 2:
        cols.append(fits.Column(name='flux_err', format='D',
                                array=np.array([r[2] for r in rows])))
    hdu = fits.BinTableHDU.from_columns(cols, name=name)
    for k, v in (header or {}).items():
        hdu.header[k] = v
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    return buf.getvalue()


def _ecsv_of(rows, lam_unit='Angstrom', meta=None):
    tab = {'wavelength': np.array([r[0] for r in rows]) * u.Unit(lam_unit),
           'flux': np.array([r[1] for r in rows])}
    if len(rows[0]) > 2:
        tab['flux_err'] = np.array([r[2] for r in rows])
    t = Table(tab)
    t.meta.update(meta or {})
    buf = io.StringIO()
    t.write(buf, format='ascii.ecsv')
    return buf.getvalue()


def _close(a, b):
    return all(abs(x - y) <= REL_TOL * abs(y) for x, y in zip(a, b))


# T-81①: the cross-format invariant (F-80's normalized encoding)

def test_t81_1_cross_format_invariant_three_columns():
    rows = _rows()
    lsf = load_upload_fits(_fits_of(rows))
    lse = load_upload_ecsv(_ecsv_of(rows))
    lst = load_upload_text(_text_of(rows))
    assert lsf['lam_aa'] == lst['lam_aa'] == lse['lam_aa']            # Exactly equal
    assert lsf['flux_flambda_cgs'] == lst['flux_flambda_cgs'] == lse['flux_flambda_cgs']
    assert lsf['flux_err'] == lst['flux_err'] == lse['flux_err']
    assert lsf['read_stats']['n_points'] == lse['read_stats']['n_points'] \
        == lst['read_stats']['n_points']
    # The three spec_hash strings identical — F-80's cross-format invariant; not satisfied means an F-80 implementation defect (no loosened tolerance granted)
    assert lsf['spec_hash'] == lse['spec_hash'] == lst['spec_hash']


def test_t81_1_cross_format_invariant_two_columns_err_all_null():
    rows = _rows(err=False)
    lsf = load_upload_fits(_fits_of(rows))
    lse = load_upload_ecsv(_ecsv_of(rows))
    lst = load_upload_text(_text_of(rows))
    for ls in (lsf, lse, lst):
        assert ls['flux_err'] is None                                 # All three sides null
        assert ls['read_stats']['has_err'] is False
    assert lsf['spec_hash'] == lse['spec_hash'] == lst['spec_hash']


def test_t81_1_cross_format_invariant_with_air_frame():
    'The lambda_frame=air header key takes effect identically across the three carriers; after the air→vacuum conversion still point-by-point/hash consistent (F-79②).'
    hdr = {'LAMBDA_FRAME': 'air'}
    meta = {'lambda_frame': 'air'}
    lsf = load_upload_fits(_fits_of(_rows(), header=hdr))
    lse = load_upload_ecsv(_ecsv_of(_rows(), meta=meta))
    lst = load_upload_text('# lambda_frame: air\n' + _text_of(_rows()))
    assert lsf['lambda_frame_converted'] == 'air_to_vac'
    expect = [wavconvert.air_to_vacuum(r[0]) for r in _rows()]
    assert _close(lsf['lam_aa'], expect)
    assert _close(lse['lam_aa'], expect) and _close(lst['lam_aa'], expect)
    assert lsf['spec_hash'] == lse['spec_hash'] == lst['spec_hash']


def test_f76_header_key_mapping_fits_aliases():
    "The FITS header-key mapping aligns with the text path's header-key set (including the customary aliases z→redshift, OBJECT→name)."
    header = {'RA': 188.7362, 'DEC': -5.1020, 'Z': 0.5, 'MJD': 59000.5,
              'INSTRUMENT': 'XSHOOTER', 'OBJECT': 'NGC-fake-01'}
    ls = load_upload_fits(_fits_of(_rows(), header=header))
    m = ls['meta']
    assert m['ra_deg'] == 188.7362 and m['dec_deg'] == -5.1020
    assert m['z'] == 0.5 and m['mjd'] == 59000.5
    assert m['instrument'] == 'XSHOOTER' and m['name'] == 'NGC-fake-01'
    assert m['m_obs_kind'] == 'timed'
    p = ls['meta_provenance']
    assert p['ra_deg'] == 'file' and p['z'] == 'file' and p['mjd'] == 'file'
    assert p['lambda_frame'] == 'default'                             # Frame undeclared


def test_f76_header_key_mapping_ecsv_meta():
    meta = {'redshift': 0.5, 'ra': 12.5, 'dec': -3.25, 'lambda_frame': 'unknown'}
    ls = load_upload_ecsv(_ecsv_of(_rows(), meta=meta))
    assert ls['meta']['z'] == 0.5 and ls['meta']['ra_deg'] == 12.5
    assert ls['meta']['lambda_frame'] == 'unknown'                    # Unknown frame, not converted
    assert ls['lambda_frame_converted'] is None
    assert ls['meta_provenance']['lambda_frame'] == 'file'


# F-76: λ unit conversion (astropy.units; writing the formulas in-house forbidden)

@pytest.mark.parametrize('unit_str,scale', [('um', 1e-4), ('nm', 1e-1),
                                            ('cm', 1e-8), ('m', 1e-10)])
def test_f76_lambda_unit_converted_to_angstrom(unit_str, scale):
    base = _rows()
    rows = [[r[0] * scale] + r[1:] for r in base]     # The carrier's column values carry that unit
    expect = [u.Unit(unit_str).to(u.angstrom, r[0]) for r in rows]
    assert _close(expect, [r[0] for r in base])                       # The conversion formula self-check
    lsf = load_upload_fits(_fits_of(rows, lam_unit=unit_str))
    assert _close(lsf['lam_aa'], expect)
    lse = load_upload_ecsv(_ecsv_of(rows, lam_unit=unit_str))
    assert _close(lse['lam_aa'], expect)


def test_f76_missing_tunit_is_e14_not_guess():
    'The wavelength column has no TUNIT ⇒ E-14 (no guessing Å; the same discipline as V-19).'
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(_fits_of(_rows(), lam_unit=None))
    assert ei.value.code == 'E-14' and ei.value.reason == 'bad_wavelength_unit'


def test_f76_wavelength_range_applies_after_conversion():
    "V-20's λ validity domain is judged after conversion to Å (the small values in nm are not out of bounds)."
    rows = _rows()                                    # 4000–4110 Å
    ls = load_upload_ecsv(_ecsv_of(rows, lam_unit='nm'))
    assert ls['read_stats']['n_points'] == 12         # 400–411 nm valid after conversion


# T-81②: multiple extensions / multiple columns / WCS not uniquely decidable ⇒ E-14 names them, without choosing on the user's behalf

def test_t81_2_multi_extension_names_candidates_and_rejects():
    hdul = fits.HDUList([fits.PrimaryHDU(),
                         fits.BinTableHDU.from_columns(
                             [fits.Column(name='wavelength', format='D', unit='Angstrom',
                                          array=np.array([r[0] for r in _rows()])),
                              fits.Column(name='flux', format='D',
                                          array=np.array([r[1] for r in _rows()]))],
                             name='OBS'),
                         fits.BinTableHDU.from_columns(
                             [fits.Column(name='wavelength', format='D', unit='Angstrom',
                                          array=np.array([r[0] for r in _rows()])),
                              fits.Column(name='flux', format='D',
                                          array=np.array([r[1] for r in _rows()]))],
                             name='MODEL')])
    buf = io.BytesIO()
    hdul.writeto(buf)
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(buf.getvalue())
    assert ei.value.code == 'E-14' and ei.value.reason == 'ambiguous_hdu'
    # Naming the two candidate extensions and giving the hdu parameter as the user exit
    assert 'OBS' in str(ei.value) and 'MODEL' in str(ei.value) and 'hdu' in str(ei.value)


def test_t81_2_hdu_parameter_resolves_extension():
    rows = _rows()
    h_obs = fits.BinTableHDU.from_columns(
        [fits.Column(name='wavelength', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in rows]) + 1000.0),
         fits.Column(name='flux', format='D', array=np.array([r[1] for r in rows]))],
        name='OBS')
    h_model = fits.BinTableHDU.from_columns(
        [fits.Column(name='wavelength', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in rows])),
         fits.Column(name='flux', format='D', array=np.array([r[1] for r in rows]))],
        name='MODEL')
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), h_obs, h_model]).writeto(buf)
    ls = load_upload_fits(buf.getvalue(), hdu='MODEL')
    assert ls['lam_aa'][0] == 4000.0                                  # The specified one, no choosing on the user's behalf
    ls2 = load_upload_fits(buf.getvalue(), hdu=1)                     # By number also works
    assert ls2['lam_aa'][0] == 5000.0
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(buf.getvalue(), hdu='NOPE')
    assert ei.value.reason == 'bad_hdu' and 'MODEL' in str(ei.value)


def test_t81_2_multi_lambda_column_ambiguous_names_columns():
    rows = _rows()
    hdu = fits.BinTableHDU.from_columns(
        [fits.Column(name='wave_obs', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in rows])),
         fits.Column(name='wave_model', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in rows])),
         fits.Column(name='flux', format='D', array=np.array([r[1] for r in rows]))],
        name='T')
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(buf.getvalue())
    assert ei.value.reason == 'ambiguous_columns'
    assert 'wave_obs' in str(ei.value) and 'wave_model' in str(ei.value)
    assert 'col_lambda' in str(ei.value)                              # The user exit
    # Passing after the user specifies explicitly (no "guessing the best one")
    ls = load_upload_fits(buf.getvalue(), col_lambda='wave_model')
    assert ls['lam_aa'] == [r[0] for r in rows]


def test_t81_2_multi_err_column_ambiguous_and_col_err_resolves():
    rows = _rows()
    hdu = fits.BinTableHDU.from_columns(
        [fits.Column(name='wavelength', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in rows])),
         fits.Column(name='flux', format='D', array=np.array([r[1] for r in rows])),
         fits.Column(name='flux_err', format='D', array=np.array([r[2] for r in rows])),
         fits.Column(name='flux_sigma', format='D',
                     array=np.array([2 * r[2] for r in rows]))],
        name='T')
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(buf.getvalue())
    assert ei.value.reason == 'ambiguous_columns' and 'col_err' in str(ei.value)
    ls = load_upload_fits(buf.getvalue(), col_err='flux_sigma')
    assert ls['flux_err'] == [2 * r[2] for r in rows]


def test_t81_2_missing_flux_column_is_e14():
    rows = _rows()
    hdu = fits.BinTableHDU.from_columns(
        [fits.Column(name='wavelength', format='D', unit='Angstrom',
                     array=np.array([r[0] for r in rows])),
         fits.Column(name='snr_proxy', format='D', array=np.array([r[1] for r in rows]))],
        name='T')
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(buf.getvalue())
    assert ei.value.reason == 'missing_column' and 'wavelength' in str(ei.value)


def test_ecsv_column_role_detection_matches_fits():
    'ECSV and FITS table forms use the same column identification (_resolve_columns).'
    rows = _rows()
    t = Table({'wave': np.array([r[0] for r in rows]) * u.AA,
               'flux': np.array([r[1] for r in rows]),
               'flux_err': np.array([r[2] for r in rows])})
    buf = io.StringIO()
    t.write(buf, format='ascii.ecsv')
    ls = load_upload_ecsv(buf.getvalue())
    assert ls['read_stats']['sigma_method'] == 'column'
    assert ls['flux_err'] == [r[2] for r in rows]


# T-81②: the 1D spectrum form (linear WCS)

def _fits_1d(values, ctype='WAVE', cunit='um', crval=0.4, cdelt=1e-3,
             crpix=1.0, bunit='erg / (cm2 s AA)', drop=()):
    hdu = fits.ImageHDU(np.array(values))
    hdr = hdu.header
    sets = {'CTYPE1': ctype, 'CUNIT1': cunit, 'CRVAL1': crval,
            'CDELT1': cdelt, 'CRPIX1': crpix, 'BUNIT': bunit}
    for k, v in sets.items():
        if k not in drop:
            hdr[k] = v
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    return buf.getvalue()


def test_t81_2_fits_1d_linear_wcs_um_to_angstrom():
    n = 12
    flux = [1e-15 * (1 + i * 0.01) for i in range(n)]
    ls = load_upload_fits(_fits_1d(flux))
    expect = [u.Unit('um').to(u.angstrom, 0.4 + i * 1e-3) for i in range(n)]
    assert _close(ls['lam_aa'], expect)                               # The CRPIX1 pixel basis
    assert ls['meta']['u_fluxes'] == 'erg / (cm2 s AA)'               # BUNIT → flux_unit
    assert ls['meta']['flux_unit_assumed'] is False
    assert ls['flux_err'] is None                                     # The 1D form has no error column


def test_t81_2_fits_1d_nonlinear_wcs_is_e14():
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(_fits_1d([1e-15] * 12, ctype='WAVE-LOG'))
    assert ei.value.code == 'E-14' and ei.value.reason == 'nonlinear_wcs'


def test_t81_2_fits_1d_missing_wcs_is_e14():
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(_fits_1d([1e-15] * 12, drop=('CTYPE1', 'CUNIT1')))
    assert ei.value.code == 'E-14' and ei.value.reason == 'no_lambda_axis'
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(_fits_1d([1e-15] * 12, drop=('CUNIT1',)))
    assert ei.value.reason == 'bad_wavelength_unit'                   # The unit not confirmable — no guessing


# T-81③: the two gates taking effect with the same values across the three formats + ST-13's request-body gate

def test_t81_3_points_gate_same_value_fits():
    n = C_MAX_SPECPOINTS + 1
    lam = np.array([4000.0 + i for i in range(n)])
    hdu = fits.BinTableHDU.from_columns(
        [fits.Column(name='wavelength', format='D', unit='Angstrom', array=lam),
         fits.Column(name='flux', format='D', unit='erg / (cm2 s AA)',
                     array=np.full(n, 1e-15))], name='T')
    buf = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(buf)
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(buf.getvalue())
    assert ei.value.code == 'E-07' and ei.value.reason == 'too_many_points'


def test_t81_3_bytes_gate_same_value_fits_and_ecsv():
    big_fits = b'SIMPLE' + b'\x00' * C_MAX_UPLOAD_BYTES               # Over by 1 B
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(big_fits)
    assert ei.value.code == 'E-07' and ei.value.reason == 'body_too_big'
    big_ecsv = '# %ECSV 1.0\n# ' + 'x' * C_MAX_UPLOAD_BYTES           # The gate sits before parsing
    with pytest.raises(SpecLoadError) as ei:
        load_upload_ecsv(big_ecsv)
    assert ei.value.code == 'E-07' and ei.value.reason == 'body_too_big'


def test_t81_3_body_limit_32mb_unchanged():
    'ST-13: the request-body 32 MB cap (config.py:45) must not be modified to bypass validation.'
    from config import MAX_CONTENT_LENGTH
    assert MAX_CONTENT_LENGTH == 32 * 1024 * 1024


def test_f76_too_few_points_e14_fits_ecsv():
    rows = _rows(9)                                                   # < C_MIN_UPLOAD_POINTS
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(_fits_of(rows))
    assert ei.value.code == 'E-14' and ei.value.reason == 'too_few_points'
    with pytest.raises(SpecLoadError) as ei:
        load_upload_ecsv(_ecsv_of(rows))
    assert ei.value.reason == 'too_few_points'


def test_f76_bad_fits_bytes_is_e14():
    with pytest.raises(SpecLoadError) as ei:
        load_upload_fits(b'SIMPLE' + b'\xff' * 2880)
    assert ei.value.code == 'E-14' and ei.value.reason == 'bad_fits'
    with pytest.raises(SpecLoadError) as ei:
        load_upload_ecsv('# %ECSV 1.0\n@@@ not a table @@@')
    assert ei.value.reason == 'bad_ecsv'


def test_f76_spec_hash_uses_canonical_arrays():
    'The spec_hash input is the normalized array, not the raw carrier (the mechanism-side assertion of T-81①).'
    rows = _rows()
    assert load_upload_fits(_fits_of(rows))['spec_hash'] \
        == spec_hash([r[0] for r in rows], [r[1] for r in rows])
