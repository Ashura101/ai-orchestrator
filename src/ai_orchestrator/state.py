"""Persistent run state (state.json) and append-only event log (events.jsonl)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from .audit import FindingRecord

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Stage(str, Enum):
    INIT = "init"
    PLAN = "plan"
    IMPLEMENT = "implement"
    AUDIT = "audit"
    REMEDIATE = "remediate"
    FINAL_VERIFY = "final_verify"
    DONE = "done"


class Status(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    UNVERIFIED = "unverified"  # finished, but no verification commands are configured
    AWAITING_APPROVAL = "awaiting_approval"  # plan written; waiting for `ai-work approve`
    HALTED = "halted"  # stopped deliberately by a policy or budget; needs a human
    FAILED = "failed"  # internal orchestrator error


class AgentCall(BaseModel):
    agent: str
    role: str
    model: str | None
    session_id: str | None
    ok: bool
    duration_s: float
    usage: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    started_at: str


class RunState(BaseModel):
    schema_version: int = SCHEMA_VERSION
    run_id: str
    task: str
    size: str
    repo: str
    base_sha: str
    base_branch: str
    dirty_files: list[str] = Field(default_factory=list)
    branch: str
    worktree: str
    run_dir: str
    stage: Stage = Stage.INIT
    status: Status = Status.RUNNING
    halt_reason: str | None = None
    batches: dict[str, str] = Field(default_factory=dict)
    verification: dict[str, str] = Field(default_factory=dict)
    findings: dict[str, int] = Field(default_factory=dict)
    remediated: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    answers: str | None = None  # the user's reply to the plan's open questions, if any
    reviews: list[str] = Field(default_factory=list)  # reviews done: batch ids, or "final"
    batch_snapshots: dict[str, str] = Field(default_factory=dict)  # tree before each batch, for its review
    finding_log: list[FindingRecord] = Field(default_factory=list)
    calls: list[AgentCall] = Field(default_factory=list)
    created_at: str = Field(default_factory=now)
    updated_at: str = Field(default_factory=now)

    @property
    def path(self) -> Path:
        return Path(self.run_dir) / "state.json"

    def calls_by(self, agent: str) -> int:
        return sum(1 for c in self.calls if c.agent == agent)

    def save(self) -> None:
        self.updated_at = now()
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(self.model_dump_json(indent=2))
        os.replace(tmp, self.path)

    @classmethod
    def load(cls, path: Path) -> "RunState":
        return cls.model_validate_json(path.read_text())


class EventLog:
    def __init__(self, path: Path):
        self.path = path

    def emit(self, event: str, **data: Any) -> None:
        line = json.dumps({"ts": now(), "event": event, **data}, default=str)
        with self.path.open("a") as f:
            f.write(line + "\n")
