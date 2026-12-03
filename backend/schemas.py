from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class CopyCategory(str, Enum):
    button = "button"
    title = "title"
    body = "body"
    tooltip = "tooltip"
    error = "error"
    label = "label"
    navigation = "navigation"


class RiskLevel(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"
    pass_ = "pass"


class IssueCode(str, Enum):
    button_too_long = "button_too_long"
    mixed_spacing = "mixed_spacing"
    term_inconsistent = "term_inconsistent"
    missing_recovery = "missing_recovery"
    punctuation_issue = "punctuation_issue"
    unclear_cta = "unclear_cta"
    none = "none"


class FigmaNodeInput(BaseModel):
    node_id: str = Field(..., min_length=1, description="Figma node ID, e.g. 12:345")
    page_name: str = Field(default="Main Page")
    frame_name: str = Field(default="Untitled Frame")
    layer_path: str = Field(default="")
    text: str = Field(..., min_length=1)
    font_size: float | None = None
    width: float | None = None
    height: float | None = None

    @property
    def node_key(self) -> str:
        return f"{self.frame_name}::{self.node_id}"


class ExtractRunRequest(BaseModel):
    project_name: str = Field(default="Figma 设计稿文案走查", min_length=1, max_length=120)
    source: str = Field(default="figma-plugin", max_length=64)
    mode: Literal["auto", "live", "demo"] = Field(default="auto")
    nodes: list[FigmaNodeInput] = Field(..., min_length=1, max_length=200)


class CopyAuditItem(BaseModel):
    node_id: str = Field(..., min_length=1)
    category: CopyCategory
    risk_level: RiskLevel
    issue_codes: list[IssueCode] = Field(default_factory=lambda: [IssueCode.none])
    normalized_zh: str = Field(..., min_length=1)
    en_translation: str = Field(..., min_length=1)
    suggestion: str = Field(..., min_length=1)
    confidence: float = Field(..., ge=0.0, le=1.0)

    @field_validator("issue_codes")
    @classmethod
    def non_empty_issues(cls, v: list[IssueCode]) -> list[IssueCode]:
        if not v:
            return [IssueCode.none]
        if len(v) > 1 and IssueCode.none in v:
            return [x for x in v if x != IssueCode.none]
        return v


class CopyAuditBatchToolOutput(BaseModel):
    """Exact JSON Schema exposed to the LLM via OpenAI Function Calling."""

    items: list[CopyAuditItem] = Field(..., min_length=1)


class AuditedNodeRecord(BaseModel):
    node_key: str
    node_id: str
    page_name: str
    frame_name: str
    layer_path: str
    original_text: str
    category: CopyCategory
    risk_level: RiskLevel
    issue_codes: list[IssueCode]
    normalized_zh: str
    en_translation: str
    suggestion: str
    confidence: float
    validation_status: Literal["first_pass", "repaired_on_retry", "fallback_rule", "failed_validation"]
    validation_notes: list[str] = Field(default_factory=list)


class ValidationAttemptLog(BaseModel):
    batch_index: int
    attempt: int
    status: Literal["passed", "failed_retry", "failed_final"]
    errors: list[str] = Field(default_factory=list)
    latency_ms: float
    prompt_tokens: int = 0
    completion_tokens: int = 0


class RunMetrics(BaseModel):
    total_nodes: int
    first_pass_valid_count: int
    repaired_on_retry_count: int
    failed_validation_count: int
    first_pass_rate: float
    final_pass_rate: float
    retry_attempts_total: int
    high_risk_count: int
    medium_risk_count: int
    low_risk_count: int
    pass_count: int
    wall_time_ms: float
    prompt_tokens: int
    completion_tokens: int
    estimated_manual_seconds: float
    time_saved_seconds: float
    speedup_factor: float


class FeishuSyncRequest(BaseModel):
    dry_run: bool = Field(default=False)


class FeishuSyncResult(BaseModel):
    run_id: str
    mode: Literal["live", "dry_run"]
    table_id: str
    existing_matched: int
    created_count: int
    updated_count: int
    skipped_count: int
    synced_at: str
    sample_payload: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


def build_openai_tool_schema() -> dict[str, Any]:
    """Return the OpenAI Function Calling tool definition derived from Pydantic."""
    return {
        "type": "function",
        "function": {
            "name": "submit_copy_audit_batch",
            "description": (
                "提交当前批次全部 Figma 节点的文案分类、风险等级、规范问题标签、修正后中文、"
                "国际化英文初译与修改建议。必须严格覆盖输入的每一个 node_id，不可遗漏或编造。"
            ),
            "parameters": CopyAuditBatchToolOutput.model_json_schema(),
        },
    }
