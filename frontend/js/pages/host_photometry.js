// === 宿主星系测光预览（无需拟合） ===
import { chartColors, academicFonts } from '../theme.js';
import { buildSpectralColors, ensureFilterCache, mJyToMagAB, sortBandsByFreq } from '../bands.js';
import { createYErrBarPlugin } from '../chart_plugins.js';
import { t } from '../i18n/index.js';
import { esc, sci3, sciTick } from '../utils.js';
import {
  hostFluxAxisRange, hostMagAxisRange, prepareHostPhotometry,
} from '../host_photometry.js';

let _chart = null;
let _host = null;
let _prepared = null;
let _magMode = 'observer';
let _showErr = true;
let _showCurves = true;

function destroyChart() {
  if (_chart) { try { _chart.destroy(); } catch {} }
  _chart = null;
}

export function destroyHostPhotometryPreview() {
  destroyChart();
  _host = null;
  _prepared = null;
  _magMode = 'observer';
  _showErr = true;
  _showCurves = true;
}

function distmod() {
  return _host?.distmod != null && isFinite(Number(_host.distmod)) ? Number(_host.distmod) : null;
}

function tooltipLines(point) {
  const mu = _magMode === 'absolute' ? distmod() : 0;
  const mag = point.magAB - (mu ?? 0);
  const magLabel = _magMode === 'absolute' ? t('绝对星等 M') : t('观测者系星等 m');
  const err = point.magErr > 0
    ? ` ± ${sci3(point.magErr)} mag${point.errAssumed ? t('（缺省值）') : ''}` : '';
  const lines = [
    `${point.band}${point.upperlimit ? ' · ' + t('上限') : ''}`,
    `${magLabel} = ${mag.toFixed(3)} AB${err}`,
    `λ = ${sci3(point.x)} Å; Fν = ${sci3(point.y)}${point.err > 0 ? ' ± ' + sci3(point.err) : ''} mJy`,
    `${t('原始测光')}: ${point.mag} ${point.magSys}`,
  ];
  if (point.xRange) lines.push(`FWHM: ${sci3(point.xRange[0])}–${sci3(point.xRange[1])} Å`);
  if (point.source) lines.push(`${t('来源')}: ${point.source}`);
  if (point.gextCorr) lines.push(t('录入值已做银河系消光改正'));
  return lines;
}

function buildChart(canvas) {
  destroyChart();
  if (!canvas || !_prepared?.points.length || typeof Chart === 'undefined') return;
  const cc = chartColors();
  const fonts = academicFonts();
  const points = _prepared.points;
  const bandNames = sortBandsByFreq([...new Set(points.map(point => point.band))]);
  const colors = buildSpectralColors(bandNames);
  const mu = _magMode === 'absolute' ? distmod() : 0;
  const fluxRange = hostFluxAxisRange(points);
  const magRange = hostMagAxisRange(fluxRange, mu ?? 0);
  const datasets = [];

  if (_showCurves) {
    for (const curve of _prepared.curves) {
      if (!bandNames.includes(curve.band)) continue;
      datasets.push({
        type: 'line', label: '', data: curve.data,
        yAxisID: 'yCurve', borderColor: colors[curve.band], backgroundColor: colors[curve.band],
        borderWidth: 1, pointRadius: 0, pointHoverRadius: 0, showLine: true,
        fill: false, order: 2, _isTransmission: true,
      });
    }
  }
  for (const band of bandNames) {
    const color = colors[band] || '#58a6ff';
    datasets.push({
      type: 'scatter', label: band, data: points.filter(point => point.band === band),
      yAxisID: 'y', borderColor: color, backgroundColor: color,
      pointBackgroundColor: color, pointBorderColor: color,
      pointStyle: context => context.raw?.upperlimit ? 'triangle' : 'circle',
      pointRotation: context => context.raw?.upperlimit ? 180 : 0,
      pointRadius: context => context.raw?.upperlimit ? 5 : 4,
      pointHoverRadius: 6, showLine: false, order: 1,
    });
  }

  const errorBars = createYErrBarPlugin({
    id: 'hostPhotErrBar',
    enabled: () => _showErr,
    errOf: (dataset, raw) => raw.err,
    xRangeOf: (dataset, raw) => raw.xRange,
    skipDataset: dataset => dataset._isTransmission,
  });
  const clippedErrorBars = {
    id: 'hostPhotErrBarClip',
    beforeDatasetsDraw(chart, args, options) {
      const area = chart.chartArea;
      if (!area) return;
      const ctx = chart.ctx;
      ctx.save();
      ctx.beginPath();
      ctx.rect(area.left, area.top, area.width, area.height);
      ctx.clip();
      try { errorBars.beforeDatasetsDraw(chart, args, options); } finally { ctx.restore(); }
    },
  };

  _chart = new Chart(canvas.getContext('2d'), {
    type: 'scatter',
    data: { datasets },
    plugins: [clippedErrorBars],
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: 'nearest', intersect: false },
      plugins: {
        legend: {
          position: 'bottom',
          labels: {
            color: cc.legend, boxWidth: 12, font: { ...fonts.legend, size: 11 },
            filter: item => item.text !== '',
          },
        },
        tooltip: {
          backgroundColor: cc.tooltipBg, titleColor: cc.tooltipText, bodyColor: cc.tooltipText,
          filter: item => !item.dataset._isTransmission,
          callbacks: { label: context => tooltipLines(context.raw) },
        },
      },
      scales: {
        x: {
          type: 'logarithmic',
          title: { display: true, text: '观测者系波长 λ (Å)', color: cc.tick, font: fonts.title },
          ticks: { color: cc.tick, font: fonts.tick, maxTicksLimit: 9, callback: value => sciTick(Number(value)) },
          grid: { color: cc.gridSoft }, border: { color: cc.tick },
        },
        y: {
          type: 'logarithmic', position: 'left', min: fluxRange.min, max: fluxRange.max,
          title: { display: true, text: '流量密度 Fν (mJy)', color: cc.tick, font: fonts.title },
          ticks: { color: cc.tick, font: fonts.tick, maxTicksLimit: 8, callback: value => sciTick(Number(value)) },
          grid: { color: cc.gridSoft }, border: { color: cc.tick },
        },
        y1: {
          type: 'linear', position: 'right', reverse: true,
          min: magRange.min, max: magRange.max,
          title: {
            display: true,
            text: _magMode === 'absolute' ? '绝对星等 M (AB)' : '观测者系星等 m (AB)',
            color: cc.tick, font: fonts.title,
          },
          ticks: { color: cc.tick, font: fonts.tick, maxTicksLimit: 8, callback: value => Number(value).toFixed(1) },
          grid: { drawOnChartArea: false }, border: { color: cc.tick },
        },
        yCurve: { type: 'linear', display: false, min: 0, max: 1.05 },
      },
    },
  });
}

