import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { compareCodebooks } from '../codebookCompare';
import type { DatasetVariableProfile } from '../../types';

describe('CodebookCompare', () => {
  const baseVar: DatasetVariableProfile = {
    id: '1', dataset_id: 'd1', file_id: 'f1', column_order: 1, inferred_data_type: 'numeric',
    is_type_overridden: false, description: null,
    null_missing_count: 0, sentinel_missing_count: 0, missing_rate: 0, unparseable_count: 0, frequencies: null, other_count: 0,
    column_name: 'Age',
    label: 'Patient Age',
    effective_data_type: 'numeric',
    unit: 'years',
    clinical_role: 'baseline_covariate',
    value_labels: null,
    missing_codes: ['-99'],
    non_null_count: 10,
    total_count: 10,
    missing_count: 0,
    unique_count: 5,
    quantiles: null
  };

  it('identifies identical variables', () => {
    const currentVar = { ...baseVar };
    const diffs = compareCodebooks([baseVar], [currentVar]);
    assert.equal(diffs.length, 1);
    assert.equal(diffs[0].status, 'identical');
  });

  it('detects added variables', () => {
    const diffs = compareCodebooks([], [baseVar]);
    assert.equal(diffs.length, 1);
    assert.equal(diffs[0].status, 'added');
  });

  it('detects removed variables', () => {
    const diffs = compareCodebooks([baseVar], []);
    assert.equal(diffs.length, 1);
    assert.equal(diffs[0].status, 'removed');
  });

  it('detects modified labels', () => {
    const currentVar = { ...baseVar, label: 'Modified Age' };
    const diffs = compareCodebooks([baseVar], [currentVar]);
    assert.equal(diffs.length, 1);
    assert.equal(diffs[0].status, 'modified');
    assert.ok(diffs[0].changes.includes('label'));
  });

  it('detects modified value labels', () => {
    const currentVar = { ...baseVar, value_labels: { '1': 'One' } };
    const diffs = compareCodebooks([baseVar], [currentVar]);
    assert.equal(diffs.length, 1);
    assert.equal(diffs[0].status, 'modified');
    assert.ok(diffs[0].changes.includes('value_labels'));
  });

  it('ignores missing codes order', () => {
    const b = { ...baseVar, missing_codes: ['-99', '-98'] };
    const c = { ...baseVar, missing_codes: ['-98', '-99'] };
    const diffs = compareCodebooks([b], [c]);
    assert.equal(diffs.length, 1);
    assert.equal(diffs[0].status, 'identical');
  });
});
