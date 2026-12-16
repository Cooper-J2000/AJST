"The VegasAfterglow combined-model engine (the modified fitting program integrated). The web version of the author's modified fitting workspace (Vegas_run_unified.ipynb / run_batch_fit.py). The model combination is freely chosen across four parallel physical axes: component topology model : fs / fs_rs / fs_inject / frs_plus_fs; jet structure jet : tophat / gaussian / powerlaw / two_component / step_powerlaw / powerlaw_wing / uniform; ambient medium medium : ism / wind; host extinction extinction : none / smc / lmc / mw. Of the 224 combinations, the 8 with fs_inject + powerlaw_wing are unsupported by the core package (no magnetar injection), leaving 216 usable — each combination's prior template is one JSON distributed with the code: fitting/vegas_unified/prior_configs/<case>.json (the sole source of priors), with the case name composed per the ``<model>[_<jet>][_wind][_<extinction>]`` rule (the default axes tophat/ism/no extinction never appear in the name). Combinations with joint physical constraints (frs_plus_fs's Gamma0 > Gamma02; any two_component jet's theta_c < theta_w and Gamma0 > Gamma0_w) automatically switch to the custom MCMC wrapper (fitting/vegas_unified/custom_mcmc.py; the built-in Fitter does not support joint priors). config structure: { model: 'fs', jet: 'tophat', medium: 'ism', extinction: 'none', priors: {name: {min, max, scale: 'log' | 'linear' | 'fixed'}}, # defaults from the template sampler: {nsteps, nburn, seed, top_k, npool} } (legacy {case: '<case名>'} configurations compatible; two_comp_fs is the alias of fs + two_component.) Data conventions: data is jobs.prepare_data()'s output, flux in mJy, time in s, frequency in Hz. General conventions (matching the modified workspace): xi_e=1, on-axis (theta_v fixed at 0, can be opened in JSON)."
import json
import math
import os
import re
import threading
import time

import numpy as np

from .base import BaseEngine, register
from ..vegas_unified import (CONSTRAINTS, EXTINCTION_LAWS, JET_TYPES,
                             MEDIUM_TYPES, clean_dataframe, compute_metrics,
                             make_flux_functions, plot_corner, required_params,
                             run_mcmc, save_products)
from ..vegas_unified.custom_mcmc import _to_physical, McmcInterrupted

MJY_TO_CGS = 1e-26   # mJy → erg/cm^2/s/Hz
CGS_TO_MJY = 1e26

_PRIOR_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'vegas_unified', 'prior_configs')

_SAMPLER_DEFAULTS = {'nsteps': 20000, 'nburn': 6000, 'seed': 42, 'top_k': 10,
                     'npool': 4}
_NPOOL_MAX = 8
_NSTEPS_MAX = 200000   # A single-worker serial queue; unbounded nsteps would create day-scale jobs

# The four physical axes' legal values and display labels
MODELS = ('fs', 'fs_rs', 'fs_inject', 'frs_plus_fs')
JETS = tuple(JET_TYPES)
MEDIA = tuple(MEDIUM_TYPES)
EXTINCTIONS = ('none',) + tuple(EXTINCTION_LAWS)

_AXIS_LABELS = {
    'model': {
        'fs': 'Single-component forward shock FS',
        'fs_rs': 'Forward + reverse shock FS+RS',
        'fs_inject': 'Forward shock + magnetar injection FS+inject',
        'frs_plus_fs': 'Forward-reverse shock pair + independent forward shock FS+RS+FS',
    },
    'jet': {
        'tophat': 'top-hat',
        'gaussian': 'gaussian',
        'powerlaw': 'powerlaw',
        'two_component': 'two-component (narrow core + wide wings)',
        'step_powerlaw': 'step-powerlaw',
        'powerlaw_wing': 'powerlaw-wing',
        'uniform': 'uniform (spherical symmetry)',
    },
    'medium': {'ism': 'uniform ISM', 'wind': 'wind (stellar wind)'},
    'extinction': {'none': 'None', 'smc': 'SMC', 'lmc': 'LMC', 'mw': 'MW (Milky Way-type)'},
}

