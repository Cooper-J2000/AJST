"The prospector host-galaxy fitting executor (parallel to runner.py's pcigale executor). run(job_id, config, log, workdir=None, filters=None): 1. config['photometry'] ([{band, mag, mag_err, mag_sys, source}]) → the maggies observation table (maggies = mJy / 3.631e6; 1 maggie = 3631 Jy). 2. FilterDef.extra_data['transmission'] (wl[Å]/tr peak-normalized) → the sedpy Filter list; bands without curves are treated as unusable and skipped. 3. The TemplateLibrary['parametric_sfh'] (delayed-tau: mass/tage/tau/logzsol/dust2) combined model, with nebular / dust_emission / IGM absorption enabled by the use_nebular / use_duste / use_igm switches; prior ranges overridden by config['priors']. 4. dynesty (default) or emcee sampling. 5. Write result.json / results.txt / sed.png / corner.png; run.log is maintained by the jobs layer. config = {'mode': 'fixed'|'photoz', 'redshift': float|None, # required in fixed mode 'z_min': .., 'z_max': .., # required in photoz mode (zred free, TopHat prior) 'photometry': [{band, mag, mag_err, mag_sys, source, gext_corr?}], 'use_nebular': bool, 'use_duste': bool, 'use_igm': bool (default True), 'sampler': 'dynesty'|'emcee', 'dynesty': {'nlive': int}, # default 100, cap 500 (validated in routes) 'emcee': {'nwalkers': int, 'niter': int, 'nburn': int}, 'priors': {'mass': [lo, hi], 'tage': [lo, hi], 'tau': [lo, hi], 'dust2': [lo, hi], 'logzsol': [lo, hi]}} # mass in M☉ (a LogUniform prior); tage/tau in Gyr; # dust2 is the 5500Å V-band optical depth; logzsol is log10(Z/Z☉). prospect/sedpy/fsps are imported lazily inside run(): missing packages make the job report a clear Chinese error without affecting service startup (the burst_advocate environment has astro-prospector 1.4.1 etc. installed)."
import json
import math
import os

import numpy as np

from app import get_session
from models import FilterDef
from hostfit.runner import _apply_gext_correction, _mag_to_mjy

# FSPS data directory resolution priority: SPS_HOME already set > AJST_SPS_HOME > the ~/local/fsps convention location
# (mirroring runner.py's pcigale binary resolution; set the environment variable when changing machines as needed).
# Must be set before importing prospect/fsps, hence at module level.
os.environ.setdefault('SPS_HOME',
                      os.environ.get('AJST_SPS_HOME')
                      or os.path.expanduser('~/local/fsps'))

_MJY_PER_MAGGIE = 3.631e6   # 1 maggie = 3631 Jy
_GYR_PER_YR = 1e9
_AV_PER_DUST2 = 1.086       # dust2 is the 5500Å V-band optical depth; Av = 1.086 × dust2
_POSTERIOR_DERIVED_MAX = 200  # The posterior subsample cap for derived quantities
_CORNER_SAMPLE_MAX = 5000     # The corner plot's sampling cap

_DEFAULT_PRIORS = {
    'mass': [1e8, 1e12],
    'tage': [0.05, 13.0],
    'tau': [0.1, 30.0],
    'dust2': [0.0, 2.0],
    'logzsol': [-2.0, 0.19],
}


def _import_prospector():
    'Lazily import the prospector dependency stack; missing packages raise a clear Chinese error.'
    try:
        from prospect.models.templates import TemplateLibrary
        from prospect.models.sedmodel import SpecModel
        from prospect.models import priors
        from prospect.sources.galaxy_basis import CSPSpecBasis
        from prospect.fitting import fit_model
        from prospect.utils.obsutils import fix_obs
        from sedpy.observate import Filter as SedpyFilter
    except ImportError as e:
        raise RuntimeError(
            f"The prospector fitting environment is missing (requires astro-prospector / astro-sedpy / python-fsps / dynesty / emcee, with SPS_HOME set to the FSPS data directory; on this machine this corresponds to the burst_advocate conda environment): {e}")
    return {'TemplateLibrary': TemplateLibrary, 'SpecModel': SpecModel,
            'priors': priors, 'CSPSpecBasis': CSPSpecBasis,
            'fit_model': fit_model, 'fix_obs': fix_obs,
            'SedpyFilter': SedpyFilter}


