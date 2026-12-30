import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AppProvider } from '../src/contexts/AppContext';
import { ChatPanel } from '../src/components/layout/ChatPanel';
import { MessageBubble } from '../src/components/chat/MessageBubble';
import { SessionAuditDrawer } from '../src/components/chat/SessionAuditDrawer';
import type {
  AppAction,
  AppState,
  ConversationWithMessages,
  SessionAuditExportDownload,
  SessionAuditResponse,
} from '../src/types';
import { runRestoreConversationFlow } from '../src/utils/workspaceAsyncFlows';
import {
  appReducer,
  createInitialAppState,
  ProjectEpochCoordinator,
} from '../src/utils/workspaceState';

// Enable React 19 act() environment in jsdom
(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function createDeferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('PIS-F14 (ICDE#14) Frontend Session Persistence Recovery & SessionAuditDrawer Suite', () => {
  let container: HTMLDivElement;
  let root: Root | null;

  beforeEach(() => {
    localStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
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
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('F14-UI-1: restoring conversation renders all 3 persisted tool badges and terminal resolved approval card without dangling Confirm/Reject buttons', async () => {
    let state: AppState = createInitialAppState({ persistedProjectId: 'syn-proj-ui-1' });
    const coordinator = new ProjectEpochCoordinator('syn-proj-ui-1');
    const dispatch = (action: AppAction) => {
      state = appReducer(state, action);
    };

    const persistedDetail: ConversationWithMessages = {
      id: 'conv-syn-restored-3step',
      title: 'SYN 3-Step FAS Flow',
      project_id: 'syn-proj-ui-1',
      created_at: '2026-12-14T10:00:00Z',
      updated_at: '2026-12-14T10:02:00Z',
      message_count: 2,
      messages: [
        {
          id: 'syn-m-u1',
          conversation_id: 'conv-syn-restored-3step',
          role: 'user',
          content: 'Inspect SYN_ADSL_v1, confirm FAS criteria, and derive SYN_ADSL_FAS',
          status: 'success',
          created_at: '2026-12-14T10:00:00Z',
        },
        {
          id: 'syn-m-a1',
          conversation_id: 'conv-syn-restored-3step',
          role: 'assistant',
          content: 'Completed SYN_ADSL_FAS derivation following PI approval.',
          status: 'success',
          execution_mode: 'opencode_harness',
          created_at: '2026-12-14T10:01:00Z',
          tool_events: [
            {
              sequence_no: 1,
              call_id: 'call-syn-step-1',
              tool_name: 'icde_inspect_dataset',
              status: 'completed',
              summary: 'icde_inspect_dataset (completed)',
              duration_ms: 19,
              truncated: false,
              original_bytes: 120,
              created_at: '2026-12-14T10:00:05Z',
              resolved_at: '2026-12-14T10:00:06Z',
            },
            {
              sequence_no: 2,
              call_id: 'call-syn-step-2',
              tool_name: 'icde_request_approval',
              status: 'completed',
              summary: 'icde_request_approval (completed)',
              duration_ms: 8,
              truncated: false,
              original_bytes: 95,
              created_at: '2026-12-14T10:00:07Z',
              resolved_at: '2026-12-14T10:00:08Z',
            },
            {
              sequence_no: 4,
              call_id: 'call-syn-step-3',
              tool_name: 'icde_derive_dataset',
              status: 'completed',
              summary: 'icde_derive_dataset (completed)',
              duration_ms: 38,
              truncated: false,
              original_bytes: 210,
              created_at: '2026-12-14T10:00:25Z',
              resolved_at: '2026-12-14T10:00:26Z',
            },
          ],
          approvals: [
            {
              sequence_no: 3,
              approval_id: 'appr-syn-fas-01',
              action: 'confirm_syn_fas',
              title: 'Confirm SYN FAS Population',
              summary: 'RANDFL == Y & PPROTFL != Y',
              options: ['Approve SYN FAS', 'Reject'],
              status: 'approved',
              selected_option: 'Approve SYN FAS',
              truncated: false,
              original_bytes: 80,
              created_at: '2026-12-14T10:00:08Z',
              resolved_at: '2026-12-14T10:00:20Z',
            },
          ],
        },
      ],
    };

    await runRestoreConversationFlow({
      conversationId: 'conv-syn-restored-3step',
      activeProjectId: 'syn-proj-ui-1',
      coordinator,
      dispatch,
      api: {
        getConversation: async () => persistedDetail,
      },
    });

    const assistantMsg = state.messages[1];
    expect(assistantMsg.toolCalls).toHaveLength(3);
    expect(assistantMsg.approvals).toHaveLength(1);

    vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () =>
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
    );

    await act(async () => {
      root!.render(
        <AppProvider>
          <MessageBubble message={assistantMsg} />
        </AppProvider>
      );
    });

    expect(container.querySelector('[data-testid="tool-call-badge-call-syn-step-1"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="tool-call-badge-call-syn-step-2"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="tool-call-badge-call-syn-step-3"]')).not.toBeNull();
    expect(container.textContent).toContain('icde_inspect_dataset');
    expect(container.textContent).toContain('icde_request_approval');
    expect(container.textContent).toContain('icde_derive_dataset');

    const statusBadge = container.querySelector('[data-testid="approval-status-appr-syn-fas-01"]');
    expect(statusBadge?.textContent).toContain('已批准');
    const resolvedDecision = container.querySelector(
      '[data-testid="approval-resolved-appr-syn-fas-01"]'
    );
    expect(resolvedDecision?.textContent).toContain('Approve SYN FAS');

    // Resolved approval card MUST NOT render dangling actionable Confirm / Reject buttons
    const buttonLabels = Array.from(container.querySelectorAll('button')).map(
      (b) => b.textContent?.trim() || ''
    );
    expect(buttonLabels).not.toContain('Confirm');
    expect(buttonLabels).not.toContain('Reject');
  });

  it('F14-UI-2: SessionAuditDrawer displays token/latency metrics, Truncated (>100KB) badges, and triggers sanitized JSON export', async () => {
    const sampleAudit: SessionAuditResponse = {
      conversation_id: 'conv-syn-audit-01',
      project_id: 'syn-proj-audit',
      conversation_title: 'SYN Audit Observability Check',
      summary: {
        total_turns: 2,
        total_prompt_tokens: 620,
        total_completion_tokens: 180,
        total_tokens: 800,
        total_latency_ms: 940,
        average_latency_ms: 470,
        tool_call_count: 2,
        approval_count: 1,
        truncated_event_count: 1,
      },
      turns: [
        {
          id: 'turn-syn-1',
          project_id: 'syn-proj-audit',
          conversation_id: 'conv-syn-audit-01',
          turn_index: 1,
          model_name: 'syn-gpt-4o-2026',
          execution_mode: 'opencode_harness',
          prompt_tokens: 400,
          completion_tokens: 110,
          total_tokens: 510,
          token_source: 'provider',
          turn_latency_ms: 520,
          status: 'completed',
          artifacts: { dataset_ids: ['syn-ds-1'], script_ids: [] },
          payload_truncated: true,
          created_at: '2026-12-14T10:00:00Z',
          completed_at: '2026-12-14T10:00:01Z',
          events: [
            {
              id: 'ev-syn-1',
              turn_audit_id: 'turn-syn-1',
              sequence_no: 1,
              event_type: 'tool_call',
              tool_call_id: 'call-syn-trunc',
              tool_name: 'icde_inspect_dataset',
              status: 'completed',
              duration_ms: 24,
              truncated: true,
              original_bytes: 155000,
              created_at: '2026-12-14T10:00:00Z',
              resolved_at: '2026-12-14T10:00:01Z',
            },
            {
              id: 'ev-syn-2',
              turn_audit_id: 'turn-syn-1',
              sequence_no: 2,
              event_type: 'approval',
              approval_request_id: 'appr-syn-1',
              tool_name: 'confirm_syn_fas',
              status: 'approved',
              truncated: false,
              original_bytes: 64,
              created_at: '2026-12-14T10:00:00Z',
              resolved_at: '2026-12-14T10:00:01Z',
            },
          ],
        },
        {
          id: 'turn-syn-2',
          project_id: 'syn-proj-audit',
          conversation_id: 'conv-syn-audit-01',
          turn_index: 2,
          model_name: 'syn-gpt-4o-fallback',
          execution_mode: 'direct_llm_fallback',
          prompt_tokens: 220,
          completion_tokens: 70,
          total_tokens: 290,
          token_source: 'estimated',
          turn_latency_ms: 420,
          status: 'completed',
          artifacts: { dataset_ids: [], script_ids: [] },
          payload_truncated: false,
          created_at: '2026-12-14T10:01:00Z',
          completed_at: '2026-12-14T10:01:01Z',
          events: [],
        },
      ],
    };

    const capturedDownloads: SessionAuditExportDownload[] = [];
    const exportSpy = vi.fn(async (cid: string) => ({
      content: JSON.stringify({ schema_version: 'icde.session_audit.v1', conversation_id: cid }),
      filename: `session-audit-${cid}.json`,
      contentType: 'application/json; charset=utf-8',
    }));

    await act(async () => {
      root!.render(
        <SessionAuditDrawer
          isOpen={true}
          onClose={() => {}}
          projectId="syn-proj-audit"
          conversationId="conv-syn-audit-01"
          fetchAudit={async () => sampleAudit}
          exportAudit={exportSpy}
          onDownloadReady={(dl) => capturedDownloads.push(dl)}
        />
      );
    });

    expect(
      container.querySelector('[data-testid="audit-metric-total-turns"]')?.textContent
    ).toBe('2');
    expect(
      container.querySelector('[data-testid="audit-metric-total-tokens"]')?.textContent
    ).toBe('800');
    expect(
      container.querySelector('[data-testid="audit-metric-latency"]')?.textContent
    ).toBe('470 ms');
    expect(
      container.querySelector('[data-testid="audit-metric-truncated-count"]')?.textContent
    ).toBe('1');
    expect(container.querySelector('[data-testid="audit-truncated-badge"]')).not.toBeNull();
    expect(
      container.querySelector('[data-testid="audit-turn-token-source-1"]')?.textContent
    ).toBe('provider');
    expect(
      container.querySelector('[data-testid="audit-turn-token-source-2"]')?.textContent
    ).toBe('estimated');
    expect(
      container.querySelector('[data-testid="audit-event-status-2"]')?.textContent
    ).toContain('已批准');

    const exportBtn = container.querySelector(
      '[data-testid="export-sanitized-audit-btn"]'
    ) as HTMLButtonElement;
    expect(exportBtn).not.toBeNull();

    await act(async () => {
      exportBtn.click();
    });

    expect(exportSpy).toHaveBeenCalledTimes(1);
    expect(capturedDownloads).toHaveLength(1);
    expect(capturedDownloads[0].filename).toBe('session-audit-conv-syn-audit-01.json');
    expect(
      container.querySelector('[data-testid="audit-export-success"]')?.textContent
    ).toContain('session-audit-conv-syn-audit-01.json');
  });

  it('F14-UI-3: rapidly switching Conversation A -> Conversation B prevents stale Audit A response from overwriting Audit B', async () => {
    const deferredA = createDeferred<SessionAuditResponse>();
    const deferredB = createDeferred<SessionAuditResponse>();

    const fetchAudit = vi.fn((cid: string) =>
      cid === 'conv-syn-old' ? deferredA.promise : deferredB.promise
    );

    await act(async () => {
      root!.render(
        <SessionAuditDrawer
          isOpen={true}
          onClose={() => {}}
          projectId="syn-proj-race"
          conversationId="conv-syn-old"
          fetchAudit={fetchAudit}
        />
      );
    });

    // Switch immediately to conv-syn-new before conv-syn-old settles
    await act(async () => {
      root!.render(
        <SessionAuditDrawer
          isOpen={true}
          onClose={() => {}}
          projectId="syn-proj-race"
          conversationId="conv-syn-new"
          fetchAudit={fetchAudit}
        />
      );
    });

    await act(async () => {
      deferredB.resolve({
        conversation_id: 'conv-syn-new',
        project_id: 'syn-proj-race',
        summary: {
          total_turns: 3,
          total_prompt_tokens: 300,
          total_completion_tokens: 90,
          total_tokens: 390,
          total_latency_ms: 600,
          average_latency_ms: 200,
          tool_call_count: 2,
          approval_count: 0,
          truncated_event_count: 0,
        },
        turns: [],
      });
      await deferredB.promise;
    });

    expect(
      container.querySelector('[data-testid="audit-metric-total-tokens"]')?.textContent
    ).toBe('390');

    // Now resolve stale Conversation A late — UI MUST stay on Conversation B (390 tokens)
    await act(async () => {
      deferredA.resolve({
        conversation_id: 'conv-syn-old',
        project_id: 'syn-proj-race',
        summary: {
          total_turns: 99,
          total_prompt_tokens: 9000,
          total_completion_tokens: 999,
          total_tokens: 9999,
          total_latency_ms: 9000,
          average_latency_ms: 900,
          tool_call_count: 9,
          approval_count: 9,
          truncated_event_count: 9,
        },
        turns: [],
      });
      await deferredA.promise;
    });

    expect(
      container.querySelector('[data-testid="audit-metric-total-tokens"]')?.textContent
    ).toBe('390');
    expect(
      container.querySelector('[data-testid="audit-metric-total-turns"]')?.textContent
    ).toBe('3');
  });

  it('F14-UI-4: full AppProvider + ChatPanel page-refresh auto-restores active session trajectory and opens SessionAuditDrawer via top-bar button', async () => {
    localStorage.setItem('icde_current_project_id', 'syn-proj-refresh-e2e');
    localStorage.setItem(
      'icde_active_conversations_by_project',
      JSON.stringify({ 'syn-proj-refresh-e2e': 'conv-syn-e2e-01' })
    );

    const jsonResp = (payload: unknown) =>
      new Response(JSON.stringify(payload), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/projects')) {
        return jsonResp([
          {
            id: 'syn-proj-refresh-e2e',
            name: 'SYN-ONCO-F14',
            description: 'Synthetic E2E project',
            created_at: '2026-12-14T10:00:00Z',
            updated_at: '2026-12-14T10:00:00Z',
          },
        ]);
      }
      if (url.includes('/api/projects/unassigned')) {
        return jsonResp({ dataset_count: 0, script_count: 0, datasets: [], scripts: [] });
      }
      if (url.includes('/api/projects/syn-proj-refresh-e2e/tree')) {
        return jsonResp({
          project_id: 'syn-proj-refresh-e2e',
          project_name: 'SYN-ONCO-F14',
          studies: [],
        });
      }
      if (url.includes('/api/datasets?')) {
        return jsonResp([]);
      }
      if (url.includes('/api/scripts?')) {
        return jsonResp([]);
      }
      if (url.includes('/api/harness/status')) {
        return jsonResp({
          harness: 'opencode',
          available: true,
          mode: 'mock_transport',
          mcp_server: 'icde-mcp',
          mcp_tools: ['icde_inspect_dataset', 'icde_request_approval', 'icde_derive_dataset'],
          raw_guard_enabled: true,
          protected_raw_datasets: 1,
          scoped_project_id: 'syn-proj-refresh-e2e',
          configured_providers: ['openai'],
        });
      }
      if (url.includes('/api/chat/conversations?')) {
        return jsonResp([
          {
            id: 'conv-syn-e2e-01',
            title: 'SYN E2E Persisted Flow',
            project_id: 'syn-proj-refresh-e2e',
            created_at: '2026-12-14T10:00:00Z',
            updated_at: '2026-12-14T10:01:00Z',
            message_count: 2,
          },
        ]);
      }
      if (url.includes('/api/chat/conversations/conv-syn-e2e-01/audit')) {
        return jsonResp({
          conversation_id: 'conv-syn-e2e-01',
          project_id: 'syn-proj-refresh-e2e',
          conversation_title: 'SYN E2E Persisted Flow',
          summary: {
            total_turns: 1,
            total_prompt_tokens: 310,
            total_completion_tokens: 90,
            total_tokens: 400,
            total_latency_ms: 515,
            average_latency_ms: 515,
            tool_call_count: 1,
            approval_count: 1,
            truncated_event_count: 0,
          },
          turns: [],
        });
      }
      if (url.includes('/api/projects/syn-proj-refresh-e2e/governance-audit')) {
        return jsonResp({ events: [], total: 0, offset: 0, limit: 50, disclaimer: 'SYN' });
      }
      if (url.includes('/api/chat/conversations/conv-syn-e2e-01?')) {
        return jsonResp({
          id: 'conv-syn-e2e-01',
          title: 'SYN E2E Persisted Flow',
          project_id: 'syn-proj-refresh-e2e',
          created_at: '2026-12-14T10:00:00Z',
          updated_at: '2026-12-14T10:01:00Z',
          message_count: 1,
          messages: [
            {
              id: 'msg-e2e-a1',
              conversation_id: 'conv-syn-e2e-01',
              role: 'assistant',
              content: 'SYN E2E Restored Reply',
              status: 'success',
              created_at: '2026-12-14T10:01:00Z',
              tool_events: [
                {
                  sequence_no: 1,
                  call_id: 'call-e2e-1',
                  tool_name: 'icde_inspect_dataset',
                  status: 'completed',
                  summary: 'icde_inspect_dataset (completed)',
                  duration_ms: 14,
                  truncated: false,
                  original_bytes: 64,
                  created_at: '2026-12-14T10:00:30Z',
                  resolved_at: '2026-12-14T10:00:31Z',
                },
              ],
              approvals: [
                {
                  sequence_no: 2,
                  approval_id: 'appr-e2e-1',
                  action: 'confirm_syn_e2e',
                  title: 'SYN E2E Gate',
                  summary: 'Rejected exploratory branch',
                  options: ['Approve', 'Reject'],
                  status: 'rejected',
                  selected_option: 'Reject',
                  truncated: false,
                  original_bytes: 48,
                  created_at: '2026-12-14T10:00:32Z',
                  resolved_at: '2026-12-14T10:00:40Z',
                },
              ],
            },
          ],
        });
      }
      return jsonResp({});
    });

    await act(async () => {
      root!.render(
        <AppProvider>
          <ChatPanel />
        </AppProvider>
      );
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(container.textContent).toContain('SYN E2E Restored Reply');
    expect(container.querySelector('[data-testid="tool-call-badge-call-e2e-1"]')).not.toBeNull();
    expect(
      container.querySelector('[data-testid="approval-status-appr-e2e-1"]')?.textContent
    ).toContain('已拒绝');

    const toggleAuditBtn = container.querySelector(
      '[data-testid="toggle-audit-drawer-btn"]'
    ) as HTMLButtonElement;
    expect(toggleAuditBtn).not.toBeNull();
    expect(toggleAuditBtn.disabled).toBe(false);

    await act(async () => {
      toggleAuditBtn.click();
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(container.querySelector('[data-testid="session-audit-drawer"]')).not.toBeNull();
    expect(
      container.querySelector('[data-testid="audit-metric-total-tokens"]')?.textContent
    ).toBe('400');

    await act(async () => {
      (container.querySelector('[aria-label="打开课题级数据治理审计"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="session-audit-drawer"]')).toBeNull();
    expect(container.querySelector('[aria-label="课题级数据治理审计轨迹"]')).not.toBeNull();

    await act(async () => {
      (container.querySelector('[data-testid="toggle-capabilities-drawer-btn"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[aria-label="课题级数据治理审计轨迹"]')).toBeNull();
    expect(container.querySelector('[data-testid="capabilities-drawer"]')).not.toBeNull();

    await act(async () => {
      (container.querySelector('[aria-label="打开课题级数据治理审计"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="capabilities-drawer"]')).toBeNull();
    expect(container.querySelector('[aria-label="课题级数据治理审计轨迹"]')).not.toBeNull();

    localStorage.clear();
  });
});
