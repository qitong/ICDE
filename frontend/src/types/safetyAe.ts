export type SafetyAeMode = 'A' | 'B';
export type SafetyAeSubset = 'All' | 'Grade>=3' | 'SAE';

export interface SafetyAeRequest {
  adsl_file_id: string;
  adae_dataset_id: string;
  adae_file_id: string;
  adsl_subject: string;
  adae_subject: string;
  arm: string;
  soc: string;
  pt: string;
  grade: string;
  teae_flag: string;
  teae_true_values: string[];
  sae_flag: string;
  sae_true_values: string[];
  eair_mode: SafetyAeMode;
  exposure?: string;
  start?: string;
  censor?: string;
  onset?: string;
}

interface SafetyAeInterval {
  lower: number;
  upper: number;
}

interface SafetyAeArm {
  N: number;
  n: number;
  E: number;
  percent: number;
  subject_max_grade_counts: Record<string, number>;
  risk_days_B: number | null;
  denominator_py: number;
  eair: {
    status: 'estimable' | 'not_estimable';
    reason: 'non_positive_exposure' | null;
    rate_per_100_py: number | null;
    lower: number | null;
    upper: number | null;
  };
}

export interface SafetyAeRow {
  subset: SafetyAeSubset;
  level: 'Overall' | 'SOC' | 'PT';
  SOC: string;
  PT: string;
  arms: Record<string, SafetyAeArm>;
  comparison: {
    status: 'estimable' | 'not_estimable';
    reason: 'requires_two_arms' | null;
    direction: string | null;
    risk_difference: (SafetyAeInterval & { risk_difference: number; method: string }) | null;
    fisher_two_sided_p: number | null;
  };
}

interface SafetyAeSource {
  dataset_id: string;
  file_id: string;
  raw_sha256: string;
  mapped_codebook_digest: string;
}

export interface SafetyAeSummary {
  schema_version: 'icde.safety-ae-summary.v1';
  result_id: string;
  project_id: string;
  sources: { adsl: SafetyAeSource; adae: SafetyAeSource };
  configuration: SafetyAeRequest;
  arm_order: string[];
  mode: SafetyAeMode;
  denominator_label: string;
  method: Record<string, string | number>;
  rows: SafetyAeRow[];
}
