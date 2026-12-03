from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Settings
from .schemas import AuditedNodeRecord, FeishuSyncResult

REQUIRED_BITABLE_FIELDS = [
    "node_key",
    "页面",
    "画板",
    "原始文案",
    "文案类型",
    "风险等级",
    "问题标签",
    "规范中文",
    "英文初译",
    "修改建议",
    "校验状态",
    "更新时间",
]


def record_to_feishu_fields(record: AuditedNodeRecord, updated_at: str) -> dict[str, Any]:
    return {
        "node_key": record.node_key,
        "页面": record.page_name,
        "画板": record.frame_name,
        "原始文案": record.original_text,
        "文案类型": record.category.value,
        "风险等级": record.risk_level.value,
        "问题标签": ", ".join(c.value for c in record.issue_codes),
        "规范中文": record.normalized_zh,
        "英文初译": record.en_translation,
        "修改建议": record.suggestion,
        "校验状态": record.validation_status,
        "更新时间": updated_at,
    }


class FeishuBitableClient:
    """Real Feishu Open Platform Bitable adapter with TTL token cache & idempotent upsert."""

    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._external_client = http_client
        self._token: str | None = None
        self._token_expires_at: float = 0.0

    def _get_client(self) -> tuple[httpx.Client, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return httpx.Client(timeout=20.0), True

    def get_tenant_access_token(self, force_refresh: bool = False) -> str:
        now = time.time()
        if not force_refresh and self._token and now < self._token_expires_at - 120:
            return self._token

        client, should_close = self._get_client()
        try:
            resp = client.post(
                f"{self.settings.feishu_base_url}/auth/v3/tenant_access_token/internal",
                json={
                    "app_id": self.settings.feishu_app_id,
                    "app_secret": self.settings.feishu_app_secret,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code", -1) != 0:
                raise RuntimeError(f"飞书鉴权失败: code={data.get('code')} msg={data.get('msg')}")
            self._token = str(data["tenant_access_token"])
            expire = int(data.get("expire", 7200))
            self._token_expires_at = now + expire
            return self._token
        finally:
            if should_close:
                client.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.get_tenant_access_token()}",
            "Content-Type": "application/json; charset=utf-8",
        }

    def list_records(self) -> list[dict[str, Any]]:
        client, should_close = self._get_client()
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        url = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/records"
        )
        try:
            while True:
                params: dict[str, Any] = {"page_size": 500}
                if page_token:
                    params["page_token"] = page_token
                resp = client.get(url, headers=self._headers(), params=params)
                resp.raise_for_status()
                body = resp.json()
                if body.get("code", -1) != 0:
                    raise RuntimeError(f"读取多维表格失败: code={body.get('code')} msg={body.get('msg')}")
                data = body.get("data") or {}
                items.extend(data.get("items") or [])
                if not data.get("has_more"):
                    break
                page_token = data.get("page_token")
            return items
        finally:
            if should_close:
                client.close()

    def list_field_names(self) -> list[str]:
        client, should_close = self._get_client()
        url = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/fields"
        )
        try:
            resp = client.get(url, headers=self._headers(), params={"page_size": 100})
            resp.raise_for_status()
            body = resp.json()
            if body.get("code", -1) != 0:
                raise RuntimeError(f"读取表字段失败: code={body.get('code')} msg={body.get('msg')}")
            items = (body.get("data") or {}).get("items") or []
            return [str(it.get("field_name", "")) for it in items]
        finally:
            if should_close:
                client.close()

    def ensure_required_fields(self) -> list[str]:
        """Auto-create missing text columns in Feishu Bitable so setup takes seconds."""
        existing = set(self.list_field_names())
        missing = [f for f in REQUIRED_BITABLE_FIELDS if f not in existing]
        if not missing:
            return []
        client, should_close = self._get_client()
        url = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/fields"
        )
        created: list[str] = []
        try:
            for field_name in missing:
                resp = client.post(
                    url,
                    headers=self._headers(),
                    json={"field_name": field_name, "type": 1},  # type 1 = Text
                )
                resp.raise_for_status()
                body = resp.json()
                if body.get("code", -1) != 0:
                    raise RuntimeError(f"创建字段 {field_name} 失败: {body.get('msg')}")
                created.append(field_name)
            return created
        finally:
            if should_close:
                client.close()

    def test_connection(self) -> dict[str, Any]:
        if not self.settings.feishu_configured:
            return {
                "ok": False,
                "configured": False,
                "message": "尚未配置飞书应用与多维表格参数，请在 .env 中补齐 FEISHU_* 字段。",
            }
        try:
            fields = self.list_field_names()
            missing = [f for f in REQUIRED_BITABLE_FIELDS if f not in set(fields)]
            return {
                "ok": True,
                "configured": True,
                "table_id": self.settings.feishu_bitable_table_id,
                "existing_fields_count": len(fields),
                "missing_fields": missing,
            }
        except Exception as exc:
            return {
                "ok": False,
                "configured": True,
                "message": f"飞书多维表格连通失败: {exc}",
            }

    def sync_records(self, run_id: str, records: list[AuditedNodeRecord], dry_run: bool = False) -> FeishuSyncResult:
        synced_at = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        mapped = [(r.node_key, record_to_feishu_fields(r, synced_at)) for r in records]

        if dry_run or not self.settings.feishu_configured:
            mode = "dry_run"
            note = None if dry_run else "未配置飞书密钥，已自动以 dry_run 预览同步数据结构（未写入远端）。"
            return FeishuSyncResult(
                run_id=run_id,
                mode=mode,
                table_id=self.settings.feishu_bitable_table_id or "dry-run-preview",
                existing_matched=0,
                created_count=len(mapped),
                updated_count=0,
                skipped_count=0,
                synced_at=synced_at,
                sample_payload=[fields for _, fields in mapped[:5]],
                error=note,
            )

        self.ensure_required_fields()
        existing_items = self.list_records()
        existing_by_key: dict[str, str] = {}
        for item in existing_items:
            fields = item.get("fields") or {}
            nk = fields.get("node_key")
            if isinstance(nk, list) and nk:
                nk = nk[0].get("text") if isinstance(nk[0], dict) else str(nk[0])
            if nk and item.get("record_id"):
                existing_by_key[str(nk)] = str(item["record_id"])

        to_create: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        for nk, fields in mapped:
            if nk in existing_by_key:
                to_update.append({"record_id": existing_by_key[nk], "fields": fields})
            else:
                to_create.append({"fields": fields})

        client, should_close = self._get_client()
        base = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/records"
        )
        try:
            for i in range(0, len(to_create), 500):
                resp = client.post(
                    f"{base}/batch_create",
                    headers=self._headers(),
                    json={"records": to_create[i : i + 500]},
                )
                resp.raise_for_status()
                body = resp.json()
                if body.get("code", -1) != 0:
                    raise RuntimeError(f"batch_create 失败: {body.get('msg')}")

            for i in range(0, len(to_update), 500):
                resp = client.post(
                    f"{base}/batch_update",
                    headers=self._headers(),
                    json={"records": to_update[i : i + 500]},
                )
                resp.raise_for_status()
                body = resp.json()
                if body.get("code", -1) != 0:
                    raise RuntimeError(f"batch_update 失败: {body.get('msg')}")
        finally:
            if should_close:
                client.close()

        return FeishuSyncResult(
            run_id=run_id,
            mode="live",
            table_id=self.settings.feishu_bitable_table_id,
            existing_matched=len(to_update),
            created_count=len(to_create),
            updated_count=len(to_update),
            skipped_count=0,
            synced_at=synced_at,
            sample_payload=[fields for _, fields in mapped[:5]],
        )

    def summarize_bitable(self) -> dict[str, Any]:
        if not self.settings.feishu_configured:
            return {
                "live": False,
                "total_records": 0,
                "by_risk": {},
                "by_page": {},
                "message": "尚未配置飞书多维表格凭证。",
            }
        items = self.list_records()
        by_risk: Counter[str] = Counter()
        by_page: Counter[str] = Counter()
        for item in items:
            fields = item.get("fields") or {}
            risk = str(fields.get("风险等级") or "unknown")
            page = str(fields.get("页面") or "未分组")
            by_risk[risk] += 1
            by_page[page] += 1
        return {
            "live": True,
            "table_id": self.settings.feishu_bitable_table_id,
            "total_records": len(items),
            "by_risk": dict(by_risk),
            "by_page": dict(by_page),
        }
