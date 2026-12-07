#!/usr/bin/env python3
"""Download NIFTY 1-minute spot and expired option chain Parquet files from Hugging Face.

All downloaded files are stored inside this folder's ``data/`` subdirectory so
existing repository code and datasets remain untouched.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ID = "thetrademarkk/india-index-options-1m"
REPO_TYPE = "dataset"
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"
YEAR_RE = re.compile(r"(20\d{2})")


def _is_nifty_parquet(rel_path: str) -> bool:
    """Return True only for NIFTY spot/options Parquet files (excluding BANKNIFTY/FINNIFTY)."""
    if not rel_path.lower().endswith(".parquet"):
        return False
    parts = Path(rel_path).parts
    if parts[-1].upper() == "NIFTY.PARQUET":
        return True
    return any(part.upper() == "NIFTY" for part in parts[:-1])


def _extract_year(rel_path: str) -> Optional[int]:
    """Extract a 4-digit year from an option expiry path, if present."""
    matches = YEAR_RE.findall(rel_path)
    if not matches:
        return None
    return int(matches[-1])


def discover_nifty_files(
    repo_id: str,
    token: Optional[str],
    spot_only: bool,
    options_only: bool,
    start_year: Optional[int],
    end_year: Optional[int],
    months: Optional[List[str]] = None,
) -> List[str]:
    """List NIFTY Parquet files available in the Hugging Face dataset repository."""
    try:
        from huggingface_hub import HfApi
    except ImportError as exc:
        raise SystemExit(
            "Missing dependency 'huggingface_hub'. Install requirements first:\n"
            "  pip install -r requirements.txt"
        ) from exc

    api = HfApi(token=token)
    all_files = api.list_repo_files(repo_id=repo_id, repo_type=REPO_TYPE)

    selected: List[str] = []
    for rel_path in sorted(all_files):
        if not _is_nifty_parquet(rel_path):
            continue
        is_spot = Path(rel_path).name.upper() == "NIFTY.PARQUET" and "options" not in rel_path.lower()
        if spot_only and not is_spot:
            continue
        if options_only and is_spot:
            continue
        if not is_spot and (start_year is not None or end_year is not None):
            yr = _extract_year(rel_path)
            if yr is not None:
                if start_year is not None and yr < start_year:
                    continue
                if end_year is not None and yr > end_year:
                    continue
        if not is_spot and months:
            if not any(m in rel_path for m in months):
                continue
        selected.append(rel_path)
    return selected


def verify_parquet_file(local_path: Path) -> Tuple[bool, int, Optional[str]]:
    """Verify Parquet readability and return (ok, num_rows, error_msg)."""
    try:
        import pyarrow.parquet as pq
    except ImportError:
        # Fall back to magic-byte check if pyarrow is absent
        try:
            with local_path.open("rb") as fh:
                head = fh.read(4)
                fh.seek(-4, os.SEEK_END)
                tail = fh.read(4)
            ok = head == b"PAR1" and tail == b"PAR1"
            return ok, -1, None if ok else "Invalid PAR1 magic bytes"
        except OSError as exc:
            return False, 0, str(exc)

    try:
        pf = pq.ParquetFile(local_path)
        return True, pf.metadata.num_rows, None
    except Exception as exc:  # noqa: BLE001
        return False, 0, str(exc)


def download_files(
    files: List[str],
    output_dir: Path,
    repo_id: str,
    token: Optional[str],
    skip_existing: bool,
    verify: bool,
    workers: int,
    manifest_path: Path,
) -> Dict[str, object]:
    """Download each selected Parquet file into ``output_dir`` using worker threads."""
    from huggingface_hub import hf_hub_download

    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    failures = []
    total = len(files)
    print_lock = threading.Lock()

    def _process_one(idx: int, rel_path: str):
        target = output_dir / rel_path
        if skip_existing and target.exists() and target.stat().st_size > 0:
            ok, num_rows, err = (verify_parquet_file(target) if verify else (True, -1, None))
            if ok:
                with print_lock:
                    print(f"[{idx}/{total}] SKIP (valid local): {rel_path} ({num_rows} rows)", flush=True)
                return {
                    "ok": True,
                    "record": {
                        "path": rel_path,
                        "bytes": target.stat().st_size,
                        "rows": num_rows,
                        "status": "cached",
                    },
                }
            with print_lock:
                print(f"[{idx}/{total}] RE-DOWNLOAD (corrupt local: {err}): {rel_path}", flush=True)

        with print_lock:
            print(f"[{idx}/{total}] Downloading: {rel_path} ...", flush=True)
        try:
            downloaded = hf_hub_download(
                repo_id=repo_id,
                repo_type=REPO_TYPE,
                filename=rel_path,
                local_dir=str(output_dir),
                token=token,
            )
            local_path = Path(downloaded)
            ok, num_rows, err = (verify_parquet_file(local_path) if verify else (True, -1, None))
            if not ok:
                with print_lock:
                    print(f"  [ERROR] Verification failed for {rel_path}: {err}", file=sys.stderr, flush=True)
                return {"ok": False, "failure": {"path": rel_path, "error": err or "Verification failed"}}
            size_bytes = local_path.stat().st_size
            with print_lock:
                print(f"  OK [{idx}/{total}] {rel_path} ({size_bytes / (1024 * 1024):.2f} MB, {num_rows} rows)", flush=True)
            return {
                "ok": True,
                "record": {
                    "path": rel_path,
                    "bytes": size_bytes,
                    "rows": num_rows,
                    "status": "downloaded",
                },
            }
        except Exception as exc:  # noqa: BLE001
            with print_lock:
                print(f"  [ERROR] Failed {rel_path}: {exc}", file=sys.stderr, flush=True)
            return {"ok": False, "failure": {"path": rel_path, "error": str(exc)}}

    max_workers = max(1, workers)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {
            pool.submit(_process_one, idx, rel_path): rel_path
            for idx, rel_path in enumerate(files, start=1)
        }
        for fut in as_completed(future_map):
            res = fut.result()
            if res["ok"]:
                records.append(res["record"])
            else:
                failures.append(res["failure"])

    records.sort(key=lambda r: r["path"])
    failures.sort(key=lambda r: r["path"])
    manifest = {
        "repo_id": repo_id,
        "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
        "output_dir": str(output_dir),
        "workers": max_workers,
        "total_requested": total,
        "total_succeeded": len(records),
        "total_failed": len(failures),
        "total_bytes": sum(r["bytes"] for r in records),
        "files": records,
        "failures": failures,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download NIFTY 1-minute spot and option chain Parquet files from Hugging Face."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help=f"Target directory inside this folder (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--repo-id",
        default=REPO_ID,
        help=f"Hugging Face dataset repo ID (default: {REPO_ID})",
    )
    parser.add_argument(
        "--start-year",
        type=int,
        default=None,
        help="Optional minimum expiry year for option files (e.g. 2021).",
    )
    parser.add_argument(
        "--end-year",
        type=int,
        default=None,
        help="Optional maximum expiry year for option files (e.g. 2026).",
    )
    parser.add_argument(
        "--months",
        nargs="+",
        default=None,
        help="Optional YYYY-MM expiry prefixes to filter option files (e.g. 2024-10 2024-11 2024-12).",
    )
    parser.add_argument(
        "--spot-only",
        action="store_true",
        help="Download only NIFTY spot 1-minute Parquet (skip options).",
    )
    parser.add_argument(
        "--options-only",
        action="store_true",
        help="Download only NIFTY option Parquet files (skip spot).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Number of parallel download threads (default: 4).",
    )
    parser.add_argument(
        "--manifest-path",
        type=Path,
        default=None,
        help="Optional custom JSON manifest path (useful for parallel runs).",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Limit number of files (useful for a quick test download).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List matching NIFTY files in the repo and exit without downloading.",
    )
    parser.add_argument(
        "--no-skip-existing",
        action="store_true",
        help="Re-download even if a valid local file already exists.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip pyarrow Parquet readability check after download.",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("HF_TOKEN"),
        help="Optional Hugging Face access token (defaults to HF_TOKEN env var).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    print(f"Inspecting Hugging Face dataset: {args.repo_id}")
    files = discover_nifty_files(
        repo_id=args.repo_id,
        token=args.token,
        spot_only=args.spot_only,
        options_only=args.options_only,
        start_year=args.start_year,
        end_year=args.end_year,
        months=args.months,
    )
    if args.max_files is not None:
        files = files[: max(0, args.max_files)]

    print(f"Found {len(files)} NIFTY Parquet file(s).")
    if not files:
        print("No matching files found.", file=sys.stderr)
        return 1

    if args.dry_run:
        for path in files:
            print(f"  {path}")
        return 0

    manifest_path = args.manifest_path or (args.output_dir / "download_manifest.json")
    manifest = download_files(
        files=files,
        output_dir=args.output_dir,
        repo_id=args.repo_id,
        token=args.token,
        skip_existing=not args.no_skip_existing,
        verify=not args.no_verify,
        workers=args.workers,
        manifest_path=manifest_path,
    )
    total_mb = manifest["total_bytes"] / (1024 * 1024)
    print(
        f"\nCompleted: {manifest['total_succeeded']}/{manifest['total_requested']} files "
        f"({total_mb:.2f} MB), {manifest['total_failed']} failed."
    )
    print(f"Manifest written to: {manifest_path}")
    return 0 if manifest["total_failed"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
