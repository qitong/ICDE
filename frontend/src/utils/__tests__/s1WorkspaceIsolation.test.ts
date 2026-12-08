import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';

import type {
  AppAction,
  AppState,
  Conversation,
  Dataset,
  DatasetFile,
  MentionableItem,
  Project,
  Script,
  StreamChunk,
} from '../../types';
import { partitionAssetsByProject } from '../treeFilter';
import {
  abortAndInvalidateScriptFileRead,
  runDatasetUploadFlow,
  runFetchMentionablesFlow,
  runLoadConversationsFlow,
  runRestoreConversationFlow,
  runScriptCreateSubmitFlow,
  runSendMessageStreamFlow,
  runSwitchProjectFlow,
  runTwoStepConversationDeleteDecision,
  runTwoStepProjectDeleteDecision,
  startGuardedScriptFileRead,
  type ScriptFileReaderLike,
  type UploadFileDraft,
} from '../workspaceAsyncFlows';
import {
  appReducer,
  createInitialAppState,
  executeTwoStepDelete,
  mapApiChatMessagesToUiMessages,
  ProjectEpochCoordinator,
} from '../workspaceState';

describe('S1 Workspace Isolation, Project Switch Reset, 2-Step Cancel Safety & Zero Mock Files', () => {
  it('contains zero residual static mockFiles (ADSL.sas7bdat etc.) in initial state or frontend/src', () => {
    const state = createInitialAppState();
    assert.deepEqual(state.files, []);
    assert.equal(state.currentDataSource, '');

    const frontendSrcDir = path.resolve(__dirname, '../../../src');
    const forbiddenLiterals = [
      'ADSL.sas7bdat',
      'ADAE.sas7bdat',
      'ADTTE.sas7bdat',
      'ADVS.sas7bdat',
      'demographics.R',
      'efficacy_analysis.py',
      'const mockFiles',
    ];

    function walkSourceFiles(dir: string): string[] {
      const collected: string[] = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.name === '__tests__') continue;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          collected.push(...walkSourceFiles(full));
        } else if (entry.name.endsWith('.ts') || entry.name.endsWith('.tsx')) {
          collected.push(full);
        }
      }
      return collected;
    }

    const srcFiles = walkSourceFiles(frontendSrcDir);
    assert.ok(srcFiles.length > 15, 'Expected to scan frontend/src TypeScript files');

    for (const filePath of srcFiles) {
      const content = fs.readFileSync(filePath, 'utf-8');
      for (const forbidden of forbiddenLiterals) {
        assert.ok(
          !content.includes(forbidden),
          `Residual static mock literal '${forbidden}' found in ${filePath}`
        );
      }
    }
  });

  it('resets open tabs, selected dataset/file/script, conversationId, chat history, and search on project switch', () => {
    let state = createInitialAppState({ persistedProjectId: 'syn-proj-nsclc' });

    // Populate active NSCLC workspace selections, preview, metadata tab, and multi-turn conversation
    state = appReducer(state, {
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: {
        datasetId: 'syn-ds-lung',
        fileId: 'syn-file-lung',
        fileName: 'SYN_ADSL_LUNG.csv',
        fileType: 'csv',
      },
    });
    state = appReducer(state, { type: 'SET_SELECTED_DATASET', payload: 'syn-ds-lung' });
    state = appReducer(state, { type: 'SET_SELECTED_SCRIPT', payload: 'syn-sc-lung' });
    state = appReducer(state, { type: 'SET_ACTIVE_TAB', payload: 'metadata' });
    state = appReducer(state, { type: 'SET_SIDEBAR_SEARCH_QUERY', payload: 'lung_fas' });
    state = appReducer(state, { type: 'SET_HISTORY_DRAWER_OPEN', payload: true });
    state = appReducer(state, {
      type: 'RESTORE_CONVERSATION',
      payload: {
        conversationId: 'conv-syn-nsclc-01',
        messages: mapApiChatMessagesToUiMessages([
          {
            id: 'm1',
            conversation_id: 'conv-syn-nsclc-01',
            role: 'user',
            content: 'Summarize SYN_ADSL_LUNG',
            status: 'success',
            created_at: '2026-12-08T01:00:00Z',
          },
          {
            id: 'm2',
            conversation_id: 'conv-syn-nsclc-01',
            role: 'assistant',
            content: '30 synthetic NSCLC subjects.',
            status: 'success',
            created_at: '2026-12-08T01:00:02Z',
          },
        ]),
      },
    });

    assert.equal(state.currentConversationId, 'conv-syn-nsclc-01');
    assert.equal(state.messages.length, 2);

    // Switch project from SYN-PROJ-NSCLC to SYN-PROJ-HTN
    const switched = appReducer(state, {
      type: 'RESET_PROJECT_WORKSPACE',
      payload: 'syn-proj-htn',
    });

    assert.equal(switched.currentProjectId, 'syn-proj-htn');
    assert.equal(switched.selectedDatasetId, null);
    assert.equal(switched.selectedScriptId, null);
    assert.equal(switched.selectedFilePreview, null);
    assert.equal(switched.filePreviewData, null);
    assert.equal(switched.metadataData, null);
    assert.equal(switched.activeTab, 'content');
    assert.equal(switched.currentConversationId, null);
    assert.equal(switched.messages.length, 1);
    assert.equal(switched.messages[0].role, 'system');
    assert.deepEqual(switched.datasets, []);
    assert.deepEqual(switched.scripts, []);
    assert.deepEqual(switched.conversations, []);
    assert.equal(switched.sidebarSearchQuery, '');
    assert.equal(switched.preSearchExpandedFolders, null);
    assert.equal(switched.historyDrawerOpen, false);
  });

  it('strictly separates unassigned legacy (project_id = null) assets from active project trees', () => {
    const datasets = [
      { id: 'ds-nsclc', name: 'SYN_ADSL_LUNG', project_id: 'syn-proj-nsclc' },
      { id: 'ds-htn', name: 'SYN_ADSL_BP', project_id: 'syn-proj-htn' },
      { id: 'ds-legacy', name: 'SYN_ADSL_LEGACY', project_id: null },
    ] as Dataset[];

    const scripts = [
      { id: 'sc-nsclc', name: 'syn_lung_fas', project_id: 'syn-proj-nsclc' },
      { id: 'sc-htn', name: 'syn_lung_fas', project_id: 'syn-proj-htn' },
      { id: 'sc-legacy', name: 'syn_legacy_clean', project_id: null },
    ] as Script[];

    const nsclcView = partitionAssetsByProject(datasets, scripts, 'syn-proj-nsclc');
    assert.deepEqual(
      nsclcView.projectDatasets.map((d) => d.id),
      ['ds-nsclc']
    );
    assert.deepEqual(
      nsclcView.projectScripts.map((s) => s.id),
      ['sc-nsclc']
    );
    assert.deepEqual(
      nsclcView.unassignedDatasets.map((d) => d.id),
      ['ds-legacy']
    );
    assert.deepEqual(
      nsclcView.unassignedScripts.map((s) => s.id),
      ['sc-legacy']
    );

    // When no project is active, active project lists are empty while unassigned remains separate
    const emptyProjView = partitionAssetsByProject(datasets, scripts, null);
    assert.deepEqual(emptyProjView.projectDatasets, []);
    assert.deepEqual(emptyProjView.projectScripts, []);
    assert.equal(emptyProjView.unassignedDatasets.length, 1);
    assert.equal(emptyProjView.unassignedScripts.length, 1);
  });

  it('guarantees zero API calls and zero state mutation on Cancel, and preserves state on non-204 error', async () => {
    const projects: Project[] = [
      {
        id: 'syn-proj-nsclc',
        name: 'SYN-PROJ-NSCLC',
        description: null,
        dataset_count: 1,
        script_count: 1,
        conversation_count: 1,
        created_at: '2026-12-08T00:00:00Z',
        updated_at: '2026-12-08T00:00:00Z',
      },
      {
        id: 'syn-proj-htn',
        name: 'SYN-PROJ-HTN',
        description: null,
        dataset_count: 1,
        script_count: 2,
        conversation_count: 0,
        created_at: '2026-12-08T00:00:00Z',
        updated_at: '2026-12-08T00:00:00Z',
      },
    ];

    let apiCallCount = 0;

    // 1. Clicking Cancel fires ZERO API calls and returns exact original reference
    const cancelOutcome = await executeTwoStepDelete(
      projects,
      'syn-proj-htn',
      'cancel',
      async () => {
        apiCallCount += 1;
      }
    );
    assert.equal(apiCallCount, 0);
    assert.equal(cancelOutcome.executed, false);
    assert.equal(cancelOutcome.errorMessage, null);
    assert.strictEqual(cancelOutcome.nextItems, projects);

    // 2. Non-204 / quarantined error preserves project in state and surfaces error message
    const failedOutcome = await executeTwoStepDelete(
      projects,
      'syn-proj-htn',
      'confirm',
      async () => {
        apiCallCount += 1;
        throw new Error('POST_COMMIT_PURGE_FAILED (op_id=syn-op-99, status=quarantined_alert)');
      }
    );
    assert.equal(apiCallCount, 1);
    assert.equal(failedOutcome.executed, false);
    assert.strictEqual(failedOutcome.nextItems, projects);
    assert.ok(failedOutcome.errorMessage?.includes('quarantined_alert'));

    // 3. Clean 204 confirm removes only the deleted target
    const okOutcome = await executeTwoStepDelete(
      projects,
      'syn-proj-htn',
      'confirm',
      async () => {
        apiCallCount += 1;
      }
    );
    assert.equal(apiCallCount, 2);
    assert.equal(okOutcome.executed, true);
    assert.equal(okOutcome.errorMessage, null);
    assert.deepEqual(
      okOutcome.nextItems.map((p) => p.id),
      ['syn-proj-nsclc']
    );
  });

  it('aborts and drops stale in-flight restoreConversation, loadConversations, SSE stream chunks, and @mentionables on Project A -> B switch', async () => {
    let state: AppState = createInitialAppState({ persistedProjectId: 'syn-proj-nsclc' });
    const dispatch = (action: AppAction) => {
      state = appReducer(state, action);
    };
    const coordinator = new ProjectEpochCoordinator('syn-proj-nsclc');

    // Deferred resolvers simulating slow Project A responses that resolve AFTER switching to Project B
    let resolveRestoreA!: () => void;
    let restoreASignal!: AbortSignal;
    const restoreAPromise = runRestoreConversationFlow({
      conversationId: 'conv-syn-nsclc-stale',
      activeProjectId: 'syn-proj-nsclc',
      coordinator,
      dispatch,
      api: {
        getConversation: (_convId, _projId, signal) => {
          restoreASignal = signal!;
          return new Promise((resolve) => {
            resolveRestoreA = () =>
              resolve({
                id: 'conv-syn-nsclc-stale',
                title: 'Stale NSCLC Conversation',
                project_id: 'syn-proj-nsclc',
                created_at: '2026-12-08T01:00:00Z',
                updated_at: '2026-12-08T01:05:00Z',
                message_count: 1,
                messages: [
                  {
                    id: 'msg-stale-a',
                    conversation_id: 'conv-syn-nsclc-stale',
                    role: 'assistant',
                    content: 'STALE NSCLC RESTORE PAYLOAD',
                    status: 'success',
                    created_at: '2026-12-08T01:00:01Z',
                  },
                ],
              });
          });
        },
      },
    });

    let resolveLoadConvsA!: () => void;
    let loadConvsASignal!: AbortSignal;
    const loadConvsAPromise = runLoadConversationsFlow({
      targetProjectId: 'syn-proj-nsclc',
      coordinator,
      dispatch,
      api: {
        listConversations: (_projId, _limit, signal) => {
          loadConvsASignal = signal!;
          return new Promise((resolve) => {
            resolveLoadConvsA = () =>
              resolve([
                {
                  id: 'conv-syn-nsclc-stale',
                  title: 'Stale NSCLC Conversation',
                  project_id: 'syn-proj-nsclc',
                  created_at: '2026-12-08T01:00:00Z',
                  updated_at: '2026-12-08T01:05:00Z',
                  message_count: 2,
                },
              ]);
          });
        },
      },
    });

    // In-flight SSE stream in Project A: emits chunk 1 before switch, then attempts chunk 2 + workspace_event AFTER switch
    let releaseSecondChunkA!: () => void;
    let firstChunkDelivered!: () => void;
    const firstChunkGate = new Promise<void>((r) => {
      firstChunkDelivered = r;
    });
    let streamASignal!: AbortSignal;
    const streamAPromise = runSendMessageStreamFlow({
      content: 'Analyze SYN_ADSL_LUNG cohort',
      activeProjectId: 'syn-proj-nsclc',
      currentConversationId: null,
      currentProvider: 'openai',
      selectedDatasetId: null,
      coordinator,
      dispatch,
      api: {
        listDatasets: async () => [
          { id: 'ds-stale-nsclc', name: 'SYN_ADSL_LUNG', project_id: 'syn-proj-nsclc' } as Dataset,
        ],
        getProjectTree: async () => ({
          project_id: 'syn-proj-nsclc',
          project_name: 'SYN-PROJ-NSCLC',
          studies: [],
        }),
        getDatasetLineage: async () => ({
          dataset: { id: 'ds-stale-nsclc', name: 'SYN_ADSL_LUNG', type: 'RAW' },
          ancestors: [],
          descendants: [],
        }),
        listScripts: async () => [
          { id: 'sc-stale-nsclc', name: 'syn_lung_fas', project_id: 'syn-proj-nsclc' } as Script,
        ],
      },
      streamChat: async function* (_req, signal) {
        streamASignal = signal!;
        yield {
          type: 'content',
          content: 'NSCLC chunk 1 before switch',
          conversation_id: 'conv-stream-nsclc',
        } satisfies StreamChunk;
        firstChunkDelivered();

        await new Promise<void>((resolve) => {
          releaseSecondChunkA = resolve;
        });

        // Even if an uncooperative transport yields late chunks after abort, the epoch guard must drop them
        yield {
          type: 'content',
          content: ' — STALE NSCLC CHUNK 2 AFTER SWITCH',
          conversation_id: 'conv-stream-nsclc',
        } satisfies StreamChunk;
        yield {
          type: 'workspace_event',
          event_name: 'dataset_derived',
          dataset_id: 'ds-stale-nsclc',
        } satisfies StreamChunk;
      },
    });

    await firstChunkGate;
    assert.equal(state.currentConversationId, 'conv-stream-nsclc');
    assert.equal(state.isProcessing, true);

    // In-flight @mentionables fetch in Project A
    let resolveMentionablesA!: () => void;
    let mentionablesASignal!: AbortSignal;
    let mentionableItems: MentionableItem[] = [];
    let mentionLoading = false;
    const mentionablesA = runFetchMentionablesFlow({
      activeProjectId: 'syn-proj-nsclc',
      query: 'SYN',
      coordinator,
      fetchMentionables: (_projId, _query, signal) => {
        mentionablesASignal = signal!;
        return new Promise((resolve) => {
          resolveMentionablesA = () =>
            resolve({
              datasets: [
                {
                  id: 'ds-stale-nsclc',
                  name: 'SYN_ADSL_LUNG',
                  path: '@SYN_ADSL_LUNG',
                  study_name: 'SYN-NSCLC',
                  version_name: 'v1',
                  row_count: 30,
                  column_count: 8,
                },
              ],
              files: [],
              scripts: [],
            });
        });
      },
      onLoading: (loading) => {
        mentionLoading = loading;
      },
      onResolved: (items) => {
        mentionableItems = items;
      },
    });

    // Switch active project from Project A (SYN-PROJ-NSCLC) -> Project B (SYN-PROJ-HTN)
    const epochBeforeSwitch = coordinator.currentEpoch;
    await runSwitchProjectFlow({
      projectId: 'syn-proj-htn',
      coordinator,
      dispatch,
      api: {
        listDatasets: async () => [
          { id: 'ds-htn-bp', name: 'SYN_ADSL_BP', project_id: 'syn-proj-htn' } as Dataset,
        ],
        listScripts: async () => [
          { id: 'sc-htn-bp', name: 'syn_bp_clean', project_id: 'syn-proj-htn' } as Script,
        ],
        getProjectTree: async () => ({
          project_id: 'syn-proj-htn',
          project_name: 'SYN-PROJ-HTN',
          studies: [],
        }),
        listConversations: async () => [
          {
            id: 'conv-syn-htn-01',
            title: 'HTN BP Summary',
            project_id: 'syn-proj-htn',
            created_at: '2026-12-08T02:00:00Z',
            updated_at: '2026-12-08T02:05:00Z',
            message_count: 2,
          },
        ],
        listUnassignedAssets: async () => ({
          dataset_count: 0,
          script_count: 0,
          datasets: [],
          scripts: [],
        }),
      },
    });

    // Epoch incremented and EVERY in-flight Project A AbortSignal was aborted synchronously
    assert.ok(coordinator.currentEpoch > epochBeforeSwitch);
    assert.equal(restoreASignal.aborted, true);
    assert.equal(loadConvsASignal.aborted, true);
    assert.equal(streamASignal.aborted, true);
    assert.equal(mentionablesASignal.aborted, true);

    // Clear mentionLoading as ChatInput's project-switch effect does, then release ALL late Project A responses
    mentionLoading = false;
    resolveRestoreA();
    resolveLoadConvsA();
    releaseSecondChunkA();
    resolveMentionablesA();

    await Promise.all([
      restoreAPromise,
      loadConvsAPromise,
      streamAPromise,
      mentionablesA.promise,
    ]);

    // Verify ZERO stale Project A mutations leaked into Project B workspace state or @mentionables
    assert.equal(state.currentProjectId, 'syn-proj-htn');
    assert.equal(state.currentConversationId, null);
    assert.equal(state.isProcessing, false);
    assert.equal(state.messages.length, 1);
    assert.equal(state.messages[0].role, 'system');
    assert.ok(!state.messages.some((m) => m.content.includes('NSCLC')));
    assert.deepEqual(
      state.datasets.map((d) => d.id),
      ['ds-htn-bp']
    );
    assert.deepEqual(
      state.scripts.map((s) => s.id),
      ['sc-htn-bp']
    );
    assert.deepEqual(
      state.conversations.map((c) => c.id),
      ['conv-syn-htn-01']
    );
    assert.deepEqual(mentionableItems, []);
    assert.equal(mentionLoading, false);
  });

  it('exercises ProjectSelector and ChatPanel 2-step delete decision flows (0 API calls on cancel, error preservation on non-204)', async () => {
    const targetProject: Project = {
      id: 'syn-proj-htn',
      name: 'SYN-PROJ-HTN',
      description: null,
      dataset_count: 1,
      script_count: 1,
      conversation_count: 1,
      created_at: '2026-12-08T00:00:00Z',
      updated_at: '2026-12-08T00:00:00Z',
    };
    const projects: Project[] = [targetProject];
    const conversations: Conversation[] = [
      {
        id: 'conv-syn-htn-01',
        title: 'HTN Session 1',
        project_id: 'syn-proj-htn',
        created_at: '2026-12-08T00:00:00Z',
        updated_at: '2026-12-08T00:00:00Z',
        message_count: 2,
      },
    ];

    let projectDeleteApiCalls = 0;
    let convDeleteApiCalls = 0;

    // 1. ProjectSelector Cancel -> 0 API calls, dialog closes, no error
    const projCancel = await runTwoStepProjectDeleteDecision({
      projects,
      targetProject,
      decision: 'cancel',
      deleteProjectWorkspace: async () => {
        projectDeleteApiCalls += 1;
      },
    });
    assert.equal(projectDeleteApiCalls, 0);
    assert.equal(projCancel.executed, false);
    assert.equal(projCancel.confirmTarget, null);
    assert.equal(projCancel.actionError, null);

    // 2. ChatPanel Conversation Cancel -> 0 API calls, confirm closes, no error
    const convCancel = await runTwoStepConversationDeleteDecision({
      conversations,
      targetConversationId: 'conv-syn-htn-01',
      decision: 'cancel',
      deleteConversationHistory: async () => {
        convDeleteApiCalls += 1;
      },
    });
    assert.equal(convDeleteApiCalls, 0);
    assert.equal(convCancel.executed, false);
    assert.equal(convCancel.confirmTargetId, null);
    assert.equal(convCancel.historyError, null);

    // 3. ProjectSelector Confirm with non-204 error -> keeps confirm target open and surfaces error banner
    const projFail = await runTwoStepProjectDeleteDecision({
      projects,
      targetProject,
      decision: 'confirm',
      deleteProjectWorkspace: async () => {
        projectDeleteApiCalls += 1;
        throw new Error('删除未完成 (HTTP 500 · op_id=syn-op-42, status=quarantined_alert): MANIFEST_FSYNC_ERROR');
      },
    });
    assert.equal(projectDeleteApiCalls, 1);
    assert.equal(projFail.executed, false);
    assert.strictEqual(projFail.confirmTarget, targetProject);
    assert.ok(projFail.actionError?.includes('MANIFEST_FSYNC_ERROR'));
  });

  it('closes UploadModal, aborts in-flight Project A upload, and drops stale Project A preview when switching to Project B (R2-P1-4)', async () => {
    let state: AppState = {
      ...createInitialAppState(),
      currentProjectId: 'syn-proj-nsclc',
      uploadModalOpen: true,
      datasets: [
        { id: 'ds-nsclc-existing', name: 'SYN_ADSL_LUNG', project_id: 'syn-proj-nsclc' } as Dataset,
      ],
    };
    const dispatch = (action: AppAction) => {
      state = appReducer(state, action);
    };
    const coordinator = new ProjectEpochCoordinator('syn-proj-nsclc');

    // Track UploadModal UI state callbacks
    let modalStep: 'input' | 'uploading' | 'preview' = 'input';
    let modalProgress = 0;
    let modalError: string | null = null;
    let previewDataset: Dataset | null = null;
    let previewFiles: UploadFileDraft<{ name: string }>[] = [];

    let createDatasetSignal!: AbortSignal;
    let uploadFilesSignal!: AbortSignal;
    let resolveUploadFilesA!: (files: DatasetFile[]) => void;

    const uploadPromise = runDatasetUploadFlow<{ name: string }>({
      activeProjectId: state.currentProjectId,
      datasetName: 'SYN_NSCLC_INFLIGHT_UPLOAD',
      description: 'In-flight synthetic NSCLC upload started before project switch',
      files: [{ file: { name: 'SYN_ADSL_LUNG_V2.csv' } }],
      coordinator,
      api: {
        createDataset: async (opts, signal) => {
          createDatasetSignal = signal!;
          return {
            id: 'ds-nsclc-inflight',
            name: opts.name,
            project_id: opts.project_id,
          } as Dataset;
        },
        uploadFiles: (_datasetId, _files, _projectId, signal) => {
          uploadFilesSignal = signal!;
          return new Promise<DatasetFile[]>((resolve) => {
            resolveUploadFilesA = resolve;
          });
        },
        getFilePreview: async () => ({
          file_id: 'f-nsclc-inflight',
          file_name: 'SYN_ADSL_LUNG_V2.csv',
          row_count: 30,
          column_count: 2,
          columns: [
            {
              name: 'SUBJID',
              data_type: 'text',
              non_null_count: 30,
              unique_count: 30,
              sample_values: ['SYN-SUBJ-0001'],
            },
          ],
          sample_rows: [{ SUBJID: 'SYN-SUBJ-0001' }],
        }),
        getDataset: async () =>
          ({
            id: 'ds-nsclc-inflight',
            name: 'SYN_NSCLC_INFLIGHT_UPLOAD',
            project_id: 'syn-proj-nsclc',
          }) as Dataset,
      },
      onStep: (s) => {
        modalStep = s;
      },
      onProgress: (p) => {
        modalProgress = p;
      },
      onError: (e) => {
        modalError = e;
      },
      onPreviewReady: ({ dataset, files }) => {
        previewDataset = dataset;
        previewFiles = files;
      },
    });

    // Yield microtask so `createDataset` resolves and `uploadFiles` is now awaiting in flight
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(modalStep, 'uploading');
    assert.equal(modalProgress, 20);
    assert.equal(createDatasetSignal.aborted, false);
    assert.equal(uploadFilesSignal.aborted, false);

    // Researcher switches active project from Project A (`syn-proj-nsclc`) to Project B (`syn-proj-htn`)
    await runSwitchProjectFlow({
      projectId: 'syn-proj-htn',
      coordinator,
      dispatch,
      api: {
        listDatasets: async () => [
          { id: 'ds-htn-bp', name: 'SYN_ADSL_BP', project_id: 'syn-proj-htn' } as Dataset,
        ],
        listScripts: async () => [],
        getProjectTree: async () => ({
          project_id: 'syn-proj-htn',
          project_name: 'SYN-PROJ-HTN',
          studies: [],
        }),
        listConversations: async () => [],
        listUnassignedAssets: async () => ({
          dataset_count: 0,
          script_count: 0,
          datasets: [],
          scripts: [],
        }),
      },
    });

    // 1. `RESET_PROJECT_WORKSPACE` closed `uploadModalOpen` immediately (`false`)
    assert.equal(state.currentProjectId, 'syn-proj-htn');
    assert.equal(state.uploadModalOpen, false);

    // 2. In-flight Project A upload AbortSignal was aborted synchronously on project switch
    assert.equal(uploadFilesSignal.aborted, true);

    // Simulate UploadModal's project-switch `useEffect` resetting local modal state
    modalStep = 'input';
    modalProgress = 0;

    // 3. Late Project A upload response resolves AFTER switch to Project B
    resolveUploadFilesA([
      {
        id: 'f-nsclc-inflight',
        file_name: 'SYN_ADSL_LUNG_V2.csv',
        original_name: 'SYN_ADSL_LUNG_V2.csv',
        file_type: 'csv',
        file_size: 1024,
        row_count: 30,
        column_count: 2,
        parse_status: 'parsed',
        parse_error: null,
        created_at: '2026-12-08T03:00:00Z',
      },
    ]);

    const outcome = await uploadPromise;
    assert.equal(outcome.committed, false);

    // 4. ZERO Project A preview/dataset/step/error mutations leaked into Project B!
    assert.equal(previewDataset, null);
    assert.deepEqual(previewFiles, []);
    assert.equal(modalStep, 'input');
    assert.equal(modalProgress, 0);
    assert.equal(modalError, null);
    assert.deepEqual(
      state.datasets.map((d) => d.id),
      ['ds-htn-bp']
    );
  });

  it('aborts ScriptCreateModal FileReader and submit on project switch so late Project A onload never overwrites reopened Project B fields (R3-P1-1)', async () => {
    let state: AppState = {
      ...createInitialAppState(),
      currentProjectId: 'syn-proj-nsclc',
    };
    const dispatch = (action: AppAction) => {
      state = appReducer(state, action);
    };
    const coordinator = new ProjectEpochCoordinator('syn-proj-nsclc');

    // Simulate persistent ScriptCreateModal mounted in FileTree
    type FakeFile = { name: string };
    const activeReaderRef: { current: ScriptFileReaderLike<FakeFile> | null } = {
      current: null,
    };
    const readSeqRef = { current: 0 };
    const isOpenRef = { current: true };
    const currentProjectIdRef: { current: string | null } = { current: 'syn-proj-nsclc' };

    let modalCode = '"""Default template."""\ndef main(df):\n    return df\n';
    let modalDescription = '';
    let modalError: string | null = null;

    class FakeDeferredFileReader implements ScriptFileReaderLike<FakeFile> {
      result: unknown = null;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      aborted = false;
      readTarget: FakeFile | null = null;

      abort(): void {
        this.aborted = true;
      }

      readAsText(file: FakeFile): void {
        this.readTarget = file;
      }
    }

    const readers: FakeDeferredFileReader[] = [];

    // 1. In Project A (`syn-proj-nsclc`), researcher drops `syn_nsclc_secret.py` into ScriptCreateModal
    startGuardedScriptFileRead({
      file: { name: 'syn_nsclc_secret.py' },
      refs: {
        activeReaderRef,
        readSeqRef,
        isOpenRef,
        currentProjectIdRef,
      },
      getProjectEpoch: () => coordinator.currentEpoch,
      createReader: () => {
        const r = new FakeDeferredFileReader();
        readers.push(r);
        return r;
      },
      onLoaded: ({ code, extractedDescription }) => {
        modalCode = code;
        if (extractedDescription !== null) {
          modalDescription = extractedDescription;
        }
      },
      onError: (msg) => {
        modalError = msg;
      },
    });

    assert.equal(readers.length, 1);
    const readerProjectA = readers[0];
    assert.equal(readerProjectA.aborted, false);
    // Capture Project A's onload callback reference to simulate a late browser delivery even post-abort
    const capturedOnloadA = readerProjectA.onload;
    const capturedOnerrorA = readerProjectA.onerror;
    assert.ok(capturedOnloadA);

    // Also start an in-flight `runScriptCreateSubmitFlow` in Project A before switching projects
    let submitSignalA!: AbortSignal;
    let resolveSubmitA!: (script: Script) => void;
    let isCreating = false;
    let viewedScriptId: string | null = null;

    const submitPromiseA = runScriptCreateSubmitFlow({
      activeProjectId: 'syn-proj-nsclc',
      scriptData: {
        name: 'syn_nsclc_fas',
        display_name: 'SYN NSCLC FAS',
        description: 'Project A script',
        code: 'def main(df): return df',
        language: 'python',
        created_by: 'user',
      },
      coordinator,
      createScript: (_data, signal) => {
        submitSignalA = signal!;
        return new Promise<Script>((resolve) => {
          resolveSubmitA = resolve;
        });
      },
      onSubmitting: (submitting) => {
        isCreating = submitting;
      },
      onError: (err) => {
        modalError = err;
      },
      onCreated: (newScript) => {
        viewedScriptId = newScript.id;
      },
    });

    assert.equal(isCreating, true);
    assert.equal(submitSignalA.aborted, false);

    // 2. Researcher switches active project to Project B (`syn-proj-htn`)
    await runSwitchProjectFlow({
      projectId: 'syn-proj-htn',
      coordinator,
      dispatch,
      api: {
        listDatasets: async () => [],
        listScripts: async () => [],
        getProjectTree: async () => ({
          project_id: 'syn-proj-htn',
          project_name: 'SYN-PROJ-HTN',
          studies: [],
        }),
        listConversations: async () => [],
        listUnassignedAssets: async () => ({
          dataset_count: 0,
          script_count: 0,
          datasets: [],
          scripts: [],
        }),
      },
    });

    // Simulate ScriptCreateModal's project-switch effect: closes modal, aborts FileReader + submit, resets fields
    currentProjectIdRef.current = state.currentProjectId;
    isOpenRef.current = false;
    abortAndInvalidateScriptFileRead({
      activeReaderRef,
      readSeqRef,
      isOpenRef,
      currentProjectIdRef,
    });
    isCreating = false;

    assert.equal(readerProjectA.aborted, true);
    assert.equal(submitSignalA.aborted, true);
    assert.equal(activeReaderRef.current, null);

    // 3. Researcher reopens ScriptCreateModal in Project B (`syn-proj-htn`) and types Project B code & description
    isOpenRef.current = true;
    abortAndInvalidateScriptFileRead({
      activeReaderRef,
      readSeqRef,
      isOpenRef,
      currentProjectIdRef,
    });
    modalCode = 'def clean_syn_htn_bp(df):\n    return df[df["SBP"] < 180]\n';
    modalDescription = 'SYN-PROJ-HTN systolic BP filter';
    modalError = null;

    // 4. Late Project A FileReader.onload, FileReader.onerror, and createScript submit all fire AFTER Project B reopen!
    readerProjectA.result =
      '"""SYN-PROJ-NSCLC CONFIDENTIAL DOCSTRING"""\ndef leak_nsclc_cohort(df):\n    return df\n';
    capturedOnloadA!();
    capturedOnerrorA!();

    resolveSubmitA({
      id: 'sc-nsclc-late',
      name: 'syn_nsclc_fas',
      project_id: 'syn-proj-nsclc',
    } as Script);
    const submitOutcomeA = await submitPromiseA;

    // Verify ZERO overwrite of Project B's `code`, `description`, `error`, or `viewedScriptId`!
    assert.equal(submitOutcomeA.committed, false);
    assert.equal(viewedScriptId, null);
    assert.equal(
      modalCode,
      'def clean_syn_htn_bp(df):\n    return df[df["SBP"] < 180]\n'
    );
    assert.equal(modalDescription, 'SYN-PROJ-HTN systolic BP filter');
    assert.equal(modalError, null);

    // 5. Positive sanity check: a fresh FileReader started inside Project B succeeds cleanly
    startGuardedScriptFileRead({
      file: { name: 'syn_htn_clean.py' },
      refs: {
        activeReaderRef,
        readSeqRef,
        isOpenRef,
        currentProjectIdRef,
      },
      getProjectEpoch: () => coordinator.currentEpoch,
      createReader: () => {
        const r = new FakeDeferredFileReader();
        readers.push(r);
        return r;
      },
      onLoaded: ({ code, extractedDescription }) => {
        modalCode = code;
        if (extractedDescription !== null) {
          modalDescription = extractedDescription;
        }
      },
    });
    assert.equal(readers.length, 2);
    readers[1].result =
      '"""SYN-HTN-01 Validated BP Script"""\ndef transform(df):\n    return df\n';
    readers[1].onload!();
    assert.equal(
      modalCode,
      '"""SYN-HTN-01 Validated BP Script"""\ndef transform(df):\n    return df\n'
    );
    assert.equal(modalDescription, 'SYN-HTN-01 Validated BP Script');
  });
});
