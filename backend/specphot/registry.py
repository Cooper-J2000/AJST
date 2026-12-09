"specphot's code-side registry (02 §12's M-1). Registers the curve convention `curve_kind` for the 59 bands that already have transmission curves in the catalog: - 'transmission': the filter's transmission (excluding detector/atmosphere etc. system responses). - 'throughput': the system's total response curve. The verdict basis (M-1): all three source branches of the host's filtercurves (the pcigale built-in library / user uploads / SVO FPS) parse only transmissions, unconditionally peak-normalized ⇒ all 59 live entries are 'transmission'; only entries the author manually replaced with measured system response curves would be marked 'throughput'. Why not write it into filters.extra_data: `etl.py --filters` overwrites that field wholesale (M-1 registered this pitfall), and the convention key would be silently cleared ⇒ the convention lives only on the code side. The curves themselves are in filters.extra_data['transmission'] (peak-normalized, Å ascending, per backend/filtercurves.py:10-15), read at runtime by meta.py; this table does not copy curves. Data snapshot: a read-only query of the production catalog on 2026-12-09 (92 filters rows, 59 with transmission)."

# {filter_id: {'curve_kind': ..., 'source_note': ...}}
# source_note records the curve's provenance (the pcigale built-in library name / the SVO FPS id), for CA-01 and troubleshooting.
CURVE_REGISTRY = {
    'fuv':            {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library galex.FUV'},
    'uvot-uvw2':      {'curve_kind': 'transmission', 'source_note': 'SVO FPS Swift/UVOT.UVW2'},
    'uvot-uvm2':      {'curve_kind': 'transmission', 'source_note': 'SVO FPS Swift/UVOT.UVM2'},
    'nuv':            {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library galex.NUV'},
    'uvot-uvw1':      {'curve_kind': 'transmission', 'source_note': 'SVO FPS Swift/UVOT.UVW1'},
    'uvot-u':         {'curve_kind': 'transmission', 'source_note': 'SVO FPS Swift/UVOT.U'},
    'U':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library generic.johnson.U'},
    'u':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library sloan.sdss.u'},
    'uvot-b':         {'curve_kind': 'transmission', 'source_note': 'SVO FPS Swift/UVOT.B'},
    'B':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library generic.johnson.B'},
    'g':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library sloan.sdss.g'},
    'uvot-v':         {'curve_kind': 'transmission', 'source_note': 'SVO FPS Swift/UVOT.V'},
    'V':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library generic.johnson.V'},
    'r':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library sloan.sdss.r'},
    'R':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library generic.johnson.R'},
    'i':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library sloan.sdss.i'},
    'I':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library generic.johnson.I'},
    'z':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library sloan.sdss.z'},
    'J':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library 2mass.J'},
    'H':              {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library 2mass.H'},
    'Ks':             {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library 2mass.Ks'},
    'wise-w1':        {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library wise.W1'},
    'Spitzer-IRAC.I1': {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library spitzer.irac.I1'},
    'Spitzer-IRAC.I2': {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library spitzer.irac.I2'},
    'wise-w2':        {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library wise.W2'},
    'Spitzer-IRAC.I3': {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library spitzer.irac.I3'},
    'Spitzer-IRAC.I4': {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library spitzer.irac.I4'},
    'wise-w3':        {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library wise.W3'},
    'wise-w4':        {'curve_kind': 'transmission', 'source_note': 'pcigale built-in library wise.W4'},
    'TESS':           {'curve_kind': 'transmission', 'source_note': 'SVO FPS TESS/TESS.Red'},
    'F090W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F090W'},
    'F098M': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_IR.F098M'},
    'F105W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_IR.F105W'},
    'F110W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_IR.F110W'},
    'F115W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F115W'},
    'F125W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_IR.F125W'},
    'F140W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_IR.F140W'},
    'F150W2': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F150W2'},
    'F160W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_IR.F160W'},
    'F200W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F200W'},
    'F222M': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/NICMOS3.F222M'},
    'F250W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_HRC.F250W'},
    'F275W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_UVIS2.F275W'},
    'F277W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F277W'},
    'F330W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_HRC.F330W'},
    'F336W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFC3_UVIS2.F336W'},
    'F356W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F356W'},
    'F410M': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F410M'},
    'F435W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F435W'},
    'F444W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS JWST/NIRCam2025.F444W'},
    'F450W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFPC2-PC.F450W'},
    'F475W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F475W'},
    'F555W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F555W'},
    'F606W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F606W'},
    'F625W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F625W'},
    'F702W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/WFPC2-PC.F702W'},
    'F775W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F775W'},
    'F814W': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F814W'},
    'F850LP': {'curve_kind': 'transmission', 'source_note': 'SVO FPS HST/ACS_WFC.F850LP'},
}

