"""End-to-end runs with mock agents against a throwaway git repo."""

import json
import subprocess
from pathlib import Path

from ai_orchestrator.agents.mock import MOCK_FILE, mock_audit, mock_claude, mock_gemini
from ai_orchestrator.cli import main
from ai_orchestrator.orchestrator import Orchestrator
from ai_orchestrator.state import RunState, Status

quiet = lambda *_: None  # noqa: E731


def run(cfg, repo, claude=None, gemini=None, size="large"):
    claude = claude or mock_claude()
    gemini = gemini or mock_gemini()
    state = Orchestrator(cfg, claude, gemini, log=quiet).run(repo, "Create the mock file", size)
    return state, claude, gemini


def test_happy_path_large(cfg, repo):
    state, claude, gemini = run(cfg, repo)
    run_dir = Path(state.run_dir)
    assert state.status is Status.SUCCEEDED
    assert [c.role for c in state.calls] == ["plan", "implement", "audit"]
    assert (Path(state.worktree) / MOCK_FILE).exists()
    assert not (repo / MOCK_FILE).exists(), "the user's repo must not be touched"
    for name in ("FEATURE_PLAN.md", "AUDIT_REPORT.md", "FINAL_REPORT.md", "state.json", "events.jsonl"):
        assert (run_dir / name).exists(), name
    assert "Succeeded" in (run_dir / "FINAL_REPORT.md").read_text()
    assert (run_dir / "checks" / "final-mockfile.log").read_text().startswith("$ test -f")
    events = [json.loads(line)["event"] for line in (run_dir / "events.jsonl").read_text().splitlines()]
    assert events[0] == "run_started" and events[-1] == "run_finished"
    assert RunState.load(run_dir / "state.json").status is Status.SUCCEEDED


def test_claude_requests_are_read_only(cfg, repo):
    _, claude, _ = run(cfg, repo)
    assert all(r.read_only for r in claude.requests)


def test_small_task_skips_claude(cfg, repo):
    state, claude, _ = run(cfg, repo, size="small")
    assert state.status is Status.SUCCEEDED
    assert claude.requests == []


def test_out_of_scope_change_halts(cfg, repo):
    def write_extra(req):
        (req.cwd / MOCK_FILE).write_text("x\n")
        (req.cwd / "UNPLANNED.txt").write_text("x\n")

    state, _, _ = run(cfg, repo, gemini=mock_gemini(write_extra))
    assert state.status is Status.HALTED
    assert "outside the plan" in state.halt_reason
    assert "UNPLANNED.txt" in state.halt_reason


def test_stuck_fix_loop_escalates_then_halts(cfg, repo):
    # Gemini never fixes anything: attempt 2 has the same failures as attempt 1, so it escalates
    # without spending attempt 3, then the guided fix also does nothing and the run halts.
    state, claude, gemini = run(cfg, repo, gemini=mock_gemini(lambda req: None))
    assert state.status is Status.HALTED
    assert "after Claude's diagnosis" in state.halt_reason
    assert [r.role for r in gemini.requests] == ["implement", "fix", "guided_fix"]
    assert gemini.requests[1].session_id == "mock-gemini-1", "fixes must resume the implementer's session"
    assert "Create AI_WORK_MOCK.md" in gemini.requests[2].prompt
    debug = [r for r in claude.requests if r.role == "debug"]
    assert len(debug) == 1 and debug[0].read_only
    assert "same failures" in debug[0].prompt
    assert (Path(state.run_dir) / "DEBUG_batch-b1.md").exists()
    assert state.batches["b1"] == "failed"


def test_guided_fix_succeeds(cfg, repo):
    def only_when_guided(req):
        if req.role == "guided_fix":
            (req.cwd / MOCK_FILE).write_text("mock\n")

    state, _, gemini = run(cfg, repo, gemini=mock_gemini(only_when_guided))
    assert state.status is Status.SUCCEEDED, state.halt_reason
    assert [r.role for r in gemini.requests] == ["implement", "fix", "guided_fix"]


