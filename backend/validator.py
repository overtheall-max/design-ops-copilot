from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from .schemas import (
    DEFAULT_GLOSSARY,
    AuditRulesConfig,
    CopyAuditBatchToolOutput,
    CopyAuditItem,
    CopyCategory,
    FigmaNodeInput,
    IssueCode,
    RiskLevel,
)

# Export default map for backward compatibility
FORBIDDEN_TERM_MAP: dict[str, str] = dict(DEFAULT_GLOSSARY)

MIXED_CJK_LATIN_RE = re.compile(r"([\u4e00-\u9fff][A-Za-z0-9]|[A-Za-z0-9][\u4e00-\u9fff])")
ASCII_LETTERS_RE = re.compile(r"[A-Za-z]{2,}")


@dataclass
class BatchValidationResult:
    valid_items: dict[str, CopyAuditItem] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def detect_deterministic_issues(
    node: FigmaNodeInput,
    rules: AuditRulesConfig | None = None,
) -> list[IssueCode]:
    """Fast deterministic lint rules that complement LLM semantic judgment."""
    cfg = rules or AuditRulesConfig()
    text = node.text.strip()
    issues: list[IssueCode] = []

    if cfg.check_mixed_spacing and MIXED_CJK_LATIN_RE.search(text):
        issues.append(IssueCode.mixed_spacing)

    for wrong in cfg.glossary:
        if wrong in text:
            issues.append(IssueCode.term_inconsistent)
            break

    lower_path = f"{node.frame_name} {node.layer_path}".lower()
    is_btn = any(k in lower_path for k in ("btn", "button", "cta", "按钮"))
    if is_btn and len(text) > max(4, cfg.max_button_chars - 2):
        issues.append(IssueCode.button_too_long)

    if (
        cfg.require_recovery_hint
        and any(k in text for k in ("失败", "错误", "断开", "超时", "异常"))
        and not any(k in text for k in ("请", "重试", "检查", "切换", "确认"))
    ):
        issues.append(IssueCode.missing_recovery)

    if "!!" in text or "。。" in text or "??" in text or text.endswith("..."):
        issues.append(IssueCode.punctuation_issue)

    return issues


def validate_tool_output(
    raw_args: dict[str, Any],
    expected_nodes: list[FigmaNodeInput],
    rules: AuditRulesConfig | None = None,
) -> BatchValidationResult:
    """Validate LLM Function Calling arguments against Pydantic schema + deterministic business rules."""
    cfg = rules or AuditRulesConfig()
    result = BatchValidationResult()
    expected_by_id = {n.node_id: n for n in expected_nodes}

    try:
        parsed = CopyAuditBatchToolOutput.model_validate(raw_args)
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", []))
            result.errors.append(f"Schema校验失败 [{loc}]: {err.get('msg')}")
        return result

    seen_ids: set[str] = set()
    for item in parsed.items:
        if item.node_id not in expected_by_id:
            result.errors.append(f"幻觉 node_id={item.node_id} 不在输入列表中")
            continue
        if item.node_id in seen_ids:
            result.errors.append(f"重复输出 node_id={item.node_id}")
            continue
        seen_ids.add(item.node_id)

        item_errors = _check_business_rules(item, expected_by_id[item.node_id], cfg)
        if item_errors:
            result.errors.extend(item_errors)
        else:
            result.valid_items[item.node_id] = item

    missing_ids = [nid for nid in expected_by_id if nid not in seen_ids]
    if missing_ids:
        result.errors.append(f"遗漏输入节点 node_id: {', '.join(missing_ids)}")

    return result


def _check_business_rules(item: CopyAuditItem, node: FigmaNodeInput, cfg: AuditRulesConfig) -> list[str]:
    errs: list[str] = []

    # 1. English translation must actually contain English letters (catch lazy Chinese echo)
    if not ASCII_LETTERS_RE.search(item.en_translation):
        errs.append(f"node_id={item.node_id}: en_translation 必须为有效英文文案，当前值={item.en_translation!r}")

    # 2. Risk level and issue_codes must be logically consistent
    has_real_issue = any(code != IssueCode.none for code in item.issue_codes)
    if item.risk_level == RiskLevel.pass_ and has_real_issue:
        errs.append(f"node_id={item.node_id}: risk_level=pass 与非空 issue_codes={item.issue_codes} 冲突")
    if item.risk_level in (RiskLevel.high, RiskLevel.medium) and not has_real_issue:
        errs.append(f"node_id={item.node_id}: risk_level={item.risk_level.value} 时必须给出具体 issue_codes")

    # 3. Normalized Chinese must not still contain forbidden inconsistent terms
    for wrong, right in cfg.glossary.items():
        if wrong in item.normalized_zh:
            errs.append(
                f"node_id={item.node_id}: normalized_zh 仍含禁用术语 {wrong!r}，应统一修正为 {right!r}"
            )

    # 4. Button category normalized copy should remain concise (<= max_button_chars)
    if item.category == CopyCategory.button and len(item.normalized_zh.strip()) > cfg.max_button_chars:
        errs.append(
            f"node_id={item.node_id}: 按钮文案 normalized_zh 长度={len(item.normalized_zh.strip())} 超过 {cfg.max_button_chars} 字上限"
        )

    # 5. Deterministic critical lint (term_inconsistent or missing_recovery) cannot be marked pass
    hard_lint = detect_deterministic_issues(node, cfg)
    if IssueCode.term_inconsistent in hard_lint and item.risk_level == RiskLevel.pass_:
        errs.append(f"node_id={item.node_id}: 原文含明确术语不一致，不可标为 pass")
    if IssueCode.missing_recovery in hard_lint and item.risk_level == RiskLevel.pass_:
        errs.append(f"node_id={item.node_id}: 报错文案缺少恢复引导动作，不可标为 pass")

    return errs
