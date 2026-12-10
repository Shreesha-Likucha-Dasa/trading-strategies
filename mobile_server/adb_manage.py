"""Laptop helper to manage the Trading Apps Server running on the ADB-connected Android phone."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

_SDK_ADB = os.path.expanduser("~/Android/Sdk/platform-tools/adb")
ADB_BIN = _SDK_ADB if os.path.isfile(_SDK_ADB) else (shutil.which("adb") or "adb")

PHONE_APP_DIR = "/data/local/tmp/trading-strategies"
PHONE_MS_DIR = f"{PHONE_APP_DIR}/mobile_server"


def _adb_shell(cmd: str, serial: str | None = None, timeout: int = 30) -> str:
    base = [ADB_BIN]
    if serial:
        base += ["-s", serial]
    r = subprocess.run(base + ["shell", cmd], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 and r.stderr.strip():
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def cmd_status(serial: str | None) -> None:
    ps = _adb_shell("ps -ef | grep -E 'launcher.py|cloudflared|app_v3_1.py|signal_app.py' | grep -v grep || true", serial)
    url = _adb_shell(f"cat {PHONE_MS_DIR}/tunnel_url.txt 2>/dev/null || true", serial)
    auth = _adb_shell(f"cat {PHONE_MS_DIR}/.auth_config.json 2>/dev/null || true", serial)
    ip = _adb_shell("ip -4 addr show wlan0 2>/dev/null | grep inet || true", serial)
    print("=== Processes ===")
    print(ps or "(none running)")
    print("\n=== Remote Internet URL ===")
    print(url or "(tunnel not ready yet; check cloudflared.log)")
    print("\n=== Phone Wi-Fi IP ===")
    print(ip or "(no IPv4 on wlan0)")
    if auth:
        try:
            cfg = json.loads(auth)
            if cfg.get("password_plain"):
                print("\n=== Access Password ===")
                print(cfg["password_plain"])
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage Trading Apps Server on Android phone via ADB")
    parser.add_argument("action", choices=["status", "start", "stop", "restart", "logs"], help="Management action")
    parser.add_argument("-s", "--serial", default=None, help="ADB device serial")
    args = parser.parse_args()

    if args.action == "start":
        print(_adb_shell(f"sh {PHONE_MS_DIR}/phone_start.sh", args.serial))
    elif args.action == "stop":
        print(_adb_shell(f"sh {PHONE_MS_DIR}/phone_stop.sh", args.serial))
    elif args.action == "restart":
        print(_adb_shell(f"sh {PHONE_MS_DIR}/phone_stop.sh && sh {PHONE_MS_DIR}/phone_start.sh", args.serial))
    elif args.action == "logs":
        print("--- launcher.log ---")
        print(_adb_shell(f"tail -n 30 {PHONE_MS_DIR}/launcher.log 2>/dev/null || true", args.serial))
        print("--- cloudflared.log ---")
        print(_adb_shell(f"tail -n 30 {PHONE_MS_DIR}/cloudflared.log 2>/dev/null || true", args.serial))
    elif args.action == "status":
        cmd_status(args.serial)


if __name__ == "__main__":
    main()
