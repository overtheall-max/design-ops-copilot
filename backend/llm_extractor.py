from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings
from .schemas import (
    AuditRulesConfig,
    AuditedNodeRecord,
    CopyAuditItem,
    CopyCategory,
    FigmaNodeInput,
    IssueCode,
    RiskLevel,
    RunMetrics,
    ValidationAttemptLog,
    build_openai_tool_schema,
)
from .validator import detect_deterministic_issues, validate_tool_output


def build_system_prompt(rules: AuditRulesConfig | None = None) -> str:
    cfg = rules or AuditRulesConfig()
    glossary_pairs = "、".join(f"「{k}」→「{v}」" for k, v in cfg.glossary.items())
    extra_lines: list[str] = []
    if cfg.check_mixed_spacing:
        extra_lines.append("3. 中英文/数字混排：中文与英文单词或阿拉伯数字之间需保留合理空格（例如「开启 FlowState 防抖」「剩余电量 85%」）。")
    else:
        extra_lines.append("3. 中英文/数字混排：保持自然流畅即可。")
    extra_lines.append(f"4. 按钮文案简洁：button 类型修正后的中文原则上不超过 {cfg.max_button_chars} 字，行动指向清晰。")
    if cfg.require_recovery_hint:
        extra_lines.append("5. 报错与异常恢复：error 类型文案若缺少引导动作（如「请检查网络后重试」），应标记 `missing_recovery` 并补全可执行建议。")
    else:
        extra_lines.append("5. 报错与异常恢复：确保异常文案语义清晰友好。")
    extra_lines.append("6. 国际化初译：`en_translation` 必须给出地道、简洁的英文 UI 文案，不可直接照搬中文。")
    extra_lines.append("7. 风险等级与标签严格一致：`pass` 时 `issue_codes` 只能为 `[\"none\"]`；`high`/`medium` 时必须给出至少一个具体问题标签。")
    if cfg.custom_prompt_notes.strip():
        extra_lines.append(f"8. 团队补充规范：{cfg.custom_prompt_notes.strip()}")

    return (
        "你是一位资深的全球化体验设计（UX Writing）与国际化审核工程师。\n"
        "你的任务是审核 Figma 设计稿中提取的 UI 文本节点，并通过调用 `submit_copy_audit_batch` 函数返回严格符合 Schema 的结构化结果。\n\n"
        "审核规范：\n"
        "1. 必须覆盖输入列表中的每一个 `node_id`，不可遗漏、重复或编造新 ID。\n"
        f"2. 术语统一：严格按以下映射替换禁用词：{glossary_pairs or '保持产品术语前后一致'}。\n"
        + "\n".join(extra_lines)
    )


SYSTEM_PROMPT = build_system_prompt()


@dataclass
class ExtractionExecutionResult:
    execution_mode: str  # "live" | "demo"
    model_used: str
    records: list[AuditedNodeRecord]
    attempt_logs: list[ValidationAttemptLog]
    metrics: RunMetrics


class LLMExtractionError(RuntimeError):
    """Raised when live LLM extraction is explicitly requested but cannot run."""


def _chunk_nodes(nodes: list[FigmaNodeInput], size: int) -> list[list[FigmaNodeInput]]:
    return [nodes[i : i + size] for i in range(0, len(nodes), size)]


def _normalize_zh_deterministically(
    text: str,
    category: CopyCategory,
    rules: AuditRulesConfig | None = None,
) -> str:
    cfg = rules or AuditRulesConfig()
    out = text.strip()
    for _ in range(3):
        prev = out
        for wrong, right in cfg.glossary.items():
            out = out.replace(wrong, right)
        if out == prev:
            break
    out = out.replace("!!", "！").replace("??", "？").replace("。。", "。").replace("...", "…")
    if cfg.check_mixed_spacing:
        out = re.sub(r"([\u4e00-\u9fff])([A-Za-z0-9])", r"\1 \2", out)
        out = re.sub(r"([A-Za-z0-9%])([\u4e00-\u9fff])", r"\1 \2", out)
    if category == CopyCategory.button and len(out) > cfg.max_button_chars:
        if "录制" in out and "8K" in out:
            out = "开始 8K 录制"
        elif "滤镜" in out:
            out = "应用 AI 滤镜"
        else:
            out = out[: max(4, cfg.max_button_chars - 2)]
    if (
        cfg.require_recovery_hint
        and any(k in out for k in ("失败", "异常", "超时", "断开", "已失效"))
        and not any(k in out for k in ("请", "重试", "检查", "确认"))
    ):
        out = f"{out}，请检查后重试"
    return out