def test_escalation_when_attempts_run_out_with_changing_failures(cfg, repo):
    cfg.verification[0].run = f"test -f {MOCK_FILE} || (cat attempt.txt; exit 1)"
    counter = iter(range(100))

    def different_failure_each_time(req):
        if req.role != "guided_fix":
            (req.cwd / "attempt.txt").write_text(f"failure flavour {'abcdef'[next(counter)]}\n")
        else:
            (req.cwd / MOCK_FILE).write_text("mock\n")

    cfg.ignore_changes = ["attempt.txt"]
    state, _, gemini = run(cfg, repo, gemini=mock_gemini(different_failure_each_time))
    assert state.status is Status.SUCCEEDED, state.halt_reason
    assert [r.role for r in gemini.requests] == ["implement", "fix", "fix", "guided_fix"]


def test_diagnosis_plan_problem_halts(cfg, repo):
    from ai_orchestrator.agents.mock import mock_diagnosis

    claude = mock_claude(diagnosis=mock_diagnosis("plan_problem", "The plan names a file that cannot exist."))
    state, _, gemini = run(cfg, repo, claude=claude, gemini=mock_gemini(lambda req: None))
    assert state.status is Status.HALTED
    assert "problem in the plan" in state.halt_reason
    assert [r.role for r in gemini.requests] == ["implement", "fix"]


def test_diagnosis_unrelated_halts(cfg, repo):
    from ai_orchestrator.agents.mock import mock_diagnosis

    claude = mock_claude(diagnosis=mock_diagnosis("unrelated", "This test already fails at HEAD."))
    state, _, _ = run(cfg, repo, claude=claude, gemini=mock_gemini(lambda req: None))
    assert state.status is Status.HALTED and "unrelated" in state.halt_reason


def test_escalation_disabled_halts_when_stuck(cfg, repo):
    cfg.budgets.debug_escalation = False
    state, claude, gemini = run(cfg, repo, gemini=mock_gemini(lambda req: None))
    assert state.status is Status.HALTED and "same failures" in state.halt_reason
    assert [r.role for r in gemini.requests] == ["implement", "fix"]
    assert not any(r.role == "debug" for r in claude.requests)


def test_fix_succeeds_on_second_attempt(cfg, repo):
    def second_time(req):
        if req.role == "fix":
            (req.cwd / MOCK_FILE).write_text("fixed\n")

    state, _, gemini = run(cfg, repo, gemini=mock_gemini(second_time))
    assert state.status is Status.SUCCEEDED
    assert [r.role for r in gemini.requests] == ["implement", "fix"]


def test_confirmed_high_and_medium_are_remediated_low_is_not(cfg, repo):
    audit = mock_audit([
        {"id": "F1", "severity": "high", "location": "AI_WORK_MOCK.md:1", "issue": "bad",
         "failure_scenario": "breaks", "remediation": "fix it"},
        {"id": "F2", "severity": "medium", "location": "AI_WORK_MOCK.md:1", "issue": "meh",
         "failure_scenario": "rare", "remediation": "later"},
        {"id": "F3", "severity": "low", "location": "AI_WORK_MOCK.md:1", "issue": "nit",
         "failure_scenario": "cosmetic", "remediation": "whenever"},
    ])
    state, claude, gemini = run(cfg, repo, claude=mock_claude(audit=audit))
    assert state.status is Status.SUCCEEDED
    assert [c.role for c in state.calls] == ["plan", "implement", "audit", "audit_verify", "remediate", "audit_confirm"]
    assert [r.role for r in gemini.requests] == ["implement", "remediate"]
    sent = gemini.requests[1].prompt
    assert "[b1-F1]" in sent and "[b1-F2]" in sent and "[b1-F3]" not in sent
    assert state.remediated == ["b1-F1", "b1-F2"]
    assert {r.id: r.status for r in state.finding_log} == {"b1-F1": "fixed", "b1-F2": "fixed", "b1-F3": "not_sent"}
    sessions = {c.role: c.session_id for c in state.calls if c.agent == "claude"}
    assert claude.requests[-1].session_id == sessions["audit"], "verify and confirm run in the audit's session"
    assert "| b1-F1 | high |" in (Path(state.run_dir) / "FINAL_REPORT.md").read_text()


