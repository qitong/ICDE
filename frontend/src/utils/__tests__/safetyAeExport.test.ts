import assert from 'node:assert/strict';
import { it } from 'node:test';
import type { SafetyAeRow, SafetyAeSummary } from '../../types/safetyAe';
import { safetyAeSummaryCsv } from '../safetyAeExport';

const adsl = { dataset_id: 'SYN-ADSL', file_id: 'SYN-ADSL.csv', raw_sha256: 'SYN-sha', mapped_codebook_digest: 'SYN-digest' };
const adae = { ...adsl, dataset_id: 'SYN-ADAE', file_id: 'SYN-ADAE.csv' };
const row: SafetyAeRow = {
  subset: 'All', level: 'PT', SOC: '胃肠系统疾病', PT: '恶心, "SYN"',
  arms: {
    A: {
      N: 20, n: 0, E: 0, percent: 0, subject_max_grade_counts: {}, risk_days_B: 7300, denominator_py: 20,
      eair: { status: 'estimable', reason: null, rate_per_100_py: 0, lower: 0, upper: 18.45 },
    },
    B: {
      N: 20, n: 1, E: 2, percent: 5, subject_max_grade_counts: { '3': 1 }, risk_days_B: 7190, denominator_py: 19.68,
      eair: { status: 'estimable', reason: null, rate_per_100_py: 5.08, lower: 0.12, upper: 28.31 },
    },
  },
  comparison: {
    status: 'estimable', reason: null, direction: 'A-B',
    risk_difference: { risk_difference: -0.05, lower: -0.23, upper: 0.12, method: 'Newcombe-Wilson' },
    fisher_two_sided_p: 1,
  },
};

const summary: SafetyAeSummary = {
  schema_version: 'icde.safety-ae-summary.v1', result_id: 'SYN-RESULT', project_id: 'SYN-PROJECT',
  sources: { adsl, adae },
  configuration: {
    adsl_file_id: adsl.file_id, adae_dataset_id: adae.dataset_id, adae_file_id: adae.file_id,
    adsl_subject: 'USUBJID', adae_subject: 'USUBJID', arm: 'ARM', soc: 'SOC', pt: 'PT',
    grade: 'AETOXGR', teae_flag: 'TRTEMFL', teae_true_values: ['Y'], sae_flag: 'AESER', sae_true_values: ['Y'],
    eair_mode: 'B', start: 'TRTSDT', censor: 'EOSDT', onset: 'AESTDT',
  },
  arm_order: ['B', 'A'], mode: 'B', denominator_label: 'term-specific first-event censored risk time',
  method: {}, rows: [row],
};

it('keeps the C34 CSV column order, arm order, BOM, CRLF, and numeric units', () => {
  const { denominator_label: label } = summary;
  const actual = safetyAeSummaryCsv(summary);
  const [header, armB, armA, ending] = actual.split('\r\n');
  assert.equal(actual.split('\r\n').length, 4);
  assert.equal(ending, '');
  assert.equal(header, '\uFEFF"result_id","mode","denominator_label","subset","level","SOC","PT","arm",'
    + '"N","n","E","percent","max_grade_1","max_grade_2","max_grade_3","max_grade_4","max_grade_5",'
    + '"risk_days_B","denominator_py","eair_status","eair_reason","eair_per_100_py",'
    + '"garwood_95_lower","garwood_95_upper","comparison_status","comparison_reason","rd_direction",'
    + '"risk_difference","newcombe_wilson_95_lower","newcombe_wilson_95_upper","fisher_two_sided_p"');
  const prefix = `"SYN-RESULT","B","${label}","All","PT","胃肠系统疾病","恶心, ""SYN""",`;
  const comparison = '"estimable",,"A-B",-0.05,-0.23,0.12,1';
  assert.equal(armB, prefix + '"B",20,1,2,5,0,0,1,0,0,7190,19.68,"estimable",,5.08,0.12,28.31,' + comparison);
  assert.equal(armA, prefix + '"A",20,0,0,0,0,0,0,0,0,7300,20,"estimable",,0,0,18.45,' + comparison);
});

it('escapes formula-like aggregate text and control prefixes while keeping numeric negatives numeric', () => {
  const terms = ['=1+1', ' +SUM(1,2)', '-SYN', '@SYN', '\tSYN', '\rSYN', '\nSYN', '\uFEFF=1', '=IF("SYN")'];
  const actual = safetyAeSummaryCsv({
    ...summary,
    rows: terms.map((pt) => ({ ...row, PT: pt })),
  });
  for (const term of terms) {
    const quoted = term.replaceAll('"', '""');
    assert.ok(actual.includes(`,"'${quoted}","B",`), JSON.stringify(term));
    assert.ok(!actual.includes(`,"${quoted}","B",`), JSON.stringify(term));
  }
  assert.ok(actual.includes(',"A-B",-0.05,-0.23,0.12,1\r\n'));
});

it('exports unavailable estimates as blank fields and keeps valid zero numeric fields', () => {
  const unavailable: SafetyAeRow = {
    ...row,
    arms: { A: { ...row.arms.A, risk_days_B: null, denominator_py: 0,
      eair: { status: 'not_estimable', reason: 'non_positive_exposure', rate_per_100_py: null, lower: null, upper: null },
    } },
    comparison: { status: 'not_estimable', reason: 'requires_two_arms', direction: null, risk_difference: null,
      fisher_two_sided_p: null },
  };
  const [, data] = safetyAeSummaryCsv({ ...summary, mode: 'A', arm_order: ['A'], rows: [unavailable] }).split('\r\n');
  assert.ok(data.endsWith(
    ',"A",20,0,0,0,0,0,0,0,0,,0,"not_estimable","non_positive_exposure",,,,"not_estimable","requires_two_arms",,,,,',
  ));
});
