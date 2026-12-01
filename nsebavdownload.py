import os
import time
import random
import zipfile
import io
from datetime import date, timedelta
import requests

from bhavcopy_loader import cache_bhavcopy_file

# ================= CONFIGURATION =================
START_DATE = date(2026, 1, 1)
END_DATE = date(2026, 11, 28)
UDIFF_SWITCH_DATE = date(2024, 7, 8)  # NSE switched from Legacy to UDiFF on Jul 8, 2024

OUTPUT_DIR = "nse_fo_bhavcopy"
UNZIP_FILES = False  # False = ~3 GB total (recommended). True = ~25 GB total.
MIN_DELAY = 1.2      # Seconds between requests (prevents NSE IP rate-limiting)
MAX_DELAY = 2.5
# =================================================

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


def get_urls(d: date) -> list[tuple[str, str]]:
    """Return primary and fallback (format_name, url) for a given date."""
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


def create_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        # Prime cookies from NSE homepage
        session.get("https://www.nseindia.com", timeout=10)
    except requests.RequestException:
        pass
    return session


def download_day(session: requests.Session, d: date) -> str:
    month_dir = os.path.join(OUTPUT_DIR, d.strftime("%Y"), d.strftime("%m"))
    os.makedirs(month_dir, exist_ok=True)

    zip_path = os.path.join(month_dir, f"{d.strftime('%Y-%m-%d')}_fo_bhavcopy.zip")
    csv_path = os.path.join(month_dir, f"{d.strftime('%Y-%m-%d')}_fo_bhavcopy.csv")

    # Skip if already downloaded (resume support), ensuring it is cached
    if UNZIP_FILES and os.path.exists(csv_path):
        cached = cache_bhavcopy_file(csv_path)
        return "SKIPPED (exists, cached)" if cached else "SKIPPED (exists)"
    if not UNZIP_FILES and os.path.exists(zip_path):
        cached = cache_bhavcopy_file(zip_path)
        return "SKIPPED (exists, cached)" if cached else "SKIPPED (exists)"

    for fmt, url in get_urls(d):
        for attempt in range(1, 4):
            try:
                resp = session.get(url, timeout=20)

                if resp.status_code == 200 and resp.content[:2] == b"PK":
                    saved_path = None
                    if UNZIP_FILES:
                        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
                            if csv_names:
                                with open(csv_path, "wb") as f:
                                    f.write(zf.read(csv_names[0]))
                                saved_path = csv_path
                    else:
                        with open(zip_path, "wb") as f:
                            f.write(resp.content)
                        saved_path = zip_path
                    if saved_path:
                        cache_bhavcopy_file(saved_path)
                    return f"OK ({fmt}, cached)"

                elif resp.status_code == 404:
                    break  # Try fallback format, or treat as holiday

                elif resp.status_code in (403, 429):
                    wait = 10 * attempt
                    print(f"  [Rate-limited {resp.status_code}] Cooling down {wait}s...")
                    time.sleep(wait)
                    session = create_session()

            except requests.RequestException as e:
                if attempt == 3:
                    return f"ERROR ({e})"
                time.sleep(3 * attempt)

    return "HOLIDAY / 404"


def main():
    session = create_session()
    current = START_DATE
    downloaded = 0
    holidays = 0

    print(f"Downloading NSE F&O Bhavcopy: {START_DATE} -> {END_DATE}")
    print(f"Saving to: ./{OUTPUT_DIR}/  |  Unzip: {UNZIP_FILES}\n")

    while current <= END_DATE:
        # Skip Saturday (5) and Sunday (6)
        if current.weekday() < 5:
            status = download_day(session, current)
            print(f"{current.strftime('%Y-%m-%d')} ({current.strftime('%a')}): {status}")

            if status.startswith("OK"):
                downloaded += 1
                time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))
            elif status.startswith("HOLIDAY"):
                holidays += 1
                time.sleep(0.5)

        current += timedelta(days=1)

    print(f"\nDone! Downloaded: {downloaded} trading days | Holidays/Missing: {holidays}")


if __name__ == "__main__":
    main()