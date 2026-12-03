import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import type { HealthStatus, RiskLevel, RunDetail, RunSummary } from "./types";

const RISK_LABEL: Record<RiskLevel, string> = {
  high: "高风险",
  medium: "中风险",
  low: "低风险",
  pass: "通过",
};

const ISSUE_LABEL: Record<string, string> = {
  button_too_long: "按钮过长",
  mixed_spacing: "中英空格",
  term_inconsistent: "术语不统一",
  missing_recovery: "缺恢复引导",
  punctuation_issue: "标点不规范",
  unclear_cta: "行动指向弱",
  none: "无异常",
};

const VALIDATION_LABEL: Record<string, string> = {
  first_pass: "首轮校验通过",
  repaired_on_retry: "重试修复通过",
  fallback_rule: "规则兜底",
  failed_validation: "待人工复核",
};

export default function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [activeRun, setActiveRun] = useState<RunDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "info" | "success" | "error"; text: string } | null>(null);

  const [riskFilter, setRiskFilter] = useState<string>("all");
  const [pageFilter, setPageFilter] = useState<string>("all");
  const [query, setQuery] = useState<string>("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  async function refreshAll(selectRunId?: string) {
    const [h, r] = await Promise.all([api.health(), api.listRuns()]);
    setHealth(h);
    setRuns(r.runs);
    const targetId = selectRunId || activeRun?.run_id || r.runs[0]?.run_id;
    if (targetId) {
      const detail = await api.getRun(targetId);
      setActiveRun(detail);
    }
  }

  useEffect(() => {
    refreshAll().catch((err) => setNotice({ kind: "error", text: `初始化加载失败：${err.message}` }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleRunSample() {
    setBusy("sample");
    setNotice(null);
    try {
      const detail = await api.runSample("auto");
      setActiveRun(detail);
      const r = await api.listRuns();
      setRuns(r.runs);
      setNotice({
        kind: "success",
        text: `已完成 ${detail.metrics.total_nodes} 节点走查（${detail.execution_mode.toUpperCase()} / ${detail.model_used}），耗时 ${(detail.metrics.wall_time_ms / 1000).toFixed(2)} 秒，Schema 最终通过率 ${detail.metrics.final_pass_rate}%。`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `样本运行失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  async function handleUploadFile(ev: React.ChangeEvent<HTMLInputElement>) {
    const file = ev.target.files?.[0];
    if (!file) return;
    setBusy("upload");
    setNotice(null);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const payload = Array.isArray(parsed)
        ? { project_name: file.name.replace(/\.json$/i, ""), source: "json-upload", mode: "auto", nodes: parsed }
        : { mode: "auto", source: "json-upload", ...parsed };
      const detail = await api.extractJson(payload);
      setActiveRun(detail);
      const r = await api.listRuns();
      setRuns(r.runs);
      setNotice({
        kind: "success",
        text: `已导入并审核 ${detail.metrics.total_nodes} 个 Figma 节点（${detail.execution_mode.toUpperCase()}）。`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `JSON 导入或审核失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  async function handleSyncFeishu(dryRun: boolean) {
    if (!activeRun) return;
    setBusy("sync");
    setNotice(null);
    try {
      const res = await api.syncFeishu(activeRun.run_id, dryRun);
      await refreshAll(activeRun.run_id);
      if (res.mode === "live") {
        setNotice({
          kind: "success",
          text: `已幂等同步至飞书多维表格 (${res.table_id})：新建 ${res.created_count} 条，更新 ${res.updated_count} 条。`,
        });
      } else {
        const detailText = (res.error || "预览模式未改动远端").replace(/。+$/, "");
        setNotice({
          kind: "info",
          text: `飞书同步 Dry-Run 预览完成：待写入 ${res.created_count} 条结构化记录（${detailText}）。`,
        });
      }
    } catch (err) {
      setNotice({ kind: "error", text: `飞书同步失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  async function handleTestConnections() {
    setBusy("test");
    setNotice(null);
    try {
      const [llmRes, fsRes] = await Promise.all([api.testLlm(), api.testFeishu()]);
      const llmMsg = llmRes.ok
        ? `LLM 连通 (${llmRes.model}, ${llmRes.latency_ms}ms)`
        : `LLM: ${llmRes.message}`;
      const fsMsg = fsRes.ok
        ? `飞书多维表格连通 (表 ${fsRes.table_id}, 已有 ${fsRes.existing_fields_count} 列)`
        : `飞书: ${fsRes.message}`;
      setNotice({
        kind: llmRes.ok && fsRes.ok ? "success" : "info",
        text: `${llmMsg} ｜ ${fsMsg}`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `自检异常：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  const pageBreakdown = useMemo(() => {
    if (!activeRun) return [];
    const map = new Map<string, { page: string; high: number; medium: number; low: number; pass: number; total: number }>();
    for (const item of activeRun.items) {
      const entry = map.get(item.page_name) || {
        page: item.page_name,
        high: 0,
        medium: 0,
        low: 0,
        pass: 0,
        total: 0,
      };
      entry[item.risk_level] += 1;
      entry.total += 1;
      map.set(item.page_name, entry);
    }
    return Array.from(map.values());
  }, [activeRun]);

  const filteredItems = useMemo(() => {
    if (!activeRun) return [];
    const q = query.trim().toLowerCase();
    return activeRun.items.filter((it) => {
      if (riskFilter !== "all" && it.risk_level !== riskFilter) return false;
      if (pageFilter !== "all" && it.page_name !== pageFilter) return false;
      if (q) {
        const hay = `${it.original_text} ${it.normalized_zh} ${it.en_translation} ${it.frame_name} ${it.suggestion}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [activeRun, riskFilter, pageFilter, query]);

  const metrics = activeRun?.metrics;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-wrap">
          <div className="brand-mark">DO</div>
          <div>
            <div className="brand-title">Design Ops Copilot</div>
            <div className="brand-sub">Figma 设计稿提取 → Function Calling 结构化校验 → 飞书多维表格幂等同步</div>
          </div>
        </div>

        <div className="status-group">
          <span className={`pill ${health?.llm_configured ? "pill-live" : "pill-demo"}`}>
            LLM: {health?.llm_configured ? `LIVE (${health.llm_model})` : "DEMO 本地回放"}
          </span>
          <span className={`pill ${health?.feishu_configured ? "pill-live" : "pill-demo"}`}>
            飞书多维表格: {health?.feishu_configured ? "已配置 LIVE" : "未配置 (Dry-Run)"}
          </span>
          <button className="btn btn-outline" onClick={handleTestConnections} disabled={busy !== null}>
            连通性自检
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".json,application/json"
            style={{ display: "none" }}
            onChange={handleUploadFile}
          />
          <button className="btn btn-outline" onClick={() => fileInputRef.current?.click()} disabled={busy !== null}>
            导入 Figma JSON
          </button>
          <button className="btn btn-primary" onClick={handleRunSample} disabled={busy !== null}>
            {busy === "sample" ? "正在执行走查..." : "一键运行 48 节点样本"}
          </button>
        </div>
      </header>

      {notice && (
        <div className={`banner-notice ${notice.kind}`}>
          <span>{notice.text}</span>
          <button className="btn btn-outline" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setNotice(null)}>
            关闭
          </button>
        </div>
      )}

      {!activeRun ? (
        <div className="empty-state">
          <h2 style={{ fontSize: 18, marginBottom: 8 }}>还没有走查记录</h2>
          <p style={{ color: "#64748b", marginBottom: 16 }}>
            点击右上角「一键运行 48 节点样本」体验完整闭环，或从 Figma 插件直接推送真实设计稿节点。
          </p>
          <button className="btn btn-primary" onClick={handleRunSample} disabled={busy !== null}>
            立即运行 48 节点智能影像 UI 样本
          </button>
        </div>
      ) : (
        <>
          <section className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">审核设计稿节点总数</div>
              <div className="kpi-value">{metrics!.total_nodes}</div>
              <div className="kpi-meta">
                <span style={{ color: "#dc2626", fontWeight: 600 }}>高风险 {metrics!.high_risk_count}</span>
                <span style={{ color: "#d97706", fontWeight: 600 }}>中风险 {metrics!.medium_risk_count}</span>
                <span style={{ color: "#2563eb" }}>低风险 {metrics!.low_risk_count}</span>
                <span style={{ color: "#059669" }}>通过 {metrics!.pass_count}</span>
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">Schema 自动校验通过率</div>
              <div className="kpi-value">{metrics!.final_pass_rate}%</div>
              <div className="kpi-meta">
                <span>首轮通过 {metrics!.first_pass_rate}%</span>
                <span>重试修复 {metrics!.repaired_on_retry_count} 条</span>
                <span>重试轮次 {metrics!.retry_attempts_total}</span>
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">实测耗时 vs 人工走查基准</div>
              <div className="kpi-value">{(metrics!.wall_time_ms / 1000).toFixed(2)}s</div>
              <div className="kpi-meta">
                <span>人工基准 {(metrics!.estimated_manual_seconds / 60).toFixed(1)} 分钟 (@{health?.manual_seconds_per_node ?? 45}s/节点)</span>
                <span style={{ color: "#059669", fontWeight: 700 }}>
                  节省 {(metrics!.time_saved_seconds / 60).toFixed(1)} 分钟
                </span>
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">飞书多维表格同步状态</div>
              <div className="kpi-value" style={{ fontSize: 20 }}>
                {activeRun.last_feishu_sync
                  ? activeRun.last_feishu_sync.mode === "live"
                    ? `已同步 +${activeRun.last_feishu_sync.created_count} / ~${activeRun.last_feishu_sync.updated_count}`
                    : `预览 ${activeRun.last_feishu_sync.created_count} 条`
                  : "待同步"}
              </div>
              <div className="kpi-meta" style={{ marginTop: 10 }}>
                <button className="btn btn-feishu" style={{ padding: "5px 10px", fontSize: 11.5 }} onClick={() => handleSyncFeishu(false)} disabled={busy !== null}>
                  {health?.feishu_configured ? "同步到飞书多维表格" : "预览同步报文"}
                </button>
                {health?.feishu_configured && (
                  <button className="btn btn-outline" style={{ padding: "5px 10px", fontSize: 11.5 }} onClick={() => handleSyncFeishu(true)} disabled={busy !== null}>
                    Dry-Run
                  </button>
                )}
              </div>
            </div>
          </section>

          <section className="two-col">
            <div className="card">
              <div className="card-header">
                <div>
                  <div className="card-title">各页面文案风险分布</div>
                  <div className="card-sub">
                    当前运行：{activeRun.project_name}（{activeRun.execution_mode.toUpperCase()} · {activeRun.model_used}）
                  </div>
                </div>
                <span className="code-mono">
                  Tokens: {metrics!.prompt_tokens} in / {metrics!.completion_tokens} out
                </span>
              </div>
              <div>
                {pageBreakdown.map((row) => (
                  <div key={row.page} className="bar-row">
                    <div className="bar-label" title={row.page}>{row.page}</div>
                    <div className="bar-track">
                      {row.high > 0 && <div className="seg-high" style={{ width: `${(row.high / row.total) * 100}%` }} title={`高风险 ${row.high}`} />}
                      {row.medium > 0 && <div className="seg-medium" style={{ width: `${(row.medium / row.total) * 100}%` }} title={`中风险 ${row.medium}`} />}
                      {row.low > 0 && <div className="seg-low" style={{ width: `${(row.low / row.total) * 100}%` }} title={`低风险 ${row.low}`} />}
                      {row.pass > 0 && <div className="seg-pass" style={{ width: `${(row.pass / row.total) * 100}%` }} title={`通过 ${row.pass}`} />}
                    </div>
                    <div className="code-mono" style={{ textAlign: "right" }}>
                      {row.total - row.pass}/{row.total} 异常
                    </div>
                  </div>
                ))}
              </div>
              <div className="legend">
                <span><i className="dot seg-high" /> 高风险</span>
                <span><i className="dot seg-medium" /> 中风险</span>
                <span><i className="dot seg-low" /> 低风险</span>
                <span><i className="dot seg-pass" /> 通过</span>
              </div>
            </div>

            <div className="card">
              <div className="card-header">
                <div className="card-title">运行历史与自动校验轨迹</div>
                <span className="card-sub">{runs.length} 次记录</span>
              </div>
              <div className="run-list">
                {runs.slice(0, 6).map((r) => (
                  <div
                    key={r.run_id}
                    className={`run-item ${r.run_id === activeRun.run_id ? "active" : ""}`}
                    onClick={() => api.getRun(r.run_id).then(setActiveRun)}
                  >
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 12.5 }}>{r.project_name}</div>
                      <div className="code-mono">{r.created_at} · {r.execution_mode.toUpperCase()} · {r.metrics.total_nodes} 节点</div>
                    </div>
                    <span className={`pill ${r.execution_mode === "live" ? "pill-live" : "pill-demo"}`}>
                      {r.metrics.final_pass_rate}%
                    </span>
                  </div>
                ))}
              </div>

              <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 6, color: "#334155" }}>
                批次校验与重试日志（{activeRun.attempt_logs.length} 条）
              </div>
              <div className="trace-list">
                {activeRun.attempt_logs.map((lg, idx) => (
                  <div key={idx} className="trace-item">
                    <strong>Batch #{lg.batch_index + 1} · 第 {lg.attempt} 次</strong> —{" "}
                    <span style={{ color: lg.status === "passed" ? "#059669" : "#d97706", fontWeight: 600 }}>
                      {lg.status === "passed" ? "校验通过" : lg.status === "failed_retry" ? "校验失败 → 触发定向修复重试" : "达到重试上限"}
                    </span>{" "}
                    <span className="code-mono">({lg.latency_ms}ms)</span>
                    {lg.errors.length > 0 && (
                      <div style={{ color: "#b91c1c", marginTop: 3 }}>{lg.errors.join("；")}</div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <div>
                <div className="card-title">结构化文案走查明细（{filteredItems.length} / {activeRun.items.length}）</div>
                <div className="card-sub">每条记录均携带幂等键 node_key，重复同步飞书多维表格时自动走更新而非重复建行</div>
              </div>
              <div className="filters">
                <select className="select" value={pageFilter} onChange={(e) => setPageFilter(e.target.value)}>
                  <option value="all">全部页面</option>
                  {pageBreakdown.map((p) => (
                    <option key={p.page} value={p.page}>{p.page}</option>
                  ))}
                </select>
                <select className="select" value={riskFilter} onChange={(e) => setRiskFilter(e.target.value)}>
                  <option value="all">全部风险等级</option>
                  <option value="high">仅高风险</option>
                  <option value="medium">仅中风险</option>
                  <option value="low">仅低风险</option>
                  <option value="pass">仅通过</option>
                </select>
                <input
                  className="input"
                  type="text"
                  placeholder="搜索文案 / 画板 / 英文..."
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </div>
            </div>

            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>页面 / 节点</th>
                    <th>原始文案</th>
                    <th>规范中文 &amp; 英文初译</th>
                    <th>风险与问题标签</th>
                    <th>可执行建议</th>
                    <th>校验状态</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.map((it) => (
                    <tr key={it.node_key}>
                      <td style={{ minWidth: 135 }}>
                        <div style={{ fontWeight: 600 }}>{it.page_name}</div>
                        <div className="code-mono">{it.frame_name}</div>
                        <div className="code-mono">#{it.node_id} · {it.category}</div>
                      </td>
                      <td style={{ minWidth: 160, fontWeight: 500 }}>{it.original_text}</td>
                      <td style={{ minWidth: 210 }}>
                        <div style={{ fontWeight: 600, color: "#0f172a" }}>{it.normalized_zh}</div>
                        <div style={{ color: "#475569", marginTop: 3 }}>{it.en_translation}</div>
                      </td>
                      <td style={{ minWidth: 135 }}>
                        <span className={`tag tag-${it.risk_level}`}>{RISK_LABEL[it.risk_level]}</span>
                        <div>
                          {it.issue_codes.map((code) => (
                            <span key={code} className="tag tag-issue">{ISSUE_LABEL[code] || code}</span>
                          ))}
                        </div>
                      </td>
                      <td style={{ minWidth: 180, color: "#334155" }}>{it.suggestion}</td>
                      <td style={{ minWidth: 105 }}>
                        <span className={`tag ${it.validation_status === "first_pass" ? "tag-pass" : "tag-medium"}`}>
                          {VALIDATION_LABEL[it.validation_status] || it.validation_status}
                        </span>
                        <div className="code-mono">置信度 {(it.confidence * 100).toFixed(0)}%</div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
