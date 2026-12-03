from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Settings
from .schemas import AuditedNodeRecord, FeishuSyncResult

RISK_TO_LABEL: dict[str, str] = {
    "high": "高风险",
    "medium": "中风险",
    "low": "低风险",
    "pass": "通过",
}

LABEL_TO_RISK: dict[str, str] = {
    "高风险": "high",
    "中风险": "medium",
    "低风险": "low",
    "通过": "pass",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "pass": "pass",
}

VALIDATION_TO_LABEL: dict[str, str] = {
    "first_pass": "首轮通过",
    "repaired_on_retry": "重试修复",
    "fallback_rule": "规则兜底",
    "failed_validation": "待人工复核",
}

REQUIRED_BITABLE_FIELD_SPECS: list[dict[str, Any]] = [
    {"field_name": "node_key", "type": 1},
    {"field_name": "页面", "type": 1},
    {"field_name": "画板", "type": 1},
    {"field_name": "原始文案", "type": 1},
    {
        "field_name": "文案类型",
        "type": 3,
        "property": {
            "options": [
                {"name": "button", "color": 0},
                {"name": "title", "color": 1},
                {"name": "body", "color": 2},
                {"name": "tooltip", "color": 3},
                {"name": "error", "color": 4},
                {"name": "label", "color": 5},
                {"name": "navigation", "color": 6},
            ]
        },
    },
    {
        "field_name": "风险等级",
        "type": 3,
        "property": {
            "options": [
                {"name": "高风险", "color": 4},
                {"name": "中风险", "color": 3},
                {"name": "低风险", "color": 1},
                {"name": "通过", "color": 2},
            ]
        },
    },
    {"field_name": "问题标签", "type": 1},
    {"field_name": "规范中文", "type": 1},
    {"field_name": "最终定稿", "type": 1},
    {"field_name": "英文初译", "type": 1},
    {"field_name": "修改建议", "type": 1},
    {
        "field_name": "校验状态",
        "type": 3,
        "property": {
            "options": [
                {"name": "首轮通过", "color": 2},
                {"name": "重试修复", "color": 1},
                {"name": "规则兜底", "color": 3},
                {"name": "待人工复核", "color": 4},
            ]
        },
    },
    {"field_name": "已回写Figma", "type": 7},
    {"field_name": "更新时间", "type": 1},
]

REQUIRED_BITABLE_FIELDS: list[str] = [spec["field_name"] for spec in REQUIRED_BITABLE_FIELD_SPECS]
_SELECT_SPEC_BY_NAME: dict[str, dict[str, Any]] = {
    spec["field_name"]: spec for spec in REQUIRED_BITABLE_FIELD_SPECS if spec["type"] == 3
}


def _extract_cell_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        parts: list[str] = []
        for elem in val:
            if isinstance(elem, dict) and "text" in elem:
                parts.append(str(elem["text"]))
            else:
                parts.append(str(elem))
        return "".join(parts).strip()
    return str(val).strip()


def record_to_feishu_fields(
    record: AuditedNodeRecord,
    updated_at: str,
    *,
    is_update: bool = False,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "node_key": record.node_key,
        "页面": record.page_name,
        "画板": record.frame_name,
        "原始文案": record.original_text,
        "文案类型": record.category.value,
        "风险等级": RISK_TO_LABEL.get(record.risk_level.value, record.risk_level.value),
        "问题标签": ", ".join(c.value for c in record.issue_codes),
        "规范中文": record.normalized_zh,
        "英文初译": record.en_translation,
        "修改建议": record.suggestion,
        "校验状态": VALIDATION_TO_LABEL.get(record.validation_status, record.validation_status),
        "更新时间": updated_at,
    }
    # On create, initialize 最终定稿 & 已回写Figma; on update, preserve human-edited 最终定稿!
    if not is_update:
        fields["最终定稿"] = ""
        fields["已回写Figma"] = bool(record.applied_to_figma)
    return fields


