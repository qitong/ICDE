import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DefineXmlPanel } from '../src/components/workspace/DefineXmlPanel';
import type {
  ApplyDefineXmlParams,
  DefineXmlApplyResponse,
  DefineXmlInspectResponse,
  InspectDefineXmlParams,
} from '../src/services/defineXmlApi';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

interface PendingInspect {
  params: InspectDefineXmlParams;
  resolve: (value: DefineXmlInspectResponse) => void;
  reject: (reason?: unknown) => void;
}

interface PendingApply {
  params: ApplyDefineXmlParams;
  resolve: (value: DefineXmlApplyResponse) => void;
  reject: (reason?: unknown) => void;
}

const mocks = vi.hoisted(() => ({
  inspects: [] as PendingInspect[],
  applies: [] as PendingApply[],
}));

vi.mock('../src/services/defineXmlApi', async () => {
  const actual = await vi.importActual<typeof import('../src/services/defineXmlApi')>(
    '../src/services/defineXmlApi'
  );
  return {
    ...actual,
    inspectDefineXml: (params: InspectDefineXmlParams) =>
      new Promise<DefineXmlInspectResponse>((resolve, reject) => {
        mocks.inspects.push({ params, resolve, reject });
      }),
    applyDefineXml: (params: ApplyDefineXmlParams) =>
      new Promise<DefineXmlApplyResponse>((resolve, reject) => {
        mocks.applies.push({ params, resolve, reject });
      }),
  };
});

function buildInspectResponse(
  overrides: Partial<DefineXmlInspectResponse> = {}
): DefineXmlInspectResponse {
  return {
    schema_version: 'icde.define-xml-inspect.v1',
    read_only: true,
    project_id: 'SYN-PROJ-A',
    dataset_id: 'SYN-DS-A',
    file_id: 'SYN-FILE-A',
    filename: 'SYN_ADSL.xpt',
    define_filename: 'SYN_DEFINE_V21.xml',
    define_sha256: 'a'.repeat(64),
    spec_version: 'v2.1',
    define_version_attr: '2.1.0',
    odm_namespace: 'http://www.cdisc.org/ns/odm/v1.3',
    def_namespace: 'http://www.cdisc.org/ns/def/v2.1',
    matched_item_group_oid: 'IG.ADSL',
    matched_item_group_name: 'ADSL',
    available_item_groups: [
      { oid: 'IG.ADSL', name: 'ADSL', sas_dataset_name: 'ADSL', description: 'Subject Level', variable_count: 3 },
    ],
    codebook_revision: 'sha256:1111111111111111',
    matched_count: 2,
    dataset_only_count: 1,
    dataset_only_columns: ['EXTRA_COL'],
    define_only_count: 1,
    define_only_columns: ['RACE'],
    label_diff_count: 2,
    codelist_column_count: 1,
    total_unmapped_code_count: 2,
    manual_override_count: 1,
    variables: [
      {
        column_name: 'AGE',
        define_name: 'AGE',
        item_oid: 'IT.AGE',
        alignment_status: 'matched',
        dataset_label: '研究者手工年龄',
        define_label: 'Age at Screening (Years)',
        label_differs: true,
        define_data_type: 'integer',
        suggested_icde_data_type: 'numeric',
        origin: { type: 'Derived', source: null, description: 'Derived from BRTHDTC', badge: 'Derived' },
        codelist: null,
        current_value_labels: null,
        codelist_differs: false,
        checked_non_missing_count: 0,
        unmapped_code_count: 0,
        has_manual_override: true,
        manual_override_fields: ['label'],
        can_apply: true,
      },
      {
        column_name: 'SEX',
        define_name: 'SEX',
        item_oid: 'IT.SEX',
        alignment_status: 'matched',
        dataset_label: null,
        define_label: 'Sex of Subject',
        label_differs: true,
        define_data_type: 'text',
        suggested_icde_data_type: 'categorical',
        origin: { type: 'Collected', source: 'Investigator', description: 'CRF Page 1', badge: 'Collected (Investigator)' },
        codelist: { oid: 'CL.SEX', name: 'Sex', data_type: 'text', coded_values: { M: 'Male', F: 'Female' }, declared_code_count: 2 },
        current_value_labels: null,
        codelist_differs: true,
        checked_non_missing_count: 4,
        unmapped_code_count: 2,
        has_manual_override: false,
        manual_override_fields: [],
        can_apply: true,
      },
      {
        column_name: 'EXTRA_COL',
        define_name: null,
        item_oid: null,
        alignment_status: 'dataset_only',
        dataset_label: null,
        define_label: null,
        label_differs: false,
        define_data_type: null,
        suggested_icde_data_type: null,
        origin: null,
        codelist: null,
        current_value_labels: null,
        codelist_differs: false,
        checked_non_missing_count: 0,
        unmapped_code_count: 0,
        has_manual_override: false,
        manual_override_fields: [],
        can_apply: false,
      },
      {
        column_name: 'RACE',
        define_name: 'RACE',
        item_oid: 'IT.RACE',
        alignment_status: 'define_only',
        dataset_label: null,
        define_label: 'Race Category',
        label_differs: false,
        define_data_type: 'text',
        suggested_icde_data_type: 'text',
        origin: { type: 'Collected', source: 'Subject', description: null, badge: 'Collected (Subject)' },
        codelist: null,
        current_value_labels: null,
        codelist_differs: false,
        checked_non_missing_count: 0,
        unmapped_code_count: 0,
        has_manual_override: false,
        manual_override_fields: [],
        can_apply: false,
      },
    ],
    governance_notice: 'SYN only — Q2 redacted.',
    ...overrides,
  };
}

