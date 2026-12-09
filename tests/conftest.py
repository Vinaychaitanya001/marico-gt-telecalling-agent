"""Builds one database from the real workbook per test run; each test gets its own copy."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from fakes import ScriptedLLM
from helpers import XLSX_NAME, ok, window_start
from marico_agent.agent.runner import CallAgent
from marico_agent.calls import start_call
from marico_agent.config import PROJECT_ROOT
from marico_agent.db.ingest import AuditReport, build_database
from marico_agent.db.repository import Repository
from marico_agent.domain.session import CallSession
from marico_agent.tools.registry import ToolDispatcher

XLSX = PROJECT_ROOT / XLSX_NAME


@pytest.fixture(scope="session")
def built_db(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, AuditReport]:
    path = tmp_path_factory.mktemp("db") / "marico.db"
    return path, build_database(XLSX, path)


@pytest.fixture(scope="session")
def audit(built_db: tuple[Path, AuditReport]) -> AuditReport:
    return built_db[1]


@pytest.fixture
def repo(built_db: tuple[Path, AuditReport], tmp_path: Path) -> Iterator[Repository]:
    copy = tmp_path / "marico.db"
    shutil.copy(built_db[0], copy)
    repository = Repository.open(copy)
    yield repository
    repository.close()


Call = tuple[CallSession, ToolDispatcher]


@pytest.fixture
def make_call(repo: Repository) -> Callable[..., Call]:
    """Start a call inside the retailer's window; verified by default."""

    def _make(retailer_id: str = "R003", *, verified: bool = True) -> Call:
        session = start_call(repo, retailer_id, simulated_time=window_start(repo, retailer_id))
        dispatcher = ToolDispatcher(repo, session)
        session.add_turn("agent", f"Namaste! Am I speaking with {session.store_name}?")
        if verified:
            session.add_turn("retailer", "Haan ji, boliye.")
            ok(dispatcher.dispatch("confirm_identity", {"caller_statement": "Haan ji, boliye."}))
        return session, dispatcher

    return _make


@pytest.fixture
def make_agent(repo: Repository) -> Callable[..., tuple[CallAgent, ScriptedLLM]]:
    """A CallAgent on a scripted fake LLM (no network). Not verified: the script decides."""

    def _make(
        retailer_id: str = "R003", *steps: Any, max_tool_steps: int = 6
    ) -> tuple[CallAgent, ScriptedLLM]:
        session = start_call(repo, retailer_id, simulated_time=window_start(repo, retailer_id))
        llm = ScriptedLLM(*steps)
        return CallAgent(repo, session, llm, max_tool_steps=max_tool_steps), llm

    return _make
