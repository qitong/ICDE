import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import oracle from '../../backend/tests/fixtures/c34/oracle_summary_40.json';
import threeArms from '../../backend/tests/fixtures/c34/oracle_summary_3arm.json';
import { Canvas } from '../src/components/workspace/Canvas';
import { authenticatedFetch } from '../src/utils/clientAuth';

const workspace = vi.hoisted(() => ({ state: {} }));
vi.mock('../src/contexts/AppContext', () => ({ useApp: () => workspace }));
vi.mock('../src/utils/clientAuth', async (importOriginal) => ({
  ...await importOriginal<typeof import('../src/utils/clientAuth')>(),
  authenticatedFetch: vi.fn(),
}));

const projectA = 'SYN-PROJECT-A';
const projectB = 'SYN-PROJECT-B';
const columns = {
  adsl: ['USUBJID', 'ARM', 'PY', 'TRTSDT', 'EOSDT'],
  adae: ['USUBJID', 'SOC', 'PT', 'AETOXGR', 'TRTEMFL', 'AESER', 'AESTDT'],
};
const fetch = vi.mocked(authenticatedFetch);
let host: HTMLDivElement;
let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  host?.remove();
  fetch.mockReset();
  vi.unstubAllGlobals();
});

function dataset(project: string, name: string) {
  return {
    id: `${project}-${name}`, name, project_id: project,
    files: [{
      id: `${project}-${name}.csv`, file_name: `${name}.csv`,
      original_name: `${name}.csv`, parse_status: 'parsed',
    }],
  };
}

const datasets = [
  dataset(projectA, 'ADSL'), dataset(projectA, 'ADAE'), dataset(projectA, 'ADAE-ALT'),
  dataset(projectB, 'ADSL'), dataset(projectB, 'ADAE'),
];

function mockApi(...summaries: (() => Response | Promise<Response>)[]) {
  fetch.mockImplementation(async (input, options) => {
    const url = new URL(String(input), 'http://localhost');
    if (url.pathname.endsWith('/safety-ae-columns')) {
      const file = url.searchParams.get('file_id');
      return Response.json(file?.endsWith('-ADSL.csv') ? columns.adsl : columns.adae);
    }
    expect(url.pathname).toMatch(/\/safety-ae-summary$/);
    expect(options?.method).toBe('POST');
    const summary = summaries.shift();
    if (!summary) throw new Error('Unexpected Safety AE summary request');
    return summary();
  });
}

async function showWorkspace(project = projectA, selectedFile = 'sidebar-original') {
  workspace.state = {
    activeTab: 'safety-ae', currentProjectId: project, datasets,
    selectedDatasetId: `${project}-ADSL`, selectedFilePreview: { fileId: selectedFile },
  };
  await act(async () => root?.render(<Canvas />));
}

async function mount() {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await showWorkspace();
}

