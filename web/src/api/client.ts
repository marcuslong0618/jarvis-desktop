/**
 * Typed API client for the local daemon.
 *
 * The bearer token lives in `localStorage` only; it is never put in a URL, so it
 * cannot leak through access logs or a Referer header. The SSE stream is read
 * with `fetch` (not `EventSource`) precisely so the token can travel in a header
 * and `Last-Event-ID` can be set for reconnect-resume.
 */
import type {
  BridgeApp,
  CostLogs,
  CostSummary,
  Health,
  MemoryItem,
  MemoryList,
  MemoryStatus,
  ModelEntry,
  NetworkCandidates,
  PairingQr,
  PairingStatus,
  Provider,
  ProviderList,
  RunSnapshot,
  RunStatus,
  Settings,
  SyncPayload,
  WorkspaceInfo,
} from "./types";

export const TOKEN_KEY = "jarvis.desktop.token";
const API = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: unknown;

  constructor(status: number, code: string, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

export function getToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) window.localStorage.setItem(TOKEN_KEY, token);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* private mode: token simply is not persisted */
  }
}

type Query = Record<string, string | number | boolean | undefined | null>;

function withQuery(path: string, query?: Query): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `${path}?${qs}` : path;
}

export interface ProviderInput {
  id?: string;
  name: string;
  api_type: string;
  base_url: string;
  api_key?: string;
  api_key_env?: string;
  enabled?: boolean;
  cost_multiplier?: number;
}

export interface ModelInput {
  id?: string;
  provider_id: string;
  model_id: string;
  display_name?: string;
  input_cost_per_million?: number;
  output_cost_per_million?: number;
  cache_read_cost_per_million?: number;
  context_window?: number;
  reasoning_efforts?: string[];
  enabled?: boolean;
  tags?: string[];
}

export interface CreateRunInput {
  workspace_id: string;
  prompt: string;
  agent?: string;
  model?: string;
  require_approval?: boolean;
  timeout_seconds?: number;
}

export class ApiClient {
  private onUnauthorized?: () => void;

  constructor(onUnauthorized?: () => void) {
    this.onUnauthorized = onUnauthorized;
  }

  private headers(extra?: HeadersInit): HeadersInit {
    const token = getToken();
    return {
      Accept: "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(extra ?? {}),
    };
  }

