"The filter transmission-curve fetching tool (called by routes/filters.py). Three sources: 1. pcigale's built-in library mapping: read data/filters/name=<name>.pickle (nm→Å, peak-normalized). 2. A user-uploaded text curve: validate (exactly two numeric columns, strictly increasing wavelengths, transmission 0–1.5, a point-count floor) → peak-normalize → generate a pcigale .dat and register it into pcigale. 3. SVO FPS: machine-readable search (index.php?mode=search&search_text=) + curve fetching (fps.php?ID= VOTable first, getdata.php?format=ascii as fallback) → register into pcigale. Database-write conventions (FilterDef.extra_data; JSONB needs wholesale reassignment): { 'transmission': {'wl': [...Å 升序...], 'tr': [...峰值归一到 1...]}, 'pcigale_name': '...' | None, # the filter's name in the pcigale library; None when registration failed 'svo_id': '...' | None, # None means pcigale's built-in library / a user upload } pcigale 2025.0's `pcigale-filters add` CLI crashes under numpy>=2 because of np.trapz, so this calls pcigale_filters.add_filters() in-process with a np.trapz=np.trapezoid shim (same as scripts/fetch_svo_filters.py)."
import html
import io
import os
import pickle
import re
import shutil
import time
import urllib.parse
import urllib.request
from pathlib import Path

SVO_BASE = 'https://svo2.cab.inta-csic.es/theory/fps'
SVO_FPS_URL = SVO_BASE + '/fps.php?ID={}'
SVO_ASCII_URL = SVO_BASE + '/getdata.php?format=ascii&id={}'
SVO_INFO_URL = SVO_BASE + '/index.php?id={}'
SVO_SEARCH_URL = SVO_BASE + '/index.php?mode=search&boton=Search&search_text={}'

HTTP_RETRIES = 2
HTTP_TIMEOUT = 30
PCIGALE_OUT_DIR = Path('/tmp/pcigale_filters')

MIN_CURVE_POINTS = 10
MAX_TR_VALUE = 1.5          # The uploaded curve's raw transmission peak cap ("slightly above 1")
MAX_SEARCH_RESULTS = 50

class CurveError(ValueError):
    'Curve data/parameter validation failure; message is user-facing (with line number or specific reason).'


def _pcigale_filter_dir():
    'pcigale filter library directory: the AJST_PCIGALE_FILTER_DIR environment variable takes priority, then the installed pcigale package, and finally it is derived from the pcigale executable on PATH.'
    env = os.environ.get('AJST_PCIGALE_FILTER_DIR')
    if env:
        return Path(env)
    try:
        import pcigale
        return Path(pcigale.__file__).resolve().parent / 'data' / 'filters'
    except Exception:  # noqa: BLE001 - derived from PATH when pcigale is not installed
        pass
    exe = shutil.which('pcigale')
    if exe:
        # <env>/bin/pcigale → <env>/lib/python*/site-packages/pcigale/data/filters
        env_root = Path(exe).resolve().parent.parent
        for p in sorted(env_root.glob('lib/python*/site-packages/pcigale/data/filters')):
            return p
    raise RuntimeError('Cannot find the pcigale filter directory: please install pcigale or set AJST_PCIGALE_FILTER_DIR')


def _fetch_url(url, retries=HTTP_RETRIES, timeout=HTTP_TIMEOUT):
    'HTTP GET with retries, returns bytes.'
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'ajst-catalog/1.0'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - network error types are many; retry uniformly
            last_err = e
            time.sleep(2 * attempt)
    raise RuntimeError(f"Request failed ({retries} attempts): {url}: {last_err}")


# Peak normalization
def normalize_tr(tr):
    m = max(tr)
    if m <= 0:
        raise CurveError('The maximum transmission is 0; the data is abnormal')
    return [x / m for x in tr]


# Method 1: pcigale's built-in library
def list_pcigale_builtin():
    "List pcigale's built-in filter names (excluding ajst_* entries registered by this system)."
    d = _pcigale_filter_dir()
    if not d.is_dir():
        raise RuntimeError(f"Cannot find the pcigale filter directory: {d}")
    names = [p.name[len('name='):-len('.pickle')] for p in d.glob('name=*.pickle')]
    return sorted(n for n in names if not n.startswith('ajst_'))


