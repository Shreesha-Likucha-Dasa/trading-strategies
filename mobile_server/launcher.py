"""Lightweight Launcher & Authenticated Reverse-Proxy Server for Spare Android Phone.

Serves a minimal front page listing App V3.1 (app_v3_1.py) and App Signal (signal_app.py),
starts/stops them on demand so both do not stay loaded in RAM, enforces password + HMAC
session cookie auth for safe internet exposure, and transparently proxies /v3_1/ and /signal/
without modifying any existing application or frontend files.
"""

from __future__ import annotations

import argparse
from collections import deque
import hashlib
import hmac
import http.client
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from typing import Any, Dict, Optional, Tuple


LAUNCHER_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(LAUNCHER_DIR)
STATIC_DIR = os.path.join(LAUNCHER_DIR, "static")
CONFIG_PATH = os.path.join(LAUNCHER_DIR, ".auth_config.json")
TUNNEL_URL_FILE = os.path.join(LAUNCHER_DIR, "tunnel_url.txt")

SESSION_COOKIE_NAME = "trading_lab_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
MAX_LOGIN_FAILURES = 10
LOGIN_WINDOW_SECONDS = 300
PROXY_TIMEOUT_SECONDS = 300


APPS_SPEC: Dict[str, Dict[str, Any]] = {
    "v3_1": {
        "id": "v3_1",
        "name": "Straddle V3.1 Strategy Lab",
        "subtitle": "Multi-Strategy Combiner, Net P&L Analytics & Excel Export",
        "script": os.path.join(PROJECT_DIR, "app_v3_1.py"),
        "port": 8769,
        "prefix": "/v3_1",
        "health_path": "/",
        "args": ["--no-browser", "--port", "8769"],
    },
    "signal": {
        "id": "signal",
        "name": "Flagship Signal Engine",
        "subtitle": "Live Straddle Conviction Scanner & 2021-2026 Validation",
        "script": os.path.join(PROJECT_DIR, "signal_app.py"),
        "port": 8770,
        "prefix": "/signal",
        "health_path": "/",
        "args": ["--no-browser", "--port", "8770"],
    },
}