CURVE_KINDS = ('transmission', 'throughput')

for _fid, _entry in CURVE_REGISTRY.items():
    assert _entry['curve_kind'] in CURVE_KINDS, _fid


def has_curve(filter_id):
    'Whether the band has a registered transmission/response curve (unregistered ⇒ take the E-04 / mono path).'
    return filter_id in CURVE_REGISTRY


def curve_kind(filter_id):
    "The registration convention ('transmission' / 'throughput'); returns None when unregistered."
    entry = CURVE_REGISTRY.get(filter_id)
    return entry['curve_kind'] if entry else None


def source_note(filter_id):
    'The curve source description; returns None when unregistered.'
    entry = CURVE_REGISTRY.get(filter_id)
    return entry['source_note'] if entry else None


def registered_filter_ids():
    'All registered bands (a tuple sorted by id, for stable iteration).'
    return tuple(sorted(CURVE_REGISTRY))


def registry_fingerprint():
    'The registry content fingerprint (sha256(sorted id list)[:12]), for the API-1 echo.'
    import hashlib
    return hashlib.sha256(','.join(registered_filter_ids()).encode('utf-8')).hexdigest()[:12]


# M-6's line-table re-verification (the P3/P3c prerequisite, 02 §12's M-6 row)
# M-6 has not started: the host line table's rest-frame wavelengths are all integer Å with no frame labeled; line_frame and
# f_source must be registered line by line against NIST ASD before any criteria exist (F-38②: integer Å + an unlabeled frame ⇒ not back-derivable from the numbers).
# The two tables are P3b/P3c's respective capabilities' **unlock switches**, currently all None ⇒ the related capabilities sit behind gates
# (null + a written reason / E-14, see lines.py / diagnostics.py / photometry.py):
# M6_LINE_TABLE: z_from_lines' (F-81) rest-frame candidate line table (a reviewed version of the host spec_lines.js).
# Entry shape {'species', 'lambda0_rest_aa', 'line_frame' ∈ {'air',
# 'vacuum'}, 'f_source'}; air entries are converted to vacuum exactly once via wavconvert before cross-correlation.
# M6_FRAME_FEATURES: frame_probe's (F-85) atmospheric/sky reference-feature vacuum-position table (the criterion is
# which frame the whole-file offset 0.92–2.20 Å lands in; the reference positions themselves are trustworthy only after M-6 re-verification
# — C_MASK_EMIS_TABLE's integer-Å centers are neither air nor vacuum exact values).
# Entry shape {'name', 'kind' ∈ {'abs', 'emis'}, 'lambda_vac_aa'}.
# The registration action belongs to data preparation (it does not change the main project's code, landing with D-6); this phase only establishes the placeholders and gates,
# never forging any entries. Acceptance tests' numeric paths use in-test synthetic fixtures (monkeypatching this module's
# two keys) to simulate the M-6 verified state — the catalog's default state is always behind the gate.
M6_LINE_TABLE = None
M6_FRAME_FEATURES = None


def m6_line_table_verified():
    'Whether the M-6 line-table re-verification is complete (non-empty and each entry with a frame). The sole verdict point of the gate.'
    return bool(M6_LINE_TABLE) and all(
        isinstance(e, dict) and e.get('line_frame') in ('air', 'vacuum')
        and float(e.get('lambda0_rest_aa') or 0) > 0 for e in M6_LINE_TABLE)


def m6_frame_features_verified():
    "Whether M-6's frame_probe reference-feature re-verification is complete."
    return bool(M6_FRAME_FEATURES) and all(
        isinstance(e, dict) and e.get('kind') in ('abs', 'emis')
        and float(e.get('lambda_vac_aa') or 0) > 0 for e in M6_FRAME_FEATURES)

