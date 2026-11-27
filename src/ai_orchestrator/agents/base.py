"""Agent adapter contract. The orchestrator depends only on this interface."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class AgentRequest:
    role: str
    prompt: str
    cwd: Path
    session_id: str | None = None  # resume this session when set
    max_turns: int | None = None
    read_only: bool = False


@dataclass
class AgentResult:
    ok: bool
    text: str
    session_id: str | None
    duration_s: float
    model: str | None
    # Normalised keys where known: input, output, cache_read, cache_write, thinking, cost_usd
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    raw: dict[str, Any] | None = None


class Agent(Protocol):
    name: str

    def run(self, req: AgentRequest) -> AgentResult: ...


@dataclass
class ProcResult:
    code: int | None
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool


def run_process(cmd: list[str], cwd: Path, timeout: int, env: dict[str, str] | None = None) -> ProcResult:
    t0 = time.monotonic()
    p = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = p.communicate(timeout=timeout)
        return ProcResult(p.returncode, out or "", err or "", time.monotonic() - t0, False)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        return ProcResult(None, out or "", err or "", time.monotonic() - t0, True)