def read_pcigale_builtin(name):
    "Read pcigale's built-in library pickle → (wl[Å], tr peak-normalized). The in-library wavelength unit is nm."
    if not name or not re.fullmatch(r'[A-Za-z0-9_.\-]+', name):
        raise CurveError(f"Invalid pcigale filter name: {name!r}")
    p = _pcigale_filter_dir() / f'name={name}.pickle'
    if not p.exists():
        raise CurveError(f"{name} not found in the pcigale built-in library")
    import pcigale.data  # noqa: F401 - pickle deserialization needs the class importable
    with open(p, 'rb') as f:
        entry = pickle.load(f)
    wl = [float(x) * 10.0 for x in entry.wl]  # nm → Å
    tr = [float(x) for x in entry.tr]
    return wl, normalize_tr(tr)


# Method 2: uploaded text curves
def parse_curve_text(text):
    'Parse two-column curve text → (wl[Å], tr raw values). Conventions: first column wavelength (Å), second column transmission; no header; blank lines and lines starting with # are ignored; the column separator (comma/whitespace) is auto-detected. Validation failure raises CurveError (with line number/reason).'
    wl, tr, linenos = [], [], []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        parts = [p for p in (line.split(',') if ',' in line else line.split()) if p != '']
        if len(parts) != 2:
            raise CurveError(
                f"Line {lineno}: exactly two columns are required (wavelength in Å, transmission), got {len(parts)}")
        try:
            w, t = float(parts[0]), float(parts[1])
        except ValueError:
            raise CurveError(f"Line {lineno}: cannot be parsed as a number: {line!r}")
        wl.append(w)
        tr.append(t)
        linenos.append(lineno)
    if len(wl) < MIN_CURVE_POINTS:
        raise CurveError(
            f"Not enough valid data points: at least {MIN_CURVE_POINTS} required, got {len(wl)}")
    for i, (w, t, ln) in enumerate(zip(wl, tr, linenos)):
        if w <= 0:
            raise CurveError(f"Line {ln}: the wavelength must be positive (got {w})")
        if i > 0 and w <= wl[i - 1]:
            raise CurveError(
                f"Line {ln}: wavelengths must be strictly increasing ({wl[i - 1]} → {w})")
        if t < 0:
            raise CurveError(f"Line {ln}: the transmission cannot be negative (got {t})")
    if max(tr) > MAX_TR_VALUE:
        raise CurveError(
            f"Transmission peak {max(tr):.4g} is too large: please normalize to a peak ≈ 1 first (up to {MAX_TR_VALUE} allowed)")
    return wl, tr


# Method 3: SVO FPS
def search_svo(keyword):
    "SVO FPS machine-readable fuzzy search → [{id, facility, instrument, description}]. SVO's search interface only outputs HTML (no VOTable list interface), so this parses the result table."
    kw = (keyword or '').strip()
    if len(kw) < 2:
        raise CurveError('The search keyword is too short (at least 2 characters)')
    page = _fetch_url(SVO_SEARCH_URL.format(urllib.parse.quote(kw))).decode('utf-8', 'replace')
    results = []
    for m in re.finditer(
            r'href="index\.php\?id=([^&"]+)[^"]*"[^>]*>([^<]+)</a>(.*?)</tr>',
            page, re.S):
        fid = html.unescape(m.group(1)).strip()
        # Filter IDs shaped like Facility/Instrument.Band
        if '/' not in fid or '.' not in fid:
            continue
        cells = [re.sub(r'<[^>]+>', '', c).strip()
                 for c in re.findall(r'<td[^>]*>(.*?)</td>', m.group(3), re.S)]
        facility = html.unescape(cells[-3]) if len(cells) >= 3 else ''
        instrument = html.unescape(cells[-2]) if len(cells) >= 2 else ''
        description = html.unescape(cells[-1]) if cells else ''
        results.append({'id': fid, 'facility': facility,
                        'instrument': instrument, 'description': description})
        if len(results) >= MAX_SEARCH_RESULTS:
            break
    return results


