import type {
  AppState,
  MentionableItem,
  ReferenceDocumentSummary,
  ReferenceFileType,
  ReferenceSearchHit,
  ReferenceTocItem,
} from '../types';

export const ALLOWED_REFERENCE_EXTENSIONS = ['.md', '.txt', '.pdf', '.docx'] as const;
export const REFERENCE_FILE_ACCEPT_ATTR = '.md,.txt,.pdf,.docx';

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
      errorMessage: `Unsupported file "${trimmed}". Allowed formats: .md, .txt, .pdf, .docx.`,
    };
  }
  const ext = trimmed.slice(dotIdx).toLowerCase();
  if (!(ALLOWED_REFERENCE_EXTENSIONS as readonly string[]).includes(ext)) {
    return {
      valid: false,
      extension: ext,
      errorMessage: `Unsupported format "${ext}". Only .md, .txt, .pdf, and .docx reference documents are permitted.`,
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
