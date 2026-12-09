"""scripts/run_web.py: argument defaults, loopback warning, and the uvicorn hand-off
(uvicorn.run is replaced, so no server or socket is started)."""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from types import ModuleType
from typing import Any

import pytest

from helpers import XLSX_NAME
from marico_agent.config import AS_OF_DATE, PROJECT_ROOT, Settings


def load_run_web() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_web", PROJECT_ROOT / "scripts/run_web.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_web = load_run_web()

SETTINGS = Settings(
    xlsx_path=PROJECT_ROOT / XLSX_NAME,
    db_path=PROJECT_ROOT / "data" / "marico.db",
    as_of_date=AS_OF_DATE,
    gemini_model="gemini-3.5-flash-lite",
    sarvam_stt_model="saaras:v3",
    sarvam_tts_model="bulbul:v3",
)


@pytest.mark.parametrize(
    ("host", "loopback"),
    [("127.0.0.1", True), ("localhost", True), ("::1", True), ("0.0.0.0", False),
     ("192.168.1.20", False), ("example.com", False)],
)  # fmt: skip
def test_is_loopback(host: str, loopback: bool) -> None:
    assert run_web.is_loopback(host) is loopback


def test_defaults_bind_to_localhost_8000() -> None:
    args = run_web.parse_args([])
    assert (args.host, args.port, args.db, args.reset_db, args.log_level) == (
        "127.0.0.1", 8000, None, False, "info"
    )  # fmt: skip


def _capture(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(run_web, "load_settings", lambda: settings)

    def fake_create_app(passed: Settings, **kwargs: Any) -> str:
        seen["create_app"] = (passed, kwargs)
        return "APP"

    def fake_run(app: str, **kwargs: Any) -> None:
        seen["run"] = (app, kwargs)

    monkeypatch.setattr(run_web, "create_app", fake_create_app)
    monkeypatch.setattr(run_web.uvicorn, "run", fake_run)
    return seen


def test_main_serves_the_app_and_prints_the_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = replace(SETTINGS, gemini_api_key="gk-secret", sarvam_api_key="sk-secret")
    seen = _capture(monkeypatch, settings)
    assert run_web.main(["--port", "8010", "--reset-db"]) == 0
    assert seen["create_app"] == (settings, {"source_db": None, "rebuild": True})
    assert seen["run"] == ("APP", {"host": "127.0.0.1", "port": 8010, "log_level": "info"})
    out, err = capsys.readouterr()
    assert "http://127.0.0.1:8010" in out and err == ""
    assert "secret" not in out + err


def test_missing_keys_and_public_binding_are_announced(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _capture(monkeypatch, SETTINGS)
    run_web.main(["--host", "0.0.0.0"])
    out, err = capsys.readouterr()
    assert "GEMINI_API_KEY is not set" in out and "SARVAM_API_KEY is not set" in out
    assert "WARNING: binding to 0.0.0.0" in err
    assert "http://127.0.0.1:8000" in out
