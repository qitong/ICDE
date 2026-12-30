import type {
  AppState,
  MentionableItem,
  ReferenceDocumentSummary,
  ReferenceDocumentDetail,
  ReferenceFileType,
  ReferenceSearchHit,
  ReferenceTocItem,
} from '../types';

export const ALLOWED_REFERENCE_EXTENSIONS = ['.md', '.txt', '.pdf', '.docx', '.json'] as const;
export const REFERENCE_FILE_ACCEPT_ATTR = '.md,.txt,.pdf,.docx,.json';

export const FORBIDDEN_REFERENCE_EXECUTABLE_EXTENSIONS = new Set<string>([
  '.exe',
  '.dll',
  '.so',
  '.dylib',
  '.bin',
  '.com',
  '.msi',
  '.scr',
  '.bat',
  '.cmd',
  '.ps1',
  '.psm1',
  '.vbs',
  '.vbe',
  '.js',
  '.cjs',
  '.mjs',
  '.jse',
  '.wsf',
  '.wsh',
  '.sh',
  '.bash',
  '.zsh',
  '.dash',
  '.ksh',
  '.csh',
  '.fish',
  '.py',
  '.pyc',
  '.pyo',
  '.pyw',
  '.pl',
  '.pm',
  '.rb',
  '.php',
  '.lua',
  '.jar',
  '.war',
  '.class',
  '.apk',
  '.app',
  '.dmg',
  '.pkg',
  '.deb',
  '.rpm',
  '.elf',
  '.run',
  '.out',
  '.html',
  '.htm',
  '.xhtml',
  '.svg',
  '.hta',
  '.chm',
  '.lnk',
  '.reg',
  '.inf',
  '.cpl',
  '.docm',
  '.dotm',
  '.xlsm',
  '.pptm',
  '.ts',
  '.vba',
  '.ocx',
]);

export interface MentionInsertionResult {
  text: string;
  cursorIndex: number;
}

export interface ActiveReferenceRequestSlot {
  projectId: string;
  referenceId: string;
  ticket: number;
}

export interface ActiveReferenceSearchSlot {
  projectId: string;
  referenceId: string | null;
  query: string;
  ticket: number;
}

export interface TextHighlightSegment {
  text: string;
  highlighted: boolean;
}

export type ReferenceClauseStatus = 'added' | 'removed' | 'modified' | 'same';
export type ReferenceParagraphChange = { kind: 'added' | 'removed' | 'same'; text: string };

export interface ReferenceClauseComparison {
  key: string;
  title: string;
  status: ReferenceClauseStatus;
  baselineSectionId: string | null;
  targetSectionId: string | null;
  paragraphs: ReferenceParagraphChange[];
}

export interface ReferenceComparison {
  clauses: ReferenceClauseComparison[];
  counts: Record<ReferenceClauseStatus, number>;
}

export interface ActiveReferenceCompareSlot {
  projectId: string;
  baselineId: string;
  targetId: string;
  ticket: number;
}

/** One ticket owns both GETs. Closing or changing either side invalidates both responses. */
export class ReferenceCompareGuard {
  private nextTicket = 0;
  private activeSlot: ActiveReferenceCompareSlot | null = null;
  private controller: AbortController | null = null;

  begin(projectId: string, baselineId: string, targetId: string) {
    this.abort();
    const controller = new AbortController();
    const slot = { projectId, baselineId, targetId, ticket: ++this.nextTicket };
    this.controller = controller;
    this.activeSlot = slot;
    return {
      slot,
      signal: controller.signal,
      isCurrent: (currentProjectId: string | null, currentBaselineId: string | null, currentTargetId: string | null, isOpen: boolean) =>
        isOpen && !controller.signal.aborted && this.activeSlot?.ticket === slot.ticket &&
        currentProjectId === projectId && currentBaselineId === baselineId && currentTargetId === targetId,
      settle: (prev: ActiveReferenceCompareSlot | null) => {
        if (this.activeSlot?.ticket === slot.ticket) {
          this.activeSlot = null;
          this.controller = null;
        }
        return prev?.ticket === slot.ticket ? null : prev;
      },
    };
  }

