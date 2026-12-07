from __future__ import annotations

import csv
import io
import json
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import FRONTEND_DIST_DIR, SAMPLES_DIR, Settings, load_settings
from .feishu_client import FeishuBitableClient
from .llm_extractor import DesignCopyExtractor, LLMExtractionError
from .schemas import (
    AuditRulesConfig,
    AuditedNodeRecord,
    ExtractRunRequest,
    FeishuMarkAppliedRequest,
    FeishuNotifyRequest,
    FeishuSyncRequest,
)
from .storage import RunStore


def create_app(
    settings: Settings | None = None,
    extractor: DesignCopyExtractor | None = None,
    feishu_client: FeishuBitableClient | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    store = RunStore(cfg.db_path)
    llm = extractor or DesignCopyExtractor(cfg)
    feishu = feishu_client or FeishuBitableClient(cfg)

    app = FastAPI(
        title="Design Ops Copilot",
        version="2.0.0",
        description="Figma 双向插件 -> 大模型 Function Calling 结构化审计与自动校验 -> 飞书多维表格彩色字段双向同步与群卡片 -> React 提效看板",
    )

    # Allow Figma Plugin UI (origin: null) and local Vite dev server
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": "2.0.0",
            **cfg.public_status(),
        }

    # --- Dynamic glossary & lint rules ---
    @app.get("/api/rules")
    def get_rules() -> dict[str, Any]:
        return store.get_rules().model_dump(mode="json")

    @app.put("/api/rules")
    def update_rules(rules: AuditRulesConfig) -> dict[str, Any]:
        saved = store.save_rules(rules)
        return saved.model_dump(mode="json")

    @app.post("/api/rules/reset")
    def reset_rules() -> dict[str, Any]:
        return store.reset_rules().model_dump(mode="json")

    # --- Connectivity & Feishu 2-way operations ---
    @app.post("/api/connections/llm")
    def test_llm() -> dict[str, Any]:
        return llm.test_llm_connection()

    @app.post("/api/connections/feishu")
    def test_feishu() -> dict[str, Any]:
        return feishu.test_connection()

    @app.get("/api/dashboard/summary")
    def dashboard_summary() -> dict[str, Any]:
        return {
            "local": store.dashboard_summary(),
            "config": cfg.public_status(),
        }

    @app.get("/api/feishu/summary")
    def feishu_summary() -> dict[str, Any]:
        try:
            return feishu.summarize_bitable()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"拉取飞书多维表格汇总失败: {exc}") from exc

    @app.get("/api/feishu/pull")
    def feishu_pull() -> dict[str, Any]:
        try:
            return feishu.pull_approved_copy()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"拉取飞书多维表格定稿失败: {exc}") from exc

    @app.post("/api/feishu/upgrade-schema")
    def feishu_upgrade_schema() -> dict[str, Any]:
        try:
            return feishu.upgrade_select_fields()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"升级飞书多维表格字段类型失败: {exc}") from exc

    @app.post("/api/feishu/mark-applied")
    def feishu_mark_applied(req: FeishuMarkAppliedRequest) -> dict[str, Any]:
        local_updated = store.mark_items_applied(req.node_keys, run_id=req.run_id)
        try:
            remote_res = feishu.mark_applied_to_figma(req.node_keys)
        except Exception as exc:
            remote_res = {"live": False, "updated_count": 0, "error": str(exc)}
        return {
            "ok": remote_res.get("error") is None,
            "local_updated": local_updated,
            "feishu": remote_res,
        }

    # --- Audit runs ---
    @app.get("/api/runs")
    def list_runs(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
        return {"runs": store.list_runs(limit=limit)}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        data = store.get_run(run_id)
        if not data:
            raise HTTPException(status_code=404, detail=f"未找到运行记录: {run_id}")
        return data

    @app.post("/api/runs/extract")
    def extract_run(req: ExtractRunRequest) -> dict[str, Any]:
        active_rules = store.get_rules()
        try:
            res = llm.extract(req.nodes, mode=req.mode, rules=active_rules)
        except LLMExtractionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"抽取执行失败: {exc}") from exc

        run_id = store.save_run(
            project_name=req.project_name,
            source=req.source,
            execution_mode=res.execution_mode,
            model_used=res.model_used,
            records=res.records,
            attempt_logs=res.attempt_logs,
            metrics=res.metrics,
        )
        return store.get_run(run_id)  # type: ignore[return-value]

    @app.post("/api/runs/sample")
    def run_sample(mode: str = Query(default="auto", pattern="^(auto|live|demo)$")) -> dict[str, Any]:
        sample_file = SAMPLES_DIR / "insta360_studio_export.json"
        if not sample_file.exists():
            raise HTTPException(status_code=404, detail="未找到内置样本文件")
        raw = json.loads(sample_file.read_text(encoding="utf-8"))
        req = ExtractRunRequest(**raw, mode=mode)
        return extract_run(req)

    @app.post("/api/runs/{run_id}/sync-feishu")
    def sync_feishu(run_id: str, req: FeishuSyncRequest | None = None) -> dict[str, Any]:
        run_data = store.get_run(run_id)
        if not run_data:
            raise HTTPException(status_code=404, detail=f"未找到运行记录: {run_id}")
        dry_run = bool(req.dry_run) if req else False
        records = [AuditedNodeRecord.model_validate(item) for item in run_data["items"]]
        try:
            result = feishu.sync_records(run_id=run_id, records=records, dry_run=dry_run)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"同步飞书多维表格失败: {exc}") from exc
        store.record_feishu_sync(run_id, result)
        return result.model_dump(mode="json")

    @app.post("/api/runs/{run_id}/notify-feishu")
    def notify_feishu(run_id: str, req: FeishuNotifyRequest | None = None) -> dict[str, Any]:
        run_data = store.get_run(run_id)
        if not run_data:
            raise HTTPException(status_code=404, detail=f"未找到运行记录: {run_id}")
        dry_run = bool(req.dry_run) if req else False
        try:
            return feishu.send_webhook_card(
                run_detail=run_data,
                sync_result=run_data.get("last_feishu_sync"),
                dry_run=dry_run,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"发送飞书群卡片失败: {exc}") from exc

    @app.get("/api/runs/{run_id}/export")
    def export_run(run_id: str, format: str = Query(default="csv", pattern="^(csv|json)$")) -> Response:
        run_data = store.get_run(run_id)
        if not run_data:
            raise HTTPException(status_code=404, detail=f"未找到运行记录: {run_id}")

        if format == "json":
            return Response(
                content=json.dumps(run_data, ensure_ascii=False, indent=2).encode("utf-8"),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{run_id}.json"'},
            )

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "node_key",
                "页面",
                "画板",
                "图层路径",
                "原始文案",
                "文案类型",
                "风险等级",
                "问题标签",
                "规范中文",
                "英文初译",
                "修改建议",
                "校验状态",
                "置信度",
                "已回写Figma",
            ]
        )
        for it in run_data["items"]:
            writer.writerow(
                [
                    it["node_key"],
                    it["page_name"],
                    it["frame_name"],
                    it["layer_path"],
                    it["original_text"],
                    it["category"],
                    it["risk_level"],
                    ", ".join(it["issue_codes"]),
                    it["normalized_zh"],
                    it["en_translation"],
                    it["suggestion"],
                    it["validation_status"],
                    it["confidence"],
                    "是" if it.get("applied_to_figma") else "否",
                ]
            )
        # UTF-8 with BOM so Excel on macOS/Windows displays Chinese cleanly
        return Response(
            content=buf.getvalue().encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{run_id}.csv"'},
        )

    # Serve built React dashboard if available
    if FRONTEND_DIST_DIR.is_dir():
        assets_dir = FRONTEND_DIST_DIR / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(FRONTEND_DIST_DIR / "index.html")

    return app


app = create_app()
