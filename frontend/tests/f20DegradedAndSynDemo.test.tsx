import fs from 'node:fs';
import path from 'node:path';
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  CapabilitiesDrawer,
  ICDE_MCP_TOOL_CATALOG,
} from '../src/components/chat/CapabilitiesDrawer';
import { MessageBubble } from '../src/components/chat/MessageBubble';
import type {
  AppAction,
  AppState,
  HarnessStatus,
  MentionRef,
  Message,
  MessageRetryPayload,
  Project,
  SeedSyntheticDemoResponse,
  StreamChunk,
} from '../src/types';
import {
  runSeedSyntheticDemoFlow,
  runSendMessageStreamFlow,
  runSwitchProjectFlow,
} from '../src/utils/workspaceAsyncFlows';
import {
  appReducer,
  createInitialAppState,
  isAbortError,
  ProjectEpochCoordinator,
} from '../src/utils/workspaceState';

// Enable React 19 act() environment in jsdom
(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const FORBIDDEN_FAKE_STATS = [
  'generateMockResponse',
  'const mockFiles',
  '450 subjects',
  '58.3',
  '1,234',
  '-2.45',
  'p < 0.001',
];

function createStateHarness(initialProjectId: string | null = 'syn-proj-01') {
  let state: AppState = createInitialAppState({ persistedProjectId: initialProjectId });
  const coordinator = new ProjectEpochCoordinator(initialProjectId);
  const dispatch = (action: AppAction) => {
    state = appReducer(state, action);
  };
  return {
    getState: () => state,
    coordinator,
    dispatch,
  };
}

const noopWorkspaceApi = {
  listDatasets: async () => [],
  listScripts: async () => [],
  getProjectTree: async (projectId: string) => ({
    project_id: projectId,
    project_name: 'SYN-ONCO-2026',
    studies: [],
  }),
  getDatasetLineage: async () => ({
    dataset: { id: 'syn-ds-1', name: 'SYN_ADSL_v2', type: 'RAW' as const },
    ancestors: [],
    descendants: [],
  }),
  listConversations: async () => [],
  listUnassignedAssets: async () => ({
    dataset_count: 0,
    script_count: 0,
    datasets: [],
    scripts: [],
  }),
};

describe('PIS-F20 (ICDE#20) 100% SYN-* Degraded Mode, Error Recovery Card & Synthetic Demo Suite', () => {
  let container: HTMLDivElement;
  let root: Root | null;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
      root = null;
    }
    container.remove();
  });

  it('P1: records execution_mode="opencode_harness" without rendering degraded fallback banner', async () => {
    const harness = createStateHarness('syn-proj-p1');

    async function* mockHarnessStream(): AsyncGenerator<StreamChunk> {
      yield {
        type: 'execution_mode',
        execution_mode: 'opencode_harness',
        degraded_reason: null,
      };
      yield {
        type: 'tool_call',
        call_id: 'call_syn_1',
        tool_name: 'icde_list_datasets',
        status: 'completed',
        summary: 'Listed SYN datasets',
      };
      yield {
        type: 'content',
        content: 'Verified SYN_ADSL_v1 (N=100) via OpenCode MCP tool.',
        conversation_id: 'conv-syn-p1',
        message_id: 'msg-syn-p1',
      };
      yield { type: 'done', conversation_id: 'conv-syn-p1', message_id: 'msg-syn-p1' };
    }

    await runSendMessageStreamFlow({
      content: 'Inspect @SYN-ONCO-2026/SYN_ADSL_v1',
      activeProjectId: 'syn-proj-p1',
      currentConversationId: null,
      currentProvider: 'openai',
      selectedDatasetId: null,
      coordinator: harness.coordinator,
      dispatch: harness.dispatch,
      api: noopWorkspaceApi,
      streamChat: mockHarnessStream,
    });

    const assistantMsg = harness.getState().messages[harness.getState().messages.length - 1];
    expect(assistantMsg.role).toBe('assistant');
    expect(assistantMsg.status).toBe('complete');
    expect(assistantMsg.executionMode).toBe('opencode_harness');
    expect(assistantMsg.degradedReason).toBeNull();

    await act(async () => {
      root!.render(<MessageBubble message={assistantMsg} />);
    });

    expect(container.querySelector('[data-testid="degraded-mode-banner"]')).toBeNull();
    expect(container.textContent).toContain('Verified SYN_ADSL_v1 (N=100)');
  });

  it('P2: records execution_mode="direct_llm_fallback" and renders yellow degraded warning banner', async () => {
    const harness = createStateHarness('syn-proj-p2');
    const expectedReason =
      'Local OpenCode daemon auto-spawning is disabled in ICDE_TRIAL_MODE.';

    async function* mockFallbackStream(): AsyncGenerator<StreamChunk> {
      yield {
        type: 'execution_mode',
        execution_mode: 'direct_llm_fallback',
        degraded_reason: expectedReason,
      };
      yield {
        type: 'content',
        content: 'Advisory plain-text overview for SYN-ONCO-2026.',
        conversation_id: 'conv-syn-p2',
        message_id: 'msg-syn-p2',
      };
      yield { type: 'done' };
    }

    await runSendMessageStreamFlow({
      content: 'Summarize SYN-ONCO-2026 protocol variables',
      activeProjectId: 'syn-proj-p2',
      currentConversationId: null,
      currentProvider: 'openai',
      selectedDatasetId: null,
      coordinator: harness.coordinator,
      dispatch: harness.dispatch,
      api: noopWorkspaceApi,
      streamChat: mockFallbackStream,
    });

    const assistantMsg = harness.getState().messages[harness.getState().messages.length - 1];
    expect(assistantMsg.executionMode).toBe('direct_llm_fallback');
    expect(assistantMsg.degradedReason).toBe(expectedReason);

    await act(async () => {
      root!.render(<MessageBubble message={assistantMsg} />);
    });

    const banner = container.querySelector('[data-testid="degraded-mode-banner"]');
    expect(banner).not.toBeNull();
    expect(banner!.textContent).toContain('无工具纯文本降级模式');
    expect(banner!.textContent).toContain(expectedReason);
  });

  it('P3: CapabilitiesDrawer displays 6 MCP tools, RAW 0o444 guard, mutual drawer exclusion, and idempotent 2x SYN-* seeding', async () => {
    // 1. Verify mutual exclusion between History and Capabilities drawers
    let drawerState = createInitialAppState({ persistedProjectId: 'syn-proj-init' });
    drawerState = appReducer(drawerState, { type: 'SET_HISTORY_DRAWER_OPEN', payload: true });
    expect(drawerState.historyDrawerOpen).toBe(true);
    expect(drawerState.capabilitiesDrawerOpen).toBe(false);

    drawerState = appReducer(drawerState, {
      type: 'SET_CAPABILITIES_DRAWER_OPEN',
      payload: true,
    });
    expect(drawerState.capabilitiesDrawerOpen).toBe(true);
    expect(drawerState.historyDrawerOpen).toBe(false);

    // 2. Verify CapabilitiesDrawer renders all 6 MCP tools & RAW 0o444 status and handles 2x idempotent seed clicks
    const harness = createStateHarness(null);
    const synProject: Project = {
      id: 'syn-onco-2026-uuid',
      name: 'SYN-ONCO-2026',
      description:
        '[SYNTHETIC DEMO] [100% SYNTHETIC TRIAL DATA — ZERO REAL PATIENT DATA] Synthetic NSCLC Cohort Demo',
      dataset_count: 5,
      script_count: 3,
      conversation_count: 0,
      created_at: '2026-12-10T00:00:00Z',
      updated_at: '2026-12-10T00:00:00Z',
    };

    let seedCallCount = 0;
    const mockSeedApi = {
      ...noopWorkspaceApi,
      listProjects: async () => [synProject],
      seedSyntheticDemo: async (): Promise<SeedSyntheticDemoResponse> => {
        seedCallCount += 1;
        return {
          status: seedCallCount === 1 ? 'seeded' : 'already_seeded',
          synthetic_badge: '[SYNTHETIC DEMO]',
          project: synProject,
          raw_datasets: ['SYN_ADSL_v1', 'SYN_ADSL_v2', 'SYN_ADAE_v1', 'SYN_ADLB_v1'],
          derived_datasets: ['SYN_ADSL_FAS_v2'],
          scripts: [
            'syn_fas_population_filter',
            'syn_elderly_arm_summary',
            'syn_grade3_ae_listing',
          ],
          locked_paths_count: 8,
        };
      },
    };

    const harnessStatus: HarnessStatus = {
      harness: 'opencode',
      available: false,
      mode: 'unavailable',
      mcp_server: 'icde-mcp',
      mcp_tools: ICDE_MCP_TOOL_CATALOG.map((t) => t.name),
      raw_guard_enabled: true,
      protected_raw_datasets: 4,
      configured_providers: [],
      diagnostic: 'Local OpenCode daemon auto-spawning is disabled in ICDE_TRIAL_MODE.',
    };

    const onRefreshStatus = vi.fn();
    const handleSeed = () =>
      runSeedSyntheticDemoFlow({
        coordinator: harness.coordinator,
        dispatch: harness.dispatch,
        api: mockSeedApi,
      });

    expect(ICDE_MCP_TOOL_CATALOG).toHaveLength(6);

    await act(async () => {
      root!.render(
        <CapabilitiesDrawer
          isOpen={true}
          onClose={() => {}}
          harnessStatus={harnessStatus}
          statusLoading={false}
          onRefreshStatus={onRefreshStatus}
          onSeedSyntheticDemo={handleSeed}
          activeProject={undefined}
        />
      );
    });

    for (const tool of ICDE_MCP_TOOL_CATALOG) {
      const toolRow = container.querySelector(`[data-testid="mcp-tool-item-${tool.name}"]`);
      expect(toolRow).not.toBeNull();
    }
    const rawGuardRow = container.querySelector('[data-testid="capabilities-raw-guard-row"]');
    expect(rawGuardRow?.textContent).toContain('RAW 0o444');
    expect(rawGuardRow?.textContent).toContain('4');

    const seedBtn = container.querySelector(
      '[data-testid="seed-synthetic-demo-btn"]'
    ) as HTMLButtonElement;
    expect(seedBtn).not.toBeNull();

    // Click 1 -> seeded + switches active project to SYN-ONCO-2026
    await act(async () => {
      seedBtn.click();
    });
    expect(seedCallCount).toBe(1);
    expect(harness.getState().currentProjectId).toBe('syn-onco-2026-uuid');
    expect(
      container.querySelector('[data-testid="seed-synthetic-demo-result"]')?.textContent
    ).toContain('[SYNTHETIC DEMO]');
    expect(
      container.querySelector('[data-testid="seed-synthetic-demo-result"]')?.textContent
    ).toContain('已创建并切入合成演示项目');

    // Click 2 -> already_seeded + preserves identical project_id
    await act(async () => {
      seedBtn.click();
    });
    expect(seedCallCount).toBe(2);
    expect(harness.getState().currentProjectId).toBe('syn-onco-2026-uuid');
    expect(
      container.querySelector('[data-testid="seed-synthetic-demo-result"]')?.textContent
    ).toContain('已幂等复用既有合成演示项目');
    expect(onRefreshStatus).toHaveBeenCalledTimes(2);
  });

  it('N1: marks failed chat turns as status="error", exposes Retry & Open Settings actions, and guarantees zero fabricated statistics', async () => {
    const harness = createStateHarness('syn-proj-n1');
    const mentions: MentionRef[] = [
      {
        type: 'dataset',
        id: 'syn-ds-adsl-v1',
        path: '@SYN-ONCO-2026/SYN_ADSL_v1',
        name: 'SYN_ADSL_v1',
      },
    ];

    async function* failingStream(): AsyncGenerator<StreamChunk> {
      yield {
        type: 'execution_mode',
        execution_mode: 'direct_llm_fallback',
        degraded_reason: 'OpenCode unavailable in trial mode.',
      };
      yield {
        type: 'error',
        code: 'API_KEY_NOT_CONFIGURED',
        error: 'API key not configured for provider: openai',
      };
    }

    await runSendMessageStreamFlow({
      content: 'analyze baseline demographics and efficacy endpoint',
      mentions,
      activeProjectId: 'syn-proj-n1',
      currentConversationId: null,
      currentProvider: 'openai',
      selectedDatasetId: null,
      coordinator: harness.coordinator,
      dispatch: harness.dispatch,
      api: noopWorkspaceApi,
      streamChat: failingStream,
    });

    const failedMsg: Message =
      harness.getState().messages[harness.getState().messages.length - 1];
    expect(failedMsg.status).toBe('error');
    expect(failedMsg.errorCode).toBe('API_KEY_NOT_CONFIGURED');
    expect(failedMsg.retryPayload).toEqual({
      content: 'analyze baseline demographics and efficacy endpoint',
      mentions,
    });

    for (const forbidden of FORBIDDEN_FAKE_STATS) {
      expect(failedMsg.content).not.toContain(forbidden);
      expect(failedMsg.errorDetail || '').not.toContain(forbidden);
    }
    expect(failedMsg.content).not.toMatch(/\b450\b/);

    const retriedPayloads: MessageRetryPayload[] = [];
    const onOpenSettings = vi.fn();

    await act(async () => {
      root!.render(
        <MessageBubble
          message={failedMsg}
          isProcessing={false}
          onRetryMessage={(payload) => retriedPayloads.push(payload)}
          onOpenSettings={onOpenSettings}
        />
      );
    });

    const errorCard = container.querySelector('[data-testid="chat-error-recovery-card"]');
    expect(errorCard).not.toBeNull();
    expect(container.querySelector('[data-testid="chat-error-code"]')?.textContent).toBe(
      'API_KEY_NOT_CONFIGURED'
    );

    const retryBtn = container.querySelector(
      '[data-testid="chat-error-retry-btn"]'
    ) as HTMLButtonElement;
    const settingsBtn = container.querySelector(
      '[data-testid="chat-error-open-settings-btn"]'
    ) as HTMLButtonElement;
    expect(retryBtn).not.toBeNull();
    expect(settingsBtn).not.toBeNull();

    await act(async () => {
      retryBtn.click();
      settingsBtn.click();
    });

    expect(retriedPayloads).toEqual([
      {
        content: 'analyze baseline demographics and efficacy endpoint',
        mentions,
      },
    ]);
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });

  it('N1 (Static Scan) & N3: verifies zero fabricated clinical literals across frontend/src and fail-closed project isolation', async () => {
    const frontendSrcDir = path.resolve(__dirname, '../src');

    function collectTsFiles(dir: string): string[] {
      const files: string[] = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.name === '__tests__') continue;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          files.push(...collectTsFiles(full));
        } else if (entry.name.endsWith('.ts') || entry.name.endsWith('.tsx')) {
          files.push(full);
        }
      }
      return files;
    }

    const srcFiles = collectTsFiles(frontendSrcDir);
    expect(srcFiles.length).toBeGreaterThan(20);

    for (const filePath of srcFiles) {
      const source = fs.readFileSync(filePath, 'utf-8');
      for (const forbidden of FORBIDDEN_FAKE_STATS) {
        expect(source).not.toContain(forbidden);
      }
    }

    // N3: Missing activeProjectId fails closed locally without firing streamChat
    const unscopedHarness = createStateHarness(null);
    const streamSpy = vi.fn();

    await runSendMessageStreamFlow({
      content: 'Attempt unscoped chat',
      activeProjectId: null,
      currentConversationId: null,
      currentProvider: 'openai',
      selectedDatasetId: null,
      coordinator: unscopedHarness.coordinator,
      dispatch: unscopedHarness.dispatch,
      api: noopWorkspaceApi,
      streamChat: streamSpy,
    });

    expect(streamSpy).not.toHaveBeenCalled();
    const lastMsg =
      unscopedHarness.getState().messages[unscopedHarness.getState().messages.length - 1];
    expect(lastMsg.status).toBe('error');
    expect(lastMsg.errorCode).toBe('PROJECT_SCOPE_REQUIRED');

    // N3 Epoch Guard: switching projects mid-seed aborts seedSyntheticDemo and never hijacks Project B
    const raceHarness = createStateHarness('syn-proj-a');
    let capturedSeedSignal: AbortSignal | undefined;
    let resolveSeed!: (val: SeedSyntheticDemoResponse) => void;

    const slowSeedPromise = runSeedSyntheticDemoFlow({
      coordinator: raceHarness.coordinator,
      dispatch: raceHarness.dispatch,
      api: {
        ...noopWorkspaceApi,
        listProjects: async () => [],
        seedSyntheticDemo: (signal?: AbortSignal) => {
          capturedSeedSignal = signal;
          return new Promise<SeedSyntheticDemoResponse>((resolve) => {
            resolveSeed = resolve;
          });
        },
      },
    });

    // User switches manually to syn-proj-b while seed is in flight
    await runSwitchProjectFlow({
      projectId: 'syn-proj-b',
      coordinator: raceHarness.coordinator,
      dispatch: raceHarness.dispatch,
      api: noopWorkspaceApi,
    });

    expect(capturedSeedSignal?.aborted).toBe(true);

    resolveSeed({
      status: 'seeded',
      synthetic_badge: '[SYNTHETIC DEMO]',
      project: {
        id: 'syn-onco-2026-late',
        name: 'SYN-ONCO-2026',
        description: '[SYNTHETIC DEMO]',
        created_at: '2026-12-10T00:00:00Z',
        updated_at: '2026-12-10T00:00:00Z',
      },
      raw_datasets: [],
      derived_datasets: [],
      scripts: [],
      locked_paths_count: 8,
    });

    await expect(slowSeedPromise).rejects.toSatisfy((err: unknown) => isAbortError(err));
    expect(raceHarness.getState().currentProjectId).toBe('syn-proj-b');
  });
});
