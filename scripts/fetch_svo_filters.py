#!/usr/bin/env python
"Prepare AJST filter transmission curves for pcigale (Phase 1). Features: 1. The built-in AJST filter id → (pcigale filter name, SVO id) mapping table. 2. Filters the pcigale 2025.0 built-in library already has: read the pickle directly for the transmission and write it into the database's FilterDef.extra_data, no download. 3. Those the built-in library lacks (Swift/UVOT): pull the VOTable transmission from SVO FPS, write the database and also generate pcigale-format files (/tmp/pcigale_filters/) registered into the pcigale filter library. Registration happens via the in-process pcigale_filters.add_filters(): pcigale 2025.0's `pcigale-filters add` CLI uses np.trapz, removed in numpy>=2.0, and would crash outright; the in-process call can apply the np.trapz=np.trapezoid compatibility shim. The extra_data structure written to the database (JSONB, reassigned wholesale so SQLAlchemy tracks it): { 'transmission': {'wl': [...Å...], 'tr': [... 峰值归一到 1 ...]}, 'pcigale_name': '...', # the filter's name in the pcigale library 'svo_id': '...' | None, # None means the pcigale built-in library } Usage (runnable from the repository root or any directory, with the project's Python interpreter, e.g. `<conda-env>/bin/python`): python scripts/fetch_svo_filters.py; python scripts/fetch_svo_filters.py --force; python scripts/fetch_svo_filters.py uvot-uvw2 uvot-v. Idempotent: filters with transmission already present and pcigale already registered are skipped by default; --force redoes them."
import argparse
import os
import pickle
import shutil
import sys
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / 'backend'
sys.path.insert(0, str(BACKEND_DIR))


def _find_pcigale_filter_dir():
    'pcigale filter library directory: the AJST_PCIGALE_FILTER_DIR environment variable takes priority, then the installed pcigale package, and finally it is derived from the pcigale executable on PATH. Returns None when not found.'
    env = os.environ.get('AJST_PCIGALE_FILTER_DIR')
    if env:
        return Path(env)
    try:
        import pcigale
        return Path(pcigale.__file__).resolve().parent / 'data' / 'filters'
    except ImportError:
        pass
    exe = shutil.which('pcigale')
    if exe:
        # <env>/bin/pcigale → <env>/lib/python*/site-packages/pcigale/data/filters
        env_root = Path(exe).resolve().parent.parent
        for p in sorted(env_root.glob('lib/python*/site-packages/pcigale/data/filters')):
            return p
    return None


PCIGALE_FILTER_DIR = _find_pcigale_filter_dir()
PCIGALE_OUT_DIR = Path('/tmp/pcigale_filters')

SVO_FPS_URL = 'https://svo2.cab.inta-csic.es/theory/fps/fps.php?ID={}'
SVO_ASCII_URL = 'https://svo2.cab.inta-csic.es/theory/fps/getdata.php?format=ascii&id={}'
SVO_INFO_URL = 'https://svo2.cab.inta-csic.es/theory/fps/index.php?id={}'