# Known unsupported combinations (core-package limits): (model, jet) -> reason
_UNSUPPORTED = {
    ('fs_inject', 'powerlaw_wing'): 'The core package does not support magnetar injection for the powerlaw_wing jet',
}

# Legacy case-name aliases (compatible with the 2026-08-30 configurations and historical job names)
_CASE_ALIAS = {'two_comp_fs': 'fs_two_component'}


def _case_name(model, jet='tophat', medium='ism', extinction=None):
    'Four axes → prior JSON filename (the default axes tophat/ism/no extinction do not appear in the name)'
    parts = [model]
    if jet and jet != 'tophat':
        parts.append(jet)
    if medium == 'wind':
        parts.append('wind')
    if extinction and extinction != 'none':
        parts.append(extinction)
    return '_'.join(parts)


def _resolve_case(config):
    'config → case name: prefer the legacy case field (with aliases), otherwise compose from the four axes'
    case = config.get('case')
    if case:
        case = _CASE_ALIAS.get(case, case)
    else:
        case = _case_name(config.get('model', 'fs'),
                          config.get('jet', 'tophat'),
                          config.get('medium', 'ism'),
                          config.get('extinction', 'none'))
    # Defense in depth: case is concatenated directly into the prior file path (_load_prior_file),
    # with a whitelist backstop against path traversal, not relying on the caller to validate_config first
    if not re.fullmatch(r'[\w\-]+', case):
        raise ValueError(f"Invalid case name: {case!r}")
    return case


def _cases():
    'All available combinations: enumerate prior_configs/*.json (same approach as run_batch_fit.py)'
    return sorted(os.path.splitext(f)[0]
                  for f in os.listdir(_PRIOR_DIR) if f.endswith('.json'))


def _load_prior_file(case):
    'Read prior_configs/<case>.json (distributed with the code, read-only)'
    with open(os.path.join(_PRIOR_DIR, f'{case}.json'), encoding='utf-8') as f:
        return json.load(f)


def _template_priors(case):
    "The combination's default prior dict {name: {min, max, scale}}, preserving the JSON's parameter order"
    return {p['name']: {'min': p['lower'], 'max': p['upper'], 'scale': p['scale']}
            for p in _load_prior_file(case)['params']}


def _fitter_kwargs(case):
    'Assemble the built-in Fitter constructor arguments from the prior JSON: jet/medium/extinction + component switches (the rvs_shock of fs_rs and the magnetar of fs_inject are given in the fitter_kwargs field)'
    cfg = _load_prior_file(case)
    kw = {'jet': cfg.get('jet', 'tophat'), 'medium': cfg.get('medium', 'ism')}
    if cfg.get('extinction'):
        kw['extinction'] = cfg['extinction']
    kw.update(cfg.get('fitter_kwargs') or {})
    return kw


def _constraint_for(case):
    "The combination's joint physical constraint (callable, description): matched by component topology name or jet-structure name"
    cfg = _load_prior_file(case)
    model = cfg.get('model', case)
    jet = cfg.get('jet', 'tophat')
    return CONSTRAINTS.get(model) or CONSTRAINTS.get(jet) or (None, None)


def _effective_engine(case):
    "The actual fitting engine: the prior JSON's fit_engine, but combinations with joint constraints must go through the custom wrapper"
    engine = _load_prior_file(case).get('fit_engine', 'fitter')
    if _constraint_for(case)[0] is not None:
        return 'custom'
    return engine


def merge_priors(config):
    'Template + user overrides (only values of existing parameters are overridden; the parameter set and order are unchanged)'
    priors = _template_priors(_resolve_case(config))
    for name, p in (config.get('priors') or {}).items():
        if name in priors:
            priors[name] = {**priors[name], **p}
    return priors


def _build_param_defs(priors):
    'Prior dict → VegasAfterglow ParamDef list (fixed uses min as the fixed value)'
    from VegasAfterglow import ParamDef, Scale

    scale_map = {'log': Scale.log, 'linear': Scale.linear, 'fixed': Scale.fixed}
    defs = []
    for name, p in priors.items():
        sc = scale_map[p['scale']]
        lo, hi = float(p['min']), float(p['max'])
        if sc is Scale.fixed:
            hi = lo  # Fixed values: both bounds take min
        defs.append(ParamDef(name, lo, hi, sc))
    return defs


