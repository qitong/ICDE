import type { Table1Metric, Table1ResultV1 } from '../types/table1Result';

export interface Table1DisplayRow { label: string; cells: string[] }
export interface Table1Display { headers: string[]; rows: Table1DisplayRow[]; notes: string[] }

const number = (value: number | null, digits = 2): string => value === null ? 'N/A' :
  new Intl.NumberFormat('en-US', { maximumFractionDigits: digits, minimumFractionDigits: digits }).format(value);
const metric = (item: Table1Metric): string => item.status === 'ok' ? number(item.value, 6) : 'N/A';
const reasonText: Record<string, string> = {
  positive_level_required: '未显式选择阳性等级',
  low_n: '有效人数不足', zero_variance: '两臂方差为零', nonfinite: '计算结果非有限',
  constant_or_empty: '常量或无有效观察', expected_below_5: '期望频数低于 5',
  single_valid_numeric: '单人有效数值保护', single_arm: '只有一组', multiarm: '多臂推断待下一版',
  multicategory: '多类别 SMD 待下一版', method_unconfirmed: '方法尚未逐列确认', display_off: '未开启显示',
};
const safeTsv = (cell: string): string => {
  const flat = cell.replace(/[\t\r\n]/g, ' ');
  if (/^-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/.test(flat)) return flat;
  return /^[\s]*[=+@-]/.test(flat) ? `'${flat}` : flat;
};
const escapeHtml = (value: string): string => value.replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[c] || c);

export function buildTable1Display(result: Table1ResultV1): Table1Display {
  const options = new Map(result.configuration.variable_options.map(o => [o.column_name, o]));
  const showSmd = result.configuration.variable_options.some(o => o.show_smd);
  const showP = result.configuration.variable_options.some(o => o.p_enabled && o.method_confirmed);
  const headers = ['变量 / 统计量', `Total (N=${result.total_n})`,
    ...result.groups.map(g => `${g.label || g.value} (N=${g.n})`),
    ...(showSmd ? ['SMD'] : []), ...(showP ? ['P'] : [])];
  const rows: Table1DisplayRow[] = [];
  const append = (label: string, values: string[], smd = '', p = '') => {
    rows.push({ label, cells: [...values, ...(showSmd ? [smd] : []), ...(showP ? [p] : [])] });
  };
  for (const variable of result.variables) {
    const stats = variable.statistics;
    const title = `${variable.label || variable.column_name}${variable.unit ? ` (${variable.unit})` : ''}`;
    append(`${title} · Missing n (%)`, stats.map(s => `${s.missing_n} (${number(s.missing_percent)}%)`));
    append('有效分母 n', stats.map(s => String(s.valid_n)));
    if (variable.data_type === 'numeric') {
      append('Mean (SD)', stats.map(s => s.mean === null ? 'N/A' : `${number(s.mean)} (${number(s.sd)})`),
        options.get(variable.column_name)?.show_smd ? metric(variable.smd) : '',
        options.get(variable.column_name)?.p_enabled && options.get(variable.column_name)?.method_confirmed ? metric(variable.p) : '');
      append('Median [Q1, Q3]', stats.map(s => s.median === null ? 'N/A' :
        `${number(s.median)} [${number(s.q1)}, ${number(s.q3)}]`));
    } else {
      const categories = [...new Set(stats.flatMap(s => (s.categories || []).map(c => c.value)))].sort();
      for (const [index, level] of categories.entries()) {
        const label = stats.flatMap(s => s.categories || []).find(c => c.value === level)?.label || level;
        append(`${label} n (%)`, stats.map(s => {
          const category = s.categories?.find(c => c.value === level);
          return `${category?.n || 0} (${s.valid_n ? number(category?.percent ?? 0) : 'N/A'}%)`;
        }), index === 0 && options.get(variable.column_name)?.show_smd ? metric(variable.smd) : '',
        index === 0 && options.get(variable.column_name)?.p_enabled && options.get(variable.column_name)?.method_confirmed ? metric(variable.p) : '');
      }
      if (categories.length === 0) append(`${title} · 无有效等级`, stats.map(() => 'N/A'),
        options.get(variable.column_name)?.show_smd ? metric(variable.smd) : '',
        options.get(variable.column_name)?.p_enabled && options.get(variable.column_name)?.method_confirmed ? metric(variable.p) : '');
    }
  }
  const notes = [
    'Missing n(%) 的分母为各列 N；分类等级 n(%) 的分母为该变量各列有效分母 n。缺失不参与 SMD/P。',
    'SMD 方向：排序第一组减第二组；二分类阳性等级见结果配置。仅两臂可估计。',
    'P 均为研究者逐列显式确认的双侧探索性检验，未经多重校正；无自动方法推荐。',
    `方法版本 ${result.method_spec_version}；SciPy ${result.engine.scipy}；结果 ${result.result_id}。`,
    ...result.variables.filter(v => v.smd.positive_level).map(v =>
      `${v.label || v.column_name} SMD 阳性等级：${v.smd.positive_level}；方法：${v.smd.method || '未估计'}`),
    ...result.variables.flatMap(v => [v.smd, v.p]
      .filter(m => m.status !== 'ok')
      .map(m => `${v.label || v.column_name} ${m.metric_id.split('/')[2]}: ${m.status} (${reasonText[m.reason || ''] || m.reason || '无原因'}；${m.reason || 'none'})`)),
    ...result.variables.filter(v => v.p.status === 'ok').map(v =>
      `${v.label || v.column_name} P 方法：${v.p.method}`),
    result.governance_notice,
  ];
  return { headers, rows, notes };
}

export function table1ToTsv(display: Table1Display): string {
  return [display.headers, ...display.rows.map(row => [row.label, ...row.cells])]
    .map(row => row.map(safeTsv).join('\t')).join('\n') + '\n\n' + display.notes.map(safeTsv).join('\n');
}

export function table1ToHtml(display: Table1Display): string {
  const header = display.headers.map(h => `<th scope="col">${escapeHtml(h)}</th>`).join('');
  const rows = display.rows.map(row => `<tr><th scope="row">${escapeHtml(row.label)}</th>${row.cells.map(c =>
    `<td>${escapeHtml(c)}</td>`).join('')}</tr>`).join('');
  const notes = display.notes.map(note => `<p>${escapeHtml(note)}</p>`).join('');
  return `<div><table style="border-collapse:collapse;border-top:2px solid #111;border-bottom:2px solid #111"><thead style="border-bottom:1px solid #111"><tr>${header}</tr></thead><tbody>${rows}</tbody></table>${notes}</div>`;
}
