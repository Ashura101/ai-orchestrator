"""Antigravity CLI adapter (headless `agy -p`), used for implementation.

Note: `--sandbox` restricts terminal commands only. M0 showed agy's file tool can
still write outside the working directory, so containment must be added in M3.
"""

from __future__ import annotations

import json
import re

from ..config import GeminiCfg
from .base import AgentRequest, AgentResult, run_process

_QUOTA = re.compile(r"quota|rate.?limit|resource.?exhausted|\b429\b|too many requests", re.I)


class AntigravityAgent:
    name = "gemini"

    def __init__(self, cfg: GeminiCfg):
        self.cfg = cfg

    def build_cmd(self, req: AgentRequest, model: str) -> list[str]:
        cmd = [
            self.cfg.binary, "-p", req.prompt,
            "--output-format", "json",
            "--model", model,
            "--mode", "plan" if req.read_only else self.cfg.mode,
            "--print-timeout", f"{self.cfg.timeout_s}s",
        ]
        if self.cfg.sandbox:
            cmd.append("--sandbox")
        if req.session_id:
            cmd += ["--conversation", req.session_id]
        return cmd

    def _once(self, req: AgentRequest, model: str) -> tuple[AgentResult, str]:
        p = run_process(self.build_cmd(req, model), req.cwd, self.cfg.timeout_s + 60)
        combined = f"{p.stdout}\n{p.stderr}"
        if p.timed_out:
            return AgentResult(False, "", None, p.duration_s, model, error="timed out"), combined
        try:
            data = json.loads(p.stdout)
        except json.JSONDecodeError:
            detail = (p.stderr or p.stdout).strip()[-800:]
            return AgentResult(False, "", None, p.duration_s, model, error=f"non-JSON output (exit {p.code}): {detail}"), combined
        u = data.get("usage") or {}
        usage = {
            "input": u.get("input_tokens", 0),
            "output": u.get("output_tokens", 0),
            "thinking": u.get("thinking_tokens", 0),
            "cache_read": u.get("cache_read_tokens", 0),
        }
        ok = data.get("status") == "SUCCESS"
        return AgentResult(
            ok=ok,
            text=data.get("response") or "",
            session_id=data.get("conversation_id"),
            duration_s=p.duration_s,
            model=model,
            usage=usage,
            error=None if ok else f"agy status {data.get('status')!r}",
            raw=data,
        ), combined

    def run(self, req: AgentRequest) -> AgentResult:
        result, output = self._once(req, self.cfg.model)
        if not result.ok and self.cfg.fallback_model and _QUOTA.search(output):
            fb, _ = self._once(req, self.cfg.fallback_model)
            fb.usage["fell_back_from"] = self.cfg.model
            return fb
        return result
