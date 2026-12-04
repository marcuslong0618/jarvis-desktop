/**
 * Typed mirror of the daemon's frozen contract (`/api/v1/*`).
 * Keep this file in sync with the daemon's API modules (`daemon/app/api/*`) — it is the single
 * source of truth the pages compile against.
 */

export type Json = Record<string, unknown>;

export interface DetectedApp {
  name: string;
  label: string;
  available: boolean;
  version: string | null;
  status: string;
}

export interface Health {
  status: string;
  version: string;
  platform: string;
  node_id: string;
  device_name: string;
  jme_connected: boolean;
  cc_switch_available: boolean;
  detected_apps: DetectedApp[];
  listen: { host: string; port: number };
}

export interface WorkspaceSetting {
  id: string;
  name: string;
  path: string;
  default_agent: string;
}

export interface Settings {
  device_name: string;
  node_id: string;
  listen_host: string;
  listen_port: number;
  jme_base_url: string;
  jme_token_masked: string;
  linux_hub_url: string;
  allowed_workspaces: WorkspaceSetting[];
  budget_daily_usd: number;
  budget_monthly_usd: number;
  usd_to_cny_rate: number;
  cc_switch_db_path: string;
  desktop_home: string;
}

export interface MemoryItem {
  id: string;
  memory_type: string;
  content: string;
  summary: string | null;
  importance: number;
  confidence: number;
  status: string;
  source_id: string | null;
  created_at: string;
  updated_at: string;
  accessed_at: string | null;
  expires_at: string | null;
  metadata: Json | null;
  forgotten_at: string | null;
  forget_reason: string | null;
  merged_into: string | null;
}

export interface MemoryStatus {
  connected: boolean;
  reason: string | null;
  target_url: string;
  upstream?: Json;
  stats: { total_memories?: number; listing_error?: string };
}

export interface MemoryList {
  connected: boolean;
  reason: string | null;
  target_url: string;
  items: MemoryItem[];
  limit: number;
  offset: number;
  total: number;
  page: number;
  page_size: number;
  query: string;
}

export interface CostTotals {
  request_count: number;
  success_count: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  total_cost_usd: number;
  total_cost_cny: number;
}

export interface CostTrendPoint {
  date: string;
  request_count: number;
  success_count: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  cost_usd: number;
  cost_cny: number;
}

export interface CostByApp {
  app_type: string;
  request_count: number;
  total_tokens: number;
  cost_usd: number;
  cost_cny: number;
}

export interface CostByProvider {
  provider_id: string;
  provider_name: string;
  app_type: string;
  request_count: number;
  cost_usd: number;
  cost_cny: number;
}

export interface CostByModel {
  model: string;
  provider_id: string;
  request_count: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  cost_cny: number;
}

export interface CostBudget {
  daily_limit_usd: number;
  monthly_limit_usd: number;
  today_cost_usd: number;
  month_cost_usd: number;
  today_cost_cny?: number;
  month_cost_cny?: number;
  daily_ratio: number;
  monthly_ratio: number;
  alert_level: "ok" | "warn" | "exceeded";
}

export interface CostSummary {
  available: boolean;
  reason: string | null;
  db_path: string;
  days: number;
  usd_to_cny_rate: number;
  totals: CostTotals;
  daily_trend: CostTrendPoint[];
  by_app: CostByApp[];
  by_provider: CostByProvider[];
  by_model: CostByModel[];
  budget: CostBudget;
  generated_at: string;
}

export interface CostLog {
  request_id: string;
  provider_id: string;
  provider_name: string;
  app_type: string;
  model: string;
  request_model: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  input_cost_usd: number;
  output_cost_usd: number;
  total_cost_usd: number;
  latency_ms: number;
  status_code: number;
  is_streaming: boolean;
  created_at: string;
  created_at_ts: number;
}

export interface CostLogs {
  available: boolean;
  reason: string | null;
  db_path: string;
  limit?: number;
  logs: CostLog[];
}

export interface SyncRecord {
  device_id: string;
  request_id: string;
  provider_id: string;
  app_type: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  total_cost_usd: number;
  created_at: number;
}

