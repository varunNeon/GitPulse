import asyncio
import importlib.util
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

    assert "[data-testid='stApp']" in module.APP_SELECTORS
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
    assert _precheck(monkeypatch, 200, "Streamlit") == "awake"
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