def _bands_to_dataframe(bands):
    "prepare_data()'s bands → the DataFrame agreed by custom_mcmc (CGS, ascending in time)"
    import pandas as pd

    rows = []
    for band in bands:
        nu = float(band['nu'])
        for t, f, fe, w, ul in zip(band['t'], band['f'], band['ferr'],
                                   band['weights'], band['is_ul']):
            rows.append({'t_sec': float(t), 'nu_hz': nu,
                         'band_label': str(band['band']),
                         'f_nu_cgs': float(f) * MJY_TO_CGS,
                         'f_nu_err_cgs': float(fe) * MJY_TO_CGS,
                         'weights': float(w), 'upperlimit': bool(ul)})
    return clean_dataframe(pd.DataFrame(rows))


class _redirect_stdio:
    "Redirect fd-level stdout/stderr (including C++/tqdm output) to the log file. dup2 changes a process-level fd, so during redirection other threads' output in this process also lands in this job's run.log; a process-level lock ensures only one job is in the redirected state at any time (the current fitting queue is single-worker; the lock mainly guards against crosstalk from future concurrency changes). Subprocess isolation would be the thorough solution, but the change is too large, so this compromise is taken for now."

    _lock = threading.Lock()

    def __init__(self, fp):
        self._fp = fp

    def __enter__(self):
        self._lock.acquire()
        try:
            self._saved = [os.dup(1), os.dup(2)]
            os.dup2(self._fp.fileno(), 1)
            os.dup2(self._fp.fileno(), 2)
        except Exception:
            self._lock.release()
            raise
        return self

    def __exit__(self, *exc):
        for fd, saved in zip((1, 2), self._saved):
            os.dup2(saved, fd)
            os.close(saved)
        self._lock.release()
        return False


