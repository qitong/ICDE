import type {
  LineageGraphEdge,
  LineageManifestExportResult,
  ScriptRevisionChangeKind,
  ScriptRevisionDiffResponse,
  ScriptRevisionSummary,
} from '../types';
import { isAbortError, ProjectEpochCoordinator } from './workspaceState';

export type ScriptRequestSlot = 'list' | 'diff' | 'detail' | 'rollback' | 'save';

export interface ScriptRequestTicket {
  readonly slot: ScriptRequestSlot;
  readonly sequence: number;
  readonly projectId: string;
  readonly scriptId: string;
  readonly signal: AbortSignal;
  isCurrent: () => boolean;
  release: () => void;
}

/**
 * Deterministically sort revisions by `revision_number DESC` without mutating the input array.
 */
export function sortRevisionsDesc(
  revisions: readonly ScriptRevisionSummary[]
): ScriptRevisionSummary[] {
  return [...revisions].sort((a, b) => b.revision_number - a.revision_number);
}

/**
 * Format a 64-hex SHA-256 digest as a compact short prefix (default 8 hex chars).
 */
export function formatShortSha256(
  sha256: string | null | undefined,
  prefixLength = 8
): string {
  const cleaned = (sha256 ?? '').trim().toLowerCase();
  if (!cleaned) {
    return 'unhashed';
  }
  return cleaned.slice(0, Math.max(4, prefixLength));
}

/**
 * Format human-readable badge text for a script version & SHA-256 fingerprint
 * (e.g. `v2 · sha256:8f3a1c2b`).
 */
export function formatScriptRevisionBadge(
  revisionNumber: number | null | undefined,
  codeSha256?: string | null
): string {
  const rev =
    typeof revisionNumber === 'number' && Number.isFinite(revisionNumber) && revisionNumber >= 1
      ? Math.trunc(revisionNumber)
      : 1;
  const trimmedSha = (codeSha256 ?? '').trim();
  if (!trimmedSha) {
    return `v${rev}`;
  }
  return `v${rev} · sha256:${formatShortSha256(trimmedSha)}`;
}

/**
 * Format locked script provenance label on a derived dataset edge
 * (e.g. `Locked Script: v1 · sha256:a1b2c3d4`).
 */
export function formatLockedScriptProvenance(
  revisionNumber: number | null | undefined,
  codeSha256: string | null | undefined
): string | null {
  const hasRev =
    typeof revisionNumber === 'number' && Number.isFinite(revisionNumber) && revisionNumber >= 1;
  const trimmedSha = (codeSha256 ?? '').trim();
  if (!hasRev && !trimmedSha) {
    return null;
  }
  if (hasRev && trimmedSha) {
    return `Locked Script: v${Math.trunc(revisionNumber!)} · sha256:${formatShortSha256(
      trimmedSha
    )}`;
  }
  if (hasRev) {
    return `Locked Script: v${Math.trunc(revisionNumber!)}`;
  }
  return `Locked Script: sha256:${formatShortSha256(trimmedSha)}`;
}

/**
 * Extract the first locked script provenance label from incoming `derived_from` lineage edges
 * targeting `datasetId`.
 */
export function resolveDatasetLockedScriptLabel(
  datasetId: string,
  lineageEdges: readonly LineageGraphEdge[]
): string | null {
  for (const edge of lineageEdges) {
    if (edge.target_id !== datasetId || edge.relationship !== 'derived_from') {
      continue;
    }
    const label = formatLockedScriptProvenance(
      edge.script_revision_number,
      edge.script_code_sha256
    );
    if (label) {
      return label;
    }
  }
  return null;
}

/**
 * Format revision `change_kind` label (`initial`, `edit`, or `rollback from v1`).
 */
export function formatRevisionChangeKindLabel(
  changeKind: ScriptRevisionChangeKind,
  sourceRevisionNumber?: number | null
): string {
  if (changeKind === 'rollback') {
    if (
      typeof sourceRevisionNumber === 'number' &&
      Number.isFinite(sourceRevisionNumber) &&
      sourceRevisionNumber >= 1
    ) {
      return `rollback from v${Math.trunc(sourceRevisionNumber)}`;
    }
    return 'rollback';
  }
  if (changeKind === 'edit') {
    return 'edit';
  }
  return 'initial';
}

/**
 * Format Myers line diff summary counts (`+2 / -1 · 5 unchanged`).
 */
