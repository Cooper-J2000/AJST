"The host extinction-law templates and passband integration tools (shared by M2/M4). The extinction laws are built on the dust_extinction package (an existing project dependency, zero new): 'smc' — Gordon+2003's SMC bar average curve (dust_extinction.averages.G03_SMCBar; a synonymous template for the design doc's three Pei92 laws, since dust_extinction's P92 class only embeds the MW parameter set, with SMC/LMC implemented by G03's average curves); 'lmc' — Gordon+2003's LMC average curve (G03_LMCAvg); 'mw' — Pei 1992's MW curve (shapes.P92, the same law as AJST's Galactic extinction correction); 'mw_f99' — Fitzpatrick 1999 (parameter_averages.F99, Rv passed directly); 'mw_ccm' — Cardelli+1989 (parameter_averages.CCM89, Rv passed directly). Calzetti+2000 has no counterpart class in dust_extinction and is omitted per the design notes (validation errors at submission). Return convention: law(wave_A) -> A(λ)/A(V), with wave_A in Å. Rv coverage: F99/CCM89 support it natively; the P92/G03 curves have no Rv parameter and use the analytic recalibration A_new/A(V) = ((Rv0+1)·A_old/A(V) + (Rv_new−Rv0)) / (Rv_new+1) (derived from A(λ)/A(V) = (ξ(λ)+Rv)/(Rv+1), with ξ the selective extinction curve)."
import warnings

import numpy as np

_C_AA_PER_S = 2.99792458e18  # The speed of light [Å/s]

# Each law's nominal Rv (the display default)
_NOMINAL_RV = {'smc': 2.74, 'lmc': 3.16, 'mw': 3.1, 'mw_f99': 3.1, 'mw_ccm': 3.1}
# The template curves' intrinsic Rv (the benchmark for recalibration when overriding Rv)
_INTRINSIC_RV = {'smc': 2.74, 'lmc': 3.41, 'mw': 3.1}
# The 2175 Å bump (for residual-plot highlight hints)
_HAS_BUMP = {'smc': False, 'lmc': True, 'mw': True, 'mw_f99': True, 'mw_ccm': True}

_LAW_LABELS = {
    'smc': 'SMC (Gordon+2003 bar average)',
    'lmc': 'LMC (Gordon+2003 average)',
    'mw': 'MW（Pei 1992）',
    'mw_f99': 'MW（Fitzpatrick 1999）',
    'mw_ccm': 'MW（Cardelli+1989）',
}


def list_laws():
    'The extinction-law list used by /api/sed/models'
    return [{'name': k, 'label': _LAW_LABELS[k], 'rv_default': _NOMINAL_RV[k],
             'has_bump': _HAS_BUMP[k]} for k in ('smc', 'lmc', 'mw', 'mw_f99', 'mw_ccm')]


def get_law(name, rv=None):
    "Returns callable(wave_A) -> A(λ)/A(V). wave_A is in Å (scalar or array). Wavelengths outside the curve's domain are flat-extrapolated at the nearest boundary (extinction ≈ the boundary minimum at the radio end, avoiding dust_extinction raising ValueError for out-of-domain x)."
    key = str(name).strip().lower()
    if key not in _NOMINAL_RV:
        raise ValueError(f"Unknown extinction law: {name!r} (available: {sorted(_NOMINAL_RV)})")
    if key in ('mw_f99', 'mw_ccm'):
        from dust_extinction.parameter_averages import F99, CCM89
        model = (F99 if key == 'mw_f99' else CCM89)(Rv=float(rv or 3.1))
        rv0 = None
    else:
        if key == 'smc':
            from dust_extinction.averages import G03_SMCBar
            model = G03_SMCBar()
        elif key == 'lmc':
            from dust_extinction.averages import G03_LMCAvg
            model = G03_LMCAvg()
        else:
            from dust_extinction.shapes import P92
            model = P92()
        rv0 = _INTRINSIC_RV[key]
    x_lo, x_hi = float(model.x_range[0]), float(model.x_range[1])

    def law(wave_A):
        arr = np.asarray(wave_A, dtype=float)
        x = 1e4 / arr  # Å → μm⁻¹
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')  # Suppress units warnings
            y = np.asarray(model(np.clip(x, x_lo, x_hi)), dtype=float)
        if rv is not None and rv0 is not None and abs(float(rv) - rv0) > 1e-9:
            y = ((rv0 + 1.0) * y + (float(rv) - rv0)) / (float(rv) + 1.0)
        return float(y) if arr.ndim == 0 else y

    return law


def extinguish(nu_hz, f_nu, z, law_name, av, rv=None):
    'Multiply the model spectrum by host extinction: Fν × 10^(−0.4·A_V·law(λ_rest)). λ_rest = (c/ν)/(1+z); when z is None there is no redshifting (λ_rest = λ_obs, and the host extinction is only an observer-frame equivalent — the caller must flag this prominently in warnings).'
    nu = np.asarray(nu_hz, dtype=float)
    lam_obs = _C_AA_PER_S / nu
    lam_rest = lam_obs / (1.0 + float(z)) if z else lam_obs
    a_over_av = get_law(law_name, rv)(lam_rest)
    return np.asarray(f_nu, dtype=float) * 10.0 ** (-0.4 * float(av) * a_over_av)


def bandpass_flux(nu_hz, f_nu, transmission, nu_eff=None):
    "Passband integration: ∫Fν·T dlnν / ∫T dlnν. nu_hz/f_nu are the model spectrum's samples (any grid); transmission follows the filters table's extra_data.transmission format {'wl': [Å 升序], 'tr': [峰值归一]}. When transmission is None, return linear interpolation at nu_eff (the effective frequency, required)."
    nu = np.asarray(nu_hz, dtype=float)
    f = np.asarray(f_nu, dtype=float)
    order = np.argsort(nu)
    nu, f = nu[order], f[order]
    if not transmission:
        if nu_eff is None:
            raise ValueError('nu_eff must be provided when transmission is None')
        return float(np.interp(nu_eff, nu, f))
    wl = np.asarray(transmission.get('wl') or [], dtype=float)
    tr = np.asarray(transmission.get('tr') or [], dtype=float)
    ok = np.isfinite(wl) & np.isfinite(tr) & (wl > 0) & (tr >= 0)
    wl, tr = wl[ok], tr[ok]
    if wl.size < 2:
        if nu_eff is None:
            raise ValueError('The transmission curve has too few points and there is no nu_eff to fall back on')
        return float(np.interp(nu_eff, nu, f))
    nu_t = _C_AA_PER_S / wl  # wl ascending → ν descending
    o2 = np.argsort(nu_t)
    nu_t, tr = nu_t[o2], tr[o2]
    lo, hi = max(nu[0], nu_t[0]), min(nu[-1], nu_t[-1])
    if hi <= lo:
        # No overlap between the model grid and the passband: fall back to the direct value at the effective frequency
        return float(np.interp(nu_eff if nu_eff else nu[len(nu) // 2], nu, f))
    grid = np.logspace(np.log10(lo), np.log10(hi), 512)
    # The model spectrum interpolates in log-log space (power laws/blackbodies are closer to linear there)
    fg = 10.0 ** np.interp(np.log10(grid), np.log10(nu),
                           np.log10(np.maximum(f, 1e-300)))
    tg = np.interp(grid, nu_t, tr, left=0.0, right=0.0)
    w = tg / grid  # dlnν = dν/ν
    denom = np.trapezoid(w, grid)
    if denom <= 0:
        return float(np.interp(nu_eff if nu_eff else nu[len(nu) // 2], nu, f))
    return float(np.trapezoid(fg * w, grid) / denom)
