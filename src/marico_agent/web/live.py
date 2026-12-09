"""Live calls held by the web app: one `CallAgent` per call, each on its own database copy.

Every call starts from a fresh copy of the template database, so demos are repeatable
(stock decrements, DNC flags and orders vanish with the call) and data/marico.db is never
written. FastAPI runs the sync endpoints in a thread pool, so each call has a lock and its
SQLite connection is opened with check_same_thread=False.
"""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from marico_agent.agent.llm import LLMClient
from marico_agent.agent.runner import CallAgent
from marico_agent.calls import start_call
from marico_agent.db.repository import Repository, copy_database


@dataclass
class LiveCall:
    agent: CallAgent
    repo: Repository
    directory: Path
    voice_output: bool
    lock: threading.Lock = field(default_factory=threading.Lock)
    created_at: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    last_heard_language_code: str | None = None
    last_tts_language_code: str | None = None
    turns: list[dict[str, Any]] = field(default_factory=list)  # per-turn latency/voice meta

    @property
    def call_id(self) -> str:
        return self.agent.session.call_id

    def touch(self) -> None:
        self.last_used = time.monotonic()

    def close(self) -> None:
        try:
            self.repo.close()
        finally:
            shutil.rmtree(self.directory, ignore_errors=True)


class CallNotFoundError(KeyError):
    pass


class CallManager:
    def __init__(
        self,
        template_db: Path,
        workdir: Path,
        *,
        max_calls: int = 10,
        idle_timeout_s: float = 3600.0,
    ) -> None:
        self.template_db = template_db
        self.workdir = workdir
        self.max_calls = max_calls
        self.idle_timeout_s = idle_timeout_s
        self._calls: dict[str, LiveCall] = {}
        self._lock = threading.Lock()

    def open_call(
        self,
        retailer_id: str,
        simulated_time: str,
        *,
        voice_output: bool,
        llm_factory: Callable[[], LLMClient],
        max_tool_steps: int,
    ) -> LiveCall:
        """Start a call on a fresh database copy. DomainError (DNC, window) and LLM config
        errors propagate after the copy is removed; nothing is registered."""
        directory = self.workdir / f"call-{uuid.uuid4().hex[:12]}"
        directory.mkdir(parents=True)
        db_path = directory / "call.db"
        repo: Repository | None = None
        try:
            copy_database(self.template_db, db_path)
            repo = Repository.open(db_path, check_same_thread=False)
            session = start_call(repo, retailer_id, simulated_time=simulated_time)
            agent = CallAgent(repo, session, llm_factory(), max_tool_steps=max_tool_steps)
        except BaseException:
            if repo is not None:
                repo.close()
            shutil.rmtree(directory, ignore_errors=True)
            raise
        live = LiveCall(agent=agent, repo=repo, directory=directory, voice_output=voice_output)
        self._register(live)
        return live

    def get(self, call_id: str) -> LiveCall:
        with self._lock:
            live = self._calls.get(call_id)
        if live is None:
            raise CallNotFoundError(call_id)
        live.touch()
        return live

    def discard(self, call_id: str) -> bool:
        with self._lock:
            live = self._calls.pop(call_id, None)
        if live is None:
            return False
        with live.lock:
            live.close()
        return True

    def close_all(self) -> None:
        with self._lock:
            calls, self._calls = list(self._calls.values()), {}
        for live in calls:
            live.close()

    def __len__(self) -> int:
        return len(self._calls)

    def _register(self, live: LiveCall) -> None:
        evicted: list[LiveCall] = []
        with self._lock:
            now = time.monotonic()
            for call_id, other in list(self._calls.items()):
                if now - other.last_used > self.idle_timeout_s:
                    evicted.append(self._calls.pop(call_id))
            while len(self._calls) >= self.max_calls:
                oldest = min(self._calls.values(), key=lambda c: c.last_used)
                evicted.append(self._calls.pop(oldest.call_id))
            self._calls[live.call_id] = live
        for other in evicted:
            with other.lock:
                other.close()