def _load_or_create_auth_config(config_path: str = CONFIG_PATH) -> Dict[str, str]:
    """Load persistent password hash & HMAC secret, generating strong defaults on first run."""
    env_pw = os.environ.get("LAUNCHER_PASSWORD", "").strip()
    if os.path.isfile(config_path):
        with open(config_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    else:
        cfg = {}

    changed = False
    if not cfg.get("secret_key"):
        cfg["secret_key"] = secrets.token_hex(32)
        changed = True

    if env_pw:
        salt = secrets.token_hex(16)
        pw_hash = hashlib.pbkdf2_hmac("sha256", env_pw.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        cfg["password_salt"] = salt
        cfg["password_hash"] = pw_hash
        cfg["password_plain_hint"] = "(set via LAUNCHER_PASSWORD)"
        changed = True
    elif not cfg.get("password_hash"):
        generated_pw = secrets.token_urlsafe(12)
        salt = secrets.token_hex(16)
        pw_hash = hashlib.pbkdf2_hmac("sha256", generated_pw.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        cfg["password_salt"] = salt
        cfg["password_hash"] = pw_hash
        cfg["password_plain"] = generated_pw
        changed = True

    if changed:
        os.makedirs(os.path.dirname(config_path), exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
        try:
            os.chmod(config_path, 0o600)
        except OSError:
            pass
    return cfg


def _verify_password(cfg: Dict[str, str], candidate: str) -> bool:
    salt = cfg.get("password_salt", "")
    expected = cfg.get("password_hash", "")
    if not salt or not expected or not candidate:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return hmac.compare_digest(actual, expected)


def _sign_session(secret_key: str, exp: int) -> str:
    payload = f"v1.{exp}"
    sig = hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_session(secret_key: str, token: str) -> bool:
    parts = (token or "").split(".")
    if len(parts) != 3 or parts[0] != "v1":
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = _sign_session(secret_key, exp)
    return hmac.compare_digest(expected, token)


def _read_proc_rss_mb(pid: int) -> Optional[float]:
    """Read resident set size in MB from /proc/<pid>/status (Linux/Android)."""
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 1)
    except Exception:
        return None
    return None


def _read_system_mem_info() -> Dict[str, Any]:
    """Read MemTotal and MemAvailable from /proc/meminfo."""
    info: Dict[str, float] = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(("MemTotal:", "MemAvailable:", "MemFree:")):
                    k, rest = line.split(":", 1)
                    kb = int(rest.strip().split()[0])
                    info[k] = round(kb / 1024.0, 0)
    except Exception:
        pass
    return info


class ManagedApp:
    """Lifecycle controller for one Python backend server."""

    def __init__(self, spec: Dict[str, Any]) -> None:
        self.spec = spec
        self.id: str = spec["id"]
        self.lock = threading.RLock()
        self.proc: Optional[subprocess.Popen[str]] = None
        self.started_at: Optional[float] = None
        self.last_error: Optional[str] = None
        self.log_tail: deque[str] = deque(maxlen=60)
        self._ready: bool = False

    def _probe_http(self, timeout: float = 1.2) -> bool:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.spec["port"], timeout=timeout)
            conn.request("GET", self.spec["health_path"])
            resp = conn.getresponse()
            resp.read()
            conn.close()
            return 200 <= resp.status < 500
        except Exception:
            return False

    def _pump_logs(self, proc: subprocess.Popen[str]) -> None:
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                with self.lock:
                    self.log_tail.append(line.rstrip("\n"))
        except Exception:
            pass

    def _refresh_state_locked(self) -> None:
        if self.proc is not None:
            rc = self.proc.poll()
            if rc is not None:
                self._ready = False
                if rc != 0 and not self.last_error:
                    tail = " | ".join(list(self.log_tail)[-5:])
                    self.last_error = f"Exited with code {rc}" + (f": {tail}" if tail else "")
                self.proc = None
                self.started_at = None

    def status(self, allow_probe: bool = True) -> Dict[str, Any]:
        with self.lock:
            self._refresh_state_locked()
            proc = self.proc
            started_at = self.started_at
            last_error = self.last_error
            tail = list(self.log_tail)[-12:]
            was_ready = self._ready

        if proc is None:
            state = "error" if last_error else "stopped"
            return {
                "id": self.id,
                "name": self.spec["name"],
                "subtitle": self.spec["subtitle"],
                "prefix": self.spec["prefix"],
                "port": self.spec["port"],
                "state": state,
                "pid": None,
                "rss_mb": None,
                "uptime_sec": 0,
                "last_error": last_error,
                "log_tail": tail,
            }

        if was_ready:
            ready = True
        elif allow_probe:
            ready = self._probe_http(timeout=3.0)
            if ready:
                with self.lock:
                    self._ready = True
        else:
            ready = False

        return {
            "id": self.id,
            "name": self.spec["name"],
            "subtitle": self.spec["subtitle"],
            "prefix": self.spec["prefix"],
            "port": self.spec["port"],
            "state": "running" if ready else "starting",
            "pid": proc.pid,
            "rss_mb": _read_proc_rss_mb(proc.pid),
            "uptime_sec": int(time.time() - started_at) if started_at else 0,
            "last_error": last_error,
            "log_tail": tail,
        }

    def start(self, python_bin: str) -> Dict[str, Any]:
        with self.lock:
            self._refresh_state_locked()
            if self.proc is None:
                self.last_error = None
                self.log_tail.clear()
                self._ready = False
                cmd = [python_bin, "-u", self.spec["script"], *self.spec["args"]]
                env = os.environ.copy()
                env["PYTHONUNBUFFERED"] = "1"
                proc = subprocess.Popen(
                    cmd,
                    cwd=PROJECT_DIR,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                    start_new_session=True,
                )
                self.proc = proc
                self.started_at = time.time()
                threading.Thread(target=self._pump_logs, args=(proc,), daemon=True).start()
        return self.status()

    def stop(self) -> Dict[str, Any]:
        with self.lock:
            self._refresh_state_locked()
            proc = self.proc
            if proc is None:
                self.last_error = None
        if proc is None:
            return self.status()
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=6.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                proc.kill()
            proc.wait(timeout=2.0)

        with self.lock:
            self.proc = None
            self.started_at = None
            self._ready = False
            self.last_error = None
        return self.status()


class LauncherState:
    def __init__(self, python_bin: str, auth_cfg: Dict[str, str], disable_auth: bool = False) -> None:
        self.python_bin = python_bin
        self.auth_cfg = auth_cfg
        self.disable_auth = disable_auth
        self.apps: Dict[str, ManagedApp] = {k: ManagedApp(v) for k, v in APPS_SPEC.items()}
        self._login_lock = threading.Lock()
        self._failed_logins: Dict[str, deque[float]] = {}

    def get_tunnel_url(self) -> Optional[str]:
        try:
            if os.path.isfile(TUNNEL_URL_FILE):
                with open(TUNNEL_URL_FILE, "r", encoding="utf-8") as fh:
                    val = fh.read().strip()
                return val or None
        except Exception:
            pass
        return None

    def snapshot(self) -> Dict[str, Any]:
        return {
            "apps": [self.apps[k].status() for k in ("v3_1", "signal")],
            "memory": _read_system_mem_info(),
            "tunnel_url": self.get_tunnel_url(),
            "auth_enabled": not self.disable_auth,
            "server_time": int(time.time()),
        }

    def start_app(self, app_id: str, stop_others: bool = True) -> Dict[str, Any]:
        if app_id not in self.apps:
            raise KeyError(f"Unknown app: {app_id}")
        if stop_others:
            for other_id, app in self.apps.items():
                if other_id != app_id:
                    app.stop()
        return self.apps[app_id].start(self.python_bin)

    def stop_app(self, app_id: str) -> Dict[str, Any]:
        if app_id not in self.apps:
            raise KeyError(f"Unknown app: {app_id}")
        return self.apps[app_id].stop()

    def stop_all(self) -> Dict[str, Any]:
        for app in self.apps.values():
            app.stop()
        return self.snapshot()

    def is_rate_limited(self, client_ip: str) -> bool:
        now = time.time()
        with self._login_lock:
            q = self._failed_logins.setdefault(client_ip, deque())
            while q and now - q[0] > LOGIN_WINDOW_SECONDS:
                q.popleft()
            return len(q) >= MAX_LOGIN_FAILURES

    def record_login_failure(self, client_ip: str) -> None:
        now = time.time()
        with self._login_lock:
            q = self._failed_logins.setdefault(client_ip, deque())
            while q and now - q[0] > LOGIN_WINDOW_SECONDS:
                q.popleft()
            q.append(now)

    def clear_login_failures(self, client_ip: str) -> None:
        with self._login_lock:
            self._failed_logins.pop(client_ip, None)


def _inject_proxy_html(raw_html: bytes, prefix: str, app_title: str) -> bytes:
    """Rewrite root-relative asset URLs and wrap fetch('/api/...') with app prefix in memory."""
    text = raw_html.decode("utf-8", errors="replace")
    text = text.replace('href="/styles.css"', f'href="{prefix}/styles.css"')
    text = text.replace('src="/app.js"', f'src="{prefix}/app.js"')

    shim = (
        f'<script data-launcher-shim="1">'
        f'(function(){{var P={json.dumps(prefix)};var orig=window.fetch;'
        f'window.fetch=function(input,init){{'
        f'if(typeof input==="string"&&input.startsWith("/api/")){{input=P+input;}}'
        f'else if(input instanceof Request){{var u=new URL(input.url,window.location.origin);'
        f'if(u.origin===window.location.origin&&u.pathname.startsWith("/api/")){{'
        f'input=new Request(P+u.pathname+u.search,input);}}}}'
        f'return orig.call(this,input,init);}};}})();</script>'
    )
    if "<head>" in text:
        text = text.replace("<head>", "<head>\n  " + shim, 1)
    else:
        text = shim + text

    mobile_css = '<link rel="stylesheet" href="/launcher/mobile_overrides.css" />'
    if "</head>" in text:
        text = text.replace("</head>", f"  {mobile_css}\n</head>", 1)
    else:
        text = mobile_css + text

    back_pill = (
        '<a href="/" title="Back to App Launcher" '
        'style="position:fixed;right:12px;bottom:12px;z-index:99999;'
        'background:rgba(15,23,42,0.92);color:#e2e8f0;border:1px solid rgba(148,163,184,0.35);'
        'padding:6px 11px;border-radius:999px;font:600 12px/1.2 system-ui,sans-serif;'
        'text-decoration:none;box-shadow:0 4px 16px rgba(0,0,0,0.35);backdrop-filter:blur(6px);">'
        f'&#8592; Apps ({app_title})</a>'
    )
    if "</body>" in text:
        text = text.replace("</body>", back_pill + "\n</body>", 1)
    else:
        text = text + back_pill
    return text.encode("utf-8")


def make_handler(state: LauncherState):
    class LauncherHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _client_ip(self) -> str:
            fwd = self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For")
            if fwd:
                return fwd.split(",")[0].strip()
            return self.client_address[0]

        def _is_https(self) -> bool:
            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            return proto == "https"

        def _is_authenticated(self) -> bool:
            if state.disable_auth:
                return True
            raw_cookie = self.headers.get("Cookie") or ""
            cookie = SimpleCookie()
            try:
                cookie.load(raw_cookie)
            except Exception:
                return False
            morsel = cookie.get(SESSION_COOKIE_NAME)
            if not morsel:
                return False
            return _verify_session(state.auth_cfg["secret_key"], morsel.value)

        def _send_security_headers(self) -> None:
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, filename: str, content_type: str = "text/html; charset=utf-8") -> None:
            full = os.path.abspath(os.path.join(STATIC_DIR, filename))
            if not full.startswith(STATIC_DIR) or not os.path.isfile(full):
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            with open(full, "rb") as fh:
                data = fh.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def _proxy_request(self, app_id: str, sub_path: str, query: str, method: str) -> None:
            app = state.apps[app_id]
            st = app.status()
            if st["state"] == "stopped":
                if method == "GET" and not sub_path.startswith("/api/"):
                    self._redirect(f"/?autostart={app_id}")
                else:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": f"{app.spec['name']} is not running. Start it from / first."})
                return
            if st["state"] == "starting":
                if method == "GET" and not sub_path.startswith("/api/"):
                    self._redirect(f"/?autostart={app_id}")
                else:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": f"{app.spec['name']} is still starting up..."})
                return

            target_path = sub_path if not query else f"{sub_path}?{query}"
            body = self._read_body() if method in ("POST", "PUT", "PATCH") else b""

            fwd_headers: Dict[str, str] = {}
            for h in ("Content-Type", "Accept", "Accept-Encoding"):
                val = self.headers.get(h)
                if val and h.lower() != "accept-encoding":
                    fwd_headers[h] = val
            if body:
                fwd_headers["Content-Length"] = str(len(body))

            conn: Optional[http.client.HTTPConnection] = None
            try:
                conn = http.client.HTTPConnection("127.0.0.1", app.spec["port"], timeout=PROXY_TIMEOUT_SECONDS)
                conn.request(method, target_path, body=body if body else None, headers=fwd_headers)
                resp = conn.getresponse()
                resp_body = resp.read()
                ctype = resp.getheader("Content-Type", "application/octet-stream")
                disp = resp.getheader("Content-Disposition")
                conn.close()
                conn = None

                if ctype.startswith("text/html") and sub_path in ("/", "/index.html"):
                    resp_body = _inject_proxy_html(resp_body, app.spec["prefix"], "V3.1" if app_id == "v3_1" else "Signal")

                self.send_response(resp.status)
                self.send_header("Content-Type", ctype)
                if disp:
                    self.send_header("Content-Disposition", disp)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Cache-Control", "no-store")
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(resp_body)
            except Exception as exc:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": f"Upstream proxy error: {exc}"})

        def _require_auth_or_redirect(self, is_api: bool) -> bool:
            if self._is_authenticated():
                return True
            if is_api:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Authentication required"})
            else:
                self._redirect("/login")
            return False

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/healthz":
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/launcher/mobile_overrides.css":
                self._send_file("mobile_overrides.css", "text/css; charset=utf-8")
                return

            if path == "/login":
                if self._is_authenticated():
                    self._redirect("/")
                    return
                self._send_file("login.html")
                return

            if path == "/logout":
                cookie_parts = [f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"]
                if self._is_https():
                    cookie_parts[0] += "; Secure"
                self._redirect("/login", {"Set-Cookie": cookie_parts[0]})
                return

            if path.startswith("/launcher/api/"):
                if not self._require_auth_or_redirect(is_api=True):
                    return
                if path == "/launcher/api/status":
                    self._send_json(HTTPStatus.OK, state.snapshot())
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown launcher endpoint"})
                return

            if not self._require_auth_or_redirect(is_api=path.startswith("/api/")):
                return

            if path in ("/", "/index.html"):
                self._send_file("index.html")
                return

            for app_id, spec in APPS_SPEC.items():
                prefix = spec["prefix"]
                if path == prefix:
                    self._redirect(prefix + "/")
                    return
                if path.startswith(prefix + "/"):
                    sub = path[len(prefix):] or "/"
                    self._proxy_request(app_id, sub, parsed.query, "GET")
                    return

            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/launcher/api/login":
                ip = self._client_ip()
                if state.is_rate_limited(ip):
                    self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "Too many failed attempts. Try again in 5 minutes."})
                    return
                raw = self._read_body()
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    body = {}
                pw = str(body.get("password") or "")
                if not _verify_password(state.auth_cfg, pw):
                    state.record_login_failure(ip)
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid access password"})
                    return
                state.clear_login_failures(ip)
                exp = int(time.time()) + SESSION_TTL_SECONDS
                token = _sign_session(state.auth_cfg["secret_key"], exp)
                cookie = f"{SESSION_COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_TTL_SECONDS}; HttpOnly; SameSite=Lax"
                if self._is_https():
                    cookie += "; Secure"
                resp_bytes = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Set-Cookie", cookie)
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(resp_bytes)
                return

            if not self._require_auth_or_redirect(is_api=True):
                return

            if path.startswith("/launcher/api/"):
                raw = self._read_body()
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
                    return

                if path == "/launcher/api/start":
                    app_id = str(body.get("app") or "").strip()
                    stop_others = bool(body.get("stop_others", True))
                    try:
                        st = state.start_app(app_id, stop_others=stop_others)
                        self._send_json(HTTPStatus.OK, {"app": st, "snapshot": state.snapshot()})
                    except KeyError as exc:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    except Exception as exc:
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                    return

                if path == "/launcher/api/stop":
                    app_id = str(body.get("app") or "").strip()
                    try:
                        st = state.stop_app(app_id)
                        self._send_json(HTTPStatus.OK, {"app": st, "snapshot": state.snapshot()})
                    except KeyError as exc:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    return

                if path == "/launcher/api/stop_all":
                    self._send_json(HTTPStatus.OK, {"snapshot": state.stop_all()})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown launcher endpoint"})
                return

            for app_id, spec in APPS_SPEC.items():
                prefix = spec["prefix"]
                if path.startswith(prefix + "/"):
                    sub = path[len(prefix):] or "/"
                    self._proxy_request(app_id, sub, parsed.query, "POST")
                    return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})

    return LauncherHandler


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser(description="Lightweight Trading Apps Launcher & Safe Remote Proxy")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8780, help="Launcher port (default: 8780)")
    parser.add_argument("--python-bin", default=sys.executable, help="Python executable for launched apps")
    parser.add_argument("--disable-auth", action="store_true", help="Disable login auth (for local-only testing)")
    args = parser.parse_args()

    auth_cfg = _load_or_create_auth_config()
    state = LauncherState(args.python_bin, auth_cfg, disable_auth=args.disable_auth)
    server = _ReusableThreadingHTTPServer((args.host, args.port), make_handler(state))

    print(f"Trading Apps Launcher listening on http://{args.host}:{args.port}")
    if args.disable_auth:
        print("WARNING: Authentication is disabled (--disable-auth).")
    elif auth_cfg.get("password_plain"):
        print(f"Access password (saved in {CONFIG_PATH}): {auth_cfg['password_plain']}")
    else:
        print(f"Authentication enabled (password hash in {CONFIG_PATH}).")

    def _cleanup(*_a: Any) -> None:
        state.stop_all()
        server.server_close()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down launcher and child apps...")
        state.stop_all()
        server.server_close()


if __name__ == "__main__":
    main()