def test_plan_conflict_halts(cfg, repo):
    gemini = mock_gemini()
    gemini.handler = lambda req: "PLAN_CONFLICT: the file the plan names does not exist"
    state, _, _ = run(cfg, repo, gemini=gemini)
    assert state.status is Status.HALTED
    assert "plan conflict" in state.halt_reason


def test_invalid_plan_gets_one_revision(cfg, repo):
    from ai_orchestrator.agents.mock import MOCK_PLAN

    answers = iter(["not a plan", MOCK_PLAN])
    claude = mock_claude()
    claude.handler = lambda req: next(answers) if req.role.startswith("plan") else mock_audit()
    state, _, _ = run(cfg, repo, claude=claude)
    assert state.status is Status.SUCCEEDED
    assert [r.role for r in claude.requests] == ["plan", "plan_revision", "audit"]


def test_claude_budget_halts(cfg, repo):
    cfg.budgets.max_claude_calls = 1
    state, _, _ = run(cfg, repo)
    assert state.status is Status.HALTED
    assert "budget" in state.halt_reason


def test_no_checks_configured_is_unverified(cfg, repo):
    cfg.verification = []
    state, _, _ = run(cfg, repo)
    assert state.status is Status.UNVERIFIED


def test_dirty_user_changes_preserved(cfg, repo):
    (repo / "README.md").write_text("user edit in progress\n")
    state, _, _ = run(cfg, repo)
    assert (repo / "README.md").read_text() == "user edit in progress\n"
    assert state.dirty_files == ["README.md"]
    assert (Path(state.worktree) / "README.md").read_text() == "# test repo\n"


def test_cli_mock_run_status_list(cfg, repo, tmp_path, capsys):
    conf = tmp_path / "conf.yaml"
    conf.write_text(f"runs_root: {cfg.runs_root}\nplan_approval: never\nverification:\n  - name: mockfile\n    run: test -f {MOCK_FILE}\n")
    assert main(["--repo", str(repo), "--config", str(conf), "run", "Create the mock file", "--mock"]) == 0
    assert main(["--repo", str(repo), "--config", str(conf), "status"]) == 0
    assert "succeeded" in capsys.readouterr().out
    assert main(["--repo", str(repo), "--config", str(conf), "list"]) == 0


def test_setup_symlink_is_not_a_change(cfg, repo):
    (repo / ".gitignore").write_text("node_modules/\n")
    (repo / "node_modules").mkdir()
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "ignore"],
                   cwd=repo, check=True)
    cfg.setup = ['ln -s "$AI_WORK_REPO/node_modules" node_modules']
    cfg.ignore_changes = ["node_modules"]
    state, _, _ = run(cfg, repo)
    assert (Path(state.worktree) / "node_modules").is_symlink()
    assert state.status is Status.SUCCEEDED, state.halt_reason


def test_worktree_branch_created(cfg, repo):
    state, _, _ = run(cfg, repo)
    branches = subprocess.run(["git", "branch", "--list", state.branch], cwd=repo, capture_output=True, text=True).stdout
    assert state.branch in branches


def test_resumed_claude_cost_is_per_call(cfg, repo):
    """Claude reports cumulative session cost; a resume must record only its own share."""
    from ai_orchestrator.agents.mock import MOCK_PLAN, MockAgent

    answers = iter([("not a plan", 1.0), (MOCK_PLAN, 1.25)])

    class SessionClaude(MockAgent):
        def run(self, req):
            res = super().run(req)
            if req.role.startswith("plan"):
                res.text, cost = next(answers)
                res.session_id = "s1"
            else:
                res.text, cost, res.session_id = mock_audit(), 0.5, "s2"
            res.usage = {"input": 1, "output": 1, "cost_usd": cost}
            return res

    cfg.claude.audit_session = "fresh"  # the audit gets its own session (s2) here
    state, _, _ = run(cfg, repo, claude=SessionClaude("claude", lambda req: ""))
    assert state.status is Status.SUCCEEDED
    assert [c.usage["cost_usd"] for c in state.calls if c.agent == "claude"] == [1.0, 0.25, 0.5]
    assert "~$1.75 API-equivalent" in (Path(state.run_dir) / "FINAL_REPORT.md").read_text()