# Photometry → prospector obs

def build_obs(config, filters):
    "Photometric point list → prospector obs dict. filters: {band_id: FilterDef}. Returns (obs, points, warnings). obs: {'filters': [sedpy Filter], 'maggies', 'maggies_unc', 'phot_mask', 'wavelength': None, 'spectrum': None} (before fix_obs). points: [{band, wave_nm, f_mjy, ferr_mjy}] (successfully converted, for the SED plot). Raises ValueError when no usable points."
    SedpyFilter = _import_prospector()['SedpyFilter']
    warnings = []
    points = []
    sed_filters = []
    seen = set()
    for p in config.get('photometry') or []:
        band = p.get('band')
        if p.get('upperlimit'):
            warnings.append(f"Band {band}: upper-limit point does not participate in the fit; skipped")
            continue
        filt = filters.get(band)
        curve = ((filt.extra_data or {}).get('transmission')
                 if filt is not None else None) or {}
        wl, tr = curve.get('wl'), curve.get('tr')
        if not wl or not tr:
            warnings.append(f"Band {band}: no transmission curve in the filters table; skipped")
            continue
        if band in seen:
            warnings.append(f"Band {band}: duplicated; only the first point is used")
            continue
        conv = _mag_to_mjy(p, filt, warnings)
        if conv is None:
            continue
        f_mjy, ferr_mjy = conv
        lam = getattr(filt, 'wavelength', None)
        points.append({'band': band,
                       'wave_nm': (lam / 10.0) if lam else None,
                       'f_mjy': f_mjy, 'ferr_mjy': ferr_mjy})
        # sedpy Filters can be constructed directly from (wavelength[Å], transmission) arrays
        sed_filters.append(SedpyFilter(
            kname=f'ajst_{band}',
            data=(np.asarray(wl, dtype=float), np.asarray(tr, dtype=float))))
        seen.add(band)
    if not points:
        raise ValueError('No usable photometric points (all missing transmission curves or not convertible)')
    obs = {'filters': sed_filters,
           'maggies': np.array([pt['f_mjy'] for pt in points]) / _MJY_PER_MAGGIE,
           'maggies_unc': np.array([pt['ferr_mjy'] for pt in points]) / _MJY_PER_MAGGIE,
           'phot_mask': np.ones(len(points), dtype=bool),
           'wavelength': None,
           'spectrum': None}
    return obs, points, warnings


# Model

def _prior_pair(config, name):
    pr = (config.get('priors') or {}).get(name)
    if pr:
        return float(pr[0]), float(pr[1])
    lo, hi = _DEFAULT_PRIORS[name]
    return float(lo), float(hi)


