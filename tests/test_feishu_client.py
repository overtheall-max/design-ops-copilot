from __future__ import annotations

import json
from pathlib import Path

import httpx

from backend.config import Settings
from backend.feishu_client import FeishuBitableClient, REQUIRED_BITABLE_FIELDS
from backend.schemas import AuditedNodeRecord, CopyCategory, IssueCode, RiskLevel


def _feishu_settings(tmp_path: Path, webhook_url: str = "") -> Settings:
    return Settings(
        llm_base_url="",
        llm_api_key="",
        llm_model="",
        llm_timeout_seconds=10.0,
        llm_batch_size=12,
        llm_max_retries=2,
        feishu_app_id="cli_real_app",
        feishu_app_secret="sec_real_secret",
        feishu_bitable_app_token="bascn_real_app",
        feishu_bitable_table_id="tbl_real_table",
        feishu_base_url="https://mock-feishu.local/open-apis",
        feishu_webhook_url=webhook_url,
        host="127.0.0.1",
        port=8787,
        manual_seconds_per_node=45.0,
        db_path=tmp_path / "test.db",
    )


def _sample_record(node_id: str, frame: str, text: str) -> AuditedNodeRecord:
    return AuditedNodeRecord(
        node_key=f"{frame}::{node_id}",
        node_id=node_id,
        page_name="相机控制页",
        frame_name=frame,
        layer_path="Action/Btn",
        original_text=text,
        category=CopyCategory.button,
        risk_level=RiskLevel.medium,
        issue_codes=[IssueCode.term_inconsistent],
        normalized_zh="立即登录账号",
        en_translation="Sign In",
        suggestion="统一登录/账号术语",
        confidence=0.95,
        validation_status="first_pass",
        validation_notes=[],
    )


