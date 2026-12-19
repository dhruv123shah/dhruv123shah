"""Open every live app like a visitor would and fail if any of them is broken.

Runs on a schedule from .github/workflows/live-apps-check.yml. Free hosting
puts apps to sleep, so each check wakes the app first and waits for it.
"""

import base64
import re
import sys
import time

import requests
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

SMARTBIZ_SITE = "https://dhruv-smartbiz.vercel.app"
SMARTBIZ_API = "https://smartbiz-api-khnk.onrender.com"

STREAMLIT_APPS = {
    "NeuroScope": ("https://neuroscope-01.streamlit.app/", "NeuroScope"),
    "AI Resume Analyzer": ("https://dhruv-resume-analyzer.streamlit.app/", "ATS Resume Scorer"),
    "StyleForge AI": ("https://dhruv-styleforge-ai.streamlit.app/", "Transfer Style"),
    "AI Gym Coach": ("https://dhruv-ai-gym-coach.streamlit.app/", "Start Session"),
}

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)


def get_with_wake(url: str, timeout_total: int = 180, **kwargs) -> requests.Response:
    """GET a URL, retrying while a sleeping free-plan server starts up."""
    deadline = time.time() + timeout_total
    while True:
        try:
            r = requests.get(url, timeout=60, **kwargs)
            if r.status_code not in (502, 503, 504) or time.time() > deadline:
                return r
        except requests.RequestException:
            if time.time() > deadline:
                raise
        time.sleep(10)


def check_smartbiz() -> None:
    # 1. Website
    try:
        r = requests.get(SMARTBIZ_SITE, timeout=30)
        record("SmartBiz website", r.ok and "SmartBiz" in r.text, f"HTTP {r.status_code}")
    except requests.RequestException as e:
        record("SmartBiz website", False, str(e))
        return

    # 2. Backend (wakes it up if it's asleep)
    try:
        r = get_with_wake(f"{SMARTBIZ_API}/api/health")
        record("SmartBiz AI server", r.ok, f"HTTP {r.status_code}")
    except requests.RequestException as e:
        record("SmartBiz AI server", False, str(e))

    # 3. A real AI request, so a retired AI model or a bad key shows up here
    try:
        r = requests.post(
            f"{SMARTBIZ_API}/api/recommendations",
            json={"userProfile": {"budget": "5000", "city": "Winnipeg", "interest": "food", "experience": "Beginner"}},
            timeout=120,
        )
        ideas = r.json().get("ideas") if r.ok else None
        record("SmartBiz AI answer", bool(ideas), f"HTTP {r.status_code}, {len(ideas or [])} ideas")
    except (requests.RequestException, ValueError) as e:
        record("SmartBiz AI answer", False, str(e))

    # 4. Database. This read also counts as activity, so Supabase doesn't pause it.
    #    The URL and public (anon) key are read from the live site's own JavaScript.
    try:
        html = requests.get(SMARTBIZ_SITE, timeout=30).text
        main_js = re.search(r'/assets/index-[^"]+\.js', html).group(0)
        js = requests.get(SMARTBIZ_SITE + main_js, timeout=30).text
        db_url = re.search(r"https://[a-z0-9]{20}\.supabase\.co", js).group(0)
        anon_key = next(
            k for k in re.findall(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", js)
            if '"anon"' in base64.urlsafe_b64decode(k.split(".")[1] + "==").decode(errors="ignore")
        )
        r = requests.get(
            f"{db_url}/rest/v1/marketplace_listings?select=id&limit=1",
            headers={"apikey": anon_key, "Authorization": f"Bearer {anon_key}"},
            timeout=60,
        )
        record("SmartBiz database", r.ok, f"HTTP {r.status_code} (a paused project returns an error here)")
    except (requests.RequestException, AttributeError, StopIteration) as e:
        record("SmartBiz database", False, f"could not reach it: {e!r}")


def check_streamlit_apps() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, (url, expected) in STREAMLIT_APPS.items():
            page = browser.new_page()
            try:
                page.goto(url, timeout=90_000)
                # A sleeping app shows a "get this app back up" button first.
                wake = page.get_by_role("button", name=re.compile("get this app back up", re.I))
                try:
                    wake.click(timeout=8_000)
                    print(f"      {name} was asleep, waking it up...", flush=True)
                except PlaywrightTimeout:
                    pass
                app = page.frame_locator("iframe").first
                app.get_by_text(re.compile(expected, re.I)).first.wait_for(timeout=240_000)
                page.wait_for_timeout(5_000)
                errors = app.locator('[data-testid="stException"]')
                if errors.count():
                    record(name, False, "error on page: " + errors.first.inner_text()[:200])
                else:
                    record(name, True, "loaded, no errors")
            except PlaywrightTimeout:
                record(name, False, f'did not finish loading (never showed "{expected}")')
            except Exception as e:  # noqa: BLE001 - report anything else as a failure
                record(name, False, repr(e)[:200])
            finally:
                page.close()
        browser.close()


if __name__ == "__main__":
    check_smartbiz()
    check_streamlit_apps()
    failed = [n for n, ok, _ in results if not ok]
    print()
    print(f"{len(results) - len(failed)}/{len(results)} checks passed.")
    if failed:
        print("Broken: " + ", ".join(failed))
        sys.exit(1)
