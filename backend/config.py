from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SAMPLES_DIR = PROJECT_ROOT / "samples"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"


def _is_real_value(value: str) -> bool:
    v = (value or "").strip()
    if not v:
        return False
    placeholder_prefixes = (
        "sk-replace",
        "cli_replace",
        "replace_with",
        "your_",
        "YOUR_",
    )
    return not any(v.startswith(p) for p in placeholder_prefixes)


@dataclass(frozen=True)
class Settings:
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout_seconds: float
    llm_batch_size: int
    llm_max_retries: int
    feishu_app_id: str
    feishu_app_secret: str
    feishu_bitable_app_token: str
    feishu_bitable_table_id: str
    feishu_base_url: str
    host: str
    port: int
    manual_seconds_per_node: float
    db_path: Path
    feishu_webhook_url: str = ""

    @property
    def llm_configured(self) -> bool:
        return _is_real_value(self.llm_api_key) and bool(self.llm_base_url.strip()) and bool(self.llm_model.strip())

    @property
    def feishu_configured(self) -> bool:
        return all(
            _is_real_value(v)
            for v in (
                self.feishu_app_id,
                self.feishu_app_secret,
                self.feishu_bitable_app_token,
                self.feishu_bitable_table_id,
            )
        )

    @property
    def feishu_webhook_configured(self) -> bool:
        return _is_real_value(self.feishu_webhook_url) and self.feishu_webhook_url.startswith("http")

    def public_status(self) -> dict:
        return {
            "llm_configured": self.llm_configured,
            "llm_model": self.llm_model if self.llm_configured else None,
            "llm_base_url": self.llm_base_url if self.llm_configured else None,
            "feishu_configured": self.feishu_configured,
            "feishu_table_ready": self.feishu_configured,
            "feishu_webhook_configured": self.feishu_webhook_configured,
            "manual_seconds_per_node": self.manual_seconds_per_node,
        }


def load_settings(env_file: Path | None = None, db_path: Path | None = None) -> Settings:
    dotenv_path = env_file or (PROJECT_ROOT / ".env")
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=True)

    resolved_db = db_path or Path(os.getenv("DESIGN_OPS_DB_PATH", str(DATA_DIR / "design_ops.db")))
    return Settings(
        llm_base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/"),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", "deepseek-chat"),
        llm_timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "45")),
        llm_batch_size=max(1, min(30, int(os.getenv("LLM_BATCH_SIZE", "12")))),
        llm_max_retries=max(0, min(4, int(os.getenv("LLM_MAX_RETRIES", "2")))),
        feishu_app_id=os.getenv("FEISHU_APP_ID", ""),
        feishu_app_secret=os.getenv("FEISHU_APP_SECRET", ""),
        feishu_bitable_app_token=os.getenv("FEISHU_BITABLE_APP_TOKEN", ""),
        feishu_bitable_table_id=os.getenv("FEISHU_BITABLE_TABLE_ID", ""),
        feishu_base_url=os.getenv("FEISHU_BASE_URL", "https://open.feishu.cn/open-apis").rstrip("/"),
        feishu_webhook_url=os.getenv("FEISHU_WEBHOOK_URL", "").strip(),
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8787")),
        manual_seconds_per_node=float(os.getenv("MANUAL_SECONDS_PER_NODE", "45")),
        db_path=resolved_db,
    )
