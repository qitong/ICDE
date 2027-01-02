// File Tree Types
export interface FileNode {
  id: string;
  name: string;
  type: 'folder' | 'file';
  icon?: string;
  children?: FileNode[];
  fileType?: 'dataset' | 'analysis' | 'script' | 'output';
}

// Harness Tool Call & Clinical Approval Types
export type ToolCallStatus = 'started' | 'completed' | 'error';

export interface ToolCallItem {
  call_id: string;
  tool_name: string;
  status: ToolCallStatus;
  summary: string;
  arguments?: Record<string, unknown>;
  output?: unknown;
  duration_ms?: number;
  sequence_no?: number;
  artifact_id?: string | null;
  artifact_type?: 'dataset' | 'script' | null;
  truncated?: boolean;
  original_bytes?: number;
}

export type ApprovalStatus = 'pending' | 'approved' | 'rejected';

export interface ApprovalItem {
  approval_id: string;
  action: string;
  title: string;
  summary: string;
  options: string[];
  status: ApprovalStatus;
  selected_option?: string;
  comment?: string;
  sequence_no?: number;
  truncated?: boolean;
  original_bytes?: number;
  created_at?: string;
  resolved_at?: string | null;
}

export type WorkspaceEventName =
  | 'dataset_derived'
  | 'script_saved'
  | 'lineage_updated'
  | 'canvas_updated';

export type ExecutionMode = 'opencode_harness' | 'direct_llm_fallback';

export interface HarnessStatus {
  harness: string;
  available: boolean;
  mode: 'remote_server' | 'local_binary' | 'mock_transport' | 'unavailable';
  server_url?: string | null;
  binary_path?: string | null;
  mcp_server: string;
  mcp_tools: string[];
  raw_guard_enabled: boolean;
  protected_raw_datasets: number;
  scoped_project_id?: string | null;
  configured_providers: string[];
  diagnostic?: string | null;
}

export interface MessageRetryPayload {
  content: string;
  mentions: MentionRef[];
}

// Message Types
export interface Message {
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  timestamp: Date;
  status?: 'pending' | 'complete' | 'error';
  toolCalls?: ToolCallItem[];
  approvals?: ApprovalItem[];
  turnAudit?: ChatTurnAuditSummary;
  executionMode?: ExecutionMode;
  degradedReason?: string | null;
  errorCode?: string;
  errorDetail?: string;
  retryPayload?: MessageRetryPayload;
}

// Tab Types
export type TabType = 'content' | 'variables' | 'quality' | 'cohort' | 'reference' | 'reports' | 'safety-ae' | 'metadata';

export interface Tab {
  id: string;
  type: TabType;
  label: string;
  isActive: boolean;
}

// Canvas Content Types
export interface CanvasContent {
  type: TabType;
  data: unknown;
}

// Analysis Status
export type AnalysisStatus = 'idle' | 'running' | 'complete' | 'error';

// App State
export type DatasetTreeViewMode = 'default' | 'study_lock';

export interface AppState {
  // File navigation
  selectedFileId: string | null;
  datasetTreeViewMode: DatasetTreeViewMode;
  expandedFolders: Set<string>;
  preSearchExpandedFolders: Set<string> | null;
  sidebarSearchQuery: string;
  files: FileNode[];
  sidebarCollapsed: boolean;
  sidebarWidth: number;

  // Workspace
  activeTab: TabType;
  canvasContent: CanvasContent | null;

  // Chat
  messages: Message[];
  isProcessing: boolean;
  currentConversationId: string | null;
  currentProvider: string;
  conversations: Conversation[];
  conversationsLoading: boolean;
  historyDrawerOpen: boolean;
  capabilitiesDrawerOpen: boolean;
  auditDrawerOpen: boolean;

  // Analysis
  analysisStatus: AnalysisStatus;
  currentDataSource: string;

  // Upload
  uploadModalOpen: boolean;
  datasets: Dataset[];

  // Projects & Unassigned legacy pool
  currentProjectId: string | null;
  projects: Project[];
  projectTree: ProjectTree | null;
  unassignedDatasets: Dataset[];
  unassignedScripts: Script[];

  // Lineage
  selectedDatasetId: string | null;
  cohortDraftNavigation: { projectId: string; datasetId: string; draftId: string; fileId: string } | null;
  metadataData: DatasetMetadata | null;
  metadataLoading: boolean;

  // Scripts
  scripts: Script[];
  selectedScriptId: string | null;

  // Protocol & SAP References (`references/`, PIS-F15 / ICDE#15)
  references: ReferenceDocumentSummary[];
  selectedReferenceId: string | null;

  // File Preview
  selectedFilePreview: {
    datasetId: string;
    fileId: string;
    fileName: string;
    fileType: string;
  } | null;
  filePreviewData: FilePreview | null;
  filePreviewLoading: boolean;
}

