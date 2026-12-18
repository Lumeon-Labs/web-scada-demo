"""Capture README screenshots with Playwright (Microsoft Edge) from a running demo.

    python run.py --port 8000          # in one terminal
    python scripts/capture_screenshots.py http://127.0.0.1:8000

Needs:  python -m pip install playwright   (uses the Edge already installed on Windows)
"""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
OUT = Path(__file__).resolve().parent.parent / "docs"
OUT.mkdir(exist_ok=True)


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1366, "height": 768})
        page = ctx.new_page()
        ctx.request.post(f"{BASE}/api/login", data={"username": "admin", "password": "admin-demo"})

        def inject(device: str, fault: str, seconds: float) -> None:
            ctx.request.post(f"{BASE}/api/sim/inject",
                             data={"device": device, "fault": fault, "duration_s": seconds})

        page.goto(f"{BASE}/#/overview")
        page.wait_for_selector("#card-press1 .vals")
        inject("oven1", "overtemp", 70)
        inject("press1", "pressure_loss", 70)
        inject("chiller2", "comm_drop", 75)
        page.wait_for_function(
            "document.querySelector('#card-chiller2.comm_lost') && document.querySelector('#card-oven1.alarm')"
            " && document.querySelector('#card-press1.alarm')", timeout=60000)
        time.sleep(1.5)
        hide_toasts = "document.getElementById('toasts').innerHTML = ''"
        page.evaluate(hide_toasts)
        page.screenshot(path=OUT / "overview.png")

        page.goto(f"{BASE}/#/machine/chiller2")
        page.wait_for_selector("#h-stats b")
        time.sleep(25)  # let the grey "comm lost" band grow on the live chart
        page.evaluate(hide_toasts)
        page.screenshot(path=OUT / "comm-lost.png")

        page.goto(f"{BASE}/#/machine/oven1")
        page.wait_for_selector("#h-stats b")
        time.sleep(2)
        page.screenshot(path=OUT / "machine-detail.png", full_page=True)

        page.goto(f"{BASE}/#/alarms")
        page.wait_for_selector("#al-body tr")
        page.evaluate(hide_toasts)
        page.screenshot(path=OUT / "alarms-active.png")
        page.click("[data-tab=history]")
        time.sleep(1)
        page.screenshot(path=OUT / "alarms-history.png")

        page.goto(f"{BASE}/#/settings")
        page.wait_for_selector("[data-save]")
        page.screenshot(path=OUT / "settings.png", full_page=True)
        browser.close()
    print("saved to", OUT)


if __name__ == "__main__":
    main()
