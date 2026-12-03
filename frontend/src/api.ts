import type { FeishuSyncResult, HealthStatus, RunDetail, RunSummary } from "./types";

async function reqJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  const data = await resp.json();
  if (!resp.ok) {
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data as T;
}

export const api = {
  health: () => reqJson<HealthStatus>("/api/health"),
  listRuns: () => reqJson<{ runs: RunSummary[] }>("/api/runs"),
  getRun: (runId: string) => reqJson<RunDetail>(`/api/runs/${encodeURIComponent(runId)}`),
  runSample: (mode: "auto" | "live" | "demo" = "auto") =>
    reqJson<RunDetail>(`/api/runs/sample?mode=${mode}`, { method: "POST" }),
  extractJson: (payload: unknown) =>
    reqJson<RunDetail>("/api/runs/extract", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  syncFeishu: (runId: string, dryRun: boolean) =>
    reqJson<FeishuSyncResult>(`/api/runs/${encodeURIComponent(runId)}/sync-feishu`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: dryRun }),
    }),
  testLlm: () => reqJson<Record<string, unknown>>("/api/connections/llm", { method: "POST" }),
  testFeishu: () => reqJson<Record<string, unknown>>("/api/connections/feishu", { method: "POST" }),
  feishuSummary: () => reqJson<Record<string, unknown>>("/api/feishu/summary"),
};