// Action Types
export type AppAction =
  | { type: 'SELECT_FILE'; payload: string }
  | { type: 'SET_DATASET_TREE_VIEW_MODE'; payload: DatasetTreeViewMode }
  | { type: 'TOGGLE_FOLDER'; payload: string }
  | { type: 'SET_EXPANDED_FOLDERS'; payload: Set<string> }
  | { type: 'SET_SIDEBAR_SEARCH_QUERY'; payload: string }
  | { type: 'TOGGLE_SIDEBAR' }
  | { type: 'SET_SIDEBAR_WIDTH'; payload: number }
  | { type: 'SET_ACTIVE_TAB'; payload: TabType }
  | { type: 'SET_CANVAS_CONTENT'; payload: CanvasContent | null }
  | { type: 'ADD_MESSAGE'; payload: Message }
  | { type: 'UPDATE_LAST_MESSAGE'; payload: { content: string } }
  | { type: 'COMPLETE_LAST_MESSAGE' }
  | {
      type: 'SET_LAST_MESSAGE_EXECUTION_MODE';
      payload: { executionMode: ExecutionMode; degradedReason: string | null };
    }
  | {
      type: 'FAIL_LAST_MESSAGE';
      payload: {
        content: string;
        errorCode?: string;
        errorDetail: string;
        retryPayload: MessageRetryPayload;
      };
    }
  | { type: 'UPSERT_LAST_MESSAGE_TOOL_CALL'; payload: ToolCallItem }
  | { type: 'UPSERT_LAST_MESSAGE_APPROVAL'; payload: ApprovalItem }
  | {
      type: 'UPDATE_APPROVAL_STATUS';
      payload: {
        approval_id: string;
        status: ApprovalStatus;
        selected_option?: string;
      };
    }
  | { type: 'SET_PROCESSING'; payload: boolean }
  | { type: 'SET_CONVERSATION_ID'; payload: string | null }
  | { type: 'SET_PROVIDER'; payload: string }
  | { type: 'CLEAR_MESSAGES' }
  | { type: 'SET_CONVERSATIONS'; payload: Conversation[] }
  | { type: 'SET_CONVERSATIONS_LOADING'; payload: boolean }
  | { type: 'SET_HISTORY_DRAWER_OPEN'; payload: boolean }
  | { type: 'SET_CAPABILITIES_DRAWER_OPEN'; payload: boolean }
  | { type: 'SET_AUDIT_DRAWER_OPEN'; payload: boolean }
  | { type: 'RESTORE_CONVERSATION'; payload: { conversationId: string; messages: Message[] } }
  | { type: 'SET_ANALYSIS_STATUS'; payload: AnalysisStatus }
  | { type: 'SET_DATA_SOURCE'; payload: string }
  | { type: 'SET_UPLOAD_MODAL_OPEN'; payload: boolean }
  | { type: 'SET_DATASETS'; payload: Dataset[] }
  | { type: 'ADD_DATASET'; payload: Dataset }
  | { type: 'UPSERT_DATASET'; payload: Dataset }
  | { type: 'SET_CURRENT_PROJECT'; payload: string | null }
  | { type: 'RESET_PROJECT_WORKSPACE'; payload: string | null }
  | { type: 'SET_PROJECTS'; payload: Project[] }
  | { type: 'SET_PROJECT_TREE'; payload: ProjectTree | null }
  | { type: 'SET_UNASSIGNED_ASSETS'; payload: { datasets: Dataset[]; scripts: Script[] } }
  | { type: 'SET_SELECTED_DATASET'; payload: string | null }
  | { type: 'SET_COHORT_DRAFT_NAVIGATION'; payload: AppState['cohortDraftNavigation'] }
  | { type: 'SET_METADATA_DATA'; payload: DatasetMetadata | null }
  | { type: 'SET_METADATA_LOADING'; payload: boolean }
  | { type: 'SET_SCRIPTS'; payload: Script[] }
  | { type: 'SET_SELECTED_SCRIPT'; payload: string | null }
  | { type: 'SET_REFERENCES'; payload: ReferenceDocumentSummary[] }
  | { type: 'ADD_REFERENCE'; payload: ReferenceDocumentSummary }
  | { type: 'REMOVE_REFERENCE'; payload: string }
  | { type: 'SET_SELECTED_REFERENCE'; payload: string | null }
  | { type: 'SET_SELECTED_FILE_PREVIEW'; payload: { datasetId: string; fileId: string; fileName: string; fileType: string } | null }
  | { type: 'SET_FILE_PREVIEW_DATA'; payload: FilePreview | null }
  | { type: 'SET_FILE_PREVIEW_LOADING'; payload: boolean };

// Export Types
export type ExportFormat = 'word' | 'pdf';

// Project Types
export interface Project {
  id: string;
  name: string;
  description: string | null;
  is_verified_synthetic_lineage_demo?: boolean;
  dataset_count?: number;
  script_count?: number;
  conversation_count?: number;
  created_at: string;
  updated_at: string;
}

export interface ProjectCreate {
  name: string;
  description?: string;
}

export interface SeedSyntheticDemoResponse {
  status: 'seeded' | 'already_seeded';
  synthetic_badge: string;
  project: Project;
  raw_datasets: string[];
  derived_datasets: string[];
  scripts: string[];
  locked_paths_count: number;
}

export interface UnassignedAssets {
  dataset_count: number;
  script_count: number;
  datasets: Dataset[];
  scripts: Script[];
}

export interface DatasetSummary {
  id: string;
  name: string;
  type: string;
  file_count: number;
  created_at: string;
  study_name?: string | null;
  version_name?: string | null;
  crf_version?: string | null;
  patient_id_column?: string | null;
  is_stale?: boolean;
  stale_reason?: string | null;
  is_manual?: boolean;
}

export interface StudyVersion {
  name: string;
  datasets: DatasetSummary[];
}

export interface Study {
  name: string;
  versions: StudyVersion[];
}

export interface ProjectTree {
  project_id: string;
  project_name: string;
  studies: Study[];
}

// Dataset Types
export type DatasetType = 'RAW' | 'DERIVED';

export interface Dataset {
  id: string;
  name: string;
  description: string | null;
  type: DatasetType;
  file_count: number;
  total_size: number;
  row_count: number | null;
  column_count: number | null;
  column_labels?: Record<string, string | null>;
  parse_status?: 'pending' | 'parsed' | 'error' | null;
  parse_error?: string | null;
  files?: DatasetFile[];
  // Version lineage (time dimension)
  parent_dataset_id: string | null;
  crf_version: string | null;
  // Derivation lineage (logic dimension)
  source_dataset_id: string | null;
  script_id: string | null;
  // Patient identifier
  patient_id_column: string | null;
  // Stale state
  is_stale: boolean;
  stale_reason: string | null;
  // Manual upload flag (自建)
  is_manual: boolean;
  // Project and hierarchy
  project_id: string | null;
  study_name: string | null;
  version_name: string | null;
  upload_cleanup_token?: string | null;
  created_at: string;
  updated_at: string;
}

