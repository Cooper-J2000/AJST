'Coordinate parsing: accepts decimal degrees or hour-minute-second (HMS/DMS) formats, always outputs degrees (float). Conventions: - pure numbers (int/float/numeric strings) are always treated as decimal degrees; - strings containing h/m/s, d/m/s, colons or spaces are parsed as HMS/DMS (RA counted in hours, Dec in degrees); - the RA result is normalized to [0, 360); Dec must be in [-90, 90]; - empty values return None; invalid input raises ValueError (routes convert it to 400).'
import re

from astropy.coordinates import Angle
import astropy.units as u

_NUM_RE = re.compile(r'^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$')


def _parse(value, unit, name):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    if _NUM_RE.match(s):
        return float(s)
    try:
        return float(Angle(s, unit=unit).degree)
    except Exception:
        raise ValueError(
            f"{name} cannot be parsed: {value!r} (supports decimal degrees or hour-minute-second format, e.g. 12h34m56.7s / 12:34:56.7 / 12 34 56.7)")


def parse_ra(value):
    'RA → degrees [0, 360). Pure numbers are treated as degrees; HMS as hour angle.'
    v = _parse(value, u.hourangle, 'RA')
    return None if v is None else v % 360.0


def parse_dec(value):
    'Dec → degrees [-90, 90]. Pure numbers and DMS are both treated as degrees.'
    v = _parse(value, u.deg, 'Dec')
    if v is None:
        return None
    if not (-90.0 <= v <= 90.0):
        raise ValueError(f"Dec out of [-90, 90] degrees: {v}")
    return v
