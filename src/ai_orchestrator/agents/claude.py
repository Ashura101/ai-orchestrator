"""Claude Code adapter (headless `claude -p`).

In the pipeline Claude is read-only: it plans, audits and diagnoses, and never
edits. That is enforced through tool permissions, not the prompt.

The one exception is the benchmark baseline (`--solo`), built with
can_write=True: Claude gets edit and shell tools and runs under the same
sandbox-exec write wall as agy (see containment.py).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..config import ClaudeCfg
from ..containment import seatbelt_available, seatbelt_profile
from .base import AgentRequest, AgentResult, run_process

ALLOWED_TOOLS = "Read,Grep,Glob"
DISALLOWED_TOOLS = "Edit,Write,MultiEdit,NotebookEdit,Bash,WebFetch,WebSearch"
WRITER_ALLOWED_TOOLS = "Read,Grep,Glob,Edit,Write,MultiEdit,Bash"
WRITER_DISALLOWED_TOOLS = "NotebookEdit,WebFetch,WebSearch"
WEB_TOOLS = ("WebSearch", "WebFetch")
# Roles that research before deciding. The audit is left out: it judges the diff against the plan.
RESEARCH_ROLES = ("plan", "plan_revision", "plan_answers", "debug")


def _with_web(tools: str, web: bool, add: bool) -> str:
    """Add the web tools to the allowed list, or drop them from the disallowed list, when web is on."""
    items = [x for x in tools.split(",") if x not in WEB_TOOLS]
    if web and add:
        items += WEB_TOOLS
    elif not web and not add:
        items += WEB_TOOLS
    return ",".join(items)
# Where Claude Code keeps its own state (prefixes under $HOME), writable inside the wall.
CLAUDE_STATE = [".claude", "Library/Keychains"]


class ClaudeCodeAgent:
    name = "claude"

    def __init__(self, cfg: ClaudeCfg, can_write: bool = False):
        self.cfg = cfg
        self.can_write = can_write

    def build_cmd(self, req: AgentRequest) -> list[str]:
        write = self.can_write and not req.read_only
        web = self.cfg.web_research and (write or req.role.startswith(RESEARCH_ROLES))
        # Prompt goes directly after -p, before the variadic tool-list flags.
        cmd = [
            self.cfg.binary, "-p", req.prompt,
            "--output-format", "json",
            "--allowedTools", _with_web(WRITER_ALLOWED_TOOLS if write else ALLOWED_TOOLS, web, add=True),
            "--disallowedTools", _with_web(WRITER_DISALLOWED_TOOLS if write else DISALLOWED_TOOLS, web, add=False),
        ]
        if write:
            cmd += ["--permission-mode", "acceptEdits"]
        if self.cfg.model:
            cmd += ["--model", self.cfg.model]
        if req.max_turns:
            cmd += ["--max-turns", str(req.max_turns)]
        if req.session_id:
            cmd += ["--resume", req.session_id]
        if write and seatbelt_available():
            profile = Path(req.cwd).resolve().parent / "claude-sandbox.sb"
            profile.write_text(seatbelt_profile(Path(req.cwd), agent_state=CLAUDE_STATE))
            cmd = ["sandbox-exec", "-f", str(profile), *cmd]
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
