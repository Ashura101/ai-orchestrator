"""Containment of agy writes (see containment.py). The live escape tests were run by hand in M3."""

import json
import subprocess
from pathlib import Path

from ai_orchestrator import containment
from ai_orchestrator.agents.antigravity import AntigravityAgent
from ai_orchestrator.agents.base import AgentRequest
from ai_orchestrator.agents.mock import MOCK_FILE, mock_gemini
from ai_orchestrator.config import GeminiCfg
from ai_orchestrator.orchestrator import Orchestrator
from ai_orchestrator.state import Status


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    wt = root / "runs" / "r1" / "worktree"
    wt.mkdir(parents=True)
    (root / "repo").mkdir()
    (root / "dotfile").write_text("x")
    (root / "runs" / "r0").mkdir()
    (root / "runs" / "r1" / "state.json").write_text("{}")
    (root / "link").symlink_to(root / "repo")
    return wt


def test_deny_rules_cover_everything_beside_the_path_but_not_the_worktree(tmp_path):
    wt = _tree(tmp_path)
    root = (tmp_path / "root").resolve()
    rules = containment.write_deny_rules(wt)
    for expected in (f"write_file({root}/repo/)", f"write_file({root}/dotfile)", f"write_file({root}/runs/r0/)",
                     f"write_file({root}/runs/r1/state.json)", f"write_file({root}/link/)"):
        assert expected in rules
    wt_r = str(wt.resolve())
    assert not any(r[len("write_file("):].rstrip(")/") in (wt_r, *map(str, wt.resolve().parents)) for r in rules)


def test_session_settings_keep_user_rules(tmp_path):
    wt = _tree(tmp_path)
    user = tmp_path / "settings.json"
    user.write_text(json.dumps({"permissions": {"allow": ["command(ls)"], "deny": ["command(rm)"]}}))
    s = containment.session_settings(wt, user_settings=user)
    assert s["allowNonWorkspaceAccess"] is False
    assert s["permissions"]["allow"] == ["command(ls)"]
    assert "command(rm)" in s["permissions"]["deny"]
    assert any(r.endswith("/repo/)") for r in s["permissions"]["deny"])


def test_seatbelt_profile_denies_home_and_allows_worktree_and_git_metadata(tmp_path):
    repo = tmp_path / "home" / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
                   cwd=repo, check=True)
    wt = tmp_path / "home" / "runs" / "wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "b", str(wt)], cwd=repo, check=True)
    home = (tmp_path / "home").resolve()
    prof = containment.seatbelt_profile(wt, ["~/cache-x"], home=home)
    assert f'(deny file-write* (subpath "{home}"))' in prof
    assert f'(subpath "{wt.resolve()}")' in prof
    assert f'(subpath "{repo.resolve()}/.git/worktrees/wt")' in prof
    assert f'(literal "{home}/.gemini/antigravity-cli/settings.json")' in prof
    # Seatbelt: later rules win, so the settings deny must come after the ~/.gemini allow.
    assert prof.index("allow file-write*") < prof.index("literal")


def test_agy_cmd_walled_on_macos(tmp_path, monkeypatch):
    wt = _tree(tmp_path)
    monkeypatch.setattr("ai_orchestrator.agents.antigravity.seatbelt_available", lambda: True)
    cmd = AntigravityAgent(GeminiCfg()).build_cmd(AgentRequest(role="implement", prompt="p", cwd=wt), "m")
    assert cmd[:2] == ["sandbox-exec", "-f"] and Path(cmd[2]) == wt.resolve().parent / "agy-sandbox.sb"
    assert "--sandbox" not in cmd, "agy's sandbox can't nest inside sandbox-exec"
    assert "--settings" in cmd


def test_agy_cmd_falls_back_to_agy_sandbox(tmp_path, monkeypatch):
    wt = _tree(tmp_path)
    monkeypatch.setattr("ai_orchestrator.agents.antigravity.seatbelt_available", lambda: False)
    cmd = AntigravityAgent(GeminiCfg()).build_cmd(AgentRequest(role="implement", prompt="p", cwd=wt), "m")
    assert cmd[0] == "agy" and "--sandbox" in cmd and "--settings" in cmd


def test_agy_cmd_uncontained_when_disabled(tmp_path, monkeypatch):
    wt = _tree(tmp_path)
    monkeypatch.setattr("ai_orchestrator.agents.antigravity.seatbelt_available", lambda: True)
    cmd = AntigravityAgent(GeminiCfg(contain=False)).build_cmd(AgentRequest(role="implement", prompt="p", cwd=wt), "m")
    assert cmd[0] == "agy" and "--settings" not in cmd


def test_repo_change_during_gemini_call_is_reported(cfg, repo):
    def escape(req):
        (req.cwd / MOCK_FILE).write_text("x\n")
        (repo / "ESCAPED.txt").write_text("x\n")

    from ai_orchestrator.agents.mock import mock_claude

    state = Orchestrator(cfg, mock_claude(), mock_gemini(escape), log=lambda *_: None).run(repo, "t", "large")
    assert state.status is Status.SUCCEEDED
    assert len(state.warnings) == 1 and "changed during Gemini call" in state.warnings[0]
    assert "Warning:" in (Path(state.run_dir) / "FINAL_REPORT.md").read_text()