  abort(): void {
    this.controller?.abort();
    this.controller = null;
    this.activeSlot = null;
  }
}

function normalizeClausePath(path: string): string {
  return path.normalize('NFKC').replace(/\s*\(Part \d+\/\d+\)$/i, '').replace(/\s+/g, ' ').trim().toLowerCase();
}

function splitParagraphs(content: string): string[] {
  return content.trim().split(/\n\s*\n+/).map((part) => part.trim()).filter(Boolean);
}

/** Myers shortest edit path over paragraphs; equal paragraphs remain visible for context. */
export function diffReferenceParagraphs(baseline: string[], target: string[]): ReferenceParagraphChange[] {
  const n = baseline.length;
  const m = target.length;
  const frontier = new Map<number, number>([[1, 0]]);
  const trace: Map<number, number>[] = [];
  for (let distance = 0; distance <= n + m; distance++) {
    trace.push(new Map(frontier));
    for (let diagonal = -distance; diagonal <= distance; diagonal += 2) {
      const down = diagonal === -distance ||
        (diagonal !== distance && (frontier.get(diagonal - 1) ?? -1) < (frontier.get(diagonal + 1) ?? -1));
      let x = down ? (frontier.get(diagonal + 1) ?? 0) : (frontier.get(diagonal - 1) ?? 0) + 1;
      let y = x - diagonal;
      while (x < n && y < m && baseline[x] === target[y]) { x++; y++; }
      frontier.set(diagonal, x);
      if (x !== n || y !== m) continue;

      const changes: ReferenceParagraphChange[] = [];
      for (let step = distance; step > 0; step--) {
        const previous = trace[step];
        const currentDiagonal = x - y;
        const cameDown = currentDiagonal === -step ||
          (currentDiagonal !== step && (previous.get(currentDiagonal - 1) ?? -1) < (previous.get(currentDiagonal + 1) ?? -1));
        const previousDiagonal = cameDown ? currentDiagonal + 1 : currentDiagonal - 1;
        const previousX = previous.get(previousDiagonal) ?? 0;
        const previousY = previousX - previousDiagonal;
        while (x > previousX && y > previousY) {
          changes.push({ kind: 'same', text: baseline[--x] });
          y--;
        }
        if (cameDown) changes.push({ kind: 'added', text: target[--y] });
        else changes.push({ kind: 'removed', text: baseline[--x] });
      }
      while (x > 0 && y > 0) { changes.push({ kind: 'same', text: baseline[--x] }); y--; }
      return changes.reverse();
    }
  }
  return [];
}