export function formatDiffStatsSummary(
  diff: Pick<ScriptRevisionDiffResponse, 'added_lines' | 'removed_lines' | 'unchanged_lines'>
): string {
  const added = Math.max(0, Math.trunc(diff.added_lines));
  const removed = Math.max(0, Math.trunc(diff.removed_lines));
  const unchanged = Math.max(0, Math.trunc(diff.unchanged_lines));
  return `+${added} / -${removed} · ${unchanged} unchanged`;
}

/**
 * Choose a sensible default `(fromRevision, toRevision)` pair when revisions load or update:
 * - When `>= 2` revisions exist, compares previous revision (`revisions[1]`) -> latest (`revisions[0]`).
 * - When `1` revision exists, compares `v1 -> v1`.
 * - Returns `null` when empty.
 */
export function selectDefaultDiffPair(
  revisions: readonly ScriptRevisionSummary[]
): { fromRevision: number; toRevision: number } | null {
  const sorted = sortRevisionsDesc(revisions);
  if (sorted.length === 0) {
    return null;
  }
  if (sorted.length === 1) {
    const only = sorted[0].revision_number;
    return { fromRevision: only, toRevision: only };
  }
  return {
    fromRevision: sorted[1].revision_number,
    toRevision: sorted[0].revision_number,
  };
}

/**
 * Generation & `ProjectEpochCoordinator` guard protecting script revision list, Myers diff,
 * revision preview, and append-only rollback requests across rapid script/project switches.
 *
 * Switching `(projectId, scriptId)` immediately increments the scope generation and aborts
 * all in-flight `AbortController` handles so stale responses never overwrite the active script
 * and UI loading states never wedge.
 */
export class ScriptScopedRequestGuard {
  private readonly coordinator: ProjectEpochCoordinator;
  private activeProjectId: string | null;
  private activeScriptId: string | null;
  private scopeGeneration = 0;
  private readonly slotSequences = new Map<ScriptRequestSlot, number>();
  private readonly activeHandles = new Map<ScriptRequestSlot, () => void>();

  constructor(
    coordinator: ProjectEpochCoordinator,
    initialProjectId: string | null = null,
    initialScriptId: string | null = null
  ) {
    this.coordinator = coordinator;
    this.activeProjectId = initialProjectId;
    this.activeScriptId = initialScriptId;
  }

  get currentProjectId(): string | null {
    return this.activeProjectId;
  }

  get currentScriptId(): string | null {
    return this.activeScriptId;
  }

  get generation(): number {
    return this.scopeGeneration;
  }

  setScope(projectId: string | null, scriptId: string | null): boolean {
    if (this.activeProjectId === projectId && this.activeScriptId === scriptId) {
      return false;
    }
    this.scopeGeneration += 1;
    this.activeProjectId = projectId;
    this.activeScriptId = scriptId;
    this.abortAllSlots();
    return true;
  }

  abortAllSlots(): void {
    const aborters = Array.from(this.activeHandles.values());
    this.activeHandles.clear();
    for (const abortFn of aborters) {
      abortFn();
    }
  }

  begin(slot: ScriptRequestSlot, projectId: string, scriptId: string): ScriptRequestTicket {
    this.setScope(projectId, scriptId);
    const capturedScopeGen = this.scopeGeneration;
    const nextSeq = (this.slotSequences.get(slot) ?? 0) + 1;
    this.slotSequences.set(slot, nextSeq);

    const prevAbort = this.activeHandles.get(slot);
    if (prevAbort) {
      this.activeHandles.delete(slot);
      prevAbort();
    }

    const opKey = `f18Script:${slot}`;
    const op = this.coordinator.beginOperation(opKey, projectId);
    this.activeHandles.set(slot, () => op.abort());

    const release = () => {
      if (this.slotSequences.get(slot) === nextSeq) {
        this.activeHandles.delete(slot);
      }
      op.release();
    };

    return {
      slot,
      sequence: nextSeq,
      projectId,
      scriptId,
      signal: op.signal,
      isCurrent: () =>
        !op.signal.aborted &&
        op.isCurrent() &&
        this.scopeGeneration === capturedScopeGen &&
        this.activeProjectId === projectId &&
        this.activeScriptId === scriptId &&
        this.slotSequences.get(slot) === nextSeq,
      release,
    };
  }
}