def build_feishu_card_payload(
    run_detail: dict[str, Any],
    sync_result: dict[str, Any] | None = None,
    bitable_url: str | None = None,
) -> dict[str, Any]:
    """Build a Feishu Custom Bot Interactive Card summarizing an AI copy audit run."""
    metrics = run_detail.get("metrics") or {}
    items = run_detail.get("items") or []
    high_items = [it for it in items if it.get("risk_level") == "high"][:5]

    total = metrics.get("total_nodes", len(items))
    high_n = metrics.get("high_risk_count", 0)
    med_n = metrics.get("medium_risk_count", 0)
    low_n = metrics.get("low_risk_count", 0)
    pass_n = metrics.get("pass_count", 0)
    wall_s = round((metrics.get("wall_time_ms") or 0) / 1000.0, 2)
    saved_min = round((metrics.get("time_saved_seconds") or 0) / 60.0, 1)
    pass_rate = metrics.get("final_pass_rate", 100.0)

    header_template = "red" if high_n > 0 else "green"
    sync_line = "尚未同步多维表格"
    if sync_result:
        if sync_result.get("mode") == "live":
            sync_line = f"已幂等写入飞书多维表格（新建 {sync_result.get('created_count', 0)} / 更新 {sync_result.get('updated_count', 0)}）"
        else:
            sync_line = f"Dry-Run 预览 {sync_result.get('created_count', 0)} 条"

    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "fields": [
                {"is_short": True, "text": {"tag": "lark_md", "content": f"**审核规模**\n{total} 个 Figma 节点"}},
                {"is_short": True, "text": {"tag": "lark_md", "content": f"**实测耗时 / 提效**\n{wall_s}s（省约 {saved_min} 分钟）"}},
                {"is_short": True, "text": {"tag": "lark_md", "content": f"**风险分布**\n高 {high_n} · 中 {med_n} · 低 {low_n} · 通过 {pass_n}"}},
                {"is_short": True, "text": {"tag": "lark_md", "content": f"**Schema 自动校验**\n通过率 {pass_rate}%（{run_detail.get('model_used', '-')}）"}},
            ],
        },
        {"tag": "hr"},
    ]

    if high_items:
        lines = [
            f"- **{it.get('page_name', '')} / {it.get('frame_name', '')}**：`{it.get('original_text', '')}` -> **{it.get('normalized_zh', '')}**"
            for it in high_items
        ]
        elements.append(
            {
                "tag": "markdown",
                "content": "**高风险文案 Top 5（建议优先回写 Figma）：**\n" + "\n".join(lines),
            }
        )
    else:
        elements.append({"tag": "markdown", "content": "**本次走查未发现高风险文案，可直接推进设计交付。**"})

    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": f"项目：{run_detail.get('project_name', '')} ｜ {sync_line}",
                }
            ],
        }
    )

    if bitable_url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "打开飞书多维表格查看明细"},
                        "type": "primary",
                        "url": bitable_url,
                    }
                ],
            }
        )

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": header_template,
                "title": {
                    "tag": "plain_text",
                    "content": f"Design Ops Copilot 文案走查报告（高风险 {high_n} 项）",
                },
            },
            "elements": elements,
        },
    }