/** Exact normalized chapter-path pairing; repeated titles pair by occurrence, parser chunks rejoin. */
export function compareReferenceDocuments(baseline: ReferenceDocumentDetail, target: ReferenceDocumentDetail): ReferenceComparison {
  if (baseline.id === target.id || baseline.project_id !== target.project_id) {
    throw new Error('Choose two different references in the same project.');
  }
  if (!baseline.has_text_layer || !target.has_text_layer || baseline.parse_status !== 'parsed' || target.parse_status !== 'parsed') {
    throw new Error('该资料无可用文本层，不支持正文条款对照');
  }
  type Chapter = { key: string; title: string; sectionId: string; paragraphs: string[] };
  const chapters = (doc: ReferenceDocumentDetail): Chapter[] => {
    const grouped: Chapter[] = [];
    const occurrences = new Map<string, number>();
    for (const section of [...doc.sections].sort((a, b) => a.section_index - b.section_index)) {
      const normalized = normalizeClausePath(section.section_path || formatTocOutlineLabel(section));
      const previous = grouped[grouped.length - 1];
      if (previous && previous.key.startsWith(`${normalized}\u0000`) &&
          /\(Part \d+\/\d+\)$/i.test(section.section_path)) {
        previous.paragraphs.push(...splitParagraphs(section.content));
        continue;
      }
      const occurrence = (occurrences.get(normalized) ?? 0) + 1;
      occurrences.set(normalized, occurrence);
      grouped.push({ key: `${normalized}\u0000${occurrence}`, title: section.section_path.replace(/\s*\(Part \d+\/\d+\)$/i, ''), sectionId: section.id, paragraphs: splitParagraphs(section.content) });
    }
    return grouped;
  };
  const base = chapters(baseline);
  const next = chapters(target);
  const baseByKey = new Map(base.map((chapter) => [chapter.key, chapter]));
  const nextKeys = new Set(next.map((chapter) => chapter.key));
  const clauses: ReferenceClauseComparison[] = next.map((chapter) => {
    const previous = baseByKey.get(chapter.key);
    const paragraphs = diffReferenceParagraphs(previous?.paragraphs ?? [], chapter.paragraphs);
    return {
      key: chapter.key,
      title: chapter.title,
      status: !previous ? 'added' : paragraphs.some((part) => part.kind !== 'same') ? 'modified' : 'same',
      baselineSectionId: previous?.sectionId ?? null,
      targetSectionId: chapter.sectionId,
      paragraphs,
    };
  });
  for (const chapter of base) {
    if (!nextKeys.has(chapter.key)) {
      clauses.push({ key: chapter.key, title: chapter.title, status: 'removed', baselineSectionId: chapter.sectionId, targetSectionId: null,
        paragraphs: chapter.paragraphs.map((text) => ({ kind: 'removed', text })) });
    }
  }
  const counts: ReferenceComparison['counts'] = { added: 0, removed: 0, modified: 0, same: 0 };
  for (const clause of clauses) counts[clause.status]++;
  return { clauses, counts };
}

/**
 * Ticket-based `(projectId, referenceId, ticket)` race guard for `ReferenceReaderView` document
 * detail loading (`A -> B -> A` rapid reference switching or `Project A -> Project B` switching).
 *
 * Callers settle loading state in `finally` using `settleSlot(prev, ticket)`:
 * `prev?.ticket === ticket ? null : prev`, ensuring an aborted or superseded ticket NEVER clears
 * a newer request's loading indicator and NEVER flashes stale clauses from a previous reference.
 */
export class ReferenceRequestGuard {
  private nextTicket = 0;
  private activeSlot: ActiveReferenceRequestSlot | null = null;
  private activeController: AbortController | null = null;

  begin(projectId: string, referenceId: string): {
    slot: ActiveReferenceRequestSlot;
    signal: AbortSignal;
    isCurrent: (currentActiveProjectId: string | null, currentSelectedReferenceId: string | null) => boolean;
    settle: (prev: ActiveReferenceRequestSlot | null) => ActiveReferenceRequestSlot | null;
  } {
    this.abort();
    this.nextTicket += 1;
    const ticket = this.nextTicket;
    const controller = new AbortController();
    const slot: ActiveReferenceRequestSlot = {
      projectId,
      referenceId,
      ticket,
    };
    this.activeSlot = slot;
    this.activeController = controller;

    return {
      slot,
      signal: controller.signal,
      isCurrent: (currentActiveProjectId, currentSelectedReferenceId) =>
        !controller.signal.aborted &&
        this.activeSlot !== null &&
        this.activeSlot.ticket === ticket &&
        this.activeSlot.projectId === projectId &&
        this.activeSlot.referenceId === referenceId &&
        currentActiveProjectId === projectId &&
        currentSelectedReferenceId === referenceId,
      settle: (prev) => {
        if (this.activeSlot?.ticket === ticket) {
          this.activeSlot = null;
          this.activeController = null;
        }
        return prev?.ticket === ticket ? null : prev;
      },
    };
  }

  abort(): void {
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }
    this.activeSlot = null;
  }

  get currentTicket(): number {
    return this.nextTicket;
  }
}

/**
 * Ticket-based `(projectId, referenceId, query, ticket)` race guard for inline BM25 clause search.
 */
export class ReferenceSearchGuard {
  private nextTicket = 0;
  private activeSlot: ActiveReferenceSearchSlot | null = null;
  private activeController: AbortController | null = null;

