import { useMemo, useState } from 'react';
import {
  AlertTriangle,
  CalendarClock,
  ClipboardList,
  GitBranch,
  GitCompareArrows,
  Layers,
  ShieldCheck,
  Target,
} from 'lucide-react';
import type {
  UsdmDiffItem,
  UsdmProtocolDiffResponse,
  UsdmProtocolStructureResponse,
  UsdmSectionName,
} from '../../types';

type UsdmReaderSectionTab = 'all' | 'arms' | 'soa' | 'eligibility' | 'endpoints';

const SECTION_LABELS: Record<UsdmSectionName, string> = {
  arms: 'Study Arms',
  epochs: 'Epochs',
  encounters: 'Visits / SoA',
  eligibility_criteria: 'Eligibility Criteria',
  endpoints: 'Endpoints',
  estimands: 'Estimands',
};

const SECTION_ORDER: UsdmSectionName[] = [
  'arms',
  'epochs',
  'encounters',
  'eligibility_criteria',
  'endpoints',
  'estimands',
];

function formatDiffValue(val: unknown): string {
  if (val === null || val === undefined || val === '') return '—';
  if (Array.isArray(val)) {
    if (val.length === 0) return '[]';
    return val
      .map((entry) => {
        if (entry && typeof entry === 'object') {
          const obj = entry as Record<string, unknown>;
          const name = typeof obj.name === 'string' ? obj.name : '';
          const strategy = typeof obj.strategy === 'string' ? obj.strategy : '';
          return strategy ? `${name} (${strategy})` : name || JSON.stringify(obj);
        }
        return String(entry);
      })
      .join('; ');
  }
  if (typeof val === 'object') {
    return JSON.stringify(val);
  }
  return String(val);
}

function summarizeEntityFields(item: Record<string, unknown> | null | undefined): Array<[string, string]> {
  if (!item) return [];
  const skip = new Set(['key', 'id']);
  const rows: Array<[string, string]> = [];
  for (const [k, v] of Object.entries(item)) {
    if (skip.has(k) || v === null || v === undefined || v === '') continue;
    if (Array.isArray(v) && v.length === 0) continue;
    rows.push([k, formatDiffValue(v)]);
  }
  return rows;
}

export interface UsdmProtocolViewProps {
  structure: UsdmProtocolStructureResponse;
}

