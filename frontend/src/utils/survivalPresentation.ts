import type {
  SurvivalArmSummary,
  SurvivalChartStyle,
  SurvivalCurvePoint,
  SurvivalMedianEstimate,
  SurvivalPaletteId,
  SurvivalResultV1,
} from '../types/survivalResult';

export const SURVIVAL_PALETTES: Record<
  SurvivalPaletteId,
  { name: string; reference: string; comparison: string; referenceBand: string; comparisonBand: string }
> = {
  swiss_red: {
    name: '瑞士红黑 (Swiss Red)',
    reference: '#0D0D0D',
    comparison: '#E42313',
    referenceBand: 'rgba(13, 13, 13, 0.12)',
    comparisonBand: 'rgba(228, 35, 19, 0.14)',
  },
  clinical_blue: {
    name: '临床蓝灰 (Clinical Blue)',
    reference: '#334155',
    comparison: '#1D4ED8',
    referenceBand: 'rgba(51, 65, 85, 0.12)',
    comparisonBand: 'rgba(29, 78, 216, 0.14)',
  },
  high_contrast: {
    name: '高对比琥珀 (High Contrast)',
    reference: '#111827',
    comparison: '#B45309',
    referenceBand: 'rgba(17, 24, 39, 0.12)',
    comparisonBand: 'rgba(180, 83, 9, 0.16)',
  },
};

export function defaultSurvivalStyle(result: SurvivalResultV1): SurvivalChartStyle {
  const refArm = result.arms[0];
  const compArm = result.arms[1];
  return {
    title: `${result.configuration.endpoint_name} Kaplan-Meier 生存曲线`,
    palette: 'swiss_red',
    referenceLegend: refArm?.label || refArm?.arm || result.configuration.reference_arm,
    comparisonLegend: compArm?.label || compArm?.arm || result.configuration.comparison_arm,
    legendPosition: 'top-right',
    showCiBand: true,
    showCensorTicks: true,
    showMedianLines: true,
    showGrid: true,
  };
}

export function escapeXml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function formatNum(value: number | null | undefined, digits = 3): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return value.toFixed(digits);
}

export function formatAxisTime(value: number): string {
  if (!Number.isFinite(value)) return '—';
  if (value === 0) return '0';
  const abs = Math.abs(value);
  if (abs < 0.01 || abs >= 1e6) return value.toExponential(1);
  if (Number.isInteger(value)) return String(value);
  return Number(value.toPrecision(4)).toString();
}

export function formatPValue(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  if (value < 0.0001) return value.toExponential(2);
  return value.toFixed(4);
}

