"""Claude Code adapter (headless `claude -p`). Always read-only: Claude plans and
audits, it never edits. Enforced through tool permissions, not the prompt."""

from __future__ import annotations

import json
import os

from ..config import ClaudeCfg
from .base import AgentRequest, AgentResult, run_process

ALLOWED_TOOLS = "Read,Grep,Glob"
DISALLOWED_TOOLS = "Edit,Write,MultiEdit,NotebookEdit,Bash,WebFetch,WebSearch"


class ClaudeCodeAgent:
    name = "claude"

    def __init__(self, cfg: ClaudeCfg):
        self.cfg = cfg

    def build_cmd(self, req: AgentRequest) -> list[str]:
        # Prompt goes directly after -p, before the variadic tool-list flags.
        cmd = [
            self.cfg.binary, "-p", req.prompt,
            "--output-format", "json",
            "--allowedTools", ALLOWED_TOOLS,
            "--disallowedTools", DISALLOWED_TOOLS,
        ]
        if self.cfg.model:
            cmd += ["--model", self.cfg.model]
        if req.max_turns:
            cmd += ["--max-turns", str(req.max_turns)]
        if req.session_id:
            cmd += ["--resume", req.session_id]
        return cmd

    def run(self, req: AgentRequest) -> AgentResult:
        env = dict(os.environ)
        if self.cfg.strip_api_key:
            env.pop("ANTHROPIC_API_KEY", None)
        p = run_process(self.build_cmd(req), req.cwd, self.cfg.timeout_s, env)
        if p.timed_out:
            return AgentResult(False, "", None, p.duration_s, self.cfg.model, error=f"timed out after {self.cfg.timeout_s}s")
        try:
            data = json.loads(p.stdout)
        except json.JSONDecodeError:
            detail = (p.stderr or p.stdout).strip()[-800:]
            return AgentResult(False, "", None, p.duration_s, self.cfg.model, error=f"non-JSON output (exit {p.code}): {detail}")
        u = data.get("usage") or {}
        usage = {
            "input": u.get("input_tokens", 0),
            "output": u.get("output_tokens", 0),
            "cache_read": u.get("cache_read_input_tokens", 0),
            "cache_write": u.get("cache_creation_input_tokens", 0),
            "cost_usd": data.get("total_cost_usd"),
        }
        ok = not data.get("is_error") and data.get("subtype") == "success"
        return AgentResult(
            ok=ok,
            text=data.get("result") or "",
            session_id=data.get("session_id"),
            duration_s=p.duration_s,
            model=self.cfg.model,
            usage=usage,
            error=None if ok else f"claude returned {data.get('subtype')!r}",
            raw=data,
        )
