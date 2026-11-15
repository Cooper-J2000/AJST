"The SED fitting model registry (M2's power-law family + M4's blackbody family). Each model class provides a uniform interface: param_defs(config) -> the VegasAfterglow.ParamDef list (lazily imported; the other interfaces stay usable without fitting dependencies); model_flux(params, t, nu, config) -> Fν [erg/cm²/s/Hz] (the custom_mcmc convention; single-epoch SED fits are t-independent, with t only aligning the interface); derived(params, config) -> the derived-quantity dict (p, L_BB, β_ox etc.); sanity_checks(params, derived, meta) -> the physical-validity warning list (§4.3); describe() -> /api/sed/models' schema (no VegasAfterglow dependency). Unit conventions: the power law's normalization A is in mJy (evaluated at config['nu0']), multiplied by 1e-26 internally to cgs; blackbodies output cgs directly. config's common keys: z (redshift, None means unknown), law (the host extinction-law name), rv / rv_free, nu0 (the power law's reference frequency in Hz)."
import math

import numpy as np

from sedfit import laws

MJY_TO_CGS = 1e-26          # 1 mJy = 1e-26 erg/cm²/s/Hz
_C_CGS = 2.99792458e10      # The speed of light [cm/s]
_C_AA_PER_S = 2.99792458e18
_H = 6.62607015e-27         # Planck's constant [erg·s]
_K_B = 1.380649e-16         # Boltzmann's constant [erg/K]
_SIGMA_SB = 5.670374419e-5  # The Stefan–Boltzmann constant [erg/cm²/s/K⁴]
_PC_CM = 3.085677581e18     # 1 pc [cm]


def planck_nu(nu, T):
    'Planck function Bν [erg/cm²/s/Hz/sr] (cgs)'
    nu = np.asarray(nu, dtype=float)
    x = np.minimum(_H * nu / (_K_B * T), 700.0)  # Guard expm1 against overflow
    return (2.0 * _H * nu ** 3 / _C_CGS ** 2) / np.expm1(x)


def _dl_cm(z):
    "Luminosity distance [cm] (Planck18, reusing models.distance_modulus's binned cache)"
    from models import distance_modulus
    mu = distance_modulus(z)
    if mu is None:
        return None
    return 10.0 ** (mu / 5.0 + 1.0) * _PC_CM


def _param_defs(specs):
    'schema list → ParamDef list (lazy import; VegasAfterglow is an optional dependency)'
    from VegasAfterglow import ParamDef, Scale
    return [ParamDef(n, lo, hi, Scale.log if s == 'log' else Scale.linear)
            for n, lo, hi, s in specs]


# M2: power law + host extinction

