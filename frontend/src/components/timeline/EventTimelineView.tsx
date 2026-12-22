import { useEffect, useRef, useState, type ReactNode } from 'react';
import { CalendarRange } from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import {
  EventTimelineApiError,
  previewEventTimeline,
  recallTimelineText,
} from '../../services/eventTimelineApi';
import type {
  Dataset,
  DatasetVariableProfile,
  DatasetVariablesResponse,
  TabularFileOption,
} from '../../types';
import {
  isFreeTextType,
  preferredDateColumn,
  preferredEventLabelColumn,
  preferredJoinColumn,
} from '../../utils/eventTimeline';
import type { EventTimelinePreview, TimelineTextRecall } from '../../utils/eventTimeline';
import { EventTimelineResults } from './EventTimelineResults';
import { TextRecallResults } from './TextRecallResults';

function columnNames(variables: DatasetVariableProfile[]): string[] {
  return variables.map((variable) => variable.column_name);
}

export function EventTimelineView() {
  const { state } = useApp();
  const projectId = state.currentProjectId;

  return (
    <div data-testid="event-timeline-view" className="flex-1 bg-surface overflow-y-auto">
      <div className="max-w-5xl mx-auto px-6 py-5 space-y-5">
        <header className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0">
            <CalendarRange size={18} />
          </div>
          <div>
            <h2 className="font-display font-semibold text-base text-foreground">跨表事件时序</h2>
            <p className="text-xs text-muted mt-1 max-w-2xl">
              本页有两个只读入口：结构化事件时序使用已标记的事件列与日期列；SYN 本地文本召回先列候选，逐条人工确认后才展示。两者均要求同项目表、唯一基线连接键，并沿用事件日期严格晚于基线的判定。
            </p>
          </div>
        </header>
        {!projectId ? (
          <p className="text-sm text-muted">先在侧栏选择一个项目。</p>
        ) : (
          <EventTimelineEditor key={projectId} projectId={projectId} />
        )}
      </div>
    </div>
  );
}

