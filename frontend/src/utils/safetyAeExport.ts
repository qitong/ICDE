import type { SafetyAeSummary } from '../types/safetyAe';

function csvCell(value: string | number | null) {
  if (value === null) return '';
  if (typeof value === 'number') return String(value);
  // Spreadsheet applications may treat even quoted fields as formulas.
  const safe = /^(?:\s*[=+\-@]|[\t\r\n])/.test(value) ? `'${value}` : value;
  return `"${safe.replaceAll('"', '""')}"`;
}

export function safetyAeSummaryCsv(summary: SafetyAeSummary) {
  const headers = [
    'result_id', 'mode', 'denominator_label', 'subset', 'level', 'SOC', 'PT', 'arm', 'N', 'n', 'E',
    'percent', 'max_grade_1', 'max_grade_2', 'max_grade_3', 'max_grade_4', 'max_grade_5',
    'risk_days_B', 'denominator_py', 'eair_status', 'eair_reason', 'eair_per_100_py',
    'garwood_95_lower', 'garwood_95_upper', 'comparison_status', 'comparison_reason', 'rd_direction',
    'risk_difference', 'newcombe_wilson_95_lower', 'newcombe_wilson_95_upper', 'fisher_two_sided_p',
  ];
  const rows = summary.rows.flatMap((row) => summary.arm_order.map((arm) => {
    const cell = row.arms[arm];
    const { comparison } = row;
    const rd = comparison.risk_difference;
    return [
      summary.result_id, summary.mode, summary.denominator_label, row.subset, row.level, row.SOC, row.PT,
      arm, cell.N, cell.n, cell.E, cell.percent,
      ...['1', '2', '3', '4', '5'].map((grade) => cell.subject_max_grade_counts[grade] ?? 0),
      cell.risk_days_B, cell.denominator_py, cell.eair.status, cell.eair.reason, cell.eair.rate_per_100_py,
      cell.eair.lower, cell.eair.upper, comparison.status, comparison.reason, comparison.direction,
      rd?.risk_difference ?? null, rd?.lower ?? null, rd?.upper ?? null, comparison.fisher_two_sided_p,
    ];
  }));
  return '\uFEFF' + [headers, ...rows].map((row) => row.map(csvCell).join(',')).join('\r\n') + '\r\n';
}

export function safetyAeSummaryJson(summary: SafetyAeSummary) {
  return JSON.stringify(summary, null, 2) + '\n';
}
