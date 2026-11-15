#!/usr/bin/env python3
"SN/TDE light-curve derived-quantity computation (the params data layer's P3): - Target sources: transients whose tags contain 'sn' or 'tde'. - Compute 4 quantities from this catalog's lightcurves, writing into extra_data.params (src='computed:lc'): m_b_peak — the absolute B-magnitude peak = the peak AB magnitude − the distance modulus (extinction already corrected within the magnitude convention); dm15_b — the magnitude 15 rest-frame days after peak − the peak magnitude (linear interpolation, with the spanning points ≤10 rest-frame days apart); color_bv — the peak-phase (±5 rest-frame days) B−V color (the AB system); delta_l40 (tde only) — ΔL40 = log10(L_40d/L_peak) ≈ −0.4·Δm, averaged over bands for multi-band sources. - The magnitude convention (one of two, decided as scheme A, see below): uniformly use the **post-Galactic-extinction AB magnitude** — rows with mag_gextcor (gext_corr=true, a product of extinction.py's pipeline: AB + CSFD/P92 correction) use it directly; rows without a corrected column are computed on the fly under the same convention: obs_mag → Vega→AB (filters.vega2ab) → subtract A_λ = filters.gext_coeff × transients.gext_ebv (computed on the fly from the wavelength when gext_coeff is missing). So M = m_corr − DM suffices, without subtracting A_B again (scheme B's R_B≈4.1 is not adopted: the selected band is not necessarily B, and using that band's own P92 coefficient matches the site-wide pipeline convention). - The distance modulus: prefer the gext_distmod cache; when NULL, self-compute with ΛCDM (H0=70, Ωm=0.3), re-marking that source's src as 'computed:lc:dm-lcdm' to distinguish. - Rest-frame B/V mapped to observed bands: pick the filters.wavelength entry closest to 4400/5500×(1+z), with a ±15% tolerance; sources without a reliable redshift (NULL/≤0/phot_z/upperlimit) are skipped. - Only these 4 keys are written, idempotent and re-runnable; params_computed's date updates on write. Usage: python3 derive_lc_params.py # dry-run, printing statistics only; python3 derive_lc_params.py --apply # write to the database"
import math
import os
import sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import get_session
from models import Transient, Lightcurve
from extinction import obs_mag, filter_meta, dust_coeff

# The rest-frame standard wavelengths (Å) and the observed-band selection tolerance
REST_B_A = 4400.0
REST_V_A = 5500.0
BAND_TOL = 0.15            # ±15%
INTERP_MAX_SPAN_REST = 10.0   # dm15/delta_l40's maximum point span before/after interpolation (rest-frame days)
COLOR_WINDOW_REST = 5.0       # color_bv's peak-phase window (rest-frame days)

TARGET_TAGS = ('sn', 'tde')
PARAM_KEYS = ('m_b_peak', 'dm15_b', 'color_bv', 'delta_l40')


def lcdm_distmod(z):
    'Standard ΛCDM (H0=70, Ωm=0.3) distance modulus; the fallback when the gext_distmod cache is missing'
    from astropy.cosmology import FlatLambdaCDM
    return float(FlatLambdaCDM(H0=70, Om0=0.3).distmod(z).value)


def select_band(bands_wl, target_a, tol=BAND_TOL):
    'From {band: wavelength}, pick the band whose wavelength is closest to target_a and within ±tol'
    best = None
    for band, wl in bands_wl.items():
        if wl is None or wl <= 0:
            continue
        if abs(wl - target_a) / target_a <= tol:
            if best is None or abs(wl - target_a) < abs(best[1] - target_a):
                best = (band, wl)
    return best


def corr_mag_rows(rows, fmeta, ebv):
    "Light-curve rows → [(mjd, mag_ab_corr, err)] (AB magnitudes after Galactic extinction correction, sorted by mjd). Prefer the row's existing mag_gextcor (a pipeline product, not corrected again); otherwise compute on the fly under the same convention (obs_mag → Vega→AB → subtract A_λ)."
    out = []
    for lc in rows:
        if lc.upperlimit or lc.discard or lc.mjd is None:
            continue
        if lc.gext_corr and lc.mag_gextcor is not None:
            out.append((lc.mjd, lc.mag_gextcor, lc.mag_gextcor_err))
            continue
        om = obs_mag(lc)
        if om is None:
            continue
        mag, err = om
        meta = fmeta.get(lc.band) or {}
        if (lc.mag_system or '').strip().lower() == 'vega':
            mag += meta.get('vega2ab') or 0.0
        if ebv:
            coeff = meta.get('gext_coeff')
            if coeff is None:
                coeff = dust_coeff(meta.get('wavelength'))
            if coeff:
                mag -= coeff * ebv
        out.append((lc.mjd, mag, err))
    out.sort(key=lambda p: p[0])
    return out


