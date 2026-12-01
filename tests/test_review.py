"""Per-batch review: audit each batch's own diff, verify findings, remediate, confirm fixes."""

import json
from pathlib import Path

from ai_orchestrator.agents.mock import MOCK_FILE, MockAgent, mock_audit, mock_gemini
from ai_orchestrator.orchestrator import Orchestrator
from ai_orchestrator.state import Status

quiet = lambda *_: None  # noqa: E731

TWO_BATCHES = f"""---
objective: two batches
files: [{MOCK_FILE}, second.md]
batches:
  - id: b1
    goal: first file
    files: [{MOCK_FILE}]
  - id: b2
    goal: second file
    files: [second.md]
acceptance_criteria: [both exist]
---

## Approach

Two batches, so the review of each one can be checked against only its own diff. The first batch writes
the mock file; the second writes a second file. Nothing else changes.
"""


def finding(i, sev="high"):
    return {"id": i, "severity": sev, "location": "x:1", "issue": f"issue {i}", "failure_scenario": "s", "remediation": "r"}


class ScriptedClaude(MockAgent):
    """Claude whose audit / verify / confirm replies are queued per role."""

    def __init__(self, plan=TWO_BATCHES, **queues):
        self.queues = {k: list(v) for k, v in queues.items()}
        self.plan = plan
        super().__init__("claude", self._reply)

    def _reply(self, req):
        for role in ("audit_verify", "audit_confirm", "audit"):
            if req.role == role:
                q = self.queues.get(role) or []
                return q.pop(0) if q else (mock_audit() if role == "audit" else "{}")
        return self.plan


def write_both(req):
    (req.cwd / MOCK_FILE).write_text("mock\n")
    if "Your assignment now: batch b2" in req.prompt:
        (req.cwd / "second.md").write_text("two\n")


def run(cfg, claude, gemini=None):
    gemini = gemini or mock_gemini(write_both)
    return Orchestrator(cfg, claude, gemini, log=quiet).run(cfg_repo[0], "Make two files", "large"), claude, gemini


cfg_repo: list = []


def setup(cfg, repo):
    cfg_repo[:] = [repo]
    return cfg


def test_each_batch_is_reviewed_with_only_its_own_diff(cfg, repo):
    setup(cfg, repo)
    state, claude, _ = run(cfg, ScriptedClaude())
    assert state.status is Status.SUCCEEDED
    audits = [r for r in claude.requests if r.role == "audit"]
    assert len(audits) == 2 and state.reviews == ["b1", "b2"]
    assert MOCK_FILE in audits[0].prompt and "second.md" not in audits[0].prompt.split("Diff against")[1]
    assert "second.md" in audits[1].prompt.split("Diff against")[1]
    assert f"+++ b/{MOCK_FILE}" not in audits[1].prompt, "batch 2's diff excludes batch 1's changes"
    assert "Review scope: batch b2 of 2" in audits[1].prompt
    plan_session = state.calls[0].session_id
    assert audits[0].session_id == plan_session, "the first review resumes the planner"
    assert audits[1].session_id == state.calls[2].session_id, "later reviews resume the review session"
    report = json.loads((Path(state.run_dir) / "audit.json").read_text())
    assert [r["review"] for r in report] == ["b1", "b2"]


def test_rejected_finding_is_not_remediated(cfg, repo):
    setup(cfg, repo)
    claude = ScriptedClaude(
        audit=[mock_audit([finding("F1"), finding("F2", "medium")])],
        audit_verify=[json.dumps({"verdicts": [
            {"id": "b1-F1", "verdict": "rejected", "evidence": "library prevents it"},
            {"id": "F2", "verdict": "confirmed", "evidence": "x:1", "severity": "low"}]})],
    )
    state, _, gemini = run(cfg, claude)
    assert state.status is Status.SUCCEEDED
    assert "remediate" not in [r.role for r in gemini.requests]
    log = {r.id: r for r in state.finding_log}
    assert log["b1-F1"].status == "rejected" and log["b1-F1"].verify_evidence == "library prevents it"
    assert log["b1-F2"].severity == "low" and log["b1-F2"].status == "not_sent", "re-graded below the bar"


def test_unfixed_high_gets_a_second_round_then_halts(cfg, repo):
    setup(cfg, repo)
    not_fixed = json.dumps({"checks": [{"id": "b1-F1", "status": "not_fixed", "evidence": "still broken"}]})
    claude = ScriptedClaude(audit=[mock_audit([finding("F1")])], audit_confirm=[not_fixed, not_fixed])
    state, _, gemini = run(cfg, claude)
    assert state.status is Status.HALTED and "b1-F1" in state.halt_reason
    remediations = [r for r in gemini.requests if r.role == "remediate"]
    assert len(remediations) == 2
    assert "Previous attempt did not fix it: still broken" in remediations[1].prompt
    assert state.batches["b1"] == "failed" and "b2" not in [r for r in state.reviews]


def test_unfixed_medium_is_left_open_without_halting(cfg, repo):
    setup(cfg, repo)
    not_fixed = json.dumps({"checks": [{"id": "b1-F1", "status": "not_fixed", "evidence": "nope"}]})
    claude = ScriptedClaude(audit=[mock_audit([finding("F1", "medium")])], audit_confirm=[not_fixed, not_fixed])
    state, _, _ = run(cfg, claude)
    assert state.status is Status.SUCCEEDED
    assert state.finding_log[0].status == "open"
    assert "Still open" in (Path(state.run_dir) / "FINAL_REPORT.md").read_text()


def test_regression_found_while_confirming_is_fixed_next_round(cfg, repo):
    setup(cfg, repo)
    first = json.dumps({"checks": [{"id": "b1-F1", "status": "fixed"}], "new_findings": [finding("N1", "medium")]})
    second = json.dumps({"checks": [{"id": "b1-R1N1", "status": "fixed"}]})
    claude = ScriptedClaude(audit=[mock_audit([finding("F1")])], audit_confirm=[first, second])
    state, _, gemini = run(cfg, claude)
    assert state.status is Status.SUCCEEDED
    assert {r.id: r.status for r in state.finding_log} == {"b1-F1": "fixed", "b1-R1N1": "fixed"}
    assert "[b1-R1N1]" in [r for r in gemini.requests if r.role == "remediate"][1].prompt


def test_final_mode_reviews_once(cfg, repo):
    setup(cfg, repo)
    cfg.audit_mode = "final"
    state, claude, _ = run(cfg, ScriptedClaude())
    assert state.status is Status.SUCCEEDED and state.reviews == ["final"]
    assert [r.role for r in claude.requests].count("audit") == 1


def test_verification_can_be_turned_off(cfg, repo):
    setup(cfg, repo)
    cfg.verify_findings = False
    claude = ScriptedClaude(audit=[mock_audit([finding("F1")])],
                            audit_confirm=[json.dumps({"checks": [{"id": "b1-F1", "status": "fixed"}]})])
    state, _, _ = run(cfg, claude)
    assert "audit_verify" not in [c.role for c in state.calls]
    assert state.finding_log[0].verdict == "unverified" and state.finding_log[0].status == "fixed"


def test_low_findings_are_not_verified(cfg, repo):
    setup(cfg, repo)
    state, _, _ = run(cfg, ScriptedClaude(audit=[mock_audit([finding("F1", "low")])]))
    assert state.status is Status.SUCCEEDED
    assert "audit_verify" not in [c.role for c in state.calls]
    assert state.finding_log[0].status == "not_sent" and state.finding_log[0].verdict == "unverified"
