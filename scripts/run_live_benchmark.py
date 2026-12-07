#!/usr/bin/env python3
"""Run a reproducible end-to-end efficiency benchmark against the 48-node Figma export sample."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.config import SAMPLES_DIR, load_settings
from backend.feishu_client import FeishuBitableClient
from backend.llm_extractor import DesignCopyExtractor
from backend.schemas import ExtractRunRequest
from backend.storage import RunStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Design Ops Copilot extraction & Feishu sync.")
    parser.add_argument("--mode", choices=["auto", "live", "demo"], default="auto")
    parser.add_argument("--sample", default=str(SAMPLES_DIR / "insta360_studio_export.json"))
    parser.add_argument("--sync-feishu", action="store_true", help="Also push validated results to Feishu Bitable")
    parser.add_argument("--dry-run", action="store_true", help="Preview Feishu sync payload without writing")
    args = parser.parse_args()

    settings = load_settings()
    raw = json.loads(Path(args.sample).read_text(encoding="utf-8"))
    req = ExtractRunRequest(**raw, mode=args.mode)

    store = RunStore(settings.db_path)
    rules = store.get_rules()
    extractor = DesignCopyExtractor(settings)
    result = extractor.extract(req.nodes, mode=args.mode, rules=rules)
    m = result.metrics

    print("=" * 64)
    print(f"Design Ops Copilot Benchmark | Mode: {result.execution_mode.upper()} | Model: {result.model_used}")
    print("=" * 64)
    print(f"Total Figma UI nodes     : {m.total_nodes}")
    print(f"Wall-clock time          : {m.wall_time_ms / 1000:.2f} s ({m.wall_time_ms:.1f} ms)")
    print(f"First-pass valid rate    : {m.first_pass_rate:.1f}% ({m.first_pass_valid_count}/{m.total_nodes})")
    print(f"Repaired on retry        : {m.repaired_on_retry_count} (retry batches: {m.retry_attempts_total})")
    print(f"Final schema pass rate   : {m.final_pass_rate:.1f}%")
    print(f"Risk distribution        : high={m.high_risk_count}, medium={m.medium_risk_count}, low={m.low_risk_count}, pass={m.pass_count}")
    print(f"Token usage              : prompt={m.prompt_tokens}, completion={m.completion_tokens}")
    print(f"Manual baseline (@{settings.manual_seconds_per_node:.0f}s/n) : {m.estimated_manual_seconds / 60:.1f} min")
    print(f"Estimated time saved     : {m.time_saved_seconds / 60:.1f} min ({m.speedup_factor:.1f}x faster)")

    sync_data = None
    if args.sync_feishu or args.dry_run:
        feishu = FeishuBitableClient(settings)
        sync_res = feishu.sync_records("cli-benchmark", result.records, dry_run=args.dry_run)
        sync_data = sync_res.model_dump(mode="json")
        print("-" * 64)
        print(
            f"Feishu Bitable sync ({sync_res.mode}): created={sync_res.created_count}, "
            f"updated={sync_res.updated_count}, table={sync_res.table_id}"
        )

    out_path = ROOT / "data" / "benchmark_latest.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "mode": result.execution_mode,
                "model": result.model_used,
                "metrics": m.model_dump(mode="json"),
                "attempt_logs": [lg.model_dump(mode="json") for lg in result.attempt_logs],
                "feishu_sync": sync_data,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Saved report -> {out_path}")


if __name__ == "__main__":
    main()
