"""Cloned V2 Straddle/Strangle/Iron-Fly Backtester Server (leaves original app.py untouched)."""

from __future__ import annotations

import argparse
from collections import OrderedDict
import json
import os
import threading
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional

from backtester_v2 import (
    STRATEGY_PRESETS,
    V2_SL_MULTIPLIERS,
    run_v2_backtest,
    run_v2_batch_backtest,
)
from bhavcopy_loader import BhavcopyStore
from cache_store import DEFAULT_CACHE_DB, PersistentCache, make_backtest_cache_key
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
STATIC_DIR = os.path.join(BASE_DIR, "static_v2")
DEFAULT_BHAV_REL = "nse_fo_bhavcopy"
SHOW_IV_DETAILS = False  # Config flag: set True (or pass --show-iv) to display IV/IVP/HV/Trend columns


class AppStateV2:
    """Thread-safe container for V2 strategy backtester with persistent cache."""

    def __init__(self, initial_path: str, cache_db_path: str = DEFAULT_CACHE_DB, show_iv_details: bool = SHOW_IV_DETAILS):
        self._lock = threading.Lock()
        self.show_iv_details = bool(show_iv_details)
        self.cache = PersistentCache(cache_db_path)
        self._bhav_dir = os.path.abspath(initial_path)
        self._init_error: Optional[str] = None
        if os.path.isdir(self._bhav_dir):
            self.store: Optional[BhavcopyStore] = BhavcopyStore(self._bhav_dir, cache=self.cache)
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

    def set_path(self, new_path: str) -> Dict[str, Any]:
        resolved = new_path.strip()
        if not os.path.isabs(resolved):
            resolved = os.path.abspath(os.path.join(BASE_DIR, resolved))
        new_store = BhavcopyStore(resolved, cache=self.cache)
        with self._lock:
            self.store = new_store
            self._bhav_dir = new_store.root_path
            self._init_error = None
            self._result_cache.clear()
        return self.get_meta()

    def get_meta(self) -> Dict[str, Any]:
        with self._lock:
            store = self.store
            bhav_dir = self._bhav_dir
            init_error = self._init_error
        idx = store.index if store is not None else None
        meta: Dict[str, Any] = {
            "bhav_dir": idx.root_path if idx is not None else bhav_dir,
            "total_files": idx.total_files if idx is not None else 0,
            "date_min": idx.date_min if idx is not None else None,
            "date_max": idx.date_max if idx is not None else None,
            "trading_dates": sorted(idx.files_by_date.keys()) if idx is not None else [],
            "months": idx.months if idx is not None else [],
            "symbols": idx.symbols if idx is not None else [],
            "sl_multipliers": V2_SL_MULTIPLIERS,
            "presets": STRATEGY_PRESETS,
            "show_iv_details": self.show_iv_details,
            "cache_stats": self.cache.stats(),
        }
        if idx is None and init_error:
            meta["warning"] = init_error
        return meta

    def _prepare_backtest(self, params: Dict[str, Any]):
        with self._lock:
            store = self.store
            init_error = self._init_error
        if store is None:
            return None, {"error": init_error or "No Bhavcopy directory configured."}
        idx = store.index
        if not idx or not idx.months:
            return None, {"error": "No Bhavcopy files found in the configured directory."}

        symbol = str(params.get("symbol") or "NIFTY").strip().upper()
        scope = str(params.get("scope") or "single").strip().lower()
        side = "long" if str(params.get("side") or "short").strip().lower() == "long" else "short"
        from_month = str(params.get("from_month") or idx.months[0]["key"])
        to_month = str(params.get("to_month") or idx.months[-1]["key"])
        lots = int(params.get("lots") or 1)
        sl_mult = float(params.get("sl_mult") or 0.75)
        use_sl = bool(params.get("use_sl", True))
        sl_mode = str(params.get("sl_mode") or "per_leg")
        entry_timing = str(params.get("entry_timing") or "dte")
        dte_target = int(params.get("dte_target") or 7)
        entry_day = int(params.get("entry_day") or 1)
        raw_entry_date = params.get("entry_date")
        entry_date = str(raw_entry_date).strip() if raw_entry_date else None
        otm_steps = int(params.get("otm_steps") or 0)
        wing_steps = int(params.get("wing_steps") or 0)
        profit_target_pct = float(params.get("profit_target_pct") if params.get("profit_target_pct") is not None else 40.0)
        move_to_cost = bool(params.get("move_to_cost", False))
        exit_before_dte = int(params.get("exit_before_dte") or 0)

        if sl_mode not in ("per_leg", "combined", "x_leg_only"):
            sl_mode = "per_leg"

        is_batch = (
            scope in ("nifty50", "all_stocks", "all")
            or symbol in ("ALL NIFTY 50", "ALL F&O STOCKS", "__NIFTY_50__", "__ALL_STOCKS__")
        )
        effective_scope = (
            scope
            if scope in ("nifty50", "all_stocks", "all")
            else ("nifty50" if ("NIFTY 50" in symbol or "NIFTY_50" in symbol) else ("all_stocks" if is_batch else "single"))
        )

        # Namespace V2 cache key separately from V1
        cache_params = {
            "scope": f"v2c_{effective_scope}",
            "symbol": f"v2c_{effective_scope}" if is_batch else f"v2c_{symbol}",
            "from_month": from_month,
            "to_month": to_month,
            "entry_day": entry_day,
            "entry_date": f"{side}:{entry_timing}:{dte_target}:{entry_date}:{otm_steps}:{wing_steps}:{profit_target_pct}:{int(use_sl)}:{int(move_to_cost)}:{exit_before_dte}:{int(self.show_iv_details)}",
            "lots": lots,
            "sl_mult": sl_mult,
            "sl_mode": sl_mode,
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
            side=side,
            lots=lots,
            sl_mult=sl_mult,
            use_sl=use_sl,
            sl_mode=sl_mode,
            entry_timing=entry_timing,
            dte_target=dte_target,
            entry_day=entry_day,
            entry_date=entry_date,
            otm_steps=otm_steps,
            wing_steps=wing_steps,
            profit_target_pct=profit_target_pct,
            move_to_cost=move_to_cost,
            exit_before_dte=exit_before_dte,
            include_iv_metrics=self.show_iv_details,
        )
        return (store, idx, is_batch, effective_scope, symbol, from_month, to_month, cache_key, kw), None

    def _execute_prepared(self, spec, progress_callback: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
        store, idx, is_batch, effective_scope, symbol, from_month, to_month, cache_key, kw = spec
        if is_batch:
            result = run_v2_batch_backtest(
                store, effective_scope, from_month, to_month,
                progress_callback=progress_callback, **kw,
            )
        else:
            result = run_v2_backtest(
                store, symbol, from_month, to_month,
                progress_callback=progress_callback, **kw,
            )

        if "error" not in result:
            with self._lock:
                self._result_cache[cache_key] = result
                self._result_cache.move_to_end(cache_key)
                while len(self._result_cache) > 12:
                    self._result_cache.popitem(last=False)
            self.cache.put_backtest(cache_key, idx.root_path, idx.dir_sig, result)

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
            if len(self._jobs) > 20:
                oldest = [k for k, v in self._jobs.items() if v.get("status") != "running"]
                for k in oldest[:10]:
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
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return dict(job)

    def start_bhavcopy_download(
        self,
        body: Dict[str, Any],
        downloader: Optional[Any] = None,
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


def make_handler(state: AppStateV2, base_path: str = ""):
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
            if route_path == "/api/backtest_status":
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

            if route_path == "/api/backtest_start":
                try:
                    self._send_json(HTTPStatus.OK, state.start_backtest_job(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route_path == "/api/download_bhavcopy_start":
                try:
                    self._send_json(HTTPStatus.OK, state.start_bhavcopy_download(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})

    return RequestHandler


def resolve_default_bhav_dir(cli_path: str | None) -> str:
    return resolve_bhav_dir(cli_path, DEFAULT_BHAV_REL, BASE_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE Short Straddle V2 Strategy Lab")
    parser.add_argument("bhav_path", nargs="?", default=None, help="Path to Bhavcopy folder (default: nse_fo_bhavcopy)")
    parser.add_argument("--bhav-dir", dest="bhav_dir", default=None, help="Path to Bhavcopy folder")
    parser.add_argument("--show-iv", action="store_true", help="Enable IV, IVP, HV20, and Trend columns")
    add_deploy_cli_args(parser, 8766)
    args = parser.parse_args()

    bhav_dir = resolve_default_bhav_dir(args.bhav_dir or args.bhav_path)
    cache_db = resolve_cache_db_path(DEFAULT_CACHE_DB)
    show_iv = SHOW_IV_DETAILS or args.show_iv or env_bool("SHOW_IV", False)
    base_path = normalize_base_path(args.base_path)
    state = AppStateV2(bhav_dir, cache_db_path=cache_db, show_iv_details=show_iv)
    meta = state.get_meta()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(state, base_path=base_path))
    url = f"http://{args.host}:{args.port}{base_path}/" if base_path else f"http://{args.host}:{args.port}"
    print(f"Straddle V2 Strategy Lab running at {url}")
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
