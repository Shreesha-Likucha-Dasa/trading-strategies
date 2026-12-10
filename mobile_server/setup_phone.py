"""One-command setup & deploy script for running Trading Apps Server on an ADB-connected ARM64 Android phone.

Provisions native ARM64 Python 3.14 + NumPy + Pandas + requests + cloudflared into
/data/local/tmp/runtime, deploys project code, Bhavcopy archives, and SQLite cache into
/data/local/tmp/trading-strategies, disables Android Doze idle, and starts the server.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import urllib.request
import zipfile

TERMUX_APT_BASE = "https://packages.termux.dev/apt/termux-main/"
TERMUX_PACKAGES = ["python", "python-pip", "python-numpy", "python-pandas", "cloudflared", "ca-certificates"]
PYPI_PURE_WHEELS = ["requests", "python-dateutil", "pytz", "tzdata", "six", "certifi", "charset-normalizer", "idna", "urllib3"]

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHONE_RUNTIME_DIR = "/data/local/tmp/runtime"
PHONE_APP_DIR = "/data/local/tmp/trading-strategies"


def _find_adb() -> str:
    sdk_adb = os.path.expanduser("~/Android/Sdk/platform-tools/adb")
    if os.path.isfile(sdk_adb):
        return sdk_adb
    return shutil.which("adb") or "adb"


def _adb(adb_bin: str, serial: str | None, args: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    cmd = [adb_bin] + (["-s", serial] if serial else []) + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True)


def provision_runtime(adb_bin: str, serial: str | None) -> None:
    """Download Termux ARM64 packages + pure-Python wheels and extract into /data/local/tmp/runtime."""
    with tempfile.TemporaryDirectory(prefix="phone_rt_") as tmp:
        idx_url = TERMUX_APT_BASE + "dists/stable/main/binary-aarch64/Packages.gz"
        print("Fetching Termux ARM64 package index...")
        raw = gzip.decompress(urllib.request.urlopen(idx_url, timeout=30).read()).decode("utf-8", errors="replace")

        pkgs: dict[str, dict[str, str]] = {}
        for block in raw.strip().split("\n\n"):
            info: dict[str, str] = {}
            for line in block.splitlines():
                if ": " in line and not line.startswith(" "):
                    k, v = line.split(": ", 1)
                    info[k] = v
            if "Package" in info:
                pkgs[info["Package"]] = info

        seen: set[str] = set()
        queue = list(TERMUX_PACKAGES)
        while queue:
            name = queue.pop(0)
            if name in seen or name not in pkgs:
                continue
            seen.add(name)
            for part in pkgs[name].get("Depends", "").split(","):
                part = part.strip()
                if not part:
                    continue
                dep = re.split(r"[\s(]", part.split("|")[0].strip())[0].strip()
                if dep and dep not in seen:
                    queue.append(dep)

        deb_dir = os.path.join(tmp, "debs")
        stage_dir = os.path.join(tmp, "stage")
        os.makedirs(deb_dir, exist_ok=True)
        os.makedirs(stage_dir, exist_ok=True)

        for n in sorted(seen):
            fn = pkgs[n]["Filename"]
            local_deb = os.path.join(deb_dir, os.path.basename(fn))
            print(f"Downloading {n}...")
            urllib.request.urlretrieve(TERMUX_APT_BASE + fn, local_deb)
            subprocess.run(["dpkg-deb", "-x", local_deb, stage_dir], check=True)

        sp_dir = os.path.join(stage_dir, "data", "data", "com.termux", "files", "usr", "lib", "python3.14", "site-packages")
        os.makedirs(sp_dir, exist_ok=True)
        whl_dir = os.path.join(tmp, "wheels")
        os.makedirs(whl_dir, exist_ok=True)
        for p in PYPI_PURE_WHEELS:
            with urllib.request.urlopen(f"https://pypi.org/pypi/{p}/json", timeout=20) as r:
                meta = json.loads(r.read().decode())
            wheels = [u for u in meta["urls"] if u["packagetype"] == "bdist_wheel" and "none-any.whl" in u["filename"]]
            if not wheels:
                wheels = [u for u in meta["urls"] if u["packagetype"] == "bdist_wheel" and u["filename"].endswith(".whl")]
            u = wheels[0]
            out_whl = os.path.join(whl_dir, u["filename"])
            print(f"Downloading wheel {u['filename']}...")
            urllib.request.urlretrieve(u["url"], out_whl)
            with zipfile.ZipFile(out_whl, "r") as zf:
                zf.extractall(sp_dir)

        usr_tar = os.path.join(tmp, "usr.tar.gz")
        subprocess.run(["tar", "-czf", usr_tar, "-C", os.path.join(stage_dir, "data", "data", "com.termux", "files"), "usr"], check=True)
        print("Pushing runtime to phone...")
        _adb(adb_bin, serial, ["push", usr_tar, "/data/local/tmp/usr.tar.gz"], timeout=180)
        _adb(adb_bin, serial, ["shell", f"rm -rf {PHONE_RUNTIME_DIR} && mkdir -p {PHONE_RUNTIME_DIR} && tar -xzf /data/local/tmp/usr.tar.gz -C {PHONE_RUNTIME_DIR} && rm -f /data/local/tmp/usr.tar.gz"], timeout=180)


def deploy_code(adb_bin: str, serial: str | None) -> None:
    """Push Python code, static UIs, and mobile_server scripts to the phone."""
    with tempfile.TemporaryDirectory(prefix="phone_code_") as tmp:
        py_files = sorted(glob.glob(os.path.join(PROJECT_DIR, "*.py")))
        rel_items = [os.path.basename(p) for p in py_files] + ["static_v3_1", "static_signal", "signal_engine", "mobile_server"]
        tar_path = os.path.join(tmp, "proj_code.tar.gz")
        subprocess.run([
            "tar", "-czf", tar_path, "-C", PROJECT_DIR,
            "--exclude=__pycache__", "--exclude=*.pyc",
            "--exclude=mobile_server/.auth_config.json",
            "--exclude=mobile_server/*.log",
            "--exclude=mobile_server/*.pid",
            "--exclude=mobile_server/tunnel_url.txt",
            *rel_items,
        ], check=True)
        _adb(adb_bin, serial, ["shell", f"mkdir -p {PHONE_APP_DIR}/.cache"])
        _adb(adb_bin, serial, ["push", tar_path, "/data/local/tmp/proj_code.tar.gz"], timeout=120)
        _adb(adb_bin, serial, ["shell", f"tar -xzf /data/local/tmp/proj_code.tar.gz -C {PHONE_APP_DIR} && rm -f /data/local/tmp/proj_code.tar.gz && chmod +x {PHONE_APP_DIR}/mobile_server/*.sh"], timeout=120)


def deploy_data_and_cache(adb_bin: str, serial: str | None) -> None:
    """Push nse_fo_bhavcopy/ and a consistent snapshot of .cache/straddle_cache.sqlite, then remap paths."""
    with tempfile.TemporaryDirectory(prefix="phone_data_") as tmp:
        bhav_src = os.path.join(PROJECT_DIR, "nse_fo_bhavcopy")
        if os.path.isdir(bhav_src):
            bhav_tar = os.path.join(tmp, "bhavcopy.tar")
            print("Packing nse_fo_bhavcopy/...")
            subprocess.run(["tar", "-cf", bhav_tar, "-C", PROJECT_DIR, "nse_fo_bhavcopy"], check=True)
            print("Pushing nse_fo_bhavcopy/...")
            _adb(adb_bin, serial, ["push", bhav_tar, "/data/local/tmp/bhavcopy.tar"], timeout=600)
            _adb(adb_bin, serial, ["shell", f"tar -xf /data/local/tmp/bhavcopy.tar -C {PHONE_APP_DIR} && rm -f /data/local/tmp/bhavcopy.tar"], timeout=600)

        cache_src = os.path.join(PROJECT_DIR, ".cache", "straddle_cache.sqlite")
        if os.path.isfile(cache_src):
            tmp_db = os.path.join(tmp, "phone_straddle_cache.sqlite")
            print("Creating consistent SQLite backup of straddle_cache.sqlite...")
            src = sqlite3.connect(f"file:{cache_src}?mode=ro", uri=True)
            dst = sqlite3.connect(tmp_db)
            src.backup(dst)
            dst.close()
            src.close()
            print("Pushing straddle_cache.sqlite...")
            _adb(adb_bin, serial, ["push", tmp_db, f"{PHONE_APP_DIR}/.cache/straddle_cache.sqlite"], timeout=900)

            print("Remapping SQLite cache paths on phone...")
            env_cmd = (
                f"export LD_LIBRARY_PATH={PHONE_RUNTIME_DIR}/usr/lib; "
                f"export PYTHONHOME={PHONE_RUNTIME_DIR}/usr; "
                f"export PATH={PHONE_RUNTIME_DIR}/usr/bin:$PATH; "
                f"python3 {PHONE_APP_DIR}/mobile_server/remap_phone_cache.py"
            )
            r = _adb(adb_bin, serial, ["shell", env_cmd], timeout=300)
            print(r.stdout.strip())


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy Trading Apps Server to an ADB-connected ARM64 Android phone")
    parser.add_argument("-s", "--serial", default=None, help="ADB device serial")
    parser.add_argument("--code-only", action="store_true", help="Only push updated code and restart server")
    parser.add_argument("--skip-runtime", action="store_true", help="Skip downloading/pushing ARM64 Python runtime")
    parser.add_argument("--skip-data", action="store_true", help="Skip pushing nse_fo_bhavcopy and SQLite cache")
    args = parser.parse_args()

    adb_bin = _find_adb()
    if not args.code_only and not args.skip_runtime:
        provision_runtime(adb_bin, args.serial)
    deploy_code(adb_bin, args.serial)
    if not args.code_only and not args.skip_data:
        deploy_data_and_cache(adb_bin, args.serial)

    _adb(adb_bin, args.serial, ["shell", "svc power stayon usb; dumpsys deviceidle disable || true"], timeout=30)
    r = _adb(adb_bin, serial=args.serial, args=["shell", f"sh {PHONE_APP_DIR}/mobile_server/phone_start.sh"], timeout=30)
    print(r.stdout.strip())
    print("Run `python3 mobile_server/adb_manage.py status` in ~15-30s to see the live HTTPS URL and password.")


if __name__ == "__main__":
    main()