function EventTimelineEditor({ projectId }: { projectId: string }) {
  const tablesGen = useRef(0);
  const baselineGen = useRef(0);
  const eventGen = useRef(0);
  const matchGen = useRef(0);
  const matchAbort = useRef<AbortController | null>(null);
  const recallGen = useRef(0);
  const recallAbort = useRef<AbortController | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [baselineId, setBaselineId] = useState('');
  const [eventId, setEventId] = useState('');
  const [baselineFileId, setBaselineFileId] = useState('');
  const [eventFileId, setEventFileId] = useState('');
  const [baselineVars, setBaselineVars] = useState<DatasetVariablesResponse | null>(null);
  const [eventVars, setEventVars] = useState<DatasetVariablesResponse | null>(null);
  const [baselineKey, setBaselineKey] = useState('');
  const [eventKey, setEventKey] = useState('');
  const [baselineDate, setBaselineDate] = useState('');
  const [eventDate, setEventDate] = useState('');
  const [eventLabel, setEventLabel] = useState('');
  const [textColumn, setTextColumn] = useState('');
  const [searchTerm, setSearchTerm] = useState('');
  const [recalling, setRecalling] = useState(false);
  const [recall, setRecall] = useState<TimelineTextRecall | null>(null);
  const [confirmedIds, setConfirmedIds] = useState<ReadonlySet<string>>(new Set());
  const [loadingTables, setLoadingTables] = useState(true);
  const [matching, setMatching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<EventTimelinePreview | null>(null);

  const invalidateRecall = () => {
    recallGen.current += 1;
    recallAbort.current?.abort();
    recallAbort.current = null;
    setRecall(null);
    setConfirmedIds(new Set());
    setRecalling(false);
    setError(null);
  };

  const invalidateMatch = () => {
    matchGen.current += 1;
    matchAbort.current?.abort();
    matchAbort.current = null;
    setResult(null);
    setError(null);
    setMatching(false);
    invalidateRecall();
  };

  useEffect(() => {
    const abort = matchAbort;
    const generation = matchGen;
    const recallGeneration = recallGen;
    const textAbort = recallAbort;
    return () => {
      generation.current += 1;
      abort.current?.abort();
      recallGeneration.current += 1;
      textAbort.current?.abort();
    };
  }, []);

  useEffect(() => {
    const generation = ++tablesGen.current;
    void api
      .listDatasets({ projectId })
      .then((rows) => {
        if (generation !== tablesGen.current) {
          return;
        }
        setDatasets(rows);
        setBaselineId(rows[0]?.id ?? '');
        setEventId(rows[1]?.id ?? rows[0]?.id ?? '');
        setLoadingTables(false);
      })
      .catch((caught: unknown) => {
        if (generation !== tablesGen.current) {
          return;
        }
        setLoadingTables(false);
        setError(caught instanceof Error ? caught.message : '无法读取项目数据集');
      });
  }, [projectId]);

  useEffect(() => {
    if (!baselineId) {
      return;
    }
    const generation = ++baselineGen.current;
    const requestedFileId = baselineFileId;
    void api
      .getDatasetVariables(
        baselineId,
        projectId,
        requestedFileId ? { fileId: requestedFileId } : undefined,
      )
      .then((profile) => {
        if (generation !== baselineGen.current || profile.dataset_id !== baselineId) {
          return;
        }
        if (requestedFileId && profile.file_id !== requestedFileId) {
          return;
        }
        setBaselineVars(profile);
        const columns = profile.variables;
        setBaselineKey(preferredJoinColumn(columns, profile.patient_id_column));
        setBaselineDate(preferredDateColumn(columns));
      })
      .catch((caught: unknown) => {
        if (generation !== baselineGen.current) {
          return;
        }
        setError(caught instanceof Error ? caught.message : '无法读取基线表字典');
      });
  }, [projectId, baselineId, baselineFileId]);

  useEffect(() => {
    if (!eventId) {
      return;
    }
    const generation = ++eventGen.current;
    const requestedFileId = eventFileId;
    void api
      .getDatasetVariables(
        eventId,
        projectId,
        requestedFileId ? { fileId: requestedFileId } : undefined,
      )
      .then((profile) => {
        if (generation !== eventGen.current || profile.dataset_id !== eventId) {
          return;
        }
        if (requestedFileId && profile.file_id !== requestedFileId) {
          return;
        }
        setEventVars(profile);
        const columns = profile.variables;
        const key = preferredJoinColumn(columns, profile.patient_id_column);
        setEventKey(key);
        setEventDate(preferredDateColumn(columns));
        setEventLabel(preferredEventLabelColumn(columns, key));
        setTextColumn('');
      })
      .catch((caught: unknown) => {
        if (generation !== eventGen.current) {
          return;
        }
        setError(caught instanceof Error ? caught.message : '无法读取事件表字典');
      });
  }, [projectId, eventId, eventFileId]);

  const baselineReady = baselineVars?.dataset_id === baselineId;
  const eventReady = eventVars?.dataset_id === eventId;
  const selectedBaselineFile = baselineFileId || baselineVars?.file_id || '';
  const selectedEventFile = eventFileId || eventVars?.file_id || '';
  const canMatch = Boolean(
    baselineReady &&
      eventReady &&
      baselineKey &&
      eventKey &&
      baselineDate &&
      eventDate &&
      eventLabel,
  );
  const canRecall = Boolean(
    baselineReady && eventReady && baselineKey && eventKey && baselineDate && eventDate &&
    textColumn && searchTerm.trim(),
  );

  const onRecall = () => {
    if (!canRecall || !baselineVars || !eventVars) return;
    invalidateRecall();
    const generation = ++recallGen.current;
    const controller = new AbortController();
    recallAbort.current = controller;
    setRecalling(true);
    setError(null);
    void recallTimelineText({
      project_id: projectId,
      baseline_dataset_id: baselineId,
      event_dataset_id: eventId,
      baseline_file_id: baselineVars.file_id,
      event_file_id: eventVars.file_id,
      baseline_key_column: baselineKey,
      event_key_column: eventKey,
      baseline_date_column: baselineDate,
      event_date_column: eventDate,
      relation: 'strictly_after',
      text_column: textColumn,
      search_term: searchTerm.trim(),
    }, controller.signal)
      .then((next) => {
        if (generation === recallGen.current) setRecall(next);
      })
      .catch((caught: unknown) => {
        if (generation === recallGen.current) {
          setError(caught instanceof Error ? caught.message : '本地文本召回失败');
        }
      })
      .finally(() => {
        if (generation === recallGen.current) setRecalling(false);
      });
  };

  const onMatch = () => {
    if (!canMatch || !baselineVars || !eventVars) {
      return;
    }
    const generation = ++matchGen.current;
    matchAbort.current?.abort();
    const controller = new AbortController();
    matchAbort.current = controller;
    setMatching(true);
    setError(null);
    setResult(null);
    void previewEventTimeline(
      {
        project_id: projectId,
        baseline_dataset_id: baselineId,
        event_dataset_id: eventId,
        baseline_file_id: baselineVars.file_id,
        event_file_id: eventVars.file_id,
        baseline_key_column: baselineKey,
        event_key_column: eventKey,
        baseline_date_column: baselineDate,
        event_date_column: eventDate,
        event_label_column: eventLabel,
        relation: 'strictly_after',
      },
      controller.signal,
    )
      .then((preview) => {
        if (generation !== matchGen.current) {
          return;
        }
        setResult(preview);
      })
      .catch((caught: unknown) => {
        if (generation !== matchGen.current) {
          return;
        }
        setResult(null);
        if (caught instanceof EventTimelineApiError) {
          setError(caught.message);
          return;
        }
        setError(caught instanceof Error ? caught.message : '事件时序匹配失败');
      })
      .finally(() => {
        if (generation === matchGen.current) {
          setMatching(false);
        }
      });
  };

  const changeBaselineDataset = (value: string) => {
    if (value === baselineId) {
      return;
    }
    invalidateMatch();
    setBaselineId(value);
    setBaselineFileId('');
    setBaselineVars(null);
    setBaselineKey('');
    setBaselineDate('');
  };

  const changeEventDataset = (value: string) => {
    if (value === eventId) {
      return;
    }
    invalidateMatch();
    setEventId(value);
    setEventFileId('');
    setEventVars(null);
    setEventKey('');
    setEventDate('');
    setEventLabel('');
    setTextColumn('');
  };

  const changeBaselineFile = (value: string) => {
    if (value === selectedBaselineFile) {
      return;
    }
    invalidateMatch();
    setBaselineFileId(value);
    setBaselineVars(null);
    setBaselineKey('');
    setBaselineDate('');
  };

  const changeEventFile = (value: string) => {
    if (value === selectedEventFile) {
      return;
    }
    invalidateMatch();
    setEventFileId(value);
    setEventVars(null);
    setEventKey('');
    setEventDate('');
    setEventLabel('');
    setTextColumn('');
  };

  const changeColumn = (current: string, value: string, assign: (next: string) => void) => {
    if (value === current) {
      return;
    }
    invalidateMatch();
    assign(value);
  };

  return (
    <>
      <div className="bg-white border border-border rounded-xl p-4 space-y-4">
        <h3 className="text-sm font-semibold">结构化事件时序</h3>
        <div className="grid md:grid-cols-2 gap-4">
          <TablePicker
            label="基线表"
            testIdPrefix="timeline-baseline"
            datasets={datasets}
            datasetId={baselineId}
            onDatasetId={changeBaselineDataset}
            files={baselineVars?.available_files}
            fileId={selectedBaselineFile}
            onFileId={changeBaselineFile}
            variables={baselineVars?.variables ?? []}
            keyColumn={baselineKey}
            onKeyColumn={(value) => changeColumn(baselineKey, value, setBaselineKey)}
            dateColumn={baselineDate}
            onDateColumn={(value) => changeColumn(baselineDate, value, setBaselineDate)}
          />
          <TablePicker
            label="事件表"
            testIdPrefix="timeline-event"
            datasets={datasets}
            datasetId={eventId}
            onDatasetId={changeEventDataset}
            files={eventVars?.available_files}
            fileId={selectedEventFile}
            onFileId={changeEventFile}
            variables={eventVars?.variables ?? []}
            keyColumn={eventKey}
            onKeyColumn={(value) => changeColumn(eventKey, value, setEventKey)}
            dateColumn={eventDate}
            onDateColumn={(value) => changeColumn(eventDate, value, setEventDate)}
            labelColumn={eventLabel}
            onLabelColumn={(value) => changeColumn(eventLabel, value, setEventLabel)}
          />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-muted">条件已锁定：事件日期严格晚于基线日期。不完整日期保留原值。</p>
          <button
            type="button"
            data-testid="timeline-match-button"
            onClick={onMatch}
            disabled={!canMatch || matching || loadingTables}
            className="h-9 px-4 rounded-md bg-primary text-white text-sm disabled:opacity-50"
          >
            {matching ? '匹配中…' : '查看命中'}
          </button>
        </div>
        <div className="border-t border-border pt-4 space-y-3">
          <h3 className="text-sm font-semibold">SYN 本地文本候选</h3>
          <p className="text-xs text-muted">选择允许的事件表文本列，输入字面检索词。候选不会自动进入时序，每条需单独人工确认。</p>
          <div className="grid md:grid-cols-[1fr_1fr_auto] gap-3 items-end">
            <Select label="文本列" testId="timeline-text-column" value={textColumn} onChange={(value) => { invalidateRecall(); setTextColumn(value); }}>
              <option value="">请选择文本列</option>
              {(eventVars?.variables ?? []).filter((variable) => isFreeTextType(variable.effective_data_type)).map((variable) => (
                <option key={variable.column_name} value={variable.column_name}>{variable.label || variable.column_name}</option>
              ))}
            </Select>
            <label className="block">
              <span className="block text-[11px] text-muted mb-1">检索词</span>
              <input data-testid="timeline-search-term" value={searchTerm} maxLength={64}
                onChange={(event) => { invalidateRecall(); setSearchTerm(event.target.value); }}
                className="w-full h-8 px-2 rounded border border-border text-xs" />
            </label>
            <button type="button" data-testid="timeline-recall-button" onClick={onRecall}
              disabled={!canRecall || recalling || loadingTables}
              className="h-8 px-3 rounded-md bg-primary text-white text-xs disabled:opacity-50">
              {recalling ? '召回中…' : '查找文本候选'}
            </button>
          </div>
        </div>
        {baselineDate === '' && baselineVars && (
          <p className="text-xs text-amber-700">基线表还没有结构化日期列。请在变量字典中补列或把日期标为 date。</p>
        )}
        {eventLabel === '' && eventVars && (
          <p className="text-xs text-amber-700">事件表还没有可匹配的结构化事件列。自由文本不能自动命中。</p>
        )}
      </div>
      {error && (
        <p data-testid="timeline-error" className="text-sm text-red-700 bg-white border border-border rounded-lg px-4 py-3">
          {error}
        </p>
      )}
      {result && <EventTimelineResults result={result} />}
      {recall && <TextRecallResults recall={recall} confirmedIds={confirmedIds} onConfirm={(id) => {
        setConfirmedIds((previous) => {
          const next = new Set(previous);
          if (next.has(id)) next.delete(id); else next.add(id);
          return next;
        });
      }} />}
    </>
  );
}

function TablePicker({
  label,
  testIdPrefix,
  datasets,
  datasetId,
  onDatasetId,
  files,
  fileId,
  onFileId,
  variables,
  keyColumn,
  onKeyColumn,
  dateColumn,
  onDateColumn,
  labelColumn,
  onLabelColumn,
}: {
  label: string;
  testIdPrefix: string;
  datasets: Dataset[];
  datasetId: string;
  onDatasetId: (value: string) => void;
  files?: TabularFileOption[];
  fileId?: string;
  onFileId?: (value: string) => void;
  variables: DatasetVariableProfile[];
  keyColumn: string;
  onKeyColumn: (value: string) => void;
  dateColumn: string;
  onDateColumn: (value: string) => void;
  labelColumn?: string;
  onLabelColumn?: (value: string) => void;
}) {
  const names = columnNames(variables);
  const fileChoices = files ?? [];
  return (
    <fieldset className="space-y-2 min-w-0">
      <legend className="text-sm font-medium text-foreground">{label}</legend>
      <Select label="数据表" testId={`${testIdPrefix}-dataset`} value={datasetId} onChange={onDatasetId}>
        {datasets.map((dataset) => (
          <option key={dataset.id} value={dataset.id}>
            {dataset.name}
          </option>
        ))}
      </Select>
      {onFileId && fileChoices.length > 1 && (
        <Select label="文件" testId={`${testIdPrefix}-file`} value={fileId ?? ''} onChange={onFileId}>
          {fileChoices.map((file) => (
            <option key={file.id} value={file.id}>
              {file.original_name}
            </option>
          ))}
        </Select>
      )}
      <Select label="连接键" testId={`${testIdPrefix}-key`} value={keyColumn} onChange={onKeyColumn}>
        {names.map((name) => {
          const variable = variables.find((item) => item.column_name === name);
          const freeText = variable ? isFreeTextType(variable.effective_data_type) : false;
          return (
            <option key={name} value={name} disabled={freeText}>
              {variable?.label || name}
              {freeText ? '（自由文本，需补结构化列）' : ''}
            </option>
          );
        })}
      </Select>
      <Select label="日期列" testId={`${testIdPrefix}-date`} value={dateColumn} onChange={onDateColumn}>
        {variables
          .filter((variable) => variable.effective_data_type === 'date')
          .map((variable) => (
            <option key={variable.column_name} value={variable.column_name}>
              {variable.label || variable.column_name}
            </option>
          ))}
      </Select>
      {onLabelColumn && (
        <Select
          label="事件列"
          testId={`${testIdPrefix}-label`}
          value={labelColumn ?? ''}
          onChange={onLabelColumn}
        >
          {variables.map((variable) => {
            const freeText = isFreeTextType(variable.effective_data_type);
            return (
              <option key={variable.column_name} value={variable.column_name} disabled={freeText}>
                {variable.label || variable.column_name}
                {freeText ? '（自由文本，不能自动命中）' : ''}
              </option>
            );
          })}
        </Select>
      )}
    </fieldset>
  );
}

function Select({
  label,
  testId,
  value,
  onChange,
  children,
}: {
  label: string;
  testId: string;
  value: string;
  onChange: (value: string) => void;
  children: ReactNode;
}) {
  return (
    <label className="block">
      <span className="block text-[11px] text-muted mb-1">{label}</span>
      <select
        data-testid={testId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="w-full h-8 px-2 rounded border border-border text-xs bg-white"
      >
        {children}
      </select>
    </label>
  );
}