def build_model(config):
    'Assemble the prospector model (delayed-tau parametric_sfh + optional components). Returns a SpecModel. Free parameters: mass, tage, tau, logzsol, dust2 (photoz mode adds zred).'
    lib = _import_prospector()
    TemplateLibrary, priors, SpecModel = (lib['TemplateLibrary'],
                                          lib['priors'], lib['SpecModel'])
    mp = TemplateLibrary['parametric_sfh']

    # Prior overrides (mass/tau use LogUniform — uniform in log space, matching the "LogMass" semantics;
    # tage/dust2/logzsol use TopHat)
    lo, hi = _prior_pair(config, 'mass')
    mp['mass']['prior'] = priors.LogUniform(mini=lo, maxi=hi)
    mp['mass']['init'] = math.sqrt(lo * hi)
    lo, hi = _prior_pair(config, 'tau')
    mp['tau']['prior'] = priors.LogUniform(mini=lo, maxi=hi)
    mp['tau']['init'] = math.sqrt(lo * hi)
    lo, hi = _prior_pair(config, 'tage')
    mp['tage']['prior'] = priors.TopHat(mini=lo, maxi=hi)
    mp['tage']['init'] = 0.5 * (lo + hi)
    lo, hi = _prior_pair(config, 'dust2')
    mp['dust2']['prior'] = priors.TopHat(mini=lo, maxi=hi)
    mp['dust2']['init'] = 0.5 * (lo + hi)
    lo, hi = _prior_pair(config, 'logzsol')
    mp['logzsol']['prior'] = priors.TopHat(mini=lo, maxi=hi)
    mp['logzsol']['init'] = 0.5 * (lo + hi)

    mode = config.get('mode', 'fixed')
    if mode == 'photoz':
        z_min, z_max = float(config['z_min']), float(config['z_max'])
        mp['zred']['isfree'] = True
        mp['zred']['init'] = 0.5 * (z_min + z_max)
        # The distance follows prospector's default cosmology: with zred free, sedmodel.flux_norm
        # uses cosmo.luminosity_distance(zred) (WMAP9), no lumdist parameter needed
        mp['zred']['prior'] = priors.TopHat(mini=z_min, maxi=z_max)
    else:
        mp['zred']['isfree'] = False
        mp['zred']['init'] = float(config['redshift'])

    if config.get('use_nebular'):
        mp.update(TemplateLibrary['nebular'])
    if config.get('use_duste'):
        mp.update(TemplateLibrary['dust_emission'])
    # IGM absorption (an FSPS parameter, Madau 1995, on by default)
    mp['add_igm_absorption'] = {'N': 1, 'isfree': False,
                                'init': bool(config.get('use_igm', True))}
    return SpecModel(mp)


# Sampling result extraction

def _samples_from_output(output, sampler_kind, model):
    'fit_model output → (samples[ns, ndim], logprob[ns], sampling time s)'
    sresult, ts = output['sampling']
    if sresult is None:
        raise RuntimeError('Sampling did not run (fit_model returned no sampling results)')
    if sampler_kind == 'dynesty':
        from dynesty.utils import resample_equal
        weights = np.exp(sresult['logwt'] - sresult['logz'][-1])
        samples = resample_equal(sresult['samples'], weights)
        logprob = np.asarray(sresult['logl'])
        raw = np.asarray(sresult['samples'])
        # best uses the maximum-likelihood point on the raw chain (resample loses the correspondence)
        return samples, raw, logprob, ts
    # emcee: the production chain (burn-in already discarded by prospector's flow)
    chain = sresult.get_chain(flat=True)
    logprob = sresult.get_log_prob(flat=True)
    return chain, chain, np.asarray(logprob), ts


def _scalar(v):
    'model.params values (np.atleast_1d arrays) → scalar floats.'
    return float(np.atleast_1d(v).ravel()[0])


def _delayed_tau_sfr(mass_formed, tage, tau):
    'Delayed-tau analytic SFR(tage) = M × (tage/τ²) e^(−tage/τ) [M☉/yr]; M is the formed mass, tage/τ in Gyr.'
    if tau <= 0:
        return 0.0
    return mass_formed * (tage / tau**2) * math.exp(-tage / tau) / _GYR_PER_YR