@register
class VegasUnifiedEngine(BaseEngine):
    name = 'vegas_unified'
    label = 'VegasAfterglow combined model (custom priors)'

    @property
    def version(self):
        'Installed VegasAfterglow package version (None if not installed)'
        try:
            from importlib.metadata import version as _v
            return _v('VegasAfterglow')
        except Exception:
            return None

    def model_label(self, config):
        return f"{self.name}:{_resolve_case(config)}"

    # Configuration schemas (for the frontend to render forms)
    def config_schema(self):
        case_info = {}
        for case in _cases():
            cfg = _load_prior_file(case)
            case_info[case] = {
                'description': cfg.get('description', ''),
                'engine': _effective_engine(case),
                'constraint': _constraint_for(case)[1],
            }
        return {
            'name': self.name,
            'label': self.label,
            # The four parallel physical axes' values and labels
            'options': {'model': list(MODELS), 'jet': list(JETS),
                        'medium': list(MEDIA), 'extinction': list(EXTINCTIONS)},
            'option_labels': _AXIS_LABELS,
            # Unsupported combinations (the frontend gives a clear hint and disables submission when selected)
            'unsupported': [{'model': m, 'jet': j, 'reason': r}
                            for (m, j), r in _UNSUPPORTED.items()],
            'case_info': case_info,
            'default_config': {
                'model': 'fs', 'jet': 'tophat', 'medium': 'ism',
                'extinction': 'none',
                'priors': _template_priors('fs'),
                'sampler': dict(_SAMPLER_DEFAULTS),
            },
            # The complete default priors for all combinations; the whole set rebuilds when the frontend switches any axis
            'priors_by_case': {case: _template_priors(case) for case in _cases()},
            'sampler': {**_SAMPLER_DEFAULTS, 'npool_max': _NPOOL_MAX},
        }

    # Configuration validation
    def validate_config(self, config):
        errors = []
        case = _resolve_case(config)
        model = config.get('model', 'fs')
        jet = config.get('jet', 'tophat')
        medium = config.get('medium', 'ism')
        extinction = config.get('extinction', 'none')
        if not config.get('case'):
            # The four-axis configuration: per-axis validation + clear hints for unsupported combinations
            if model not in MODELS:
                errors.append(f"Unknown component topology: {model} (options: {list(MODELS)})")
            if jet not in JETS:
                errors.append(f"Unknown jet structure: {jet} (options: {list(JETS)})")
            if medium not in MEDIA:
                errors.append(f"Unknown ambient medium: {medium} (options: {list(MEDIA)})")
            if extinction not in EXTINCTIONS:
                errors.append(f"Unknown host extinction: {extinction} (options: {list(EXTINCTIONS)})")
            if errors:
                return errors
            reason = _UNSUPPORTED.get((model, jet))
            if reason:
                return [f"Unsupported combination: {model} + {jet} ({reason})"]
        if case not in _cases():
            return [f"Unknown model combination: {case}"]

        template = _template_priors(case)
        priors = merge_priors(config)
        for name, p in (config.get('priors') or {}).items():
            if name not in template:
                errors.append(f"{name}: not a parameter of combination {case}")
        for name, p in priors.items():
            if p.get('scale') not in ('log', 'linear', 'fixed'):
                errors.append(f"{name}: scale must be log/linear/fixed")
                continue
            lo, hi = p.get('min'), p.get('max')
            # Explicitly reject bool (an int subclass) and NaN/inf (NaN comparisons being always False would slip through validation)
            if (isinstance(lo, bool) or isinstance(hi, bool)
                    or not isinstance(lo, (int, float))
                    or not isinstance(hi, (int, float))
                    or not math.isfinite(lo) or not math.isfinite(hi)):
                errors.append(f"{name}: min/max missing, non-finite, or invalid")
                continue
            if p['scale'] == 'log' and lo <= 0:
                errors.append(f"{name}: the log prior requires min > 0")
            if p['scale'] != 'fixed' and hi <= lo:
                errors.append(f"{name}: max must be greater than min")
        if errors:
            return errors

        if _effective_engine(case) == 'fitter':
            # The built-in Fitter path leaves model-combination validation to the package's own rules
            from VegasAfterglow import Fitter

            try:
                fitter = Fitter(z=1.0, lumi_dist=1e28, **_fitter_kwargs(case))
                fitter.validate_parameters(_build_param_defs(priors))
            except (ValueError, AttributeError, TypeError) as e:
                errors.append(str(e))
        else:
            # The custom-wrapper path: validate the parameter set against the registry (theta_v is an optional parameter)
            cfg = _load_prior_file(case)
            try:
                required = required_params(cfg.get('model', case),
                                           cfg.get('jet', 'tophat'),
                                           cfg.get('medium', 'ism'),
                                           cfg.get('extinction'))
            except ValueError as e:
                errors.append(str(e))
            else:
                missing = required - set(priors)
                extra = set(priors) - required - {'theta_v'}
                if missing:
                    errors.append(f"Missing required parameter priors: {sorted(missing)}")
                if extra:
                    errors.append(f"Extra parameter priors: {sorted(extra)}")
            # Pre-check whether the joint constraints and prior intervals intersect: with an empty intersection, the custom wrapper's
            # initial-position resampling would hit the bound and error; give a clearer error here in advance
            constraint, constraint_desc = _constraint_for(case)
            if constraint is not None and not errors:
                try:
                    from VegasAfterglow import Scale as _Scale
                    from ..vegas_unified.custom_mcmc import _sample_space_bounds
                    all_defs = _build_param_defs(priors)
                except ImportError:
                    errors.append('VegasAfterglow is not installed; model combinations with joint constraints cannot be validated (running the fit for such a combination also depends on this package)')
                else:
                    free = [d for d in all_defs if d.scale != _Scale.fixed]
                    fixed = {d.name: float(d.lower) for d in all_defs
                             if d.scale == _Scale.fixed}
                    lo_v, hi_v = _sample_space_bounds(free)
                    rng = np.random.default_rng(0)
                    X = rng.uniform(lo_v, hi_v, size=(2048, len(free)))
                    if not any(constraint({**fixed, **_to_physical(x, free)})
                               for x in X):
                        errors.append(f"The joint constraint ({constraint_desc}) has no feasible point within the current prior ranges; please check the prior boundaries of the relevant parameters")
        samp = {**_SAMPLER_DEFAULTS, **(config.get('sampler') or {})}
        for key in ('nsteps', 'nburn', 'seed', 'top_k', 'npool'):
            v = samp[key]
            # Explicitly reject bool (int(True)=1 would pass silently) and non-integer values
            if isinstance(v, bool):
                errors.append(f"sampler.{key} must be an integer; booleans are not accepted")
                continue
            try:
                iv = int(v)
                if iv != v or iv < 0:
                    raise ValueError
                samp[key] = iv
            except (TypeError, ValueError, OverflowError):
                errors.append(f"sampler.{key} must be a non-negative integer")
        if errors:
            return errors
        if samp['nsteps'] < 1:
            errors.append('sampler.nsteps must be >= 1')
        elif samp['nsteps'] > _NSTEPS_MAX:
            errors.append(f"sampler.nsteps exceeds the upper limit {_NSTEPS_MAX} (single-worker serial queue; oversized jobs would block the queue)")
        if samp['nburn'] >= samp['nsteps']:
            errors.append('sampler.nburn must be less than nsteps (otherwise no samples remain after burn-in)')
        return errors

    # Run the fit
    def run(self, config, data, workdir, log=None, cancel_event=None):
        'cancel_event (optional threading.Event): user-interrupt flag. The custom MCMC path checks it step by step (a real interrupt; sampling stops immediately); the built-in Fitter path cannot be interrupted externally and is only checked before/after the fit — after an interrupt the job status flips immediately, but the current sampling keeps computing until the end of the current segment (the wasted compute is unavoidable, see docs/ops-history/fitting.md).'
        os.makedirs(workdir, exist_ok=True)
        log_path = os.path.join(workdir, 'run.log')
        t_start = time.time()
        with open(log_path, 'w', encoding='utf-8') as lf:
            def _log(msg):
                "Write one line to run.log and forward it to the caller's callback (if any)"
                lf.write(str(msg) + '\n')
                lf.flush()
                if log:
                    log(msg)
            with _redirect_stdio(lf):
                return self._run_inner(config, data, workdir, _log, t_start,
                                       cancel_event=cancel_event)

    def _run_inner(self, config, data, workdir, log, t_start, cancel_event=None):
        from astropy.cosmology import Planck18
        import astropy.units as u
        from VegasAfterglow import Scale

        case = _resolve_case(config)
        prior_cfg = _load_prior_file(case)
        model_case = prior_cfg.get('model', case)   # Component topology (fs_smc → fs etc.)
        jet = prior_cfg.get('jet', 'tophat')
        medium = prior_cfg.get('medium', 'ism')
        extinction = prior_cfg.get('extinction')
        samp = {**_SAMPLER_DEFAULTS, **(config.get('sampler') or {})}
        nsteps, nburn = int(samp['nsteps']), int(samp['nburn'])
        seed = int(samp['seed'])
        npool = max(1, min(int(samp['npool']), _NPOOL_MAX))

        z = float(data['z'])
        lumi_dist = Planck18.luminosity_distance(z).to(u.cm).value

        priors = merge_priors(config)
        param_defs = _build_param_defs(priors)
        free_defs = [d for d in param_defs if d.scale != Scale.fixed]
        fixed_params = {d.name: float(d.lower) for d in param_defs
                        if d.scale == Scale.fixed}
        names = [d.name for d in free_defs]

        df = _bands_to_dataframe(data['bands'])
        if len(df) == 0:
            raise ValueError('No usable data points after cleaning')

        model_flux_raw, comp_fn = make_flux_functions(
            model_case, lumi_dist, z, jet=jet, medium=medium, extinction=extinction)

        def model_flux(p, t, nu):
            'Free parameters + fixed parameters (e.g. theta_v=0) merged, then compute the total flux'
            return model_flux_raw({**fixed_params, **p}, t, nu)

        constraint, constraint_desc = _constraint_for(case)
        engine_kind = prior_cfg.get('fit_engine', 'fitter')
        if constraint is not None:
            engine_kind = 'custom'   # The built-in Fitter does not support joint prior constraints

        ext_txt = (f"Host extinction {extinction} (Pei92)" if extinction
                   else 'No host extinction')
        header = [
            f"Model ({case}): {prior_cfg.get('description', '')}",
            f"Physical axes: model={model_case}, jet={jet}, medium={medium}, {ext_txt}; xi_e fixed to 1",
            f"Data: {len(df)} points / {df['nu_hz'].nunique()} frequencies (monochromatic flux density, t<=0 points removed)",
            f"Redshift z = {z}, luminosity distance = {lumi_dist:.4e} cm",
            f"emcee: nsteps={nsteps}, nburn={nburn}, seed={seed}, engine={engine_kind}",
        ]
        if constraint_desc:
            header.append(f"Constraints: {constraint_desc} (via a custom MCMC wrapper)")
        for line in header:
            log(line)
        log('先验: ' + ', '.join(f'{d.name}[{d.lower:.3g},{d.upper:.3g},'
                                 f'{d.scale.name}]' for d in param_defs))

        # Fitting
        warnings = []
        logp_max = None   # The full-chain maximum logp (available on the custom path; chi2_min then corresponds to the true MAP)
        if engine_kind == 'fitter':
            from VegasAfterglow import Fitter

            # The built-in Fitter cannot be interrupted externally: check the cancel flag once before fit, and do not start sampling if set
            if cancel_event is not None and cancel_event.is_set():
                raise McmcInterrupted('interrupted by user')
            # The built-in Fitter uses global np.random for initial walker positions and accepts no RNG
            # injection (an upstream 2.0.6 limitation); seed pollution cannot be eradicated, so save/restore the global state
            # to bound the impact to this job's run
            rng_state = np.random.get_state()
            np.random.seed(seed)
            try:
                fitter = Fitter(z=z, lumi_dist=lumi_dist, **_fitter_kwargs(case))
                for band in data['bands']:
                    fitter.add_flux_density(
                        float(band['nu']), np.asarray(band['t'], dtype=float),
                        np.asarray(band['f'], dtype=float) * MJY_TO_CGS,
                        np.asarray(band['ferr'], dtype=float) * MJY_TO_CGS,
                        weights=np.asarray(band['weights'], dtype=float),
                        label=band['band'])
                result = fitter.fit(param_defs, sampler='emcee', nsteps=nsteps,
                                    nburn=nburn, top_k=int(samp['top_k']),
                                    npool=npool)
            finally:
                np.random.set_state(rng_state)
            # Check again after fit returns: on interrupt, abandon the results (no h5 written, save_products not run)
            if cancel_event is not None and cancel_event.is_set():
                raise McmcInterrupted('interrupted by user')
            log(str(result))
            fitter.save(os.path.join(workdir, 'chain_record.h5'))
            flat = result.samples.reshape(-1, len(free_defs))
            flat_logp = result.log_probs
        else:
            sampler, flat, flat_logp, _, _ = run_mcmc(
                model_flux, free_defs, df, workdir,
                nsteps=nsteps, nburn=nburn, seed=seed,
                constraint=constraint,
                config=dict(model=prior_cfg.get('description', ''), case=case,
                            jet=jet, medium=medium,
                            constraint=constraint_desc,
                            z=z, lumi_dist=lumi_dist, xi_e=1.0,
                            host_extinction=extinction),
                n_workers=npool,
                cancel_event=cancel_event)
            accept = float(np.mean(sampler.acceptance_fraction))
            if accept < 0.1 or accept > 0.9:
                warnings.append(
                    f"The MCMC mean acceptance rate {accept:.3f} is outside the reasonable interval [0.1, 0.9]; the chain is very likely not converged, so interpret the results with caution")
            logp_max = float(np.max(sampler.get_log_prob()))
            del sampler

        # Post-processing: metrics.txt + corner + the light-curve plot (staggered per band + a ratio subplot)
        metrics = save_products(workdir, flat, flat_logp, free_defs, names, df,
                                model_flux, header, component_flux_fn=comp_fn,
                                with_ratio=True, logp_max=logp_max,
                                warning_list=warnings)
        # The frontend-contract filename: corner.png
        corner_src = os.path.join(workdir, 'corner_plot.png')
        if os.path.exists(corner_src):
            os.replace(corner_src, os.path.join(workdir, 'corner.png'))

        # The model light curve lc_model.json (60 log-spaced times per band, 68% credible band, mJy)
        self._make_lc_model(model_flux, flat, flat_logp, free_defs, fixed_params,
                            data['bands'], os.path.join(workdir, 'lc_model.json'),
                            log, seed=seed)

        # Parameter summary: best (highest posterior) ± posterior 1σ (16/84 quantiles, physical space)
        params_out = self._summarize_params(flat, flat_logp, free_defs, fixed_params)

        chi2 = float(metrics['chi2_min'])
        dof = int(metrics['dof'])
        runtime = time.time() - t_start
        log(f"chi2={chi2:.3g}, dof={dof}, BIC={metrics['BIC']:.3g}, AIC={metrics['AIC']:.3g}, elapsed {runtime:.1f}s")

        return {
            'params': params_out,
            'chi2': chi2,
            'dof': dof,
            'bic': float(metrics['BIC']),
            'aic': float(metrics['AIC']),
            'n_steps': nsteps,
            'runtime_s': runtime,
            'warnings': warnings,
        }

    # Parameter summary
    @staticmethod
    def _summarize_params(flat, flat_logp, free_defs, fixed_params):
        from VegasAfterglow import Scale

        phys = np.column_stack([
            10.0 ** flat[:, i] if d.scale == Scale.log else flat[:, i]
            for i, d in enumerate(free_defs)
        ])
        best = phys[np.argmax(flat_logp)]
        p16 = np.percentile(phys, 16, axis=0)
        p84 = np.percentile(phys, 84, axis=0)
        params_out = {}
        for j, d in enumerate(free_defs):
            # err keeps the symmetric form for frontend compatibility; lo/hi keep the 16/84 quantiles to preserve skew information
            params_out[d.name] = {'v': float(best[j]),
                                  'err': float((p84[j] - p16[j]) / 2.0),
                                  'lo': float(p16[j]), 'hi': float(p84[j])}
        # Fixed parameters are given too, so the frontend can display the complete model
        for name, val in fixed_params.items():
            params_out[name] = {'v': float(val), 'err': 0.0,
                                'lo': float(val), 'hi': float(val)}
        return params_out

    # The model light curve lc_model.json
    @staticmethod
    def _make_lc_model(model_flux, flat, flat_logp, free_defs, fixed_params,
                       bands, path, log, n_cred=100, seed=0):
        "For each band, take 60 log-spaced times within the band's own data time range, draw (default 100 samples) from the posterior, and compute the median and 16/84 quantiles (CGS → mJy)."
        rng = np.random.default_rng(seed)
        idx = rng.choice(len(flat), size=min(n_cred, len(flat)), replace=False)
        out_bands = []
        for band in bands:
            t_data = np.asarray(band['t'], dtype=float)
            tmin, tmax = float(t_data.min()), float(t_data.max())
            if tmin <= 0:
                tmin = max(tmax * 1e-3, 1.0)
            if tmax <= tmin:
                tmin, tmax = tmin * 0.8, tmax * 1.2
            t_grid = np.logspace(math.log10(tmin), math.log10(tmax), 60)
            nu_arr = np.full_like(t_grid, float(band['nu']))
            entry = {'band': band['band'], 'nu': float(band['nu']),
                     't': t_grid.tolist()}
            try:
                curves = np.array([
                    np.asarray(model_flux(
                        {**fixed_params, **_to_physical(flat[i], free_defs)},
                        t_grid, nu_arr), dtype=float) * CGS_TO_MJY
                    for i in idx
                ])
                entry['f_med'] = np.percentile(curves, 50, axis=0).tolist()
                entry['f_lo'] = np.percentile(curves, 16, axis=0).tolist()
                entry['f_hi'] = np.percentile(curves, 84, axis=0).tolist()
            except Exception as e:
                log(f"lc_model generation failed ({band['band']}): {e}, degrading to the single best line")
                p_best = {**fixed_params,
                          **_to_physical(flat[np.argmax(flat_logp)], free_defs)}
                f = (np.asarray(model_flux(p_best, t_grid, nu_arr), dtype=float)
                     * CGS_TO_MJY).tolist()
                entry['f_med'] = f
                entry['f_lo'] = None
                entry['f_hi'] = None
            out_bands.append(entry)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'ci': 0.68, 'unit': 'mJy', 'bands': out_bands}, f)