export function UsdmProtocolView({ structure }: UsdmProtocolViewProps) {
  const [sectionTab, setSectionTab] = useState<UsdmReaderSectionTab>('all');

  const inclusionCriteria = useMemo(
    () => structure.eligibility_criteria.filter((c) => c.category === 'inclusion'),
    [structure.eligibility_criteria]
  );
  const exclusionCriteria = useMemo(
    () => structure.eligibility_criteria.filter((c) => c.category === 'exclusion'),
    [structure.eligibility_criteria]
  );
  const otherCriteria = useMemo(
    () => structure.eligibility_criteria.filter((c) => c.category === 'other'),
    [structure.eligibility_criteria]
  );

  const showArms = sectionTab === 'all' || sectionTab === 'arms';
  const showSoa = sectionTab === 'all' || sectionTab === 'soa';
  const showEligibility = sectionTab === 'all' || sectionTab === 'eligibility';
  const showEndpoints = sectionTab === 'all' || sectionTab === 'endpoints';

  return (
    <div
      data-testid="usdm-protocol-view"
      className="flex-1 min-h-0 overflow-y-auto p-5 space-y-5"
    >
      {/* Top Study Metadata & Read-Only Governance Banner */}
      <section className="rounded-xl border border-border bg-surface/60 p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span
                data-testid="usdm-version-badge"
                className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-800 border border-indigo-200 text-[11px] font-mono font-semibold"
              >
                CDISC USDM v{structure.usdm_version}
              </span>
              {structure.study.version_identifier && (
                <span className="px-2 py-0.5 rounded-full bg-surface text-muted border border-border text-[11px] font-mono">
                  Protocol {structure.study.version_identifier}
                </span>
              )}
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-800 border border-emerald-200 text-[11px]">
                <ShieldCheck size={12} />
                Read-only · 0o444
              </span>
            </div>
            <h3 className="text-base font-semibold text-foreground break-words">
              {structure.study.study_label || structure.study.study_name}
            </h3>
            {structure.study.study_description && (
              <p className="text-xs text-muted leading-relaxed">
                {structure.study.study_description}
              </p>
            )}
          </div>
          <div className="text-[11px] font-mono text-muted text-right shrink-0">
            <div>SHA-256: {structure.sha256.slice(0, 12)}…</div>
            <div>Designs: {structure.study.study_design_count}</div>
          </div>
        </div>

        <p
          data-testid="usdm-readonly-notice"
          className="text-xs text-muted bg-background/80 border border-border/80 rounded-lg px-3 py-2"
        >
          {structure.read_only_notice}
        </p>

        {/* Option A Graceful Degradation Banner for Missing Optional Sections */}
        {(structure.missing_optional_sections.length > 0 || structure.warnings.length > 0) && (
          <div
            role="status"
            data-testid="usdm-missing-sections-banner"
            className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-amber-950 text-xs flex items-start gap-2.5"
          >
            <AlertTriangle size={16} className="text-amber-700 shrink-0 mt-0.5" />
            <div className="space-y-1">
              <div className="font-semibold">
                Partial USDM v4.0 Structure — Optional Section(s) Degraded:{' '}
                {structure.missing_optional_sections
                  .map((sec) => SECTION_LABELS[sec] ?? sec)
                  .join(', ')}
              </div>
              <ul className="list-disc pl-4 space-y-0.5 text-amber-900">
                {structure.warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          </div>
        )}

        {/* Section Filter Bar */}
        <div className="flex flex-wrap gap-1.5 pt-1" role="tablist" aria-label="USDM sections">
          {(
            [
              ['all', 'All Sections'],
              ['arms', `Study Arms (${structure.arms.length})`],
              ['soa', `Epochs & SoA (${structure.epochs.length} / ${structure.encounters.length})`],
              ['eligibility', `Eligibility (${structure.eligibility_criteria.length})`],
              [
                'endpoints',
                `Endpoints & Estimands (${structure.endpoints.length} / ${structure.estimands.length})`,
              ],
            ] as const
          ).map(([tabKey, label]) => (
            <button
              key={tabKey}
              type="button"
              role="tab"
              aria-selected={sectionTab === tabKey}
              data-testid={`usdm-tab-${tabKey}`}
              onClick={() => setSectionTab(tabKey)}
              className={`px-2.5 py-1 rounded-md text-xs border transition-colors ${
                sectionTab === tabKey
                  ? 'bg-primary text-white border-primary font-medium'
                  : 'bg-background text-foreground border-border hover:bg-surface'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </section>

      {/* 1. Study Arms */}
      {showArms && (
        <section
          data-testid="usdm-section-arms"
          className="rounded-xl border border-border bg-surface/30 p-4 space-y-3"
        >
          <header className="flex items-center justify-between gap-2 border-b border-border/70 pb-2">
            <div className="flex items-center gap-2">
              <GitBranch size={16} className="text-indigo-600" />
              <h4 className="text-sm font-semibold text-foreground">
                Study Arms ({structure.arms.length})
              </h4>
            </div>
          </header>

          {structure.arms.length === 0 ? (
            <p className="text-xs italic text-muted">
              Optional section <code>arms</code> is absent in this USDM document.
            </p>
          ) : (
            <div className="grid md:grid-cols-2 gap-3">
              {structure.arms.map((arm) => (
                <article
                  key={arm.key}
                  data-testid="usdm-arm-card"
                  className="rounded-lg border border-border bg-background p-3 space-y-1.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-foreground">{arm.name}</span>
                    {arm.arm_type && (
                      <span className="px-2 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200 text-[10px] font-medium">
                        {arm.arm_type}
                      </span>
                    )}
                  </div>
                  {arm.label && arm.label !== arm.name && (
                    <div className="text-xs text-muted">{arm.label}</div>
                  )}
                  {arm.description && (
                    <p className="text-xs text-foreground/90 leading-relaxed">{arm.description}</p>
                  )}
                  {arm.data_origin_type && (
                    <div className="text-[11px] text-muted font-mono">
                      Data Origin: {arm.data_origin_type}
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </section>
      )}

      {/* 2. Epochs & Schedule of Activities (SoA) */}
      {showSoa && (
        <section
          data-testid="usdm-section-soa"
          className="rounded-xl border border-border bg-surface/30 p-4 space-y-4"
        >
          <header className="flex items-center justify-between gap-2 border-b border-border/70 pb-2">
            <div className="flex items-center gap-2">
              <CalendarClock size={16} className="text-blue-600" />
              <h4 className="text-sm font-semibold text-foreground">
                Epochs & Schedule of Activities ({structure.epochs.length} epochs ·{' '}
                {structure.encounters.length} visits)
              </h4>
            </div>
          </header>

          {/* Epochs Sequence */}
          <div className="space-y-2">
            <div className="text-xs font-semibold uppercase tracking-wider text-muted">Epochs</div>
            {structure.epochs.length === 0 ? (
              <p className="text-xs italic text-muted">
                Optional section <code>epochs</code> is absent in this USDM document.
              </p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {structure.epochs.map((ep) => (
                  <div
                    key={ep.key}
                    data-testid="usdm-epoch-pill"
                    className="rounded-lg border border-border bg-background px-3 py-2 text-xs space-y-0.5 min-w-[160px]"
                  >
                    <div className="font-semibold text-foreground">
                      {ep.sequence_order != null ? `${ep.sequence_order}. ` : ''}
                      {ep.name}
                    </div>
                    {ep.epoch_type && <div className="text-[11px] text-blue-700">{ep.epoch_type}</div>}
                    {ep.description && <div className="text-[11px] text-muted">{ep.description}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Encounters / Visits SoA Table */}
          <div className="space-y-2">
            <div className="text-xs font-semibold uppercase tracking-wider text-muted">
              Visits / Encounters (SoA)
            </div>
            {structure.encounters.length === 0 ? (
              <p className="text-xs italic text-muted">
                Optional section <code>encounters</code> is absent in this USDM document.
              </p>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-border bg-background">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-border bg-surface/60 text-muted">
                      <th className="px-3 py-2 font-semibold">Visit / Encounter</th>
                      <th className="px-3 py-2 font-semibold">Epoch</th>
                      <th className="px-3 py-2 font-semibold">Timing</th>
                      <th className="px-3 py-2 font-semibold">Window</th>
                      <th className="px-3 py-2 font-semibold">Activities</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/70">
                    {structure.encounters.map((enc) => (
                      <tr key={enc.key} data-testid="usdm-encounter-row">
                        <td className="px-3 py-2 font-medium text-foreground">
                          <div>{enc.name}</div>
                          {enc.encounter_type && (
                            <div className="text-[10px] text-muted">{enc.encounter_type}</div>
                          )}
                        </td>
                        <td className="px-3 py-2 text-foreground">{enc.epoch_name ?? '—'}</td>
                        <td className="px-3 py-2 font-mono text-foreground">
                          {enc.timing_value ?? '—'}
                        </td>
                        <td className="px-3 py-2 font-mono text-foreground">
                          {enc.window_label ?? '—'}
                        </td>
                        <td className="px-3 py-2">
                          {enc.activities.length > 0 ? (
                            <div className="flex flex-wrap gap-1">
                              {enc.activities.map((act, idx) => (
                                <span
                                  key={idx}
                                  className="px-1.5 py-0.5 rounded bg-surface border border-border text-[10px] text-foreground"
                                >
                                  {act}
                                </span>
                              ))}
                            </div>
                          ) : (
                            <span className="text-muted">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </section>
      )}

      {/* 3. Eligibility Criteria */}
      {showEligibility && (
        <section
          data-testid="usdm-section-eligibility"
          className="rounded-xl border border-border bg-surface/30 p-4 space-y-3"
        >
          <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/70 pb-2">
            <div className="flex items-center gap-2">
              <ClipboardList size={16} className="text-emerald-600" />
              <h4 className="text-sm font-semibold text-foreground">
                Eligibility Criteria ({structure.eligibility_criteria.length})
              </h4>
            </div>
            <span className="text-[11px] text-muted">
              Inclusion {inclusionCriteria.length} · Exclusion {exclusionCriteria.length}
              {otherCriteria.length > 0 ? ` · Other ${otherCriteria.length}` : ''}
            </span>
          </header>

          {structure.eligibility_criteria.length === 0 ? (
            <p className="text-xs italic text-muted">
              Optional section <code>eligibility_criteria</code> is absent in this USDM document.
            </p>
          ) : (
            <div className="space-y-2">
              {structure.eligibility_criteria.map((crit) => {
                const badgeClass =
                  crit.category === 'inclusion'
                    ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                    : crit.category === 'exclusion'
                      ? 'bg-rose-50 text-rose-800 border-rose-200'
                      : 'bg-surface text-muted border-border';

                return (
                  <article
                    key={crit.key}
                    data-testid={`usdm-criterion-${crit.category}`}
                    className="rounded-lg border border-border bg-background p-3 space-y-1"
                  >
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span
                        className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold uppercase ${badgeClass}`}
                      >
                        {crit.category}
                      </span>
                      {crit.identifier && (
                        <span className="font-mono font-semibold text-foreground">
                          {crit.identifier}
                        </span>
                      )}
                      <span className="font-medium text-foreground">{crit.name}</span>
                    </div>
                    <p className="text-xs text-foreground/90 leading-relaxed whitespace-pre-wrap">
                      {crit.text}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* 4. Endpoints & Estimands */}
      {showEndpoints && (
        <section
          data-testid="usdm-section-endpoints"
          className="rounded-xl border border-border bg-surface/30 p-4 space-y-4"
        >
          <header className="flex items-center justify-between gap-2 border-b border-border/70 pb-2">
            <div className="flex items-center gap-2">
              <Target size={16} className="text-orange-600" />
              <h4 className="text-sm font-semibold text-foreground">
                Endpoints ({structure.endpoints.length}) & Estimands ({structure.estimands.length})
              </h4>
            </div>
          </header>

          {/* Endpoints */}
          <div className="space-y-2">
            <div className="text-xs font-semibold uppercase tracking-wider text-muted">
              Endpoints
            </div>
            {structure.endpoints.length === 0 ? (
              <p className="text-xs italic text-muted">
                Optional section <code>endpoints</code> is absent in this USDM document.
              </p>
            ) : (
              <div className="space-y-2">
                {structure.endpoints.map((ep) => (
                  <article
                    key={ep.key}
                    data-testid="usdm-endpoint-card"
                    className="rounded-lg border border-border bg-background p-3 space-y-1"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-foreground">{ep.name}</span>
                      {ep.level && (
                        <span className="px-2 py-0.5 rounded bg-orange-50 text-orange-800 border border-orange-200 text-[10px] font-medium">
                          {ep.level}
                        </span>
                      )}
                    </div>
                    {ep.objective_name && (
                      <div className="text-[11px] text-muted">Objective: {ep.objective_name}</div>
                    )}
                    {ep.description && (
                      <p className="text-xs text-foreground/90 leading-relaxed">{ep.description}</p>
                    )}
                  </article>
                ))}
              </div>
            )}
          </div>

          {/* Estimands */}
          <div data-testid="usdm-section-estimands" className="space-y-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-muted">
              <Layers size={13} />
              <span>ICH E9(R1) Estimands</span>
            </div>
            {structure.estimands.length === 0 ? (
              <div
                data-testid="usdm-estimands-degraded-empty"
                className="rounded-lg border border-dashed border-amber-300 bg-amber-50/60 p-3 text-xs text-amber-900"
              >
                Optional section <code>estimands</code> is not present in this USDM v4.0 file
                (gracefully degraded without error).
              </div>
            ) : (
              <div className="space-y-2">
                {structure.estimands.map((est) => (
                  <article
                    key={est.key}
                    data-testid="usdm-estimand-card"
                    className="rounded-lg border border-border bg-background p-3 space-y-2"
                  >
                    <div className="text-sm font-semibold text-foreground">{est.name}</div>
                    {est.description && (
                      <p className="text-xs text-muted leading-relaxed">{est.description}</p>
                    )}
                    <dl className="grid sm:grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
                      {est.population_summary && (
                        <div>
                          <dt className="text-[10px] uppercase text-muted">Population</dt>
                          <dd className="text-foreground">{est.population_summary}</dd>
                        </div>
                      )}
                      {est.treatment && (
                        <div>
                          <dt className="text-[10px] uppercase text-muted">Treatment</dt>
                          <dd className="text-foreground">{est.treatment}</dd>
                        </div>
                      )}
                      {est.variable_of_interest && (
                        <div>
                          <dt className="text-[10px] uppercase text-muted">Variable of Interest</dt>
                          <dd className="text-foreground">{est.variable_of_interest}</dd>
                        </div>
                      )}
                      {est.summary_measure && (
                        <div>
                          <dt className="text-[10px] uppercase text-muted">Summary Measure</dt>
                          <dd className="text-foreground">{est.summary_measure}</dd>
                        </div>
                      )}
                    </dl>
                    {est.intercurrent_events.length > 0 && (
                      <div className="pt-1 border-t border-border/60 space-y-1">
                        <div className="text-[10px] font-semibold uppercase text-muted">
                          Intercurrent Events
                        </div>
                        <ul className="space-y-1 text-xs">
                          {est.intercurrent_events.map((ice, idx) => (
                            <li key={idx} className="text-foreground">
                              <span className="font-medium">{ice.name}</span>
                              {ice.strategy && (
                                <span className="ml-1.5 px-1.5 py-0.5 rounded bg-surface border border-border text-[10px] font-mono">
                                  {ice.strategy}
                                </span>
                              )}
                              {ice.text && <span className="text-muted"> — {ice.text}</span>}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </article>
                ))}
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  );
}

export interface UsdmProtocolDiffViewProps {
  diff: UsdmProtocolDiffResponse;
  onlyChanged: boolean;
  filterQuery: string;
}

export function UsdmProtocolDiffView({
  diff,
  onlyChanged,
  filterQuery,
}: UsdmProtocolDiffViewProps) {
  const [selectedSection, setSelectedSection] = useState<'all' | UsdmSectionName>('all');

  const normalizedQuery = filterQuery.trim().toLowerCase();

  const visibleItems: UsdmDiffItem[] = useMemo(() => {
    const targetSections = selectedSection === 'all' ? SECTION_ORDER : [selectedSection];
    const items: UsdmDiffItem[] = [];
    for (const sec of targetSections) {
      const secSummary = diff.sections[sec];
      if (!secSummary) continue;
      for (const item of secSummary.items) {
        if (onlyChanged && item.status === 'unchanged') continue;
        if (normalizedQuery) {
          const hay = [
            SECTION_LABELS[sec],
            item.display_name,
            item.key,
            ...item.field_changes.map(
              (fc) => `${fc.field} ${formatDiffValue(fc.base_value)} ${formatDiffValue(fc.target_value)}`
            ),
          ]
            .join(' ')
            .toLowerCase();
          if (!hay.includes(normalizedQuery)) continue;
        }
        items.push(item);
      }
    }
    return items;
  }, [diff.sections, normalizedQuery, onlyChanged, selectedSection]);

  return (
    <div data-testid="usdm-protocol-diff-view" className="space-y-4">
      {/* Header summary */}
      <div className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-3.5 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-indigo-950">
            <GitCompareArrows size={15} className="text-indigo-700" />
            <span>CDISC USDM v4.0 Field-Level Structural Diff</span>
          </div>
          <div className="text-[11px] font-mono text-indigo-900">
            {diff.base_filename} (v{diff.base_usdm_version}) → {diff.target_filename} (v
            {diff.target_usdm_version})
          </div>
        </div>
        <p className="text-xs text-indigo-950/80">{diff.read_only_notice}</p>
      </div>

      {diff.warnings.length > 0 && (
        <div
          role="status"
          data-testid="usdm-diff-warnings"
          className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 space-y-1"
        >
          {diff.warnings.map((w, idx) => (
            <div key={idx} className="flex items-start gap-1.5">
              <AlertTriangle size={14} className="text-amber-700 shrink-0 mt-0.5" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      )}

      {/* Aggregate Counts */}
      <div data-testid="usdm-diff-counts" className="flex flex-wrap gap-2 text-xs">
        <span className="rounded bg-emerald-50 px-2.5 py-1 text-emerald-800 border border-emerald-200 font-medium">
          Added {diff.counts.added}
        </span>
        <span className="rounded bg-red-50 px-2.5 py-1 text-red-800 border border-red-200 font-medium">
          Removed {diff.counts.removed}
        </span>
        <span className="rounded bg-amber-50 px-2.5 py-1 text-amber-800 border border-amber-200 font-medium">
          Modified {diff.counts.modified}
        </span>
        <span className="rounded bg-surface px-2.5 py-1 text-muted border border-border">
          Unchanged {diff.counts.unchanged}
        </span>
      </div>

      {/* Section Filter Pills */}
      <div className="flex flex-wrap gap-1.5">
        <button
          type="button"
          data-testid="usdm-diff-filter-all"
          onClick={() => setSelectedSection('all')}
          className={`px-2.5 py-1 rounded-md text-xs border ${
            selectedSection === 'all'
              ? 'bg-primary text-white border-primary'
              : 'bg-background text-foreground border-border'
          }`}
        >
          All sections
        </button>
        {SECTION_ORDER.map((sec) => {
          const summary = diff.sections[sec];
          const changedCount = summary
            ? summary.added + summary.removed + summary.modified
            : 0;
          return (
            <button
              key={sec}
              type="button"
              data-testid={`usdm-diff-filter-${sec}`}
              onClick={() => setSelectedSection(sec)}
              className={`px-2.5 py-1 rounded-md text-xs border ${
                selectedSection === sec
                  ? 'bg-primary text-white border-primary'
                  : 'bg-background text-foreground border-border'
              }`}
            >
              {SECTION_LABELS[sec]} ({changedCount} Δ)
            </button>
          );
        })}
      </div>

      {/* Entity Diff Cards */}
      {visibleItems.length === 0 ? (
        <p data-testid="usdm-diff-empty" className="text-sm text-muted">
          No USDM items match the current filter.
        </p>
      ) : (
        <div className="space-y-3">
          {visibleItems.map((item) => {
            const statusStyle =
              item.status === 'added'
                ? 'border-emerald-300 bg-emerald-50/40'
                : item.status === 'removed'
                  ? 'border-red-300 bg-red-50/40'
                  : item.status === 'modified'
                    ? 'border-amber-300 bg-amber-50/40'
                    : 'border-border bg-surface/30';
            const badgeStyle =
              item.status === 'added'
                ? 'bg-emerald-100 text-emerald-900'
                : item.status === 'removed'
                  ? 'bg-red-100 text-red-900'
                  : item.status === 'modified'
                    ? 'bg-amber-100 text-amber-900'
                    : 'bg-surface text-muted';

            return (
              <article
                key={`${item.section}:${item.key}`}
                data-testid={`usdm-diff-item-${item.status}`}
                className={`rounded-xl border overflow-hidden ${statusStyle}`}
              >
                <header className="px-3.5 py-2.5 border-b border-border/70 flex flex-wrap items-center justify-between gap-2 bg-background/70">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="px-1.5 py-0.5 rounded bg-surface border border-border text-[10px] font-semibold text-muted">
                      {SECTION_LABELS[item.section]}
                    </span>
                    <h4 className="text-sm font-semibold text-foreground truncate">
                      {item.display_name}
                    </h4>
                  </div>
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-semibold uppercase ${badgeStyle}`}
                  >
                    {item.status}
                  </span>
                </header>

                <div className="p-3.5 text-xs">
                  {item.status === 'modified' && item.field_changes.length > 0 ? (
                    <div className="overflow-x-auto rounded-lg border border-border bg-background">
                      <table className="w-full text-left border-collapse">
                        <thead>
                          <tr className="border-b border-border bg-surface/60 text-muted">
                            <th className="px-3 py-1.5 font-semibold">Field</th>
                            <th className="px-3 py-1.5 font-semibold">Base ({diff.base_filename})</th>
                            <th className="px-3 py-1.5 font-semibold">
                              Target ({diff.target_filename})
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-border/70">
                          {item.field_changes.map((fc) => (
                            <tr key={fc.path} data-testid="usdm-diff-field-change">
                              <td className="px-3 py-2 font-mono text-foreground align-top">
                                <div>{fc.field}</div>
                                <div className="text-[10px] text-muted">{fc.path}</div>
                              </td>
                              <td className="px-3 py-2 bg-red-50/70 text-red-950 align-top whitespace-pre-wrap break-words">
                                <del>{formatDiffValue(fc.base_value)}</del>
                              </td>
                              <td className="px-3 py-2 bg-emerald-50/70 text-emerald-950 align-top whitespace-pre-wrap break-words">
                                <ins>{formatDiffValue(fc.target_value)}</ins>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : item.status === 'added' ? (
                    <dl className="grid sm:grid-cols-2 gap-2 bg-background rounded-lg border border-emerald-200 p-2.5">
                      {summarizeEntityFields(item.target_item).map(([k, v]) => (
                        <div key={k}>
                          <dt className="text-[10px] font-mono uppercase text-muted">{k}</dt>
                          <dd className="text-emerald-950 break-words">
                            <ins>{v}</ins>
                          </dd>
                        </div>
                      ))}
                    </dl>
                  ) : item.status === 'removed' ? (
                    <dl className="grid sm:grid-cols-2 gap-2 bg-background rounded-lg border border-red-200 p-2.5">
                      {summarizeEntityFields(item.base_item).map(([k, v]) => (
                        <div key={k}>
                          <dt className="text-[10px] font-mono uppercase text-muted">{k}</dt>
                          <dd className="text-red-950 break-words">
                            <del>{v}</del>
                          </dd>
                        </div>
                      ))}
                    </dl>
                  ) : (
                    <p className="text-muted">No field differences between revisions.</p>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