// Relationship types for dataset upload
export type RelationshipType = 'none' | 'version' | 'derived';

export interface LineageCycleStep {
  dataset_id: string;
  dataset_name: string;
}

export interface DatasetCatalogUpdateRequest {
  name?: string;
  description?: string | null;
  study_name?: string | null;
  version_name?: string | null;
  crf_version?: string | null;
  patient_id_column?: string | null;
  project_id?: string | null;
}

export interface SetRelationshipRequest {
  relationship_type: RelationshipType;
  parent_dataset_id?: string | null;
  source_dataset_id?: string | null;
  script_id?: string | null;
  version_name?: string;
  is_manual?: boolean;
  description?: string;
  project_id?: string | null;
}

export interface DatasetFile {
  id: string;
  file_name: string;
  original_name: string;
  file_type: string;
  file_size: number;
  row_count: number | null;
  column_count: number | null;
  column_labels?: Record<string, string | null>;
  parse_status: 'pending' | 'parsed' | 'error';
  parse_error: string | null;
  created_at: string;
}

export interface ColumnInfo {
  name: string;
  label?: string | null;
  data_type: 'numeric' | 'categorical' | 'date' | 'text';
  non_null_count: number;
  unique_count: number;
  sample_values: string[];
  key_sequence?: number | null;
}

export interface DatasetJSONMetadata {
  datasetJSONVersion: string;
  itemGroupOID: string;
  records: number;
  name: string;
  label: string;
  studyOID?: string | null;
  sourceSystem?: { name: string; version: string } | null;
}

export interface FilePreview {
  dataset_id?: string | null;
  file_id: string;
  file_name: string;
  file_type?: string | null;
  parse_status?: 'pending' | 'parsed' | 'error';
  parse_error?: string | null;
  row_count: number;
  total_rows?: number;
  column_count: number;
  total_columns?: number;
  offset?: number;
  limit?: number;
  has_more?: boolean;
  columns: ColumnInfo[];
  all_columns?: ColumnInfo[];
  metadata_only?: boolean;
  dataset_json_metadata?: DatasetJSONMetadata | null;
  column_labels?: Record<string, string | null>;
  rows?: Record<string, unknown>[];
  sample_rows: Record<string, unknown>[];
}

export interface DatasetPreviewQueryOptions {
  fileId?: string;
  offset?: number;
  limit?: number;
  columnFilter?: string;
  projectedColumns?: string[];
  metadataOnly?: boolean;
}

export interface DatasetRawDownloadResult {
  blob: Blob;
  filename: string;
  contentType: string;
}

// Clinical Variable Codebook Types (S2 / ICDE#17)
export type VariableDataType =
  | 'numeric'
  | 'categorical'
  | 'ordinal'
  | 'date'
  | 'text'
  | 'identifier';

export type ClinicalRole =
  | 'primary_key'
  | 'treatment_arm'
  | 'baseline_covariate'
  | 'endpoint'
  | 'censoring'
  | 'visit_time'
  | 'general';

export type CodebookExportFormat = 'json' | 'csv';

export interface NumericQuantiles {
  min: number;
  p25: number;
  median: number;
  p75: number;
  max: number;
}

export interface CategoryFrequency {
  value: string;
  label: string | null;
  count: number;
  rate: number;
  total_rate: number;
}

export interface DatasetVariableProfile {
  id: string;
  dataset_id: string;
  file_id: string;
  column_name: string;
  column_order: number;
  inferred_data_type: VariableDataType;
  effective_data_type: VariableDataType;
  is_type_overridden: boolean;
  label: string | null;
  unit: string | null;
  clinical_role: ClinicalRole;
  value_labels: Record<string, string> | null;
  missing_codes: string[];
  description: string | null;
  total_count: number;
  non_null_count: number;
  missing_count: number;
  null_missing_count: number;
  sentinel_missing_count: number;
  missing_rate: number;
  unique_count: number;
  unparseable_count: number;
  quantiles: NumericQuantiles | null;
  frequencies: CategoryFrequency[] | null;
  other_count: number;
}

export interface TabularFileOption {
  id: string;
  file_name: string;
  original_name: string;
  file_type: string;
  row_count: number | null;
  column_count: number | null;
}

export interface DatasetVariablesResponse {
  dataset_id: string;
  dataset_name: string;
  project_id: string;
  file_id: string;
  filename: string;
  row_count: number;
  column_count: number;
  patient_id_column: string | null;
  available_files: TabularFileOption[];
  governance_notice: string;
  variables: DatasetVariableProfile[];
}

export interface BaselineStatistic {
  group_value: string | null;
  n: number;
  valid_n: number;
  missing_n: number;
  missing_percent: number;
  mean: number | null;
  sd: number | null;
  median: number | null;
  q1: number | null;
  q3: number | null;
  min: number | null;
  max: number | null;
  categories: Array<{ value: string; label: string | null; n: number; percent: number }> | null;
}

export interface BaselinePreviewResponse {
  dataset_id: string;
  project_id: string;
  file_id: string;
  subject_key: string;
  group_column: string;
  total_n: number;
  groups: Array<{ value: string; label: string | null; n: number }>;
  variables: Array<{
    column_name: string;
    label: string | null;
    unit: string | null;
    data_type: string;
    statistics: BaselineStatistic[];
  }>;
  governance_notice: string;
}

export interface DatasetVariableUpdateItem {
  column_name: string;
  effective_data_type?: VariableDataType;
  label?: string | null;
  unit?: string | null;
  clinical_role?: ClinicalRole;
  value_labels?: Record<string, string> | null;
  missing_codes?: string[];
  description?: string | null;
}