export function formatMedianBound(value: number | null, status: 'reached' | 'not_reached'): string {
  if (status === 'not_reached' || value === null || !Number.isFinite(value)) return 'NR';
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

export function formatMedianSummary(median: SurvivalMedianEstimate, unit: string): string {
  const center = formatMedianBound(median.value, median.status);
  const lo = formatMedianBound(median.ci_lower, median.ci_lower_status);
  const hi = formatMedianBound(median.ci_upper, median.ci_upper_status);
  return `${center} (95% CI: ${lo}–${hi}) ${unit}`;
}

export function translateReason(reason: string | null): string {
  if (!reason) return '不可估计';
  const map: Record<string, string> = {
    missing_covariate_values: '协变量存在缺失值（未静默删行）',
    zero_events_in_arm: '至少一臂事件数为 0',
    rank_deficient_design_matrix: '协变量设计矩阵秩亏或完全共线',
    complete_or_quasi_complete_separation: '存在完全或准完全分离',
    singular_information_matrix: '信息矩阵奇异，无法求逆',
    non_convergence: '数值迭代未收敛',
    non_finite_estimate: '估计值出现非有限数',
    no_events: '两臂均无事件发生',
    zero_variance: 'Log-rank 超几何方差为 0',
    singular_ph_information: 'PH 检验有效信息矩阵奇异',
  };
  if (reason.startsWith('cox_not_estimable:')) {
    const inner = reason.slice('cox_not_estimable:'.length);
    return `Cox 不可估计（${map[inner] || inner}）`;
  }
  return map[reason] || reason;
}

function buildStepPath(
  curve: SurvivalCurvePoint[],
  xScale: (t: number) => number,
  yScale: (s: number) => number,
  field: 'survival' | 'ci_lower' | 'ci_upper',
  maxTime: number,
): string {
  if (curve.length === 0) return '';
  const parts: string[] = [];
  parts.push(`M ${xScale(curve[0].time).toFixed(2)} ${yScale(curve[0][field]).toFixed(2)}`);
  for (let i = 1; i < curve.length; i += 1) {
    const prevY = yScale(curve[i - 1][field]);
    const nextX = xScale(curve[i].time);
    const nextY = yScale(curve[i][field]);
    parts.push(`L ${nextX.toFixed(2)} ${prevY.toFixed(2)}`);
    parts.push(`L ${nextX.toFixed(2)} ${nextY.toFixed(2)}`);
  }
  const last = curve[curve.length - 1];
  if (last.time < maxTime) {
    parts.push(`L ${xScale(maxTime).toFixed(2)} ${yScale(last[field]).toFixed(2)}`);
  }
  return parts.join(' ');
}

function buildCiPolygonPoints(
  curve: SurvivalCurvePoint[],
  xScale: (t: number) => number,
  yScale: (s: number) => number,
  maxTime: number,
): string {
  if (curve.length === 0) return '';
  const upperPts: Array<[number, number]> = [];
  const lowerPts: Array<[number, number]> = [];
  for (let i = 0; i < curve.length; i += 1) {
    const cur = curve[i];
    const x = xScale(cur.time);
    if (i > 0) {
      upperPts.push([x, yScale(curve[i - 1].ci_upper)]);
      lowerPts.push([x, yScale(curve[i - 1].ci_lower)]);
    }
    upperPts.push([x, yScale(cur.ci_upper)]);
    lowerPts.push([x, yScale(cur.ci_lower)]);
  }
  const last = curve[curve.length - 1];
  if (last.time < maxTime) {
    const xEnd = xScale(maxTime);
    upperPts.push([xEnd, yScale(last.ci_upper)]);
    lowerPts.push([xEnd, yScale(last.ci_lower)]);
  }
  const combined = [...upperPts, ...lowerPts.reverse()];
  return combined.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(' ');
}

export function buildKmRiskSvg(result: SurvivalResultV1, style: SurvivalChartStyle): string {
  const palette = SURVIVAL_PALETTES[style.palette];
  const width = 820;
  const plotLeft = 108;
  const plotRight = 780;
  const plotTop = 64;
  const plotBottom = 354;
  const plotW = plotRight - plotLeft;
  const plotH = plotBottom - plotTop;
  const riskTop = 418;
  const height = 508;

  const riskTimes = result.risk_table.times.length > 0 ? result.risk_table.times : [0];
  const curveMax = Math.max(
    ...result.arms.flatMap((a) => a.curve.map((pt) => pt.time)),
    ...riskTimes,
    1,
  );
  const maxTime = curveMax > 0 ? curveMax : 1;

  const xScale = (t: number) => plotLeft + (t / maxTime) * plotW;
  const yScale = (s: number) => plotBottom - s * plotH;

  const yTicks = [0, 0.25, 0.5, 0.75, 1.0];
  const lines: string[] = [];

  lines.push(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" data-result-id="${escapeXml(result.result_id)}" style="background:#FFFFFF;font-family:Inter,-apple-system,BlinkMacSystemFont,sans-serif;">`,
  );
  lines.push(`<rect x="0" y="0" width="${width}" height="${height}" fill="#FFFFFF" />`);

  // Title & subtitle
  lines.push(
    `<text x="${plotLeft}" y="28" font-size="16" font-weight="700" fill="#0D0D0D">${escapeXml(style.title)}</text>`,
  );
  const subtitle = `${result.configuration.analysis_population} · 起算点: ${result.configuration.time_origin} · 截止: ${result.configuration.observation_cutoff}`;
  lines.push(
    `<text x="${plotLeft}" y="46" font-size="11" fill="#525252">${escapeXml(subtitle)}</text>`,
  );

  // Gridlines
  if (style.showGrid) {
    for (const yt of yTicks) {
      const y = yScale(yt);
      lines.push(
        `<line x1="${plotLeft}" y1="${y.toFixed(2)}" x2="${plotRight}" y2="${y.toFixed(2)}" stroke="#E5E7EB" stroke-width="1" />`,
      );
    }
    for (const xt of riskTimes) {
      const x = xScale(xt);
      lines.push(
        `<line x1="${x.toFixed(2)}" y1="${plotTop}" x2="${x.toFixed(2)}" y2="${plotBottom}" stroke="#F3F4F6" stroke-width="1" />`,
      );
    }
  }

  // Median 0.5 dashed reference line
  if (style.showMedianLines) {
    const yHalf = yScale(0.5);
    lines.push(
      `<line x1="${plotLeft}" y1="${yHalf.toFixed(2)}" x2="${plotRight}" y2="${yHalf.toFixed(2)}" stroke="#9CA3AF" stroke-width="1" stroke-dasharray="4 4" />`,
    );
  }

  // CI ribbons & step curves
  const armColors = [palette.reference, palette.comparison];
  const bandColors = [palette.referenceBand, palette.comparisonBand];
  const armLabels = [style.referenceLegend, style.comparisonLegend];

  result.arms.forEach((arm: SurvivalArmSummary, idx: number) => {
    const stroke = armColors[idx] || '#0D0D0D';
    const band = bandColors[idx] || 'rgba(13,13,13,0.12)';
    if (style.showCiBand) {
      const pts = buildCiPolygonPoints(arm.curve, xScale, yScale, maxTime);
      if (pts) {
        lines.push(`<polygon points="${pts}" fill="${band}" stroke="none" />`);
      }
    }
    const pathD = buildStepPath(arm.curve, xScale, yScale, 'survival', maxTime);
    if (pathD) {
      lines.push(
        `<path d="${pathD}" fill="none" stroke="${stroke}" stroke-width="2.4" stroke-linejoin="miter" />`,
      );
    }
    if (style.showCensorTicks) {
      for (const pt of arm.curve) {
        if (pt.n_censored > 0) {
          const cx = xScale(pt.time);
          const cy = yScale(pt.survival);
          lines.push(
            `<line x1="${cx.toFixed(2)}" y1="${(cy - 4.5).toFixed(2)}" x2="${cx.toFixed(2)}" y2="${(cy + 4.5).toFixed(2)}" stroke="${stroke}" stroke-width="1.6" />`,
          );
        }
      }
    }
    if (style.showMedianLines && arm.median.status === 'reached' && arm.median.value !== null) {
      const mx = xScale(arm.median.value);
      lines.push(
        `<line x1="${mx.toFixed(2)}" y1="${yScale(0.5).toFixed(2)}" x2="${mx.toFixed(2)}" y2="${plotBottom}" stroke="${stroke}" stroke-width="1.1" stroke-dasharray="3 3" opacity="0.7" />`,
      );
    }
  });

  // Axes
  lines.push(
    `<line x1="${plotLeft}" y1="${plotTop}" x2="${plotLeft}" y2="${plotBottom}" stroke="#0D0D0D" stroke-width="1.4" />`,
  );
  lines.push(
    `<line x1="${plotLeft}" y1="${plotBottom}" x2="${plotRight}" y2="${plotBottom}" stroke="#0D0D0D" stroke-width="1.4" />`,
  );

  // Y ticks & label
  for (const yt of yTicks) {
    const y = yScale(yt);
    lines.push(
      `<line x1="${plotLeft - 5}" y1="${y.toFixed(2)}" x2="${plotLeft}" y2="${y.toFixed(2)}" stroke="#0D0D0D" stroke-width="1.2" />`,
    );
    lines.push(
      `<text x="${plotLeft - 10}" y="${(y + 4).toFixed(2)}" text-anchor="end" font-size="11" fill="#262626">${(yt * 100).toFixed(0)}%</text>`,
    );
  }
  lines.push(
    `<text x="26" y="${((plotTop + plotBottom) / 2).toFixed(2)}" text-anchor="middle" font-size="12" font-weight="600" fill="#0D0D0D" transform="rotate(-90 26 ${((plotTop + plotBottom) / 2).toFixed(2)})">生存概率 S(t)</text>`,
  );

  // X ticks & label
  for (const xt of riskTimes) {
    const x = xScale(xt);
    lines.push(
      `<line x1="${x.toFixed(2)}" y1="${plotBottom}" x2="${x.toFixed(2)}" y2="${plotBottom + 5}" stroke="#0D0D0D" stroke-width="1.2" />`,
    );
    const label = formatAxisTime(xt);
    lines.push(
      `<text x="${x.toFixed(2)}" y="${plotBottom + 19}" text-anchor="middle" font-size="11" fill="#262626">${escapeXml(label)}</text>`,
    );
  }
  lines.push(
    `<text x="${((plotLeft + plotRight) / 2).toFixed(2)}" y="${plotBottom + 38}" text-anchor="middle" font-size="12" font-weight="600" fill="#0D0D0D">时间 (${escapeXml(result.configuration.time_unit)})</text>`,
  );

  // Legend box
  const legW = 225;
  const legH = 56;
  const legX = style.legendPosition === 'top-right' ? plotRight - legW - 10 : plotLeft + 12;
  const legY = style.legendPosition === 'top-right' ? plotTop + 10 : plotBottom - legH - 12;
  lines.push(
    `<rect x="${legX}" y="${legY}" width="${legW}" height="${legH}" rx="4" fill="#FFFFFF" fill-opacity="0.92" stroke="#D4D4D4" stroke-width="1" />`,
  );
  result.arms.forEach((arm, idx) => {
    const rowY = legY + 20 + idx * 22;
    const stroke = armColors[idx] || '#0D0D0D';
    const label = `${armLabels[idx] || arm.arm} (n=${arm.n}, evt=${arm.events})`;
    lines.push(
      `<line x1="${legX + 10}" y1="${rowY - 4}" x2="${legX + 32}" y2="${rowY - 4}" stroke="${stroke}" stroke-width="2.5" />`,
    );
    lines.push(
      `<text x="${legX + 40}" y="${rowY}" font-size="11" font-weight="500" fill="#0D0D0D">${escapeXml(label)}</text>`,
    );
  });

  // Log-rank badge
  const lrText =
    result.logrank.status === 'ok'
      ? `Log-rank χ² = ${formatNum(result.logrank.chi2, 3)}, P = ${formatPValue(result.logrank.p_value)}`
      : `Log-rank: 不可估计 (${translateReason(result.logrank.reason)})`;
  const badgeY = style.legendPosition === 'top-right' ? plotBottom - 16 : plotTop + 20;
  const badgeX = style.legendPosition === 'top-right' ? plotLeft + 14 : plotRight - 14;
  const badgeAnchor = style.legendPosition === 'top-right' ? 'start' : 'end';
  lines.push(
    `<text x="${badgeX}" y="${badgeY}" text-anchor="${badgeAnchor}" font-size="11.5" font-weight="600" fill="#0D0D0D">${escapeXml(lrText)}</text>`,
  );

  // Synchronized Number-at-Risk table
  lines.push(
    `<text x="${plotLeft - 8}" y="${riskTop}" text-anchor="end" font-size="11" font-weight="700" fill="#0D0D0D">在险人数 N(t-)</text>`,
  );
  lines.push(
    `<line x1="${plotLeft}" y1="${riskTop + 6}" x2="${plotRight}" y2="${riskTop + 6}" stroke="#E5E7EB" stroke-width="1" />`,
  );
  result.risk_table.arms.forEach((armRow, idx) => {
    const rowY = riskTop + 26 + idx * 24;
    const stroke = armColors[idx] || '#0D0D0D';
    const armText = armLabels[idx] || armRow.label || armRow.arm;
    lines.push(
      `<text x="${plotLeft - 8}" y="${rowY}" text-anchor="end" font-size="11" font-weight="600" fill="${stroke}">${escapeXml(armText)}</text>`,
    );
    for (const entry of armRow.entries) {
      const x = xScale(entry.time);
      lines.push(
        `<text x="${x.toFixed(2)}" y="${rowY}" text-anchor="middle" font-size="11" fill="#171717">${entry.n_at_risk}</text>`,
      );
    }
  });

  // Result ID provenance footer
  lines.push(
    `<text x="${plotLeft}" y="${height - 10}" font-size="9.5" fill="#737373">Result ID: ${escapeXml(result.result_id)} · Greenwood log-log 95% CI · 0.5 平台中点</text>`,
  );

  lines.push('</svg>');
  return lines.join('\n');
}

export function buildForestSvg(result: SurvivalResultV1, style: SurvivalChartStyle): string {
  const palette = SURVIVAL_PALETTES[style.palette];
  const coeffs = result.cox.coefficients.filter(
    (c) => c.status === 'ok' && c.hr !== null && c.ci_lower !== null && c.ci_upper !== null,
  );
  const width = 820;
  const rowH = 38;
  const headerH = 74;
  const footerH = 44;
  const height = headerH + Math.max(1, coeffs.length) * rowH + footerH;

  const plotLeft = 320;
  const plotRight = 600;
  const plotW = plotRight - plotLeft;

  const logValues = coeffs.flatMap((c) => [
    Math.log(Math.max(1e-6, c.ci_lower!)),
    Math.log(Math.max(1e-6, c.ci_upper!)),
    Math.log(Math.max(1e-6, c.hr!)),
  ]);
  const minLog = Math.min(-0.8, ...logValues, 0);
  const maxLog = Math.max(0.8, ...logValues, 0);
  const pad = Math.max(0.25, (maxLog - minLog) * 0.12);
  const loLog = minLog - pad;
  const hiLog = maxLog + pad;
  const xForHr = (hr: number) => plotLeft + ((Math.log(Math.max(1e-6, hr)) - loLog) / (hiLog - loLog)) * plotW;

  const lines: string[] = [];
  lines.push(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" data-result-id="${escapeXml(result.result_id)}" style="background:#FFFFFF;font-family:Inter,-apple-system,BlinkMacSystemFont,sans-serif;">`,
  );
  lines.push(`<rect x="0" y="0" width="${width}" height="${height}" fill="#FFFFFF" />`);
  lines.push(
    `<text x="20" y="28" font-size="15" font-weight="700" fill="#0D0D0D">${escapeXml(result.configuration.endpoint_name)} 调整 Cox 回归森林图 (Efron · Wald 95% CI)</text>`,
  );
  lines.push(
    `<text x="20" y="54" font-size="11" font-weight="700" fill="#404040">协变量 / 对比</text>`,
  );
  lines.push(
    `<text x="${((plotLeft + plotRight) / 2).toFixed(2)}" y="54" text-anchor="middle" font-size="11" font-weight="700" fill="#404040">Hazard Ratio (log scale)</text>`,
  );
  lines.push(
    `<text x="618" y="54" font-size="11" font-weight="700" fill="#404040">HR (95% CI)</text>`,
  );
  lines.push(
    `<text x="795" y="54" text-anchor="end" font-size="11" font-weight="700" fill="#404040">Wald P</text>`,
  );
  lines.push(`<line x1="20" y1="62" x2="800" y2="62" stroke="#0D0D0D" stroke-width="1.2" />`);

  // Vertical HR = 1.0 reference line
  const xOne = xForHr(1.0);
  const bodyBottom = headerH + Math.max(1, coeffs.length) * rowH;
  lines.push(
    `<line x1="${xOne.toFixed(2)}" y1="64" x2="${xOne.toFixed(2)}" y2="${bodyBottom}" stroke="#9CA3AF" stroke-width="1.2" stroke-dasharray="4 3" />`,
  );

  coeffs.forEach((coef, idx) => {
    const cy = headerH + idx * rowH + rowH / 2;
    const color = coef.is_arm_effect ? palette.comparison : palette.reference;
    const xLo = xForHr(coef.ci_lower!);
    const xHi = xForHr(coef.ci_upper!);
    const xHr = xForHr(coef.hr!);
    lines.push(
      `<text x="20" y="${(cy + 4).toFixed(2)}" font-size="11.5" font-weight="${coef.is_arm_effect ? '700' : '400'}" fill="#0D0D0D">${escapeXml(coef.label)}</text>`,
    );
    lines.push(
      `<line x1="${xLo.toFixed(2)}" y1="${cy.toFixed(2)}" x2="${xHi.toFixed(2)}" y2="${cy.toFixed(2)}" stroke="${color}" stroke-width="2" />`,
    );
    lines.push(
      `<line x1="${xLo.toFixed(2)}" y1="${(cy - 4).toFixed(2)}" x2="${xLo.toFixed(2)}" y2="${(cy + 4).toFixed(2)}" stroke="${color}" stroke-width="1.6" />`,
    );
    lines.push(
      `<line x1="${xHi.toFixed(2)}" y1="${(cy - 4).toFixed(2)}" x2="${xHi.toFixed(2)}" y2="${(cy + 4).toFixed(2)}" stroke="${color}" stroke-width="1.6" />`,
    );
    lines.push(
      `<rect x="${(xHr - 4.5).toFixed(2)}" y="${(cy - 4.5).toFixed(2)}" width="9" height="9" fill="${color}" />`,
    );
    const hrLabel = `${formatNum(coef.hr, 3)} (${formatNum(coef.ci_lower, 3)}–${formatNum(coef.ci_upper, 3)})`;
    lines.push(
      `<text x="618" y="${(cy + 4).toFixed(2)}" font-size="11" fill="#171717">${escapeXml(hrLabel)}</text>`,
    );
    lines.push(
      `<text x="795" y="${(cy + 4).toFixed(2)}" text-anchor="end" font-size="11" fill="#171717">${escapeXml(formatPValue(coef.p_value))}</text>`,
    );
  });

  // X axis reference ticks (0.25, 0.5, 1, 2, 4 within range)
  lines.push(`<line x1="${plotLeft}" y1="${bodyBottom}" x2="${plotRight}" y2="${bodyBottom}" stroke="#0D0D0D" stroke-width="1" />`);
  for (const tick of [0.1, 0.25, 0.5, 1, 2, 4, 8]) {
    const lTick = Math.log(tick);
    if (lTick >= loLog && lTick <= hiLog) {
      const tx = xForHr(tick);
      lines.push(`<line x1="${tx.toFixed(2)}" y1="${bodyBottom}" x2="${tx.toFixed(2)}" y2="${bodyBottom + 4}" stroke="#0D0D0D" stroke-width="1" />`);
      lines.push(`<text x="${tx.toFixed(2)}" y="${bodyBottom + 16}" text-anchor="middle" font-size="10" fill="#525252">${tick}</text>`);
    }
  }
  lines.push(
    `<text x="20" y="${height - 10}" font-size="9.5" fill="#737373">Result ID: ${escapeXml(result.result_id)} · n=${result.cox.model_set_n}, events=${result.cox.events_in_model}</text>`,
  );
  lines.push('</svg>');
  return lines.join('\n');
}

export function triggerFileDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export function exportSvgMarkup(svgMarkup: string, filename: string): void {
  const blob = new Blob([svgMarkup], { type: 'image/svg+xml;charset=utf-8' });
  triggerFileDownload(blob, filename);
}

export async function exportPngFromSvg(
  svgMarkup: string,
  filename: string,
  scale = 2,
): Promise<void> {
  const widthMatch = /width="(\d+)"/.exec(svgMarkup);
  const heightMatch = /height="(\d+)"/.exec(svgMarkup);
  const width = widthMatch ? Number(widthMatch[1]) : 820;
  const height = heightMatch ? Number(heightMatch[1]) : 508;

  const svgBlob = new Blob([svgMarkup], { type: 'image/svg+xml;charset=utf-8' });
  const svgUrl = URL.createObjectURL(svgBlob);
  try {
    const image = new Image();
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve();
      image.onerror = () => reject(new Error('SVG 转 PNG 渲染失败'));
      image.src = svgUrl;
    });
    const canvas = document.createElement('canvas');
    canvas.width = width * scale;
    canvas.height = height * scale;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('浏览器不支持 Canvas 2D 导出');
    ctx.fillStyle = '#FFFFFF';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.scale(scale, scale);
    ctx.drawImage(image, 0, 0, width, height);
    const pngBlob = await new Promise<Blob>((resolve, reject) => {
      if (typeof canvas.toBlob === 'function') {
        canvas.toBlob((blob) => {
          if (blob) resolve(blob);
          else reject(new Error('PNG 编码失败'));
        }, 'image/png');
      } else {
        reject(new Error('Canvas.toBlob 不可用'));
      }
    });
    triggerFileDownload(pngBlob, filename);
  } finally {
    URL.revokeObjectURL(svgUrl);
  }
}
