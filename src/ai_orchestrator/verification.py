"""Runs the project's verification commands. The orchestrator's own run is the
only result that gates progress; agents' claims of passing tests are not trusted."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .config import VerifyCmd

TAIL_CHARS = 6000


class CheckResult(BaseModel):
    name: str
    command: str
    required: bool
    status: Literal["passed", "failed"]
    exit_code: int | None
    duration_s: float
    output_tail: str


def _run(cmd: str, cwd: Path, timeout: int) -> tuple[int | None, str]:
    p = subprocess.Popen(
        cmd,
        shell=True,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,  # so a timeout can kill the whole process group
    )
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out or ""
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        return None, (out or "") + f"\n[orchestrator] timed out after {timeout}s"


def run_checks(cmds: list[VerifyCmd], cwd: Path) -> list[CheckResult]:
    results = []
    for c in cmds:
        t0 = time.monotonic()
        code, out = _run(c.run, cwd, c.timeout_s)
        results.append(
            CheckResult(
                name=c.name,
                command=c.run,
                required=c.required,
                status="passed" if code == 0 else "failed",
                exit_code=code,
                duration_s=round(time.monotonic() - t0, 1),
                output_tail=out[-TAIL_CHARS:],
            )
        )
    return results


def required_passed(results: list[CheckResult]) -> bool:
    return all(r.status == "passed" for r in results if r.required)


def summarize_failures(results: list[CheckResult], per_check_chars: int = 4000) -> str:
    parts = []
    for r in results:
        if r.status == "failed":
            parts.append(
                f"### {r.name} (`{r.command}`) — exit {r.exit_code}\n```\n{r.output_tail[-per_check_chars:]}\n```"
            )
    return "\n\n".join(parts)


def results_md(results: list[CheckResult]) -> str:
    if not results:
        return "No verification commands are configured."
    rows = ["| Check | Command | Result | Time |", "| --- | --- | --- | --- |"]
    for r in results:
        req = "" if r.required else " (optional)"
        rows.append(f"| {r.name}{req} | `{r.command}` | {r.status} | {r.duration_s}s |")
    return "\n".join(rows)
