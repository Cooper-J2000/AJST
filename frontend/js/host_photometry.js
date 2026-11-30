// Host-photometry preview data conversions and filter-curve metrics (browser/Node shared).
import { mJyToMagAB, pointToMJy } from './bands.js';

function finiteNumber(value) {
  if (value == null || value === '') return null;
  const number = Number(value);
  return isFinite(number) ? number : null;
}

function interpolatedCrossing(points, peakIndex, step, half) {
  for (let i = peakIndex + step; i >= 0 && i < points.length; i += step) {
    const previous = points[i - step];
    const current = points[i];
    if ((previous.tr - half) * (current.tr - half) > 0) continue;
    if (current.tr === previous.tr) return current.wl;
    const fraction = (half - previous.tr) / (current.tr - previous.tr);
    return previous.wl + fraction * (current.wl - previous.wl);
  }
  return null;
}

export function transmissionFwhm(transmission) {
  const wl = transmission?.wl || [];
  const tr = transmission?.tr || [];
  const points = wl.map((value, i) => ({ wl: Number(value), tr: Number(tr[i]) }))
    .filter(point => point.wl > 0 && isFinite(point.wl) && isFinite(point.tr));
  if (points.length < 2) return null;
  let peakIndex = 0;
  for (let i = 1; i < points.length; i++) {
    if (points[i].tr > points[peakIndex].tr) peakIndex = i;
  }
  const peak = points[peakIndex].tr;
  if (!(peak > 0)) return null;
  const low = interpolatedCrossing(points, peakIndex, -1, peak / 2);
  const high = interpolatedCrossing(points, peakIndex, 1, peak / 2);
  if (!(low > 0) || !(high > low)) return null;
  return { low, high };
}

export function prepareHostPhotometry(host, filters, defaultMagErr = 0.2) {
  const filterByBand = new Map((filters || []).map(filter => [filter.id, filter]));
  const curves = [];
  const curveByBand = new Map();
  for (const filter of filters || []) {
    const transmission = filter.extra_data?.transmission;
    const data = (transmission?.wl || []).map((value, i) => ({
      x: Number(value), y: Number(transmission.tr?.[i]),
    })).filter(point => point.x > 0 && isFinite(point.x) && isFinite(point.y));
    if (data.length < 2) continue;
    const fwhm = transmissionFwhm(transmission);
    const curve = { band: filter.id, data, fwhm };
    curves.push(curve);
    curveByBand.set(filter.id, curve);
  }

  const points = [];
  let skipped = 0;
  for (const row of host?.photometry || []) {
    const band = String(row.band || '').trim();
    const mag = finiteNumber(row.mag);
    const filter = filterByBand.get(band);
    const wavelength = finiteNumber(filter?.wavelength);
    if (!band || mag == null || !(wavelength > 0)) { skipped++; continue; }
    const upperlimit = row.upperlimit === true;
    const suppliedErr = finiteNumber(row.mag_err);
    const magErr = upperlimit ? null : Math.abs(suppliedErr ?? defaultMagErr);
    const converted = pointToMJy({
      band,
      flux_density: mag,
      flux_density_err: magErr,
      flux_density_unit: 'mag',
      mag_system: row.mag_sys || 'AB',
    }, false);
    if (!converted || !(converted.y > 0) || converted.clipped) { skipped++; continue; }
    const fwhm = curveByBand.get(band)?.fwhm || null;
    points.push({
      x: wavelength,
      y: converted.y,
      err: magErr > 0 ? converted.err : null,
      xRange: fwhm ? [fwhm.low, fwhm.high] : null,
      band,
      mag,
      magErr,
      errAssumed: !upperlimit && suppliedErr == null,
      magSys: row.mag_sys || 'AB',
      magAB: mJyToMagAB(converted.y),
      source: row.source || '',
      upperlimit,
      gextCorr: row.gext_corr === true,
    });
  }
  points.sort((a, b) => a.x - b.x);
  return { points, curves, skipped };
}

export function hostFluxAxisRange(points) {
  let low = Infinity;
  let high = -Infinity;
  for (const point of points || []) {
    if (!(point.y > 0) || !isFinite(point.y)) continue;
    const err = point.err > 0 && isFinite(point.err) ? point.err : 0;
    low = Math.min(low, Math.max(point.y - err, point.y * 1e-3));
    high = Math.max(high, point.y + err);
  }
  if (!isFinite(low) || !isFinite(high)) return null;
  const padding = 10 ** 0.08;
  return { min: low / padding, max: high * padding };
}

export function hostMagAxisRange(fluxRange, distmod = 0) {
  if (!fluxRange) return null;
  return {
    min: mJyToMagAB(fluxRange.max) - distmod,
    max: mJyToMagAB(fluxRange.min) - distmod,
  };
}