def interp_mag(points, mjd_t, max_span_rest, one_plus_z):
    "Linearly interpolate the magnitude at mjd_t: take the nearest points on either side; return None when the span (rest-frame days) exceeds the limit. The error is linearly interpolated with the same weights (approximate); err=None when either side's error is missing."
    before = [p for p in points if p[0] <= mjd_t]
    after = [p for p in points if p[0] >= mjd_t]
    if not before or not after:
        return None
    p0, p1 = before[-1], after[0]
    span_rest = (p1[0] - p0[0]) / one_plus_z
    if span_rest > max_span_rest:
        return None
    if p1[0] == p0[0]:
        return p0[1], p0[2]
    w = (mjd_t - p0[0]) / (p1[0] - p0[0])
    mag = p0[1] + w * (p1[1] - p0[1])
    err = None
    if p0[2] is not None and p1[2] is not None:
        err = p0[2] + w * (p1[2] - p0[2])
    return mag, err


def compute_source(t, lc_rows, fmeta):
    "Compute a single source's 4 derived quantities. Returns (params, skips, detail): params={key:{v,err,src}}; skips=[reasons]; detail=sampled explanations."
    params = {}
    skips = []
    detail = {'bands': {}, 'notes': []}

    z = t.redshift
    if (z is None or z <= 0
            or (t.redshift_type or '') in ('phot_z', 'upperlimit')):
        return params, ['no_redshift'], detail
    opz = 1.0 + z

    # That source's bands with data → wavelengths
    bands_wl = {}
    for lc in lc_rows:
        if lc.band not in bands_wl:
            meta = fmeta.get(lc.band) or {}
            bands_wl[lc.band] = meta.get('wavelength')

    sel_b = select_band(bands_wl, REST_B_A * opz)
    if sel_b is None:
        return params, ['no_band_b'], detail
    band_b, wl_b = sel_b
    detail['bands']['B'] = f"{band_b} ({wl_b:.0f} Å vs target {REST_B_A * opz:.0f} Å)"

    rows_b = corr_mag_rows([lc for lc in lc_rows if lc.band == band_b],
                           fmeta, t.gext_ebv)
    if not rows_b:
        return params, ['no_detection_b'], detail

    # The peak = the minimum magnitude
    pk = min(rows_b, key=lambda p: p[1])
    t_pk, m_pk, e_pk = pk

    # The distance modulus
    dm_src = 'computed:lc'
    dm = t.gext_distmod
    if dm is None:
        dm = lcdm_distmod(z)
        dm_src = 'computed:lc:dm-lcdm'
    detail['dm'] = f'{dm:.3f} ({"gext_distmod" if dm_src == "computed:lc" else 'ΛCDM self-computed'})'
    detail['peak'] = (f"{band_b} peak m={m_pk:.3f}±{e_pk:.3f}" if e_pk is not None else
                      f"{band_b} peak m={m_pk:.3f} (no uncertainty)") + f' @ MJD {t_pk:.2f}'

    # 1) m_b_peak (the magnitude is already the post-Galactic-extinction AB, so M = m − DM)
    params['m_b_peak'] = {'v': m_pk - dm, 'err': e_pk, 'src': dm_src}

    # 2) dm15_b: 15 rest-frame days after peak (15×(1+z) observer-frame days)
    t15 = t_pk + 15.0 * opz
    r15 = interp_mag(rows_b, t15, INTERP_MAX_SPAN_REST, opz)
    if r15 is None:
        skips.append('dm15_no_bracket')
    else:
        m15, e15 = r15
        err = None
        if e_pk is not None and e15 is not None:
            err = math.hypot(e_pk, e15)
        params['dm15_b'] = {'v': m15 - m_pk, 'err': err, 'src': 'computed:lc'}
        detail['dm15'] = f'm(15d)={m15:.3f} → Δm15={m15 - m_pk:.3f}'

    # 3) color_bv: B−V at peak (V interpolated/taken as nearest within ±5 rest-frame days)
    sel_v = select_band(bands_wl, REST_V_A * opz)
    if sel_v is None:
        skips.append('color_no_band_v')
    else:
        band_v, wl_v = sel_v
        detail['bands']['V'] = f"{band_v} ({wl_v:.0f} Å vs target {REST_V_A * opz:.0f} Å)"
        rows_v = corr_mag_rows([lc for lc in lc_rows if lc.band == band_v],
                               fmeta, t.gext_ebv)
        win = COLOR_WINDOW_REST * opz
        near = [p for p in rows_v if abs(p[0] - t_pk) <= win]
        if not near:
            skips.append('color_no_v_at_peak')
        else:
            # Interpolate when the window allows, otherwise take the nearest point
            rv = interp_mag(near, t_pk, COLOR_WINDOW_REST * 2, opz)
            if rv is None:
                rv = min(near, key=lambda p: abs(p[0] - t_pk))[1:]
            m_v, e_v = rv
            err = None
            if e_pk is not None and e_v is not None:
                err = math.hypot(e_pk, e_v)
            params['color_bv'] = {'v': m_pk - m_v, 'err': err, 'src': 'computed:lc'}
            detail['color'] = f'V={m_v:.3f} → B−V={m_pk - m_v:.3f}'

    # 4) delta_l40 (TDE only): the average of each band's ΔlogL ≈ −0.4·Δm(peak → 40 rest-frame days)
    if 'tde' in (t.tags or []):
        t40 = t_pk + 40.0 * opz
        dl40s, dl40_errs, used = [], [], []
        for band in sorted(bands_wl):
            if bands_wl[band] is None:
                continue
            rows = corr_mag_rows([lc for lc in lc_rows if lc.band == band],
                                 fmeta, t.gext_ebv)
            if len(rows) < 2:
                continue
            r40 = interp_mag(rows, t40, INTERP_MAX_SPAN_REST, opz)
            if r40 is None:
                continue
            m_pk_b = min(rows, key=lambda p: p[1])[1]
            dl40s.append(-0.4 * (r40[0] - m_pk_b))
            if r40[1] is not None:
                dl40_errs.append(0.4 * r40[1])
            used.append(band)
        if not dl40s:
            skips.append('l40_no_post40')
        else:
            v = sum(dl40s) / len(dl40s)
            err = (sum(dl40_errs) / len(dl40_errs)) if dl40_errs else None
            params['delta_l40'] = {'v': v, 'err': err, 'src': 'computed:lc'}
            detail['l40'] = (f"ΔL40={v:.3f} ({len(dl40s)}-band average: {','.join(used)})")

    return params, skips, detail


