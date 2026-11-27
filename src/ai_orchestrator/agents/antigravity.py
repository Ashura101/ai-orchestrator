"""Antigravity CLI adapter (headless `agy -p`), used for implementation.

Containment (see containment.py): on macOS agy runs under sandbox-exec with a
profile that blocks writes outside the worktree; elsewhere it falls back to
agy's `--sandbox`. Both add per-session file-tool deny rules via `--settings`.
"""

from __future__ import annotations

import json
import re

from ..config import GeminiCfg
from pathlib import Path

from ..containment import seatbelt_available, seatbelt_profile, session_settings
from .base import AgentRequest, AgentResult, run_process

_QUOTA = re.compile(r"quota|rate.?limit|resource.?exhausted|\b429\b|too many requests", re.I)


class AntigravityAgent:
    name = "gemini"

    def __init__(self, cfg: GeminiCfg):
        self.cfg = cfg
        self._settings: dict[str, str] = {}

    def settings_json(self, cwd) -> str:
        key = str(cwd)
        if key not in self._settings:
            self._settings[key] = json.dumps(session_settings(cwd))
        return self._settings[key]

    def profile_path(self, cwd: Path) -> Path:
        """Write the sandbox profile next to the worktree (the run folder), where agy can't change it."""
        path = Path(cwd).resolve().parent / "agy-sandbox.sb"
        path.write_text(seatbelt_profile(Path(cwd), self.cfg.extra_writable))
        return path

    def build_cmd(self, req: AgentRequest, model: str) -> list[str]:
        walled = self.cfg.contain and seatbelt_available()
        cmd = [
            self.cfg.binary, "-p", req.prompt,
            "--output-format", "json",
            "--model", model,
            "--mode", "plan" if req.read_only else self.cfg.mode,
            "--print-timeout", f"{self.cfg.timeout_s}s",
        ]
        if self.cfg.sandbox and not walled:  # agy's sandbox can't run inside sandbox-exec
            cmd.append("--sandbox")
        if self.cfg.contain:
            cmd += ["--settings", self.settings_json(req.cwd)]
        if req.session_id:
            cmd += ["--conversation", req.session_id]
        if walled:
            cmd = ["sandbox-exec", "-f", str(self.profile_path(req.cwd)), *cmd]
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