def _derived_at_theta(model, sps, theta, compute_mfrac=False):
    'Single-point posterior derived quantities. With compute_mfrac=True, call sps once for the surviving mass fraction (mfrac = sps surviving mass / formed mass, from the third return value of get_galaxy_spectrum).'
    model.set_parameters(theta)
    p = model.params
    mass_formed = float(np.sum(p['mass']))
    tage = _scalar(p['tage'])
    tau = _scalar(p['tau'])
    d = {'mass_formed': mass_formed,
         'sfr': _delayed_tau_sfr(mass_formed, tage, tau),
         'Av': _scalar(p['dust2']) * _AV_PER_DUST2,
         'tage': tage}
    if compute_mfrac:
        _wave, _spec, mfrac = sps.get_galaxy_spectrum(**p)
        d['m_star'] = mass_formed * float(np.squeeze(mfrac))
    return d


def _free_param_dict(model, theta):
    'theta vector → {自由参数名: 值} (scalars).'
    out = {}
    for name, sl in model.theta_index.items():
        v = np.atleast_1d(theta[sl])
        out[name] = float(v[0]) if v.size == 1 else [float(x) for x in v]
    return out


# Plotting

def plot_sed(model, obs, points, out_png):
    'Best-model SED (log-log, observed points with error bars, style aligned with runner.py plot_sed). The model curve uses the rest-frame spectrum cached after predict(): model._wave (Å, rest frame) × (1+zred) → observed wavelength, model._norm_spec (maggies, flux-normalized) → mJy.'
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    zred = _scalar(model.params.get('zred', 0))
    wave_nm = np.asarray(model._wave) * (1.0 + zred) / 10.0
    fnu_mjy = np.asarray(model._norm_spec) * _MJY_PER_MAGGIE

    fig, ax = plt.subplots(figsize=(7, 5))
    m = fnu_mjy > 0
    if not m.any():
        plt.close(fig)
        raise ValueError('best model fluxes are all <= 0; cannot plot')
    ax.plot(wave_nm[m], fnu_mjy[m], '-', color='0.3', lw=1.2,
            label='prospector best model')
    xs = [pt['wave_nm'] for pt in points if pt['wave_nm']]
    if xs:
        ax.set_xlim(min(min(xs), wave_nm[m].min()) * 0.5,
                    max(max(xs), wave_nm[m].max()) * 2.0)
    for pt in points:
        if pt['wave_nm']:
            ax.errorbar(pt['wave_nm'], pt['f_mjy'], yerr=pt['ferr_mjy'],
                        fmt='o', ms=6, capsize=3, label=pt['band'])
    ax.set_xscale('log')
    ax.set_yscale('log')
    ax.set_xlabel('wavelength [nm]')
    ax.set_ylabel(r'$F_\nu$ [mJy]')
    ax.title.set_text('Host galaxy SED (prospector)')
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(out_png, dpi=120)
    plt.close(fig)


def plot_corner(samples, labels, out_png):
    'Posterior corner plot (corner package; randomly thinned when the sample count exceeds the cap).'
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import corner

    if len(samples) > _CORNER_SAMPLE_MAX:
        idx = np.random.default_rng(42).choice(len(samples),
                                               _CORNER_SAMPLE_MAX,
                                               replace=False)
        samples = samples[idx]
    fig = corner.corner(samples, labels=labels, show_titles=True,
                        title_fmt='.3g', quantiles=[0.16, 0.5, 0.84])
    fig.savefig(out_png, dpi=120)
    plt.close(fig)


# The text summary

