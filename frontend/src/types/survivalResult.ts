export type SurvivalStatus = 'ok' | 'not_estimable';
export type MedianStatus = 'reached' | 'not_reached';
export type CovariateKind = 'numeric' | 'categorical';

export interface SurvivalCovariateSpec {
  column_name: string;
  kind: CovariateKind;
  reference_level?: string | null;
}

export interface SurvivalRequestV1 {
  project_id: string;
  dataset_id: string;
  file_id: string;
  cohort_draft_id?: string | null;
  analysis_population: string;
  endpoint_name: string;
  time_origin: string;
  time_unit: string;
  observation_cutoff: string;
  subject_id_column: string;
  arm_column: string;
  reference_arm: string;
  comparison_arm: string;
  time_column: string;
  status_column: string;
  event_code: string;
  censor_code: string;
  zero_time_valid: boolean;
  covariates: SurvivalCovariateSpec[];
  risk_table_times?: number[] | null;
}

export interface SurvivalSource {
  project_id: string;
  dataset_id: string;
  file_id: string;
  raw_sha256: string;
  codebook_revision: string;
  cohort_id: string | null;
  analysis_set_digest: string;
  endpoint_config_digest: string;
  model_set_digest: string | null;
}

export interface SurvivalConfiguration {
  analysis_population: string;
  endpoint_name: string;
  time_origin: string;
  time_unit: string;
  observation_cutoff: string;
  subject_id_column: string;
  arm_column: string;
  reference_arm: string;
  comparison_arm: string;
  time_column: string;
  status_column: string;
  event_code: string;
  censor_code: string;
  zero_time_valid: boolean;
  covariates: SurvivalCovariateSpec[];
  risk_table_times: number[];
  missing_policy: string;
  km_ci_method: 'greenwood_log_log_95';
  median_plateau_rule: 'midpoint';
  logrank_method: 'two_sided_unweighted_rho0';
  cox_ties_method: 'efron';
  cox_ci_method: 'wald_95';
  ph_method: 'cox_zph_rank_efron_score';
  ph_alpha: number;
}

export interface SurvivalCurvePoint {
  time: number;
  n_at_risk: number;
  n_events: number;
  n_censored: number;
  n_at_risk_after: number;
  survival: number;
  se: number;
  ci_lower: number;
  ci_upper: number;
}

export interface SurvivalMedianEstimate {
  metric_id: string;
  value: number | null;
  ci_lower: number | null;
  ci_upper: number | null;
  status: MedianStatus;
  ci_lower_status: MedianStatus;
  ci_upper_status: MedianStatus;
}

export interface SurvivalArmSummary {
  arm: string;
  label: string | null;
  role: 'reference' | 'comparison';
  n: number;
  events: number;
  censored: number;
  median: SurvivalMedianEstimate;
  curve: SurvivalCurvePoint[];
}

export interface SurvivalRiskEntry {
  time: number;
  n_at_risk: number;
  n_at_risk_after: number;
  n_events_at_time: number;
  n_censored_at_time: number;
  cumulative_events: number;
  cumulative_censored: number;
  interval_events: number;
  interval_censored: number;
}

export interface SurvivalArmRiskRow {
  arm: string;
  label: string | null;
  role: 'reference' | 'comparison';
  entries: SurvivalRiskEntry[];
}

export interface SurvivalRiskTable {
  times: number[];
  arms: SurvivalArmRiskRow[];
}

export interface SurvivalLogRankResult {
  metric_id: string;
  status: SurvivalStatus;
  reason: string | null;
  method: 'two_sided_unweighted_rho0';
  df: number;
  chi2: number | null;
  p_value: number | null;
  o_minus_e_comparison: number | null;
  variance: number | null;
  observed_events: Record<string, number>;
  expected_events: Record<string, number>;
}

export interface SurvivalCoxCoefficient {
  metric_id: string;
  term: string;
  coefficient: string;
  label: string;
  is_arm_effect: boolean;
  reference_level: string | null;
  comparison_level: string | null;
  beta: number | null;
  se: number | null;
  hr: number | null;
  ci_lower: number | null;
  ci_upper: number | null;
  z_value: number | null;
  p_value: number | null;
  status: SurvivalStatus;
  reason: string | null;
}

export interface SurvivalCoxResult {
  status: SurvivalStatus;
  reason: string | null;
  ties_method: 'efron';
  ci_method: 'wald_95';
  analysis_set_n: number;
  model_set_n: number;
  missing_covariate_count: number;
  missing_covariate_columns: string[];
  events_in_model: number;
  max_abs_gradient: number | null;
  iterations: number | null;
  coefficients: SurvivalCoxCoefficient[];
}

export interface SurvivalPhTestRow {
  metric_id: string;
  scope: 'coefficient' | 'term' | 'global';
  term: string;
  coefficient: string | null;
  label: string;
  df: number;
  chi2: number | null;
  p_value: number | null;
  warning: boolean;
  status: SurvivalStatus;
  reason: string | null;
}

export interface SurvivalPhTestResult {
  status: SurvivalStatus;
  reason: string | null;
  transform: 'rank';
  method: 'cox_zph_rank_efron_score';
  alpha: number;
  warning: boolean;
  warning_message: string | null;
  rmst_auto_switch: false;
  coefficients: SurvivalPhTestRow[];
  terms: SurvivalPhTestRow[];
  global_test: SurvivalPhTestRow;
}

export interface SurvivalMetricSummary {
  metric_id: string;
  category: 'km_median' | 'logrank' | 'cox' | 'ph_test';
  value: number | null;
  status: 'ok' | 'not_estimable' | 'reached' | 'not_reached';
  reason: string | null;
  method: string | null;
}

export interface SurvivalResultV1 {
  schema_version: 'icde.analysis-result.v1';
  kind: 'survival';
  method_spec_version: 'f09-r1-frozen';
  result_id: string;
  source: SurvivalSource;
  configuration: SurvivalConfiguration;
  subject_key: string;
  total_n: number;
  total_events: number;
  total_censored: number;
  arms: SurvivalArmSummary[];
  risk_table: SurvivalRiskTable;
  logrank: SurvivalLogRankResult;
  cox: SurvivalCoxResult;
  ph_test: SurvivalPhTestResult;
  metrics: SurvivalMetricSummary[];
  engine: Record<string, string>;
  governance_notice: string;
}

export type SurvivalPaletteId = 'swiss_red' | 'clinical_blue' | 'high_contrast';

export interface SurvivalChartStyle {
  title: string;
  palette: SurvivalPaletteId;
  referenceLegend: string;
  comparisonLegend: string;
  legendPosition: 'top-right' | 'bottom-left';
  showCiBand: boolean;
  showCensorTicks: boolean;
  showMedianLines: boolean;
  showGrid: boolean;
}