function selectXmlFile(host: HTMLElement, name = 'SYN_DEFINE_V21.xml'): File {
  const input = host.querySelector<HTMLInputElement>('input[type="file"]')!;
  const file = new File(['<ODM/>'], name, { type: 'application/xml' });
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new Event('change', { bubbles: true }));
  return file;
}

afterEach(() => {
  document.body.innerHTML = '';
  mocks.inspects.length = 0;
  mocks.applies.length = 0;
});

describe('PIS-C28 DefineXmlPanel', () => {
  it('uploads define.xml, renders alignment summary/badges, and applies only checked columns', async () => {
    const onApplied = vi.fn();
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);

    await act(async () => {
      root.render(
        <DefineXmlPanel
          projectId="SYN-PROJ-A"
          datasetId="SYN-DS-A"
          fileId="SYN-FILE-A"
          datasetName="SYN_ADSL"
          onCodebookApplied={onApplied}
        />
      );
    });

    await act(async () => {
      selectXmlFile(host);
    });
    expect(mocks.inspects).toHaveLength(1);
    expect(mocks.inspects[0].params.projectId).toBe('SYN-PROJ-A');

    await act(async () => {
      mocks.inspects[0].resolve(buildInspectResponse());
    });

    expect(host.querySelector('[data-testid="define-xml-spec-badge"]')?.textContent).toContain('v2.1');
    expect(host.textContent).toContain('Derived');
    expect(host.textContent).toContain('Collected (Investigator)');
    expect(host.textContent).toContain('未定义值计数: 2（不回显原始值）');
    expect(host.textContent).toContain('已有人工纠偏 (label)');

    // AGE has manual override so it is NOT auto-checked; SEX IS auto-checked; EXTRA_COL & RACE are disabled
    const ageBox = host.querySelector<HTMLInputElement>('input[aria-label="勾选回填 AGE"]')!;
    const sexBox = host.querySelector<HTMLInputElement>('input[aria-label="勾选回填 SEX"]')!;
    const extraBox = host.querySelector<HTMLInputElement>('input[aria-label="勾选回填 EXTRA_COL"]')!;
    const raceBox = host.querySelector<HTMLInputElement>('input[aria-label="勾选回填 RACE"]')!;
    expect(ageBox.checked).toBe(false);
    expect(sexBox.checked).toBe(true);
    expect(extraBox.disabled).toBe(true);
    expect(raceBox.disabled).toBe(true);

    // Click apply with only SEX checked
    const applyBtn = [...host.querySelectorAll('button')].find((b) =>
      b.textContent?.includes('应用已勾选列至变量字典')
    )!;
    expect(applyBtn.textContent).toContain('(1)');

    await act(async () => {
      applyBtn.click();
    });

    expect(mocks.applies).toHaveLength(1);
    expect(mocks.applies[0].params.selectedColumns).toEqual(['SEX']);
    expect(mocks.applies[0].params.preserveManualOverrides).toBe(true);

    const applyResp: DefineXmlApplyResponse = {
      schema_version: 'icde.define-xml-apply.v1',
      project_id: 'SYN-PROJ-A',
      dataset_id: 'SYN-DS-A',
      file_id: 'SYN-FILE-A',
      filename: 'SYN_ADSL.xpt',
      define_filename: 'SYN_DEFINE_V21.xml',
      define_sha256: 'a'.repeat(64),
      spec_version: 'v2.1',
      matched_item_group_oid: 'IG.ADSL',
      matched_item_group_name: 'ADSL',
      preserve_manual_overrides: true,
      applied_columns: [{ column_name: 'SEX', updated_fields: ['label', 'value_labels', 'description'], skipped_manual_override_fields: [] }],
      applied_count: 1,
      preserved_manual_override_count: 0,
      previous_codebook_revision: 'sha256:1111111111111111',
      codebook_revision: 'sha256:2222222222222222',
      codebook_revision_changed: true,
      variables: [],
      governance_notice: 'SYN only',
    };

    await act(async () => {
      mocks.applies[0].resolve(applyResp);
    });
    // Panel triggers read-only re-inspect after apply
    expect(mocks.inspects).toHaveLength(2);
    await act(async () => {
      mocks.inspects[1].resolve(buildInspectResponse({ codebook_revision: 'sha256:2222222222222222' }));
    });

    expect(onApplied).toHaveBeenCalledOnce();
    expect(host.textContent).toContain('已回填 1 列至 #17 变量字典');
    expect(host.textContent).toContain('sha256:222222222222');

    await act(async () => root.unmount());
  });

  it('aborts in-flight inspect and discards stale response when switching projects', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);

    await act(async () => {
      root.render(
        <DefineXmlPanel
          projectId="SYN-PROJ-A"
          datasetId="SYN-DS-A"
          fileId="SYN-FILE-A"
          datasetName="SYN_ADSL_A"
        />
      );
    });

    await act(async () => {
      selectXmlFile(host, 'SYN_PROJ_A_DEFINE.xml');
    });
    expect(mocks.inspects).toHaveLength(1);
    const firstSignal = mocks.inspects[0].params.signal!;
    expect(firstSignal.aborted).toBe(false);

    // Switch to Project B before Project A's request settles
    await act(async () => {
      root.render(
        <DefineXmlPanel
          projectId="SYN-PROJ-B"
          datasetId="SYN-DS-B"
          fileId="SYN-FILE-B"
          datasetName="SYN_ADSL_B"
        />
      );
    });

    expect(firstSignal.aborted).toBe(true);

    // Stale Project A response resolves late -> MUST be discarded!
    await act(async () => {
      mocks.inspects[0].resolve(
        buildInspectResponse({
          project_id: 'SYN-PROJ-A',
          matched_item_group_name: 'STALE_PROJECT_A_GROUP',
          define_filename: 'STALE_A.xml',
        })
      );
    });

    expect(host.textContent).toContain('SYN_ADSL_B');
    expect(host.textContent).not.toContain('STALE_PROJECT_A_GROUP');
    expect(host.querySelector('[data-testid="define-xml-spec-badge"]')).toBeNull();

    await act(async () => root.unmount());
  });
});