def _write_results_txt(path, params, chi2, chi2_reduced, n_data, sampler_kind,
                       config):
    lines = ['# AJST hostfit — prospector 拟合结果摘要', '']
    lines.append(f'sampler      = {sampler_kind}')
    lines.append(f'mode         = {config.get("mode", "fixed")}')
    lines.append(f'use_nebular  = {bool(config.get("use_nebular"))}')
    lines.append(f'use_duste    = {bool(config.get("use_duste"))}')
    lines.append(f'use_igm      = {bool(config.get("use_igm", True))}')
    lines.append(f'chi2         = {chi2:.6g}  (n_data={n_data})')
    lines.append(f'reduced_chi2 = {chi2_reduced:.6g}')
    lines.append('')
    lines.append(f'{"param":<14} {"best":>14} {"bayes(median)":>16} {"+/-1sigma":>14}')
    names = sorted(set(params['best']) | set(params['bayes']))
    for n in names:
        best = params['best'].get(n)
        bayes = params['bayes'].get(n)
        err = params['bayes_err'].get(n)
        lines.append(f'{n:<14} {best if best is not None else "-":>14} '
                     f'{bayes if bayes is not None else "-":>16} '
                     f'{err if err is not None else "-":>14}')
    lines.append('')
    lines.append('# 备注: mass/mass_formed/m_star 单位 M☉; sfr 单位 M☉/yr; '
                 'tage/tau 单位 Gyr; dust2 为 5500Å V 带光学深度, '
                 'Av = 1.086 × dust2 [mag]; logzsol = log10(Z/Z☉)')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


# The main entry