_DEMO_EN_GLOSSARY: dict[str, str] = {
    "全景摄影机已连接": "360 Camera Connected",
    "当前WIFI信号较弱": "Weak Wi-Fi Signal",
    "点击此处立即开始录制8K全景视频": "Start 8K Recording",
    "剩余电量85%": "Battery 85%",
    "开启FlowState防抖以获得更稳画面": "Enable FlowState Stabilization for smoother footage",
    "蓝牙链接失败了": "Bluetooth connection failed. Please retry.",
    "录像": "Video",
    "拍照": "Photo",
    "延时摄影": "Timelapse",
    "切换镜头": "Switch Lens",
    "AI剪辑工作台": "AI Edit Studio",
    "一键生成大片儿": "Auto Edit",
    "智能识别运动目标并自动保持主体居中。": "Tracks moving subjects and keeps them centered automatically.",
    "高光助手正在分析素材中...": "AI Highlights Assistant is analyzing clips…",
    "视频渲染异常": "Rendering error occurred. Please retry.",
    "智能配乐": "Auto Music",
    "变速曲线": "Speed Curve",
    "色彩增强": "Color Plus",
    "还没有素材，快去拍一段吧!!": "No clips yet — start shooting!",
    "确认并立即应用当前所有AI滤镜参数": "Apply AI Filters",
    "导出设置": "Export Settings",
    "分辨率": "Resolution",
    "4K超清（推荐）": "4K Ultra HD (Recommended)",
    "码率越高画质越细腻，导出文件体积也会相应增大。": "Higher bitrate improves clarity and increases file size.",
    "导出格式": "Format",
    "手机存储空间不足导致导出失败": "Insufficient storage to export. Free up space and retry.",
    "开始导出": "Export",
    "显示机型水印": "Show Device Watermark",
    "导出后可直接分享至YouTube和Instagram": "Share directly to YouTube and Instagram after export",
    "取消": "Cancel",
    "个人中心与设置": "Account & Settings",
    "立即登陆帐号": "Sign In",
    "开启云空间后，可在wifi环境下自动备份素材。": "Auto-back up footage over Wi-Fi when Cloud is enabled.",
    "固件版本检查": "Firmware Update",
    "清理本地缓存": "Clear Cache",
    "多语言设置": "Language",
    "退出当前帐号不会删除已下载到本地相册的作品。": "Signing out keeps downloaded media in your local album.",
    "隐私政策与用户协议": "Privacy Policy & Terms",
    "问题反馈": "Feedback",
    "网络请求超时": "Network timed out. Check connection and retry.",
    "SD卡写入速度过慢，请更换V30及以上规格存储卡。": "SD card write speed is too slow. Use a V30+ card.",
    "设备温度过高，将在10秒后自动停止录制以保护硬件。": "Device overheating. Recording stops in 10s to protect hardware.",
    "登陆态已失效": "Session expired. Please sign in again.",
    "固件升级包校验失败，请保持相机电量高于30%后重试。": "Firmware verification failed. Keep battery above 30% and retry.",
    "视频已保存至系统相册。": "Saved to system album.",
    "重新连接": "Reconnect",
    "我知道了": "Got It",
    "云端同步断开": "Cloud sync disconnected. Please check network and retry.",
}


def _infer_category(node: FigmaNodeInput) -> CopyCategory:
    lp = f"{node.frame_name} {node.layer_path}".lower()
    if any(k in lp for k in ("btn", "button", "cta")):
        return CopyCategory.button
    if any(k in lp for k in ("error", "fail", "timeout", "warn", "expired")):
        return CopyCategory.error
    if any(k in lp for k in ("title", "header")):
        return CopyCategory.title
    if any(k in lp for k in ("nav", "tab")):
        return CopyCategory.navigation
    if any(k in lp for k in ("tip", "toast", "badge")):
        return CopyCategory.tooltip
    if any(k in lp for k in ("label", "opt")):
        return CopyCategory.label
    return CopyCategory.body


