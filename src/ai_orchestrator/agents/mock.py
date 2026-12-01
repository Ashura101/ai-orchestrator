"""Scripted agents for tests and `ai-work run --mock`. No model is called."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

from .base import AgentRequest, AgentResult

MOCK_FILE = "AI_WORK_MOCK.md"

MOCK_PLAN = f"""---
objective: Create {MOCK_FILE} to exercise the pipeline
files:
  - {MOCK_FILE}
batches:
  - id: b1
    goal: Create {MOCK_FILE}
    files: [{MOCK_FILE}]
acceptance_criteria:
  - {MOCK_FILE} exists
---

## Approach

Mock plan used to exercise the orchestrator end to end without calling a real model.
"""


def mock_audit(findings: list[dict] | None = None) -> str:
    return json.dumps({"summary": "Mock audit.", "findings": findings or []})


class MockAgent:
    def __init__(self, name: str, handler: Callable[[AgentRequest], str]):
        self.name = name
        self.handler = handler
        self.requests: list[AgentRequest] = []

    def run(self, req: AgentRequest) -> AgentResult:
        self.requests.append(req)
        text = self.handler(req)
        return AgentResult(
            ok=True,
            text=text,
            session_id=f"mock-{self.name}-{len(self.requests)}",
            duration_s=0.0,
            model="mock",
            usage={"input": 100, "output": 10},
        )


def mock_diagnosis(verdict: str = "fix", root_cause: str = "The mock file was never created.",
                   instructions: str = f"1. Create {MOCK_FILE} containing the word mock.") -> str:
    return json.dumps({"verdict": verdict, "root_cause": root_cause,
                       "instructions": instructions if verdict == "fix" else ""})


def mock_claude(plan: str = MOCK_PLAN, audit: str | None = None, diagnosis: str | None = None) -> MockAgent:
    audit_text = audit if audit is not None else mock_audit()
    diagnosis_text = diagnosis if diagnosis is not None else mock_diagnosis()

    def handler(req: AgentRequest) -> str:
        ids = re.findall(r"^\[(\S+)\] [A-Z]+ at ", req.prompt, re.M)
        if req.role.startswith("audit_verify"):
            return json.dumps({"verdicts": [{"id": i, "verdict": "confirmed", "evidence": "mock"} for i in ids]})
        if req.role.startswith("audit_confirm"):
            return json.dumps({"checks": [{"id": i, "status": "fixed", "evidence": "mock"} for i in ids]})
        if req.role.startswith("audit"):
            return audit_text
        if req.role.startswith("debug"):
            return diagnosis_text
        return plan

    return MockAgent("claude", handler)


def _write_mock_file(cwd: Path) -> None:
    (cwd / MOCK_FILE).write_text("mock\n")


def mock_gemini(action: Callable[[AgentRequest], None] | None = None) -> MockAgent:
    def handler(req: AgentRequest) -> str:
        if action is not None:
            action(req)
        else:
            _write_mock_file(req.cwd)
        return "Done."

    return MockAgent("gemini", handler)
