import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BookMarked,
  BookOpen,
  Check,
  Copy,
  FileText,
  Hash,
  Loader2,
  Search,
  ShieldCheck,
  X,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import type {
  ReferenceDocumentDetail,
  ReferenceSearchHit,
  ReferenceSearchResponse,
  UsdmProtocolDiffResponse,
  UsdmProtocolStructureResponse,
} from '../../types';
import {
  type ActiveReferenceRequestSlot,
  type ActiveReferenceSearchSlot,
  type ActiveReferenceCompareSlot,
  buildReferenceMentionPath,
  buildSectionDomId,
  formatReferenceFileSize,
  formatReferenceFormatBadge,
  formatReferenceHitCitation,
  formatReferencePageBadge,
  formatTocOutlineLabel,
  ReferenceRequestGuard,
  ReferenceSearchGuard,
  ReferenceCompareGuard,
  compareReferenceDocuments,
  splitTextWithQueryHighlights,
} from '../../utils/referenceLibrary';
import { isAbortError } from '../../utils/workspaceState';
import { UsdmProtocolDiffView, UsdmProtocolView } from './UsdmProtocolView';

export function ReferenceReaderView() {
  const { state, viewReference } = useApp();
  const activeProjectId = state.currentProjectId;

  const scopedReferences = useMemo(
    () =>
      activeProjectId
        ? state.references.filter((r) => r.project_id === activeProjectId)
        : [],
    [activeProjectId, state.references]
  );

  const effectiveReferenceId = useMemo(() => {
    if (
      state.selectedReferenceId &&
      scopedReferences.some((r) => r.id === state.selectedReferenceId)
    ) {
      return state.selectedReferenceId;
    }
    return scopedReferences.length > 0 ? scopedReferences[0].id : null;
  }, [scopedReferences, state.selectedReferenceId]);

  const activeProjectIdRef = useRef<string | null>(activeProjectId);
  const selectedReferenceIdRef = useRef<string | null>(effectiveReferenceId);
  activeProjectIdRef.current = activeProjectId;
  selectedReferenceIdRef.current = effectiveReferenceId;

  const docGuardRef = useRef(new ReferenceRequestGuard());
  const usdmGuardRef = useRef(new ReferenceRequestGuard());
  const searchGuardRef = useRef(new ReferenceSearchGuard());
  const compareGuardRef = useRef(new ReferenceCompareGuard());
  const sectionContainerRef = useRef<HTMLDivElement | null>(null);

  const [loadingSlot, setLoadingSlot] = useState<ActiveReferenceRequestSlot | null>(null);
  const [detail, setDetail] = useState<ReferenceDocumentDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [usdmLoadingSlot, setUsdmLoadingSlot] = useState<ActiveReferenceRequestSlot | null>(null);
  const [usdmStructure, setUsdmStructure] = useState<UsdmProtocolStructureResponse | null>(null);
  const [usdmLoadError, setUsdmLoadError] = useState<string | null>(null);
  const [usdmReaderTab, setUsdmReaderTab] = useState<'structured' | 'clauses'>('structured');

  const [activeSectionId, setActiveSectionId] = useState<string | null>(null);
  const [highlightedQuery, setHighlightedQuery] = useState<string>('');
  const [searchInput, setSearchInput] = useState<string>('');
  const [searchAllProjectRefs, setSearchAllProjectRefs] = useState<boolean>(false);
  const [searchingSlot, setSearchingSlot] = useState<ActiveReferenceSearchSlot | null>(null);
  const [searchResponse, setSearchResponse] = useState<ReferenceSearchResponse | null>(null);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const pendingJumpSectionIdRef = useRef<string | null>(null);
  const pendingClausesTabRefIdRef = useRef<string | null>(null);
  const didCrossDocJumpRef = useRef<boolean>(false);
  const lastUsdmDocKeyRef = useRef<string | null>(null);
  const [compareMode, setCompareMode] = useState(false);
  const [baselineSelection, setBaselineSelection] = useState<string | null>(null);
  const [targetSelection, setTargetSelection] = useState<string | null>(null);
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [chapterQuery, setChapterQuery] = useState('');
  const [compareLoadingSlot, setCompareLoadingSlot] = useState<ActiveReferenceCompareSlot | null>(null);
  const [compareDocs, setCompareDocs] = useState<{ baseline: ReferenceDocumentDetail; target: ReferenceDocumentDetail } | null>(null);
  const [usdmCompareDiff, setUsdmCompareDiff] = useState<UsdmProtocolDiffResponse | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const baselineId = scopedReferences.some((refDoc) => refDoc.id === baselineSelection)
    ? baselineSelection : scopedReferences[0]?.id ?? null;
  const targetId = scopedReferences.some((refDoc) => refDoc.id === targetSelection)
    ? targetSelection : scopedReferences[1]?.id ?? scopedReferences[0]?.id ?? null;
  const compareContextRef = useRef({ projectId: activeProjectId, baselineId, targetId, compareMode });
  compareContextRef.current = { projectId: activeProjectId, baselineId, targetId, compareMode };

  const selectedReferenceSummary = useMemo(
    () => scopedReferences.find((r) => r.id === effectiveReferenceId) ?? null,
    [scopedReferences, effectiveReferenceId]
  );
  const isSelectedUsdmJson =
    selectedReferenceSummary?.file_type === 'json' || detail?.file_type === 'json';

  useEffect(() => {
    const guard = compareGuardRef.current;
    if (!compareMode || !activeProjectId || !baselineId || !targetId || baselineId === targetId) {
      guard.abort();
      setCompareLoadingSlot(null);
      setCompareDocs(null);
      setUsdmCompareDiff(null);
      setCompareError(null);
      return;
    }
    const baselineSummary = scopedReferences.find((refDoc) => refDoc.id === baselineId);
    const targetSummary = scopedReferences.find((refDoc) => refDoc.id === targetId);
    const bothUsdmJson =
      baselineSummary?.file_type === 'json' && targetSummary?.file_type === 'json';

    if (
      !bothUsdmJson &&
      (!baselineSummary?.has_text_layer ||
        !targetSummary?.has_text_layer ||
        baselineSummary.parse_status !== 'parsed' ||
        targetSummary.parse_status !== 'parsed')
    ) {
      guard.abort();
      setCompareLoadingSlot(null);
      setCompareDocs(null);
      setUsdmCompareDiff(null);
      setCompareError('该资料无可用文本层，不支持正文条款对照');
      return;
    }

    const request = guard.begin(activeProjectId, baselineId, targetId);
    setCompareLoadingSlot(request.slot);
    setCompareDocs(null);
    setUsdmCompareDiff(null);
    setCompareError(null);
    void (async () => {
      try {
        if (bothUsdmJson) {
          const diffPayload = await api.diffReferenceUsdm(
            activeProjectId,
            baselineId,
            targetId,
            request.signal
          );
          const current = compareContextRef.current;
          if (!request.isCurrent(current.projectId, current.baselineId, current.targetId, current.compareMode)) return;
          if (
            diffPayload.project_id !== activeProjectId ||
            diffPayload.base_reference_id !== baselineId ||
            diffPayload.target_reference_id !== targetId
          ) {
            throw new Error('USDM diff response did not match the selected project and documents.');
          }
          setUsdmCompareDiff(diffPayload);
        } else {
          const [baseline, target] = await Promise.all([
            api.getReference(baselineId, activeProjectId, request.signal),
            api.getReference(targetId, activeProjectId, request.signal),
          ]);
          const current = compareContextRef.current;
          if (!request.isCurrent(current.projectId, current.baselineId, current.targetId, current.compareMode)) return;
          if (baseline.project_id !== activeProjectId || target.project_id !== activeProjectId ||
              baseline.id !== baselineId || target.id !== targetId) {
            throw new Error('Reference response did not match the selected project and documents.');
          }
          compareReferenceDocuments(baseline, target);
          setCompareDocs({ baseline, target });
        }
      } catch (err) {
        const current = compareContextRef.current;
        if (!request.isCurrent(current.projectId, current.baselineId, current.targetId, current.compareMode) || isAbortError(err)) return;
        setCompareError(err instanceof Error ? err.message : 'Failed to compare references');
      } finally {
        setCompareLoadingSlot((prev) => request.settle(prev));
      }
    })();
    return () => guard.abort();
  }, [compareMode, activeProjectId, baselineId, targetId, scopedReferences]);

  const comparison = useMemo(() => {
    if (!compareDocs || !compareMode || compareDocs.baseline.project_id !== activeProjectId ||
        compareDocs.baseline.id !== baselineId || compareDocs.target.id !== targetId) return null;
    return compareReferenceDocuments(compareDocs.baseline, compareDocs.target);
  }, [compareDocs, compareMode, activeProjectId, baselineId, targetId]);

  const visibleClauses = useMemo(() => comparison?.clauses.filter((clause) =>
    (!onlyChanged || clause.status !== 'same') &&
    clause.title.toLocaleLowerCase().includes(chapterQuery.trim().toLocaleLowerCase())
  ) ?? [], [comparison, onlyChanged, chapterQuery]);

  const openComparisonSection = useCallback((referenceId: string, sectionId: string) => {
    compareGuardRef.current.abort();
    pendingJumpSectionIdRef.current = sectionId;
    pendingClausesTabRefIdRef.current = referenceId;
    didCrossDocJumpRef.current = true;
    setUsdmReaderTab('clauses');
    setCompareMode(false);
    viewReference(referenceId);
  }, [viewReference]);

  // Synchronize selectedReferenceId if user entered tab without explicit selection
  useEffect(() => {
    if (effectiveReferenceId && state.selectedReferenceId !== effectiveReferenceId) {
      viewReference(effectiveReferenceId);
    }
  }, [effectiveReferenceId, state.selectedReferenceId, viewReference]);

  // Load full `ReferenceDocumentDetail` (metadata + TOC + sections) under `(projectId, referenceId, ticket)` race guard
  useEffect(() => {
    const docGuard = docGuardRef.current;
    const searchGuard = searchGuardRef.current;

    if (compareMode || !activeProjectId || !effectiveReferenceId) {
      docGuard.abort();
      searchGuard.abort();
      setLoadingSlot(null);
      setDetail(null);
      setLoadError(null);
      setSearchResponse(null);
      setSearchError(null);
      setSearchingSlot(null);
      return;
    }

    const req = docGuard.begin(activeProjectId, effectiveReferenceId);
    setLoadingSlot(req.slot);
    setLoadError(null);
    setDetail((prev) =>
      prev && prev.id === effectiveReferenceId && prev.project_id === activeProjectId
        ? prev
        : null
    );
    setSearchResponse(null);
    setSearchError(null);

    void (async () => {
      try {
        const fetched = await api.getReference(
          effectiveReferenceId,
          activeProjectId,
          req.signal
        );
        if (
          !req.isCurrent(
            activeProjectIdRef.current,
            selectedReferenceIdRef.current
          )
        ) {
          return;
        }
        setDetail(fetched);
        const pendingJump = pendingJumpSectionIdRef.current;
        if (pendingJump && fetched.sections.some((s) => s.id === pendingJump)) {
          pendingJumpSectionIdRef.current = null;
          setActiveSectionId(pendingJump);
        } else {
          setActiveSectionId(fetched.toc[0]?.section_id ?? fetched.sections[0]?.id ?? null);
        }
      } catch (err) {
        if (
          !req.isCurrent(
            activeProjectIdRef.current,
            selectedReferenceIdRef.current
          ) ||
          isAbortError(err)
        ) {
          return;
        }
        setDetail(null);
        setLoadError(err instanceof Error ? err.message : 'Failed to load reference document');
      } finally {
        setLoadingSlot((prev) => req.settle(prev));
      }
    })();

    return () => {
      docGuard.abort();
      searchGuard.abort();
    };
  }, [activeProjectId, effectiveReferenceId, compareMode]);

  // Load structured CDISC USDM v4.0 protocol view whenever a `.json` reference is active
  useEffect(() => {
    const usdmGuard = usdmGuardRef.current;
    if (
      compareMode ||
      !activeProjectId ||
      !effectiveReferenceId ||
      selectedReferenceSummary?.file_type !== 'json'
    ) {
      usdmGuard.abort();
      lastUsdmDocKeyRef.current = null;
      setUsdmLoadingSlot(null);
      setUsdmStructure(null);
      setUsdmLoadError(null);
      return;
    }

    const docKey = `${activeProjectId}:${effectiveReferenceId}`;
    if (lastUsdmDocKeyRef.current !== docKey) {
      lastUsdmDocKeyRef.current = docKey;
      if (pendingClausesTabRefIdRef.current === effectiveReferenceId) {
        pendingClausesTabRefIdRef.current = null;
        setUsdmReaderTab('clauses');
      } else {
        pendingClausesTabRefIdRef.current = null;
        setUsdmReaderTab('structured');
      }
    }
    const req = usdmGuard.begin(activeProjectId, effectiveReferenceId);
    setUsdmLoadingSlot(req.slot);
    setUsdmLoadError(null);
    setUsdmStructure((prev) =>
      prev && prev.reference_id === effectiveReferenceId && prev.project_id === activeProjectId
        ? prev
        : null
    );

    void (async () => {
      try {
        const fetched = await api.getReferenceUsdm(
          effectiveReferenceId,
          activeProjectId,
          req.signal
        );
        if (!req.isCurrent(activeProjectIdRef.current, selectedReferenceIdRef.current)) {
          return;
        }
        if (
          fetched.project_id !== activeProjectId ||
          fetched.reference_id !== effectiveReferenceId
        ) {
          throw new Error('USDM response did not match the active project and reference.');
        }
        setUsdmStructure(fetched);
      } catch (err) {
        if (
          !req.isCurrent(activeProjectIdRef.current, selectedReferenceIdRef.current) ||
          isAbortError(err)
        ) {
          return;
        }
        setUsdmStructure(null);
        setUsdmLoadError(err instanceof Error ? err.message : 'Failed to parse USDM v4.0 structure');
      } finally {
        setUsdmLoadingSlot((prev) => req.settle(prev));
      }
    })();

    return () => usdmGuard.abort();
  }, [activeProjectId, effectiveReferenceId, compareMode, selectedReferenceSummary?.file_type]);

  const scrollToSection = useCallback((sectionId: string, highlightTerms?: string) => {
    setActiveSectionId(sectionId);
    if (highlightTerms !== undefined) {
      setHighlightedQuery(highlightTerms);
    }
    const targetId = buildSectionDomId(sectionId);
    if (typeof document !== 'undefined') {
      const el = document.getElementById(targetId);
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }
  }, []);

  // Scroll after a cross-reference BM25 hit (or structured->clauses jump) renders the target clause DOM
  useEffect(() => {
    if (!detail || !activeSectionId || !didCrossDocJumpRef.current) return;
    if (detail.id !== effectiveReferenceId) return;
    if (isSelectedUsdmJson && usdmReaderTab !== 'clauses') return;
    const targetId = buildSectionDomId(activeSectionId);
    if (typeof document !== 'undefined') {
      const el = document.getElementById(targetId);
      if (el && typeof el.scrollIntoView === 'function') {
        didCrossDocJumpRef.current = false;
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }
  }, [activeSectionId, detail, effectiveReferenceId, isSelectedUsdmJson, usdmReaderTab]);

  const executeClauseSearch = useCallback(
    async (rawQuery?: string) => {
      const q = (rawQuery ?? searchInput).trim();
      if (!activeProjectId || !effectiveReferenceId) return;
      if (!q) {
        searchGuardRef.current.abort();
        setSearchingSlot(null);
        setSearchResponse(null);
        setSearchError(null);
        setHighlightedQuery('');
        return;
      }

      const targetRefId = searchAllProjectRefs ? null : effectiveReferenceId;
      const req = searchGuardRef.current.begin(activeProjectId, effectiveReferenceId, q);
      setSearchingSlot(req.slot);
      setSearchError(null);

      try {
        const res = await api.searchReferences(
          {
            projectId: activeProjectId,
            query: q,
            referenceId: targetRefId,
            topK: 5,
            maxTotalChars: 4000,
          },
          req.signal
        );
        if (
          !req.isCurrent(
            activeProjectIdRef.current,
            selectedReferenceIdRef.current
          )
        ) {
          return;
        }
        setSearchResponse(res);
        setHighlightedQuery(q);
      } catch (err) {
        if (
          !req.isCurrent(
            activeProjectIdRef.current,
            selectedReferenceIdRef.current
          ) ||
          isAbortError(err)
        ) {
          return;
        }
        setSearchError(err instanceof Error ? err.message : 'BM25 clause search failed');
      } finally {
        setSearchingSlot((prev) => req.settle(prev));
      }
    },
    [activeProjectId, effectiveReferenceId, searchAllProjectRefs, searchInput]
  );

  const handleJumpToSearchHit = useCallback(
    (hit: ReferenceSearchHit) => {
      const q = searchResponse?.query || searchInput;
      if (hit.reference_id !== effectiveReferenceId) {
        pendingJumpSectionIdRef.current = hit.section_id;
        pendingClausesTabRefIdRef.current = hit.reference_id;
        didCrossDocJumpRef.current = true;
        setUsdmReaderTab('clauses');
        setHighlightedQuery(q);
        viewReference(hit.reference_id);
        return;
      }
      pendingClausesTabRefIdRef.current = null;
      if (isSelectedUsdmJson && usdmReaderTab !== 'clauses') {
        didCrossDocJumpRef.current = true;
        setUsdmReaderTab('clauses');
        setActiveSectionId(hit.section_id);
        setHighlightedQuery(q);
        return;
      }
      scrollToSection(hit.section_id, q);
    },
    [
      effectiveReferenceId,
      isSelectedUsdmJson,
      scrollToSection,
      searchInput,
      searchResponse?.query,
      usdmReaderTab,
      viewReference,
    ]
  );

  const handleCopyText = useCallback(async (key: string, text: string) => {
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      }
      setCopiedKey(key);
      setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev));
      }, 1600);
    } catch {
      // Ignore clipboard permission errors in restricted contexts
    }
  }, []);

  if (!activeProjectId || scopedReferences.length === 0) {
    return (
      <div
        data-testid="reference-reader-empty"
        className="flex-1 bg-surface flex items-center justify-center p-6"
      >
        <div className="text-center max-w-md animate-fade-in">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-orange-500/10 flex items-center justify-center">
            <BookMarked size={30} className="text-orange-600" strokeWidth={1.5} />
          </div>
          <h3 className="font-display font-semibold text-lg text-foreground mb-2">
            Protocol & SAP Reference Reader
          </h3>
          <p className="text-sm text-muted">
            Upload a clinical Protocol or Statistical Analysis Plan (<code>.md</code>,{' '}
            <code>.txt</code>, text-layer <code>.pdf</code>, <code>.docx</code>, or CDISC USDM v4.0{' '}
            <code>.json</code>) under <code>references/</code> in the left sidebar to browse
            chapters or structured study design views, run pure local Okapi BM25 clause search, and
            cite <code>@references/...</code> in chat.
          </p>
        </div>
      </div>
    );
  }

  const isLoading =
    loadingSlot !== null &&
    loadingSlot.projectId === activeProjectId &&
    loadingSlot.referenceId === effectiveReferenceId;

  const isSearching =
    searchingSlot !== null &&
    searchingSlot.projectId === activeProjectId &&
    searchingSlot.referenceId === effectiveReferenceId;

  const isUsdmLoading =
    usdmLoadingSlot !== null &&
    usdmLoadingSlot.projectId === activeProjectId &&
    usdmLoadingSlot.referenceId === effectiveReferenceId;

  const activeUsdmDiff =
    usdmCompareDiff &&
    compareMode &&
    usdmCompareDiff.project_id === activeProjectId &&
    usdmCompareDiff.base_reference_id === baselineId &&
    usdmCompareDiff.target_reference_id === targetId
      ? usdmCompareDiff
      : null;

  return (
    <div
      data-testid="reference-reader-view"
      className="flex-1 bg-background flex flex-col min-h-0 overflow-hidden"
    >
      {/* Top document metadata & Pure Local BM25 clause search bar */}
      <div className="border-b border-border bg-surface/60 px-4 py-3 space-y-2.5">
        {compareMode && <h2 className="text-sm font-semibold text-foreground">Protocol & SAP revision comparison</h2>}
        <div className={`${compareMode ? 'hidden' : 'flex'} flex-wrap items-center justify-between gap-2`}>
          <div className="flex items-center gap-2 min-w-0">
            <BookOpen size={18} className="text-orange-600 shrink-0" />
            {scopedReferences.length > 1 ? (
              <select
                aria-label="Select reference document"
                data-testid="reference-doc-selector"
                value={effectiveReferenceId ?? ''}
                onChange={(e) => viewReference(e.target.value)}
                className="text-sm font-semibold bg-background border border-border rounded-md px-2.5 py-1 text-foreground max-w-[300px] truncate"
              >
                {scopedReferences.map((refDoc) => (
                  <option key={refDoc.id} value={refDoc.id}>
                    {refDoc.filename} ({formatReferenceFormatBadge(refDoc.file_type)})
                  </option>
                ))}
              </select>
            ) : (
              <h2 className="text-sm font-semibold text-foreground truncate">
                {detail?.filename ?? scopedReferences[0]?.filename}
              </h2>
            )}

            {detail && (
              <>
                <span className="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-orange-500/15 text-orange-800 border border-orange-300/60">
                  {formatReferenceFormatBadge(detail.file_type)}
                </span>
                {detail.page_count != null && (
                  <span className="text-xs text-muted">
                    {detail.page_count} {detail.page_count === 1 ? 'page' : 'pages'}
                  </span>
                )}
                <span className="text-xs text-muted">
                  {detail.section_count} {detail.section_count === 1 ? 'section' : 'sections'}
                </span>
                <span className="text-xs text-muted">
                  {formatReferenceFileSize(detail.file_size)}
                </span>
                <span
                  className="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-200"
                  title="Immutable 0o444 disk lock · Pure local Okapi BM25 (zero external Embedding/OCR)"
                >
                  <ShieldCheck size={11} />
                  0o444 · Local BM25
                </span>
              </>
            )}
          </div>

          {detail && (
            <button
              type="button"
              data-testid="copy-reference-mention-btn"
              onClick={() =>
                void handleCopyText(
                  'doc-mention',
                  buildReferenceMentionPath(detail.filename)
                )
              }
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-mono bg-background border border-border text-foreground hover:bg-surface transition-colors"
              title="Copy @references/ mention tag for AI Chat"
            >
              {copiedKey === 'doc-mention' ? (
                <>
                  <Check size={12} className="text-emerald-600" />
                  <span>Copied!</span>
                </>
              ) : (
                <>
                  <Copy size={12} className="text-muted" />
                  <span>{buildReferenceMentionPath(detail.filename)}</span>
                </>
              )}
            </button>
          )}
        </div>

        <div className="flex items-center gap-2" aria-label="Reference reader mode">
          <button type="button" data-testid="reference-read-mode" aria-pressed={!compareMode}
            onClick={() => { compareGuardRef.current.abort(); setCompareMode(false); }}
            className={`px-3 py-1.5 rounded-md text-xs border ${!compareMode ? 'bg-primary text-white border-primary' : 'bg-background border-border text-foreground'}`}>
            Read document
          </button>
          <button type="button" data-testid="reference-compare-mode" aria-pressed={compareMode}
            onClick={() => setCompareMode(true)}
            className={`px-3 py-1.5 rounded-md text-xs border ${compareMode ? 'bg-primary text-white border-primary' : 'bg-background border-border text-foreground'}`}>
            Compare two revisions
          </button>
          {!compareMode && isSelectedUsdmJson && (
            <div className="ml-auto flex items-center gap-1" aria-label="USDM reader layout">
              <button
                type="button"
                data-testid="usdm-view-structured-btn"
                aria-pressed={usdmReaderTab === 'structured'}
                onClick={() => setUsdmReaderTab('structured')}
                className={`px-2.5 py-1 rounded-md text-xs border ${
                  usdmReaderTab === 'structured'
                    ? 'bg-indigo-600 text-white border-indigo-600'
                    : 'bg-background border-border text-foreground'
                }`}
              >
                USDM Structure
              </button>
              <button
                type="button"
                data-testid="usdm-view-clauses-btn"
                aria-pressed={usdmReaderTab === 'clauses'}
                onClick={() => setUsdmReaderTab('clauses')}
                className={`px-2.5 py-1 rounded-md text-xs border ${
                  usdmReaderTab === 'clauses'
                    ? 'bg-indigo-600 text-white border-indigo-600'
                    : 'bg-background border-border text-foreground'
                }`}
              >
                Clauses & TOC
              </button>
            </div>
          )}
        </div>

        {/* Inline BM25 Clause Search Form */}
        {!compareMode && <>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void executeClauseSearch();
          }}
          className="flex flex-wrap items-center gap-2"
        >
          <div className="relative flex-1 min-w-[220px]">
            <Search
              size={14}
              className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none"
            />
            <input
              type="text"
              data-testid="reference-bm25-search-input"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search clauses... (e.g. Exclusion Criteria, 全分析集 FAS, Primary Endpoint)"
              className="w-full pl-8 pr-8 py-1.5 text-xs rounded-md bg-background border border-border text-foreground placeholder:text-muted focus:outline-none focus:border-primary"
            />
            {searchInput && (
              <button
                type="button"
                aria-label="Clear clause search"
                onClick={() => {
                  setSearchInput('');
                  void executeClauseSearch('');
                }}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
              >
                <X size={13} />
              </button>
            )}
          </div>

          {scopedReferences.length > 1 && (
            <label className="inline-flex items-center gap-1.5 text-xs text-muted cursor-pointer select-none">
              <input
                type="checkbox"
                checked={searchAllProjectRefs}
                onChange={(e) => setSearchAllProjectRefs(e.target.checked)}
                className="rounded border-border"
              />
              <span>All project references</span>
            </label>
          )}

          <button
            type="submit"
            data-testid="reference-bm25-search-btn"
            disabled={isSearching || !searchInput.trim()}
            className="px-3 py-1.5 rounded-md text-xs font-medium bg-primary text-white hover:bg-primary-hover disabled:opacity-50 transition-colors inline-flex items-center gap-1.5"
          >
            {isSearching ? <Loader2 size={13} className="animate-spin" /> : <Search size={13} />}
            <span>BM25 Search</span>
          </button>
        </form>

        {/* Inline BM25 Ranked Clause Hits Panel */}
        {searchError && (
          <div
            role="alert"
            className="p-2.5 rounded-md bg-red-50 border border-red-200 text-red-700 text-xs flex items-center gap-2"
          >
            <AlertTriangle size={14} className="shrink-0" />
            <span>{searchError}</span>
          </div>
        )}

        {searchResponse && (
          <div
            data-testid="reference-bm25-results"
            className="rounded-lg border border-border bg-background p-2.5 space-y-2 max-h-[210px] overflow-y-auto"
          >
            <div className="flex items-center justify-between text-[11px] text-muted">
              <span>
                Okapi BM25 Hits for <strong className="text-foreground">"{searchResponse.query}"</strong>:{' '}
                {searchResponse.hit_count} {searchResponse.hit_count === 1 ? 'clause' : 'clauses'}{' '}
                ({searchResponse.total_chars_returned} / {searchResponse.max_total_chars} chars budget)
              </span>
              <button
                type="button"
                onClick={() => {
                  setSearchResponse(null);
                  setHighlightedQuery('');
                }}
                className="text-muted hover:text-foreground inline-flex items-center gap-0.5"
              >
                <X size={12} />
                <span>Close</span>
              </button>
            </div>

            {searchResponse.warning && (
              <div className="px-2.5 py-1.5 rounded bg-amber-50 border border-amber-200 text-amber-900 text-xs flex items-start gap-1.5">
                <AlertTriangle size={13} className="shrink-0 mt-0.5 text-amber-700" />
                <span>{searchResponse.warning}</span>
              </div>
            )}

            {searchResponse.hits.length === 0 ? (
              <div className="text-xs text-muted py-1">
                No matching clinical clauses found in the selected scope.
              </div>
            ) : (
              <div className="space-y-1.5">
                {searchResponse.hits.map((hit, idx) => {
                  const pageBadge = formatReferencePageBadge(hit.page_start, hit.page_end);
                  return (
                    <button
                      key={`${hit.section_id}-${idx}`}
                      type="button"
                      data-testid={`bm25-hit-${hit.section_id}`}
                      onClick={() => handleJumpToSearchHit(hit)}
                      className="w-full text-left p-2 rounded-md border border-border/80 hover:border-primary/60 hover:bg-primary/5 transition-colors space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-semibold text-foreground truncate">
                          #{idx + 1} · {hit.section_path}
                        </span>
                        <div className="flex items-center gap-1.5 shrink-0">
                          {searchAllProjectRefs && (
                            <span className="px-1.5 py-0.5 rounded bg-surface text-[10px] font-mono text-muted">
                              {hit.filename}
                            </span>
                          )}
                          {pageBadge && (
                            <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-800 border border-blue-200 text-[10px] font-mono">
                              {pageBadge}
                            </span>
                          )}
                          <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-800 text-[10px] font-mono">
                            BM25 {hit.score.toFixed(2)}
                          </span>
                        </div>
                      </div>
                      <p className="text-xs text-muted line-clamp-2 leading-relaxed">
                        {splitTextWithQueryHighlights(hit.excerpt, searchResponse.query).map(
                          (seg, sIdx) =>
                            seg.highlighted ? (
                              <mark
                                key={sIdx}
                                className="bg-amber-200/80 text-foreground px-0.5 rounded"
                              >
                                {seg.text}
                              </mark>
                            ) : (
                              <span key={sIdx}>{seg.text}</span>
                            )
                        )}
                      </p>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}
        </>}
      </div>

      {/* Main Split Reader: Left Chapter/Page TOC + Right Formatted Clause Reader */}
      {compareMode ? (
        <div data-testid="reference-comparison" className="flex-1 min-h-0 overflow-y-auto p-4 space-y-4">
          <div className="rounded-lg border border-border bg-surface p-3 space-y-3">
            <div className="flex flex-wrap items-end gap-2">
              <label className="text-xs text-muted flex flex-col gap-1 flex-1 min-w-[180px]">
                Baseline reference
                <select data-testid="compare-baseline-selector" value={baselineId ?? ''}
                  onChange={(event) => { compareGuardRef.current.abort(); setBaselineSelection(event.target.value); }}
                  className="rounded-md border border-border bg-background px-2 py-1.5 text-foreground">
                  {scopedReferences.map((refDoc) => <option key={refDoc.id} value={refDoc.id}>{refDoc.filename}</option>)}
                </select>
              </label>
              <button type="button" data-testid="compare-swap" disabled={scopedReferences.length < 2}
                onClick={() => { compareGuardRef.current.abort(); setBaselineSelection(targetId); setTargetSelection(baselineId); }}
                className="px-3 py-1.5 rounded-md border border-border bg-background text-xs text-foreground disabled:opacity-50">
                Swap direction
              </button>
              <label className="text-xs text-muted flex flex-col gap-1 flex-1 min-w-[180px]">
                Target reference
                <select data-testid="compare-target-selector" value={targetId ?? ''}
                  onChange={(event) => { compareGuardRef.current.abort(); setTargetSelection(event.target.value); }}
                  className="rounded-md border border-border bg-background px-2 py-1.5 text-foreground">
                  {scopedReferences.map((refDoc) => <option key={refDoc.id} value={refDoc.id}>{refDoc.filename}</option>)}
                </select>
              </label>
            </div>
            <div className="flex flex-wrap gap-3 items-center">
              <label className="text-xs text-foreground flex items-center gap-1.5">
                <input type="checkbox" data-testid="compare-only-changed" checked={onlyChanged}
                  onChange={(event) => setOnlyChanged(event.target.checked)} />Only changed chapters
              </label>
              <input type="search" aria-label="Filter comparison chapters" data-testid="compare-chapter-filter"
                value={chapterQuery} onChange={(event) => setChapterQuery(event.target.value)}
                placeholder="Filter chapter titles" className="rounded-md border border-border bg-background px-2 py-1.5 text-xs flex-1 min-w-[180px]" />
            </div>
          </div>
          {baselineId === targetId ? (
            <div role="alert" data-testid="compare-same-document" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
              Choose two different references to compare.
            </div>
          ) : compareError ? (
            <div role="alert" data-testid="compare-error" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">{compareError}</div>
          ) : compareLoadingSlot?.projectId === activeProjectId && compareLoadingSlot.baselineId === baselineId && compareLoadingSlot.targetId === targetId ? (
            <div data-testid="compare-loading" className="flex items-center gap-2 text-sm text-muted"><Loader2 size={16} className="animate-spin" />Loading both references...</div>
          ) : activeUsdmDiff ? (
            <UsdmProtocolDiffView
              diff={activeUsdmDiff}
              onlyChanged={onlyChanged}
              filterQuery={chapterQuery}
            />
          ) : comparison && compareDocs ? (
            <>
              <div data-testid="compare-counts" className="flex flex-wrap gap-2 text-xs">
                <span className="rounded bg-emerald-50 px-2 py-1 text-emerald-800">Added {comparison.counts.added}</span>
                <span className="rounded bg-red-50 px-2 py-1 text-red-800">Removed {comparison.counts.removed}</span>
                <span className="rounded bg-amber-50 px-2 py-1 text-amber-800">Modified {comparison.counts.modified}</span>
                <span className="rounded bg-surface px-2 py-1 text-muted">Same {comparison.counts.same}</span>
              </div>
              {visibleClauses.length === 0 && <p data-testid="compare-no-matches" className="text-sm text-muted">No chapters match this filter.</p>}
              {visibleClauses.map((clause) => (
                <article key={clause.key} data-testid={`compare-clause-${clause.status}`} className="rounded-xl border border-border bg-surface/40 overflow-hidden">
                  <header className="p-3 border-b border-border flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-foreground">{clause.title}</h3>
                    <span className="text-xs font-medium uppercase text-muted">{clause.status}</span>
                  </header>
                  <div className="grid md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-border">
                    {([['baseline', compareDocs.baseline, clause.baselineSectionId], ['target', compareDocs.target, clause.targetSectionId]] as const).map(([side, doc, sectionId]) => (
                      <div key={side} className="p-3 min-w-0 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                          <span className="font-mono text-muted break-all">{doc.filename}</span>
                          <div className="flex gap-1">
                            <button type="button" data-testid={`compare-copy-${side}`} onClick={() => void handleCopyText(`${clause.key}-${side}`, buildReferenceMentionPath(doc.filename))}
                              className="rounded border border-border px-2 py-1 text-foreground">{copiedKey === `${clause.key}-${side}` ? 'Copied' : 'Copy @reference'}</button>
                            {sectionId && <button type="button" data-testid={`compare-read-${side}`} onClick={() => openComparisonSection(doc.id, sectionId)}
                              className="rounded border border-border px-2 py-1 text-foreground">Read section</button>}
                          </div>
                        </div>
                        {clause.paragraphs.filter((part) => part.kind === 'same' || part.kind === (side === 'baseline' ? 'removed' : 'added')).map((part, index) => (
                          <p key={index} data-testid={`compare-paragraph-${part.kind}`} className={`whitespace-pre-wrap break-words text-sm leading-relaxed p-2 rounded ${part.kind === 'added' ? 'bg-emerald-100 text-emerald-950' : part.kind === 'removed' ? 'bg-red-100 text-red-950' : 'text-foreground'}`}>
                            {part.kind === 'added' ? <ins>{part.text}</ins> : part.kind === 'removed' ? <del>{part.text}</del> : part.text}
                          </p>
                        ))}
                        {!sectionId && <p className="text-xs italic text-muted">No matching chapter in this revision.</p>}
                      </div>
                    ))}
                  </div>
                </article>
              ))}
            </>
          ) : null}
        </div>
      ) : isSelectedUsdmJson && usdmReaderTab === 'structured' ? (
        isUsdmLoading && !usdmStructure ? (
          <div
            data-testid="usdm-reader-loading"
            className="flex-1 flex items-center justify-center gap-2 text-sm text-muted"
          >
            <Loader2 size={18} className="animate-spin text-indigo-600" />
            <span>Loading CDISC USDM v4.0 protocol structure...</span>
          </div>
        ) : usdmLoadError ? (
          <div
            role="alert"
            data-testid="usdm-reader-error"
            className="m-6 p-4 rounded-lg bg-red-50 border border-red-200 text-red-800 text-sm flex items-start gap-2.5"
          >
            <AlertTriangle size={18} className="shrink-0 mt-0.5 text-red-600" />
            <div>
              <div className="font-semibold">Unable to load CDISC USDM v4.0 structure</div>
              <div className="text-xs mt-1">{usdmLoadError}</div>
            </div>
          </div>
        ) : usdmStructure ? (
          <UsdmProtocolView structure={usdmStructure} />
        ) : null
      ) : isLoading && !detail ? (
        <div
          data-testid="reference-reader-loading"
          className="flex-1 flex items-center justify-center gap-2 text-sm text-muted"
        >
          <Loader2 size={18} className="animate-spin text-primary" />
          <span>Loading structured Protocol / SAP chapters...</span>
        </div>
      ) : loadError ? (
        <div
          role="alert"
          data-testid="reference-reader-error"
          className="m-6 p-4 rounded-lg bg-red-50 border border-red-200 text-red-800 text-sm flex items-start gap-2.5"
        >
          <AlertTriangle size={18} className="shrink-0 mt-0.5 text-red-600" />
          <div>
            <div className="font-semibold">Unable to load reference document</div>
            <div className="text-xs mt-1">{loadError}</div>
          </div>
        </div>
      ) : detail ? (
        <div className="flex-1 flex min-h-0 overflow-hidden">
          {/* Left TOC Chapter / Page Outline */}
          <aside
            aria-label="Reference Table of Contents"
            data-testid="reference-toc-outline"
            className="w-[260px] shrink-0 border-r border-border bg-surface/40 flex flex-col min-h-0"
          >
            <div className="px-3 py-2 border-b border-border flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-muted">
                Chapters & Clauses ({detail.toc.length})
              </span>
            </div>
            <div className="flex-1 overflow-y-auto p-2 space-y-0.5">
              {detail.toc.length === 0 ? (
                <div className="px-2 py-4 text-xs text-muted italic text-center">
                  No extractable chapter outline
                </div>
              ) : (
                detail.toc.map((tocItem) => {
                  const isCurrent = activeSectionId === tocItem.section_id;
                  const pageBadge = formatReferencePageBadge(
                    tocItem.page_start,
                    tocItem.page_end
                  );
                  const indentPx = Math.max(0, (tocItem.heading_level - 1) * 12);

                  return (
                    <button
                      key={tocItem.section_id}
                      type="button"
                      data-testid={`toc-item-${tocItem.section_id}`}
                      onClick={() => scrollToSection(tocItem.section_id)}
                      style={{ paddingLeft: `${8 + indentPx}px` }}
                      className={`w-full flex items-center justify-between gap-1.5 pr-2 py-1.5 rounded-md text-left text-xs transition-colors ${
                        isCurrent
                          ? 'bg-primary/12 text-primary font-semibold'
                          : 'text-foreground hover:bg-surface'
                      }`}
                      title={tocItem.section_path}
                    >
                      <span className="truncate flex-1">
                        {formatTocOutlineLabel(tocItem)}
                      </span>
                      {pageBadge && (
                        <span className="shrink-0 text-[10px] font-mono text-muted px-1 py-0.5 rounded bg-background border border-border/70">
                          {pageBadge}
                        </span>
                      )}
                    </button>
                  );
                })
              )}
            </div>
          </aside>

          {/* Right Section Content Stream */}
          <div
            ref={sectionContainerRef}
            data-testid="reference-sections-pane"
            className="flex-1 overflow-y-auto p-6 space-y-5"
          >
            {/* Prominent non-crashing degradation banner for scanned / image-only PDF (`has_text_layer === false`) */}
            {!detail.has_text_layer && (
              <div
                role="alert"
                data-testid="reference-no-text-layer-banner"
                className="p-4 rounded-xl bg-amber-50 border border-amber-300 text-amber-950 flex items-start gap-3 shadow-sm"
              >
                <AlertTriangle size={20} className="text-amber-700 shrink-0 mt-0.5" />
                <div className="space-y-1">
                  <h3 className="text-sm font-semibold">
                    No Embedded Text Layer Detected (Scanned / Image-Only Document)
                  </h3>
                  <p className="text-xs text-amber-900 leading-relaxed">
                    {detail.parse_warning ||
                      'This PDF contains zero extractable text streams. External/cloud OCR and vision APIs are disabled by ICDE data governance. Please upload a text-layer PDF, DOCX, or Markdown version to enable chapter TOC navigation and pure local BM25 @references clause citation.'}
                  </p>
                </div>
              </div>
            )}

            {detail.sections.map((section) => {
              const isFocused = activeSectionId === section.id;
              const pageBadge = formatReferencePageBadge(
                section.page_start,
                section.page_end
              );
              const citationText = formatReferenceHitCitation({
                filename: detail.filename,
                section_path: section.section_path,
                page_start: section.page_start,
                page_end: section.page_end,
              });

              return (
                <article
                  key={section.id}
                  id={buildSectionDomId(section.id)}
                  data-testid={`reference-section-card-${section.id}`}
                  onClick={() => setActiveSectionId(section.id)}
                  className={`rounded-xl border p-4 transition-all ${
                    isFocused
                      ? 'border-primary bg-primary/[0.03] ring-1 ring-primary/20'
                      : 'border-border bg-surface/30 hover:border-border/90'
                  }`}
                >
                  <header className="flex flex-wrap items-center justify-between gap-2 pb-2.5 mb-2.5 border-b border-border/70">
                    <div className="flex items-center gap-2 min-w-0">
                      {section.section_number && (
                        <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-orange-500/10 text-orange-800 font-mono text-xs font-semibold shrink-0">
                          <Hash size={11} />
                          {section.section_number}
                        </span>
                      )}
                      <h3 className="text-sm font-semibold text-foreground truncate">
                        {section.heading_title}
                      </h3>
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      {pageBadge && (
                        <span
                          data-testid={`section-page-badge-${section.id}`}
                          className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-800 border border-blue-200 text-[11px] font-mono"
                        >
                          {pageBadge}
                        </span>
                      )}
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleCopyText(`sec-${section.id}`, citationText);
                        }}
                        className="px-2 py-0.5 rounded border border-border bg-background text-[11px] text-muted hover:text-foreground inline-flex items-center gap-1"
                        title="Copy clause citation header"
                      >
                        {copiedKey === `sec-${section.id}` ? (
                          <>
                            <Check size={11} className="text-emerald-600" />
                            <span>Copied</span>
                          </>
                        ) : (
                          <>
                            <FileText size={11} />
                            <span>Cite</span>
                          </>
                        )}
                      </button>
                    </div>
                  </header>

                  <div className="text-[11px] text-muted mb-2 font-mono truncate">
                    {section.section_path}
                  </div>

                  <div className="text-sm text-foreground whitespace-pre-wrap leading-relaxed font-sans">
                    {splitTextWithQueryHighlights(section.content, highlightedQuery).map(
                      (seg, idx) =>
                        seg.highlighted ? (
                          <mark
                            key={idx}
                            className="bg-amber-200/80 text-foreground px-0.5 rounded"
                          >
                            {seg.text}
                          </mark>
                        ) : (
                          <span key={idx}>{seg.text}</span>
                        )
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
  );
}