export interface SyncPayload {
  device_id: string;
  schema: string;
  idempotency_key: string;
  since_ts: number;
  next_since_ts: number;
  has_more: boolean;
  records: SyncRecord[];
  record_count?: number;
  available?: boolean;
  reason?: string | null;
  target_hub_url?: string;
}

export interface ModelEntry {
  id: string;
  provider_id: string;
  model_id: string;
  display_name: string;
  input_cost_per_million: number;
  output_cost_per_million: number;
  cache_read_cost_per_million: number;
  context_window: number;
  reasoning_efforts: string[];
  enabled: boolean;
  tags: string[];
  created_at: string;
  updated_at: string;
}

export interface Provider {
  id: string;
  name: string;
  api_type: string;
  base_url: string;
  api_key_env: string;
  has_api_key: boolean;
  api_key_masked: string;
  enabled: boolean;
  cost_multiplier: number;
  created_at: string;
  updated_at: string;
  models: ModelEntry[];
}

export interface ProviderList {
  schema_version: number;
  provider_count: number;
  model_count: number;
  providers: Provider[];
}

export interface BridgeApp extends DetectedApp {
  path: string | null;
  reason: string | null;
  binary_names: string[];
  notes: string;
}

export interface WorkspaceInfo {
  id: string;
  name: string;
  path: string;
  default_agent: string;
  status: "ok" | "unavailable";
  reason?: string;
  real_path?: string;
  locked: boolean;
  locked_by?: string | null;
  git?: { branch: string; dirty_count: number } | null;
}

export type RunStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "completed"
  | "failed"
  | "cancelled";

export interface RunEvent {
  seq: number;
  at: string;
  type: "status" | "stdout" | "stderr" | "progress" | "approval_required" | "exit" | "heartbeat" | "gap";
  data: {
    line?: string;
    status?: string;
    stage?: string;
    percent?: number;
    exit_code?: number | null;
    error_code?: string | null;
    duration_seconds?: number;
    approval_id?: string;
    risk_hits?: string[];
    message?: string;
    [key: string]: unknown;
  };
}

export interface RunSnapshot {
  run_id: string;
  workspace_id: string;
  workspace_path: string;
  agent: string;
  model: string | null;
  status: RunStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
  error_code: string | null;
  cancel_requested: boolean;
  timed_out: boolean;
  approval_id: string | null;
  approval_decision: string | null;
  approval_reason: string | null;
  risk_hits: string[];
  prompt_preview: string;
  prompt_length: number;
  event_count: number;
  line_count: number;
  changed_count: number;
  changed_files: string[];
  duration_seconds: number | null;
  events?: RunEvent[];
}

export interface RunList {
  runs: RunSnapshot[];
  count: number;
}

// ---------------------------------------------------------------- QR pairing
// Shapes match ``daemon/app/api/pairing.py`` exactly. Nothing here ever
// carries a long-lived token except ``PairingBundle.services[*].token``, which only
// the phone receives — the console types below deliberately have no token field.

export interface NetworkCandidate {
  ip: string;
  kind: "lan" | "tailscale" | "other" | string;
  label: string;
  recommended: boolean;
  base_url: string;
}

export interface NetworkCandidates {
  candidates: NetworkCandidate[];
  listen: { host: string; port: number };
  lan_enabled: boolean;
  platform: string;
  hint: string;
}

export interface PairingPreview {
  pair_id: string;
  device_name: string;
  platform: string;
  base_url: string;
  jme_url: string | null;
  jkg_url: string | null;
  bridge_url: string | null;
  services: { jme: boolean; jkg: boolean; bridge: boolean };
  desktop_url?: string;
  listen_host?: string;
}

export interface PairingQr {
  pair_id: string;
  expires_at: string;
  expires_in: number;
  ttl_seconds: number;
  pair_uri: string;
  qr_uri: string;
  qr_svg: string;
  preview: PairingPreview;
}

export interface PairingStatus {
  pair_id: string;
  status: "waiting" | "claimed" | "expired" | "locked";
  expires_at: string | null;
  expires_in: number;
  claimed_by: string | null;
  locked_seconds?: number;
}
