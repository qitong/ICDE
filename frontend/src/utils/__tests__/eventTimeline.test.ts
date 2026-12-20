import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import {
  isFreeTextType,
  preferredDateColumn,
  preferredEventLabelColumn,
  preferredJoinColumn,
} from '../eventTimeline';

describe('event timeline column defaults', () => {
  const columns = [
    { column_name: 'SUBJID', effective_data_type: 'identifier', clinical_role: 'primary_key' },
    { column_name: 'STARTDT', effective_data_type: 'date', clinical_role: 'visit_time' },
    { column_name: 'AETERM', effective_data_type: 'text', clinical_role: 'general' },
    { column_name: 'AEDECOD', effective_data_type: 'categorical', clinical_role: 'general' },
  ];

  it('keeps free text out of the default event label', () => {
    assert.equal(isFreeTextType('text'), true);
    assert.equal(preferredJoinColumn(columns, 'SUBJID'), 'SUBJID');
    assert.equal(preferredDateColumn(columns), 'STARTDT');
    assert.equal(preferredEventLabelColumn(columns, 'SUBJID'), 'AEDECOD');
  });
});
