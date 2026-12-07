#!/usr/bin/env python3
"""Safely remove duplicate rows from downloaded NIFTY option Parquet files.

Reads each file under ``data/options/NIFTY/``, verifies whether duplicates on
``(timestamp, strike, option_type, expiry)`` are exact clones or have conflicts,
writes a ZSTD-compressed Parquet preserving the original Arrow schema via an
atomic temp-file swap, and logs a summary report.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OPTIONS_DIR = SCRIPT_DIR / "data" / "options" / "NIFTY"
KEY_COLS = ["timestamp", "strike", "option_type", "expiry"]


def deduplicate_file(path: Path, dry_run: bool = False) -> Dict[str, object]:
    """Deduplicate one Parquet file safely, preserving Arrow schema and ZSTD compression."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    orig_schema = table.schema
    df = table.to_pandas()
    rows_before = int(len(df))

    key_dups = int(df.duplicated(subset=KEY_COLS).sum())
    if key_dups == 0:
        return {
            "file": path.name,
            "status": "clean",
            "rows_before": rows_before,
            "rows_after": rows_before,
            "duplicates_removed": 0,
            "conflicting_keys": 0,
            "bytes_before": path.stat().st_size,
            "bytes_after": path.stat().st_size,
        }

    exact_dups = int(df.duplicated().sum())
    conflicting_keys = max(0, key_dups - exact_dups)

    # If any conflicting keys exist, keep the highest-volume bar before dropping
    if conflicting_keys > 0 and "volume" in df.columns:
        dedup = (
            df.sort_values("volume", ascending=False, kind="mergesort")
            .drop_duplicates(subset=KEY_COLS, keep="first")
            .sort_values(["timestamp", "strike", "option_type"], kind="mergesort")
            .reset_index(drop=True)
        )
    else:
        dedup = df.drop_duplicates(subset=KEY_COLS, keep="first").reset_index(drop=True)

    rows_after = int(len(dedup))
    bytes_before = path.stat().st_size

    if dry_run:
        return {
            "file": path.name,
            "status": "would_dedup",
            "rows_before": rows_before,
            "rows_after": rows_after,
            "duplicates_removed": rows_before - rows_after,
            "conflicting_keys": conflicting_keys,
            "bytes_before": bytes_before,
            "bytes_after": bytes_before,
        }

    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        out_table = pa.Table.from_pandas(dedup, schema=orig_schema, preserve_index=False)
        pq.write_table(out_table, tmp_path, compression="zstd")
        # Verify written temp file before atomic replace
        pf_check = pq.ParquetFile(tmp_path)
        if pf_check.metadata.num_rows != rows_after:
            raise RuntimeError(
                f"Row count mismatch after write: expected {rows_after}, got {pf_check.metadata.num_rows}"
            )
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    bytes_after = path.stat().st_size
    return {
        "file": path.name,
        "status": "deduplicated",
        "rows_before": rows_before,
        "rows_after": rows_after,
        "duplicates_removed": rows_before - rows_after,
        "conflicting_keys": conflicting_keys,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove duplicate rows from downloaded NIFTY option Parquet files."
    )
    parser.add_argument(
        "--options-dir",
        type=Path,
        default=DEFAULT_OPTIONS_DIR,
        help=f"Directory containing option Parquet files (default: {DEFAULT_OPTIONS_DIR})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect duplicates without modifying any Parquet files.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    files = sorted(args.options_dir.glob("*.parquet"))
    if not files:
        print(f"No option Parquet files found in {args.options_dir}")
        return 1

    results: List[Dict[str, object]] = []
    total_removed = 0
    total_conflicts = 0
    total_bytes_before = 0
    total_bytes_after = 0

    for idx, fpath in enumerate(files, start=1):
        res = deduplicate_file(fpath, dry_run=args.dry_run)
        results.append(res)
        total_removed += int(res["duplicates_removed"])
        total_conflicts += int(res["conflicting_keys"])
        total_bytes_before += int(res["bytes_before"])
        total_bytes_after += int(res["bytes_after"])
        if idx % 25 == 0 or idx == len(files):
            print(
                f"[{idx}/{len(files)}] {res['file']}: "
                f"-{res['duplicates_removed']:,} dup rows (conflicts: {res['conflicting_keys']})"
            )

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "options_dir": str(args.options_dir),
        "dry_run": args.dry_run,
        "files_processed": len(files),
        "total_duplicates_removed": total_removed,
        "total_conflicting_keys": total_conflicts,
        "mb_before": round(total_bytes_before / (1024 * 1024), 2),
        "mb_after": round(total_bytes_after / (1024 * 1024), 2),
        "files_with_conflicts": [r for r in results if r["conflicting_keys"] > 0],
    }
    report_path = SCRIPT_DIR / "dedup_report.json"
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(
        f"\nDone: removed {total_removed:,} duplicate rows across {len(files)} files "
        f"(conflicting keys: {total_conflicts:,})."
    )
    print(f"Disk size: {summary['mb_before']} MB -> {summary['mb_after']} MB")
    print(f"Report written to: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
