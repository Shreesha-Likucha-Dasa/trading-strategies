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
from typing import Any, Dict

from backtester_all_weather import (
    V3_PRESETS,
    _num_param,
    get_sparse_months,
    load_v3_slice,
    run_v3_portfolio_backtest,
)
from bhavcopy_loader import BhavcopyStore
from cache_store import DEFAULT_CACHE_DB, PersistentCache, make_backtest_cache_key


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static_all_weather")
DEFAULT_BHAV_REL = "nse_fo_bhavcopy"

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class AppStateV3:
    """Thread-safe container for V3 multi-engine portfolio visualizer."""

    def __init__(self, initial_path: str, cache_db_path: str = DEFAULT_CACHE_DB):
        self._lock = threading.Lock()
        self.cache = PersistentCache(cache_db_path)
        self.store = BhavcopyStore(initial_path, cache=self.cache, max_days_in_ram=8)
        self._result_cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._slice_cache: Dict[str, Any] = {}

    def set_path(self, new_path: str) -> Dict[str, Any]:
        resolved = new_path.strip()
        if not os.path.isabs(resolved):
            resolved = os.path.abspath(os.path.join(BASE_DIR, resolved))
        new_store = BhavcopyStore(resolved, cache=self.cache, max_days_in_ram=8)
        with self._lock:
            self.store = new_store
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
            idx = self.store.index
            sparse = get_sparse_months(self.store)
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


def make_handler(state: AppStateV3):
    class RequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            full = os.path.abspath(os.path.join(STATIC_DIR, clean))
            if not full.startswith(STATIC_DIR) or not os.path.isfile(full):
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            ext = os.path.splitext(full)[1].lower()
            ctype = MIME_TYPES.get(ext, "application/octet-stream")
            with open(full, "rb") as f:
                data = f.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/meta":
                self._send_json(HTTPStatus.OK, state.get_meta())
                return
            if parsed.path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
                return
            self._serve_static(parsed.path)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return

            if parsed.path == "/api/path":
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

            if parsed.path == "/api/backtest":
                try:
                    self._send_json(HTTPStatus.OK, state.run_backtest(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})

    return RequestHandler


def resolve_default_bhav_dir(cli_path: str | None) -> str:
    if cli_path:
        return cli_path if os.path.isabs(cli_path) else os.path.abspath(cli_path)
    candidate = os.path.join(BASE_DIR, DEFAULT_BHAV_REL)
    if os.path.isdir(candidate):
        return candidate
    return os.path.abspath(DEFAULT_BHAV_REL)


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE F&O All-Weather Multi-Engine Strategy Lab")
    parser.add_argument("bhav_path", nargs="?", default=None, help="Path to Bhavcopy folder (default: nse_fo_bhavcopy)")
    parser.add_argument("--bhav-dir", dest="bhav_dir", default=None, help="Path to Bhavcopy folder")
    parser.add_argument("--port", type=int, default=8768, help="Server port (default: 8768)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    bhav_dir = resolve_default_bhav_dir(args.bhav_dir or args.bhav_path)
    state = AppStateV3(bhav_dir)
    meta = state.get_meta()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    url = f"http://127.0.0.1:{args.port}"
    print(f"All-Weather Strategy Lab running at {url}")
    print(f"Bhavcopy path: {meta['bhav_dir']} ({meta['total_files']} trading days)")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
