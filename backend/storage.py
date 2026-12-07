from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .schemas import (
    AuditRulesConfig,
    AuditedNodeRecord,
    FeishuSyncResult,
    RunMetrics,
    ValidationAttemptLog,
)


class RunStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    project_name TEXT NOT NULL,
                    source TEXT NOT NULL,
                    execution_mode TEXT NOT NULL,
                    model_used TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    attempt_logs_json TEXT NOT NULL,
                    last_feishu_sync_json TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    node_key TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    page_name TEXT NOT NULL,
                    frame_name TEXT NOT NULL,
                    layer_path TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    category TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    issue_codes_json TEXT NOT NULL,
                    normalized_zh TEXT NOT NULL,
                    en_translation TEXT NOT NULL,
                    suggestion TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    validation_status TEXT NOT NULL,
                    validation_notes_json TEXT NOT NULL,
                    applied_to_figma INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS settings_kv (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_audit_items_run_id ON audit_items(run_id);
                """
            )
            # Safe idempotent migration for pre-v2 SQLite files
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(audit_items)").fetchall()}
            if "applied_to_figma" not in cols:
                conn.execute("ALTER TABLE audit_items ADD COLUMN applied_to_figma INTEGER NOT NULL DEFAULT 0")

    def get_rules(self) -> AuditRulesConfig:
        with self._connect() as conn:
            row = conn.execute("SELECT value_json FROM settings_kv WHERE key = 'audit_rules'").fetchone()
            if not row:
                return AuditRulesConfig()
            try:
                return AuditRulesConfig.model_validate_json(row["value_json"])
            except (ValueError, ValidationError) as exc:
                logging.getLogger(__name__).warning("Stored audit_rules JSON is invalid, using defaults: %s", exc)
                return AuditRulesConfig()

    def save_rules(self, rules: AuditRulesConfig) -> AuditRulesConfig:
        now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings_kv (key, value_json, updated_at)
                VALUES ('audit_rules', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (rules.model_dump_json(), now),
            )
        return rules

    def reset_rules(self) -> AuditRulesConfig:
        default_rules = AuditRulesConfig()
        return self.save_rules(default_rules)

    def save_run(
        self,
        project_name: str,
        source: str,
        execution_mode: str,
        model_used: str,
        records: list[AuditedNodeRecord],
        attempt_logs: list[ValidationAttemptLog],
        metrics: RunMetrics,
    ) -> str:
        run_id = f"run-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        created_at = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, project_name, source, execution_mode, model_used,
                    created_at, metrics_json, attempt_logs_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    project_name,
                    source,
                    execution_mode,
                    model_used,
                    created_at,
                    metrics.model_dump_json(),
                    json.dumps([lg.model_dump(mode="json") for lg in attempt_logs], ensure_ascii=False),
                ),
            )
            conn.executemany(
                """
                INSERT INTO audit_items (
                    run_id, node_key, node_id, page_name, frame_name, layer_path,
                    original_text, category, risk_level, issue_codes_json,
                    normalized_zh, en_translation, suggestion, confidence,
                    validation_status, validation_notes_json, applied_to_figma
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        run_id,
                        r.node_key,
                        r.node_id,
                        r.page_name,
                        r.frame_name,
                        r.layer_path,
                        r.original_text,
                        r.category.value,
                        r.risk_level.value,
                        json.dumps([c.value for c in r.issue_codes], ensure_ascii=False),
                        r.normalized_zh,
                        r.en_translation,
                        r.suggestion,
                        r.confidence,
                        r.validation_status,
                        json.dumps(r.validation_notes, ensure_ascii=False),
                        1 if r.applied_to_figma else 0,
                    )
                    for r in records
                ],
            )
        return run_id

    def record_feishu_sync(self, run_id: str, result: FeishuSyncResult) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET last_feishu_sync_json = ? WHERE run_id = ?",
                (result.model_dump_json(), run_id),
            )

    def mark_items_applied(self, node_keys: list[str], run_id: str | None = None) -> int:
        keys = [k.strip() for k in node_keys if k and k.strip()]
        if not keys:
            return 0
        placeholders = ",".join("?" for _ in keys)
        with self._connect() as conn:
            if run_id:
                cur = conn.execute(
                    f"UPDATE audit_items SET applied_to_figma = 1 WHERE run_id = ? AND node_key IN ({placeholders})",
                    [run_id, *keys],
                )
            else:
                cur = conn.execute(
                    f"UPDATE audit_items SET applied_to_figma = 1 WHERE node_key IN ({placeholders})",
                    keys,
                )
            return int(cur.rowcount or 0)

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for row in rows:
            out.append(
                {
                    "run_id": row["run_id"],
                    "project_name": row["project_name"],
                    "source": row["source"],
                    "execution_mode": row["execution_mode"],
                    "model_used": row["model_used"],
                    "created_at": row["created_at"],
                    "metrics": json.loads(row["metrics_json"]),
                    "last_feishu_sync": json.loads(row["last_feishu_sync_json"])
                    if row["last_feishu_sync_json"]
                    else None,
                }
            )
        return out

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return None
            item_rows = conn.execute(
                "SELECT * FROM audit_items WHERE run_id = ? ORDER BY id ASC", (run_id,)
            ).fetchall()

        items = [
            AuditedNodeRecord(
                node_key=ir["node_key"],
                node_id=ir["node_id"],
                page_name=ir["page_name"],
                frame_name=ir["frame_name"],
                layer_path=ir["layer_path"],
                original_text=ir["original_text"],
                category=ir["category"],
                risk_level=ir["risk_level"],
                issue_codes=json.loads(ir["issue_codes_json"]),
                normalized_zh=ir["normalized_zh"],
                en_translation=ir["en_translation"],
                suggestion=ir["suggestion"],
                confidence=ir["confidence"],
                validation_status=ir["validation_status"],
                validation_notes=json.loads(ir["validation_notes_json"]),
                applied_to_figma=bool(ir["applied_to_figma"]),
            ).model_dump(mode="json")
            for ir in item_rows
        ]
        return {
            "run_id": row["run_id"],
            "project_name": row["project_name"],
            "source": row["source"],
            "execution_mode": row["execution_mode"],
            "model_used": row["model_used"],
            "created_at": row["created_at"],
            "metrics": json.loads(row["metrics_json"]),
            "attempt_logs": json.loads(row["attempt_logs_json"]),
            "last_feishu_sync": json.loads(row["last_feishu_sync_json"])
            if row["last_feishu_sync_json"]
            else None,
            "items": items,
        }

    def dashboard_summary(self) -> dict[str, Any]:
        runs = self.list_runs(limit=100)
        total_nodes = sum(r["metrics"]["total_nodes"] for r in runs)
        total_saved_s = round(sum(r["metrics"]["time_saved_seconds"] for r in runs), 1)
        total_first_pass = sum(r["metrics"]["first_pass_valid_count"] for r in runs)
        total_final_valid = sum(
            r["metrics"]["first_pass_valid_count"] + r["metrics"]["repaired_on_retry_count"] for r in runs
        )
        live_runs = sum(1 for r in runs if r["execution_mode"] == "live")
        synced_runs = sum(
            1 for r in runs if r["last_feishu_sync"] and r["last_feishu_sync"].get("mode") == "live"
        )
        return {
            "total_runs": len(runs),
            "live_runs": live_runs,
            "synced_live_runs": synced_runs,
            "total_nodes_processed": total_nodes,
            "total_time_saved_minutes": round(total_saved_s / 60.0, 1),
            "avg_first_pass_rate": round((total_first_pass / total_nodes) * 100, 1) if total_nodes else 0.0,
            "avg_final_pass_rate": round((total_final_valid / total_nodes) * 100, 1) if total_nodes else 0.0,
        }
