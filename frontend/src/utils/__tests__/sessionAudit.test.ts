import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type {
  AppAction,
  AppState,
  ConversationWithMessages,
  SessionAuditResponse,
} from '../../types';
import {
  buildSanitizedAuditFilename,
  formatAuditSummaryMetrics,
  readPersistedProjectConversationMap,
  rehydrateConversationDetail,
  SessionAuditRequestTracker,
} from '../sessionAudit';
import {
  runRestoreConversationFlow,
  runSwitchProjectFlow,
} from '../workspaceAsyncFlows';
import {
  appReducer,
  createInitialAppState,
  ProjectEpochCoordinator,
} from '../workspaceState';

function createDeferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('PIS-F14 (ICDE#14) Session Tool/Approval Recovery, Epoch Race Guards & Audit Formatting', () => {
  it('rehydrates tool_events, resolved/pending approvals, and turn_audit sorted by sequence_no', () => {
    const detail: ConversationWithMessages = {
      id: 'conv-syn-f14-01',
      title: 'SYN Cohort FAS Derivation',
      project_id: 'syn-proj-f14',
      created_at: '2026-12-14T10:00:00Z',
      updated_at: '2026-12-14T10:01:00Z',
      message_count: 2,
      messages: [
        {
          id: 'msg-syn-u1',
          conversation_id: 'conv-syn-f14-01',
          role: 'user',
          content: 'Inspect @SYN_ADSL and derive FAS',
          status: 'success',
          created_at: '2026-12-14T10:00:00Z',
        },
        {
          id: 'msg-syn-a1',
          conversation_id: 'conv-syn-f14-01',
          role: 'assistant',
          content: 'Derived SYN_ADSL_FAS.',
          status: 'success',
          execution_mode: 'opencode_harness',
          created_at: '2026-12-14T10:00:05Z',
          // Deliberately pass unsorted sequence_no to verify deterministic sorting
          tool_events: [
            {
              sequence_no: 3,
              call_id: 'call-syn-3',
              tool_name: 'icde_derive_dataset',
              status: 'completed',
              summary: 'icde_derive_dataset (completed)',
              arguments: { output_name: 'SYN_ADSL_FAS' },
              output_summary: '{"dataset":{"id":"syn-ds-fas","row_count":3}}',
              duration_ms: 44,
              artifact_id: 'syn-ds-fas',
              artifact_type: 'dataset',
              truncated: false,
              original_bytes: 46,
              created_at: '2026-12-14T10:00:04Z',
              resolved_at: '2026-12-14T10:00:05Z',
            },
            {
              sequence_no: 1,
              call_id: 'call-syn-1',
              tool_name: 'icde_inspect_dataset',
              status: 'completed',
              summary: 'icde_inspect_dataset (completed)',
              arguments: { dataset_id: 'syn-ds-raw' },
              output_summary: 'Inspected 5 synthetic rows...[TRUNCATED]',
              duration_ms: 17,
              artifact_id: 'syn-ds-raw',
              artifact_type: 'dataset',
              truncated: true,
              original_bytes: 140000,
              created_at: '2026-12-14T10:00:01Z',
              resolved_at: '2026-12-14T10:00:02Z',
            },
          ],
          approvals: [
            {
              sequence_no: 2,
              approval_id: 'appr-syn-1',
              action: 'confirm_syn_fas',
              title: 'Confirm SYN FAS Inclusion',
              summary: 'RANDFL == Y and PPROTFL != Y',
              options: ['Approve FAS', 'Reject'],
              status: 'approved',
              selected_option: 'Approve FAS',
              truncated: false,
              original_bytes: 96,
              created_at: '2026-12-14T10:00:02Z',
              resolved_at: '2026-12-14T10:00:03Z',
            },
          ],
          turn_audit: {
            turn_audit_id: 'audit-syn-t1',
            turn_index: 1,
            model_name: 'syn-gpt-4o',
            execution_mode: 'opencode_harness',
            prompt_tokens: 210,
            completion_tokens: 65,
            total_tokens: 275,
            token_source: 'provider',
            turn_latency_ms: 612,
            status: 'completed',
            artifacts: {
              dataset_ids: ['syn-ds-raw', 'syn-ds-fas'],
              script_ids: ['syn-sc-fas'],
            },
            payload_truncated: true,
          },
        },
      ],
    };

    const messages = rehydrateConversationDetail(detail);
    assert.equal(messages.length, 2);

    const assistant = messages[1];
    assert.ok(assistant.toolCalls);
    assert.deepEqual(
      assistant.toolCalls.map((tc) => tc.tool_name),
      ['icde_inspect_dataset', 'icde_derive_dataset']
    );
    assert.equal(assistant.toolCalls[0].truncated, true);
    assert.equal(assistant.toolCalls[0].duration_ms, 17);
    assert.deepEqual(assistant.toolCalls[1].output, {
      dataset: { id: 'syn-ds-fas', row_count: 3 },
    });

    assert.ok(assistant.approvals);
    assert.equal(assistant.approvals.length, 1);
    assert.equal(assistant.approvals[0].status, 'approved');
    assert.equal(assistant.approvals[0].selected_option, 'Approve FAS');
    assert.equal(assistant.turnAudit?.total_tokens, 275);
    assert.equal(assistant.turnAudit?.payload_truncated, true);
  });

  it('drops stale Conversation A detail when rapidly switching Conversation A -> Conversation B', async () => {
    let state: AppState = createInitialAppState({ persistedProjectId: 'syn-proj-race' });
    const coordinator = new ProjectEpochCoordinator('syn-proj-race');
    const dispatch = (action: AppAction) => {
      state = appReducer(state, action);
    };

    const deferredA = createDeferred<ConversationWithMessages>();
    const deferredB = createDeferred<ConversationWithMessages>();
    const abortedIds: string[] = [];

    const mockApi = {
      getConversation: (convId: string, _projectId: string, signal?: AbortSignal) => {
        signal?.addEventListener('abort', () => abortedIds.push(convId), { once: true });
        return convId === 'conv-syn-A' ? deferredA.promise : deferredB.promise;
      },
    };

    const flowA = runRestoreConversationFlow({
      conversationId: 'conv-syn-A',
      activeProjectId: 'syn-proj-race',
      coordinator,
      dispatch,
      api: mockApi,
    });

    const flowB = runRestoreConversationFlow({
      conversationId: 'conv-syn-B',
      activeProjectId: 'syn-proj-race',
      coordinator,
      dispatch,
      api: mockApi,
    });

    assert.deepEqual(abortedIds, ['conv-syn-A']);

    // Resolve B first, then late-resolve A
    deferredB.resolve({
      id: 'conv-syn-B',
      project_id: 'syn-proj-race',
      created_at: '2026-12-14T10:00:00Z',
      updated_at: '2026-12-14T10:00:00Z',
      message_count: 1,
      messages: [
        {
          id: 'msg-b1',
          conversation_id: 'conv-syn-B',
          role: 'assistant',
          content: 'Active SYN Conversation B',
          status: 'success',
          created_at: '2026-12-14T10:00:00Z',
        },
      ],
    });
    await flowB;

    deferredA.resolve({
      id: 'conv-syn-A',
      project_id: 'syn-proj-race',
      created_at: '2026-12-14T09:00:00Z',
      updated_at: '2026-12-14T09:00:00Z',
      message_count: 1,
      messages: [
        {
          id: 'msg-a1',
          conversation_id: 'conv-syn-A',
          role: 'assistant',
          content: 'Stale SYN Conversation A MUST NOT OVERWRITE',
          status: 'success',
          created_at: '2026-12-14T09:00:00Z',
        },
      ],
    });
    await flowA;

    assert.equal(state.currentConversationId, 'conv-syn-B');
    assert.equal(state.messages[0].content, 'Active SYN Conversation B');
  });

  it('guards SessionAuditRequestTracker against late audit responses across conversation and project switches', async () => {
    const tracker = new SessionAuditRequestTracker();
    const coordinator = new ProjectEpochCoordinator('syn-proj-1');
    let activeProjectId: string | null = 'syn-proj-1';
    let activeConvId: string | null = 'conv-syn-A';
    const resolvedAudits: SessionAuditResponse[] = [];

    const deferredAuditA = createDeferred<SessionAuditResponse>();
    const deferredAuditB = createDeferred<SessionAuditResponse>();

    const pA = tracker.fetchLatest({
      projectId: 'syn-proj-1',
      conversationId: 'conv-syn-A',
      getActiveProjectId: () => activeProjectId,
      getActiveConversationId: () => activeConvId,
      coordinator,
      fetchAudit: () => deferredAuditA.promise,
      onLoading: () => {},
      onResolved: (a) => resolvedAudits.push(a),
    });

    // Rapidly switch active conversation to conv-syn-B
    activeConvId = 'conv-syn-B';
    const pB = tracker.fetchLatest({
      projectId: 'syn-proj-1',
      conversationId: 'conv-syn-B',
      getActiveProjectId: () => activeProjectId,
      getActiveConversationId: () => activeConvId,
      coordinator,
      fetchAudit: () => deferredAuditB.promise,
      onLoading: () => {},
      onResolved: (a) => resolvedAudits.push(a),
    });

    deferredAuditB.resolve({
      conversation_id: 'conv-syn-B',
      project_id: 'syn-proj-1',
      conversation_title: 'SYN B',
      summary: {
        total_turns: 1,
        total_prompt_tokens: 100,
        total_completion_tokens: 50,
        total_tokens: 150,
        total_latency_ms: 320,
        average_latency_ms: 320,
        tool_call_count: 1,
        approval_count: 0,
        truncated_event_count: 0,
      },
      turns: [],
    });
    await pB;

    // Late arrival from conv-syn-A must be discarded
    deferredAuditA.resolve({
      conversation_id: 'conv-syn-A',
      project_id: 'syn-proj-1',
      conversation_title: 'SYN A',
      summary: {
        total_turns: 9,
        total_prompt_tokens: 900,
        total_completion_tokens: 900,
        total_tokens: 1800,
        total_latency_ms: 900,
        average_latency_ms: 100,
        tool_call_count: 9,
        approval_count: 9,
        truncated_event_count: 9,
      },
      turns: [],
    });
    await pA;

    assert.equal(resolvedAudits.length, 1);
    assert.equal(resolvedAudits[0].conversation_id, 'conv-syn-B');

    // Now advance project epoch mid-flight and verify cross-project response is discarded
    const deferredProjSwitch = createDeferred<SessionAuditResponse>();
    const pCross = tracker.fetchLatest({
      projectId: 'syn-proj-1',
      conversationId: 'conv-syn-B',
      getActiveProjectId: () => activeProjectId,
      getActiveConversationId: () => activeConvId,
      coordinator,
      fetchAudit: () => deferredProjSwitch.promise,
      onLoading: () => {},
      onResolved: (a) => resolvedAudits.push(a),
    });

    activeProjectId = 'syn-proj-2';
    activeConvId = null;
    coordinator.advanceEpoch('syn-proj-2');

    deferredProjSwitch.resolve(resolvedAudits[0]);
    await pCross;
    assert.equal(resolvedAudits.length, 1);
  });

  it('auto-restores persisted active project conversation on page refresh via runSwitchProjectFlow and formats audit metrics', async () => {
    let state: AppState = createInitialAppState({ persistedProjectId: 'syn-proj-refresh' });
    const coordinator = new ProjectEpochCoordinator('syn-proj-refresh');
    const dispatch = (action: AppAction) => {
      state = appReducer(state, action);
    };

    await runSwitchProjectFlow({
      projectId: 'syn-proj-refresh',
      coordinator,
      dispatch,
      preferredConversationId: 'conv-syn-active',
      api: {
        listDatasets: async () => [],
        listScripts: async () => [],
        getProjectTree: async (pid) => ({ project_id: pid, project_name: 'SYN', studies: [] }),
        listUnassignedAssets: async () => ({
          dataset_count: 0,
          script_count: 0,
          datasets: [],
          scripts: [],
        }),
        listConversations: async () => [
          {
            id: 'conv-syn-active',
            title: 'SYN Active Session',
            project_id: 'syn-proj-refresh',
            created_at: '2026-12-14T10:00:00Z',
            updated_at: '2026-12-14T10:00:00Z',
            message_count: 1,
          },
        ],
        getConversation: async (cid, pid) => ({
          id: cid,
          project_id: pid,
          created_at: '2026-12-14T10:00:00Z',
          updated_at: '2026-12-14T10:00:00Z',
          message_count: 1,
          messages: [
            {
              id: 'msg-restored-1',
              conversation_id: cid,
              role: 'assistant',
              content: 'Restored after refresh',
              status: 'success',
              created_at: '2026-12-14T10:00:00Z',
              approvals: [
                {
                  sequence_no: 1,
                  approval_id: 'appr-restored-1',
                  action: 'confirm_syn',
                  title: 'SYN Checkpoint',
                  summary: 'Approved prior to refresh',
                  options: ['Approve', 'Reject'],
                  status: 'approved',
                  selected_option: 'Approve',
                  truncated: false,
                  original_bytes: 32,
                  created_at: '2026-12-14T10:00:00Z',
                  resolved_at: '2026-12-14T10:00:01Z',
                },
              ],
            },
          ],
        }),
      },
    });

    assert.equal(state.currentConversationId, 'conv-syn-active');
    assert.equal(state.messages[0].approvals?.[0].status, 'approved');

    const formatted = formatAuditSummaryMetrics({
      total_turns: 2,
      total_prompt_tokens: 1500,
      total_completion_tokens: 500,
      total_tokens: 2000,
      total_latency_ms: 1420,
      average_latency_ms: 710,
      tool_call_count: 3,
      approval_count: 1,
      truncated_event_count: 1,
    });
    assert.equal(formatted.totalTokensLabel, '2,000');
    assert.equal(formatted.averageLatencyLabel, '710 ms');
    assert.equal(buildSanitizedAuditFilename('conv/syn:01'), 'session-audit-conv_syn_01.json');
    assert.deepEqual(
      readPersistedProjectConversationMap('{"syn-p1":"conv-syn-1","bad":123}'),
      { 'syn-p1': 'conv-syn-1' }
    );
  });
});
