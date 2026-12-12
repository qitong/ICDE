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
import { streamChatMessage } from '../src/services/api';
import type {
  AppAction,
  AppState,
  ConversationWithMessages,
  HarnessStatus,
  MentionRef,
  Message,
  MessageRetryPayload,
  Project,
  SeedSyntheticDemoResponse,
  StreamChunk,
} from '../src/types';
import {
  HarnessStatusRequestTracker,
  runRestoreConversationFlow,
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
    vi.restoreAllMocks();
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

  it('P2 & P1-6: renders yellow degraded banner both on live stream and after conversation history restore', async () => {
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

    const liveAssistantMsg =
      harness.getState().messages[harness.getState().messages.length - 1];
    expect(liveAssistantMsg.executionMode).toBe('direct_llm_fallback');
    expect(liveAssistantMsg.degradedReason).toBe(expectedReason);

    // P1-6: Simulate clearing chat / reloading page and restoring from GET /api/chat/conversations/{id}
    harness.dispatch({ type: 'CLEAR_MESSAGES' });
    expect(harness.getState().messages).toHaveLength(1);

    await runRestoreConversationFlow({
      conversationId: 'conv-syn-p2',
      activeProjectId: 'syn-proj-p2',
      coordinator: harness.coordinator,
      dispatch: harness.dispatch,
      api: {
        getConversation: async (): Promise<ConversationWithMessages> => ({
          id: 'conv-syn-p2',
          title: 'Summarize SYN-ONCO-2026 protocol variables',
          project_id: 'syn-proj-p2',
          created_at: '2026-12-10T01:00:00Z',
          updated_at: '2026-12-10T01:00:05Z',
          message_count: 2,
          messages: [
            {
              id: 'u-syn-p2',
              conversation_id: 'conv-syn-p2',
              role: 'user',
              content: 'Summarize SYN-ONCO-2026 protocol variables',
              status: 'success',
              created_at: '2026-12-10T01:00:00Z',
            },
            {
              id: 'msg-syn-p2',
              conversation_id: 'conv-syn-p2',
              role: 'assistant',
              content: 'Advisory plain-text overview for SYN-ONCO-2026.',
              status: 'success',
              execution_mode: 'direct_llm_fallback',
              degraded_reason: expectedReason,
              created_at: '2026-12-10T01:00:02Z',
            },
          ],
        }),
      },
    });

    const restoredAssistantMsg =
      harness.getState().messages[harness.getState().messages.length - 1];
    expect(restoredAssistantMsg.executionMode).toBe('direct_llm_fallback');
    expect(restoredAssistantMsg.degradedReason).toBe(expectedReason);

    await act(async () => {
      root!.render(<MessageBubble message={restoredAssistantMsg} />);
    });

    const banner = container.querySelector('[data-testid="degraded-mode-banner"]');
    expect(banner).not.toBeNull();
    expect(banner!.textContent).toContain('无工具纯文本降级模式');
    expect(banner!.textContent).toContain(expectedReason);
  });

  it('P1-7: treats premature SSE ReadableStream EOF (missing done frame) as STREAM_TRUNCATED error and renders recovery card', async () => {
    const harness = createStateHarness('syn-proj-eof');
    const encoder = new TextEncoder();

    const truncatedStream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(
          encoder.encode(
            'data: {"type":"execution_mode","execution_mode":"direct_llm_fallback","degraded_reason":"Trial mode"}\n\n'
          )
        );
        controller.enqueue(
          encoder.encode(
            'data: {"type":"content","content":"Half-finished clinical explanation cut off mid-sentence","conversation_id":"conv-eof-1"}\n\n'
          )
        );
        // Premature normal EOF without `type: "done"` or `type: "error"`
        controller.close();
      },
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(truncatedStream, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream' },
        })
      )
    );

    await runSendMessageStreamFlow({
      content: 'Explain SYN_ADSL_v1 baseline variables',
      activeProjectId: 'syn-proj-eof',
      currentConversationId: null,
      currentProvider: 'openai',
      selectedDatasetId: null,
      coordinator: harness.coordinator,
      dispatch: harness.dispatch,
      api: noopWorkspaceApi,
      streamChat: streamChatMessage,
    });

    const lastMsg = harness.getState().messages[harness.getState().messages.length - 1];
    expect(lastMsg.role).toBe('assistant');
    expect(lastMsg.status).toBe('error');
    expect(lastMsg.errorCode).toBe('STREAM_TRUNCATED');
    expect(lastMsg.retryPayload?.content).toBe('Explain SYN_ADSL_v1 baseline variables');

    const onRetry = vi.fn();
    const onOpenSettings = vi.fn();
    await act(async () => {
      root!.render(
        <MessageBubble
          message={lastMsg}
          isProcessing={false}
          onRetryMessage={onRetry}
          onOpenSettings={onOpenSettings}
        />
      );
    });

    expect(container.querySelector('[data-testid="chat-error-recovery-card"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="chat-error-code"]')?.textContent).toBe(
      'STREAM_TRUNCATED'
    );
    expect(container.querySelector('[data-testid="chat-error-retry-btn"]')).not.toBeNull();
  });

  it('P3 & P2-3: CapabilitiesDrawer displays 6 MCP tools, RAW 0o444 guard, mutual exclusion, 2x SYN-* seeding, and drops out-of-order status responses', async () => {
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

    // 2. P2-3: Verify HarnessStatusRequestTracker aborts and drops out-of-order stale Project A status responses
    const tracker = new HarnessStatusRequestTracker();
    let activePid: string | null = 'syn-proj-a';
    let latestStatus: HarnessStatus | null = null;
    let loadingState = false;
    let signalA: AbortSignal | undefined;
    let resolveStatusA!: (s: HarnessStatus) => void;

    const baseStatus: HarnessStatus = {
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

    const reqAPromise = tracker.fetchLatest({
      projectId: 'syn-proj-a',
      getActiveProjectId: () => activePid,
      fetchStatus: (_pid, signal) => {
        signalA = signal;
        return new Promise<HarnessStatus>((resolve) => {
          resolveStatusA = resolve;
        });
      },
      onLoading: (l) => {
        loadingState = l;
      },
      onResolved: (s) => {
        latestStatus = s;
      },
    });

    // Let Project A's network request actually enter flight before switching to Project B
    await Promise.resolve();
    expect(signalA?.aborted).toBe(false);

    // Switch active project to syn-proj-b and resolve Project B immediately (0 protected RAW tables)
    activePid = 'syn-proj-b';
    await tracker.fetchLatest({
      projectId: 'syn-proj-b',
      getActiveProjectId: () => activePid,
      fetchStatus: async () => ({
        ...baseStatus,
        protected_raw_datasets: 0,
        scoped_project_id: 'syn-proj-b',
      }),
      onLoading: (l) => {
        loadingState = l;
      },
      onResolved: (s) => {
        latestStatus = s;
      },
    });

    expect(signalA?.aborted).toBe(true);
    expect((latestStatus as HarnessStatus | null)?.protected_raw_datasets).toBe(0);

    // Now resolve stale Project A response (4 protected RAW tables) out of order -> MUST NOT overwrite Project B
    resolveStatusA({
      ...baseStatus,
      protected_raw_datasets: 4,
      scoped_project_id: 'syn-proj-a',
    });
    await reqAPromise;

    expect((latestStatus as HarnessStatus | null)?.protected_raw_datasets).toBe(0);
    expect((latestStatus as HarnessStatus | null)?.scoped_project_id).toBe('syn-proj-b');
    expect(loadingState).toBe(false);

    // 3. Verify CapabilitiesDrawer renders all 6 MCP tools & RAW 0o444 status and handles 2x idempotent seed clicks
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

    const onRefreshStatus = vi.fn();
    const handleSeed = () =>
      runSeedSyntheticDemoFlow({
        coordinator: harness.coordinator,
        dispatch: harness.dispatch,
        api: mockSeedApi,
      });

    const renderDrawerWithHarnessProject = async () => {
      const currentActive = harness
        .getState()
        .projects.find((p) => p.id === harness.getState().currentProjectId);
      await act(async () => {
        root!.render(
          <CapabilitiesDrawer
            isOpen={true}
            onClose={() => {}}
            harnessStatus={baseStatus}
            statusLoading={false}
            onRefreshStatus={onRefreshStatus}
            onSeedSyntheticDemo={handleSeed}
            activeProject={currentActive}
          />
        );
      });
    };

    expect(ICDE_MCP_TOOL_CATALOG).toHaveLength(6);

    await renderDrawerWithHarnessProject();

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
    await renderDrawerWithHarnessProject();
    expect(seedCallCount).toBe(1);
    expect(harness.getState().currentProjectId).toBe('syn-onco-2026-uuid');
    expect(
      container.querySelector('[data-testid="seed-synthetic-demo-result"]')?.textContent
    ).toContain('已创建并切入合成演示项目');

    // Click 2 -> already_seeded + preserves identical project_id
    await act(async () => {
      seedBtn.click();
    });
    await renderDrawerWithHarnessProject();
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

    expect(container.querySelector('[data-testid="chat-error-recovery-card"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="chat-error-code"]')?.textContent).toBe(
      'API_KEY_NOT_CONFIGURED'
    );

    const retryBtn = container.querySelector(
      '[data-testid="chat-error-retry-btn"]'
    ) as HTMLButtonElement;
    const settingsBtn = container.querySelector(
      '[data-testid="chat-error-open-settings-btn"]'
    ) as HTMLButtonElement;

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

  it('F5: clears stale Project A harnessStatus on project switch and renders error banner when Project B status fails', async () => {
    const tracker = new HarnessStatusRequestTracker();
    let activePid: string | null = 'syn-proj-a';
    let currentStatus: HarnessStatus | null = null;
    let currentError: string | null = null;
    let loading = false;

    const statusProjectA: HarnessStatus = {
      harness: 'opencode',
      available: true,
      mode: 'remote_server',
      mcp_server: 'icde-mcp',
      mcp_tools: ICDE_MCP_TOOL_CATALOG.map((t) => t.name),
      raw_guard_enabled: true,
      protected_raw_datasets: 4,
      scoped_project_id: 'syn-proj-a',
      configured_providers: ['openai'],
      diagnostic: null,
    };

    await tracker.fetchLatest({
      projectId: 'syn-proj-a',
      getActiveProjectId: () => activePid,
      fetchStatus: async () => statusProjectA,
      onLoading: (val) => {
        loading = val;
      },
      onReset: () => {
        currentStatus = null;
        currentError = null;
      },
      onResolved: (status) => {
        currentStatus = status;
      },
      onError: (errMsg) => {
        currentError = errMsg;
      },
    });

    expect(currentStatus).not.toBeNull();
    expect((currentStatus as unknown as HarnessStatus).protected_raw_datasets).toBe(4);
    expect(currentError).toBeNull();

    // Render Project A healthy status first
    const onRefreshStatus = vi.fn();
    await act(async () => {
      root!.render(
        <CapabilitiesDrawer
          isOpen={true}
          onClose={() => {}}
          harnessStatus={currentStatus}
          statusLoading={loading}
          statusError={currentError}
          onRefreshStatus={onRefreshStatus}
          onSeedSyntheticDemo={vi.fn()}
        />
      );
    });
    expect(
      container.querySelector('[data-testid="capabilities-execution-mode-pill"]')?.textContent
    ).toContain('OpenCode 就绪');
    expect(
      container.querySelector('[data-testid="capabilities-raw-guard-row"]')?.textContent
    ).toContain('保护 4 张 RAW 表');

    // Switch to Project B where GET /api/harness/status fails (e.g. HTTP 404 or network error)
    activePid = 'syn-proj-b';
    await tracker.fetchLatest({
      projectId: 'syn-proj-b',
      getActiveProjectId: () => activePid,
      fetchStatus: async () => {
        throw new Error('HTTP 404: Project syn-proj-b not found');
      },
      onLoading: (val) => {
        loading = val;
      },
      onReset: () => {
        currentStatus = null;
      },
      onResolved: (status) => {
        currentStatus = status;
      },
      onError: (errMsg) => {
        currentError = errMsg;
      },
    });

    // Project A's stale status MUST be cleared and Project B's error exposed
    expect(currentStatus).toBeNull();
    expect(currentError).toBe('HTTP 404: Project syn-proj-b not found');
    expect(loading).toBe(false);

    await act(async () => {
      root!.render(
        <CapabilitiesDrawer
          isOpen={true}
          onClose={() => {}}
          harnessStatus={currentStatus}
          statusLoading={loading}
          statusError={currentError}
          onRefreshStatus={onRefreshStatus}
          onSeedSyntheticDemo={vi.fn()}
        />
      );
    });

    const errBanner = container.querySelector('[data-testid="capabilities-status-error"]');
    expect(errBanner).not.toBeNull();
    expect(errBanner?.textContent).toContain('HTTP 404: Project syn-proj-b not found');
    expect(
      container.querySelector('[data-testid="capabilities-execution-mode-pill"]')?.textContent
    ).toContain('状态获取失败');
    expect(
      container.querySelector('[data-testid="capabilities-raw-guard-row"]')?.textContent
    ).not.toContain('保护 4 张 RAW 表');
    expect(
      container.querySelector('[data-testid="capabilities-raw-guard-row"]')?.textContent
    ).toContain('状态未知（请求失败）');

    const retryBtn = container.querySelector(
      '[data-testid="capabilities-status-retry-btn"]'
    ) as HTMLButtonElement | null;
    expect(retryBtn).not.toBeNull();
    await act(async () => {
      retryBtn!.click();
    });
    expect(onRefreshStatus).toHaveBeenCalledTimes(1);
  });

  it('R3 P2-1: clears stale seedResult and seedError when switching to no project (undefined) or another project', async () => {
    const synProject: Project = {
      id: 'syn-onco-2026-r3',
      name: 'SYN-ONCO-2026',
      description: '[SYNTHETIC DEMO]',
      dataset_count: 5,
      script_count: 3,
      conversation_count: 0,
      created_at: '2026-12-10T00:00:00Z',
      updated_at: '2026-12-10T00:00:00Z',
    };
    const otherProject: Project = {
      id: 'syn-other-proj-r3',
      name: 'SYN-OTHER-STUDY',
      description: 'Another synthetic workspace',
      dataset_count: 1,
      script_count: 0,
      conversation_count: 0,
      created_at: '2026-12-10T00:00:00Z',
      updated_at: '2026-12-10T00:00:00Z',
    };

    let shouldFailSeed = false;
    const onSeed = vi.fn(async (): Promise<SeedSyntheticDemoResponse> => {
      if (shouldFailSeed) {
        throw new Error('HTTP 409: SYNTHETIC_PROJECT_NAME_CONFLICT');
      }
      return {
        status: 'seeded',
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
    });

    const renderWithActiveProject = async (proj: Project | undefined) => {
      await act(async () => {
        root!.render(
          <CapabilitiesDrawer
            isOpen={true}
            onClose={() => {}}
            harnessStatus={null}
            statusLoading={false}
            onRefreshStatus={() => {}}
            onSeedSyntheticDemo={onSeed}
            activeProject={proj}
          />
        );
      });
    };

    // 1. Seed succeeds and workspace switches into synProject -> result banner is visible
    await renderWithActiveProject(synProject);
    const seedBtn = container.querySelector(
      '[data-testid="seed-synthetic-demo-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      seedBtn.click();
    });
    expect(container.querySelector('[data-testid="seed-synthetic-demo-result"]')).not.toBeNull();

    // 2. Switch to NO project (activeProject = undefined) -> stale seedResult MUST disappear
    await renderWithActiveProject(undefined);
    expect(container.querySelector('[data-testid="seed-synthetic-demo-result"]')).toBeNull();

    // Even switching back to synProject without re-seeding keeps old one-shot result cleared
    await renderWithActiveProject(synProject);
    expect(container.querySelector('[data-testid="seed-synthetic-demo-result"]')).toBeNull();

    // 3. Seed again on synProject, then switch directly to otherProject -> stale seedResult MUST disappear
    await act(async () => {
      (container.querySelector('[data-testid="seed-synthetic-demo-btn"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="seed-synthetic-demo-result"]')).not.toBeNull();
    await renderWithActiveProject(otherProject);
    expect(container.querySelector('[data-testid="seed-synthetic-demo-result"]')).toBeNull();

    // 4. Trigger seedError on otherProject -> error visible, then cleared upon switching to undefined
    shouldFailSeed = true;
    await act(async () => {
      (container.querySelector('[data-testid="seed-synthetic-demo-btn"]') as HTMLButtonElement).click();
    });
    expect(
      container.querySelector('[data-testid="seed-synthetic-demo-error"]')?.textContent
    ).toContain('SYNTHETIC_PROJECT_NAME_CONFLICT');

    await renderWithActiveProject(undefined);
    expect(container.querySelector('[data-testid="seed-synthetic-demo-error"]')).toBeNull();
  });

  it('R4 P2-D: silently drops late non-Abort seed rejection (e.g. HTTP 409) after switching to undefined or another project mid-flight', async () => {
    const projectA: Project = {
      id: 'syn-proj-r4-a',
      name: 'SYN-PROJ-R4-A',
      description: 'Project A',
      dataset_count: 1,
      script_count: 0,
      conversation_count: 0,
      created_at: '2026-12-12T00:00:00Z',
      updated_at: '2026-12-12T00:00:00Z',
    };
    const projectB: Project = {
      id: 'syn-proj-r4-b',
      name: 'SYN-PROJ-R4-B',
      description: 'Project B',
      dataset_count: 1,
      script_count: 0,
      conversation_count: 0,
      created_at: '2026-12-12T00:00:00Z',
      updated_at: '2026-12-12T00:00:00Z',
    };

    let rejectInFlightSeed!: (reason?: unknown) => void;
    const onSeed = vi.fn(
      () =>
        new Promise<SeedSyntheticDemoResponse>((_resolve, reject) => {
          rejectInFlightSeed = reject;
        })
    );

    const renderDrawer = async (proj: Project | undefined) => {
      await act(async () => {
        root!.render(
          <CapabilitiesDrawer
            isOpen={true}
            onClose={() => {}}
            harnessStatus={null}
            statusLoading={false}
            onRefreshStatus={() => {}}
            onSeedSyntheticDemo={onSeed}
            activeProject={proj}
          />
        );
      });
    };

    // Case 1: Start seed on Project A -> switch to undefined (no project) mid-flight -> late HTTP 409 rejects
    await renderDrawer(projectA);
    await act(async () => {
      (container.querySelector('[data-testid="seed-synthetic-demo-btn"]') as HTMLButtonElement).click();
    });

    await renderDrawer(undefined);

    await act(async () => {
      rejectInFlightSeed(new Error('HTTP 409: SYNTHETIC_ASSET_CONFLICT'));
    });

    expect(container.querySelector('[data-testid="seed-synthetic-demo-error"]')).toBeNull();

    // Case 2: Start seed on Project A -> switch A -> B -> A mid-flight -> late HTTP 409 rejects
    await renderDrawer(projectA);
    await act(async () => {
      (container.querySelector('[data-testid="seed-synthetic-demo-btn"]') as HTMLButtonElement).click();
    });

    await renderDrawer(projectB);
    await renderDrawer(projectA);

    await act(async () => {
      rejectInFlightSeed(new Error('HTTP 409: SYNTHETIC_PROJECT_NAME_CONFLICT'));
    });

    expect(container.querySelector('[data-testid="seed-synthetic-demo-error"]')).toBeNull();
  });
});
