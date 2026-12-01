"""Large runs pause after the plan until the user approves, optionally with answers."""

from pathlib import Path

import pytest

from ai_orchestrator.agents.mock import MOCK_FILE, MOCK_PLAN, mock_claude, mock_gemini
from ai_orchestrator.cli import main
from ai_orchestrator.orchestrator import Orchestrator
from ai_orchestrator.state import Status

quiet = lambda *_: None  # noqa: E731


@pytest.fixture
def paused(cfg, repo):
    cfg.plan_approval = "always"
    claude, gemini = mock_claude(), mock_gemini()
    state = Orchestrator(cfg, claude, gemini, log=quiet).run(repo, "Create the mock file", "large")
    return cfg, state, claude, gemini


def test_large_run_pauses_after_plan(paused):
    _, state, claude, gemini = paused
    assert state.status is Status.AWAITING_APPROVAL
    assert [c.role for c in state.calls] == ["plan"]
    assert not gemini.requests, "nothing is implemented before approval"
    assert (Path(state.run_dir) / "FEATURE_PLAN.md").exists()
    assert "waiting for your review" in (Path(state.run_dir) / "FINAL_REPORT.md").read_text()


def test_approve_without_answers_continues(paused):
    cfg, state, claude, gemini = paused
    done = Orchestrator(cfg, claude, gemini, log=quiet).approve(Path(state.run_dir) / "state.json")
    assert done.status is Status.SUCCEEDED
    assert [c.role for c in done.calls] == ["plan", "implement", "audit"]
    assert (Path(done.worktree) / MOCK_FILE).exists()


def test_approve_with_answers_revises_plan_in_planner_session(paused):
    cfg, state, claude, gemini = paused
    done = Orchestrator(cfg, claude, gemini, log=quiet).approve(Path(state.run_dir) / "state.json", "1: use option B")
    assert done.status is Status.SUCCEEDED
    assert [c.role for c in done.calls] == ["plan", "plan_answers", "implement", "audit"]
    req = next(r for r in claude.requests if r.role == "plan_answers")
    assert req.session_id == state.calls[0].session_id and req.read_only
    assert "1: use option B" in req.prompt and done.answers == "1: use option B"


def test_edited_plan_is_used(paused):
    cfg, state, claude, gemini = paused
    plan_file = Path(state.run_dir) / "FEATURE_PLAN.md"
    plan_file.write_text(plan_file.read_text().replace("## Approach", "## Approach\nUSER EDIT"))
    Orchestrator(cfg, claude, gemini, log=quiet).approve(Path(state.run_dir) / "state.json")
    assert "USER EDIT" in gemini.requests[0].prompt


def test_broken_plan_edit_halts(paused):
    cfg, state, claude, gemini = paused
    (Path(state.run_dir) / "FEATURE_PLAN.md").write_text("not a plan")
    done = Orchestrator(cfg, claude, gemini, log=quiet).approve(Path(state.run_dir) / "state.json")
    assert done.status is Status.HALTED and "no longer parses" in done.halt_reason
    assert not gemini.requests


def test_cannot_approve_twice(paused):
    cfg, state, claude, gemini = paused
    Orchestrator(cfg, claude, gemini, log=quiet).approve(Path(state.run_dir) / "state.json")
    with pytest.raises(ValueError, match="not awaiting approval"):
        Orchestrator(cfg, claude, gemini, log=quiet).approve(Path(state.run_dir) / "state.json")


def test_small_runs_never_pause(cfg, repo):
    cfg.plan_approval = "always"
    state = Orchestrator(cfg, mock_claude(), mock_gemini(), log=quiet).run(repo, "t", "small")
    assert state.status is Status.SUCCEEDED


def test_cli_approve(cfg, repo, tmp_path, capsys):
    conf = tmp_path / "conf.yaml"
    conf.write_text(f"runs_root: {cfg.runs_root}\nverification:\n  - name: mockfile\n    run: test -f {MOCK_FILE}\n")
    args = ["--repo", str(repo), "--config", str(conf)]
    assert main(args + ["run", "Create the mock file", "--mock", "--size", "large"]) == 0
    assert "ai-work approve" in capsys.readouterr().out
    assert main(args + ["approve", "--mock", "--answers", "1: yes"]) == 0
    assert "succeeded" in capsys.readouterr().out
    assert main(args + ["approve", "--mock"]) == 1, "nothing left to approve"