# AJST filter id → (pcigale_name, svo_id or None meaning the pcigale built-in library)
# Note: the AJST catalog labels J/H as UKIRT/UKIDSS, and pcigale has no UKIRT filters,
# so per the task's requirement they map to 2MASS J/H (a reasonable near-IR approximation).
MAPPING = {
    # Generic/Johnson U B V R I — pcigale built-in
    'U': ('generic.johnson.U', None),
    'B': ('generic.johnson.B', None),
    'V': ('generic.johnson.V', None),
    'R': ('generic.johnson.R', None),
    'I': ('generic.johnson.I', None),
    # SDSS u g r i z — pcigale built-in
    'u': ('sloan.sdss.u', None),
    'g': ('sloan.sdss.g', None),
    'r': ('sloan.sdss.r', None),
    'i': ('sloan.sdss.i', None),
    'z': ('sloan.sdss.z', None),
    # Near-IR J H Ks — pcigale's built-in 2MASS
    'J': ('2mass.J', None),
    'H': ('2mass.H', None),
    'Ks': ('2mass.Ks', None),
    # GALEX — pcigale built-in
    'fuv': ('galex.FUV', None),
    'nuv': ('galex.NUV', None),
    # Swift/UVOT — not in pcigale, needs SVO (UVOT is a photon-counting detector → photon)
    'uvot-uvw2': ('swift.uvot.uvw2', 'Swift/UVOT.UVW2'),
    'uvot-uvm2': ('swift.uvot.uvm2', 'Swift/UVOT.UVM2'),
    'uvot-uvw1': ('swift.uvot.uvw1', 'Swift/UVOT.UVW1'),
    'uvot-u':    ('swift.uvot.u',    'Swift/UVOT.U'),
    'uvot-b':    ('swift.uvot.b',    'Swift/UVOT.B'),
    'uvot-v':    ('swift.uvot.v',    'Swift/UVOT.V'),
    # WISE — pcigale built-in
    'wise-w1': ('wise.W1', None),
    'wise-w2': ('wise.W2', None),
    'wise-w3': ('wise.W3', None),
    'wise-w4': ('wise.W4', None),
    # Spitzer IRAC — pcigale built-in
    'Spitzer-IRAC.I1': ('spitzer.irac.I1', None),
    'Spitzer-IRAC.I2': ('spitzer.irac.I2', None),
    'Spitzer-IRAC.I3': ('spitzer.irac.I3', None),
    'Spitzer-IRAC.I4': ('spitzer.irac.I4', None),
}

HTTP_RETRIES = 3
HTTP_TIMEOUT = 60


def fetch_url(url, binary=True):
    'HTTP GET with retries, returns bytes.'
    last_err = None
    for attempt in range(1, HTTP_RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'ajst-catalog/1.0'})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - network error types are many; retry uniformly
            last_err = e
            print(f"Request attempt {attempt} failed: {e}")
            time.sleep(5 * attempt)
    raise RuntimeError(f"Download failed ({HTTP_RETRIES} attempts): {url}: {last_err}")


def fetch_svo_transmission(svo_id):
    'Fetch a transmission curve from SVO FPS, returning (wl[Å] list, tr list). VOTable first, falling back to ascii on failure.'
    from astropy.io.votable import parse_single_table
    import io
    try:
        data = fetch_url(SVO_FPS_URL.format(svo_id))
        table = parse_single_table(io.BytesIO(data))
        arr = table.array
        wl = [float(x) for x in arr['Wavelength']]
        tr = [float(x) for x in arr['Transmission']]
        return wl, tr
    except Exception as e:  # noqa: BLE001
        print(f"VOTable interface failed ({e}); trying the ascii interface")
    data = fetch_url(SVO_ASCII_URL.format(svo_id))
    wl, tr = [], []
    for line in data.decode('utf-8', 'replace').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split()
        if len(parts) >= 2:
            wl.append(float(parts[0]))
            tr.append(float(parts[1]))
    if not wl:
        raise RuntimeError(f"The SVO ascii interface also has no data: {svo_id}")
    return wl, tr


def read_pcigale_builtin(pcigale_name):
    "Read pcigale's built-in library pickle, returning (wl[Å] list, tr list). The in-library wavelength unit is nm."
    p = PCIGALE_FILTER_DIR / f'name={pcigale_name}.pickle'
    if not p.exists():
        raise RuntimeError(f"{pcigale_name} not found in the pcigale built-in library ({p})")
    with open(p, 'rb') as f:
        entry = pickle.load(f)
    wl = [float(x) * 10.0 for x in entry.wl]  # nm → Å
    tr = [float(x) for x in entry.tr]
    return wl, tr


def normalize_tr(tr):
    m = max(tr)
    if m <= 0:
        raise RuntimeError('The maximum transmission is 0; the data is abnormal')
    return [x / m for x in tr]