def test_solo_baseline_uses_one_agent_without_plan_scope_or_escalation(cfg, repo):
    def write_many(req):
        (req.cwd / MOCK_FILE).write_text("x\n")
        for i in range(10):  # more files than small_max_files: solo has no scope limits
            (req.cwd / f"extra{i}.txt").write_text("x\n")

    state, claude, gemini = run(cfg, repo, gemini=mock_gemini(write_many), size="solo")
    assert state.status is Status.SUCCEEDED, state.halt_reason
    assert claude.requests == []
    assert [r.role for r in gemini.requests] == ["implement"]
    assert "only engineer" in gemini.requests[0].prompt and not gemini.requests[0].read_only


def test_solo_stuck_halts_without_escalation(cfg, repo):
    state, claude, gemini = run(cfg, repo, gemini=mock_gemini(lambda req: None), size="solo")
    assert state.status is Status.HALTED and claude.requests == []
    assert [r.role for r in gemini.requests] == ["implement", "fix"]


def test_base_option_branches_from_given_commit(cfg, repo):
    first = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (repo / "LATER.txt").write_text("x\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "later"], cwd=repo, check=True)
    state = Orchestrator(cfg, mock_claude(), mock_gemini(), log=quiet).run(repo, "t", "large", base=first)
    assert state.base_sha == first
    assert not (Path(state.worktree) / "LATER.txt").exists()
    assert state.status is Status.SUCCEEDED


def test_audit_can_use_fresh_session(cfg, repo):
    cfg.claude.audit_session = "fresh"
    _, claude, _ = run(cfg, repo)
    audit = next(r for r in claude.requests if r.role == "audit")
    assert audit.session_id is None
    assert "independent code reviewer" in audit.prompt and "Plan the implementation" in audit.prompt


def test_audit_resumes_plan_session_by_default(cfg, repo):
    state, claude, _ = run(cfg, repo)
    assert state.status is Status.SUCCEEDED
    plan_session = next(c.session_id for c in state.calls if c.role == "plan")
    audit = next(r for r in claude.requests if r.role == "audit")
    assert audit.session_id == plan_session and audit.read_only
    assert "Change of role" in audit.prompt and "Plan the implementation" not in audit.prompt
    assert "Diff against the base commit" in audit.prompt


def test_stale_plan_session_audits_fresh(cfg, repo):
    cfg.claude.audit_resume_max_age_s = -1
    _, claude, _ = run(cfg, repo)
    audit = next(r for r in claude.requests if r.role == "audit")
    assert audit.session_id is None and "independent code reviewer" in audit.prompt


def test_cli_default_size_comes_from_config(cfg, repo, tmp_path, capsys):
    conf = tmp_path / "conf.yaml"
    base = f"runs_root: {cfg.runs_root}\nplan_approval: never\nverification:\n  - name: mockfile\n    run: test -f {MOCK_FILE}\n"
    conf.write_text(base)
    assert main(["--repo", str(repo), "--config", str(conf), "run", "Create the mock file", "--mock"]) == 0
    assert "(small)" in capsys.readouterr().out, "Gemini-only is the default mode"
    conf.write_text(base + "default_size: large\n")
    assert main(["--repo", str(repo), "--config", str(conf), "run", "Create the mock file", "--mock"]) == 0
    assert "(large)" in capsys.readouterr().out
    assert main(["--repo", str(repo), "--config", str(conf), "run", "Create the mock file", "--mock", "--size", "small"]) == 0
    assert "(small)" in capsys.readouterr().out, "--size overrides the config"


def test_resumed_audit_cost_is_its_own_share(cfg, repo):
    """With the default resume, the audit's reported cost includes the plan's; record only the difference."""
    from ai_orchestrator.agents.mock import MOCK_PLAN, MockAgent

    class SessionClaude(MockAgent):
        def run(self, req):
            res = super().run(req)
            res.session_id = "s1"
            res.text, cost = (MOCK_PLAN, 0.65) if req.role == "plan" else (mock_audit(), 0.90)
            res.usage = {"input": 1, "output": 1, "cost_usd": cost}
            return res

    state, claude, _ = run(cfg, repo, claude=SessionClaude("claude", lambda req: ""))
    assert claude.requests[-1].session_id == "s1"
    assert [c.usage["cost_usd"] for c in state.calls if c.agent == "claude"] == [0.65, 0.25]