// Structured Cohort Builder, Dual-Track CONSORT & Partial-Date Adjudication Types (PIS-F06 / ICDE#6)
export type CohortCriterionType = 'inclusion' | 'exclusion';
export type CohortCompositeLogic = 'AND' | 'OR';
export type CohortOperator =
  | 'eq'
  | 'neq'
  | 'gt'
  | 'gte'
  | 'lt'
  | 'lte'
  | 'between'
  | 'in'
  | 'not_in'
  | 'is_null'
  | 'not_null';
export type CohortAdjudicationDecision = 'pass_step' | 'exclude_at_step';

export interface CohortAtomicCondition {
  column_name: string;
  column_label?: string | null;
  effective_data_type: string;
  operator: CohortOperator;
  value?: unknown;
}

export interface CompiledCohortStep {
  step_id: string;
  step_order: number;
  criterion_type: CohortCriterionType;
  label: string;
  logic: CohortCompositeLogic;
  conditions: CohortAtomicCondition[];
  column_name?: string | null;
  operator?: CohortOperator | null;
  value?: unknown;
  step_signature_sha256: string;
}

export interface CohortCriterionInput {
  step_id?: string;
  criterion_type: CohortCriterionType;
  label?: string;
  logic?: CohortCompositeLogic;
  conditions?: Array<{
    column_name: string;
    operator: CohortOperator;
    value?: unknown;
  }>;
  column_name?: string;
  operator?: CohortOperator;
  value?: unknown;
}

export interface CohortSubjectDetailItem {
  subject_id: string;
  column_name?: string | null;
  raw_value?: string | null;
  column_values: Record<string, string | null>;
  adjudication_decision?: CohortAdjudicationDecision | null;
  adjudication_note?: string | null;
}

export interface CohortStepConsortResult {
  step_id: string;
  step_order: number;
  criterion_type: CohortCriterionType;
  label: string;
  logic: CohortCompositeLogic;
  conditions: CohortAtomicCondition[];
  column_name?: string | null;
  operator?: CohortOperator | null;
  value?: unknown;
  step_signature_sha256: string;

  n_in: number;
  n_out: number;
  rule_excluded_count: number;
  missing_excluded_count: number;
  partial_date_pending_count: number;
  partial_date_excluded_count: number;
  partial_date_passed_count: number;
  conservation_holds: boolean;

  n0: number;
  marginal_hit_count: number;
  marginal_pass_count: number;
  marginal_rule_excluded_count: number;
  marginal_missing_count: number;
  marginal_partial_date_count: number;

  rule_excluded_subjects: CohortSubjectDetailItem[];
  missing_subjects: CohortSubjectDetailItem[];
  partial_date_pending_subjects: CohortSubjectDetailItem[];
  partial_date_excluded_subjects: CohortSubjectDetailItem[];
  partial_date_passed_subjects: CohortSubjectDetailItem[];
}

export interface CohortConsortSummary {
  dataset_id: string;
  dataset_name: string;
  project_id: string;
  file_id: string;
  filename: string;
  subject_key: string;

  n0: number;
  n_final: number;
  total_rule_excluded_count: number;
  total_missing_excluded_count: number;
  total_pending_adjudication_count: number;
  total_partial_date_excluded_count: number;
  conservation_holds: boolean;
  confirm_ready: boolean;
  confirm_blocked_reason?: string | null;

  final_subject_ids: string[];
  steps: CohortStepConsortResult[];
  normalized_criteria: CompiledCohortStep[];
  governance_notice: string;
}

export interface CohortNLParseResponse {
  dataset_id: string;
  project_id: string;
  file_id: string;
  subject_key: string;
  prompt: string;
  criteria: CompiledCohortStep[];
  parser_mode: string;
  llm_used: boolean;
  degraded_notice?: string | null;
}

export interface CohortDateAdjudicationRecord {
  id: string;
  draft_id: string;
  project_id: string;
  step_id: string;
  step_signature_sha256: string;
  subject_id: string;
  column_name: string;
  raw_date_value: string;
  decision: CohortAdjudicationDecision;
  note?: string | null;
  is_active: boolean;
  adjudicated_at: string;
  updated_at: string;
}

