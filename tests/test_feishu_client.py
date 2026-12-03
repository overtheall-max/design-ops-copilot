from __future__ import annotations

import json
from pathlib import Path

import httpx

from backend.config import Settings
from backend.feishu_client import FeishuBitableClient, REQUIRED_BITABLE_FIELDS
from backend.schemas import AuditedNodeRecord, CopyCategory, IssueCode, RiskLevel


def _feishu_settings(tmp_path: Path) -> Settings:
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
    created_fields: list[str] = []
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
            # Pretend "更新时间" is missing
            existing = [{"field_name": f} for f in REQUIRED_BITABLE_FIELDS if f != "更新时间"]
            return httpx.Response(200, json={"code": 0, "data": {"items": existing}})

        if path.endswith("/fields") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            created_fields.append(body["field_name"])
            return httpx.Response(200, json={"code": 0, "data": {"field_id": "fld_new"}})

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
                                    "风险等级": "high",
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
            _sample_record("101:1", "Camera", "旧文案"),  # exists -> update
            _sample_record("101:2", "Camera", "新文案"),  # new -> create
        ]
        res = fs.sync_records("run-1", records, dry_run=False)
        summary = fs.summarize_bitable()

    assert auth_calls == 1  # cached across fields + list + batch_create + batch_update + summarize!
    assert created_fields == ["更新时间"]
    assert res.mode == "live"
    assert res.updated_count == 1
    assert res.created_count == 1
    assert batch_update_payloads[0]["records"][0]["record_id"] == "rec_existing_1"
    assert batch_create_payloads[0]["records"][0]["fields"]["node_key"] == "Camera::101:2"
    assert summary["live"] is True
    assert summary["total_records"] == 1
    assert summary["by_risk"]["high"] == 1
