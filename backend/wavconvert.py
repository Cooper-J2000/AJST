"Wavelength air↔vacuum conversion (Å). The forward direction (vacuum→air) uses Morton (1991, ApJS 77, 119)'s refractive-index formula (the one used by the SDSS spectroscopic pipeline), with σ = 1e4/λ_vac(Å) the vacuum wavenumber (µm⁻¹): n(σ) = 1 + 8.34254e-5 + 2.406147e-2/(130 − σ²) + 1.5997e-4/(38.9 − σ²), λ_air = λ_vac / n(σ). The reverse (air→vacuum) has no analytic inversion and uses fixed-point iteration: starting from λ_vac = λ_air, iterate λ_vac ← λ_air · n(σ(λ_vac)) until convergence. With n ≈ 1.000276, 3–5 iterations converge to the 1e-9 Å level, far better than 0.001 Å. Conversion applies only to optical/IR wavelengths ≥ 2000 Å: Morton 1991's accuracy is not guaranteed below the UV, and far-UV observations usually do not distinguish air/vacuum wavelengths, so out-of-range wavelengths are kept as-is. The conversion convention (project-wide): the spectrum read/processing paths (API returns, P92 extinction correction) always convert the wavelength column to vacuum first; the stored files and the download endpoint keep the original wavelengths untouched. When wavelength_type is 'vacuum' there is no conversion; when 'air' or NULL (blank) it is treated as air wavelength and converted (NULL is not auto-backfilled to 'air'). With a non-Å unit there is no conversion (defensive; all catalog spectra are currently Å)."

# The effective-conversion window lower bound (Å): UV wavelengths below this get no air/vacuum conversion
CONVERT_MIN_A = 2000.0


def _is_angstrom(u_wavelengths):
    'Whether the wavelength unit is treated as Å: default/missing counts as Å (the in-catalog convention); only an explicit non-Å skips conversion'
    if u_wavelengths in (None, ''):
        return True
    return 'angstrom' in str(u_wavelengths).lower()


def _refraction_n(sigma):
    'Morton (1991) air refractive index n(σ), with σ the vacuum wavenumber (µm⁻¹)'
    s2 = sigma * sigma
    return (1.0 + 8.34254e-5
            + 2.406147e-2 / (130.0 - s2)
            + 1.5997e-4 / (38.9 - s2))


def vacuum_to_air(wl_vac):
    'Vacuum wavelength (Å) → air wavelength (Å); returned as-is below 2000 Å'
    wl = float(wl_vac)
    if wl < CONVERT_MIN_A:
        return wl
    return wl / _refraction_n(1e4 / wl)


def air_to_vacuum(wl_air):
    'Air wavelength (Å) → vacuum wavelength (Å); returned as-is below 2000 Å. Iterative inversion: λ_vac ← λ_air · n(1e4/λ_vac), starting from λ_vac = λ_air.'
    wl = float(wl_air)
    if wl < CONVERT_MIN_A:
        return wl
    wl_vac = wl
    for _ in range(8):
        new = wl * _refraction_n(1e4 / wl_vac)
        if abs(new - wl_vac) < 1e-9:
            wl_vac = new
            break
        wl_vac = new
    return wl_vac


def to_vacuum_wavelengths(wavs, wavelength_type, u_wavelengths=None):
    "Convert a wavelength list to vacuum per wavelength_type. No conversion (the original list returned) when wavelength_type == 'vacuum' or the unit is not Å. Returns (list, converted); when converted=False, the returned list is the input itself."
    if wavelength_type == 'vacuum' or not _is_angstrom(u_wavelengths):
        return wavs, False
    return [air_to_vacuum(w) for w in wavs], True


def to_vacuum_points(points, wavelength_type, u_wavelengths=None):
    'Convert the wavelength column of spectrum data rows [wl, flux, (err)] to vacuum per wavelength_type (a new list, input untouched). Returns (rows, converted).'
    if wavelength_type == 'vacuum' or not _is_angstrom(u_wavelengths):
        return points, False
    return [[air_to_vacuum(p[0])] + list(p[1:]) for p in points], True