export interface ManifestExportOutcome {
  status: 'exported' | 'skipped_busy' | 'aborted_or_stale' | 'error';
  filename: string | null;
  errorMessage: string | null;
}

/**
 * Re-entrancy and project-epoch guarded executor for bottom-bar `manifest.json` downloads.
 */
export class ManifestExportRunner {
  private readonly coordinator: ProjectEpochCoordinator;
  private inFlightProjectId: string | null = null;
  private abortActiveFn: (() => void) | null = null;
  private seq = 0;

  constructor(coordinator: ProjectEpochCoordinator) {
    this.coordinator = coordinator;
  }

  get isBusy(): boolean {
    return this.inFlightProjectId !== null;
  }

  resetForProjectChange(nextProjectId: string | null): void {
    if (this.inFlightProjectId !== null && this.inFlightProjectId !== nextProjectId) {
      this.cancel();
    } else if (nextProjectId === null) {
      this.cancel();
    }
  }

  cancel(): void {
    this.seq += 1;
    this.inFlightProjectId = null;
    const abortFn = this.abortActiveFn;
    this.abortActiveFn = null;
    if (abortFn) {
      abortFn();
    }
  }

  async runExport(
    projectId: string | null,
    fetchManifest: (projectId: string, signal: AbortSignal) => Promise<LineageManifestExportResult>,
    triggerDownload: (result: LineageManifestExportResult) => void
  ): Promise<ManifestExportOutcome> {
    const trimmedProjectId = (projectId ?? '').trim();
    if (!trimmedProjectId) {
      return {
        status: 'error',
        filename: null,
        errorMessage: 'Select an active project workspace before exporting lineage manifest.',
      };
    }

    if (this.inFlightProjectId === trimmedProjectId) {
      return {
        status: 'skipped_busy',
        filename: null,
        errorMessage: null,
      };
    }

    this.cancel();
    const capturedSeq = ++this.seq;
    this.inFlightProjectId = trimmedProjectId;
    const op = this.coordinator.beginOperation('f18LineageManifestExport', trimmedProjectId);
    this.abortActiveFn = () => op.abort();

    const isStillValid = () =>
      this.seq === capturedSeq &&
      this.inFlightProjectId === trimmedProjectId &&
      op.isCurrent();

    try {
      const result = await fetchManifest(trimmedProjectId, op.signal);
      if (!isStillValid()) {
        return {
          status: 'aborted_or_stale',
          filename: null,
          errorMessage: null,
        };
      }
      triggerDownload(result);
      return {
        status: 'exported',
        filename: result.filename,
        errorMessage: null,
      };
    } catch (error) {
      if (!isStillValid() || isAbortError(error)) {
        return {
          status: 'aborted_or_stale',
          filename: null,
          errorMessage: null,
        };
      }
      return {
        status: 'error',
        filename: null,
        errorMessage:
          error instanceof Error ? error.message : 'Failed to export lineage manifest',
      };
    } finally {
      if (this.seq === capturedSeq) {
        this.inFlightProjectId = null;
        this.abortActiveFn = null;
      }
      op.release();
    }
  }
}

export type ScriptContractParseStatus = 'ok' | 'syntax_error' | 'no_entry_function';
export type ScriptContractParamKind =
  | 'positional_or_keyword'
  | 'positional_only'
  | 'keyword_only'
  | 'var_positional'
  | 'var_keyword';
export type ScriptContractAlignmentStatus =
  | 'stale'
  | 'aligned_latest'
  | 'locked_older_revision';

export interface ScriptContractSyntaxError {
  message: string;
  lineno: number;
  offset: number;
  text: string;
}

export interface ScriptContractParameter {
  name: string;
  display_name: string;
  kind: ScriptContractParamKind;
  type_annotation: string;
  required: boolean;
  default_repr: string | null;
  default_value: unknown;
  description: string;
}

export interface ScriptContractReturns {
  return_annotation: string;
  description: string;
}

export interface ScriptContractAvailableRevision {
  revision_number: number;
  code_sha256: string;
  change_kind: ScriptRevisionChangeKind;
  created_at: string;
}

export interface ScriptContractDownstreamDataset {
  dataset_id: string;
  dataset_name: string;
  version: string | null;
  version_name: string | null;
  study_name: string | null;
  parent_dataset_id: string | null;
  source_dataset_id: string | null;
  locked_revision_number: number | null;
  locked_code_sha256: string | null;
  is_stale: boolean;
  stale_reason: string | null;
  alignment_status: ScriptContractAlignmentStatus;
}

