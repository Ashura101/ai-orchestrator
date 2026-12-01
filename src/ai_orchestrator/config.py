"""Configuration: defaults, overridden by a per-project `.ai-work.yaml`."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml

from pydantic import BaseModel, Field

CONFIG_NAME = ".ai-work.yaml"


class ClaudeMaxTurns(BaseModel):
    plan: int = 30
    audit: int = 30
    debug: int = 30


class ClaudeCfg(BaseModel):
    binary: str = "claude"
    # Pinned so runs don't follow the account default (which changed from Fable 5.2 to Opus 5.5 mid-benchmark).
    # null = the account's default model.
    model: str | None = "claude-opus-5-5"
    max_turns: ClaudeMaxTurns = Field(default_factory=ClaudeMaxTurns)
    timeout_s: int = 900
    # Remove ANTHROPIC_API_KEY from the environment so Claude Code uses the
    # logged-in (org seat) account rather than silently billing an API key.
    strip_api_key: bool = True
    # "plan": run the audit by resuming the planner's session, so the repo context it already
    # loaded is a cheap cache read instead of a fresh load. "fresh": a new, independent session.
    audit_session: Literal["fresh", "plan"] = "plan"
    # Let the planner, the debugger and the Claude-only baseline use WebSearch/WebFetch (read-only) to
    # check current library, SDK and tooling facts instead of relying on training data.
    web_research: bool = True
    # Resume only if the plan finished this recently; after the prompt cache expires a resume
    # reloads the planner's whole (larger) context and costs more than a fresh session.
    audit_resume_max_age_s: int = 3000


class GeminiCfg(BaseModel):
    binary: str = "agy"
    model: str = "gemini-4-hydrogen-high"
    # Used only when the primary model fails with a quota/rate-limit error.
    # Set to null to disable fallback entirely.
    fallback_model: str | None = "gemini-3.8-flash-high"
    mode: str = "accept-edits"
    sandbox: bool = True
    # Keep agy's writes inside the worktree (see containment.py). On macOS this
    # runs agy under sandbox-exec instead of agy's own --sandbox.
    contain: bool = True
    # Extra paths agy may write under $HOME when contained (e.g. a tool cache).
    extra_writable: list[str] = []
    timeout_s: int = 1800


class VerifyCmd(BaseModel):
    name: str
    run: str
    timeout_s: int = 600
    required: bool = True


class Budgets(BaseModel):
    # Per-batch review makes 1-3 short Claude calls per batch (audit, verify, confirm fixes).
    max_claude_calls: int = 30
    max_attempts_per_batch: int = 3
    # When the fix loop is stuck (same failures twice, or attempts used up), ask Claude
    # to diagnose (read-only), then give Gemini one guided attempt before halting.
    debug_escalation: bool = True
    max_plan_revisions: int = 1
    # Gemini fix rounds per review; each round ends with Claude confirming every finding sent.
    max_remediation_rounds: int = 2


class Config(BaseModel):
    claude: ClaudeCfg = Field(default_factory=ClaudeCfg)
    gemini: GeminiCfg = Field(default_factory=GeminiCfg)
    # Shell commands run in the new worktree before any agent starts, with
    # $AI_WORK_REPO set to the original repo root (e.g. to link node_modules).
    setup: list[str] = Field(default_factory=list)
    # Paths created by setup (e.g. a node_modules symlink) that must never count as changes.
    ignore_changes: list[str] = Field(default_factory=list)
    verification: list[VerifyCmd] = Field(default_factory=list)
    # Globs. Small tasks touching these halt; large tasks flag them to the auditor.
    sensitive_paths: list[str] = Field(default_factory=list)
    budgets: Budgets = Field(default_factory=Budgets)
    # Confirmed findings at these severities go to Gemini to fix (costs no Claude except the confirmation).
    remediate_severities: list[str] = Field(default_factory=lambda: ["critical", "high", "medium"])
    # Confirmed findings at these severities that are still unfixed after the last round halt the run;
    # others are listed as open in the report.
    halt_unfixed_severities: list[str] = Field(default_factory=lambda: ["critical", "high"])
    # "per_batch": Claude reviews each batch's own diff right after it passes its checks, in one resumed
    # session, so every review sees its whole diff. "final": one review of the whole change at the end.
    audit_mode: Literal["per_batch", "final"] = "per_batch"
    # Before remediation, Claude tries to disprove each finding against the code and library sources.
    verify_findings: bool = True
    # Mode when `run` gets no --size. "small" (Gemini implements, Claude only diagnoses stalls) spent
    # no Claude on both M5 tasks; "large" (Claude plan + audit) cost ~1.5x Claude doing it alone.
    default_size: Literal["small", "large"] = "small"
    # "always": a large run stops after the plan until `ai-work approve` (optionally with answers to the
    # plan's open questions). "never": go straight to implementation.
    plan_approval: Literal["always", "never"] = "always"
    # A small task changing more files than this halts and should be re-run as large.
    small_max_files: int = 15
    # Wait before running checks while the machine is overloaded (1-minute load average above this
    # many times the core count), up to check_load_wait_s. Timing-sensitive tests (jest's 5 s limit)
    # fail on a starved machine, e.g. during an Xcode build. 0 disables the wait.
    check_load_limit: float = 1.5
    check_load_wait_s: int = 1800
    audit_max_diff_chars: int = 80_000
    runs_root: str = "~/.ai-work/runs"

    @property
    def runs_path(self) -> Path:
        return Path(self.runs_root).expanduser()


def load_config(repo_root: Path, override: Path | None = None) -> Config:
    path = override if override is not None else repo_root / CONFIG_NAME
    if override is not None and not path.exists():
        raise FileNotFoundError(f"config file not found: {path}")
    data = yaml.safe_load(path.read_text()) if path.exists() else None
    return Config.model_validate(data or {})