  begin(projectId: string, referenceId: string | null, query: string): {
    slot: ActiveReferenceSearchSlot;
    signal: AbortSignal;
    isCurrent: (currentActiveProjectId: string | null, currentSelectedReferenceId: string | null) => boolean;
    settle: (prev: ActiveReferenceSearchSlot | null) => ActiveReferenceSearchSlot | null;
  } {
    this.abort();
    this.nextTicket += 1;
    const ticket = this.nextTicket;
    const controller = new AbortController();
    const slot: ActiveReferenceSearchSlot = {
      projectId,
      referenceId,
      query,
      ticket,
    };
    this.activeSlot = slot;
    this.activeController = controller;

    return {
      slot,
      signal: controller.signal,
      isCurrent: (currentActiveProjectId, currentSelectedReferenceId) =>
        !controller.signal.aborted &&
        this.activeSlot !== null &&
        this.activeSlot.ticket === ticket &&
        currentActiveProjectId === projectId &&
        currentSelectedReferenceId === referenceId,
      settle: (prev) => {
        if (this.activeSlot?.ticket === ticket) {
          this.activeSlot = null;
          this.activeController = null;
        }
        return prev?.ticket === ticket ? null : prev;
      },
    };
  }

  abort(): void {
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }
    this.activeSlot = null;
  }
}

export function isReferenceTabAvailable(
  state: Pick<AppState, 'currentProjectId'> & {
    selectedReferenceId?: string | null;
    references?: ReferenceDocumentSummary[] | unknown;
  }
): boolean {
  if (!state.currentProjectId) return false;
  if (state.selectedReferenceId) return true;
  if (!Array.isArray(state.references)) return false;
  return state.references.some((r) => r.project_id === state.currentProjectId);
}

export function isValidReferenceBasename(candidate: string): boolean {
  if (!candidate) return false;
  if (candidate.includes('/') || candidate.includes('\\')) return false;
  if (
    candidate === '.' ||
    candidate === '..' ||
    candidate.startsWith('..') ||
    candidate.endsWith('..')
  ) {
    return false;
  }
  for (let i = 0; i < candidate.length; i++) {
    const code = candidate.charCodeAt(i);
    if (code < 32 || code === 127) return false;
  }
  return true;
}

export function validateClientReferenceFilename(filename: string): {
  valid: boolean;
  extension: string;
  errorMessage: string | null;
} {
  const raw = filename || '';
  for (let i = 0; i < raw.length; i++) {
    const code = raw.charCodeAt(i);
    if (code < 32 || code === 127) {
      return {
        valid: false,
        extension: '',
        errorMessage: 'Reference filename contains invalid control characters.',
      };
    }
  }
  if (raw.includes('/') || raw.includes('\\')) {
    return {
      valid: false,
      extension: '',
      errorMessage: 'Reference filename must not contain path separators.',
    };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return {
      valid: false,
      extension: '',
      errorMessage: 'Reference filename is empty.',
    };
  }
  if (!isValidReferenceBasename(trimmed)) {
    return {
      valid: false,
      extension: '',
      errorMessage: 'Invalid reference filename.',
    };
  }
  const dotIdx = trimmed.lastIndexOf('.');
  if (dotIdx <= 0) {
    return {
      valid: false,
      extension: '',
      errorMessage: `Unsupported file "${trimmed}". Allowed formats: .md, .txt, .pdf, .docx, .json (CDISC USDM v4.0).`,
    };
  }
  const ext = trimmed.slice(dotIdx).toLowerCase();
  if (!(ALLOWED_REFERENCE_EXTENSIONS as readonly string[]).includes(ext)) {
    return {
      valid: false,
      extension: ext,
      errorMessage: `Unsupported format "${ext}". Only .md, .txt, .pdf, .docx, and CDISC USDM v4.0 .json reference documents are permitted.`,
    };
  }
  const segments = trimmed.split('.');
  for (let i = 1; i < segments.length - 1; i++) {
    const seg = segments[i].trim().toLowerCase();
    if (seg && FORBIDDEN_REFERENCE_EXECUTABLE_EXTENSIONS.has(`.${seg}`)) {
      return {
        valid: false,
        extension: ext,
        errorMessage: `Disallowed inner executable or script extension ".${seg}" in "${trimmed}".`,
      };
    }
  }
  return {
    valid: true,
    extension: ext,
    errorMessage: null,
  };
}

