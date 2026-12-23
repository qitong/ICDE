export type Table1Method = 'welch_t' | 'mann_whitney_u' | 'fisher_2x2' | 'pearson_chi2';
export type Table1Status = 'ok' | 'suppressed' | 'not_estimable' | 'not_estimable_sparse_table' |
  'not_estimable_single_arm' | 'deferred_multiarm' | 'deferred_multicategory_smd' | 'not_requested';

export interface Table1VariableOption {
  column_name: string;
  show_smd?: boolean | null;
  positive_level?: string | null;
  p_enabled: boolean;
  p_method: Table1Method | null;
  method_confirmed: boolean;
}

export interface Table1Request {
  project_id: string;
  dataset_id: string;
  file_id: string;
  study_design: 'RCT' | 'RWS';
  group_column: string;
  variables: Table1VariableOption[];
}

export interface Table1Group { value: string; label: string | null; n: number }
export interface Table1Category { value: string; label: string | null; n: number; percent: number }
export interface Table1Statistic {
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
  categories: Table1Category[] | null;
}
export interface Table1Metric {
  metric_id: string;
  value: number | null;
  status: Table1Status;
  reason: string | null;
  method: string | null;
  valid_n: Record<string, number>;
  positive_level: string | null;
}
export interface Table1Variable {
  column_name: string;
  label: string | null;
  unit: string | null;
  data_type: string;
  statistics: Table1Statistic[];
  available_p_methods: Table1Method[];
  expected_counts: number[][] | null;
  smd: Table1Metric;
  p: Table1Metric;
}
export interface Table1ResultV1 {
  schema_version: 'icde.analysis-result.v1';
  kind: 'table1';
  method_spec_version: 'f08-r1-candidate';
  result_id: string;
  source: {
    project_id: string; dataset_id: string; file_id: string;
    raw_sha256: string; codebook_revision: string; analysis_set_digest: string;
  };
  configuration: {
    study_design: 'RCT' | 'RWS'; group_column: string; group_order: string[];
    missing_policy: string; display_policy: string;
    confirmed_methods: Record<string, string>; variable_options: Table1VariableOption[];
  };
  subject_key: string;
  total_n: number;
  groups: Table1Group[];
  variables: Table1Variable[];
  metrics: Table1Metric[];
  engine: Record<string, string>;
  governance_notice: string;
}
