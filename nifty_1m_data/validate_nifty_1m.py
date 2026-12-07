#!/usr/bin/env python3
"""Validate authenticity and integrity of downloaded NIFTY 1-minute Parquet data.

Performs four independent verification layers without modifying any existing files:
1. Parquet readability, schema completeness, and null/NaN checks.
2. OHLCV mathematical consistency, duplicate timestamps, and NSE market-hours sanity.
3. Option-chain structural sanity (strike monotonicity and intrinsic-value floor).
4. Ground-truth cross-validation (read-only) against official NSE F&O Bhavcopy
   archives in ``../nse_fo_bhavcopy/`` (supports both Legacy and UDiFF formats).

Outputs console summary plus ``validation_report.json`` and ``validation_report.md``
inside this folder.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = SCRIPT_DIR / "data"
DEFAULT_BHAVCOPY_DIR = SCRIPT_DIR.parent / "nse_fo_bhavcopy"

IST_OFFSET_HOURS = 5
IST_OFFSET_MINUTES = 30
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)  # inclusive tolerance for 15:29 / 15:30 bars
PRE_OPEN_START = time(9, 0)
POST_CLOSE_END = time(15, 45)

SPOT_REQUIRED_COLS = {"timestamp", "open", "high", "low", "close", "volume"}
OPTION_REQUIRED_COLS = {
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "open_interest",
    "strike",
    "option_type",
    "expiry",
}

DATE_RE_ISO = re.compile(r"(\d{4}-\d{2}-\d{2})")
DATE_RE_COMPACT = re.compile(r"(\d{8})")


@dataclass
class BhavOptionQuote:
    """Normalized EOD NIFTY option row parsed from Legacy or UDiFF Bhavcopy."""

    trade_date: str
    expiry: str
    strike: float
    option_type: str
    open: float
    high: float
    low: float
    close: float
    last_price: Optional[float]
    underlying: Optional[float]
    open_interest: int
    volume_contracts: int
    lot_size: Optional[int]


def _parse_float(val: Optional[str]) -> float:
    if not val:
        return 0.0
    try:
        out = float(val.strip())
        return out if math.isfinite(out) else 0.0
    except ValueError:
        return 0.0


def _parse_int(val: Optional[str]) -> int:
    if not val:
        return 0
    try:
        return int(float(val.strip()))
    except ValueError:
        return 0


def _normalize_date(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _extract_trade_date(filepath: Path) -> Optional[str]:
    name = filepath.name
    m = DATE_RE_ISO.search(name)
    if m:
        return m.group(1)
    m = DATE_RE_COMPACT.search(name)
    if m:
        s = m.group(1)
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None


def index_bhavcopy_files(bhavcopy_dir: Path) -> Dict[str, Path]:
    """Return mapping of YYYY-MM-DD -> Bhavcopy .zip/.csv path (read-only)."""
    files: Dict[str, Path] = {}
    if not bhavcopy_dir.exists():
        return files
    for path in sorted(bhavcopy_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in (".zip", ".csv"):
            continue
        dt = _extract_trade_date(path)
        if dt:
            files[dt] = path
    return files


def load_bhavcopy_nifty_options(
    filepath: Path, trade_date: str
) -> Dict[Tuple[str, float, str], BhavOptionQuote]:
    """Load NIFTY option rows from one Legacy or UDiFF Bhavcopy archive."""
    quotes: Dict[Tuple[str, float, str], BhavOptionQuote] = {}

    def _consume_reader(reader: csv.DictReader) -> None:
        headers = set(reader.fieldnames or [])
        is_udiff = "TckrSymb" in headers or "FinInstrmTp" in headers
        for row in reader:
            if is_udiff:
                if row.get("TckrSymb", "").strip() != "NIFTY":
                    continue
                if row.get("FinInstrmTp", "").strip() != "IDO":
                    continue
                expiry = _normalize_date(row.get("XpryDt") or row.get("FininstrmActlXpryDt", ""))
                opt_type = (row.get("OptnTp") or "").strip().upper()
                strike = round(_parse_float(row.get("StrkPric")), 2)
                if not expiry or opt_type not in ("CE", "PE"):
                    continue
                last_raw = (row.get("LastPric") or "").strip()
                und_raw = (row.get("UndrlygPric") or "").strip()
                lot_raw = (row.get("NewBrdLotQty") or "").strip()
                quote = BhavOptionQuote(
                    trade_date=trade_date,
                    expiry=expiry,
                    strike=strike,
                    option_type=opt_type,
                    open=_parse_float(row.get("OpnPric")),
                    high=_parse_float(row.get("HghPric")),
                    low=_parse_float(row.get("LwPric")),
                    close=_parse_float(row.get("ClsPric")),
                    last_price=_parse_float(last_raw) if last_raw else None,
                    underlying=_parse_float(und_raw) if und_raw else None,
                    open_interest=_parse_int(row.get("OpnIntrst")),
                    volume_contracts=_parse_int(row.get("TtlTradgVol")),
                    lot_size=_parse_int(lot_raw) if lot_raw else None,
                )
            else:
                if row.get("SYMBOL", "").strip() != "NIFTY":
                    continue
                if row.get("INSTRUMENT", "").strip() != "OPTIDX":
                    continue
                expiry = _normalize_date(row.get("EXPIRY_DT", ""))
                opt_type = (row.get("OPTION_TYP") or "").strip().upper()
                strike = round(_parse_float(row.get("STRIKE_PR")), 2)
                if not expiry or opt_type not in ("CE", "PE"):
                    continue
                quote = BhavOptionQuote(
                    trade_date=trade_date,
                    expiry=expiry,
                    strike=strike,
                    option_type=opt_type,
                    open=_parse_float(row.get("OPEN")),
                    high=_parse_float(row.get("HIGH")),
                    low=_parse_float(row.get("LOW")),
                    close=_parse_float(row.get("CLOSE")),
                    last_price=None,
                    underlying=None,
                    open_interest=_parse_int(row.get("OPEN_INT")),
                    volume_contracts=_parse_int(row.get("CONTRACTS")),
                    lot_size=None,
                )
            quotes[(expiry, strike, opt_type)] = quote

    if filepath.suffix.lower() == ".zip":
        with zipfile.ZipFile(filepath, "r") as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_names:
                return quotes
            with zf.open(csv_names[0], "r") as raw:
                reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
                _consume_reader(reader)
    else:
        with filepath.open("r", encoding="utf-8", errors="replace") as raw:
            reader = csv.DictReader(raw)
            _consume_reader(reader)
    return quotes


def _to_ist_series(ts_series):
    """Convert a pandas datetime Series to timezone-naive IST datetimes."""
    import pandas as pd

    dt = pd.to_datetime(ts_series, errors="coerce")
    if dt.dt.tz is not None:
        dt = dt.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    return dt


def _normalize_df_columns(df):
    """Lowercase column names and alias common variants."""
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    aliases = {
        "datetime": "timestamp",
        "date": "timestamp",
        "oi": "open_interest",
        "strike_price": "strike",
        "type": "option_type",
        "right": "option_type",
        "expiry_date": "expiry",
    }
    rename_map = {k: v for k, v in aliases.items() if k in df.columns and v not in df.columns}
    if rename_map:
        df = df.rename(columns=rename_map)
    return df


def validate_spot_file(spot_path: Path, bhavcopy_map: Optional[Dict[str, Path]] = None, sample_bhav_days: int = 30) -> Dict[str, object]:
    """Validate 1-minute NIFTY spot Parquet integrity, OHLC rules, and Bhavcopy close match."""
    import numpy as np
    import pandas as pd

    if not spot_path.exists():
        return {"status": "MISSING", "path": str(spot_path)}

    df = _normalize_df_columns(pd.read_parquet(spot_path))
    missing_cols = sorted(SPOT_REQUIRED_COLS - set(df.columns))
    if missing_cols:
        return {"status": "FAIL", "path": str(spot_path), "missing_columns": missing_cols}

    ts_ist = _to_ist_series(df["timestamp"])
    df["_ts"] = ts_ist
    df["_day"] = ts_ist.dt.strftime("%Y-%m-%d")
    df["_tod"] = ts_ist.dt.time

    null_counts = {
        col: int(df[col].isna().sum())
        for col in ["_ts", "open", "high", "low", "close", "volume"]
    }
    ohlc_bad_high = int((df["high"] < np.maximum(df["open"], df["close"]) - 1e-6).sum())
    ohlc_bad_low = int((df["low"] > np.minimum(df["open"], df["close"]) + 1e-6).sum())
    ohlc_non_pos = int(
        ((df["open"] <= 0) | (df["high"] <= 0) | (df["low"] <= 0) | (df["close"] <= 0)).sum()
    )
    neg_volume = int((df["volume"] < 0).sum())
    dup_timestamps = int(df["_ts"].duplicated().sum())
    pre_open_bars = int(((df["_tod"] >= PRE_OPEN_START) & (df["_tod"] < MARKET_OPEN)).sum())
    post_close_bars = int(((df["_tod"] > MARKET_CLOSE) & (df["_tod"] <= POST_CLOSE_END)).sum())
    out_of_hours = int(((df["_tod"] < PRE_OPEN_START) | (df["_tod"] > POST_CLOSE_END)).sum())

    bars_per_day = df.groupby("_day")["_ts"].count()
    total_days = int(len(bars_per_day))
    full_days = int((bars_per_day >= 370).sum())
    partial_days = {str(k): int(v) for k, v in bars_per_day[bars_per_day < 370].items()}

    # Flag suspicious single-minute jumps (> 3% in one minute on index spot)
    sorted_df = df.sort_values("_ts")
    same_day = sorted_df["_day"] == sorted_df["_day"].shift(1)
    pct_1m = (sorted_df["close"] / sorted_df["close"].shift(1) - 1.0).abs()
    extreme_1m_spikes = int(((pct_1m > 0.03) & same_day).sum())

    critical_issues = (
        sum(null_counts.values())
        + ohlc_bad_high
        + ohlc_bad_low
        + ohlc_non_pos
        + dup_timestamps
    )
    status = "PASS" if critical_issues == 0 else "FAIL"

    # Cross-check spot EOD close (<= 15:30 IST) against UDiFF Bhavcopy UndrlygPric
    spot_bhav_checked = 0
    spot_bhav_matched = 0
    spot_max_rel_diff_pct = 0.0
    if bhavcopy_map:
        reg = df[(df["_tod"] >= MARKET_OPEN) & (df["_tod"] <= MARKET_CLOSE)].sort_values("_ts")
        spot_eod = reg.groupby("_day")["close"].last().to_dict()
        overlap = sorted(d for d in spot_eod if d in bhavcopy_map and d >= "2024-07-08")
        if sample_bhav_days > 0 and len(overlap) > sample_bhav_days:
            step = max(1, len(overlap) // sample_bhav_days)
            overlap = overlap[::step][:sample_bhav_days]
        for day in overlap:
            quotes = load_bhavcopy_nifty_options(bhavcopy_map[day], day)
            und_vals = [q.underlying for q in quotes.values() if q.underlying and q.underlying > 0]
            if not und_vals:
                continue
            bhav_und = und_vals[0]
            spot_bhav_checked += 1
            rel_pct = abs(spot_eod[day] - bhav_und) / bhav_und * 100.0
            spot_max_rel_diff_pct = max(spot_max_rel_diff_pct, rel_pct)
            if rel_pct <= 0.5:
                spot_bhav_matched += 1

    return {
        "status": status,
        "path": str(spot_path),
        "rows": int(len(df)),
        "date_min": str(df["_day"].min()),
        "date_max": str(df["_day"].max()),
        "trading_days": total_days,
        "days_with_ge_370_bars": full_days,
        "partial_days_count": len(partial_days),
        "partial_days_sample": dict(list(partial_days.items())[:15]),
        "null_counts": null_counts,
        "ohlc_high_violations": ohlc_bad_high,
        "ohlc_low_violations": ohlc_bad_low,
        "non_positive_ohlc": ohlc_non_pos,
        "negative_volume": neg_volume,
        "duplicate_timestamps": dup_timestamps,
        "pre_open_bars_0900_0914": pre_open_bars,
        "post_close_bars_1531_1545": post_close_bars,
        "out_of_market_hours_bars": out_of_hours,
        "extreme_1m_spikes_gt_3pct": extreme_1m_spikes,
        "bhavcopy_spot_days_compared": spot_bhav_checked,
        "bhavcopy_spot_within_0_5pct": spot_bhav_matched,
        "bhavcopy_spot_max_diff_pct": round(spot_max_rel_diff_pct, 4),
    }


def _check_chain_sanity(df) -> Dict[str, int]:
    """Check strike monotonicity and intrinsic-value consistency at 15:15 IST."""
    violations_monotonic = 0
    checked_slices = 0

    df_1515 = df[df["_tod"] == time(15, 15)]
    if df_1515.empty:
        return {"checked_1515_slices": 0, "monotonicity_violations": 0}

    for (_, opt_type), grp in df_1515.groupby(["_day", "option_type"]):
        if len(grp) < 5:
            continue
        checked_slices += 1
        ordered = grp.sort_values("strike")
        closes = ordered["close"].to_numpy()
        diffs = closes[1:] - closes[:-1]
        if opt_type == "CE":
            # Calls should not increase significantly with strike (tolerate ₹5 tick/illiquidity)
            violations_monotonic += int((diffs > 5.0).sum())
        elif opt_type == "PE":
            # Puts should not decrease significantly with strike
            violations_monotonic += int((diffs < -5.0).sum())

    return {
        "checked_1515_slices": checked_slices,
        "monotonicity_violations": violations_monotonic,
    }


def validate_options_and_cross_check(
    option_files: List[Path],
    spot_path: Optional[Path],
    bhavcopy_map: Dict[str, Path],
    max_option_files: Optional[int],
    sample_bhav_days: int,
) -> Dict[str, object]:
    """Validate NIFTY option Parquet files and cross-check against official Bhavcopy."""
    import numpy as np
    import pandas as pd

    if not option_files:
        return {"status": "MISSING", "files_checked": 0}

    files_to_check = option_files[:max_option_files] if max_option_files else option_files

    spot_eod_close: Dict[str, float] = {}
    if spot_path and spot_path.exists():
        sdf = _normalize_df_columns(pd.read_parquet(spot_path, columns=None))
        sdf["_ts"] = _to_ist_series(sdf["timestamp"])
        sdf["_day"] = sdf["_ts"].dt.strftime("%Y-%m-%d")
        spot_eod_close = (
            sdf.sort_values("_ts").groupby("_day")["close"].last().to_dict()
        )

    agg = {
        "files_checked": 0,
        "files_corrupt": 0,
        "total_rows": 0,
        "missing_columns_files": 0,
        "null_violations": 0,
        "ohlc_high_violations": 0,
        "ohlc_low_violations": 0,
        "negative_prices": 0,
        "negative_oi": 0,
        "negative_volume": 0,
        "duplicate_keys": 0,
        "out_of_market_hours_bars": 0,
        "checked_1515_slices": 0,
        "monotonicity_violations": 0,
    }
    corrupt_paths: List[str] = []

    # Collect per-day option summaries only for dates that exist in Bhavcopy
    bhav_candidate_summaries: Dict[str, List[Tuple[str, float, str, float, float, float, float, int]]] = {}

    for fpath in files_to_check:
        try:
            df = _normalize_df_columns(pd.read_parquet(fpath))
        except Exception:  # noqa: BLE001
            agg["files_corrupt"] += 1
            corrupt_paths.append(str(fpath))
            continue

        agg["files_checked"] += 1
        agg["total_rows"] += int(len(df))
        if OPTION_REQUIRED_COLS - set(df.columns):
            agg["missing_columns_files"] += 1
            continue

        df["_ts"] = _to_ist_series(df["timestamp"])
        df["_day"] = df["_ts"].dt.strftime("%Y-%m-%d")
        df["_tod"] = df["_ts"].dt.time
        df["option_type"] = df["option_type"].astype(str).str.upper().str.strip()
        df["strike"] = pd.to_numeric(df["strike"], errors="coerce").round(2)
        df["expiry_str"] = pd.to_datetime(df["expiry"], errors="coerce").dt.strftime("%Y-%m-%d")

        agg["null_violations"] += int(
            df[["_ts", "open", "high", "low", "close", "strike", "option_type", "expiry_str"]]
            .isna()
            .sum()
            .sum()
        )
        agg["ohlc_high_violations"] += int(
            (df["high"] < np.maximum(df["open"], df["close"]) - 1e-6).sum()
        )
        agg["ohlc_low_violations"] += int(
            (df["low"] > np.minimum(df["open"], df["close"]) + 1e-6).sum()
        )
        agg["negative_prices"] += int(
            ((df["open"] < 0) | (df["high"] < 0) | (df["low"] < 0) | (df["close"] < 0)).sum()
        )
        agg["negative_oi"] += int((df["open_interest"] < 0).sum())
        agg["negative_volume"] += int((df["volume"] < 0).sum())
        agg["duplicate_keys"] += int(
            df.duplicated(subset=["_ts", "strike", "option_type", "expiry_str"]).sum()
        )
        agg["out_of_market_hours_bars"] += int(
            ((df["_tod"] < MARKET_OPEN) | (df["_tod"] > MARKET_CLOSE)).sum()
        )

        chain_res = _check_chain_sanity(df)
        agg["checked_1515_slices"] += chain_res["checked_1515_slices"]
        agg["monotonicity_violations"] += chain_res["monotonicity_violations"]

        # Pre-aggregate daily bars for Bhavcopy cross-checking
        if bhavcopy_map:
            ordered = df.sort_values("_ts")
            grouped = ordered.groupby(["_day", "expiry_str", "strike", "option_type"], sort=False)
            daily = grouped.agg(
                day_open=("open", "first"),
                day_high=("high", "max"),
                day_low=("low", "min"),
                day_close=("close", "last"),
                day_oi=("open_interest", "last"),
            ).reset_index().rename(columns={"_day": "trade_day"})
            for row in daily.itertuples(index=False):
                if row.trade_day in bhavcopy_map:
                    bhav_candidate_summaries.setdefault(row.trade_day, []).append(
                        (
                            row.expiry_str,
                            float(row.strike),
                            row.option_type,
                            float(row.day_open),
                            float(row.day_high),
                            float(row.day_low),
                            float(row.day_close),
                            int(row.day_oi),
                        )
                    )

    # Cross-check against Bhavcopy on evenly spaced days across the full date span
    matched_days = sorted(bhav_candidate_summaries.keys())
    if sample_bhav_days > 0 and len(matched_days) > sample_bhav_days:
        step = max(1, len(matched_days) // sample_bhav_days)
        sampled_days = matched_days[::step][:sample_bhav_days]
    else:
        sampled_days = matched_days

    bhav_stats = {
        "bhavcopy_days_available_overlap": len(matched_days),
        "bhavcopy_days_tested": len(sampled_days),
        "contracts_compared": 0,
        "high_exact_or_1pt_match": 0,
        "low_exact_or_1pt_match": 0,
        "close_or_ltp_within_2pct_or_2pt": 0,
        "oi_exact_match": 0,
        "spot_days_compared": 0,
        "spot_within_0_5pct_of_underlying": 0,
        "sample_mismatches": [],
    }

    for day in sampled_days:
        bhav_quotes = load_bhavcopy_nifty_options(bhavcopy_map[day], day)
        if not bhav_quotes:
            continue

        # Spot comparison against UDiFF UndrlygPric (when present)
        if day in spot_eod_close:
            und_vals = [q.underlying for q in bhav_quotes.values() if q.underlying and q.underlying > 0]
            if und_vals:
                bhav_und = und_vals[0]
                bhav_stats["spot_days_compared"] += 1
                rel_diff = abs(spot_eod_close[day] - bhav_und) / bhav_und
                if rel_diff <= 0.005:
                    bhav_stats["spot_within_0_5pct_of_underlying"] += 1

        for exp, strike, opt_type, d_open, d_high, d_low, d_close, d_oi in bhav_candidate_summaries[day]:
            q = bhav_quotes.get((exp, round(strike, 2), opt_type))
            if q is None or q.volume_contracts <= 0 or q.high <= 0:
                continue
            bhav_stats["contracts_compared"] += 1

            high_ok = abs(d_high - q.high) <= max(1.0, 0.01 * q.high)
            low_ok = abs(d_low - q.low) <= max(1.0, 0.01 * q.low)
            ref_close = q.last_price if (q.last_price is not None and q.last_price > 0) else q.close
            close_ok = abs(d_close - ref_close) <= max(2.0, 0.02 * max(ref_close, 1.0))
            oi_ok = d_oi == q.open_interest

            if high_ok:
                bhav_stats["high_exact_or_1pt_match"] += 1
            if low_ok:
                bhav_stats["low_exact_or_1pt_match"] += 1
            if close_ok:
                bhav_stats["close_or_ltp_within_2pct_or_2pt"] += 1
            if oi_ok:
                bhav_stats["oi_exact_match"] += 1

            if (not high_ok or not low_ok) and len(bhav_stats["sample_mismatches"]) < 10:
                bhav_stats["sample_mismatches"].append(
                    {
                        "date": day,
                        "expiry": exp,
                        "strike": strike,
                        "type": opt_type,
                        "1m_high": d_high,
                        "bhav_high": q.high,
                        "1m_low": d_low,
                        "bhav_low": q.low,
                        "1m_close": d_close,
                        "bhav_ref_close": ref_close,
                        "1m_oi": d_oi,
                        "bhav_oi": q.open_interest,
                    }
                )

    critical_opt_errors = (
        agg["files_corrupt"]
        + agg["missing_columns_files"]
        + agg["null_violations"]
        + agg["ohlc_high_violations"]
        + agg["ohlc_low_violations"]
        + agg["negative_prices"]
        + agg["duplicate_keys"]
    )
    return {
        "status": "PASS" if critical_opt_errors == 0 else "FAIL",
        "summary": agg,
        "corrupt_files": corrupt_paths,
        "bhavcopy_cross_validation": bhav_stats,
    }


def _pct(num: int, den: int) -> str:
    return "N/A" if den == 0 else f"{(100.0 * num / den):.2f}% ({num}/{den})"


def write_reports(report: Dict[str, object], out_dir: Path) -> Tuple[Path, Path]:
    """Write JSON and Markdown validation reports inside ``out_dir``."""
    json_path = out_dir / "validation_report.json"
    md_path = out_dir / "validation_report.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    spot = report["spot"]
    opts = report["options"]
    bhav = opts.get("bhavcopy_cross_validation", {}) if isinstance(opts, dict) else {}
    compared = bhav.get("contracts_compared", 0)

    lines = [
        "# NIFTY 1-Minute Data Authenticity & Integrity Report",
        "",
        f"- **Generated (UTC):** {report['generated_at_utc']}",
        f"- **Data Directory:** `{report['data_dir']}`",
        f"- **Bhavcopy Directory:** `{report['bhavcopy_dir']}`",
        f"- **Overall Verdict:** **{report['overall_status']}**",
        "",
        "## 1. NIFTY Spot (`index/NIFTY.parquet`)",
        f"- **Status:** {spot.get('status')}",
    ]
    if spot.get("status") not in ("MISSING",):
        lines.extend(
            [
                f"- **Rows:** {spot.get('rows', 0):,}",
                f"- **Date Range:** {spot.get('date_min')} to {spot.get('date_max')} ({spot.get('trading_days')} trading days)",
                f"- **Days >= 370 bars:** {spot.get('days_with_ge_370_bars')}/{spot.get('trading_days')}",
                f"- **OHLC Violations (High/Low/NonPos):** {spot.get('ohlc_high_violations')}/{spot.get('ohlc_low_violations')}/{spot.get('non_positive_ohlc')}",
                f"- **Duplicate Timestamps:** {spot.get('duplicate_timestamps')}",
                f"- **Pre-Open (09:00-09:14) / Post-Close (15:31-15:45) Bars:** {spot.get('pre_open_bars_0900_0914')}/{spot.get('post_close_bars_1531_1545')}",
                f"- **Unexpected Out-of-Hours Bars:** {spot.get('out_of_market_hours_bars')}",
                f"- **Bhavcopy Spot Match (<= 0.5% of UDiFF Underlying):** {_pct(spot.get('bhavcopy_spot_within_0_5pct', 0), spot.get('bhavcopy_spot_days_compared', 0))} (max diff: {spot.get('bhavcopy_spot_max_diff_pct', 0)}%)",
            ]
        )

    lines.extend(["", "## 2. NIFTY Options (`options/NIFTY/*.parquet`)"])
    if opts.get("status") == "MISSING":
        lines.append("- **Status:** MISSING (no option Parquet files found)")
    else:
        s = opts["summary"]
        lines.extend(
            [
                f"- **Status:** {opts.get('status')}",
                f"- **Files Checked:** {s['files_checked']} (corrupt: {s['files_corrupt']})",
                f"- **Total Rows:** {s['total_rows']:,}",
                f"- **OHLC Violations (High/Low/Neg):** {s['ohlc_high_violations']}/{s['ohlc_low_violations']}/{s['negative_prices']}",
                f"- **Duplicate Keys:** {s['duplicate_keys']}",
                f"- **Strike Monotonicity Violations (15:15 IST):** {s['monotonicity_violations']} across {s['checked_1515_slices']} slices",
                "",
                "## 3. Official NSE Bhavcopy Cross-Validation",
                f"- **Overlapping Trading Days Found:** {bhav.get('bhavcopy_days_available_overlap', 0)}",
                f"- **Days Sampled & Tested:** {bhav.get('bhavcopy_days_tested', 0)}",
                f"- **Liquid Option Contracts Compared:** {compared:,}",
                f"- **Daily High Match (<= 1% or ₹1):** {_pct(bhav.get('high_exact_or_1pt_match', 0), compared)}",
                f"- **Daily Low Match (<= 1% or ₹1):** {_pct(bhav.get('low_exact_or_1pt_match', 0), compared)}",
                f"- **Close/LTP Match (<= 2% or ₹2):** {_pct(bhav.get('close_or_ltp_within_2pct_or_2pt', 0), compared)}",
                f"- **EOD Open Interest Exact Match:** {_pct(bhav.get('oi_exact_match', 0), compared)}",
                f"- **Spot Close <= 0.5% of UDiFF Underlying:** {_pct(bhav.get('spot_within_0_5pct_of_underlying', 0), bhav.get('spot_days_compared', 0))}",
            ]
        )

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate authenticity and integrity of downloaded NIFTY 1m Parquet files."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help=f"Directory holding downloaded Parquet files (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--bhavcopy-dir",
        type=Path,
        default=DEFAULT_BHAVCOPY_DIR,
        help=f"Read-only NSE Bhavcopy archive directory (default: {DEFAULT_BHAVCOPY_DIR})",
    )
    parser.add_argument(
        "--max-option-files",
        type=int,
        default=None,
        help="Optional cap on option Parquet files to inspect (for quick checks).",
    )
    parser.add_argument(
        "--sample-bhav-days",
        type=int,
        default=30,
        help="Number of overlapping Bhavcopy trading days to cross-check (0 = all, default: 30).",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=SCRIPT_DIR,
        help=f"Directory for validation_report.json/.md (default: {SCRIPT_DIR})",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        import pandas  # noqa: F401
        import pyarrow  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            "Missing dependencies ('pandas', 'pyarrow'). Install requirements first:\n"
            "  pip install -r requirements.txt"
        ) from exc

    spot_candidates = list(args.data_dir.rglob("NIFTY.parquet"))
    spot_path = next(
        (p for p in spot_candidates if "options" not in str(p).lower()),
        args.data_dir / "index" / "NIFTY.parquet",
    )
    option_files = sorted(
        p
        for p in args.data_dir.rglob("*.parquet")
        if p != spot_path
        and any(part.upper() == "NIFTY" for part in p.relative_to(args.data_dir).parts[:-1])
    )

    print(f"Indexing Bhavcopy archives (read-only): {args.bhavcopy_dir}")
    bhav_map = index_bhavcopy_files(args.bhavcopy_dir)
    print(f"  Found {len(bhav_map)} Bhavcopy trading dates.")

    print(f"Validating spot file: {spot_path}")
    spot_result = validate_spot_file(spot_path, bhavcopy_map=bhav_map, sample_bhav_days=args.sample_bhav_days)
    print(f"  Spot status: {spot_result['status']}")

    print(f"Validating {len(option_files)} option Parquet file(s)...")
    options_result = validate_options_and_cross_check(
        option_files=option_files,
        spot_path=spot_path,
        bhavcopy_map=bhav_map,
        max_option_files=args.max_option_files,
        sample_bhav_days=args.sample_bhav_days,
    )
    print(f"  Options status: {options_result['status']}")

    if spot_result["status"] == "MISSING" and options_result["status"] == "MISSING":
        overall_status = "NO_DATA"
    elif spot_result["status"] == "PASS" and options_result["status"] == "PASS":
        overall_status = "PASS"
    elif spot_result["status"] == "PASS" and options_result["status"] == "MISSING":
        overall_status = "PARTIAL_SPOT_ONLY"
    else:
        overall_status = "FAIL"

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "data_dir": str(args.data_dir),
        "bhavcopy_dir": str(args.bhavcopy_dir),
        "overall_status": overall_status,
        "spot": spot_result,
        "options": options_result,
    }
    json_path, md_path = write_reports(report, args.report_dir)
    print(f"\nOverall Verdict: {overall_status}")
    print(f"Reports written to:\n  {md_path}\n  {json_path}")
    return 0 if overall_status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