export function formatReferenceFormatBadge(fileType: ReferenceFileType | string): string {
  return (fileType || '').trim().toUpperCase() || 'DOC';
}

export function formatReferencePageBadge(
  pageStart?: number | null,
  pageEnd?: number | null
): string | null {
  if (pageStart == null && pageEnd == null) return null;
  if (pageStart != null && (pageEnd == null || pageEnd === pageStart)) {
    return `p.${pageStart}`;
  }
  if (pageStart == null && pageEnd != null) {
    return `p.${pageEnd}`;
  }
  return `pp.${pageStart}-${pageEnd}`;
}

export function formatReferenceFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function buildReferenceMentionPath(filename: string): string {
  const clean = (filename || '').trim().replace(/^@?references\//i, '');
  return `@references/${clean}`;
}

export function referenceSummaryToMentionableItem(
  ref: ReferenceDocumentSummary
): MentionableItem {
  return {
    type: 'reference',
    id: ref.id,
    name: ref.filename,
    path: buildReferenceMentionPath(ref.filename),
    metadata: {
      title: ref.title,
      file_type: ref.file_type,
      page_count: ref.page_count,
      section_count: ref.section_count,
      has_text_layer: ref.has_text_layer,
      parse_status: ref.parse_status,
      description: ref.title !== ref.filename ? ref.title : undefined,
    },
  };
}

/**
 * Merge local `state.references` into `@` mentionable items for the active project so
 * `@references/<filename>` autocomplete responds instantaneously and stays consistent with
 * backend `/api/chat/mentionables`.
 */
export function mergeProjectReferencesIntoMentionables(
  apiItems: MentionableItem[],
  projectReferences: ReferenceDocumentSummary[],
  activeProjectId: string | null,
  rawQuery: string
): MentionableItem[] {
  if (!activeProjectId) return apiItems;
  const scopedRefs = projectReferences.filter((r) => r.project_id === activeProjectId);
  if (scopedRefs.length === 0) return apiItems;

  const q = (rawQuery || '').trim().toLowerCase();
  const subQuery = q.startsWith('references/') ? q.slice('references/'.length) : q;
  const isReferencesPrefix = 'references/'.startsWith(q) || q === 'references';

  const existingRefIds = new Set(
    apiItems.filter((item) => item.type === 'reference').map((item) => item.id)
  );
  const localMatches: MentionableItem[] = [];

  for (const ref of scopedRefs) {
    if (existingRefIds.has(ref.id)) continue;
    const pathLower = buildReferenceMentionPath(ref.filename).slice(1).toLowerCase();
    const matches =
      !q ||
      isReferencesPrefix ||
      pathLower.includes(q) ||
      ref.filename.toLowerCase().includes(subQuery) ||
      (ref.title || '').toLowerCase().includes(subQuery);
    if (matches) {
      localMatches.push(referenceSummaryToMentionableItem(ref));
    }
  }

  return [...apiItems, ...localMatches];
}

/**
 * Extract unique `@references/<filename>` mentions from a chat input string in appearance order.
 */
export function parseInlineReferenceMentions(message: string): string[] {
  if (!message || !message.toLowerCase().includes('@references/')) {
    return [];
  }
  const regex = /(?:^|[\s([{"'“‘])@references\/([^\s,;:\])}>"'”’?！!。]+)/gi;
  const seen = new Set<string>();
  const results: string[] = [];
  let match: RegExpExecArray | null;
  while ((match = regex.exec(message)) !== null) {
    const cleaned = match[1].trim().replace(/[.,;:!?"')\]>}。，；：！？]+$/g, '');
    if (!cleaned || !isValidReferenceBasename(cleaned)) continue;
    const lower = cleaned.toLowerCase();
    if (!seen.has(lower)) {
      seen.add(lower);
      results.push(cleaned);
    }
  }
  return results;
}

/**
 * Insert a selected `@` mention path at `[mentionStartIndex, mentionStartIndex + 1 + query.length)`
 * and compute the exact caret position immediately following the single trailing separator space.
 */
export function insertMentionPathWithCursor(
  currentMessage: string,
  mentionStartIndex: number,
  mentionQuery: string,
  mentionPath: string
): MentionInsertionResult {
  if (mentionStartIndex < 0 || mentionStartIndex >= currentMessage.length) {
    const prefix = currentMessage.trimEnd();
    const text = prefix ? `${prefix} ${mentionPath} ` : `${mentionPath} `;
    return {
      text,
      cursorIndex: text.length,
    };
  }
  const beforeAt = currentMessage.slice(0, mentionStartIndex);
  const replaceEnd = Math.min(
    currentMessage.length,
    mentionStartIndex + 1 + mentionQuery.length
  );
  const afterQuery = currentMessage.slice(replaceEnd);
  const needsLeadingSpace = beforeAt.length > 0 && !/\s$/.test(beforeAt);
  const spacer = needsLeadingSpace ? ' ' : '';
  const prefixWithSeparator = `${beforeAt}${spacer}${mentionPath} `;
  const normalizedTrailing = afterQuery.startsWith(' ') ? afterQuery.slice(1) : afterQuery;
  return {
    text: `${prefixWithSeparator}${normalizedTrailing}`,
    cursorIndex: prefixWithSeparator.length,
  };
}

/**
 * Insert a selected `@` mention path at `[mentionStartIndex, mentionStartIndex + 1 + query.length)`.
 */
export function insertMentionPathIntoMessage(
  currentMessage: string,
  mentionStartIndex: number,
  mentionQuery: string,
  mentionPath: string
): string {
  return insertMentionPathWithCursor(
    currentMessage,
    mentionStartIndex,
    mentionQuery,
    mentionPath
  ).text;
}

export function buildSectionDomId(sectionId: string): string {
  return `reference-section-${sectionId}`;
}

export function formatTocOutlineLabel(item: Pick<ReferenceTocItem, 'section_number' | 'heading_title'>): string {
  const num = (item.section_number || '').trim();
  const title = (item.heading_title || '').trim();
  if (!num) return title || 'Untitled Section';
  if (title.toLowerCase().startsWith(num.toLowerCase())) {
    return title;
  }
  return `${num} ${title}`.trim();
}

export function formatReferenceHitCitation(hit: Pick<ReferenceSearchHit, 'filename' | 'section_path' | 'page_start' | 'page_end'>): string {
  const pageBadge = formatReferencePageBadge(hit.page_start, hit.page_end);
  if (pageBadge) {
    return `[Reference: ${hit.filename} | Section: ${hit.section_path} | Page: ${pageBadge}]`;
  }
  return `[Reference: ${hit.filename} | Section: ${hit.section_path}]`;
}

/**
 * Split `text` into highlighted and plain segments for safe React rendering (zero `dangerouslySetInnerHTML`).
 */
export function splitTextWithQueryHighlights(
  text: string,
  rawQuery: string
): TextHighlightSegment[] {
  if (!text) return [];
  const rawTerms = (rawQuery || '')
    .trim()
    .split(/\s+/)
    .map((t) => t.trim())
    .filter((t) => t.length >= 2 || /[\u4e00-\u9fff]/.test(t));
  if (rawTerms.length === 0) {
    return [{ text, highlighted: false }];
  }

  const uniqueTerms = Array.from(new Set(rawTerms.map((t) => t.toLowerCase()))).sort(
    (a, b) => b.length - a.length
  );
  const escaped = uniqueTerms
    .slice(0, 12)
    .map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (escaped.length === 0) {
    return [{ text, highlighted: false }];
  }

  const pattern = new RegExp(`(${escaped.join('|')})`, 'gi');
  const parts = text.split(pattern);
  const segments: TextHighlightSegment[] = [];
  const termSet = new Set(uniqueTerms);

  for (const part of parts) {
    if (!part) continue;
    segments.push({
      text: part,
      highlighted: termSet.has(part.toLowerCase()),
    });
  }
  return segments.length > 0 ? segments : [{ text, highlighted: false }];
}