def _build_rule_audit_item(node: FigmaNodeInput, rules: AuditRulesConfig | None = None) -> CopyAuditItem:
    cfg = rules or AuditRulesConfig()
    category = _infer_category(node)
    issues = detect_deterministic_issues(node, cfg)
    if not issues:
        issues = [IssueCode.none]
        risk = RiskLevel.pass_
        suggestion = "文案符合当前设计规范，可直接入表复用。"
    else:
        if IssueCode.missing_recovery in issues or IssueCode.button_too_long in issues:
            risk = RiskLevel.high
        elif IssueCode.term_inconsistent in issues:
            risk = RiskLevel.medium
        else:
            risk = RiskLevel.low
        parts: list[str] = []
        if IssueCode.term_inconsistent in issues:
            parts.append("统一产品标准术语")
        if IssueCode.button_too_long in issues:
            parts.append(f"压缩按钮文案至 {cfg.max_button_chars} 字以内以防多端截断")
        if IssueCode.missing_recovery in issues:
            parts.append("补充明确的异常恢复引导动作")
        if IssueCode.mixed_spacing in issues:
            parts.append("补齐中英文/数字混排空格")
        if IssueCode.punctuation_issue in issues:
            parts.append("规范标点符号使用")
        suggestion = "；".join(parts) + "。"

    normalized = _normalize_zh_deterministically(node.text, category, cfg)
    en = _DEMO_EN_GLOSSARY.get(node.text.strip())
    if not en:
        en = f"[{category.value.upper()}] English copy for {node.node_id}"

    return CopyAuditItem(
        node_id=node.node_id,
        category=category,
        risk_level=risk,
        issue_codes=issues,
        normalized_zh=normalized,
        en_translation=en,
        suggestion=suggestion,
        confidence=0.92 if risk != RiskLevel.pass_ else 0.96,
    )


def _extract_tool_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    choices = payload.get("choices") or []
    if not choices:
        raise ValueError("LLM 响应缺少 choices 字段")
    message = choices[0].get("message") or {}
    tool_calls = message.get("tool_calls") or []
    if tool_calls:
        raw_args = tool_calls[0].get("function", {}).get("arguments", "")
        if isinstance(raw_args, dict):
            return raw_args
        return json.loads(raw_args)

    content = (message.get("content") or "").strip()
    if content:
        m = re.search(r"\{[\s\S]*\}", content)
        if m:
            return json.loads(m.group(0))
    raise ValueError("LLM 未返回有效的 Function Calling 参数或 JSON 对象")


