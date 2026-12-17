import { describe, it, expect } from 'vitest';
import { compareCodebooks } from '../codebookCompare';
import type { DatasetVariableProfile } from '../../types';

describe('CodebookCompare', () => {
  const baseVar: DatasetVariableProfile = {
    column_name: 'Age',
    label: 'Patient Age',
    data_type: 'number',
    unit: 'years',
    clinical_role: 'covariate',
    value_labels: [],
    explicit_missing_codes: ['-99'],
    non_null_count: 10,
    total_count: 10,
    missing_count: 0,
    unique_count: 5,
    top_frequencies: [],
    quantiles: null
  };

  it('identifies identical variables', () => {
    const currentVar = { ...baseVar };
    const diffs = compareCodebooks([baseVar], [currentVar]);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('identical');
  });

  it('detects added variables', () => {
    const diffs = compareCodebooks([], [baseVar]);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('added');
  });

  it('detects removed variables', () => {
    const diffs = compareCodebooks([baseVar], []);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('removed');
  });

  it('detects modified labels', () => {
    const currentVar = { ...baseVar, label: 'Modified Age' };
    const diffs = compareCodebooks([baseVar], [currentVar]);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('modified');
    expect(diffs[0].changes).toContain('label');
  });

  it('detects modified value labels', () => {
    const currentVar = { ...baseVar, value_labels: [{ code: '1', meaning: 'One' }] };
    const diffs = compareCodebooks([baseVar], [currentVar]);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('modified');
    expect(diffs[0].changes).toContain('value_labels');
  });

  it('ignores value labels order', () => {
    const b = { ...baseVar, value_labels: [{ code: '1', meaning: 'One' }, { code: '2', meaning: 'Two' }] };
    const c = { ...baseVar, value_labels: [{ code: '2', meaning: 'Two' }, { code: '1', meaning: 'One' }] };
    const diffs = compareCodebooks([b], [c]);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('identical');
  });

  it('ignores missing codes order', () => {
    const b = { ...baseVar, explicit_missing_codes: ['-99', '-98'] };
    const c = { ...baseVar, explicit_missing_codes: ['-98', '-99'] };
    const diffs = compareCodebooks([b], [c]);
    expect(diffs).toHaveLength(1);
    expect(diffs[0].status).toBe('identical');
  });
});