def write_pcigale_file(pcigale_name, svo_id, wl, tr):
    'Generate a pcigale-format filter file, returning the file path.'
    PCIGALE_OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = PCIGALE_OUT_DIR / f'{pcigale_name}.dat'
    desc = (f'{pcigale_name} transmission from SVO FPS '
            f'{SVO_INFO_URL.format(svo_id)}')
    with open(path, 'w') as f:
        f.write(f'# {pcigale_name}\n')
        f.write('# photon\n')
        f.write(f'# {desc}\n')
        for w, t in zip(wl, tr):
            f.write(f'{w:.4f} {t:.6e}\n')
    return path


def pcigale_is_registered(pcigale_name):
    return (PCIGALE_FILTER_DIR / f'name={pcigale_name}.pickle').exists()


def pcigale_add(path):
    "Register the filter into the pcigale library. The `pcigale-filters add` subprocess is not used: pcigale 2025.0's add_filters() calls np.trapz, which numpy>=2.0 removed, so the CLI would crash outright. Here it is called in-process with a shim applied."
    import numpy as np
    if not hasattr(np, 'trapz'):
        np.trapz = np.trapezoid
    from pcigale_filters import add_filters
    add_filters([str(path)])


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('filters', nargs='*',
                        help='Process only the specified AJST filter ids (all by default).')
    parser.add_argument('--force', action='store_true',
                        help='Also redo those that already have a transmission or are registered with pcigale.')
    args = parser.parse_args()

    if PCIGALE_FILTER_DIR is None or not PCIGALE_FILTER_DIR.is_dir():
        sys.exit(f"Error: cannot find the pcigale filter directory {PCIGALE_FILTER_DIR} (set AJST_PCIGALE_FILTER_DIR to specify it)")

    from app import get_session
    from models import FilterDef

    wanted = args.filters or list(MAPPING)
    unknown = [f for f in wanted if f not in MAPPING]
    if unknown:
        sys.exit(f"Error: these AJST filter ids are missing from the mapping table: {unknown}")

    sess = get_session()
    ok, skipped, failed = [], [], []
    try:
        db_ids = {row[0] for row in sess.query(FilterDef.id)}
        for fid in wanted:
            pcigale_name, svo_id = MAPPING[fid]
            print(f'== {fid} → {pcigale_name}' +
                  (f' (SVO: {svo_id})' if svo_id else '(pcigale built-in)'))
            if fid not in db_ids:
                print('Skipped: no such id in the database filters table')
                failed.append((fid, 'This id is not in the database'))
                continue
            row = sess.get(FilterDef, fid)
            ed = dict(row.extra_data or {})
            has_tr = isinstance(ed.get('transmission'), dict) and \
                ed['transmission'].get('wl')
            registered = pcigale_is_registered(pcigale_name)
            if has_tr and registered and not args.force:
                print('Skipped: transmission data already present and pcigale already registered (use --force to redo)')
                skipped.append(fid)
                continue
            try:
                if svo_id is None:
                    wl, tr = read_pcigale_builtin(pcigale_name)
                else:
                    wl, tr = fetch_svo_transmission(svo_id)
                    if not registered or args.force:
                        path = write_pcigale_file(pcigale_name, svo_id, wl, tr)
                        pcigale_add(path)
                        print(f"Registered to pcigale: {pcigale_name}")
                ed['transmission'] = {'wl': wl, 'tr': normalize_tr(tr)}
                ed['pcigale_name'] = pcigale_name
                ed['svo_id'] = svo_id
                row.extra_data = ed  # Reassign wholesale so JSONB changes are tracked
                sess.commit()
                print(f"Written to extra_data: {len(wl)} points")
                ok.append(fid)
            except Exception as e:  # noqa: BLE001
                sess.rollback()
                print(f"Failed: {e}")
                failed.append((fid, str(e)))
    finally:
        sess.close()

    print()
    print(f"Finished: {len(ok)} succeeded, {len(skipped)} skipped, {len(failed)} failed")
    if failed:
        for fid, err in failed:
            print(f"Failed: {fid}: {err}")
        sys.exit(1)


if __name__ == '__main__':
    main()
