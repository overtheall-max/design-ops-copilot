from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.api import create_app
from backend.config import Settings


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        llm_base_url="https://api.deepseek.com/v1",
        llm_api_key="",
        llm_model="deepseek-chat",
        llm_timeout_seconds=10.0,
        llm_batch_size=12,
        llm_max_retries=2,
        feishu_app_id="",
        feishu_app_secret="",
        feishu_bitable_app_token="",
        feishu_bitable_table_id="",
        feishu_base_url="https://open.feishu.cn/open-apis",
        host="127.0.0.1",
        port=8787,
        manual_seconds_per_node=45.0,
        db_path=tmp_path / "e2e.db",
    )


def test_full_api_sample_flow_and_dry_run_sync(tmp_path: Path) -> None:
    app = create_app(settings=_test_settings(tmp_path))
    client = TestClient(app)

    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert h.json()["version"] == "2.0.0"
    assert h.json()["llm_configured"] is False

    # Explicit live request must fail cleanly when unconfigured
    bad_live = client.post("/api/runs/sample?mode=live")
    assert bad_live.status_code == 400

    # Auto/demo runs the built-in 48-node sample
    run_resp = client.post("/api/runs/sample?mode=auto")
    assert run_resp.status_code == 200
    run_data = run_resp.json()
    assert run_data["execution_mode"] == "demo"
    assert run_data["metrics"]["total_nodes"] == 48
    assert run_data["metrics"]["final_pass_rate"] == 100.0
    assert run_data["metrics"]["high_risk_count"] > 0
    assert len(run_data["items"]) == 48
    assert all(lg["status"] == "passed" and not lg["errors"] for lg in run_data["attempt_logs"])
    run_id = run_data["run_id"]

    # Persistence check
    fetched = client.get(f"/api/runs/{run_id}")
    assert fetched.status_code == 200
    assert fetched.json()["run_id"] == run_id

    # Dry-run Feishu sync
    sync_resp = client.post(f"/api/runs/{run_id}/sync-feishu", json={"dry_run": True})
    assert sync_resp.status_code == 200
    sync_data = sync_resp.json()
    assert sync_data["mode"] == "dry_run"
    assert sync_data["created_count"] == 48
    assert len(sync_data["sample_payload"]) == 5

    # Feishu interactive card preview
    card_resp = client.post(f"/api/runs/{run_id}/notify-feishu", json={"dry_run": True})
    assert card_resp.status_code == 200
    assert card_resp.json()["card_payload"]["msg_type"] == "interactive"

    # CSV & JSON exports
    csv_resp = client.get(f"/api/runs/{run_id}/export?format=csv")
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel
    assert len(csv_resp.text.strip().splitlines()) == 49  # header + 48 rows

    json_resp = client.get(f"/api/runs/{run_id}/export?format=json")
    assert json_resp.status_code == 200
    assert json_resp.json()["run_id"] == run_id

    # Mark applied persists to SQLite
    first_key = run_data["items"][0]["node_key"]
    mark_resp = client.post("/api/feishu/mark-applied", json={"node_keys": [first_key], "run_id": run_id})
    assert mark_resp.status_code == 200
    assert mark_resp.json()["local_updated"] == 1
    reloaded = client.get(f"/api/runs/{run_id}").json()
    assert reloaded["items"][0]["applied_to_figma"] is True

    # Dashboard summary aggregates persisted run
    dash = client.get("/api/dashboard/summary")
    assert dash.status_code == 200
    assert dash.json()["local"]["total_runs"] == 1
    assert dash.json()["local"]["total_nodes_processed"] == 48


def test_dynamic_rules_glossary_persistence_and_application(tmp_path: Path) -> None:
    app = create_app(settings=_test_settings(tmp_path))
    client = TestClient(app)

    rules = client.get("/api/rules").json()
    assert "登陆" in rules["glossary"]

    # Add custom company-specific forbidden term & save
    rules["glossary"]["马上购买"] = "立即购买"
    rules["max_button_chars"] = 10
    saved = client.put("/api/rules", json=rules)
    assert saved.status_code == 200
    assert saved.json()["glossary"]["马上购买"] == "立即购买"

    # Run extract with custom term -> caught & normalized automatically!
    extract = client.post(
        "/api/runs/extract",
        json={
            "project_name": "电商大促页",
            "source": "figma-plugin",
            "mode": "demo",
            "nodes": [
                {
                    "node_id": "9:1",
                    "page_name": "活动页",
                    "frame_name": "CTA_Btn",
                    "layer_path": "Hero/CTA_Btn",
                    "text": "马上购买",
                }
            ],
        },
    )
    assert extract.status_code == 200
    item = extract.json()["items"][0]
    assert item["normalized_zh"] == "立即购买"
    assert "term_inconsistent" in item["issue_codes"]

    # Reset restores default glossary
    reset = client.post("/api/rules/reset")
    assert reset.status_code == 200
    assert "马上购买" not in reset.json()["glossary"]