export function renderHostPhotometryPreview(container, host, filters) {
  destroyChart();
  _host = host || null;
  if (_magMode === 'absolute' && distmod() == null) _magMode = 'observer';
  if (!container) return;
  ensureFilterCache(filters || []);
  _prepared = prepareHostPhotometry(_host, filters);
  const hasPhotometry = !!_host?.photometry?.length;
  const hasPoints = _prepared.points.length > 0;
  const canAbsolute = distmod() != null;
  const curveCount = _prepared.curves.filter(curve =>
    _prepared.points.some(point => point.band === curve.band)).length;

  container.innerHTML = `
    <div class="card-header d-flex justify-content-between align-items-center flex-wrap gap-2">
      <span>宿主测光预览 <small class="text-secondary">无需拟合</small></span>
      ${hasPoints ? `<div class="d-flex gap-2 align-items-center flex-wrap">
        <select class="form-select form-select-sm" style="width:auto" id="hfPhotMagMode"
                title="${canAbsolute ? '绝对星等 M = m_AB − μ(z_host)，不含 K 改正' : '宿主红移未知，无法计算距离模数'}">
          <option value="observer" ${_magMode === 'observer' ? 'selected' : ''}>星等: 观测者系</option>
          <option value="absolute" ${_magMode === 'absolute' ? 'selected' : ''} ${canAbsolute ? '' : 'disabled'}>星等: 绝对星等</option>
        </select>
        <div class="form-check form-check-inline mb-0" title="显示流量密度与波段半高全宽误差棒">
          <input class="form-check-input" type="checkbox" id="hfPhotShowErr" ${_showErr ? 'checked' : ''}>
          <label class="form-check-label small" for="hfPhotShowErr">误差棒</label>
        </div>
        <div class="form-check form-check-inline mb-0" title="叠加库中对应波段的归一化透过率曲线">
          <input class="form-check-input" type="checkbox" id="hfPhotShowCurves" ${_showCurves ? 'checked' : ''} ${curveCount ? '' : 'disabled'}>
          <label class="form-check-label small" for="hfPhotShowCurves">透过率曲线</label>
        </div>
      </div>` : ''}
    </div>
    <div class="card-body">
      ${!hasPhotometry ? '<div class="text-secondary small">暂无已保存的宿主测光数据。</div>' : ''}
      ${hasPhotometry && !hasPoints ? '<div class="text-secondary small">测光点缺少有效波段波长或无法换算星等，暂无可绘制数据。</div>' : ''}
      ${hasPoints ? `
        <div class="d-flex flex-wrap gap-1 mb-2">
          <span class="badge-tag badge-neutral">${_prepared.points.length} 个测光点</span>
          <span class="badge-tag badge-neutral">${curveCount} 条透过率曲线</span>
          ${_magMode === 'absolute' ? `<span class="badge-tag badge-neutral">μ = ${sci3(distmod())} mag</span>` : ''}
        </div>
        <div class="chart-container" style="height:480px"><canvas id="hfPhotPreviewChart"></canvas></div>
        <div class="sp-muted mt-2" style="font-size:0.72rem">
          细线为归一化透过率；水平误差棒取其半高全宽，纵向误差棒由 mag_err 换算，缺失时按 0.2 mag 计。上限点以倒三角显示。<br>
          右轴星等统一换算到 AB；绝对星等 M = m_AB − μ(z_host)，不含 K 改正。
        </div>` : ''}
      ${_prepared.skipped ? `<div class="text-warning small mt-2">${_prepared.skipped} 行因缺有效波长或星等换算失败而未绘制。</div>` : ''}
    </div>`;

  if (!hasPoints) return;
  document.getElementById('hfPhotMagMode')?.addEventListener('change', event => {
    _magMode = event.target.value;
    renderHostPhotometryPreview(container, _host, filters);
  });
  document.getElementById('hfPhotShowErr')?.addEventListener('change', event => {
    _showErr = event.target.checked;
    if (_chart) _chart.update('none');
  });
  document.getElementById('hfPhotShowCurves')?.addEventListener('change', event => {
    _showCurves = event.target.checked;
    buildChart(document.getElementById('hfPhotPreviewChart'));
  });
  buildChart(document.getElementById('hfPhotPreviewChart'));
}