def test_feishu_token_cache_field_creation_and_idempotent_upsert(tmp_path: Path) -> None:
    auth_calls = 0
    created_field_specs: list[dict] = []
    upgraded_fields: list[str] = []
    batch_create_payloads: list[dict] = []
    batch_update_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        path = request.url.path
        if path.endswith("/auth/v3/tenant_access_token/internal"):
            auth_calls += 1
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-cached-token", "expire": 7200})

        assert request.headers.get("Authorization") == "Bearer t-cached-token"

        if path.endswith("/fields") and request.method == "GET":
            # Pretend "已回写Figma" and "更新时间" are missing, and "风险等级" is legacy type=1 Text
            existing = []
            for idx, f in enumerate(REQUIRED_BITABLE_FIELDS):
                if f in ("已回写Figma", "更新时间"):
                    continue
                existing.append({"field_id": f"fld_{idx}", "field_name": f, "type": 1 if f == "风险等级" else 3})
            return httpx.Response(200, json={"code": 0, "data": {"items": existing}})

        if path.endswith("/fields") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            created_field_specs.append(body)
            return httpx.Response(200, json={"code": 0, "data": {"field_id": "fld_new"}})

        if "/fields/fld_" in path and request.method == "PUT":
            body = json.loads(request.content.decode("utf-8"))
            upgraded_fields.append(body["field_name"])
            assert body["type"] == 3
            return httpx.Response(200, json={"code": 0, "data": {"field": body}})

        if path.endswith("/records") and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "has_more": False,
                        "items": [
                            {
                                "record_id": "rec_existing_1",
                                "fields": {
                                    "node_key": "Camera::101:1",
                                    "页面": "相机控制页",
                                    "画板": "Camera",
                                    "原始文案": "旧文案",
                                    "规范中文": "立即登录账号",
                                    "最终定稿": "登录账号",
                                    "英文初译": "Sign In",
                                    "风险等级": "高风险",
                                    "已回写Figma": False,
                                },
                            }
                        ],
                    },
                },
            )

        if path.endswith("/records/batch_create"):
            body = json.loads(request.content.decode("utf-8"))
            batch_create_payloads.append(body)
            return httpx.Response(200, json={"code": 0, "data": {"records": body["records"]}})

        if path.endswith("/records/batch_update"):
            body = json.loads(request.content.decode("utf-8"))
            batch_update_payloads.append(body)
            return httpx.Response(200, json={"code": 0, "data": {"records": body["records"]}})

        raise AssertionError(f"Unexpected call: {request.method} {path}")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        fs = FeishuBitableClient(_feishu_settings(tmp_path), http_client=http_client)
        records = [
            _sample_record("101:1", "Camera", "旧文案"),  # exists -> update (must preserve 最终定稿!)
            _sample_record("101:2", "Camera", "新文案"),  # new -> create
        ]
        res = fs.sync_records("run-1", records, dry_run=False)
        pulled = fs.pull_approved_copy()
        marked = fs.mark_applied_to_figma(["Camera::101:1"])
        upgraded = fs.upgrade_select_fields()
        summary = fs.summarize_bitable()

    assert auth_calls == 1
    assert {s["field_name"]: s["type"] for s in created_field_specs} == {"已回写Figma": 7, "更新时间": 1}
    assert res.mode == "live"
    assert res.updated_count == 1
    assert res.created_count == 1
    assert batch_update_payloads[0]["records"][0]["record_id"] == "rec_existing_1"
    # Critical v2 guarantee: re-sync update must NOT overwrite human-edited 最终定稿!
    assert "最终定稿" not in batch_update_payloads[0]["records"][0]["fields"]
    assert batch_create_payloads[0]["records"][0]["fields"]["node_key"] == "Camera::101:2"
    assert batch_create_payloads[0]["records"][0]["fields"]["风险等级"] == "中风险"

    # Pull approved copy picks human override
    assert pulled["live"] is True
    assert pulled["human_overrides"] == 1
    assert pulled["records"][0]["approved_zh"] == "登录账号"
    assert pulled["records"][0]["node_id"] == "101:1"

    # Mark applied updates Checkbox field
    assert marked["updated_count"] == 1
    assert batch_update_payloads[1]["records"][0]["fields"] == {"已回写Figma": True}

    # Legacy text field upgraded to colored single-select
    assert upgraded["ok"] is True
    assert upgraded_fields == ["风险等级"]

    # Summary normalizes Chinese label back to canonical risk key
    assert summary["live"] is True
    assert summary["total_records"] == 1
    assert summary["by_risk"]["high"] == 1


def test_feishu_webhook_card_dry_run_and_live(tmp_path: Path) -> None:
    sent_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    run_detail = {
        "run_id": "run-demo",
        "project_name": "InstaStudio 4.2",
        "model_used": "deepseek-chat",
        "metrics": {
            "total_nodes": 48,
            "high_risk_count": 2,
            "medium_risk_count": 3,
            "low_risk_count": 1,
            "pass_count": 42,
            "wall_time_ms": 15600,
            "time_saved_seconds": 2144.4,
            "final_pass_rate": 100.0,
        },
        "items": [
            {
                "page_name": "相机控制页",
                "frame_name": "Main",
                "original_text": "当前WIFI信号较弱",
                "normalized_zh": "当前 Wi-Fi 信号较弱",
                "risk_level": "high",
            }
        ],
    }

    # Unconfigured webhook returns dry_run card preview cleanly
    fs_dry = FeishuBitableClient(_feishu_settings(tmp_path, webhook_url=""))
    dry_res = fs_dry.send_webhook_card(run_detail)
    assert dry_res["mode"] == "dry_run"
    assert dry_res["card_payload"]["msg_type"] == "interactive"
    assert dry_res["card_payload"]["card"]["header"]["template"] == "red"

    # Configured webhook sends live HTTP POST
    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        fs_live = FeishuBitableClient(
            _feishu_settings(tmp_path, webhook_url="https://mock-feishu.local/open-apis/bot/v2/hook/abc"),
            http_client=http_client,
        )
        live_res = fs_live.send_webhook_card(run_detail)
    assert live_res["mode"] == "live"
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["msg_type"] == "interactive"