export interface ScriptContractProposedParametersSchema {
  type: string;
  properties: Record<
    string,
    {
      type: string;
      description: string;
      default?: unknown;
    }
  >;
  required: string[];
}

export interface ScriptContractProposedReturnsSchema {
  type: string;
  description: string;
}

export interface ScriptContractInspection {
  script_id: string;
  project_id: string;
  script_name: string;
  inspected_revision_number: number;
  inspected_code_sha256: string;
  current_revision_number: number;
  current_code_sha256: string;
  is_current_revision: boolean;
  parse_status: ScriptContractParseStatus;
  syntax_error: ScriptContractSyntaxError | null;
  entry_function: string | null;
  entry_function_signature: string | null;
  is_async_entry: boolean;
  parameters: ScriptContractParameter[];
  returns: ScriptContractReturns | null;
  summary: string;
  proposed_parameters_schema: ScriptContractProposedParametersSchema | null;
  proposed_returns_schema: ScriptContractProposedReturnsSchema | null;
  proposed_description: string | null;
  available_revisions: ScriptContractAvailableRevision[];
  downstream_datasets: ScriptContractDownstreamDataset[];
  downstream_total: number;
  downstream_aligned_latest: number;
  downstream_locked_older_revision: number;
  downstream_stale: number;
}

export interface ScriptContractInspectionTicket {
  readonly sequence: number;
  readonly projectId: string;
  readonly scriptId: string;
  readonly revisionNumber: number | null;
  readonly signal: AbortSignal;
  isCurrent: () => boolean;
  release: () => void;
}

/**
 * Classify a downstream derived dataset against the current script revision.
 */
export function classifyDownstreamAlignment(input: {
  is_stale: boolean;
  locked_revision_number: number | null;
  locked_code_sha256: string | null;
  current_revision_number: number;
  current_code_sha256: string;
}): ScriptContractAlignmentStatus {
  if (input.is_stale) {
    return 'stale';
  }
  const lockedSha = (input.locked_code_sha256 ?? '').trim();
  if (
    input.locked_revision_number !== null &&
    input.locked_revision_number === input.current_revision_number &&
    (!lockedSha || lockedSha === input.current_code_sha256)
  ) {
    return 'aligned_latest';
  }
  return 'locked_older_revision';
}

/**
 * Human-readable badge for downstream alignment, including locked revision when stale.
 */
export function formatDownstreamAlignmentBadge(
  item: Pick<
    ScriptContractDownstreamDataset,
    'alignment_status' | 'locked_revision_number' | 'is_stale'
  >,
  currentRevisionNumber: number
): string {
  if (item.alignment_status === 'stale' || item.is_stale) {
    if (
      typeof item.locked_revision_number === 'number' &&
      item.locked_revision_number !== currentRevisionNumber
    ) {
      return `Stale（待重算） · r${item.locked_revision_number}`;
    }
    return 'Stale（待重算）';
  }
  if (item.alignment_status === 'aligned_latest') {
    return `对齐当前修订 r${currentRevisionNumber}`;
  }
  if (typeof item.locked_revision_number === 'number') {
    return `锁定旧修订 r${item.locked_revision_number}`;
  }
  return '未记录修订锁';
}

export function sortDownstreamImpactItems(
  items: readonly ScriptContractDownstreamDataset[]
): ScriptContractDownstreamDataset[] {
  const rank: Record<ScriptContractAlignmentStatus, number> = {
    stale: 0,
    locked_older_revision: 1,
    aligned_latest: 2,
  };
  return [...items].sort((a, b) => {
    const rankDelta = rank[a.alignment_status] - rank[b.alignment_status];
    if (rankDelta !== 0) {
      return rankDelta;
    }
    const nameDelta = a.dataset_name.toLowerCase().localeCompare(b.dataset_name.toLowerCase());
    if (nameDelta !== 0) {
      return nameDelta;
    }
    return a.dataset_id.localeCompare(b.dataset_id);
  });
}

