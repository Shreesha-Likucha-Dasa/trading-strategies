"""Shared NSE F&O Bhavcopy date-range downloader (supports requests or stdlib urllib)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import http.cookiejar
import io
import os
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import urllib.error
import urllib.request
import zipfile

try:
    import requests as _requests
except ImportError:
    _requests = None


UDIFF_SWITCH_DATE = date(2024, 7, 8)
NSE_HEADERS = {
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
    """Return ordered (format_name, url) candidates matching nsebavdownload.py."""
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


def is_valid_bhav_zip(raw_bytes: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            return any(n.lower().endswith(".csv") for n in zf.namelist())
    except Exception:
        return False


def parse_iso_date(raw: Any, label: str = "date") -> date:
    s = str(raw or "").strip()
    if not s:
        raise ValueError(f"Missing {label}.")
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid {label} '{s}' (expected YYYY-MM-DD).") from exc


def plan_sync_weekdays(
    existing_dates: Sequence[str],
    end_date: Optional[date] = None,
    *,
    default_initial_days: int = 10,
    gap_lookback_days: Optional[int] = 365,
    min_gap_weekdays: int = 3,
) -> Tuple[List[date], Optional[date]]:
    """Plan missing weekdays up to end_date without skipping in-between months or tail gaps."""
    target_end = end_date or date.today()
    parsed: List[date] = []
    seen = set()
    for raw in existing_dates:
        try:
            d = datetime.strptime(str(raw).strip(), "%Y-%m-%d").date()
        except ValueError:
            continue
        if d <= target_end and d not in seen:
            seen.add(d)
            parsed.append(d)
    parsed.sort()

    if not parsed:
        start_d = target_end - timedelta(days=max(1, int(default_initial_days)))
        weekdays: List[date] = []
        cur = start_d
        while cur <= target_end:
            if cur.weekday() < 5:
                weekdays.append(cur)
            cur += timedelta(days=1)
        return weekdays, None

    latest_existing = parsed[-1]
    existing_set = set(parsed)
    planned: List[date] = []

    # 1. Detect missing in-between months / >=3 consecutive missing weekdays inside gap window
    first_d = parsed[0]
    gap_start = (
        first_d
        if gap_lookback_days is None
        else max(first_d, target_end - timedelta(days=max(7, int(gap_lookback_days))))
    )
    streak: List[date] = []
    cur = gap_start
    while cur <= latest_existing:
        if cur.weekday() < 5:
            if cur not in existing_set:
                streak.append(cur)
            else:
                if len(streak) >= max(1, int(min_gap_weekdays)):
                    planned.extend(streak)
                streak.clear()
        cur += timedelta(days=1)
    if len(streak) >= max(1, int(min_gap_weekdays)):
        planned.extend(streak)

    # 2. Check all weekdays strictly after latest_existing up to target_end (no forward truncation)
    cur = latest_existing + timedelta(days=1)
    while cur <= target_end:
        if cur.weekday() < 5:
            planned.append(cur)
        cur += timedelta(days=1)

    return planned, latest_existing


class NseArchiveClient:
    """Resilient NSE Archives fetcher using requests when available or stdlib urllib."""

    def __init__(self) -> None:
        self._session = self._new_session()

    @staticmethod
    def _new_session():
        if _requests is not None:
            sess = _requests.Session()
            sess.headers.update(NSE_HEADERS)
            try:
                sess.get("https://www.nseindia.com", timeout=4.0)
            except Exception:
                pass
            return sess
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        opener.addheaders = list(NSE_HEADERS.items())
        try:
            with opener.open("https://www.nseindia.com", timeout=4.0):
                pass
        except Exception:
            pass
        return opener

    def _get(self, url: str, timeout: float = 12.0) -> Tuple[int, bytes]:
        if _requests is not None:
            resp = self._session.get(url, timeout=timeout)
            return int(resp.status_code), resp.content
        req = urllib.request.Request(url, headers=NSE_HEADERS)
        try:
            with self._session.open(req, timeout=timeout) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), b""

    def fetch_day_zip(self, d: date) -> Tuple[str, Optional[bytes], Optional[str]]:
        """Returns ('ok', zip_bytes, fmt) | ('missing', None, None) | ('error', None, msg)."""
        last_err: Optional[str] = None
        for fmt, url in get_bhavcopy_urls(d):
            for attempt in range(1, 3):
                try:
                    status_code, content = self._get(url, timeout=12.0)
                    if status_code == 200 and content[:2] == b"PK":
                        return ("ok", content, fmt)
                    if status_code == 404:
                        break
                    if status_code in (403, 429):
                        last_err = f"HTTP {status_code}"
                        if attempt < 2:
                            time.sleep(3.0)
                            self._session = self._new_session()
                    else:
                        last_err = f"HTTP {status_code}"
                        break
                except TimeoutError:
                    last_err = "Request timed out"
                    if attempt < 2:
                        time.sleep(1.0)
                except urllib.error.URLError as exc:
                    return ("error", None, f"Network offline / NSE unreachable ({exc.reason})")
                except Exception as exc:
                    msg = str(exc)
                    if "ConnectionError" in type(exc).__name__ or "NameResolutionError" in msg:
                        return ("error", None, "Network offline / NSE unreachable")
                    last_err = msg[:80]
                    if attempt < 2:
                        time.sleep(1.0)
        if last_err:
            return ("error", None, last_err)
        return ("missing", None, None)


def download_bhavcopy_range(
    target_dir: str,
    start_date: date,
    end_date: date,
    *,
    downloader: Optional[Callable[[date], Tuple[str, Optional[bytes], Optional[str]]]] = None,
    polite_delay: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    on_file_saved: Optional[Callable[[str, str], None]] = None,
) -> Dict[str, Any]:
    """Download NSE F&O Bhavcopy zips for weekdays in [start_date, end_date] into target_dir."""
    today = date.today()
    if start_date > today:
        raise ValueError(f"Start date ({start_date.isoformat()}) cannot be in the future.")
    if end_date < start_date:
        raise ValueError("End date must be on or after start date.")
    eff_end = min(end_date, today)

    root_dir = os.path.abspath(target_dir)
    os.makedirs(root_dir, exist_ok=True)

    weekdays: List[date] = []
    cur = start_date
    while cur <= eff_end:
        if cur.weekday() < 5:
            weekdays.append(cur)
        cur += timedelta(days=1)

    if not weekdays:
        msg = f"No weekday trading dates in {start_date.isoformat()}–{eff_end.isoformat()}."
        if progress_callback:
            progress_callback(100, 100, msg)
        return {
            "status": "up_to_date",
            "bhav_dir": root_dir,
            "checked_from": start_date.isoformat(),
            "checked_to": eff_end.isoformat(),
            "downloaded_dates": [],
            "skipped_dates": [],
            "missing_or_holiday": [],
            "errors": [],
            "summary": msg,
        }

    fetch_fn = downloader
    if fetch_fn is None:
        if progress_callback:
            progress_callback(5, 100, "Connecting to NSE archives...")
        fetch_fn = NseArchiveClient().fetch_day_zip

    base_name = os.path.basename(os.path.normpath(root_dir))
    year_scoped = len(base_name) == 4 and base_name.isdigit()

    downloaded: List[str] = []
    skipped: List[str] = []
    missing_or_holiday: List[str] = []
    errors: List[Dict[str, str]] = []
    consecutive_errors = 0
    n_days = len(weekdays)

    for i, d in enumerate(weekdays):
        d_iso = d.isoformat()
        if progress_callback:
            pct = 8 + int(round((i / max(1, n_days)) * 78))
            progress_callback(pct, 100, f"Downloading {d_iso} ({i + 1}/{n_days})...")

        if year_scoped and d.strftime("%Y") == base_name:
            month_dir = os.path.join(root_dir, d.strftime("%m"))
        else:
            month_dir = os.path.join(root_dir, d.strftime("%Y"), d.strftime("%m"))
        zip_path = os.path.join(month_dir, f"{d_iso}_fo_bhavcopy.zip")
        csv_path = os.path.join(month_dir, f"{d_iso}_fo_bhavcopy.csv")
        if os.path.exists(zip_path) or os.path.exists(csv_path):
            skipped.append(d_iso)
            continue

        status, payload, info = fetch_fn(d)
        if status == "ok" and payload and is_valid_bhav_zip(payload):
            os.makedirs(month_dir, exist_ok=True)
            tmp_path = f"{zip_path}.tmp.{os.getpid()}"
            with open(tmp_path, "wb") as f:
                f.write(payload)
            os.replace(tmp_path, zip_path)
            downloaded.append(d_iso)
            consecutive_errors = 0
            if on_file_saved is not None:
                try:
                    on_file_saved(d_iso, zip_path)
                except Exception:
                    pass
            if polite_delay and i < n_days - 1:
                time.sleep(random.uniform(0.6, 1.2))
        elif status == "missing":
            missing_or_holiday.append(d_iso)
            consecutive_errors = 0
            if polite_delay and i < n_days - 1:
                time.sleep(0.15)
        else:
            errors.append({"date": d_iso, "error": info or "Download error"})
            consecutive_errors += 1
            if consecutive_errors >= 3:
                break

    chk_from = weekdays[0].isoformat()
    chk_to = weekdays[-1].isoformat()

    if downloaded and not errors:
        dl_status = "downloaded"
        summary = f"Downloaded {len(downloaded)} Bhavcopy day(s) ({downloaded[0]} to {downloaded[-1]})."
    elif downloaded and errors:
        dl_status = "partial"
        summary = (
            f"Downloaded {len(downloaded)} day(s) ({downloaded[0]}–{downloaded[-1]}), "
            f"stopped early on {errors[0]['date']}: {errors[0]['error']}"
        )
    elif errors:
        dl_status = "offline"
        summary = f"Could not reach NSE archives ({errors[0]['error']})."
    elif skipped:
        dl_status = "up_to_date"
        summary = f"All {len(skipped)} trading day(s) in {chk_from}–{chk_to} already exist locally."
    else:
        dl_status = "up_to_date"
        summary = f"No Bhavcopy files published for {chk_from}–{chk_to}."

    if progress_callback:
        progress_callback(100, 100, summary)

    return {
        "status": dl_status,
        "bhav_dir": root_dir,
        "checked_from": chk_from,
        "checked_to": chk_to,
        "downloaded_dates": downloaded,
        "skipped_dates": skipped,
        "missing_or_holiday": missing_or_holiday,
        "errors": errors,
        "summary": summary,
    }
