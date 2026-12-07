import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import type {
  AuditRulesConfig,
  DashboardSummaryResponse,
  FeishuNotifyResponse,
  FeishuPullResponse,
  FeishuSummaryResponse,
  HealthStatus,
  RiskLevel,
  RunDetail,
  RunSummary,
} from "./types";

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

type ActiveTab = "dashboard" | "feishu" | "rules";

export default function App() {
  const [tab, setTab] = useState<ActiveTab>("dashboard");
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [activeRun, setActiveRun] = useState<RunDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "info" | "success" | "error"; text: string } | null>(null);

  const [riskFilter, setRiskFilter] = useState<string>("all");
  const [pageFilter, setPageFilter] = useState<string>("all");
  const [query, setQuery] = useState<string>("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // v2 state: global summary, Feishu card preview, 2-way pull/summary & dynamic rules
  const [dashboardSummary, setDashboardSummary] = useState<DashboardSummaryResponse["local"] | null>(null);
  const [cardPreview, setCardPreview] = useState<FeishuNotifyResponse | null>(null);
  const [feishuPull, setFeishuPull] = useState<FeishuPullResponse | null>(null);
  const [feishuSummary, setFeishuSummary] = useState<FeishuSummaryResponse | null>(null);
  const [rules, setRules] = useState<AuditRulesConfig | null>(null);
  const [newWrongTerm, setNewWrongTerm] = useState<string>("");
  const [newRightTerm, setNewRightTerm] = useState<string>("");

  async function refreshAll(selectRunId?: string) {
    const [h, r, rl, dash] = await Promise.all([
      api.health(),
      api.listRuns(),
      api.getRules(),
      api.dashboardSummary(),
    ]);
    setHealth(h);
    setRuns(r.runs);
    setRules(rl);
    setDashboardSummary(dash.local);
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
    setCardPreview(null);
    try {
      const detail = await api.runSample("auto");
      setActiveRun(detail);
      const [r, dash] = await Promise.all([api.listRuns(), api.dashboardSummary()]);
      setRuns(r.runs);
      setDashboardSummary(dash.local);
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
      const [r, dash] = await Promise.all([api.listRuns(), api.dashboardSummary()]);
      setRuns(r.runs);
      setDashboardSummary(dash.local);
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
          text: `已幂等同步至飞书多维表格 (${res.table_id})：新建 ${res.created_count} 条，更新 ${res.updated_count} 条（人工编辑的「最终定稿」列已保留不被覆盖）。`,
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

  async function handleNotifyCard(dryRun: boolean) {
    if (!activeRun) return;
    setBusy("notify");
    setNotice(null);
    try {
      const res = await api.notifyFeishu(activeRun.run_id, dryRun);
      setCardPreview(res);
      setNotice({ kind: res.mode === "live" ? "success" : "info", text: res.message });
    } catch (err) {
      setNotice({ kind: "error", text: `飞书群卡片推送失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  async function handlePullFeishu() {
    setBusy("pull");
    setNotice(null);
    try {
      const [res, summary] = await Promise.all([api.pullFeishu(), api.feishuSummary()]);
      setFeishuPull(res);
      setFeishuSummary(summary);
      setNotice({
        kind: res.live ? "success" : "info",
        text: res.live
          ? `已从飞书多维表格拉取 ${res.total} 条记录（含 ${res.human_overrides} 条人工修改的最终定稿）。`
          : res.message || "尚未配置飞书凭证。",
      });
    } catch (err) {
      setNotice({ kind: "error", text: `飞书拉取失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  async function handleUpgradeSchema() {
    setBusy("upgrade");
    setNotice(null);
    try {
      const res = await api.upgradeFeishuSchema();
      setNotice({ kind: res.ok ? "success" : "info", text: res.message });
    } catch (err) {
      setNotice({ kind: "error", text: `升级飞书字段类型失败：${(err as Error).message}` });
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

  async function handleSaveRules() {
    if (!rules) return;
    setBusy("rules");
    setNotice(null);
    try {
      const saved = await api.saveRules(rules);
      setRules(saved);
      setNotice({
        kind: "success",
        text: `规则与术语库已保存（共 ${Object.keys(saved.glossary).length} 条禁用术语映射，按钮上限 ${saved.max_button_chars} 字），下次走查立即生效。`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `保存规则失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  async function handleResetRules() {
    setBusy("rules");
    setNotice(null);
    try {
      const reset = await api.resetRules();
      setRules(reset);
      setNotice({ kind: "info", text: "已恢复默认术语库与校验规则。" });
    } catch (err) {
      setNotice({ kind: "error", text: `恢复默认规则失败：${(err as Error).message}` });
    } finally {
      setBusy(null);
    }
  }

  function handleAddGlossaryPair() {
    if (!rules) return;
    const w = newWrongTerm.trim();
    const r = newRightTerm.trim();
    if (!w || !r || w === r) {
      setNotice({ kind: "error", text: "请输入有效的「禁用词」与「规范词」，且两者不可相同。" });
      return;
    }
    setRules({ ...rules, glossary: { ...rules.glossary, [w]: r } });
    setNewWrongTerm("");
    setNewRightTerm("");
  }

  function handleDeleteGlossaryKey(key: string) {
    if (!rules) return;
    const next = { ...rules.glossary };
    delete next[key];
    setRules({ ...rules, glossary: next });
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
            <div className="brand-title">
              Design Ops Copilot <span className="ver-badge">v2.0</span>
            </div>
            <div className="brand-sub">Figma 双向插件 · Function Calling 自动校验 · 飞书多维表格双向同步 &amp; 群卡片</div>
          </div>
        </div>

        <div className="status-group">
          <span className={`pill ${health?.llm_configured ? "pill-live" : "pill-demo"}`}>
            LLM: {health?.llm_configured ? `LIVE (${health.llm_model})` : "DEMO 本地回放"}
          </span>
          <span className={`pill ${health?.feishu_configured ? "pill-live" : "pill-demo"}`}>
            飞书表格: {health?.feishu_configured ? "已配置 LIVE" : "未配置 (Dry-Run)"}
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

      <nav className="nav-tabs">
        <button className={`nav-tab ${tab === "dashboard" ? "active" : ""}`} onClick={() => setTab("dashboard")}>
          提效数据看板
        </button>
        <button
          className={`nav-tab ${tab === "feishu" ? "active" : ""}`}
          onClick={() => {
            setTab("feishu");
            if (!feishuPull) handlePullFeishu();
          }}
        >
          飞书双向视图
        </button>
        <button className={`nav-tab ${tab === "rules" ? "active" : ""}`} onClick={() => setTab("rules")}>
          规则与术语库（{rules ? Object.keys(rules.glossary).length : 0}）
        </button>
      </nav>

      {notice && (
        <div className={`banner-notice ${notice.kind}`}>
          <span>{notice.text}</span>
          <button className="btn btn-outline" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setNotice(null)}>
            关闭
          </button>
        </div>
      )}

      {/* ==================== TAB 1: DASHBOARD ==================== */}
      {tab === "dashboard" &&
        (!activeRun ? (
          <div className="empty-state">
            <h2 style={{ fontSize: 18, marginBottom: 8 }}>还没有走查记录</h2>
            <p style={{ color: "#64748b", marginBottom: 16 }}>
              点击右上角「一键运行 48 节点样本」体验完整闭环，或从 Figma Desktop 插件直接扫描并一键回写画布。
            </p>
            <button className="btn btn-primary" onClick={handleRunSample} disabled={busy !== null}>
              立即运行 48 节点智能影像 UI 样本
            </button>
          </div>
        ) : (
          <>
            {dashboardSummary && dashboardSummary.total_runs > 0 && (
              <section className="card" style={{ padding: "12px 16px", marginBottom: 14 }}>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 18, alignItems: "center", fontSize: 12.5, color: "#334155" }}>
                  <strong>累计提效总览</strong>
                  <span>总走查 <b>{dashboardSummary.total_runs}</b> 次（LIVE {dashboardSummary.live_runs} 次 / 已同步飞书 {dashboardSummary.synced_live_runs} 次）</span>
                  <span>累计处理 <b>{dashboardSummary.total_nodes_processed}</b> 节点</span>
                  <span>累计节省 <b style={{ color: "#059669" }}>{dashboardSummary.total_time_saved_minutes} 分钟</b></span>
                  <span>均值首轮/最终通过率 <b>{dashboardSummary.avg_first_pass_rate}% / {dashboardSummary.avg_final_pass_rate}%</b></span>
                </div>
              </section>
            )}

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
                <div className="kpi-label">飞书多维表格与群卡片</div>
                <div className="kpi-value" style={{ fontSize: 19 }}>
                  {activeRun.last_feishu_sync
                    ? activeRun.last_feishu_sync.mode === "live"
                      ? `已同步 +${activeRun.last_feishu_sync.created_count} / ~${activeRun.last_feishu_sync.updated_count}`
                      : `预览 ${activeRun.last_feishu_sync.created_count} 条`
                    : "待同步"}
                </div>
                <div className="kpi-meta" style={{ marginTop: 10 }}>
                  <button className="btn btn-feishu" style={{ padding: "5px 10px", fontSize: 11.5 }} onClick={() => handleSyncFeishu(false)} disabled={busy !== null}>
                    {health?.feishu_configured ? "同步到飞书" : "预览同步报文"}
                  </button>
                  <button className="btn btn-outline" style={{ padding: "5px 10px", fontSize: 11.5 }} onClick={() => handleNotifyCard(false)} disabled={busy !== null}>
                    {health?.feishu_webhook_configured ? "发飞书群卡片" : "预览群卡片"}
                  </button>
                </div>
              </div>
            </section>

            {cardPreview && (
              <section className="card">
                <div className="card-header">
                  <div>
                    <div className="card-title">飞书群机器人交互卡片预览（{cardPreview.mode.toUpperCase()}）</div>
                    <div className="card-sub">在 .env 中配置 FEISHU_WEBHOOK_URL 后即可一键推送到团队飞书群</div>
                  </div>
                  <button className="btn btn-outline" style={{ padding: "4px 10px", fontSize: 11.5 }} onClick={() => setCardPreview(null)}>
                    收起预览
                  </button>
                </div>
                <div className="feishu-card-preview">
                  <div className={`feishu-card-head ${cardPreview.card_payload.card.header.template === "red" ? "red" : "green"}`}>
                    {cardPreview.card_payload.card.header.title.content}
                  </div>
                  <div className="feishu-card-body">
                    {cardPreview.card_payload.card.elements.map((el, i) => {
                      if (el.tag === "div" && Array.isArray(el.fields)) {
                        return (
                          <div key={i} style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 10 }}>
                            {(el.fields as Array<{ text?: { content?: string } }>).map((f, j) => {
                              const [titleLine, ...rest] = (f.text?.content || "").split("\n");
                              return (
                                <div key={j} style={{ background: "#f8fafc", padding: "6px 8px", borderRadius: 6 }}>
                                  <div style={{ fontWeight: 700, color: "#0f172a" }}>{titleLine.replace(/\*\*/g, "")}</div>
                                  <div>{rest.join("\n").replace(/\*\*/g, "")}</div>
                                </div>
                              );
                            })}
                          </div>
                        );
                      }
                      if (el.tag === "markdown" && typeof el.content === "string") {
                        return (
                          <div key={i} style={{ marginBottom: 8, lineHeight: 1.65 }}>
                            {el.content.split("\n").map((line, k) => (
                              <div key={k} style={k === 0 ? { fontWeight: 700, marginBottom: 4 } : undefined}>
                                {line.replace(/\*\*/g, "").replace(/`/g, "")}
                              </div>
                            ))}
                          </div>
                        );
                      }
                      return null;
                    })}
                  </div>
                </div>
              </section>
            )}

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
                      onClick={() => {
                        setCardPreview(null);
                        api.getRun(r.run_id).then(setActiveRun);
                      }}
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
                  <div className="card-sub">每条记录携带幂等键 node_key，重复同步自动走更新并保留飞书「最终定稿」人工改动</div>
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
                  <a className="btn btn-outline" style={{ height: 32, padding: "0 10px", fontSize: 12 }} href={api.exportUrl(activeRun.run_id, "csv")}>
                    导出 CSV
                  </a>
                  <a className="btn btn-outline" style={{ height: 32, padding: "0 10px", fontSize: 12 }} href={api.exportUrl(activeRun.run_id, "json")}>
                    导出 JSON
                  </a>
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
                      <th>校验与回写</th>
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
                        <td style={{ minWidth: 155, fontWeight: 500 }}>{it.original_text}</td>
                        <td style={{ minWidth: 205 }}>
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
                        <td style={{ minWidth: 175, color: "#334155" }}>{it.suggestion}</td>
                        <td style={{ minWidth: 110 }}>
                          <span className={`tag ${it.validation_status === "first_pass" ? "tag-pass" : "tag-medium"}`}>
                            {VALIDATION_LABEL[it.validation_status] || it.validation_status}
                          </span>
                          {it.applied_to_figma && (
                            <div><span className="tag tag-human">已回写 Figma</span></div>
                          )}
                          <div className="code-mono">置信度 {(it.confidence * 100).toFixed(0)}%</div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        ))}

      {/* ==================== TAB 2: FEISHU 2-WAY VIEW ==================== */}
      {tab === "feishu" && (
        <section className="card">
          <div className="card-header">
            <div>
              <div className="card-title">飞书多维表格双向定稿视图</div>
              <div className="card-sub">
                在飞书编辑「最终定稿」后，可在此核对差异并在 Figma 插件「3. 飞书拉回」一键写回画布；支持将旧表字段一键升级为彩色单选标签
              </div>
            </div>
            <div className="filters">
              <button className="btn btn-outline" onClick={handleUpgradeSchema} disabled={busy !== null || !health?.feishu_configured}>
                一键升级为彩色单选字段
              </button>
              <button className="btn btn-feishu" onClick={handlePullFeishu} disabled={busy !== null}>
                {busy === "pull" ? "拉取中..." : "刷新飞书线上记录"}
              </button>
            </div>
          </div>

          {!feishuPull || !feishuPull.live ? (
            <div className="empty-state">
              <h3 style={{ fontSize: 15, marginBottom: 6 }}>尚未连接真实飞书多维表格</h3>
              <p style={{ color: "#64748b" }}>
                {feishuPull?.message || "在本地 .env 配置 FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_BITABLE_* 后，即可实时拉取线上定稿与回写状态。"}
              </p>
            </div>
          ) : (
            <>
              {feishuSummary && feishuSummary.live && (
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 14 }}>
                  <div style={{ background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 8, padding: "10px 14px" }}>
                    <div style={{ fontSize: 12, fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                      飞书线上风险汇总（共 {feishuSummary.total_records} 条，人工定稿 {feishuPull.human_overrides} 条）
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                      {Object.entries(feishuSummary.by_risk).map(([risk, count]) => (
                        <span key={risk} className={`tag tag-${risk === "high" || risk === "medium" || risk === "low" || risk === "pass" ? risk : "low"}`}>
                          {RISK_LABEL[risk as RiskLevel] || risk}：{count}
                        </span>
                      ))}
                    </div>
                  </div>
                  <div style={{ background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 8, padding: "10px 14px" }}>
                    <div style={{ fontSize: 12, fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                      飞书线上页面分布
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 8, fontSize: 12, color: "#475569" }}>
                      {Object.entries(feishuSummary.by_page).map(([page, count]) => (
                        <span key={page} className="tag tag-issue">
                          {page}：{count}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>节点标识</th>
                    <th>原始文案</th>
                    <th>AI 规范中文</th>
                    <th>飞书定稿（回写源）</th>
                    <th>风险与回写状态</th>
                  </tr>
                </thead>
                <tbody>
                  {feishuPull.records.map((rec) => (
                    <tr key={rec.record_id || rec.node_key}>
                      <td style={{ minWidth: 140 }}>
                        <div style={{ fontWeight: 600 }}>{rec.page_name || "-"}</div>
                        <div className="code-mono">{rec.node_key}</div>
                      </td>
                      <td>{rec.original_text}</td>
                      <td>{rec.normalized_zh}</td>
                      <td style={{ fontWeight: 600 }}>
                        {rec.approved_zh}
                        {rec.has_human_override && <span className="tag tag-human" style={{ marginLeft: 6 }}>人工定稿</span>}
                      </td>
                      <td>
                        <span className={`tag tag-${rec.risk_level === "high" || rec.risk_level === "medium" || rec.risk_level === "low" || rec.risk_level === "pass" ? rec.risk_level : "low"}`}>
                          {RISK_LABEL[rec.risk_level as RiskLevel] || rec.risk_level}
                        </span>
                        {rec.applied_to_figma && <span className="tag tag-pass">已回写 Figma</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            </>
          )}
        </section>
      )}

      {/* ==================== TAB 3: GLOSSARY & RULES ==================== */}
      {tab === "rules" && rules && (
        <section className="card">
          <div className="card-header">
            <div>
              <div className="card-title">可配置术语库与自动校验规则</div>
              <div className="card-sub">
                支持任意行业团队自定义禁用术语映射与文案约束；保存后持久化至 SQLite 并即时注入大模型 Prompt 与 Pydantic 业务校验层
              </div>
            </div>
            <div className="filters">
              <button className="btn btn-outline" onClick={handleResetRules} disabled={busy !== null}>
                恢复默认规则
              </button>
              <button className="btn btn-primary" onClick={handleSaveRules} disabled={busy !== null}>
                {busy === "rules" ? "保存中..." : "保存配置并立即生效"}
              </button>
            </div>
          </div>

          <div className="rules-grid">
            <div>
              <div className="form-label">禁用术语映射（违规词 → 规范词）</div>
              <div style={{ maxHeight: 310, overflowY: "auto", paddingRight: 4, marginBottom: 10 }}>
                {Object.entries(rules.glossary).map(([wrong, right]) => (
                  <div key={wrong} className="glossary-row">
                    <input className="input" value={wrong} readOnly style={{ background: "#f8fafc" }} />
                    <span style={{ textAlign: "center", color: "#64748b", fontWeight: 700 }}>→</span>
                    <input
                      className="input"
                      value={right}
                      onChange={(e) =>
                        setRules({
                          ...rules,
                          glossary: { ...rules.glossary, [wrong]: e.target.value },
                        })
                      }
                    />
                    <button className="btn btn-danger-outline" style={{ height: 32, padding: "0 8px", fontSize: 11.5 }} onClick={() => handleDeleteGlossaryKey(wrong)}>
                      删除
                    </button>
                  </div>
                ))}
              </div>

              <div className="glossary-row">
                <input
                  className="input"
                  placeholder="新增禁用词，如：马上购买"
                  value={newWrongTerm}
                  onChange={(e) => setNewWrongTerm(e.target.value)}
                />
                <span style={{ textAlign: "center", color: "#64748b", fontWeight: 700 }}>→</span>
                <input
                  className="input"
                  placeholder="规范词，如：立即购买"
                  value={newRightTerm}
                  onChange={(e) => setNewRightTerm(e.target.value)}
                />
                <button className="btn btn-outline" style={{ height: 32, padding: "0 8px", fontSize: 11.5 }} onClick={handleAddGlossaryPair}>
                  添加
                </button>
              </div>
            </div>

            <div>
              <div className="form-row">
                <label className="form-label">按钮文案最大字数上限（4 ~ 30 字）</label>
                <input
                  className="input"
                  type="number"
                  min={4}
                  max={30}
                  style={{ width: 120 }}
                  value={rules.max_button_chars}
                  onChange={(e) => setRules({ ...rules, max_button_chars: Math.max(4, Math.min(30, Number(e.target.value) || 12)) })}
                />
              </div>

              <div className="form-row">
                <div className="form-label">确定性校验开关</div>
                <label className="check-line">
                  <input
                    type="checkbox"
                    checked={rules.check_mixed_spacing}
                    onChange={(e) => setRules({ ...rules, check_mixed_spacing: e.target.checked })}
                  />
                  <span>强制检查中英文 / 数字混排空格</span>
                </label>
                <label className="check-line">
                  <input
                    type="checkbox"
                    checked={rules.require_recovery_hint}
                    onChange={(e) => setRules({ ...rules, require_recovery_hint: e.target.checked })}
                  />
                  <span>强制报错文案包含可执行的恢复引导动作</span>
                </label>
              </div>

              <div className="form-row">
                <label className="form-label">团队补充风格规范（可选，直接注入大模型 System Prompt）</label>
                <textarea
                  className="textarea"
                  placeholder="例如：面向海外 C 端用户，英文采用美式拼写；语气简洁专业，不滥用感叹号。"
                  value={rules.custom_prompt_notes}
                  onChange={(e) => setRules({ ...rules, custom_prompt_notes: e.target.value })}
                />
              </div>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}
