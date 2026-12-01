"""Adapter command construction and output parsing, using fake CLI binaries."""

import json
import os
import stat
from pathlib import Path

from ai_orchestrator.agents.antigravity import AntigravityAgent
from ai_orchestrator.agents.base import AgentRequest
from ai_orchestrator.agents.claude import ClaudeCodeAgent
from ai_orchestrator.config import ClaudeCfg, GeminiCfg


def fake_cli(tmp_path: Path, name: str, script: str) -> str:
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + script)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def test_claude_cmd_is_read_only_and_resumes(tmp_path):
    agent = ClaudeCodeAgent(ClaudeCfg())
    cmd = agent.build_cmd(AgentRequest("audit", "do it", tmp_path, session_id="s1", max_turns=7))
    assert cmd[:3] == ["claude", "-p", "do it"]
    assert "Read,Grep,Glob" in cmd and "--disallowedTools" in cmd
    assert "Edit" in cmd[cmd.index("--disallowedTools") + 1]
    assert cmd[cmd.index("--resume") + 1] == "s1"
    assert cmd[cmd.index("--max-turns") + 1] == "7"


def test_claude_parses_output_and_strips_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-leak")
    out = json.dumps({"subtype": "success", "is_error": False, "result": "OK", "session_id": "abc",
                      "total_cost_usd": 0.08, "usage": {"input_tokens": 8, "output_tokens": 4,
                                                        "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50}})
    # The fake CLI echoes the API key into the result if it is present.
    binary = fake_cli(tmp_path, "claude", f"if [ -n \"$ANTHROPIC_API_KEY\" ]; then echo LEAK; exit 1; fi\necho '{out}'\n")
    res = ClaudeCodeAgent(ClaudeCfg(binary=binary)).run(AgentRequest("plan", "p", tmp_path))
    assert res.ok and res.text == "OK" and res.session_id == "abc"
    assert res.usage["cache_read"] == 100 and res.usage["cache_write"] == 50


def test_claude_max_turns_is_failure(tmp_path):
    out = json.dumps({"subtype": "error_max_turns", "is_error": False, "result": "", "session_id": "abc"})
    binary = fake_cli(tmp_path, "claude", f"echo '{out}'\n")
    res = ClaudeCodeAgent(ClaudeCfg(binary=binary)).run(AgentRequest("plan", "p", tmp_path))
    assert not res.ok and "error_max_turns" in res.error


def test_agy_cmd_and_parse(tmp_path):
    out = json.dumps({"conversation_id": "c1", "status": "SUCCESS", "response": "done",
                      "usage": {"input_tokens": 10, "output_tokens": 2, "thinking_tokens": 1, "cache_read_tokens": 5}})
    binary = fake_cli(tmp_path, "agy", f"echo '{out}'\n")
    agent = AntigravityAgent(GeminiCfg(binary=binary))
    cmd = agent.build_cmd(AgentRequest("implement", "p", tmp_path, session_id="c0"), "gemini-4-hydrogen-high")
    assert ("--sandbox" in cmd or cmd[0] == "sandbox-exec") and cmd[cmd.index("--mode") + 1] == "accept-edits"
    assert cmd[cmd.index("--conversation") + 1] == "c0"
    res = agent.run(AgentRequest("implement", "p", tmp_path))
    assert res.ok and res.session_id == "c1" and res.usage["cache_read"] == 5


def test_agy_falls_back_on_quota_error(tmp_path):
    ok = json.dumps({"conversation_id": "c2", "status": "SUCCESS", "response": "done", "usage": {}})
    script = (
        'for a in "$@"; do if [ "$a" = "gemini-4-hydrogen-high" ]; then echo "429 RESOURCE_EXHAUSTED quota" >&2; exit 1; fi; done\n'
        f"echo '{ok}'\n"
    )
    binary = fake_cli(tmp_path, "agy", script)
    res = AntigravityAgent(GeminiCfg(binary=binary)).run(AgentRequest("implement", "p", tmp_path))
    assert res.ok and res.model == "gemini-3.8-flash-high"
    assert res.usage["fell_back_from"] == "gemini-4-hydrogen-high"


def test_agy_no_fallback_on_other_errors(tmp_path):
    binary = fake_cli(tmp_path, "agy", 'echo "something else broke" >&2; exit 1\n')
    res = AntigravityAgent(GeminiCfg(binary=binary)).run(AgentRequest("implement", "p", tmp_path))
    assert not res.ok and res.model == "gemini-4-hydrogen-high"


def test_claude_writer_only_when_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr("ai_orchestrator.agents.claude.seatbelt_available", lambda: True)
    wt = tmp_path / "run" / "worktree"
    wt.mkdir(parents=True)
    ro = ClaudeCodeAgent(ClaudeCfg()).build_cmd(AgentRequest("implement", "p", wt, read_only=False))
    assert ro[0] == "claude" and "Read,Grep,Glob" in ro, "a normal Claude agent never gets write tools"
    w = ClaudeCodeAgent(ClaudeCfg(), can_write=True).build_cmd(AgentRequest("implement", "p", wt, read_only=False))
    assert w[:2] == ["sandbox-exec", "-f"] and "Bash" in w[w.index("--allowedTools") + 1]
    assert w[w.index("--permission-mode") + 1] == "acceptEdits"
    prof = (tmp_path / "run" / "claude-sandbox.sb").read_text()
    assert "\\.claude" in prof and str(wt.resolve()) in prof
    audit = ClaudeCodeAgent(ClaudeCfg(), can_write=True).build_cmd(AgentRequest("audit", "p", wt, read_only=True))
    assert audit[0] == "claude" and "Read,Grep,Glob" in audit


def test_claude_model_is_pinned_by_default(tmp_path):
    cmd = ClaudeCodeAgent(ClaudeCfg()).build_cmd(AgentRequest("plan", "p", tmp_path))
    assert cmd[cmd.index("--model") + 1] == "claude-opus-5-5"
    unpinned = ClaudeCodeAgent(ClaudeCfg(model=None)).build_cmd(AgentRequest("plan", "p", tmp_path))
    assert "--model" not in unpinned


def test_web_research_only_for_research_roles(tmp_path):
    agent = ClaudeCodeAgent(ClaudeCfg())
    allowed = lambda c: c[c.index("--allowedTools") + 1].split(",")  # noqa: E731
    denied = lambda c: c[c.index("--disallowedTools") + 1].split(",")  # noqa: E731
    plan = agent.build_cmd(AgentRequest("plan", "p", tmp_path, read_only=True))
    assert {"WebSearch", "WebFetch"} <= set(allowed(plan)) and "WebFetch" not in denied(plan)
    assert {"Edit", "Write", "Bash"} <= set(denied(plan)), "research never adds write or shell tools"
    audit = agent.build_cmd(AgentRequest("audit", "p", tmp_path, read_only=True))
    assert "WebFetch" not in allowed(audit) and "WebFetch" in denied(audit)
    off = ClaudeCodeAgent(ClaudeCfg(web_research=False)).build_cmd(AgentRequest("plan", "p", tmp_path, read_only=True))
    assert "WebFetch" not in allowed(off) and "WebFetch" in denied(off)