export function canApplyInspectedContract(
  inspection:
    | (Pick<
        ScriptContractInspection,
        'is_current_revision' | 'parse_status' | 'entry_function' | 'proposed_parameters_schema'
      > &
        Partial<
          Pick<ScriptContractInspection, 'inspected_revision_number' | 'inspected_code_sha256'>
        >)
    | null,
  currentScript?: {
    current_revision_number?: number | null;
    code_sha256?: string | null;
  } | null
): boolean {
  if (!inspection) {
    return false;
  }
  if (
    !(
      inspection.is_current_revision &&
      inspection.parse_status === 'ok' &&
      Boolean(inspection.entry_function) &&
      inspection.proposed_parameters_schema !== null
    )
  ) {
    return false;
  }
  if (!currentScript) {
    return true;
  }
  const currentRevision = currentScript.current_revision_number;
  const currentSha = (currentScript.code_sha256 ?? '').trim();
  if (
    typeof currentRevision === 'number' &&
    currentRevision !== inspection.inspected_revision_number
  ) {
    return false;
  }
  if (currentSha && currentSha !== inspection.inspected_code_sha256) {
    return false;
  }
  return true;
}

export function formatSyntaxDiagnostic(
  syntaxError: ScriptContractSyntaxError | null | undefined
): string | null {
  if (!syntaxError) {
    return null;
  }
  return `行 ${syntaxError.lineno}, 列 ${syntaxError.offset}`;
}

/**
 * Deterministic race guard for read-only contract inspection requests.
 * Keyed by `(projectId, scriptId, revisionNumber)` plus a monotonic `requestSeq`.
 */
export class ScriptContractInspectionGuard {
  private activeProjectId: string | null;
  private activeScriptId: string | null;
  private activeRevisionNumber: number | null;
  private requestSeq = 0;
  private activeController: AbortController | null = null;

  constructor(
    initialProjectId: string | null = null,
    initialScriptId: string | null = null,
    initialRevisionNumber: number | null = null
  ) {
    this.activeProjectId = initialProjectId;
    this.activeScriptId = initialScriptId;
    this.activeRevisionNumber = initialRevisionNumber;
  }

  get currentProjectId(): string | null {
    return this.activeProjectId;
  }

  get currentScriptId(): string | null {
    return this.activeScriptId;
  }

  get currentRevisionNumber(): number | null {
    return this.activeRevisionNumber;
  }

  get sequence(): number {
    return this.requestSeq;
  }

  setScope(
    projectId: string | null,
    scriptId: string | null,
    revisionNumber: number | null
  ): boolean {
    if (
      this.activeProjectId === projectId &&
      this.activeScriptId === scriptId &&
      this.activeRevisionNumber === revisionNumber
    ) {
      return false;
    }
    this.abortInFlight();
    this.activeProjectId = projectId;
    this.activeScriptId = scriptId;
    this.activeRevisionNumber = revisionNumber;
    return true;
  }

  abortInFlight(): void {
    this.requestSeq += 1;
    const controller = this.activeController;
    this.activeController = null;
    if (controller) {
      controller.abort();
    }
  }

  shouldClearSnapshot(): boolean {
    return this.activeProjectId === null || this.activeScriptId === null;
  }

  begin(
    projectId: string,
    scriptId: string,
    revisionNumber: number | null
  ): ScriptContractInspectionTicket {
    this.setScope(projectId, scriptId, revisionNumber);
    this.abortInFlight();
    const capturedSeq = this.requestSeq;
    const controller = new AbortController();
    this.activeController = controller;

    return {
      sequence: capturedSeq,
      projectId,
      scriptId,
      revisionNumber,
      signal: controller.signal,
      isCurrent: () =>
        !controller.signal.aborted &&
        this.requestSeq === capturedSeq &&
        this.activeProjectId === projectId &&
        this.activeScriptId === scriptId &&
        this.activeRevisionNumber === revisionNumber,
      release: () => {
        if (this.activeController === controller && this.requestSeq === capturedSeq) {
          this.activeController = null;
        }
      },
    };
  }
}

export function triggerBrowserTextDownload(result: LineageManifestExportResult): void {
  if (typeof document === 'undefined' || typeof Blob === 'undefined') {
    return;
  }
  const urlApi = typeof URL !== 'undefined' ? URL : undefined;
  if (!urlApi || typeof urlApi.createObjectURL !== 'function') {
    return;
  }
  const blob = new Blob([result.content], {
    type: result.contentType || 'application/json; charset=utf-8',
  });
  const objectUrl = urlApi.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = result.filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    if (typeof urlApi.revokeObjectURL === 'function') {
      urlApi.revokeObjectURL(objectUrl);
    }
  }
}
