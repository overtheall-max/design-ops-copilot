from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from backend.config import Settings
from backend.llm_extractor import DesignCopyExtractor, LLMExtractionError
from backend.schemas import FigmaNodeInput
from backend.validator import validate_tool_output


def _make_settings(tmp_path: Path, api_key: str = "sk-test-real-key") -> Settings:
    return Settings(
        llm_base_url="https://mock-llm.local/v1",
        llm_api_key=api_key,
        llm_model="deepseek-chat",
        llm_timeout_seconds=10.0,
        llm_batch_size=10,
        llm_max_retries=2,
        feishu_app_id="",
        feishu_app_secret="",
        feishu_bitable_app_token="",
        feishu_bitable_table_id="",
        feishu_base_url="https://mock-feishu.local/open-apis",
        host="127.0.0.1",
        port=8787,
        manual_seconds_per_node=45.0,
        db_path=tmp_path / "test.db",
    )


def test_validator_catches_hallucination_and_business_rule_violations() -> None:
    nodes = [
        FigmaNodeInput(node_id="1:1", page_name="设置", frame_name="Login", layer_path="Btn/LoginBtn", text="立即登陆帐号"),
        FigmaNodeInput(node_id="1:2", page_name="设置", frame_name="Login", layer_path="Toast/Err", text="网络请求超时"),
    ]
    bad_output = {
        "items": [
            {
                "node_id": "1:1",
                "category": "button",
                "risk_level": "pass",  # forbidden: original has 登陆/帐号
                "issue_codes": ["none"],
                "normalized_zh": "立即登陆帐号",  # still contains forbidden term
                "en_translation": "还是中文不是英文",  # missing English letters
                "suggestion": "无需修改",
                "confidence": 0.9,
            },
            {
                "node_id": "999:999",  # hallucinated ID; 1:2 is missing
                "category": "error",
                "risk_level": "high",
                "issue_codes": ["missing_recovery"],
                "normalized_zh": "网络超时，请重试",
                "en_translation": "Network timed out, retry.",
                "suggestion": "增加重试提示",
                "confidence": 0.8,
            },
        ]
    }
    res = validate_tool_output(bad_output, nodes)
    assert not res.ok
    joined = "\n".join(res.errors)
    assert "999:999" in joined
    assert "遗漏输入节点" in joined
    assert "en_translation" in joined
    assert "禁用术语" in joined


def test_live_extractor_repairs_on_second_attempt_with_error_feedback(tmp_path: Path) -> None:
    nodes = [
        FigmaNodeInput(node_id="10:1", page_name="相机页", frame_name="Cam", layer_path="Action/Btn", text="当前WIFI信号较弱"),
    ]
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            # First attempt returns invalid payload (still has WIFI and Chinese en_translation)
            bad_args = {
                "items": [
                    {
                        "node_id": "10:1",
                        "category": "tooltip",
                        "risk_level": "medium",
                        "issue_codes": ["term_inconsistent"],
                        "normalized_zh": "当前 WIFI 信号较弱",
                        "en_translation": "信号弱",  # invalid: no English letters
                        "suggestion": "修正术语",
                        "confidence": 0.85,
                    }
                ]
            }
            payload = {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": "submit_copy_audit_batch", "arguments": json.dumps(bad_args)}}
                            ]
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 60},
            }
            return httpx.Response(200, json=payload)

        # Second attempt sees error feedback and fixes en_translation
        assert "en_translation" in body["messages"][-1]["content"]
        good_args = {
            "items": [
                {
                    "node_id": "10:1",
                    "category": "tooltip",
                    "risk_level": "medium",
                    "issue_codes": ["term_inconsistent", "mixed_spacing"],
                    "normalized_zh": "当前 Wi-Fi 信号较弱",
                    "en_translation": "Weak Wi-Fi signal",
                    "suggestion": "将 WIFI 统一为 Wi-Fi 并补齐中英文空格",
                    "confidence": 0.94,
                }
            ]
        }
        payload = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {"function": {"name": "submit_copy_audit_batch", "arguments": json.dumps(good_args)}}
                        ]
                    }
                }
            ],
            "usage": {"prompt_tokens": 180, "completion_tokens": 70},
        }
        return httpx.Response(200, json=payload)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        extractor = DesignCopyExtractor(_make_settings(tmp_path), http_client=client)
        res = extractor.extract(nodes, mode="live")

    assert len(calls) == 2
    assert res.execution_mode == "live"
    assert res.records[0].validation_status == "repaired_on_retry"
    assert res.records[0].en_translation == "Weak Wi-Fi signal"
    assert res.metrics.first_pass_valid_count == 0
    assert res.metrics.repaired_on_retry_count == 1
    assert res.metrics.final_pass_rate == 100.0
    assert res.metrics.retry_attempts_total == 1
    assert res.metrics.prompt_tokens == 300
    assert res.metrics.completion_tokens == 130


def test_live_extractor_falls_back_cleanly_after_max_retries(tmp_path: Path) -> None:
    nodes = [
        FigmaNodeInput(node_id="20:1", page_name="导出", frame_name="Export", layer_path="Toast/Err", text="视频渲染异常"),
    ]
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        extractor = DesignCopyExtractor(_make_settings(tmp_path), http_client=client)
        res = extractor.extract(nodes, mode="live")

    assert call_count == 3  # 1 initial + 2 retries
    assert res.records[0].validation_status == "fallback_rule"
    assert res.metrics.failed_validation_count == 1
    assert res.attempt_logs[-1].status == "failed_final"


def test_live_mode_rejects_unconfigured_key(tmp_path: Path) -> None:
    nodes = [FigmaNodeInput(node_id="1:1", text="开始导出")]
    extractor = DesignCopyExtractor(_make_settings(tmp_path, api_key=""))
    with pytest.raises(LLMExtractionError):
        extractor.extract(nodes, mode="live")