function selectElement(label: string) {
  const element = host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`);
  if (!element) throw new Error(`Cannot find selection ${label}`);
  return element;
}

async function select(label: string, value: string) {
  const element = selectElement(label);
  expect(element.disabled).toBe(false);
  await act(async () => {
    element.value = value;
    expect(element.value).toBe(value);
    element.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

async function configure(mode: 'A' | 'B') {
  await select('ADSL 文件', `${projectA}-ADSL.csv`);
  await select('ADAE 文件', `${projectA}-ADAE.csv`);
  await select('EAIR 分母', mode);
  const fields = [
    ['受试者键 (ADSL)', 'USUBJID'], ['治疗组', 'ARM'],
    ['受试者键 (ADAE)', 'USUBJID'], ['编码系统器官分类 (SOC)', 'SOC'],
    ['编码首选术语 (PT)', 'PT'], ['CTCAE 等级', 'AETOXGR'],
    ['TEAE 标志', 'TRTEMFL'], ['SAE 标志', 'AESER'],
    ...(mode === 'B' ? [['风险起点日期', 'TRTSDT'], ['观察截止日期', 'EOSDT'], ['事件起病日期', 'AESTDT']]
      : [['总暴露人年', 'PY']]),
  ];
  for (const [label, value] of fields) await select(label, value);
  const setValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!;
  await act(async () => {
    for (const field of host.querySelectorAll('textarea')) {
      setValue.call(field, 'Y');
      field.dispatchEvent(new Event('input', { bubbles: true }));
    }
  });
}

async function calculate() {
  const button = host.querySelector<HTMLButtonElement>('button[type="submit"]')!;
  expect(button.disabled).toBe(false);
  await act(async () => button.click());
}

function expectNoResult() {
  expect(host.querySelector('table')).toBeNull();
  expect(host.textContent).not.toContain('下载全子集汇总');
}

it('clears the calculated table, mappings and download actions when the workspace project changes', async () => {
  mockApi(() => Response.json({ ...oracle[0], arm_order: ['A', 'B'] }));
  await mount();
  await configure('A');
  await calculate();
  expect(host.querySelector('table')?.textContent).toContain('7/20 (35.00%)');
  expect(host.textContent).toContain('下载全子集汇总 CSV');

  await showWorkspace(projectB);

  expectNoResult();
  expect(selectElement('ADSL 文件').value).toBe('');
  expect([...selectElement('ADSL 文件').options].map((option) => option.value)).toEqual([
    '', `${projectB}-ADSL.csv`, `${projectB}-ADAE.csv`,
  ]);
  expect(selectElement('受试者键 (ADSL)').value).toBe('');
});

it.each([
  ['workspace project', () => showWorkspace(projectB)],
  ['workspace file', () => showWorkspace(projectA, 'sidebar-replacement')],
  ['ADAE file', () => select('ADAE 文件', `${projectA}-ADAE-ALT.csv`)],
  ['EAIR mode', () => select('EAIR 分母', 'B')],
] as const)('drops a late summary after switching the %s', async (_scope, changeScope) => {
  let resolve!: (response: Response) => void;
  // The mock transport deliberately resolves even after the signal is aborted.
  const late = new Promise<Response>((complete) => { resolve = complete; });
  mockApi(() => late);
  await mount();
  await configure('A');
  await calculate();
  expect(host.textContent).toContain('计算中…');
  const signal = fetch.mock.lastCall?.[1]?.signal;
  expect(signal?.aborted).toBe(false);

  await changeScope();
  expect(signal?.aborted).toBe(true);
  await act(async () => resolve(Response.json({ ...oracle[0], arm_order: ['A', 'B'] })));

  expectNoResult();
  expect(host.textContent).not.toContain('计算中…');
  expect(host.querySelector('[role="alert"]')).toBeNull();
});

it('shows the mode B post-censor TEAE warning, clears exports and allows a successful retry', async () => {
  const code = 'POST_CENSOR_TEAE_DETECTED';
  const message = '已暂停计算。请核对观察截止日和事件起病日期。';
  mockApi(
    () => Response.json({ ...oracle[1], arm_order: ['A', 'B'] }),
    () => Response.json({ code, detail: { code, message } }, { status: 422 }),
    () => Response.json({ ...oracle[1], arm_order: ['A', 'B'] }),
  );
  await mount();
  await configure('B');
  await calculate();
  expect(host.querySelector('table')?.textContent).toContain('6035 天');
  await calculate();

  const [requestUrl, options] = fetch.mock.lastCall!;
  expect(String(requestUrl)).toContain(`/api/datasets/${projectA}-ADSL/safety-ae-summary?project_id=${projectA}`);
  const payload = JSON.parse(String(options?.body));
  expect(payload).toMatchObject({ eair_mode: 'B', start: 'TRTSDT', censor: 'EOSDT', onset: 'AESTDT' });
  expect(payload).not.toHaveProperty('exposure');
  expect(host.querySelector('[role="alert"]')?.textContent).toBe(message);
  expectNoResult();

  await calculate();
  expect(host.querySelector('[role="alert"]')).toBeNull();
  expect(host.querySelector('table')?.textContent).toContain('6035 天');
  expect(host.textContent).toContain('下载全子集汇总 CSV');
});

it('distinguishes unavailable EAIR, risk difference and Fisher P from a true zero-event rate', async () => {
  const [overall, ...otherRows] = oracle[0].rows;
  const zeroExposure = { ...overall, arms: { ...overall.arms, A: {
    ...overall.arms.A, denominator_py: 0,
    eair: { status: 'not_estimable', reason: 'non_positive_exposure', rate_per_100_py: null, lower: null, upper: null },
  } } };
  mockApi(
    () => Response.json({ ...oracle[0], rows: [zeroExposure, ...otherRows], arm_order: ['A', 'B'] }),
    () => Response.json({ ...threeArms, arm_order: ['A', 'B', 'C'] }),
  );
  await mount();
  await configure('A');
  await calculate();
  const firstRow = () => host.querySelector('tbody tr')!;
  expect(firstRow().cells[6].textContent).toBe('不可估计（人年 ≤ 0）');

  await configure('B');
  expectNoResult();
  await calculate();
  expect(firstRow().cells[7].textContent).toBe('不可估计（需要两臂）');
  expect(firstRow().cells[8].textContent).toBe('—');
  const zeroEventArm = host.querySelectorAll<HTMLTableRowElement>('tbody tr')[2];
  expect(zeroEventArm.cells[0].textContent).toBe('C');
  expect(zeroEventArm.cells[1].textContent).toBe('0/2 (0.00%)');
  expect(zeroEventArm.cells[5].textContent).toMatch(/^0\.0000 \[0\.0000, /);
});
