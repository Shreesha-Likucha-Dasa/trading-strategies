"""V3.1 Straddle Strategy Lab Server (V3 + Multi-Strategy Combiner & Net Profit/Loss Analytics).

Leaves app_v3.py & backtester_v3.py untouched.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
from datetime import date, datetime, timedelta
import io
import json
import os
import random
import re
import threading
import time
import urllib.parse
import uuid
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from backtester_v3_1 import (
    V3_1_PRESETS,
    V3_1_SL_MULTIPLIERS,
    _trim_heap,
    leg_signature,
    normalize_leg_spec,
    run_v3_1_backtest,
    run_v3_1_batch_backtest,
)
from bhavcopy_loader import BhavcopyStore
from cache_store import DEFAULT_CACHE_DB, PersistentCache, make_backtest_cache_key
from excel_export_v3_1 import build_v3_1_excel_workbook
from server_utils import (
    AsyncJobTracker,
    add_deploy_cli_args,
    env_bool,
    execute_bhavcopy_download,
    normalize_base_path,
    resolve_bhav_dir,
    resolve_cache_db_path,
    resolve_download_params,
    send_json,
    send_redirect,
    serve_static_file,
    should_open_browser,
    strip_base_path,
)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static_v3_1")
DEFAULT_BHAV_REL = "nse_fo_bhavcopy"
SHOW_IV_DETAILS = False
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


def _get_bhavcopy_urls(d: date) -> List[Tuple[str, str]]:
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


def _is_valid_bhav_zip(raw_bytes: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            return any(n.lower().endswith(".csv") for n in zf.namelist())
    except Exception:
        return False


class _NseArchiveClient:
    """Thin NSE Archives fetcher matching nsebavdownload.py with clean offline handling."""

    def __init__(self) -> None:
        self.session = self._new_session()

    @staticmethod
    def _new_session() -> requests.Session:
        sess = requests.Session()
        sess.headers.update(NSE_HEADERS)
        try:
            sess.get("https://www.nseindia.com", timeout=4.0)
        except requests.RequestException:
            pass
        return sess

    def fetch_day_zip(self, d: date) -> Tuple[str, Optional[bytes], Optional[str]]:
        last_err: Optional[str] = None
        for fmt, url in _get_bhavcopy_urls(d):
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

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class AppStateV3_1:
    """Thread-safe container for V3.1 single & multi-strategy backtester with persistent cache."""

    def __init__(self, initial_path: str, cache_db_path: str = DEFAULT_CACHE_DB, show_iv_details: bool = SHOW_IV_DETAILS):
        self._lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self.show_iv_details = bool(show_iv_details)
        self.cache = PersistentCache(cache_db_path)
        self._bhav_dir = os.path.abspath(initial_path)
        self._init_error: Optional[str] = None
        if os.path.isdir(self._bhav_dir):
            self.store: Optional[BhavcopyStore] = BhavcopyStore(self._bhav_dir, cache=self.cache, max_days_in_ram=1)
            self._bhav_dir = self.store.root_path
        else:
            self.store = None
            self._init_error = (
                f"Bhavcopy directory not found: {self._bhav_dir}. "
                "Use 'Change Folder' or set BHAV_DIR."
            )
        self._result_cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._dl_jobs = AsyncJobTracker()

    def refresh_if_needed(self) -> None:
        """Re-scan Bhavcopy directory if new files/months were added on disk."""
        with self._scan_lock:
            with self._lock:
                store = self.store
                bhav_dir = self._bhav_dir
                old_sig = store.index.dir_sig if (store and store.index) else ""
            if store is None:
                if not os.path.isdir(bhav_dir):
                    return
                new_store = BhavcopyStore(bhav_dir, cache=self.cache, max_days_in_ram=1)
                with self._lock:
                    self.store = new_store
                    self._bhav_dir = new_store.root_path
                    self._init_error = None
                    self._result_cache.clear()
                return
            if not os.path.isdir(store.root_path):
                return
            idx = store.scan()
            if idx.dir_sig != old_sig:
                with self._lock:
                    self._result_cache.clear()

    def set_path(self, new_path: str) -> Dict[str, Any]:
        resolved = new_path.strip()
        if not os.path.isabs(resolved):
            resolved = os.path.abspath(os.path.join(BASE_DIR, resolved))
        new_store = BhavcopyStore(resolved, cache=self.cache, max_days_in_ram=1)
        with self._lock:
            self.store = new_store
            self._bhav_dir = new_store.root_path
            self._init_error = None
            self._result_cache.clear()
        _trim_heap()
        return self.get_meta()

    def get_meta(self) -> Dict[str, Any]:
        self.refresh_if_needed()
        with self._lock:
            store = self.store
            bhav_dir = self._bhav_dir
            init_error = self._init_error
        idx = store.index if store is not None else None
        if not idx:
            meta: Dict[str, Any] = {
                "bhav_dir": store.root_path if store is not None else bhav_dir,
                "total_files": 0,
                "months": [],
                "symbols": [],
                "dates": [],
                "presets": V3_1_PRESETS,
                "sl_multipliers": V3_1_SL_MULTIPLIERS,
                "show_iv_details": self.show_iv_details,
            }
            if store is None and init_error:
                meta["warning"] = init_error
            return meta
        return {
            "bhav_dir": idx.root_path,
            "total_files": idx.total_files,
            "months": idx.months,
            "symbols": idx.symbols,
            "dates": sorted(idx.files_by_date.keys()),
            "presets": V3_1_PRESETS,
            "sl_multipliers": V3_1_SL_MULTIPLIERS,
            "show_iv_details": self.show_iv_details,
        }

    def _prepare_backtest(self, params: Dict[str, Any]):
        self.refresh_if_needed()
        with self._lock:
            store = self.store
            init_error = self._init_error
        if store is None:
            return None, {"error": init_error or "No Bhavcopy directory configured."}
        idx = store.index
        if not idx or not idx.months:
            return None, {"error": "No Bhavcopy files loaded."}

        scope = str(params.get("scope") or "single")
        symbol = str(params.get("symbol") or "NIFTY").strip().upper()
        from_month = str(params.get("from_month") or idx.months[0]["key"])
        to_month = str(params.get("to_month") or idx.months[-1]["key"])
        base_lots = max(1, int(params.get("lots") or 1))

        raw_legs = params.get("legs")
        if isinstance(raw_legs, list) and len(raw_legs) > 0:
            norm_legs: List[Dict[str, Any]] = [normalize_leg_spec(lg, i) for i, lg in enumerate(raw_legs)]
        else:
            norm_legs = [normalize_leg_spec(params, 0)]

        is_batch = (
            scope in ("nifty50", "all_stocks", "all")
            or symbol in ("ALL NIFTY 50", "ALL F&O STOCKS", "__NIFTY_50__", "__ALL_STOCKS__")
        )
        # If every leg explicitly chose a stock, treat as a cross-stock portfolio rather than batch-looping identical fixed legs
        if norm_legs and all(bool(lg.get("symbol")) for lg in norm_legs):
            is_batch = False
            effective_scope = "single"
            symbol = str(norm_legs[0]["symbol"])
        else:
            effective_scope = (
                scope
                if scope in ("nifty50", "all_stocks", "all")
                else ("nifty50" if ("NIFTY 50" in symbol or "NIFTY_50" in symbol) else ("all_stocks" if is_batch else "single"))
            )

        legs_sig = "|".join(leg_signature(lg) for lg in norm_legs)
        first = norm_legs[0]
        cache_params = {
            "scope": f"v3_1e_{effective_scope}",
            "symbol": f"v3_1e_{effective_scope}" if is_batch else f"v3_1e_{symbol}",
            "from_month": from_month,
            "to_month": to_month,
            "entry_day": first["entry_day"],
            "entry_date": f"n{len(norm_legs)}:{int(self.show_iv_details)}:{legs_sig}",
            "lots": base_lots,
            "sl_mult": first["sl_mult"],
            "sl_mode": first["sl_mode"],
        }
        cache_key = make_backtest_cache_key(idx.root_path, idx.dir_sig, cache_params)

        with self._lock:
            mem_hit = self._result_cache.get(cache_key)
        if mem_hit is not None:
            return None, {**mem_hit, "cached": True}

        disk_hit = self.cache.get_backtest(cache_key, idx.dir_sig)
        if disk_hit is not None:
            with self._lock:
                self._result_cache[cache_key] = disk_hit
            return None, {**disk_hit, "cached": True}

        kw = dict(
            legs=norm_legs,
            base_lots=base_lots,
            include_iv_metrics=self.show_iv_details,
        )
        return (store, idx, is_batch, effective_scope, symbol, from_month, to_month, cache_key, kw), None

    def _execute_prepared(self, spec, progress_callback: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
        store, idx, is_batch, effective_scope, symbol, from_month, to_month, cache_key, kw = spec
        if is_batch:
            result = run_v3_1_batch_backtest(
                store, effective_scope, from_month, to_month,
                progress_callback=progress_callback, **kw,
            )
        else:
            result = run_v3_1_backtest(
                store, symbol, from_month, to_month,
                progress_callback=progress_callback, **kw,
            )

        if "error" not in result:
            with self._lock:
                self._result_cache[cache_key] = result
                self._result_cache.move_to_end(cache_key)
                while len(self._result_cache) > 2:
                    self._result_cache.popitem(last=False)
            self.cache.put_backtest(cache_key, idx.root_path, idx.dir_sig, result)

        _trim_heap()
        return {**result, "cached": False}

    def run_backtest(self, params: Dict[str, Any], progress_callback: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
        spec, quick = self._prepare_backtest(params)
        if quick is not None:
            return quick
        return self._execute_prepared(spec, progress_callback=progress_callback)

    def start_backtest_job(self, params: Dict[str, Any]) -> Dict[str, Any]:
        spec, quick = self._prepare_backtest(params)
        if quick is not None:
            if "error" in quick:
                return {"status": "error", "pct": 100, "error": quick["error"]}
            return {"status": "done", "pct": 100, "done": 1, "total": 1, "message": "Loaded from cache", "result": quick}

        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            # Prune finished jobs aggressively so large result payloads never pile up
            done_keys = [k for k, v in self._jobs.items() if v.get("status") != "running"]
            for k in done_keys[:-2]:
                self._jobs.pop(k, None)
            self._jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "pct": 0,
                "done": 0,
                "total": 1,
                "message": "Starting backtest...",
            }

        def _on_progress(done: int, total: int, msg: str) -> None:
            pct = int(round((done / max(1, total)) * 100))
            pct = max(0, min(99, pct)) if done < total else 100
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["done"] = done
                    job["total"] = total
                    job["pct"] = pct
                    job["message"] = msg

        def _worker() -> None:
            try:
                res = self._execute_prepared(spec, progress_callback=_on_progress)
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        if "error" in res:
                            job["status"] = "error"
                            job["error"] = res["error"]
                        else:
                            job["status"] = "done"
                            job["pct"] = 100
                            job["message"] = "Completed"
                            job["result"] = res
            except Exception as exc:
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job["status"] = "error"
                        job["error"] = str(exc)

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id, "status": "running", "pct": 0, "done": 0, "total": 1, "message": "Starting backtest..."}

    def get_job_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        released = False
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            snap = dict(job)
            if job.get("status") != "running" and "result" in job:
                job.pop("result", None)
                released = True
        if released:
            _trim_heap()
        return snap

    def sync_missing_bhavcopies(
        self,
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

        self.refresh_if_needed()
        with self._lock:
            store = self.store
            bhav_dir = self._bhav_dir
        idx = store.index if store is not None else None
        root_dir = idx.root_path if idx else (store.root_path if store is not None else bhav_dir)
        os.makedirs(root_dir, exist_ok=True)

        target_end = end_date or date.today()
        dates_sorted = sorted(idx.files_by_date.keys()) if (idx and idx.files_by_date) else []
        latest_existing: Optional[date] = None
        if dates_sorted:
            try:
                latest_existing = datetime.strptime(dates_sorted[-1], "%Y-%m-%d").date()
            except ValueError:
                latest_existing = None

        start_d = (latest_existing + timedelta(days=1)) if latest_existing else (target_end - timedelta(days=10))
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
            fetch_fn = _NseArchiveClient().fetch_day_zip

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
                pct = 12 + int(round((i / max(1, n_days)) * 70))
                progress_callback(pct, 100, f"Checking NSE for {d_iso} ({i + 1}/{n_days})...")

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
                    break

        if downloaded:
            if progress_callback:
                progress_callback(88, 100, f"Downloaded {len(downloaded)} new day(s) · Indexing folder & cache...")
            self.refresh_if_needed()
            with self._lock:
                cur_store = self.store
            for d_iso in downloaded:
                try:
                    cur_store.get_day_loaded(d_iso)
                    cur_store._day_cache.clear()
                except Exception:
                    pass
            _trim_heap()
        else:
            self.refresh_if_needed()

        chk_from = weekdays[0].isoformat()
        chk_to = weekdays[-1].isoformat()
        if downloaded and not errors:
            sync_status = "downloaded"
            summary = f"Downloaded {len(downloaded)} new Bhavcopy day(s) ({downloaded[0]} to {downloaded[-1]}) · Ready."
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

    def start_refresh_sync_job(
        self,
        downloader: Optional[Callable[[date], Tuple[str, Optional[bytes], Optional[str]]]] = None,
    ) -> Dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            done_keys = [k for k, v in self._jobs.items() if v.get("status") != "running"]
            for k in done_keys[:-2]:
                self._jobs.pop(k, None)
            self._jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "pct": 0,
                "done": 0,
                "total": 100,
                "message": "Checking folder & NSE archives...",
            }

        def _on_progress(done: int, total: int, msg: str) -> None:
            pct = int(round((done / max(1, total)) * 100))
            pct = max(0, min(99, pct)) if done < total else 100
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["done"] = done
                    job["total"] = total
                    job["pct"] = pct
                    job["message"] = msg

        def _worker() -> None:
            try:
                sync_res = self.sync_missing_bhavcopies(downloader=downloader, progress_callback=_on_progress)
                meta = self.get_meta()
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job["status"] = "done"
                        job["pct"] = 100
                        job["message"] = sync_res.get("summary", "Completed")
                        job["result"] = {"sync": sync_res, "meta": meta}
            except Exception as exc:
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job["status"] = "error"
                        job["error"] = str(exc)

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id, "status": "running", "pct": 0, "done": 0, "total": 100, "message": "Checking folder & NSE archives..."}

    def start_bhavcopy_download(
        self,
        body: Dict[str, Any],
        downloader: Optional[Callable[[date], Tuple[str, Optional[bytes], Optional[str]]]] = None,
        polite_delay: bool = True,
    ) -> Dict[str, Any]:
        target_dir, start_d, end_d = resolve_download_params(body, self._bhav_dir, BASE_DIR)
        return self._dl_jobs.start(
            f"Downloading Bhavcopy ({start_d.isoformat()} to {end_d.isoformat()})...",
            lambda cb: execute_bhavcopy_download(
                target_dir,
                start_d,
                end_d,
                self.set_path,
                downloader=downloader,
                polite_delay=polite_delay,
                progress_callback=cb,
            ),
        )

    def get_download_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self._dl_jobs.get(job_id)


def make_handler(state: AppStateV3_1, base_path: str = ""):
    norm_base = normalize_base_path(base_path)

    class RequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            send_json(self, status, payload)

        def _serve_static(self, rel_path: str) -> None:
            serve_static_file(self, STATIC_DIR, rel_path)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            needs_slash, route_path = strip_base_path(parsed.path, norm_base)
            if needs_slash:
                target = f"{norm_base}/" + (f"?{parsed.query}" if parsed.query else "")
                send_redirect(self, target)
                return
            if route_path in ("/api/health", "/healthz"):
                self._send_json(HTTPStatus.OK, {"status": "ok", "base_path": norm_base})
                return
            if route_path == "/api/meta":
                self._send_json(HTTPStatus.OK, state.get_meta())
                return
            if route_path == "/api/download_bhavcopy_status":
                qs = urllib.parse.parse_qs(parsed.query)
                job_id = (qs.get("job_id") or [""])[0]
                job = state.get_download_status(job_id)
                if job is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                else:
                    self._send_json(HTTPStatus.OK, job)
                return
            if route_path in ("/api/backtest_status", "/api/refresh_sync_status"):
                qs = urllib.parse.parse_qs(parsed.query)
                job_id = (qs.get("job_id") or [""])[0]
                job = state.get_job_status(job_id)
                if job is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                else:
                    self._send_json(HTTPStatus.OK, job)
                return
            if route_path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
                return
            self._serve_static(route_path)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            _, route_path = strip_base_path(parsed.path, norm_base)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return

            if route_path == "/api/path":
                new_path = str(body.get("bhav_dir") or "").strip()
                if not new_path:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Path cannot be empty."})
                    return
                try:
                    self._send_json(HTTPStatus.OK, state.set_path(new_path))
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route_path == "/api/backtest":
                try:
                    self._send_json(HTTPStatus.OK, state.run_backtest(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route_path == "/api/refresh_sync_start":
                try:
                    self._send_json(HTTPStatus.OK, state.start_refresh_sync_job())
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route_path == "/api/download_bhavcopy_start":
                try:
                    self._send_json(HTTPStatus.OK, state.start_bhavcopy_download(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route_path == "/api/backtest_start":
                try:
                    self._send_json(HTTPStatus.OK, state.start_backtest_job(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route_path == "/api/export_excel":
                try:
                    res = body.get("result")
                    if not res or "summary" not in res:
                        res = state.run_backtest(body)
                    if "error" in res:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": res["error"]})
                        return
                    xlsx_bytes = build_v3_1_excel_workbook(res, legs=body.get("legs"))
                    sm = res.get("summary") or {}
                    raw_sym = str(sm.get("symbol") or "backtest").lower()
                    safe_sym = re.sub(r"[^a-z0-9]+", "_", raw_sym).strip("_") or "backtest"
                    fname = f"straddle_v3_1_{safe_sym}_{sm.get('from_month', '')}_{sm.get('to_month', '')}.xlsx"
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(xlsx_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(xlsx_bytes)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})

    return RequestHandler


def resolve_default_bhav_dir(cli_path: str | None) -> str:
    return resolve_bhav_dir(cli_path, DEFAULT_BHAV_REL, BASE_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE Straddle V3.1 Strategy Lab (Multi-Strategy Combiner)")
    parser.add_argument("bhav_path", nargs="?", default=None, help="Path to Bhavcopy folder (default: nse_fo_bhavcopy)")
    parser.add_argument("--bhav-dir", dest="bhav_dir", default=None, help="Path to Bhavcopy folder")
    parser.add_argument("--show-iv", action="store_true", help="Enable IV, IVP, HV20, and Trend columns")
    add_deploy_cli_args(parser, 8769)
    args = parser.parse_args()

    bhav_dir = resolve_default_bhav_dir(args.bhav_dir or args.bhav_path)
    cache_db = resolve_cache_db_path(DEFAULT_CACHE_DB)
    show_iv = SHOW_IV_DETAILS or args.show_iv or env_bool("SHOW_IV", False)
    base_path = normalize_base_path(args.base_path)
    state = AppStateV3_1(bhav_dir, cache_db_path=cache_db, show_iv_details=show_iv)
    meta = state.get_meta()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(state, base_path=base_path))
    url = f"http://{args.host}:{args.port}{base_path}/" if base_path else f"http://{args.host}:{args.port}"
    print(f"Straddle V3.1 Strategy Lab running at {url}")
    print(f"Bhavcopy path: {meta['bhav_dir']} ({meta['total_files']} trading days)")
    if meta.get("warning"):
        print(f"Warning: {meta['warning']}")
    print("Press Ctrl+C to stop.")

    if should_open_browser(args.no_browser):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
