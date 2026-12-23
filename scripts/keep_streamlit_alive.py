import asyncio
import datetime as dt
import json
import os
import time
from pathlib import Path
from typing import Literal

import requests


DEFAULT_APP_URL = "https://gitpulse-varun.streamlit.app/"
LOG_FILE = Path(os.getenv("WAKE_LOG_FILE", "wakeup_log.txt"))
STATE_FILE = Path(os.getenv("WAKE_STATE_FILE", ".wake/wakeup_state.json"))
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "20"))
WAKE_INTERVAL_HOURS = float(os.getenv("WAKE_INTERVAL_HOURS", "6"))
WAKE_CONFIRM_TIMEOUT_SECONDS = float(os.getenv("WAKE_CONFIRM_TIMEOUT_SECONDS", "180"))
ENFORCE_WAKE_INTERVAL = os.getenv("ENFORCE_WAKE_INTERVAL", "0").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

CheckState = Literal["awake", "asleep", "woken", "inconclusive", "errors"]

SLEEP_MARKERS = (
    "yes, get this app back up!",
    "this app has gone to sleep due to inactivity",
    "zzzz",
)
WAKING_MARKERS = (
    "this app is waking up",
    "your app is waking up",
    "please wait",
    "this may take a few moments",
)
MISSING_APP_MARKERS = (
    "you do not have access to this app or it does not exist",
)
# Streamlit Community Cloud renders the app in an iframe. Shell elements
# alone do not prove the Python app has finished loading.
APP_SELECTORS = (
    "[data-testid='stMain']",
    "[data-testid='stAppViewContainer']",
    "section.main",
)
READY_MARKERS = ("gitpulse · ai repository telemetry", "tracked repositories")
ERROR_MARKERS = ("error loading data:", "no leaderboard data found.", "oh no. error running your app")


def app_urls() -> list[str]:
    raw_urls = os.getenv("STREAMLIT_APP_URLS") or os.getenv("STREAMLIT_APP_URL") or DEFAULT_APP_URL
    urls = [url.strip() for url in raw_urls.replace("\n", ",").split(",") if url.strip()]
    return list(dict.fromkeys(urls))


def log(message: str) -> None:
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as log_file:
        log_file.write(f"{line}\n")


def should_skip_for_interval() -> bool:
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return False
    if not ENFORCE_WAKE_INTERVAL or WAKE_INTERVAL_HOURS <= 0:
        return False
    if not STATE_FILE.exists():
        return False

    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        last_run = dt.datetime.fromisoformat(state["last_run_utc"])
    except (KeyError, ValueError, json.JSONDecodeError, OSError):
        return False

    if last_run.tzinfo is None:
        last_run = last_run.replace(tzinfo=dt.timezone.utc)

    elapsed = dt.datetime.now(dt.timezone.utc) - last_run
    if elapsed.total_seconds() < WAKE_INTERVAL_HOURS * 3600:
        log(f"Skipping run; last check was {elapsed} ago.")
        return True

    return False


def write_state() -> None:
    state = {"last_run_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def http_precheck(url: str) -> tuple[CheckState, str]:
    try:
        response = requests.get(
            url,
            headers={"User-Agent": "GitPulse Streamlit wake check"},
            timeout=HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        return "inconclusive", f"HTTP precheck failed: {exc}"

    body = response.text.lower()
    if any(marker in body for marker in SLEEP_MARKERS):
        return "asleep", f"sleep marker found in HTTP response ({response.status_code})"
    if response.status_code == 404 or any(marker in body for marker in MISSING_APP_MARKERS):
        return "errors", "app not found (404): it was deleted, renamed or made private"
    if response.ok:
        return "inconclusive", f"HTTP response only confirmed reachability ({response.status_code})"

    return "inconclusive", f"HTTP response was {response.status_code}"


def text_rules_out_app(body_text: str) -> bool:
    text = body_text.lower()
    return any(marker in text for marker in SLEEP_MARKERS + WAKING_MARKERS + MISSING_APP_MARKERS + ERROR_MARKERS)


async def app_content_loaded(page) -> bool:
    from playwright.async_api import Error as PlaywrightError

    # A root page can be only the Community Cloud wrapper. Inspect every frame.
    for frame in page.frames:
        try:
            body_text = (await frame.locator("body").inner_text(timeout=2_000)).lower()
            if text_rules_out_app(body_text):
                continue
            if not all(marker in body_text for marker in READY_MARKERS):
                continue
            for selector in APP_SELECTORS:
                if await frame.locator(selector).first.is_visible():
                    return True
        except PlaywrightError:
            # Frames can be replaced when a sleeping app starts.
            continue
    return False


async def find_wake_button(page):
    from playwright.async_api import Error as PlaywrightError

    for frame in page.frames:
        try:
            button = frame.get_by_role("button", name="Yes, get this app back up!")
            if await button.first.is_visible():
                return button.first
        except PlaywrightError:
            continue
    return None


async def wake_with_browser(url: str) -> tuple[CheckState, str]:
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=120_000)
            deadline = time.monotonic() + WAKE_CONFIRM_TIMEOUT_SECONDS
            clicked = False

            while time.monotonic() < deadline:
                if await app_content_loaded(page):
                    state = "woken" if clicked else "awake"
                    return state, "verified GitPulse content rendered in browser"

                if not clicked:
                    button = await find_wake_button(page)
                    if button:
                        await button.click(timeout=10_000)
                        clicked = True
                        log("Clicked Streamlit wake button; waiting for app content.")

                await page.wait_for_timeout(2_000)

            title = await page.title()
            return "errors", f"GitPulse content did not render before timeout; wake_clicked={clicked}, title={title!r}"
        finally:
            await browser.close()


async def check_app(url: str) -> tuple[CheckState, str]:
    precheck_state, precheck_detail = http_precheck(url)
    log(f"HTTP precheck for {url}: {precheck_state} ({precheck_detail})")

    if precheck_state == "errors":
        return precheck_state, precheck_detail

    return await wake_with_browser(url)


async def main() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE.write_text("", encoding="utf-8")

    log("Execution started.")
    if ENFORCE_WAKE_INTERVAL:
        log(f"Wake interval enabled: {WAKE_INTERVAL_HOURS:g} hour(s).")
    else:
        log("Wake interval disabled; checking apps every run.")

    if should_skip_for_interval():
        log("Execution finished.")
        return

    summary: dict[CheckState, int] = {
        "awake": 0,
        "asleep": 0,
        "woken": 0,
        "inconclusive": 0,
        "errors": 0,
    }

    urls = app_urls()
    for index, url in enumerate(urls, start=1):
        log(f"Checking app {index}/{len(urls)}: {url}")
        try:
            state, detail = await check_app(url)
        except Exception as exc:
            state, detail = "errors", f"unexpected error: {exc}"

        summary[state] += 1
        log(f"Result for {url}: {state} ({detail})")

    # Only a rendered dashboard should suppress a later scheduled attempt.
    succeeded = summary["awake"] + summary["woken"] == len(urls) and bool(urls)
    if succeeded:
        write_state()
    log(f"Summary: {summary}")
    log("Execution finished.")

    if not succeeded:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