def run(job_id, config, log, workdir=None, filters=None):
    "Run one prospector fit. Returns {'params', 'chi2', 'warnings'}. workdir/filters are fetched by default (the jobs layer passes workdir explicitly; when filters is None, query the database)."
    lib = _import_prospector()

    if workdir is None:
        from hostfit.jobs import job_dir
        from models import FittingResult
        sess = get_session()
        try:
            row = sess.get(FittingResult, job_id)
            transient_id = row.transient_id
        finally:
            sess.close()
        workdir = job_dir(transient_id, job_id)
    os.makedirs(workdir, exist_ok=True)

    if filters is None:
        sess = get_session()
        try:
            filters = {f.id: f for f in sess.query(FilterDef).all()}
        finally:
            sess.close()

    # 1. The observation table (apply Galactic extinction correction first to photometry rows with gext_corr not true)
    config = _apply_gext_correction(job_id, config, log)
    obs, points, warnings = build_obs(config, filters)
    for w in warnings:
        log('警告: ' + w)
    log(f"Observation table: {len(points)} bands: {[pt['band'] for pt in points]}")
    obs = lib['fix_obs'](obs)

    # 2. The model + SPS
    model = build_model(config)
    log('自由参数: ' + ', '.join(model.free_params))
    sps = lib['CSPSpecBasis'](zcontinuous=1)
    log(f"FSPS data directory SPS_HOME={os.environ.get('SPS_HOME')}")

    # 3. Sampling
    sampler_kind = config.get('sampler') or 'dynesty'
    if sampler_kind == 'emcee':
        emcee_cfg = config.get('emcee') or {}
        nwalkers = int(emcee_cfg.get('nwalkers') or 32)
        niter = int(emcee_cfg.get('niter') or 3000)
        nburn = int(emcee_cfg.get('nburn') or 500)
        log(f"Starting emcee sampling: nwalkers={nwalkers}, nburn={nburn}, niter={niter}")
        output = lib['fit_model'](obs, model, sps, emcee=True, dynesty=False,
                                  nwalkers=nwalkers, nburn=[nburn], niter=niter,
                                  progress=False)
    else:
        dyn_cfg = config.get('dynesty') or {}
        nlive = int(dyn_cfg.get('nlive') or 100)
        log(f"Starting dynesty sampling: nlive={nlive}")
        output = lib['fit_model'](obs, model, sps, dynesty=True,
                                  nested_nlive_init=nlive,
                                  nested_nlive_batch=nlive,
                                  nested_dlogz_init=0.1,
                                  # The default 10000 would drag the dynamic-batch stage past 10 minutes;
                                  # 1000 effective samples are already enough for posterior medians/1σ
                                  nested_target_n_effective=1000,
                                  print_progress=False)
    samples, raw_samples, logprob, ts = _samples_from_output(
        output, sampler_kind, model)
    log(f"Sampling finished, elapsed {ts:.1f}s, {len(samples)} posterior samples")

    labels = model.theta_labels()
    n_free = len(labels)

    # 4. best (maximum likelihood) + bayes (posterior median ± 1σ)
    i_best = int(np.argmax(logprob))
    theta_best = np.asarray(raw_samples[i_best])
    best = _free_param_dict(model, theta_best)
    bayes, bayes_err = {}, {}
    for j, name in enumerate(labels):
        col = samples[:, j]
        q16, q50, q84 = np.percentile(col, [16, 50, 84])
        bayes[name] = float(q50)
        bayes_err[name] = float(0.5 * (q84 - q16))

    # 5. Derived quantities: computed per item at the best point + posterior subsamples (≤200 draws), then median/1σ
    best.update(_derived_at_theta(model, sps, theta_best, compute_mfrac=True))
    n_sub = min(len(samples), _POSTERIOR_DERIVED_MAX)
    idx = np.random.default_rng(42).choice(len(samples), n_sub, replace=False)
    derived_draws = {'mass_formed': [], 'm_star': [], 'sfr': [], 'Av': [],
                     'tage': []}
    for i in idx:
        d = _derived_at_theta(model, sps, np.asarray(samples[i]),
                              compute_mfrac=True)
        for k in derived_draws:
            derived_draws[k].append(d[k])
    for k, vals in derived_draws.items():
        q16, q50, q84 = np.percentile(vals, [16, 50, 84])
        bayes[k] = float(q50)
        bayes_err[k] = float(0.5 * (q84 - q16))

    # The redshift output key is uniformly redshift (zred is free in photoz mode)
    if config.get('mode') == 'photoz':
        best['redshift'] = best.pop('zred')
        bayes['redshift'] = bayes.pop('zred')
        bayes_err['redshift'] = bayes_err.pop('zred')
    else:
        best['redshift'] = float(config['redshift'])
        bayes['redshift'] = float(config['redshift'])
    params = {'best': best, 'bayes': bayes, 'bayes_err': bayes_err}

    # 6. The best model's photometric residual χ² (also caching the internal spectrum for the SED plot)
    _spec, phot_best, _mfrac = model.predict(theta_best, obs=obs, sps=sps)
    phot_best = np.atleast_1d(phot_best)
    mask = obs['phot_mask']
    resid = (obs['maggies'][mask] - phot_best[mask]) / obs['maggies_unc'][mask]
    chi2 = float(np.sum(resid**2))
    n_data = int(mask.sum())
    dof = max(n_data - n_free, 1)
    chi2_reduced = chi2 / dof
    log(f'chi2 = {chi2:.4g} (n_data={n_data}, n_free={n_free}), '
        f'reduced = {chi2_reduced:.4g}')
    log(f'best = {best}')

    # 7. Products
    result_json = {'engine': 'prospector', 'sampler': sampler_kind,
                   'params': params, 'chi2': chi2,
                   'chi2_reduced': chi2_reduced, 'n_data': n_data,
                   'n_free': n_free, 'sampling_seconds': round(ts, 2),
                   'config': config, 'warnings': warnings}
    with open(os.path.join(workdir, 'result.json'), 'w', encoding='utf-8') as f:
        json.dump(result_json, f, ensure_ascii=False, indent=2)
    _write_results_txt(os.path.join(workdir, 'results.txt'),
                       params, chi2, chi2_reduced, n_data, sampler_kind, config)

    try:
        plot_sed(model, obs, points, os.path.join(workdir, 'sed.png'))
        log('SED plot generated: sed.png')
    except Exception as e:
        warnings.append(f"Failed to generate the SED plot: {e}")
        log(f"Warning: SED plot generation failed: {e}")
    try:
        plot_corner(samples, labels, os.path.join(workdir, 'corner.png'))
        log('Corner plot generated: corner.png')
    except Exception as e:
        warnings.append(f"Failed to generate the corner plot: {e}")
        log(f"Warning: corner plot generation failed: {e}")

    return {'params': params, 'chi2': chi2_reduced, 'warnings': warnings}