class DesignCopyExtractor:
    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._external_client = http_client

    def test_llm_connection(self) -> dict[str, Any]:
        if not self.settings.llm_configured:
            return {
                "ok": False,
                "configured": False,
                "message": "尚未配置 LLM_API_KEY，请在项目根目录创建 .env 后重试。",
            }
        t0 = time.perf_counter()
        client = self._external_client or httpx.Client(timeout=self.settings.llm_timeout_seconds)
        should_close = self._external_client is None
        try:
            resp = client.post(
                f"{self.settings.llm_base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.settings.llm_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.llm_model,
                    "messages": [{"role": "user", "content": "Reply with OK only."}],
                    "max_tokens": 8,
                    "temperature": 0,
                },
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            resp.raise_for_status()
            data = resp.json()
            reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
            return {
                "ok": True,
                "configured": True,
                "model": self.settings.llm_model,
                "latency_ms": elapsed_ms,
                "reply_preview": str(reply)[:40],
            }
        except Exception as exc:
            return {
                "ok": False,
                "configured": True,
                "model": self.settings.llm_model,
                "message": f"LLM 连通性测试失败: {exc}",
            }
        finally:
            if should_close:
                client.close()

    def extract(
        self,
        nodes: list[FigmaNodeInput],
        mode: str = "auto",
        rules: AuditRulesConfig | None = None,
    ) -> ExtractionExecutionResult:
        if mode == "live" and not self.settings.llm_configured:
            raise LLMExtractionError("当前请求 mode=live，但 .env 中未配置有效的 LLM_API_KEY。")

        cfg = rules or AuditRulesConfig()
        use_live = (mode == "live") or (mode == "auto" and self.settings.llm_configured)
        if use_live:
            return self._extract_live(nodes, cfg)
        return self._extract_demo(nodes, cfg)

    def _extract_demo(self, nodes: list[FigmaNodeInput], rules: AuditRulesConfig) -> ExtractionExecutionResult:
        t0 = time.perf_counter()
        records: list[AuditedNodeRecord] = []
        attempt_logs: list[ValidationAttemptLog] = []
        batches = _chunk_nodes(nodes, self.settings.llm_batch_size)

        for batch_idx, batch in enumerate(batches):
            bt0 = time.perf_counter()
            items = [_build_rule_audit_item(n, rules) for n in batch]
            raw = {"items": [it.model_dump(mode="json") for it in items]}
            validation = validate_tool_output(raw, batch, rules)
            blat = round((time.perf_counter() - bt0) * 1000, 2)
            attempt_logs.append(
                ValidationAttemptLog(
                    batch_index=batch_idx,
                    attempt=1,
                    status="passed" if validation.ok else "failed_final",
                    errors=validation.errors,
                    latency_ms=blat,
                )
            )
            for node in batch:
                if node.node_id in validation.valid_items:
                    records.append(self._to_record(node, validation.valid_items[node.node_id], "first_pass", []))
                else:
                    records.append(
                        self._to_record(node, _build_rule_audit_item(node, rules), "failed_validation", validation.errors[:2])
                    )

        wall_ms = max(1.0, round((time.perf_counter() - t0) * 1000, 2))
        metrics = self._compute_metrics(records, attempt_logs, wall_ms)
        return ExtractionExecutionResult(
            execution_mode="demo",
            model_used="demo-deterministic-rules",
            records=records,
            attempt_logs=attempt_logs,
            metrics=metrics,
        )

    def _extract_live(self, nodes: list[FigmaNodeInput], rules: AuditRulesConfig) -> ExtractionExecutionResult:
        t0 = time.perf_counter()
        records: list[AuditedNodeRecord] = []
        attempt_logs: list[ValidationAttemptLog] = []
        tool_schema = build_openai_tool_schema()
        batches = _chunk_nodes(nodes, self.settings.llm_batch_size)

        client = self._external_client or httpx.Client(timeout=self.settings.llm_timeout_seconds)
        should_close = self._external_client is None
        try:
            for batch_idx, batch in enumerate(batches):
                batch_records, batch_logs = self._process_live_batch(client, batch_idx, batch, tool_schema, rules)
                records.extend(batch_records)
                attempt_logs.extend(batch_logs)
        finally:
            if should_close:
                client.close()

        wall_ms = max(1.0, round((time.perf_counter() - t0) * 1000, 2))
        metrics = self._compute_metrics(records, attempt_logs, wall_ms)
        return ExtractionExecutionResult(
            execution_mode="live",
            model_used=self.settings.llm_model,
            records=records,
            attempt_logs=attempt_logs,
            metrics=metrics,
        )

    def _process_live_batch(
        self,
        client: httpx.Client,
        batch_idx: int,
        batch: list[FigmaNodeInput],
        tool_schema: dict[str, Any],
        rules: AuditRulesConfig,
    ) -> tuple[list[AuditedNodeRecord], list[ValidationAttemptLog]]:
        input_payload = [
            {
                "node_id": n.node_id,
                "page_name": n.page_name,
                "frame_name": n.frame_name,
                "layer_path": n.layer_path,
                "text": n.text,
            }
            for n in batch
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": build_system_prompt(rules)},
            {
                "role": "user",
                "content": (
                    "请审核以下 Figma UI 节点并调用 submit_copy_audit_batch 返回完整结构化结果：\n"
                    + json.dumps(input_payload, ensure_ascii=False)
                ),
            },
        ]

        logs: list[ValidationAttemptLog] = []
        best_valid_items: dict[str, CopyAuditItem] = {}
        repaired_ids: set[str] = set()
        max_attempts = 1 + self.settings.llm_max_retries

        for attempt in range(1, max_attempts + 1):
            at0 = time.perf_counter()
            prompt_tokens = 0
            completion_tokens = 0
            try:
                resp = client.post(
                    f"{self.settings.llm_base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.settings.llm_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.settings.llm_model,
                        "messages": messages,
                        "tools": [tool_schema],
                        "tool_choice": {
                            "type": "function",
                            "function": {"name": "submit_copy_audit_batch"},
                        },
                        "temperature": 0.1,
                    },
                )
                resp.raise_for_status()
                body = resp.json()
                usage = body.get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                raw_args = _extract_tool_arguments(body)
                validation = validate_tool_output(raw_args, batch, rules)
            except Exception as exc:
                lat = round((time.perf_counter() - at0) * 1000, 2)
                err_msg = f"API/解析异常: {exc}"
                is_last = attempt == max_attempts
                logs.append(
                    ValidationAttemptLog(
                        batch_index=batch_idx,
                        attempt=attempt,
                        status="failed_final" if is_last else "failed_retry",
                        errors=[err_msg],
                        latency_ms=lat,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                    )
                )
                if not is_last:
                    messages.append(
                        {
                            "role": "user",
                            "content": f"上一次调用返回异常（{err_msg}），请严格通过 submit_copy_audit_batch 函数重新返回全部 {len(batch)} 个节点。",
                        }
                    )
                continue

            lat = round((time.perf_counter() - at0) * 1000, 2)
            for nid, valid_item in validation.valid_items.items():
                if attempt > 1 and nid not in best_valid_items:
                    repaired_ids.add(nid)
                best_valid_items[nid] = valid_item

            if validation.ok:
                logs.append(
                    ValidationAttemptLog(
                        batch_index=batch_idx,
                        attempt=attempt,
                        status="passed",
                        errors=[],
                        latency_ms=lat,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                    )
                )
                break

            is_last = attempt == max_attempts
            logs.append(
                ValidationAttemptLog(
                    batch_index=batch_idx,
                    attempt=attempt,
                    status="failed_final" if is_last else "failed_retry",
                    errors=validation.errors,
                    latency_ms=lat,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
            )
            if not is_last:
                messages.append(
                    {
                        "role": "assistant",
                        "content": json.dumps(raw_args, ensure_ascii=False),
                    }
                )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "自动校验发现以下问题，请逐项修正后重新调用 submit_copy_audit_batch 返回完整批次：\n- "
                            + "\n- ".join(validation.errors)
                        ),
                    }
                )

        batch_records: list[AuditedNodeRecord] = []
        final_errors = logs[-1].errors if logs else []
        for node in batch:
            if node.node_id in best_valid_items:
                item = best_valid_items[node.node_id]
                status = "repaired_on_retry" if node.node_id in repaired_ids else "first_pass"
                notes = [f"第 {len(logs)} 轮校验修复通过"] if status == "repaired_on_retry" else []
                batch_records.append(self._to_record(node, item, status, notes))
            else:
                fallback = _build_rule_audit_item(node, rules)
                batch_records.append(
                    self._to_record(
                        node,
                        fallback,
                        "fallback_rule",
                        ["模型重试后仍未通过自动校验，已降级为确定性规则兜底并标记复核"] + final_errors[:2],
                    )
                )

        return batch_records, logs

    def _to_record(
        self,
        node: FigmaNodeInput,
        item: CopyAuditItem,
        status: str,
        notes: list[str],
    ) -> AuditedNodeRecord:
        return AuditedNodeRecord(
            node_key=node.node_key,
            node_id=node.node_id,
            page_name=node.page_name,
            frame_name=node.frame_name,
            layer_path=node.layer_path,
            original_text=node.text,
            category=item.category,
            risk_level=item.risk_level,
            issue_codes=item.issue_codes,
            normalized_zh=item.normalized_zh,
            en_translation=item.en_translation,
            suggestion=item.suggestion,
            confidence=item.confidence,
            validation_status=status,  # type: ignore[arg-type]
            validation_notes=notes,
        )

    def _compute_metrics(
        self,
        records: list[AuditedNodeRecord],
        logs: list[ValidationAttemptLog],
        wall_ms: float,
    ) -> RunMetrics:
        total = len(records)
        first_pass = sum(1 for r in records if r.validation_status == "first_pass")
        repaired = sum(1 for r in records if r.validation_status == "repaired_on_retry")
        failed = total - first_pass - repaired
        retry_attempts = sum(1 for lg in logs if lg.attempt > 1)
        prompt_tokens = sum(lg.prompt_tokens for lg in logs)
        completion_tokens = sum(lg.completion_tokens for lg in logs)

        manual_s = round(total * self.settings.manual_seconds_per_node, 1)
        wall_s = max(0.01, wall_ms / 1000.0)
        saved_s = round(max(0.0, manual_s - wall_s), 1)
        speedup = round(manual_s / wall_s, 1) if manual_s > 0 else 1.0

        return RunMetrics(
            total_nodes=total,
            first_pass_valid_count=first_pass,
            repaired_on_retry_count=repaired,
            failed_validation_count=failed,
            first_pass_rate=round((first_pass / total) * 100, 1) if total else 0.0,
            final_pass_rate=round(((first_pass + repaired) / total) * 100, 1) if total else 0.0,
            retry_attempts_total=retry_attempts,
            high_risk_count=sum(1 for r in records if r.risk_level == RiskLevel.high),
            medium_risk_count=sum(1 for r in records if r.risk_level == RiskLevel.medium),
            low_risk_count=sum(1 for r in records if r.risk_level == RiskLevel.low),
            pass_count=sum(1 for r in records if r.risk_level == RiskLevel.pass_),
            wall_time_ms=wall_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_manual_seconds=manual_s,
            time_saved_seconds=saved_s,
            speedup_factor=speedup,
        )