  async request<T>(path: string, init?: RequestInit & { query?: Query }): Promise<T> {
    const { query, ...rest } = init ?? {};
    const url = withQuery(`${API}${path}`, query);
    let response: Response;
    try {
      response = await fetch(url, {
        ...rest,
        headers: this.headers({
          ...(rest.body ? { "Content-Type": "application/json" } : {}),
          ...(rest.headers ?? {}),
        }),
      });
    } catch (error) {
      throw new ApiError(0, "network_error", `无法连接守护进程：${(error as Error).message}`);
    }
    if (response.status === 401) {
      this.onUnauthorized?.();
    }
    const text = await response.text();
    let payload: unknown = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = { error: { code: "bad_response", message: text.slice(0, 200) } };
      }
    }
    if (!response.ok) {
      const parsed = payload as { error?: { code?: string; message?: string; detail?: unknown } } | null;
      throw new ApiError(
        response.status,
        parsed?.error?.code ?? `http_${response.status}`,
        parsed?.error?.message ?? `请求失败（HTTP ${response.status}）`,
        parsed?.error?.detail,
      );
    }
    return payload as T;
  }

  // ------------------------------------------------------------------ system
  health(): Promise<Health> {
    return this.request<Health>("/health");
  }

  settings(): Promise<Settings> {
    return this.request<Settings>("/settings");
  }

  updateSettings(patch: Partial<Settings> & { jme_token?: string }): Promise<Settings> {
    return this.request<Settings>("/settings", { method: "PUT", body: JSON.stringify(patch) });
  }

  // ------------------------------------------------------------------ memory
  memoryStatus(): Promise<MemoryStatus> {
    return this.request<MemoryStatus>("/memory/status");
  }

  memoryList(params: {
    q?: string;
    limit?: number;
    offset?: number;
    memory_type?: string;
    status?: string;
  }): Promise<MemoryList> {
    return this.request<MemoryList>("/memory/items", { query: params });
  }

  memoryGet(id: string): Promise<{ connected: boolean; item: MemoryItem }> {
    return this.request<{ connected: boolean; item: MemoryItem }>(`/memory/items/${encodeURIComponent(id)}`);
  }

  memoryCreate(body: {
    memory_type: string;
    content: string;
    summary?: string;
    importance?: number;
    confidence?: number;
  }): Promise<{ connected: boolean; item: MemoryItem }> {
    return this.request<{ connected: boolean; item: MemoryItem }>("/memory/items", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  memoryUpdate(id: string, patch: Record<string, unknown>): Promise<{ connected: boolean; item: MemoryItem }> {
    return this.request<{ connected: boolean; item: MemoryItem }>(
      `/memory/items/${encodeURIComponent(id)}`,
      { method: "PATCH", body: JSON.stringify(patch) },
    );
  }

  memoryDelete(
    id: string,
    options?: { forget_request_id?: string; confirmation_token?: string },
  ): Promise<{ connected: boolean; item: MemoryItem }> {
    return this.request<{ connected: boolean; item: MemoryItem }>(
      `/memory/items/${encodeURIComponent(id)}`,
      { method: "DELETE", query: options },
    );
  }

  // -------------------------------------------------------------------- cost
  costSummary(days: number): Promise<CostSummary> {
    return this.request<CostSummary>("/cost/summary", { query: { days } });
  }

  costLogs(params: { limit?: number; app_type?: string; provider_id?: string }): Promise<CostLogs> {
    return this.request<CostLogs>("/cost/logs", { query: params });
  }

  costSyncPayload(sinceTs: number): Promise<SyncPayload> {
    return this.request<SyncPayload>("/cost/sync-payload", { query: { since_ts: sinceTs } });
  }

  // ------------------------------------------------------------------ models
  providers(): Promise<ProviderList> {
    return this.request<ProviderList>("/models");
  }

  createProvider(input: ProviderInput): Promise<Provider> {
    return this.request<Provider>("/models/providers", { method: "POST", body: JSON.stringify(input) });
  }

  updateProvider(id: string, input: Partial<ProviderInput>): Promise<Provider> {
    return this.request<Provider>(`/models/providers/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteProvider(id: string, cascade = false): Promise<{ deleted: boolean; id: string; cascaded_models: number }> {
    return this.request(`/models/providers/${encodeURIComponent(id)}`, {
      method: "DELETE",
      query: { cascade },
    });
  }

  createModel(input: ModelInput): Promise<ModelEntry> {
    return this.request<ModelEntry>("/models/items", { method: "POST", body: JSON.stringify(input) });
  }

  updateModel(id: string, input: Partial<ModelInput>): Promise<ModelEntry> {
    return this.request<ModelEntry>(`/models/items/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteModel(id: string): Promise<{ deleted: boolean; id: string }> {
    return this.request(`/models/items/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  exportClientConfig(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>("/models/export-client-config");
  }

  // ------------------------------------------------------------------ pairing
  //
  // ``/pairing/claim`` is deliberately absent: only the phone redeems a code, and
  // a console that could claim would be a second way to spend it.
  networkCandidates(): Promise<NetworkCandidates> {
    return this.request<NetworkCandidates>("/pairing/network-candidates");
  }

  createPairingQr(input: {
    host_ip: string;
    include_jme?: boolean;
    include_jkg?: boolean;
    include_bridge?: boolean;
    jme_url?: string;
    jkg_url?: string;
    ttl_seconds?: number;
  }): Promise<PairingQr> {
    return this.request<PairingQr>("/pairing/qr", { method: "POST", body: JSON.stringify(input) });
  }

  pairingStatus(pairId: string): Promise<PairingStatus> {
    return this.request<PairingStatus>(`/pairing/status/${encodeURIComponent(pairId)}`);
  }

  cancelPairing(pairId: string): Promise<{ cancelled: boolean; pair_id: string }> {
    return this.request(`/pairing/session/${encodeURIComponent(pairId)}`, { method: "DELETE" });
  }

  // ------------------------------------------------------------------ bridge
  apps(refresh = false): Promise<{ apps: BridgeApp[]; available_count: number; platform: string }> {
    return this.request("/bridge/apps", { query: { refresh } });
  }

  workspaces(): Promise<{ workspaces: WorkspaceInfo[]; count: number }> {
    return this.request("/bridge/workspaces");
  }

  createRun(input: CreateRunInput): Promise<RunSnapshot> {
    return this.request<RunSnapshot>("/bridge/runs", { method: "POST", body: JSON.stringify(input) });
  }

  runs(limit = 50): Promise<{ runs: RunSnapshot[]; count: number }> {
    return this.request("/bridge/runs", { query: { limit } });
  }

  run(runId: string): Promise<RunSnapshot> {
    return this.request<RunSnapshot>(`/bridge/runs/${encodeURIComponent(runId)}`);
  }

  approve(
    runId: string,
    approvalId: string,
    decision: "approve" | "reject",
    reason?: string,
  ): Promise<RunSnapshot> {
    return this.request<RunSnapshot>(`/bridge/runs/${encodeURIComponent(runId)}/approve`, {
      method: "POST",
      body: JSON.stringify({ approval_id: approvalId, decision, reason }),
    });
  }

  cancelRun(runId: string): Promise<RunSnapshot> {
    return this.request<RunSnapshot>(`/bridge/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
  }

  /**
   * Follow a run's SSE stream. Returns an abort function.
   * `onEvent` receives every frame; `onDone` fires when the server closes the
   * stream (run reached a terminal state or the poll window elapsed).
   */
  streamRun(
    runId: string,
    options: {
      lastEventId?: number;
      onEvent: (event: { id?: number; type: string; data: Record<string, unknown> }) => void;
      onDone?: () => void;
      onError?: (error: ApiError) => void;
    },
  ): () => void {
    const controller = new AbortController();
    const token = getToken();
    const headers: Record<string, string> = { Accept: "text/event-stream" };
    if (token) headers.Authorization = `Bearer ${token}`;
    if (options.lastEventId) headers["Last-Event-ID"] = String(options.lastEventId);

    void (async () => {
      try {
        const response = await fetch(`${API}/bridge/runs/${encodeURIComponent(runId)}/events`, {
          headers,
          signal: controller.signal,
        });
        if (response.status === 401) {
          this.onUnauthorized?.();
          throw new ApiError(401, "unauthorized", "令牌无效或已过期");
        }
        if (!response.ok || !response.body) {
          throw new ApiError(response.status, "stream_failed", `事件流打开失败（HTTP ${response.status}）`);
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary = buffer.indexOf("\n\n");
          while (boundary !== -1) {
            const frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const parsed = parseFrame(frame);
            if (parsed) options.onEvent(parsed);
            boundary = buffer.indexOf("\n\n");
          }
        }
        options.onDone?.();
      } catch (error) {
        if ((error as Error).name === "AbortError") return;
        options.onError?.(
          error instanceof ApiError
            ? error
            : new ApiError(0, "stream_failed", (error as Error).message),
        );
      }
    })();

    return () => controller.abort();
  }
}

function parseFrame(frame: string): { id?: number; type: string; data: Record<string, unknown> } | null {
  let id: number | undefined;
  let type = "message";
  const dataLines: string[] = [];
  for (const rawLine of frame.split("\n")) {
    const line = rawLine.trimEnd();
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("id:")) {
      const parsed = Number(line.slice(3).trim());
      if (!Number.isNaN(parsed)) id = parsed;
    } else if (line.startsWith("event:")) {
      type = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trim());
    }
  }
  if (!dataLines.length) return null;
  let data: Record<string, unknown> = {};
  try {
    const parsed = JSON.parse(dataLines.join("\n"));
    if (parsed && typeof parsed === "object") data = parsed as Record<string, unknown>;
  } catch {
    data = { raw: dataLines.join("\n") };
  }
  return { id, type, data };
}

export const isActiveStatus = (status: RunStatus): boolean =>
  status === "queued" || status === "running" || status === "awaiting_approval";

export const TERMINAL_STATUSES: RunStatus[] = ["completed", "failed", "cancelled"];