export interface CohortDraftSummary {
  id: string;
  project_id: string;
  dataset_id: string;
  file_id: string;
  name: string;
  description?: string | null;
  subject_key: string;
  step_count: number;
  status: string;
  confirmed_dataset_id?: string | null;
  confirmed_script_id?: string | null;
  confirmed_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CohortDraftDetail {
  id: string;
  project_id: string;
  dataset_id: string;
  file_id: string;
  name: string;
  description?: string | null;
  subject_key: string;
  nl_prompt?: string | null;
  criteria: CompiledCohortStep[];
  status: string;
  confirmed_dataset_id?: string | null;
  confirmed_script_id?: string | null;
  confirmed_at?: string | null;
  created_at: string;
  updated_at: string;
  adjudications: CohortDateAdjudicationRecord[];
  consort: CohortConsortSummary;
}

export interface CohortDateAdjudicationInput {
  step_id: string;
  subject_id: string;
  raw_date_value?: string;
  column_name?: string;
  decision: CohortAdjudicationDecision;
  note?: string | null;
}

export interface CohortDraftStepDiffItem {
  step_index: number;
  v1_step?: CohortStepConsortResult | null;
  v2_step?: CohortStepConsortResult | null;
  delta_n_out?: number | null;
  delta_rule_excluded?: number | null;
  delta_missing_excluded?: number | null;
  delta_partial_pending?: number | null;
  delta_partial_excluded?: number | null;
  signature_changed: boolean;
}

export interface CohortDraftCompareResponse {
  project_id: string;
  dataset_id: string;
  file_id: string;
  subject_key: string;
  n0: number;
  v1_draft: CohortDraftSummary;
  v2_draft: CohortDraftSummary;
  v1_consort: CohortConsortSummary;
  v2_consort: CohortConsortSummary;
  delta_final_count: number;
  delta_pending_count: number;
  delta_rule_excluded_count: number;
  delta_missing_excluded_count: number;
  delta_partial_date_excluded_count: number;
  added_subject_ids: string[];
  removed_subject_ids: string[];
  common_subject_ids: string[];
  step_diffs: CohortDraftStepDiffItem[];
}

export interface CohortConfirmRequest {
  output_dataset_name?: string;
  script_name?: string;
  script_display_name?: string;
  description?: string;
}

export interface CohortConfirmResponse {
  draft: CohortDraftDetail;
  derived_dataset: Dataset;
  script: Script;
  lineage_relationship: string;
  reproducible_python_code: string;
}

// Script Types

// Parameter property for function parameters
export interface ParameterProperty {
  type: string;  // DataFrame, string, int, float, list, dict, etc.
  description: string;
  enum?: string[];  // For categorical parameters
  default?: unknown;
  items?: Record<string, unknown>;  // For array types
}

// JSON Schema format for function parameters (OpenAI-compatible)
export interface ParametersSchema {
  type: string;  // "object"
  properties: Record<string, ParameterProperty>;
  required: string[];
}

// Schema for function return value
export interface ReturnsSchema {
  type: string;  // DataFrame, dict, list, int, etc.
  description: string;
  properties?: Record<string, unknown>;
}

// Function definition within a script
export interface FunctionDefinition {
  name: string;
  description: string;
  is_main: boolean;
}

// Example of how to call the script
export interface ExampleCall {
  input: string;
  output: string;
  description?: string;
}

export interface Script {
  id: string;
  project_id: string | null;
  name: string;
  display_name: string;
  description: string;
  code: string;
  keywords: string[] | null;
  language: string;
  input_requirements: string | null;
  output_description: string | null;
  // Structured metadata for LLM tool calling
  parameters_schema: ParametersSchema | null;
  returns_schema: ReturnsSchema | null;
  functions: FunctionDefinition[] | null;
  use_cases: string[] | null;
  example_calls: ExampleCall[] | null;
  // Origin and stats
  created_by: 'user' | 'llm';
  created_from_prompt: string | null;
  usage_count: number;
  last_used_at: string | null;
  version: number;
  current_revision_number?: number;
  code_sha256?: string;
  parent_script_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScriptCreate {
  name: string;
  display_name: string;
  description: string;
  code: string;
  project_id?: string;
  keywords?: string[];
  language?: string;
  input_requirements?: string;
  output_description?: string;
  created_by?: 'user' | 'llm';
  created_from_prompt?: string;
  // Structured metadata for LLM tool calling
  parameters_schema?: ParametersSchema;
  returns_schema?: ReturnsSchema;
  functions?: FunctionDefinition[];
  use_cases?: string[];
  example_calls?: ExampleCall[];
}

export interface DeriveDatasetRequest {
  script_id: string;
  output_name: string;
}

// Metadata Types (Dataset relationships & multi-hop lineage graph)
export interface RelatedDataset {
  id: string;
  name: string;
  type: DatasetType;
  relationship: 'version_parent' | 'version_child' | 'derivation_source' | 'derived';
}

export type LineageEdgeRelationship = 'version_of' | 'derived_from';

export interface LineageGraphNode {
  id: string;
  name: string;
  type: DatasetType;
  version?: string | null;
  is_focused: boolean;
  is_stale?: boolean;
  stale_reason?: string | null;
  script_id?: string | null;
  script_name?: string | null;
  script_display_name?: string | null;
  row_count?: number | null;
  column_count?: number | null;
  hop_distance?: number | null;
}

export interface LineageGraphEdge {
  id: string;
  source_id: string;
  target_id: string;
  parent_name?: string | null;
  child_name?: string | null;
  relationship: LineageEdgeRelationship;
  script_id?: string | null;
  script_name?: string | null;
  script_display_name?: string | null;
  script_revision_number?: number | null;
  script_code_sha256?: string | null;
}

export interface ProjectLineageGraph {
  project_id: string;
  project_name: string;
  dataset_count: number;
  edge_count: number;
  nodes: LineageGraphNode[];
  edges: LineageGraphEdge[];
}

export interface SeedLineageDemoDatasetSummary {
  id: string;
  name: string;
  type: DatasetType;
  version?: string | null;
  row_count?: number | null;
  column_count?: number | null;
}

export interface SeedLineageDemoResponse {
  status: 'seeded' | 'already_seeded';
  project_id: string;
  project_name: string;
  description: string | null;
  dataset_count: number;
  script_count?: number;
  edge_count: number;
  focus_dataset_id: string;
  focus_dataset_name?: string;
  datasets: SeedLineageDemoDatasetSummary[];
}

export interface DatasetMetadata {
  dataset: {
    id: string;
    name: string;
    type: DatasetType;
  };
  ancestors: RelatedDataset[];
  descendants: RelatedDataset[];
  nodes?: LineageGraphNode[];
  edges?: LineageGraphEdge[];
}

// Legacy alias for backward compatibility
export type DatasetLineage = DatasetMetadata;
export type LineageNode = RelatedDataset;

// ============== Version Diff & Stale Re-derive Types (PIS-F05 / ICDE#5) ==============

export interface CellChangeItem {
  subject_id: string;
  column: string;
  column_label: string | null;
  old_value: unknown;
  new_value: unknown;
}

export interface DatasetDiffResponse {
  project_id: string;
  old_dataset_id: string;
  old_dataset_name: string;
  old_version_name: string | null;
  new_dataset_id: string;
  new_dataset_name: string;
  new_version_name: string | null;
  key_column: string;
  key_column_label: string | null;
  key_columns?: string[] | null;
  old_row_count: number;
  new_row_count: number;
  old_column_count: number;
  new_column_count: number;
  added_subjects: number;
  removed_subjects: number;
  modified_subjects: number;
  unchanged_subjects: number;
  added_columns: string[];
  removed_columns: string[];
  common_columns: string[];
  column_labels: Record<string, string | null>;
  per_column_change_counts: Record<string, number>;
  added_subject_ids: string[];
  removed_subject_ids: string[];
  modified_subject_ids: string[];
  subject_ids_truncated: boolean;
  cell_changes: CellChangeItem[];
  total_cell_changes: number;
  filtered_cell_changes: number;
  returned_cell_changes: number;
  truncated: boolean;
  offset: number;
  limit: number;
  elapsed_ms: number;
}

export interface DatasetDiffOptions {
  baseDatasetId?: string;
  keyColumn?: string;
  keyColumns?: string[];
  limit?: number;
  offset?: number;
  column?: string;
  columnFilter?: string;
  search?: string;
}

export interface ReDeriveDatasetOptions {
  sourceDatasetId?: string;
  cascadeUpstream?: boolean;
}

// ============== Chat Types ==============

// Mention reference for @ mentions in chat
export interface MentionRef {
  type: 'dataset' | 'file' | 'script' | 'reference';
  id: string;
  path: string;
  name?: string;
  metadata?: Record<string, unknown>;
}

// Mentionable item returned from API
export interface MentionableItem {
  type: 'dataset' | 'file' | 'script' | 'reference';
  id: string;
  name: string;
  path: string;
  metadata?: {
    row_count?: number;
    column_count?: number;
    study_name?: string;
    version_name?: string;
    file_type?: string;
    description?: string;
    language?: string;
    title?: string;
    page_count?: number | null;
    section_count?: number;
    has_text_layer?: boolean;
    parse_status?: ReferenceParseStatus;
  };
}

export interface MentionableDatasetRaw {
  id: string;
  name: string;
  path: string;
  row_count?: number;
  column_count?: number;
  study_name?: string;
  version_name?: string;
}

export interface MentionableFileRaw {
  id: string;
  name: string;
  path: string;
  row_count?: number;
  column_count?: number;
  file_type?: string;
}

export interface MentionableScriptRaw {
  id: string;
  name: string;
  display_name?: string;
  path: string;
  description?: string;
  language?: string;
}

export interface MentionableReferenceRaw {
  id: string;
  name: string;
  title?: string;
  path: string;
  file_type?: ReferenceFileType;
  page_count?: number | null;
  section_count?: number;
  has_text_layer?: boolean;
  parse_status?: ReferenceParseStatus;
}

export interface MentionablesResponse {
  datasets: MentionableDatasetRaw[];
  files: MentionableFileRaw[];
  scripts: MentionableScriptRaw[];
  references?: MentionableReferenceRaw[];
}

// Chat request sent to API
export interface ChatRequest {
  message: string;
  mentions?: MentionRef[];
  conversation_id?: string;
  provider?: string;
  project_id?: string;
  stream?: boolean;
  mode?: 'chat' | 'harness';
}

// Chat response from API (non-streaming)
export interface ChatResponse {
  message: string;
  conversation_id: string;
  message_id: string;
  provider: string;
  model?: string;
  usage?: {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
  };
}

// Stream chunk from SSE (supports both standard chat and structured HarnessEvent frames)
export interface StreamChunk {
  type:
    | 'execution_mode'
    | 'content'
    | 'text_delta'
    | 'tool_call'
    | 'approval_required'
    | 'workspace_event'
    | 'done'
    | 'error';
  execution_mode?: ExecutionMode;
  degraded_reason?: string | null;
  content?: string;
  delta?: string;
  conversation_id?: string;
  message_id?: string;
  error?: string;
  code?: string;