def fetch_svo_transmission(svo_id):
    'Fetch a transmission curve from SVO FPS → (wl[Å], tr raw values). VOTable first, ascii as fallback.'
    svo_id = (svo_id or '').strip()
    if not svo_id:
        raise CurveError('svo_id is required.')
    try:
        from astropy.io.votable import parse_single_table
        data = _fetch_url(SVO_FPS_URL.format(urllib.parse.quote(svo_id, safe='')))
        table = parse_single_table(io.BytesIO(data))
        arr = table.array
        wl = [float(x) for x in arr['Wavelength']]
        tr = [float(x) for x in arr['Transmission']]
        if wl:
            return wl, tr
    except Exception:  # noqa: BLE001 - fall back to ascii when VOTable fails
        pass
    data = _fetch_url(SVO_ASCII_URL.format(urllib.parse.quote(svo_id, safe='')))
    wl, tr = [], []
    for line in data.decode('utf-8', 'replace').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split()
        if len(parts) >= 2:
            try:
                wl.append(float(parts[0]))
                tr.append(float(parts[1]))
            except ValueError:
                continue
    if not wl:
        raise RuntimeError(f"No such filter data in SVO: {svo_id}")
    return wl, tr


# pcigale registration
def derive_pcigale_name(fid):
    'Derive a safe pcigale filter name from an AJST filter id.'
    return 'ajst_' + re.sub(r'[^A-Za-z0-9_.\-]', '_', str(fid)).lower()


def write_pcigale_file(pcigale_name, wl, tr, desc=''):
    'Generate a pcigale-format filter file (two Å columns + 3 # header lines), return the file path.'
    PCIGALE_OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = PCIGALE_OUT_DIR / f'{pcigale_name}.dat'
    with open(path, 'w') as f:
        f.write(f'# {pcigale_name}\n')
        f.write('# photon\n')
        f.write(f'# {desc}\n')
        for w, t in zip(wl, tr):
            f.write(f'{w:.4f} {t:.6e}\n')
    return path


def pcigale_add(path):
    'Register the filter into the pcigale library (in-process call + np.trapz shim, see the module docstring).'
    import numpy as np
    if not hasattr(np, 'trapz'):
        np.trapz = np.trapezoid
    from pcigale_filters import add_filters
    add_filters([str(path)])


def build_curve_extra(fid, curve):
    "Build the extra_data fragment from the curve description in the creation request. curve = {'kind': 'pcigale_builtin', 'name': ...} | {'kind': 'upload', 'text': ...} | {'kind': 'svo', 'svo_id': ...} Returns (extra_data fragment, warning or None). A pcigale registration failure does not raise: transmission is returned as usual, pcigale_name is set to None, and warning explains the reason."
    kind = (curve or {}).get('kind')
    if kind == 'pcigale_builtin':
        name = (curve.get('name') or '').strip()
        wl, tr = read_pcigale_builtin(name)
        return {'transmission': {'wl': wl, 'tr': tr},
                'pcigale_name': name, 'svo_id': None}, None

    if kind == 'upload':
        wl, tr_raw = parse_curve_text(curve.get('text') or '')
        tr = normalize_tr(tr_raw)
        ed = {'transmission': {'wl': wl, 'tr': tr}, 'svo_id': None}
        return _with_pcigale_registration(fid, ed, wl, tr,
                                          desc=f'AJST filter {fid} (user upload)')

    if kind == 'svo':
        svo_id = (curve.get('svo_id') or '').strip()
        if not svo_id:
            raise CurveError('svo_id is required.')
        wl, tr_raw = fetch_svo_transmission(svo_id)
        tr = normalize_tr(tr_raw)
        ed = {'transmission': {'wl': wl, 'tr': tr}, 'svo_id': svo_id}
        return _with_pcigale_registration(
            fid, ed, wl, tr,
            desc=f'AJST filter {fid} from SVO FPS {SVO_INFO_URL.format(svo_id)}')

    raise CurveError(f"Unknown curve acquisition method: {kind!r}")


def _with_pcigale_registration(fid, ed, wl, tr, desc):
    name = derive_pcigale_name(fid)
    try:
        path = write_pcigale_file(name, wl, tr, desc)
        pcigale_add(path)
        ed['pcigale_name'] = name
        return ed, None
    except Exception as e:  # noqa: BLE001 - registration failure does not block creation
        ed['pcigale_name'] = None
        return ed, f"The curve was saved but pcigale registration failed; hostfit is temporarily unavailable: {e}"
