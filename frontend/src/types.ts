export type RiskLevel = "high" | "medium" | "low" | "pass";

export interface HealthStatus {
  status: string;
  version: string;
  llm_configured: boolean;
  llm_model: string | null;
  llm_base_url: string | null;
  feishu_configured: boolean;
  feishu_table_ready: boolean;
  feishu_webhook_configured?: boolean;
  manual_seconds_per_node: number;
}

export interface AuditRulesConfig {
  glossary: Record<string, string>;
  max_button_chars: number;
  require_recovery_hint: boolean;
  check_mixed_spacing: boolean;
  custom_prompt_notes: string;
}

export interface RunMetrics {
  total_nodes: number;
  first_pass_valid_count: number;
  repaired_on_retry_count: number;
  failed_validation_count: number;
  first_pass_rate: number;
  final_pass_rate: number;
  retry_attempts_total: number;
  high_risk_count: number;
  medium_risk_count: number;
  low_risk_count: number;
  pass_count: number;
  wall_time_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_manual_seconds: number;
  time_saved_seconds: number;
  speedup_factor: number;
}

export interface ValidationAttemptLog {
  batch_index: number;
  attempt: number;
  status: "passed" | "failed_retry" | "failed_final";
  errors: string[];
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
}

export interface AuditedNodeRecord {
  node_key: string;
  node_id: string;
  page_name: string;
  frame_name: string;
  layer_path: string;
  original_text: string;
  category: string;
  risk_level: RiskLevel;
  issue_codes: string[];
  normalized_zh: string;
  en_translation: string;
  suggestion: string;
  confidence: number;
  validation_status: "first_pass" | "repaired_on_retry" | "fallback_rule" | "failed_validation";
  validation_notes: string[];
  applied_to_figma?: boolean;
}

export interface FeishuSyncResult {
  run_id: string;
  mode: "live" | "dry_run";
  table_id: string;
  existing_matched: number;
  created_count: number;
  updated_count: number;
  skipped_count: number;
  synced_at: string;
  sample_payload: Record<string, unknown>[];
  error?: string | null;
}

export interface FeishuPulledRecord {
  record_id: string;
  node_key: string;
  node_id: string;
  page_name: string;
  frame_name: string;
  original_text: string;
  normalized_zh: string;
  human_final_zh: string;
  approved_zh: string;
  has_human_override: boolean;
  en_translation: string;
  risk_level: string;
  applied_to_figma: boolean;
  updated_at: string;
}

export interface FeishuPullResponse {
  live: boolean;
  table_id?: string;
  total: number;
  human_overrides: number;
  records: FeishuPulledRecord[];
  message?: string;
}

export interface FeishuNotifyResponse {
  ok: boolean;
  mode: "live" | "dry_run";
  message: string;
  card_payload: {
    msg_type: string;
    card: {
      header: { template: string; title: { content: string } };
      elements: Array<Record<string, unknown>>;
    };
  };
}

export interface RunSummary {
  run_id: string;
  project_name: string;
  source: string;
  execution_mode: "live" | "demo";
  model_used: string;
  created_at: string;
  metrics: RunMetrics;
  last_feishu_sync: FeishuSyncResult | null;
}

export interface DashboardSummaryResponse {
  local: {
    total_runs: number;
    live_runs: number;
    synced_live_runs: number;
    total_nodes_processed: number;
    total_time_saved_minutes: number;
    avg_first_pass_rate: number;
    avg_final_pass_rate: number;
  };
  config: HealthStatus;
}

export interface FeishuSummaryResponse {
  live: boolean;
  table_id?: string;
  total_records: number;
  by_risk: Record<string, number>;
  by_page: Record<string, number>;
  message?: string;
}

export interface RunDetail extends RunSummary {
  attempt_logs: ValidationAttemptLog[];
  items: AuditedNodeRecord[];
}
