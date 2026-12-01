"""Command line: `ai-work run "task"`, `ai-work status`, `ai-work list`."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import workspace as ws
from .agents.antigravity import AntigravityAgent
from .agents.claude import ClaudeCodeAgent
from .agents.mock import mock_claude, mock_gemini
from .config import load_config
from .orchestrator import Orchestrator
from .state import RunState, Status


def _runs_for(repo: Path, config: Path | None) -> tuple[Path, list[Path]]:
    root = ws.repo_root(repo)
    cfg = load_config(root, config)
    runs_dir = cfg.runs_path / root.name
    runs = sorted(p for p in runs_dir.glob("*/state.json")) if runs_dir.exists() else []
    return runs_dir, runs


def _keep_awake() -> None:
    """macOS: hold an idle-sleep assertion until this process exits. A Mac that sleeps
    mid-run makes timing-sensitive tests fail (seen in M5: jest suites timing out)."""
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _agents(cfg, mock: bool, solo: bool):
    if mock:
        return mock_claude(), mock_gemini()
    if solo:
        # Benchmark baseline: Claude alone does the task in the implementer's slot.
        return ClaudeCodeAgent(cfg.claude), ClaudeCodeAgent(cfg.claude, can_write=True)
    return ClaudeCodeAgent(cfg.claude), AntigravityAgent(cfg.gemini)


_OK = (Status.SUCCEEDED, Status.UNVERIFIED, Status.AWAITING_APPROVAL)


def cmd_run(args: argparse.Namespace) -> int:
    if not args.mock:
        _keep_awake()
    root = ws.repo_root(Path(args.repo))
    cfg = load_config(root, Path(args.config) if args.config else None)
    size = "solo" if args.solo else (args.size or cfg.default_size)
    claude, gemini = _agents(cfg, args.mock, args.solo)
    state = Orchestrator(cfg, claude, gemini).run(root, args.task, size, base=args.base)
    return 0 if state.status in _OK else 1


def cmd_resume(args: argparse.Namespace) -> int:
    root = ws.repo_root(Path(args.repo))
    cfg = load_config(root, Path(args.config) if args.config else None)
    _, runs = _runs_for(Path(args.repo), Path(args.config) if args.config else None)
    halted = [p for p in runs if RunState.load(p).status is Status.HALTED]
    path = next((p for p in runs if p.parent.name == args.run_id), None) if args.run_id else (halted[-1] if halted else None)
    if path is None:
        print(f"Run {args.run_id} not found." if args.run_id else "No halted run to resume.")
        return 1
    if not args.mock:
        _keep_awake()
    claude, gemini = _agents(cfg, args.mock, RunState.load(path).size == "solo")
    try:
        state = Orchestrator(cfg, claude, gemini).resume(path)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0 if state.status in _OK else 1


def cmd_approve(args: argparse.Namespace) -> int:
    root = ws.repo_root(Path(args.repo))
    cfg = load_config(root, Path(args.config) if args.config else None)
    _, runs = _runs_for(Path(args.repo), Path(args.config) if args.config else None)
    waiting = [p for p in runs if RunState.load(p).status is Status.AWAITING_APPROVAL]
    path = next((p for p in runs if p.parent.name == args.run_id), None) if args.run_id else (waiting[-1] if waiting else None)
    if path is None:
        print(f"Run {args.run_id} not found." if args.run_id else "No run is waiting for approval.")
        return 1
    answers = args.answers
    if args.answers_file:
        answers = Path(args.answers_file).read_text()
    if not args.mock:
        _keep_awake()
    claude, gemini = _agents(cfg, args.mock, RunState.load(path).size == "solo")
    try:
        state = Orchestrator(cfg, claude, gemini).approve(path, answers)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0 if state.status in _OK else 1


def cmd_status(args: argparse.Namespace) -> int:
    _, runs = _runs_for(Path(args.repo), Path(args.config) if args.config else None)
    if not runs:
        print("No runs for this repo.")
        return 1
    path = next((p for p in runs if p.parent.name == args.run_id), None) if args.run_id else runs[-1]
    if path is None:
        print(f"Run {args.run_id} not found.")
        return 1
    s = RunState.load(path)
    print(f"Run:      {s.run_id}  ({s.size})")
    print(f"Task:     {s.task}")
    print(f"Status:   {s.status.value}   stage: {s.stage.value}")
    if s.halt_reason:
        print(f"Reason:   {s.halt_reason}")
    if s.batches:
        print("Batches:  " + ", ".join(f"{k}={v}" for k, v in s.batches.items()))
    if s.verification:
        print("Checks:   " + ", ".join(f"{k}={v}" for k, v in s.verification.items()))
    if s.findings:
        print("Findings: " + ", ".join(f"{v} {k}" for k, v in s.findings.items()))
    print(f"Calls:    claude={s.calls_by('claude')} gemini={s.calls_by('gemini')}")
    print(f"Folder:   {s.run_dir}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    _, runs = _runs_for(Path(args.repo), Path(args.config) if args.config else None)
    if not runs:
        print("No runs for this repo.")
        return 0
    for p in runs:
        s = RunState.load(p)
        print(f"{s.run_id}  {s.status.value:<10} {s.size:<5} {s.task[:70]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai-work", description="Claude plans and audits; Antigravity implements.")
    parser.add_argument("--repo", default=".", help="path inside the target git repo (default: current directory)")
    parser.add_argument("--config", help="config file (default: <repo>/.ai-work.yaml, else built-in defaults)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a task")
    run.add_argument("task")
    run.add_argument("--size", choices=["small", "large"], default=None,
                     help="small: Gemini implements, Claude only diagnoses a stalled fix loop; halts if the change "
                          "grows or touches sensitive paths. large: Claude plan + audit. Default: default_size in "
                          "config (small)")
    run.add_argument("--mock", action="store_true", help="use scripted agents (no model calls)")
    run.add_argument("--solo", action="store_true",
                     help="benchmark baseline: Claude alone does the whole task (edits + shell, sandboxed), same checks")
    run.add_argument("--base", help="commit to branch the worktree from (default: HEAD)")
    run.set_defaults(func=cmd_run)

    resume = sub.add_parser("resume", help="continue a halted run from the batch it stopped in (default: latest halted run)")
    resume.add_argument("run_id", nargs="?")
    resume.add_argument("--mock", action="store_true", help="use scripted agents (no model calls)")
    resume.set_defaults(func=cmd_resume)

    approve = sub.add_parser("approve", help="continue a run paused after its plan (default: latest waiting run)")
    approve.add_argument("run_id", nargs="?")
    approve.add_argument("--answers", help="your answers to the plan's open questions, or change requests")
    approve.add_argument("--answers-file", help="read the answers from a file")
    approve.add_argument("--mock", action="store_true", help="use scripted agents (no model calls)")
    approve.set_defaults(func=cmd_approve)

    status = sub.add_parser("status", help="show a run's state (default: latest)")
    status.add_argument("run_id", nargs="?")
    status.set_defaults(func=cmd_status)

    lst = sub.add_parser("list", help="list runs for this repo")
    lst.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ws.GitError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
