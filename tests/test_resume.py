"""Resuming a halted run, the machine-load wait before checks, and re-checking 'unrelated' failures."""

from pathlib import Path

from ai_orchestrator.agents.mock import MOCK_FILE, mock_claude, mock_diagnosis, mock_gemini
from ai_orchestrator.cli import main
from ai_orchestrator.config import VerifyCmd
from ai_orchestrator.orchestrator import Orchestrator
from ai_orchestrator.state import Status

quiet = lambda *_: None  # noqa: E731


def flaky_check(cfg, tmp_path, fail_times):
    """A required check that fails the first `fail_times` runs, then passes (an environment problem)."""
    counter = tmp_path / "count"
    counter.write_text("0")
    cfg.verification = [VerifyCmd(name="flaky", run=(
        f"n=$(cat {counter}); echo $((n+1)) > {counter}; test -f {MOCK_FILE} && [ $n -ge {fail_times} ] "
        "|| { echo 'Timeout - Async callback was not invoked within the 5000 ms timeout'; exit 1; }"))]


def test_resume_reverifies_the_halted_batch_without_reimplementing(cfg, repo, tmp_path):
    cfg.budgets.debug_escalation = False
    flaky_check(cfg, tmp_path, fail_times=2)  # attempts 1-2 fail (same failure: stuck), then it passes
    claude, gemini = mock_claude(), mock_gemini()
    state = Orchestrator(cfg, claude, gemini, log=quiet).run(repo, "Create the mock file", "large")
    assert state.status is Status.HALTED and state.batches == {"b1": "failed"}
    n_gemini = len(gemini.requests)
    state = Orchestrator(cfg, claude, gemini, log=quiet).resume(Path(state.run_dir) / "state.json")
    assert state.status is Status.SUCCEEDED and state.batches == {"b1": "done"}
    assert [r.role for r in gemini.requests[n_gemini:]] == [], "no new implementation: the code was already there"
    assert state.reviews == ["b1"], "the resumed batch is still reviewed"


def test_resume_refuses_runs_that_are_not_halted(cfg, repo):
    claude, gemini = mock_claude(), mock_gemini()
    state = Orchestrator(cfg, claude, gemini, log=quiet).run(repo, "Create the mock file", "large")
    try:
        Orchestrator(cfg, claude, gemini, log=quiet).resume(Path(state.run_dir) / "state.json")
    except ValueError as e:
        assert "not halted" in str(e)
    else:
        raise AssertionError("resume should refuse a succeeded run")


def test_unrelated_diagnosis_rechecks_once_and_continues(cfg, repo, tmp_path):
    flaky_check(cfg, tmp_path, fail_times=2)  # fails twice (stuck), passes on the recheck
    claude = mock_claude(diagnosis=mock_diagnosis("unrelated", "jest timeouts from an overloaded machine"))
    state = Orchestrator(cfg, claude, mock_gemini(), log=quiet).run(repo, "Create the mock file", "large")
    assert state.status is Status.SUCCEEDED
    assert "guided_fix" not in [c.role for c in state.calls]


def test_checks_wait_while_the_machine_is_overloaded(cfg, repo):
    cfg.check_load_limit = 1.0
    orch = Orchestrator(cfg, mock_claude(), mock_gemini(), log=quiet)
    loads, slept = iter([999.0, 999.0, 999.0, 0.1, 0.1, 0.1]), []
    orch._loadavg = lambda: next(loads)
    orch._sleep = slept.append
    state = orch.run(repo, "Create the mock file", "small")
    assert state.status is Status.SUCCEEDED and slept == [30, 30]
    assert not state.warnings


def test_checks_run_anyway_after_the_wait_limit_with_a_warning(cfg, repo):
    cfg.check_load_limit, cfg.check_load_wait_s = 1.0, -1
    orch = Orchestrator(cfg, mock_claude(), mock_gemini(), log=quiet)
    orch._loadavg = lambda: 999.0
    orch._sleep = lambda s: None
    state = orch.run(repo, "Create the mock file", "small")
    assert state.status is Status.SUCCEEDED
    assert any("overloaded machine" in w for w in state.warnings)


def test_cli_resume(cfg, repo, tmp_path, capsys):
    counter = tmp_path / "count"
    counter.write_text("0")
    check = f"n=$(cat {counter}); echo $((n+1)) > {counter}; test -f {MOCK_FILE} && [ $n -ge 3 ]"
    conf = tmp_path / "conf.yaml"
    conf.write_text(f"runs_root: {cfg.runs_root}\nplan_approval: never\ncheck_load_limit: 0\n"
                    f"budgets:\n  debug_escalation: false\nverification:\n  - name: flaky\n    run: \"{check}\"\n")
    args = ["--repo", str(repo), "--config", str(conf)]
    assert main(args + ["run", "Create the mock file", "--mock", "--size", "large"]) == 1
    assert main(args + ["resume", "--mock"]) == 0
    assert "resuming batch b1" in capsys.readouterr().out
    assert main(args + ["resume", "--mock"]) == 1, "nothing left to resume"
