"""Self-contained NSE F&O Bhavcopy incremental downloader for Signal Engine.

Matches nsebavdownload.py's folder/filename format (YYYY/MM/YYYY-MM-DD_fo_bhavcopy.zip)
without modifying nsebavdownload.py or touching V3.1's cache DB.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import io
import os
import random
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import zipfile

import requests

from .store import SignalDataStore

UDIFF_SWITCH_DATE = date(2024, 7, 8)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/all-reports-derivatives",
    "Connection": "keep-alive",
}


def get_bhavcopy_urls(d: date) -> List[Tuple[str, str]]:
    """Return ordered (format_name, url) candidates for a given trade date."""
    udiff_url = (
        f"https://nsearchives.nseindia.com/content/fo/"
        f"BhavCopy_NSE_FO_0_0_0_{d.strftime('%Y%m%d')}_F_0000.csv.zip"
    )
    month_upper = d.strftime("%b").upper()
    legacy_url = (
        f"https://nsearchives.nseindia.com/content/historical/DERIVATIVES/"
        f"{d.strftime('%Y')}/{month_upper}/fo{d.strftime('%d')}{month_upper}{d.strftime('%Y')}bhav.csv.zip"
    )
    if d >= UDIFF_SWITCH_DATE:
        return [("UDiFF", udiff_url), ("Legacy", legacy_url)]
    return [("Legacy", legacy_url), ("UDiFF", udiff_url)]


class _NseBhavSession:
    """Thin resilient NSE Archives fetcher mirroring nsebavdownload.py."""

    def __init__(self) -> None:
        self.session = self._new_session()

    @staticmethod
    def _new_session() -> requests.Session:
        sess = requests.Session()
        sess.headers.update(HEADERS)
        try:
            sess.get("https://www.nseindia.com", timeout=4.0)
        except requests.RequestException:
            pass
        return sess

    def fetch_day_zip(self, d: date) -> Tuple[str, Optional[bytes], Optional[str]]:
        """Returns ('ok', zip_bytes, fmt) | ('missing', None, None) | ('error', None, msg)."""
        last_err: Optional[str] = None
        for fmt, url in get_bhavcopy_urls(d):
            for attempt in range(1, 3):
                try:
                    resp = self.session.get(url, timeout=12.0)
                    if resp.status_code == 200 and resp.content[:2] == b"PK":
                        return ("ok", resp.content, fmt)
                    if resp.status_code == 404:
                        break
                    if resp.status_code in (403, 429):
                        last_err = f"HTTP {resp.status_code}"
                        if attempt < 2:
                            time.sleep(3.0)
                            self.session = self._new_session()
                    else:
                        last_err = f"HTTP {resp.status_code}"
                        break
                except requests.Timeout:
                    last_err = "Request timed out"
                    if attempt < 2:
                        time.sleep(1.0)
                except requests.ConnectionError:
                    return ("error", None, "Network offline / NSE unreachable")
                except requests.RequestException as exc:
                    last_err = str(exc)[:80]
                    if attempt < 2:
                        time.sleep(1.0)
        if last_err:
            return ("error", None, last_err)
        return ("missing", None, None)


def _is_valid_bhav_zip(raw_bytes: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            return any(n.lower().endswith(".csv") for n in zf.namelist())
    except Exception:
        return False


def sync_missing_bhavcopies(
    store: SignalDataStore,
    *,
    end_date: Optional[date] = None,
    max_lookback_days: int = 60,
    downloader: Optional[Callable[[date], Tuple[str, Optional[bytes], Optional[str]]]] = None,
    polite_delay: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Check from latest available Bhavcopy up to end_date and download any missing weekdays."""
    if progress_callback:
        progress_callback(4, 100, "Scanning local Bhavcopy folder...")

    idx = store.refresh_if_needed()
    root_dir = idx.root_path if idx else store.store.root_path
    os.makedirs(root_dir, exist_ok=True)

    target_end = end_date or date.today()
    dates_sorted = sorted(idx.files_by_date.keys()) if (idx and idx.files_by_date) else []
    latest_existing: Optional[date] = None
    if dates_sorted:
        try:
            latest_existing = datetime.strptime(dates_sorted[-1], "%Y-%m-%d").date()
        except ValueError:
            latest_existing = None

    if latest_existing is not None:
        start_d = latest_existing + timedelta(days=1)
    else:
        start_d = target_end - timedelta(days=10)

    floor_d = target_end - timedelta(days=max(7, int(max_lookback_days)))
    if start_d < floor_d:
        start_d = floor_d

    weekdays: List[date] = []
    cur = start_d
    while cur <= target_end:
        if cur.weekday() < 5:
            weekdays.append(cur)
        cur += timedelta(days=1)

    if not weekdays:
        msg = (
            f"Up to date — Latest Bhavcopy is {latest_existing.isoformat()}"
            if latest_existing
            else "No weekdays to check."
        )
        if progress_callback:
            progress_callback(100, 100, msg)
        return {
            "status": "up_to_date",
            "checked_from": None,
            "checked_to": None,
            "downloaded_dates": [],
            "skipped_dates": [],
            "missing_or_holiday": [],
            "errors": [],
            "summary": msg,
        }

    fetch_fn = downloader
    if fetch_fn is None:
        if progress_callback:
            progress_callback(10, 100, "Connecting to NSE archives...")
        nse_sess = _NseBhavSession()
        fetch_fn = nse_sess.fetch_day_zip

    downloaded: List[str] = []
    skipped: List[str] = []
    missing_or_holiday: List[str] = []
    errors: List[Dict[str, str]] = []
    consecutive_errors = 0

    n_days = len(weekdays)
    for i, d in enumerate(weekdays):
        d_iso = d.isoformat()
        if progress_callback:
            pct = 12 + int(round((i / max(1, n_days)) * 66))
            progress_callback(pct, 100, f"Checking NSE for {d_iso} ({i + 1}/{n_days})...")

        month_dir = os.path.join(root_dir, d.strftime("%Y"), d.strftime("%m"))
        zip_path = os.path.join(month_dir, f"{d_iso}_fo_bhavcopy.zip")
        csv_path = os.path.join(month_dir, f"{d_iso}_fo_bhavcopy.csv")
        if os.path.exists(zip_path) or os.path.exists(csv_path):
            skipped.append(d_iso)
            continue

        status, payload, info = fetch_fn(d)
        if status == "ok" and payload and _is_valid_bhav_zip(payload):
            os.makedirs(month_dir, exist_ok=True)
            tmp_path = f"{zip_path}.tmp.{os.getpid()}"
            with open(tmp_path, "wb") as f:
                f.write(payload)
            os.replace(tmp_path, zip_path)
            downloaded.append(d_iso)
            consecutive_errors = 0
            if polite_delay and i < n_days - 1:
                time.sleep(random.uniform(0.8, 1.4))
        elif status == "missing":
            missing_or_holiday.append(d_iso)
            consecutive_errors = 0
            if polite_delay and i < n_days - 1:
                time.sleep(0.2)
        else:
            errors.append({"date": d_iso, "error": info or "Download error"})
            consecutive_errors += 1
            if consecutive_errors >= 2:
                # Abort early when NSE archives are offline/blocked instead of hanging each day
                break

    if downloaded:
        if progress_callback:
            progress_callback(82, 100, f"Downloaded {len(downloaded)} day(s) · Updating causal signal panel...")
        store.refresh_if_needed()
        store.get_panel(progress_callback=lambda done, tot, m: (
            progress_callback(82 + int(round((done / max(1, tot)) * 16)), 100, m)
            if progress_callback else None
        ))
    else:
        store.refresh_if_needed()

    chk_from = weekdays[0].isoformat()
    chk_to = weekdays[-1].isoformat()

    if downloaded and not errors:
        sync_status = "downloaded"
        summary = (
            f"Downloaded {len(downloaded)} new Bhavcopy day(s) "
            f"({downloaded[0]} to {downloaded[-1]}) · Panel updated."
        )
    elif downloaded and errors:
        sync_status = "partial"
        summary = (
            f"Downloaded {len(downloaded)} day(s) ({downloaded[0]}–{downloaded[-1]}), "
            f"stopped early on {errors[0]['date']}: {errors[0]['error']}"
        )
    elif errors:
        sync_status = "offline"
        summary = (
            f"Could not reach NSE archives ({errors[0]['error']}). "
            f"Kept existing data ({latest_existing.isoformat() if latest_existing else 'none'})."
        )
    else:
        sync_status = "up_to_date"
        summary = (
            f"No new files published yet for {chk_from}–{chk_to} "
            f"(Latest stays {latest_existing.isoformat() if latest_existing else 'none'})."
        )

    if progress_callback:
        progress_callback(100, 100, summary)

    return {
        "status": sync_status,
        "checked_from": chk_from,
        "checked_to": chk_to,
        "downloaded_dates": downloaded,
        "skipped_dates": skipped,
        "missing_or_holiday": missing_or_holiday,
        "errors": errors,
        "summary": summary,
    }