def main():
    apply = '--apply' in sys.argv
    sess = get_session()
    fmeta = filter_meta(sess)

    transients = [t for t in sess.query(Transient).all()
                  if set(t.tags or []) & set(TARGET_TAGS)]

    cov = defaultdict(int)
    skip_dist = defaultdict(int)
    n_no_params = 0
    params_map = {}
    samples = []
    for t in transients:
        rows = sess.query(Lightcurve).filter(Lightcurve.transient_id == t.id).all()
        params, skips, detail = compute_source(t, rows, fmeta)
        for s in skips:
            skip_dist[s] += 1
        if not params:
            n_no_params += 1
            continue
        params_map[t.id] = params
        for key in params:
            cov[key] += 1
        if len(params) >= 2:
            samples.append((t.id, t.tags, t.redshift, params, detail))
    # Sampling prefers tde sources carrying delta_l40, topped up to 3 in order
    samples.sort(key=lambda s: 0 if 'delta_l40' in s[3] else 1)
    samples = samples[:3]

    print(f"Target source count (tags containing sn/tde): {len(transients)}")
    print(f"Sources with at least one quantity computed: {len(params_map)}; no computable quantity: {n_no_params}")
    print('Per-quantity coverage:')
    for key in PARAM_KEYS:
        print(f'  {key:12s} {cov.get(key, 0)}')
    print('Skip-reason distribution:')
    for s, n in sorted(skip_dist.items(), key=lambda kv: -kv[1]):
        print(f'  {s:20s} {n}')

    print('Sample computation chains (3 sources):')
    for tid, tags, z, params, detail in samples:
        print(f'  {tid} tags={tags} z={z}')
        for k, v in detail.get('bands', {}).items():
            print(f"Band {k}: {v}")
        if 'dm' in detail:
            print(f"Distance modulus: {detail['dm']}")
        if 'peak' in detail:
            print(f"    {detail['peak']}")
        for k in ('dm15', 'color', 'l40'):
            if k in detail:
                print(f"    {detail[k]}")
        for key in PARAM_KEYS:
            if key in params:
                p = params[key]
                e = f"{p['err']:.4f}" if p['err'] is not None else 'null'
                print(f"    → {key} = {p['v']:.4f} ± {e} (src={p['src']})")

    if not apply:
        print('(dry-run, nothing written to the database. Add --apply to execute)')
        sess.close()
        return

    today = date.today().isoformat()
    for t in transients:
        if t.id not in params_map:
            continue
        ed = dict(t.extra_data or {})
        p = dict(ed.get('params') or {})
        p.update(params_map[t.id])   # Only the 4 keys this script owns are touched
        ed['params'] = p
        ed['params_computed'] = today
        t.extra_data = ed
    sess.commit()
    sess.close()
    print(f"Written to the database: extra_data.params for {len(params_map)} sources (params_computed={today})")


if __name__ == '__main__':
    main()
