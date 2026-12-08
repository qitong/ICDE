import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';

import type { Dataset, Project, Script } from '../../types';
import { partitionAssetsByProject } from '../treeFilter';
import {
  appReducer,
  createInitialAppState,
  executeTwoStepDelete,
  mapApiChatMessagesToUiMessages,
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
});