class PowerLawDust:
    'Fν = A·(ν/ν0)^(−β)·10^(−0.4·A_host) (the standard form of Kann+2006 / Schady+2010)'
    key = 'powerlaw_dust'
    label = 'Power law + host extinction'
    params_schema = [
        {'name': 'A', 'lo': 1e-6, 'hi': 1e4, 'scale': 'log', 'unit': 'mJy',
         'desc': 'Normalized flux at ν0 (unextinguished)'},
        {'name': 'beta', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Spectral index β (Fν∝ν^(−β))'},
        {'name': 'Av', 'lo': 0.0, 'hi': 6.0, 'scale': 'linear', 'unit': 'mag',
         'desc': 'Host V-band extinction'},
    ]
    rv_schema = {'name': 'Rv', 'lo': 1.5, 'hi': 6.0, 'scale': 'linear', 'unit': '',
                 'desc': 'Total-to-selective extinction ratio (free when rv_free=true)'}

    @staticmethod
    def param_defs(config):
        specs = [(p['name'], p['lo'], p['hi'], p['scale'])
                 for p in PowerLawDust.params_schema]
        if config.get('rv_free'):
            specs.append(('Rv', 1.5, 6.0, 'linear'))
        return _param_defs(specs)

    @staticmethod
    def model_flux(params, t, nu, config):
        nu = np.asarray(nu, dtype=float)
        nu0 = float(config.get('nu0') or 5e14)
        f_mjy = params['A'] * (nu / nu0) ** (-params['beta'])
        f_mjy = laws.extinguish(nu, f_mjy, config.get('z'),
                                config.get('law', 'smc'), params['Av'],
                                rv=params.get('Rv') or config.get('rv'))
        return f_mjy * MJY_TO_CGS

    @staticmethod
    def derived(params, config):
        beta = params['beta']
        return {
            'beta': beta,
            'Av_host': params['Av'],
            'law': config.get('law', 'smc'),
            # p's two common correspondences (Granot & Sari 2002; linked with M3's closure diagnostics)
            'p_if_nu_above_nu_c': 2.0 * beta,
            'p_if_nu_m_below_nu_below_nu_c': 2.0 * beta + 1.0,
            'p_alt_2beta_plus_2': 2.0 * beta + 2.0,
        }

    @staticmethod
    def sanity_checks(params, derived, meta):
        return _beta_checks(params.get('beta'), meta)


class PowerLaw2Seg:
    "Two smoothly joined power-law segments + host extinction (a single-broken afterglow synchrotron spectrum, e.g. when only ν_m or only ν_c falls in the observed window, Granot & Sari 2002). Fν = A · [(ν/νb)^{s·β1} + (ν/νb)^{s·β2}]^{−1/s} · 10^(−0.4·A_host) (for β1<β2, ν<νb asymptotes to ν^{−β1} and ν>νb to ν^{−β2}); s is the smoothness (larger = sharper), a fixed value read from config (default 3.0, advanced option). Hard constraint β1 ≤ β2 (constraint(), via custom_mcmc's hard-constraint priors)."
    key = 'powerlaw_2seg'
    label = 'Two-segment smooth power law + host extinction'
    params_schema = [
        {'name': 'A', 'lo': 1e-6, 'hi': 1e4, 'scale': 'log', 'unit': 'mJy',
         'desc': 'Normalized flux at ν0 (unextinguished)'},
        {'name': 'beta1', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Spectral index of the ν<νb segment'},
        {'name': 'beta2', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Spectral index of the ν>νb segment'},
        {'name': 'nu_b', 'lo': 1e8, 'hi': 1e20, 'scale': 'log', 'unit': 'Hz',
         'desc': 'Break frequency (e.g. ν_m or ν_c)'},
        {'name': 'Av', 'lo': 0.0, 'hi': 6.0, 'scale': 'linear', 'unit': 'mag',
         'desc': 'Host V-band extinction'},
    ]
    rv_schema = PowerLawDust.rv_schema

    @staticmethod
    def param_defs(config):
        specs = [(p['name'], p['lo'], p['hi'], p['scale'])
                 for p in PowerLaw2Seg.params_schema]
        if config.get('rv_free'):
            specs.append(('Rv', 1.5, 6.0, 'linear'))
        return _param_defs(specs)

    @staticmethod
    def constraint(params):
        'Hard constraint (custom_mcmc hard-constraint priors; zero samples outside the priors): β1 ≤ β2. The asymptotic slope of the smoothly joined power law takes max(β1, β2) (the ν<νb → ν^{−β1} and ν>νb → ν^{−β2} asymptotics hold only for β1<β2); when β is out of order the parameter semantics disconnect from the "ν<νb segment / ν>νb segment" labels, so the ordering is a hard constraint.'
        return params['beta1'] <= params['beta2']

    @staticmethod
    def _shape(nu, params, s):
        'Two-segment smooth power-law shape (unnormalized): the largest exponent term is factored out to prevent overflow (same notation as 3seg)'
        b1, b2 = params['beta1'], params['beta2']
        with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
            x = nu / params['nu_b']
            m = np.maximum(s * b1, s * b2)
            shape = x ** (-m / s) * (x ** (s * b1 - m)
                                     + x ** (s * b2 - m)) ** (-1.0 / s)
        return shape

    @staticmethod
    def model_flux(params, t, nu, config):
        nu = np.asarray(nu, dtype=float)
        nu0 = float(config.get('nu0') or 5e14)
        s = float(config.get('s') or 3.0)
        # A is the (unextincted) flux at ν0: the shape function is normalized to its value at ν0
        shape0 = PowerLaw2Seg._shape(np.array([nu0]), params, s)[0]
        f_mjy = params['A'] * PowerLaw2Seg._shape(nu, params, s) / shape0
        f_mjy = laws.extinguish(nu, f_mjy, config.get('z'),
                                config.get('law', 'smc'), params['Av'],
                                rv=params.get('Rv') or config.get('rv'))
        return f_mjy * MJY_TO_CGS

    @staticmethod
    def derived(params, config):
        b2 = params['beta2']
        return {
            'beta1': params['beta1'], 'beta2': b2,
            'nu_b_hz': params['nu_b'],
            'Av_host': params['Av'],
            'law': config.get('law', 'smc'),
            # The p candidates per the two common mappings of the high-frequency segment's β2 (Granot & Sari 2002; M3 linkage)
            'p_if_nu_above_nu_c': 2.0 * b2,
            'p_if_nu_m_below_nu_below_nu_c': 2.0 * b2 + 1.0,
        }

    @staticmethod
    def sanity_checks(params, derived, meta):
        warns = []
        for k in ('beta1', 'beta2'):
            warns += _beta_checks(params.get(k), meta, name=k.replace('beta', 'β'))
        # When the break frequency falls outside the data's frequency coverage it cannot be constrained
        lam_min = (meta or {}).get('lambda_min_a')
        lam_max = (meta or {}).get('lambda_max_a')
        if lam_min and lam_max:
            nu_hi = _C_AA_PER_S / lam_min   # Smaller λ means larger ν
            nu_lo = _C_AA_PER_S / lam_max
            nub = params.get('nu_b')
            if nub is not None and not nu_lo <= nub <= nu_hi:
                warns.append(f"nu_b={nub:.3g} Hz is outside the frequency coverage of the data [{nu_lo:.3g}, {nu_hi:.3g}] Hz: this break cannot be constrained; interpret with caution")
        return warns


def _beta_checks(beta, meta, name='β'):
    'β physical-domain check (§4.3): plausible range −1.5<β<1.5; β<0 hints at a spectral inversion/data problem'
    warns = []
    if beta is None:
        return warns
    if not -1.5 <= beta <= 1.5:
        warns.append(f"{name}={beta:.2f} is outside the reasonable afterglow range [−1.5, 1.5]; please check the data")
    if beta < 0:
        warns.append(f"{name}={beta:.2f} < 0 (Fν rises with frequency): possibly a spectral inversion, insufficient host extinction, or a data problem")
    return warns


class PowerLaw3Seg:
    "Three smoothly joined power-law segments + host extinction (the afterglow synchrotron spectrum with both ν_m and ν_c breaks, Granot & Sari 2002 per segment). Fν = A · BPL(ν; νb1, β1, β2, s1) · [1 + (ν/νb2)^{s2·(β3−β2)}]^{−1/s2} · 10^(−0.4·A_host), where BPL(ν; νb, βa, βb, s) = [(ν/νb)^{s·βa} + (ν/νb)^{s·βb}]^{−1/s} (for βa<βb, ν<νb asymptotes to ν^{−βa} and ν>νb to ν^{−βb}); the second factor transitions the total slope to β3 for ν>νb2. s1/s2 are the smoothnesses (larger = sharper), fixed values read from config (default 3.0, advanced option). Hard constraints nu_b1 < nu_b2 and β1 ≤ β2 ≤ β3 (constraint(), via custom_mcmc's hard-constraint priors)."
    key = 'powerlaw_3seg'
    label = 'Three-segment smooth power law + host extinction'
    params_schema = [
        {'name': 'A', 'lo': 1e-6, 'hi': 1e4, 'scale': 'log', 'unit': 'mJy',
         'desc': 'Normalized flux at ν0 (unextinguished)'},
        {'name': 'beta1', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Spectral index of the ν<νb1 segment'},
        {'name': 'beta2', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Spectral index of the νb1<ν<νb2 segment'},
        {'name': 'beta3', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Spectral index of the ν>νb2 segment'},
        {'name': 'nu_b1', 'lo': 1e8, 'hi': 1e20, 'scale': 'log', 'unit': 'Hz',
         'desc': 'First break frequency (e.g. ν_m; hard constraint nu_b1 < nu_b2)'},
        {'name': 'nu_b2', 'lo': 1e8, 'hi': 1e20, 'scale': 'log', 'unit': 'Hz',
         'desc': 'Second break frequency (e.g. ν_c)'},
        {'name': 'Av', 'lo': 0.0, 'hi': 6.0, 'scale': 'linear', 'unit': 'mag',
         'desc': 'Host V-band extinction'},
    ]
    rv_schema = PowerLawDust.rv_schema

    @staticmethod
    def param_defs(config):
        specs = [(p['name'], p['lo'], p['hi'], p['scale'])
                 for p in PowerLaw3Seg.params_schema]
        if config.get('rv_free'):
            specs.append(('Rv', 1.5, 6.0, 'linear'))
        return _param_defs(specs)

    @staticmethod
    def constraint(params):
        'Hard constraints (custom_mcmc hard-constraint priors; zero samples outside the priors): nu_b1 < nu_b2 and β1 ≤ β2 ≤ β3. The BPL asymptotic slope takes max(βa, βb) (the low-frequency side ∝ ν^(−βa) and high-frequency side ∝ ν^(−βb) hold only for βa<βb); when β is out of order the parameter semantics disconnect from the "ν<νb1 segment / νb1<ν<νb2 segment / ν>νb2 segment" labels, so the ordering is also a hard constraint.'
        return (params['nu_b1'] < params['nu_b2']
                and params['beta1'] <= params['beta2'] <= params['beta3'])

    @staticmethod
    def _shape(nu, params, s1, s2):
        'Three-segment smooth power-law shape (unnormalized): BPL(ν; νb1, β1, β2, s1) × the second break factor'
        b1, b2, b3 = params['beta1'], params['beta2'], params['beta3']
        with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
            x1 = nu / params['nu_b1']
            # BPL(ν; νb1, β1, β2, s1): the largest exponent term is factored out to prevent overflow
            m1 = np.maximum(s1 * b1, s1 * b2)
            bpl = x1 ** (-m1 / s1) * (x1 ** (s1 * b1 - m1)
                                      + x1 ** (s1 * b2 - m1)) ** (-1.0 / s1)
            x2 = nu / params['nu_b2']
            seg2 = (1.0 + x2 ** (s2 * (b3 - b2))) ** (-1.0 / s2)
        return bpl * seg2

    @staticmethod
    def model_flux(params, t, nu, config):
        nu = np.asarray(nu, dtype=float)
        nu0 = float(config.get('nu0') or 5e14)
        s1 = float(config.get('s1') or 3.0)
        s2 = float(config.get('s2') or 3.0)
        # A is the (unextincted) flux at ν0: the shape function is normalized to its value at ν0
        shape0 = PowerLaw3Seg._shape(np.array([nu0]), params, s1, s2)[0]
        f_mjy = params['A'] * PowerLaw3Seg._shape(nu, params, s1, s2) / shape0
        f_mjy = laws.extinguish(nu, f_mjy, config.get('z'),
                                config.get('law', 'smc'), params['Av'],
                                rv=params.get('Rv') or config.get('rv'))
        return f_mjy * MJY_TO_CGS

    @staticmethod
    def derived(params, config):
        b2 = params['beta2']
        return {
            'beta1': params['beta1'], 'beta2': b2, 'beta3': params['beta3'],
            'nu_b1_hz': params['nu_b1'], 'nu_b2_hz': params['nu_b2'],
            'Av_host': params['Av'],
            'law': config.get('law', 'smc'),
            # The p candidates per the two common mappings of the middle segment's β2 (Granot & Sari 2002; M3 linkage)
            'p_if_nu_above_nu_c': 2.0 * b2,
            'p_if_nu_m_below_nu_below_nu_c': 2.0 * b2 + 1.0,
        }

    @staticmethod
    def sanity_checks(params, derived, meta):
        warns = []
        for k in ('beta1', 'beta2', 'beta3'):
            warns += _beta_checks(params.get(k), meta, name=k.replace('beta', 'β'))
        # When the break frequency falls outside the data's frequency coverage it cannot be constrained
        lam_min = (meta or {}).get('lambda_min_a')
        lam_max = (meta or {}).get('lambda_max_a')
        if lam_min and lam_max:
            nu_hi = _C_AA_PER_S / lam_min   # Smaller λ means larger ν
            nu_lo = _C_AA_PER_S / lam_max
            for name in ('nu_b1', 'nu_b2'):
                nub = params.get(name)
                if nub is not None and not nu_lo <= nub <= nu_hi:
                    warns.append(f"{name}={nub:.3g} Hz is outside the frequency coverage of the data [{nu_lo:.3g}, {nu_hi:.3g}] Hz: this break cannot be constrained; interpret with caution")
        return warns


# M4: the blackbody family

class _BBBase:
    "Blackbody common part: with z known, fit R [cm]; without z it degenerates to R/D (dimensionless) and R/L cannot be computed. suffix is for multi-component parameter names ('T1'/'R1' etc.); single-component uses ''."

    @staticmethod
    def _r_specs(config, suffix=''):
        if config.get('z'):
            return [(f'R{suffix}', 1e12, 1e18, 'log')]
        return [(f'RD{suffix}', 1e-16, 1e-6, 'log')]

    @staticmethod
    def _bb_flux(params, nu, config, suffix=''):
        T = params[f'T{suffix}']
        bnu = planck_nu(nu, T)
        if f'R{suffix}' in params:
            dl = _dl_cm(config.get('z'))
            if dl is None:
                raise ValueError('No redshift; cannot compute D_L')
            return math.pi * bnu * (params[f'R{suffix}'] / dl) ** 2
        return math.pi * bnu * params[f'RD{suffix}'] ** 2

    @staticmethod
    def _bb_derived(params, config, suffix=''):
        T = params[f'T{suffix}']
        d = {f'T{suffix}_K': T, f'nu_peak{suffix}_hz': 5.879e10 * T}
        if f'R{suffix}' in params:
            R = params[f'R{suffix}']
            d[f'R{suffix}_cm'] = R
            d[f'L{suffix}_erg_s'] = 4.0 * math.pi * R ** 2 * _SIGMA_SB * T ** 4
        else:
            d[f'note{suffix}'] = 'No redshift: R and L are uncomputable; only T and R/D are fitted'
        return d

    @staticmethod
    def _bb_checks(params, derived, meta, suffixes=('',)):
        warns = []
        for s in suffixes:
            T = params.get(f'T{s}')
            if T is not None and not 3e3 <= T <= 5e4:
                warns.append(f"T={T:.0f} K is outside the common SN-literature range of 3e3–5e4 K (exceptions such as kilonova/early cooling phase; please judge for yourself)")
            R = params.get(f'R{s}')
            t_days = (meta or {}).get('t_sel')
            if R is not None and t_days:
                v = R / (t_days * 86400.0)
                if v > _C_CGS:
                    warns.append(f"R/t = {v:.2e} cm/s exceeds the speed of light (R={R:.2e} cm, t={t_days:.3g} d): the blackbody interpretation is in doubt")
        if (meta or {}).get('z') is None:
            warns.append('No redshift: R and L are uncomputable (only T and R/D); entering the host redshift is recommended')
        elif not (meta or {}).get('has_uv') and any(
                (params.get(f'T{s}') or 0) > 2e4 for s in suffixes):
            warns.append('λ coverage has no UV (<3000 Å) while T>2e4 K: the temperature relies mainly on Rayleigh-Jeans-side extrapolation; it is recommended to enable a T lower-limit prior and interpret with caution')
        return warns


class BlackBody(_BBBase):
    'Diluted blackbody: Fν = π·Bν(T)·(R/D_L)² (the standard form of Nicholl 2018 / van Velzen+2021)'
    key = 'blackbody'
    label = 'Single blackbody'
    params_schema = [
        {'name': 'T', 'lo': 1e3, 'hi': 3e5, 'scale': 'log', 'unit': 'K',
         'desc': 'Blackbody temperature'},
        {'name': 'R', 'lo': 1e12, 'hi': 1e18, 'scale': 'log', 'unit': 'cm',
         'desc': 'Blackbody radius (when z is available); when there is no z it is RD=R/D_L (1e-16–1e-6)'},
    ]

    @staticmethod
    def param_defs(config):
        return _param_defs([('T', 1e3, 3e5, 'log')]
                           + BlackBody._r_specs(config))

    @staticmethod
    def model_flux(params, t, nu, config):
        return BlackBody._bb_flux(params, np.asarray(nu, dtype=float), config)

    @staticmethod
    def derived(params, config):
        return BlackBody._bb_derived(params, config)

    @staticmethod
    def sanity_checks(params, derived, meta):
        return BlackBody._bb_checks(params, derived, meta)


class TwoBlackBody(_BBBase):
    'Double blackbody: T1 (the hot component; prior T>2e4 K prevents swapping) + T2 (the cold component)'
    key = '2blackbody'
    label = 'Double blackbody (TDE UV/optical, FBOT hot and cold components)'
    params_schema = [
        {'name': 'T1', 'lo': 2e4, 'hi': 3e5, 'scale': 'log', 'unit': 'K',
         'desc': 'Hot-component temperature (prior >2e4 K to prevent parameter swapping)'},
        {'name': 'T2', 'lo': 1e3, 'hi': 2e4, 'scale': 'log', 'unit': 'K',
         'desc': 'Cold-component temperature'},
        {'name': 'R1', 'lo': 1e12, 'hi': 1e18, 'scale': 'log', 'unit': 'cm',
         'desc': 'Hot-component radius (RD1 when there is no z)'},
        {'name': 'R2', 'lo': 1e12, 'hi': 1e18, 'scale': 'log', 'unit': 'cm',
         'desc': 'Cold-component radius (RD2 when there is no z)'},
    ]

    @staticmethod
    def param_defs(config):
        specs = [('T1', 2e4, 3e5, 'log'), ('T2', 1e3, 2e4, 'log')]
        if config.get('z'):
            specs += [('R1', 1e12, 1e18, 'log'), ('R2', 1e12, 1e18, 'log')]
        else:
            specs += [('RD1', 1e-16, 1e-6, 'log'), ('RD2', 1e-16, 1e-6, 'log')]
        return _param_defs(specs)

    @staticmethod
    def model_flux(params, t, nu, config):
        nu = np.asarray(nu, dtype=float)
        return (TwoBlackBody._bb_flux(params, nu, config, '1')
                + TwoBlackBody._bb_flux(params, nu, config, '2'))

    @staticmethod
    def derived(params, config):
        d = TwoBlackBody._bb_derived(params, config, '1')
        d.update(TwoBlackBody._bb_derived(params, config, '2'))
        return d

    @staticmethod
    def sanity_checks(params, derived, meta):
        return TwoBlackBody._bb_checks(params, derived, meta, ('1', '2'))

class BBPowerLaw(_BBBase):
    'Blackbody + power-law superposition (late-time IR excess of FBOTs / a non-thermal component; GRB early optical blackbody + X-ray power law as a showcase)'
    key = 'bb_powerlaw'
    label = 'Blackbody + power law'
    params_schema = [
        {'name': 'T', 'lo': 1e3, 'hi': 3e5, 'scale': 'log', 'unit': 'K',
         'desc': 'Blackbody temperature'},
        {'name': 'R', 'lo': 1e12, 'hi': 1e18, 'scale': 'log', 'unit': 'cm',
         'desc': 'Blackbody radius (RD when there is no z)'},
        {'name': 'A', 'lo': 1e-8, 'hi': 1e4, 'scale': 'log', 'unit': 'mJy',
         'desc': 'Power-law normalization at ν0'},
        {'name': 'beta', 'lo': -2.0, 'hi': 3.5, 'scale': 'linear', 'unit': '',
         'desc': 'Power-law spectral index'},
    ]

    @staticmethod
    def param_defs(config):
        specs = [('T', 1e3, 3e5, 'log')] + BBPowerLaw._r_specs(config)
        specs += [('A', 1e-8, 1e4, 'log'), ('beta', -2.0, 3.5, 'linear')]
        return _param_defs(specs)

    @staticmethod
    def model_flux(params, t, nu, config):
        nu = np.asarray(nu, dtype=float)
        nu0 = float(config.get('nu0') or 5e14)
        f_pl = params['A'] * (nu / nu0) ** (-params['beta']) * MJY_TO_CGS
        return BBPowerLaw._bb_flux(params, nu, config) + f_pl

    @staticmethod
    def derived(params, config):
        d = BBPowerLaw._bb_derived(params, config)
        d['beta'] = params['beta']
        return d

    @staticmethod
    def sanity_checks(params, derived, meta):
        return (BBPowerLaw._bb_checks(params, derived, meta)
                + _beta_checks(params.get('beta'), meta))


MODELS = {m.key: m for m in (PowerLawDust, PowerLaw2Seg,
                             PowerLaw3Seg, BlackBody, TwoBlackBody, BBPowerLaw)}

# The job model_name prefix (the fitting_results table; colons forbidden, to avoid mixing into the fitting list)
MODEL_NAME_PREFIX = 'sed_'
SERIES_KEY = 'blackbody_series'


def model_name_of(key):
    return MODEL_NAME_PREFIX + key


def describe(key):
    'The model schema of /api/sed/models (no VegasAfterglow dependency)'
    m = MODELS[key]
    params = list(m.params_schema)
    rv = getattr(m, 'rv_schema', None)
    if rv is not None:
        params = params + [rv]
    return {
        'key': key,
        'model_name': model_name_of(key),
        'label': m.label,
        'params': params,
        'config_options': {
            'law': [l['name'] for l in laws.list_laws()],
            'nu0': 'Power-law reference frequency in Hz (default 5e14)',
            's': 'powerlaw_2seg break smoothness (advanced option, default 3.0; the larger, the sharper)',
            's1': 'powerlaw_3seg first-break smoothness (advanced option, default 3.0; the larger, the sharper)',
            's2': 'powerlaw_3seg second-break smoothness (advanced option, default 3.0)',
            'rv_free': 'Whether R_V is free (default false)',
            'rv': 'Fixed R_V value (defaults to the nominal value of each law)',
            'z_override': 'Redshift override (defaults to the catalog value)',
        },
    }