  // tool_call fields
  call_id?: string;
  tool_name?: string;
  status?: string;
  summary?: string;
  arguments?: Record<string, unknown>;
  output?: unknown;
  duration_ms?: number;

  // approval_required fields
  approval_id?: string;
  action?: string;
  title?: string;
  options?: string[];

  // workspace_event fields
  event_name?: WorkspaceEventName;
  dataset_id?: string;
  script_id?: string;
  payload?: Record<string, unknown>;
}

// Conversation summary
export interface Conversation {
  id: string;
  title?: string;
  project_id?: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

// Conversation with messages
export interface ConversationWithMessages extends Conversation {
  messages: ChatMessage[];
  tool_events?: PersistedToolEventSummary[];
  approvals?: PersistedApprovalSummary[];
}

// Individual chat message from API
export interface ChatMessage {
  id: string;
  conversation_id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  mentions?: MentionRef[];
  provider?: string;
  model?: string;
  tokens_used?: number;
  status: string;
  error_code?: string | null;
  error_message?: string;
  execution_mode?: ExecutionMode | null;
  degraded_reason?: string | null;
  created_at: string;
  tool_events?: PersistedToolEventSummary[];
  approvals?: PersistedApprovalSummary[];
  turn_audit?: ChatTurnAuditSummary | null;
}

// ============== LLM Settings Types ==============

// Provider configuration
export interface ProviderConfig {
  provider: string;
  display_name: string;
  api_key?: string;
  api_key_set: boolean;
  api_base_url?: string;
  model: string;
  enabled: boolean;
  is_default: boolean;
  available_models: string[];
}

// LLM settings response
export interface LLMSettings {
  default_provider?: string;
  providers: ProviderConfig[];
}

// Update for a single provider
export interface LLMSettingUpdate {
  api_key?: string;
  api_base_url?: string;
  model?: string;
  enabled?: boolean;
  is_default?: boolean;
}

// Update for all LLM settings
export interface LLMSettingsUpdate {
  default_provider?: string;
  providers: Record<string, LLMSettingUpdate>;
}

// API key validation result
export interface ApiKeyValidation {
  provider: string;
  valid: boolean;
  message: string;
  base_url?: string | null;
  model?: string | null;
  debug?: {
    masked_key: string;
    base_url?: string | null;
    model?: string | null;
  };
  error_type?: string;
  error_detail?: string;
}

// ============== Immutable Script Revisions, Myers Diff & Manifest Export (PIS-F18) ==============

export type ScriptRevisionChangeKind = 'initial' | 'edit' | 'rollback';
export type ScriptDiffLineTag = 'equal' | 'insert' | 'delete';
export type ScriptDiffLineEnding = 'lf' | 'crlf' | 'cr' | 'none';

export interface LockedDerivedDatasetRef {
  dataset_id: string;
  dataset_name: string;
  lineage_id: string;
  locked_at: string;
}

export interface ScriptRevisionSummary {
  id: string;
  script_id: string;
  project_id: string | null;
  revision_number: number;
  code_sha256: string;
  line_count: number;
  byte_length: number;
  change_kind: ScriptRevisionChangeKind;
  source_revision_number: number | null;
  is_current: boolean;
  locked_datasets: LockedDerivedDatasetRef[];
  created_at: string;
}

export interface ScriptRevisionDetail extends ScriptRevisionSummary {
  code: string;
}

export interface ScriptDiffLineItem {
  tag: ScriptDiffLineTag;
  old_line_no: number | null;
  new_line_no: number | null;
  content: string;
  line_ending?: ScriptDiffLineEnding;
}

export interface ScriptRevisionDiffResponse {
  script_id: string;
  project_id: string;
  from_revision: number;
  to_revision: number;
  from_sha256: string;
  to_sha256: string;
  added_lines: number;
  removed_lines: number;
  unchanged_lines: number;
  eof_newline_changed?: boolean;
  lines: ScriptDiffLineItem[];
}

export interface ScriptRollbackResponse {
  script: Script;
  revision: ScriptRevisionDetail;
  revision_number: number;
  code_sha256: string;
  change_kind: 'rollback';
  source_revision_number: number;
}

export interface LineageManifestExportResult {
  content: string;
  filename: string;
  contentType: string;
}

// ============== Session Persistence & Local Audit Log Types (PIS-F14 / ICDE#14) ==============

export interface AuditArtifactRefs {
  dataset_ids: string[];
  script_ids: string[];
}

export interface PersistedToolEventSummary {
  sequence_no: number;
  call_id: string;
  tool_name: string;
  status: 'running' | 'completed' | 'failed';
  summary: string;
  arguments?: Record<string, unknown> | null;
  output_summary?: string | null;
  duration_ms?: number | null;
  artifact_id?: string | null;
  artifact_type?: 'dataset' | 'script' | null;
  truncated: boolean;
  original_bytes: number;
  created_at: string;
  resolved_at?: string | null;
}

export interface PersistedApprovalSummary {
  sequence_no: number;
  approval_id: string;
  action: string;
  title: string;
  summary: string;
  options: string[];
  status: ApprovalStatus;
  selected_option?: string | null;
  comment?: string | null;
  truncated: boolean;
  original_bytes: number;
  created_at: string;
  resolved_at?: string | null;
}

export interface ChatTurnAuditSummary {
  turn_audit_id: string;
  turn_index: number;
  model_name: string;
  execution_mode: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  token_source: 'provider' | 'estimated';
  turn_latency_ms: number;
  status: 'completed' | 'error' | 'awaiting_approval';
  artifacts: AuditArtifactRefs;
  payload_truncated: boolean;
}

export type ChatTurnEventType = 'tool_call' | 'approval' | 'error';

export type ChatTurnEventStatus =
  | 'running'
  | 'completed'
  | 'failed'
  | 'pending'
  | 'approved'
  | 'rejected';

export interface ChatTurnEventRecord {
  id: string;
  turn_audit_id: string;
  assistant_message_id?: string | null;
  sequence_no: number;
  event_type: ChatTurnEventType;
  tool_call_id?: string | null;
  approval_request_id?: string | null;
  tool_name: string;
  status: ChatTurnEventStatus;
  input_summary_json?: string | null;
  output_summary_text?: string | null;
  duration_ms?: number | null;
  artifact_id?: string | null;
  artifact_type?: 'dataset' | 'script' | null;
  truncated: boolean;
  original_bytes: number;
  created_at: string;
  resolved_at?: string | null;
}

export interface ChatTurnAuditRecord {
  id: string;
  project_id: string;
  conversation_id: string;
  user_message_id?: string | null;
  assistant_message_id?: string | null;
  turn_index: number;
  model_name: strOrString;
  execution_mode: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  token_source: 'provider' | 'estimated';
  turn_latency_ms: number;
  status: 'completed' | 'error' | 'awaiting_approval';
  artifacts: AuditArtifactRefs;
  error_code?: string | null;
  error_summary?: string | null;
  payload_truncated: boolean;
  created_at: string;
  completed_at?: string | null;
  events: ChatTurnEventRecord[];
}

type strOrString = string;

export interface SessionAuditAggregate {
  total_turns: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  total_latency_ms: number;
  average_latency_ms: number;
  tool_call_count: number;
  approval_count: number;
  truncated_event_count: number;
}

export interface SessionAuditResponse {
  conversation_id: string;
  project_id: string;
  conversation_title?: string | null;
  summary: SessionAuditAggregate;
  turns: ChatTurnAuditRecord[];
}

export interface SessionAuditExportDownload {
  content: string;
  filename: string;
  contentType: string;
}

// ============== Protocol & SAP References & Pure Local BM25 Types (PIS-F15 / ICDE#15) ==============

export type ReferenceFileType = 'md' | 'txt' | 'pdf' | 'docx' | 'json';
export type ReferenceParseStatus = 'parsed' | 'no_text_layer' | 'error';

export interface ReferenceDocumentSummary {
  id: string;
  project_id: string;
  filename: string;
  title: string;
  file_type: ReferenceFileType;
  file_size: number;
  sha256: string;
  page_count: number | null;
  section_count: number;
  char_count: number;
  has_text_layer: boolean;
  parse_status: ReferenceParseStatus;
  parse_warning?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ReferenceTocItem {
  section_id: string;
  section_index: number;
  heading_level: number;
  section_number?: string | null;
  heading_title: string;
  section_path: string;
  page_start?: number | null;
  page_end?: number | null;
  char_count: number;
}

export interface ReferenceSectionItem {
  id: string;
  reference_id: string;
  project_id: string;
  section_index: number;
  heading_level: number;
  section_number?: string | null;
  heading_title: string;
  section_path: string;
  page_start?: number | null;
  page_end?: number | null;
  content: string;
  char_count: number;
}

export interface ReferenceDocumentDetail extends ReferenceDocumentSummary {
  toc: ReferenceTocItem[];
  sections: ReferenceSectionItem[];
}

export interface ReferenceSearchHit {
  section_id: string;
  reference_id: string;
  filename: string;
  document_title: string;
  section_index: number;
  heading_level: number;
  section_number?: string | null;
  heading_title: string;
  section_path: string;
  page_start?: number | null;
  page_end?: number | null;
  score: number;
  excerpt: string;
  char_count: number;
}

export interface ReferenceSearchResponse {
  project_id: string;
  query: string;
  reference_id?: string | null;
  top_k: number;
  max_total_chars: number;
  total_chars_returned: number;
  hit_count: number;
  hits: ReferenceSearchHit[];
  degraded_references: string[];
  warning?: string | null;
}

// ============== CDISC USDM v4.0 Digital Protocol Types (PIS-C30 / ICDE#58) ==============

export type UsdmSectionName =
  | 'arms'
  | 'epochs'
  | 'encounters'
  | 'eligibility_criteria'
  | 'endpoints'
  | 'estimands';

export type UsdmDiffStatus = 'added' | 'removed' | 'modified' | 'unchanged';
export type UsdmEligibilityCategory = 'inclusion' | 'exclusion' | 'other';

export interface UsdmStudyMetadata {
  usdm_version: string;
  study_id?: string | null;
  study_name: string;
  study_label?: string | null;
  study_description?: string | null;
  version_identifier?: string | null;
  rationale?: string | null;
  system_name?: string | null;
  system_version?: string | null;
  study_design_count: number;
}

export interface UsdmArmItem {
  key: string;
  id?: string | null;
  identifier?: string | null;
  name: string;
  label?: string | null;
  description?: string | null;
  arm_type?: string | null;
  data_origin_type?: string | null;
  design_name?: string | null;
}

export interface UsdmEpochItem {
  key: string;
  id?: string | null;
  identifier?: string | null;
  name: string;
  label?: string | null;
  description?: string | null;
  epoch_type?: string | null;
  sequence_order?: number | null;
  design_name?: string | null;
}

export interface UsdmEncounterItem {
  key: string;
  id?: string | null;
  identifier?: string | null;
  name: string;
  label?: string | null;
  description?: string | null;
  encounter_type?: string | null;
  epoch_name?: string | null;
  timing_value?: string | null;
  window_before?: string | null;
  window_after?: string | null;
  window_label?: string | null;
  activities: string[];
  design_name?: string | null;
}

export interface UsdmEligibilityCriterionItem {
  key: string;
  id?: string | null;
  identifier?: string | null;
  name: string;
  label?: string | null;
  category: UsdmEligibilityCategory;
  category_label?: string | null;
  text: string;
  design_name?: string | null;
}

export interface UsdmEndpointItem {
  key: string;
  id?: string | null;
  identifier?: string | null;
  name: string;
  label?: string | null;
  description?: string | null;
  purpose?: string | null;
  level?: string | null;
  objective_name?: string | null;
  design_name?: string | null;
}

export interface UsdmIntercurrentEventItem {
  id?: string | null;
  name: string;
  text?: string | null;
  strategy?: string | null;
}

export interface UsdmEstimandItem {
  key: string;
  id?: string | null;
  identifier?: string | null;
  name: string;
  label?: string | null;
  description?: string | null;
  population_summary?: string | null;
  treatment?: string | null;
  variable_of_interest?: string | null;
  summary_measure?: string | null;
  intercurrent_events: UsdmIntercurrentEventItem[];
  design_name?: string | null;
}

export interface UsdmProtocolStructureResponse {
  schema_version: 'icde.usdm.v1';
  reference_id: string;
  project_id: string;
  filename: string;
  sha256: string;
  file_size: number;
  usdm_version: string;
  study: UsdmStudyMetadata;
  arms: UsdmArmItem[];
  epochs: UsdmEpochItem[];
  encounters: UsdmEncounterItem[];
  eligibility_criteria: UsdmEligibilityCriterionItem[];
  endpoints: UsdmEndpointItem[];
  estimands: UsdmEstimandItem[];
  missing_optional_sections: UsdmSectionName[];
  warnings: string[];
  read_only_notice: string;
}

export interface UsdmFieldChange {
  field: string;
  path: string;
  base_value?: unknown;
  target_value?: unknown;
}

export interface UsdmDiffItem {
  section: UsdmSectionName;
  key: string;
  display_name: string;
  status: UsdmDiffStatus;
  base_item?: Record<string, unknown> | null;
  target_item?: Record<string, unknown> | null;
  field_changes: UsdmFieldChange[];
}

export interface UsdmSectionDiffSummary {
  section: UsdmSectionName;
  added: number;
  removed: number;
  modified: number;
  unchanged: number;
  total: number;
  items: UsdmDiffItem[];
}

export interface UsdmDiffCounts {
  added: number;
  removed: number;
  modified: number;
  unchanged: number;
}

export interface UsdmProtocolDiffResponse {
  schema_version: 'icde.usdm_diff.v1';
  project_id: string;
  base_reference_id: string;
  base_filename: string;
  base_sha256: string;
  base_usdm_version: string;
  target_reference_id: string;
  target_filename: string;
  target_sha256: string;
  target_usdm_version: string;
  counts: UsdmDiffCounts;
  sections: Record<UsdmSectionName, UsdmSectionDiffSummary>;
  warnings: string[];
  read_only_notice: string;
}