class FeishuBitableClient:
    """Real Feishu Open Platform Bitable adapter with TTL token cache, colored select schema, 2-way pull & card webhook."""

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

    def list_fields_meta(self) -> list[dict[str, Any]]:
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
            return (body.get("data") or {}).get("items") or []
        finally:
            if should_close:
                client.close()

    def list_field_names(self) -> list[str]:
        return [str(it.get("field_name", "")) for it in self.list_fields_meta()]

    def ensure_required_fields(self) -> list[str]:
        """Auto-create missing columns with native colored Single-Select & Checkbox types."""
        existing = set(self.list_field_names())
        missing_specs = [spec for spec in REQUIRED_BITABLE_FIELD_SPECS if spec["field_name"] not in existing]
        if not missing_specs:
            return []
        client, should_close = self._get_client()
        url = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/fields"
        )
        created: list[str] = []
        try:
            for spec in missing_specs:
                resp = client.post(url, headers=self._headers(), json=spec)
                resp.raise_for_status()
                body = resp.json()
                if body.get("code", -1) != 0:
                    raise RuntimeError(f"创建字段 {spec['field_name']} 失败: {body.get('msg')}")
                created.append(spec["field_name"])
            return created
        finally:
            if should_close:
                client.close()

    def upgrade_select_fields(self) -> dict[str, Any]:
        """Upgrade legacy plain-text Risk/Category/Validation columns in-place to colored Single-Select (type=3)."""
        if not self.settings.feishu_configured:
            return {"ok": False, "upgraded": [], "message": "尚未配置飞书多维表格凭证。"}

        fields_meta = self.list_fields_meta()
        upgraded: list[str] = []
        client, should_close = self._get_client()
        base_url = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/fields"
        )
        try:
            for meta in fields_meta:
                fname = str(meta.get("field_name", ""))
                fid = str(meta.get("field_id", ""))
                ftype = meta.get("type")
                if fname in _SELECT_SPEC_BY_NAME and fid and ftype == 1:
                    spec = _SELECT_SPEC_BY_NAME[fname]
                    resp = client.put(f"{base_url}/{fid}", headers=self._headers(), json=spec)
                    resp.raise_for_status()
                    body = resp.json()
                    if body.get("code", -1) != 0:
                        raise RuntimeError(f"升级字段 {fname} 为单选失败: {body.get('msg')}")
                    upgraded.append(fname)
            created = self.ensure_required_fields()
            return {
                "ok": True,
                "upgraded": upgraded,
                "created": created,
                "message": (
                    f"已升级 {len(upgraded)} 列为彩色单选，补建 {len(created)} 列。"
                    if (upgraded or created)
                    else "全部字段已为最新原生类型，无需变更。"
                ),
            }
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
            meta = self.list_fields_meta()
            names = [str(it.get("field_name", "")) for it in meta]
            missing = [f for f in REQUIRED_BITABLE_FIELDS if f not in set(names)]
            legacy_text_selects = [
                str(it.get("field_name"))
                for it in meta
                if str(it.get("field_name")) in _SELECT_SPEC_BY_NAME and it.get("type") == 1
            ]
            return {
                "ok": True,
                "configured": True,
                "table_id": self.settings.feishu_bitable_table_id,
                "existing_fields_count": len(names),
                "missing_fields": missing,
                "legacy_text_selects": legacy_text_selects,
            }
        except Exception as exc:
            return {
                "ok": False,
                "configured": True,
                "message": f"飞书多维表格连通失败: {exc}",
            }

    def sync_records(self, run_id: str, records: list[AuditedNodeRecord], dry_run: bool = False) -> FeishuSyncResult:
        synced_at = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        preview_rows = [record_to_feishu_fields(r, synced_at, is_update=False) for r in records]

        if dry_run or not self.settings.feishu_configured:
            mode = "dry_run"
            note = None if dry_run else "未配置飞书密钥，已自动以 dry_run 预览同步数据结构（未写入远端）。"
            return FeishuSyncResult(
                run_id=run_id,
                mode=mode,
                table_id=self.settings.feishu_bitable_table_id or "dry-run-preview",
                existing_matched=0,
                created_count=len(preview_rows),
                updated_count=0,
                skipped_count=0,
                synced_at=synced_at,
                sample_payload=preview_rows[:5],
                error=note,
            )

        self.ensure_required_fields()
        existing_items = self.list_records()
        existing_by_key: dict[str, str] = {}
        for item in existing_items:
            fields = item.get("fields") or {}
            nk = _extract_cell_text(fields.get("node_key"))
            if nk and item.get("record_id"):
                existing_by_key[nk] = str(item["record_id"])

        to_create: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        for r in records:
            if r.node_key in existing_by_key:
                to_update.append(
                    {
                        "record_id": existing_by_key[r.node_key],
                        "fields": record_to_feishu_fields(r, synced_at, is_update=True),
                    }
                )
            else:
                to_create.append({"fields": record_to_feishu_fields(r, synced_at, is_update=False)})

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
            sample_payload=preview_rows[:5],
        )

    def pull_approved_copy(self) -> dict[str, Any]:
        """Pull live Feishu Bitable rows for 2-way write-back into Figma & dashboard review."""
        if not self.settings.feishu_configured:
            return {
                "live": False,
                "total": 0,
                "human_overrides": 0,
                "records": [],
                "message": "尚未配置飞书多维表格凭证，无法拉取线上定稿。",
            }

        items = self.list_records()
        pulled: list[dict[str, Any]] = []
        human_overrides = 0
        for item in items:
            fields = item.get("fields") or {}
            node_key = _extract_cell_text(fields.get("node_key"))
            if not node_key:
                continue
            frame_name, _, node_id = node_key.partition("::")
            if not node_id:
                node_id = node_key
            original_text = _extract_cell_text(fields.get("原始文案"))
            normalized_zh = _extract_cell_text(fields.get("规范中文"))
            human_final = _extract_cell_text(fields.get("最终定稿"))
            approved_zh = human_final or normalized_zh
            is_override = bool(human_final and human_final != normalized_zh)
            if is_override:
                human_overrides += 1
            raw_risk = _extract_cell_text(fields.get("风险等级"))
            pulled.append(
                {
                    "record_id": str(item.get("record_id", "")),
                    "node_key": node_key,
                    "node_id": node_id,
                    "page_name": _extract_cell_text(fields.get("页面")),
                    "frame_name": _extract_cell_text(fields.get("画板")) or frame_name,
                    "original_text": original_text,
                    "normalized_zh": normalized_zh,
                    "human_final_zh": human_final,
                    "approved_zh": approved_zh,
                    "has_human_override": is_override,
                    "en_translation": _extract_cell_text(fields.get("英文初译")),
                    "risk_level": LABEL_TO_RISK.get(raw_risk, raw_risk or "low"),
                    "applied_to_figma": bool(fields.get("已回写Figma", False)),
                    "updated_at": _extract_cell_text(fields.get("更新时间")),
                }
            )
        return {
            "live": True,
            "table_id": self.settings.feishu_bitable_table_id,
            "total": len(pulled),
            "human_overrides": human_overrides,
            "records": pulled,
        }

    def mark_applied_to_figma(self, node_keys: list[str]) -> dict[str, Any]:
        """Mark records in Feishu Bitable as 已回写Figma = True after Figma plugin applies fixes."""
        target_keys = {k.strip() for k in node_keys if k and k.strip()}
        if not target_keys or not self.settings.feishu_configured:
            return {"live": False, "updated_count": 0}

        self.ensure_required_fields()
        items = self.list_records()
        updates: list[dict[str, Any]] = []
        for item in items:
            fields = item.get("fields") or {}
            nk = _extract_cell_text(fields.get("node_key"))
            if nk in target_keys and item.get("record_id"):
                updates.append({"record_id": str(item["record_id"]), "fields": {"已回写Figma": True}})

        if not updates:
            return {"live": True, "updated_count": 0}

        client, should_close = self._get_client()
        base = (
            f"{self.settings.feishu_base_url}/bitable/v1/apps/"
            f"{self.settings.feishu_bitable_app_token}/tables/{self.settings.feishu_bitable_table_id}/records"
        )
        try:
            for i in range(0, len(updates), 500):
                resp = client.post(
                    f"{base}/batch_update",
                    headers=self._headers(),
                    json={"records": updates[i : i + 500]},
                )
                resp.raise_for_status()
                body = resp.json()
                if body.get("code", -1) != 0:
                    raise RuntimeError(f"更新已回写状态失败: {body.get('msg')}")
        finally:
            if should_close:
                client.close()
        return {"live": True, "updated_count": len(updates)}

    def send_webhook_card(
        self,
        run_detail: dict[str, Any],
        sync_result: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        bitable_url = (
            f"https://feishu.cn/base/{self.settings.feishu_bitable_app_token}?table={self.settings.feishu_bitable_table_id}"
            if self.settings.feishu_configured
            else None
        )
        payload = build_feishu_card_payload(run_detail, sync_result=sync_result, bitable_url=bitable_url)

        if dry_run or not self.settings.feishu_webhook_configured:
            return {
                "ok": True,
                "mode": "dry_run",
                "message": (
                    "已生成飞书交互卡片预览（Dry-Run 模式）。"
                    if dry_run
                    else "未配置 FEISHU_WEBHOOK_URL，已返回飞书交互卡片结构预览。"
                ),
                "card_payload": payload,
            }

        client, should_close = self._get_client()
        try:
            resp = client.post(self.settings.feishu_webhook_url, json=payload)
            resp.raise_for_status()
            body = resp.json()
            code = body.get("code", body.get("StatusCode", 0))
            if code != 0:
                raise RuntimeError(f"飞书群机器人推送失败: code={code} msg={body.get('msg')}")
            return {
                "ok": True,
                "mode": "live",
                "message": "已成功推送走查报告卡片至飞书群机器人。",
                "card_payload": payload,
            }
        finally:
            if should_close:
                client.close()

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
            raw_risk = _extract_cell_text(fields.get("风险等级")) or "unknown"
            risk = LABEL_TO_RISK.get(raw_risk, raw_risk)
            page = _extract_cell_text(fields.get("页面")) or "未分组"
            by_risk[risk] += 1
            by_page[page] += 1
        return {
            "live": True,
            "table_id": self.settings.feishu_bitable_table_id,
            "total_records": len(items),
            "by_risk": dict(by_risk),
            "by_page": dict(by_page),
        }
