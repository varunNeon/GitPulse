import asyncio
import importlib.util
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pathlib import Path


def _load_keep_alive_module():
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "keep_streamlit_alive.py"
    spec = importlib.util.spec_from_file_location("keep_streamlit_alive", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_app_selectors_cover_streamlit_shell_variants():
    module = _load_keep_alive_module()

    assert "[data-testid='stMain']" in module.APP_SELECTORS
    assert "[data-testid='stAppViewContainer']" in module.APP_SELECTORS
    assert "section.main" in module.APP_SELECTORS


def test_app_urls_accepts_comma_and_newline_separated_urls(monkeypatch):
    module = _load_keep_alive_module()

    monkeypatch.setenv("STREAMLIT_APP_URLS", "https://one.example,\nhttps://two.example")

    assert module.app_urls() == ["https://one.example", "https://two.example"]


NOT_FOUND_PAGE = "You do not have access to this app or it does not exist. Please sign in to continue."


class _FakeResponse:
    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text
        self.ok = status_code < 400


def _precheck(monkeypatch, status_code, text):
    module = _load_keep_alive_module()
    monkeypatch.setattr(module.requests, "get", lambda *args, **kwargs: _FakeResponse(status_code, text))
    return module.http_precheck("https://app.example")[0]


def test_missing_app_is_an_error(monkeypatch):
    assert _precheck(monkeypatch, 404, "") == "errors"


def test_other_http_results_keep_their_meaning(monkeypatch):
    assert _precheck(monkeypatch, 200, "Streamlit") == "inconclusive"
    assert _precheck(monkeypatch, 200, "Yes, get this app back up!") == "asleep"
    assert _precheck(monkeypatch, 503, "") == "inconclusive"


def test_missing_app_does_not_fall_back_to_browser(monkeypatch):
    module = _load_keep_alive_module()
    monkeypatch.setattr(module, "http_precheck", lambda url: ("errors", "missing"))
    monkeypatch.setattr(module, "log", lambda message: None)

    async def browser_must_not_run(url):
        raise AssertionError("browser check should not run for a missing app")

    monkeypatch.setattr(module, "wake_with_browser", browser_must_not_run)

    assert asyncio.run(module.check_app("https://app.example"))[0] == "errors"


def test_not_found_page_text_is_not_app_content():
    module = _load_keep_alive_module()

    assert module.text_rules_out_app(NOT_FOUND_PAGE)
    assert module.text_rules_out_app("Your app is waking up")
    assert not module.text_rules_out_app("GitPulse Overview Leaderboard Trends Anomalies")


def test_successful_http_precheck_still_opens_browser(monkeypatch):
    module = _load_keep_alive_module()
    monkeypatch.setattr(module, "http_precheck", lambda url: ("inconclusive", "HTTP 200"))
    monkeypatch.setattr(module, "log", lambda message: None)
    browser_check = AsyncMock(return_value=("woken", "verified"))
    monkeypatch.setattr(module, "wake_with_browser", browser_check)

    assert asyncio.run(module.check_app("https://app.example")) == ("woken", "verified")
    browser_check.assert_awaited_once_with("https://app.example")


class _Frame:
    def __init__(self, text, has_app=False):
        self.text = text
        self.has_app = has_app

    def locator(self, selector):
        return SimpleNamespace(
            inner_text=AsyncMock(return_value=self.text),
            first=SimpleNamespace(is_visible=AsyncMock(return_value=self.has_app)),
        )


def _mock_playwright_error(monkeypatch):
    # The ETL test runner need not install Playwright to test readiness logic.
    monkeypatch.setitem(sys.modules, "playwright.async_api", SimpleNamespace(Error=RuntimeError))


@pytest.mark.parametrize("body", [
    "Streamlit loading page with lots of boilerplate text, app not yet started",
    "This app has gone to sleep due to inactivity",
    "Your app is waking up",
    "GitPulse · AI Repository Telemetry",
    "GitPulse · AI Repository Telemetry Tracked repositories Error loading data:",
])
def test_shell_or_incomplete_content_is_not_ready(monkeypatch, body):
    _mock_playwright_error(monkeypatch)
    module = _load_keep_alive_module()
    page = SimpleNamespace(frames=[_Frame(body, has_app=True)])
    assert not asyncio.run(module.app_content_loaded(page))


def test_rendered_dashboard_in_child_frame_is_ready(monkeypatch):
    _mock_playwright_error(monkeypatch)
    module = _load_keep_alive_module()
    page = SimpleNamespace(frames=[
        _Frame("Streamlit Cloud"),
        _Frame("GitPulse · AI Repository Telemetry Tracked repositories 180", has_app=True),
    ])
    assert asyncio.run(module.app_content_loaded(page))


def test_manual_workflow_never_skips(monkeypatch, tmp_path):
    module = _load_keep_alive_module()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setattr(module, "ENFORCE_WAKE_INTERVAL", True)
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "state.json")
    module.write_state()
    assert not module.should_skip_for_interval()


@pytest.mark.parametrize("status", ["errors", "asleep", "inconclusive"])
def test_unconfirmed_run_does_not_write_success_state(monkeypatch, tmp_path, status):
    module = _load_keep_alive_module()
    monkeypatch.setattr(module, "LOG_FILE", tmp_path / "wake.log")
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(module, "ENFORCE_WAKE_INTERVAL", False)
    monkeypatch.setattr(module, "app_urls", lambda: ["https://app.example"])
    monkeypatch.setattr(module, "check_app", AsyncMock(return_value=(status, status)))
    with pytest.raises(SystemExit):
        asyncio.run(module.main())
    assert not module.STATE_FILE.exists()


def test_verified_run_writes_success_state(monkeypatch, tmp_path):
    module = _load_keep_alive_module()
    monkeypatch.setattr(module, "LOG_FILE", tmp_path / "wake.log")
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(module, "ENFORCE_WAKE_INTERVAL", False)
    monkeypatch.setattr(module, "app_urls", lambda: ["https://app.example"])
    monkeypatch.setattr(module, "check_app", AsyncMock(return_value=("awake", "verified")))
    asyncio.run(module.main())
    assert module.STATE_FILE.exists()
