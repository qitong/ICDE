import type { DatasetVariableProfile } from '../types';

export type DiffStatus = 'added' | 'removed' | 'modified' | 'identical';

export interface CodebookDiffItem {
  status: DiffStatus;
  columnName: string;
  currentProfile?: DatasetVariableProfile;
  baseProfile?: DatasetVariableProfile;
  changes: string[]; // List of fields that changed
}

// Order-agnostic deep compare for sets
function isStringArrayEqualUnordered(a: string[], b: string[]) {
  if (a.length !== b.length) return false;
  const setB = new Set(b);
  return a.every((item) => setB.has(item));
}

// Compare value labels ignoring order
function isValueLabelsEqual(
  a: Array<{ code: string; meaning: string }>,
  b: Array<{ code: string; meaning: string }>
) {
  if (a.length !== b.length) return false;
  // map to code::meaning
  const bSet = new Set(b.map(x => `${x.code}::${x.meaning}`));
  return a.every(x => bSet.has(`${x.code}::${x.meaning}`));
}

export function compareCodebooks(
  baseVars: DatasetVariableProfile[],
  currentVars: DatasetVariableProfile[]
): CodebookDiffItem[] {
  const baseMap = new Map(baseVars.map(v => [v.column_name, v]));
  const currentMap = new Map(currentVars.map(v => [v.column_name, v]));

  const allColumns = new Set([...baseMap.keys(), ...currentMap.keys()]);
  const diffs: CodebookDiffItem[] = [];

  for (const col of Array.from(allColumns)) {
    const baseProfile = baseMap.get(col);
    const currentProfile = currentMap.get(col);

    if (!baseProfile && currentProfile) {
      diffs.push({
        status: 'added',
        columnName: col,
        currentProfile,
        changes: [],
      });
    } else if (baseProfile && !currentProfile) {
      diffs.push({
        status: 'removed',
        columnName: col,
        baseProfile,
        changes: [],
      });
    } else if (baseProfile && currentProfile) {
      const changes: string[] = [];
      if (baseProfile.label !== currentProfile.label) changes.push('label');
      if (baseProfile.data_type !== currentProfile.data_type) changes.push('data_type');
      if (baseProfile.unit !== currentProfile.unit) changes.push('unit');
      if (baseProfile.clinical_role !== currentProfile.clinical_role) changes.push('clinical_role');

      if (!isStringArrayEqualUnordered(baseProfile.explicit_missing_codes, currentProfile.explicit_missing_codes)) {
        changes.push('explicit_missing_codes');
      }

      if (!isValueLabelsEqual(baseProfile.value_labels, currentProfile.value_labels)) {
        changes.push('value_labels');
      }

      diffs.push({
        status: changes.length > 0 ? 'modified' : 'identical',
        columnName: col,
        baseProfile,
        currentProfile,
        changes,
      });
    }
  }

  // Preserve stable column order:
  // Base columns in original order, then any new current columns not in base
  const orderedDiffs: CodebookDiffItem[] = [];
  const processed = new Set<string>();

  for (const b of baseVars) {
    const diff = diffs.find(d => d.columnName === b.column_name);
    if (diff) {
      orderedDiffs.push(diff);
      processed.add(b.column_name);
    }
  }

  for (const c of currentVars) {
    if (!processed.has(c.column_name)) {
      const diff = diffs.find(d => d.columnName === c.column_name);
      if (diff) {
        orderedDiffs.push(diff);
      }
    }
  }

  return orderedDiffs;
}
