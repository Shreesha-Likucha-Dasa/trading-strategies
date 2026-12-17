"""V3 All-Weather Multi-Engine Strategy Visualizer Server (leaves app.py & app_v2.py untouched)."""

from __future__ import annotations

import argparse
from collections import OrderedDict
import json
import os
import threading
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from backtester_all_weather import (
    V3_PRESETS,
    _num_param,
    get_sparse_months,
    load_v3_slice,
    run_v3_portfolio_backtest,
)
from bhavcopy_loader import BhavcopyStore
from cache_store import DEFAULT_CACHE_DB, PersistentCache, make_backtest_cache_key
from server_utils import (
    AsyncJobTracker,
    add_deploy_cli_args,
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
STATIC_DIR = os.path.join(BASE_DIR, "static_all_weather")
DEFAULT_BHAV_REL = "nse_fo_bhavcopy"


class AppStateV3:
    """Thread-safe container for V3 multi-engine portfolio visualizer."""

    def __init__(self, initial_path: str, cache_db_path: str = DEFAULT_CACHE_DB):
        self._lock = threading.Lock()
        self.cache = PersistentCache(cache_db_path)
        self._bhav_dir = os.path.abspath(initial_path)
        self._init_error: Optional[str] = None
        if os.path.isdir(self._bhav_dir):
            self.store: Optional[BhavcopyStore] = BhavcopyStore(self._bhav_dir, cache=self.cache, max_days_in_ram=8)
            self._bhav_dir = self.store.root_path
        else:
            self.store = None
            self._init_error = (
                f"Bhavcopy directory not found: {self._bhav_dir}. "
                "Use 'Change Folder' or set BHAV_DIR."
            )
        self._result_cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._slice_cache: Dict[str, Any] = {}
        self._dl_jobs = AsyncJobTracker()

    def set_path(self, new_path: str) -> Dict[str, Any]:
        resolved = new_path.strip()
        if not os.path.isabs(resolved):
            resolved = os.path.abspath(os.path.join(BASE_DIR, resolved))
        new_store = BhavcopyStore(resolved, cache=self.cache, max_days_in_ram=8)
        with self._lock:
            self.store = new_store
            self._bhav_dir = new_store.root_path
            self._init_error = None
            self._result_cache.clear()
            self._slice_cache.clear()
        return self.get_meta()

    def _get_preloaded_slice(self, store: BhavcopyStore, root_path: str, dir_sig: str):
        key = f"{root_path}|{dir_sig}"
        with self._lock:
            cached = self._slice_cache.get(key)
        if cached is not None:
            return cached
        loaded = load_v3_slice(store)
        with self._lock:
            self._slice_cache = {key: loaded}
        return loaded

    def get_meta(self) -> Dict[str, Any]:
        with self._lock:
            store = self.store
            bhav_dir = self._bhav_dir
            init_error = self._init_error
            if store is None or store.index is None:
                meta: Dict[str, Any] = {
                    "bhav_dir": bhav_dir,
                    "total_files": 0,
                    "date_min": None,
                    "date_max": None,
                    "months": [],
                    "presets": V3_PRESETS,
                    "sparse_months": [],
                    "cache_stats": self.cache.stats(),
                }
                if init_error:
                    meta["warning"] = init_error
                return meta
            idx = store.index
            sparse = get_sparse_months(store)
            months = [
                {**m, "is_sparse": m["key"] in sparse}
                for m in (idx.months if idx else [])
            ]
            return {
                "bhav_dir": idx.root_path,
                "total_files": idx.total_files,
                "date_min": idx.date_min,
                "date_max": idx.date_max,
                "months": months,
                "presets": V3_PRESETS,
                "sparse_months": sorted(sparse),
                "cache_stats": self.cache.stats(),
            }

    def run_backtest(self, params: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            store = self.store
            init_error = self._init_error
        if store is None:
            return {"error": init_error or "No Bhavcopy directory configured."}
        idx = store.index
        if not idx or not idx.months:
            return {"error": "No Bhavcopy files found in the configured directory."}

        normalized = {
            "from_month": str(params.get("from_month") or idx.months[0]["key"]),
            "to_month": str(params.get("to_month") or idx.months[-1]["key"]),
            "complete_only": bool(params.get("complete_only", True)),
            "stress_mode": str(params.get("stress_mode") or "base"),
            "sl_slip_pct": params.get("sl_slip_pct"),
            "leg_slip_pct": params.get("leg_slip_pct"),
            "e1_on": bool(params.get("e1_on", True)),
            "e2_on": bool(params.get("e2_on", True)),
            "e3_on": bool(params.get("e3_on", True)),
            "e4_on": bool(params.get("e4_on", True)),
            "e1_lots": _num_param(params, "e1_lots", 1, int),
            "e2_lots": _num_param(params, "e2_lots", 1, int),
            "e3_lots": _num_param(params, "e3_lots", 1, int),
            "e4_lots": _num_param(params, "e4_lots", 1, int),
            "e1_dte": _num_param(params, "e1_dte", 14, int),
            "e1_sl": _num_param(params, "e1_sl", 0.75, float),
            "e1_pt": _num_param(params, "e1_pt", 40.0, float),
            "e2_dte": _num_param(params, "e2_dte", 14, int),
            "e2_otm": _num_param(params, "e2_otm", 2, int),
            "e2_sl": _num_param(params, "e2_sl", 0.75, float),
            "e2_pt": _num_param(params, "e2_pt", 0.0, float),
            "e3_dte": _num_param(params, "e3_dte", 3, int),
            "e3_otm": _num_param(params, "e3_otm", 2, int),
            "e3_wing": _num_param(params, "e3_wing", 8, int),
            "e3_mtm_sl": _num_param(params, "e3_mtm_sl", 125.0, float),
            "e4_dte": _num_param(params, "e4_dte", 7, int),
            "e4_otm": _num_param(params, "e4_otm", 1, int),
            "e4_top_k": _num_param(params, "e4_top_k", 10, int),
            "e4_min_vol": _num_param(params, "e4_min_vol", 200, int),
            "e4_sl": _num_param(params, "e4_sl", 0.75, float),
            "e4_pt": _num_param(params, "e4_pt", 45.0, float),
            "e4_max_trend": _num_param(params, "e4_max_trend", 5.0, float),
            "e4_min_ivhv": _num_param(params, "e4_min_ivhv", 0.95, float),
        }

        cache_params = {
            "scope": "v3_all_weather",
            "symbol": "v3_portfolio",
            "from_month": normalized["from_month"],
            "to_month": normalized["to_month"],
            "entry_day": int(normalized["complete_only"]),
            "entry_date": json.dumps(normalized, sort_keys=True),
            "lots": 1,
            "sl_mult": 0.75,
            "sl_mode": normalized["stress_mode"],
        }
        cache_key = make_backtest_cache_key(idx.root_path, idx.dir_sig, cache_params)

        with self._lock:
            mem_hit = self._result_cache.get(cache_key)
        if mem_hit is not None:
            return {**mem_hit, "cached": True}

        disk_hit = self.cache.get_backtest(cache_key, idx.dir_sig)
        if disk_hit is not None:
            with self._lock:
                self._result_cache[cache_key] = disk_hit
            return {**disk_hit, "cached": True}

        preloaded = self._get_preloaded_slice(store, idx.root_path, idx.dir_sig)
        result = run_v3_portfolio_backtest(store, normalized, preloaded_slice=preloaded)
        if "error" not in result:
            with self._lock:
                self._result_cache[cache_key] = result
                self._result_cache.move_to_end(cache_key)
                while len(self._result_cache) > 16:
                    self._result_cache.popitem(last=False)
            self.cache.put_backtest(cache_key, idx.root_path, idx.dir_sig, result)

        return {**result, "cached": False}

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


def make_handler(state: AppStateV3, base_path: str = ""):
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
    parser = argparse.ArgumentParser(description="NSE F&O All-Weather Multi-Engine Strategy Lab")
    parser.add_argument("bhav_path", nargs="?", default=None, help="Path to Bhavcopy folder (default: nse_fo_bhavcopy)")
    parser.add_argument("--bhav-dir", dest="bhav_dir", default=None, help="Path to Bhavcopy folder")
    add_deploy_cli_args(parser, 8768)
    args = parser.parse_args()

    bhav_dir = resolve_default_bhav_dir(args.bhav_dir or args.bhav_path)
    cache_db = resolve_cache_db_path(DEFAULT_CACHE_DB)
    base_path = normalize_base_path(args.base_path)
    state = AppStateV3(bhav_dir, cache_db_path=cache_db)
    meta = state.get_meta()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(state, base_path=base_path))
    url = f"http://{args.host}:{args.port}{base_path}/" if base_path else f"http://{args.host}:{args.port}"
    print(f"All-Weather Strategy Lab running at {url}")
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
