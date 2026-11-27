"""The workflow engine. It, not the agents, decides stage order, retries, budgets
and when to stop.

Pipeline (large):  plan (Claude) -> implement batches (Gemini) + verify ->
                   audit (Claude) -> remediate critical/high (Gemini) + verify ->
                   final verify -> report
Pipeline (small):  implement (Gemini) + verify -> final verify -> report
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from importlib import resources
from pathlib import Path
from string import Template
from typing import Callable

from . import workspace as ws
from .agents.base import Agent, AgentRequest, AgentResult
from .audit import AuditError, AuditReport, parse_audit, render_audit_md
from .config import Config
from .plan import Plan, PlanError, matches_any, out_of_scope, parse_plan, small_task_plan
from .report import write_final_report
from .state import AgentCall, EventLog, RunState, Stage, Status, now
from .verification import CheckResult, required_passed, results_md, run_checks, summarize_failures


class Halt(Exception):
    """A deliberate stop: a policy, budget or agent problem that needs a human."""


def _prompt(name: str, **values: str) -> str:
    text = resources.files("ai_orchestrator").joinpath("prompts", f"{name}.md").read_text()
    return Template(text).substitute(**values)


def new_run_id() -> str:
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


class Orchestrator:
    def __init__(self, cfg: Config, claude: Agent, gemini: Agent, log: Callable[[str], None] = print):
        self.cfg = cfg
        self.claude = claude
        self.gemini = gemini
        self.log = log
        self.plan: Plan | None = None
        self.audit: AuditReport | None = None
        self.checks: list[CheckResult] = []

    # ------------------------------------------------------------------ run

    def run(self, repo: Path, task: str, size: str = "large") -> RunState:
        if size not in ("small", "large"):
            raise ValueError("size must be 'small' or 'large'")
        self._init(repo, task, size)
        try:
            self._stage(Stage.PLAN)
            self.plan = self._make_plan()
            self._stage(Stage.IMPLEMENT)
            self._implement()
            if size == "large":
                self._stage(Stage.AUDIT)
                self.audit = self._run_audit()
                self._stage(Stage.REMEDIATE)
                self._remediate()
            self._stage(Stage.FINAL_VERIFY)
            self._final_verify()
            self._stage(Stage.DONE)
        except Halt as h:
            self.state.status = Status.HALTED
            self.state.halt_reason = str(h)
            self.events.emit("halted", reason=str(h))
            self.log(f"HALTED: {h}")
        except Exception as e:
            self.state.status = Status.FAILED
            self.state.halt_reason = f"internal error: {e!r}"
            self.events.emit("failed", error=repr(e))
            raise
        finally:
            self._finish()
        return self.state

    # ------------------------------------------------------------ plumbing

    def _init(self, repo: Path, task: str, size: str) -> None:
        root = ws.repo_root(repo)
        base = ws.baseline(root)
        run_id = new_run_id()
        run_dir = self.cfg.runs_path / root.name / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "agents").mkdir()
        worktree = run_dir / "worktree"
        branch = f"ai-work/{run_id}"
        self.root = root
        self.state = RunState(
            run_id=run_id, task=task, size=size, repo=str(root),
            base_sha=base.head, base_branch=base.branch, dirty_files=base.dirty,
            branch=branch, worktree=str(worktree), run_dir=str(run_dir),
        )
        self.events = EventLog(run_dir / "events.jsonl")
        self.state.save()
        self.events.emit("run_started", task=task, size=size, base=base.head, dirty=len(base.dirty))
        self.log(f"Run {run_id}  ({size})")
        self.log(f"  folder:   {run_dir}")
        if base.dirty:
            self.log(f"  note: {len(base.dirty)} uncommitted change(s) in your repo are NOT visible to agents (run starts from HEAD)")
        ws.create_worktree(root, worktree, branch, base.head)
        if self.cfg.setup:
            self.log("  setup:    running worktree setup commands")
            ws.run_setup(self.cfg.setup, worktree, root)
        self.events.emit("worktree_ready", path=str(worktree), branch=branch)

    @property
    def wt(self) -> Path:
        return Path(self.state.worktree)

    def _stage(self, stage: Stage) -> None:
        self.state.stage = stage
        self.state.save()
        self.events.emit("stage", stage=stage.value)
        if stage is not Stage.DONE:
            self.log(f"→ {stage.value}")

    def _call(self, agent: Agent, role: str, prompt: str, *, session_id: str | None = None,
              max_turns: int | None = None, read_only: bool = False) -> AgentResult:
        if agent.name == "claude" and self.state.calls_by("claude") >= self.cfg.budgets.max_claude_calls:
            raise Halt(f"Claude call budget exhausted ({self.cfg.budgets.max_claude_calls}); raise budgets.max_claude_calls to continue")
        started = now()
        self.events.emit("agent_started", agent=agent.name, role=role, resume=session_id)
        self.log(f"  {agent.name}: {role}…")
        repo = Path(self.state.repo)
        before = ws.fingerprint(repo) if agent is self.gemini else None
        res = agent.run(AgentRequest(role=role, prompt=prompt, cwd=self.wt, session_id=session_id,
                                     max_turns=max_turns, read_only=read_only))
        if before is not None and ws.fingerprint(repo) != before:
            # Containment should make this impossible; it's also what you'd see if you edited your repo
            # during the call, so warn rather than halt.
            msg = (f"Your repo ({repo}) changed during Gemini call #{len(self.state.calls) + 1} ({role}). "
                   "If you didn't change it yourself, check `git status` there: an agent may have written outside its worktree.")
            self.state.warnings.append(msg)
            self.events.emit("repo_changed_during_agent_call", agent=agent.name, role=role)
            self.log(f"  WARNING: {msg}")
        cost = res.usage.get("cost_usd")
        if session_id and isinstance(cost, (int, float)):
            # Claude reports the session's cumulative cost; on a resume, record only this call's share.
            prior = [c.usage.get("session_cost_usd", c.usage.get("cost_usd")) for c in self.state.calls
                     if c.agent == agent.name and c.session_id == session_id]
            prior = [p for p in prior if isinstance(p, (int, float))]
            if prior:
                res.usage["session_cost_usd"] = cost
                res.usage["cost_usd"] = round(max(cost - prior[-1], 0.0), 6)
        self.state.calls.append(AgentCall(
            agent=agent.name, role=role, model=res.model, session_id=res.session_id, ok=res.ok,
            duration_s=round(res.duration_s, 1), usage=res.usage, error=res.error, started_at=started,
        ))
        n = len(self.state.calls)
        (Path(self.state.run_dir) / "agents" / f"{n:02d}-{agent.name}-{role}.json").write_text(json.dumps(
            {"prompt": prompt, "text": res.text, "ok": res.ok, "error": res.error, "raw": res.raw}, indent=2, default=str))
        self.state.save()
        self.events.emit("agent_finished", agent=agent.name, role=role, ok=res.ok, usage=res.usage,
                         duration_s=round(res.duration_s, 1), error=res.error)
        if not res.ok:
            raise Halt(f"{agent.name} {role} call failed: {res.error}")
        return res

    def _checks_desc(self) -> str:
        return ", ".join(f"`{c.run}`" for c in self.cfg.verification) or "(none configured)"

    def _changed(self) -> list[str]:
        return ws.changed_files(self.wt, self.state.base_sha, self.cfg.ignore_changes)

    def _verify(self, label: str) -> bool:
        self.checks = run_checks(self.cfg.verification, self.wt)
        self.state.verification = {r.name: r.status for r in self.checks}
        self.state.save()
        ok = required_passed(self.checks)
        log_dir = Path(self.state.run_dir) / "checks"
        log_dir.mkdir(exist_ok=True)
        slug = label.replace(" ", "-")
        for r in self.checks:
            (log_dir / f"{slug}-{r.name}.log").write_text(
                f"$ {r.command}\n# exit {r.exit_code}, {r.duration_s}s\n\n{r.output_tail}")
        self.events.emit("verified", label=label, ok=ok, results={r.name: r.status for r in self.checks})
        if self.checks:
            self.log(f"  checks: {'pass' if ok else 'FAIL'} ({', '.join(f'{r.name}={r.status}' for r in self.checks)})")
        return ok

    def _scope_check(self) -> None:
        assert self.plan is not None
        changed = self._changed()
        if self.plan.is_small:
            if len(changed) > self.cfg.small_max_files:
                raise Halt(f"small task changed {len(changed)} files (limit {self.cfg.small_max_files}); re-run with --size large")
            sensitive = [f for f in changed if matches_any(f, self.cfg.sensitive_paths)]
            if sensitive:
                raise Halt(f"small task touched sensitive paths {sensitive}; re-run with --size large")
        else:
            stray = out_of_scope(changed, self.plan.meta.files)
            if stray:
                raise Halt(f"files outside the plan were changed: {stray}")

    @staticmethod
    def _check_conflict(res: AgentResult) -> None:
        if "PLAN_CONFLICT:" in res.text:
            excerpt = res.text[res.text.index("PLAN_CONFLICT:"):][:600]
            raise Halt(f"implementer reported a plan conflict: {excerpt}")

    def _fix_loop(self, label: str, session_id: str | None) -> None:
        """Verify; on failure, send failures back to the same Gemini session, up to the budget."""
        max_attempts = self.cfg.budgets.max_attempts_per_batch
        for attempt in range(1, max_attempts + 1):
            self._scope_check()
            if self._verify(f"{label} attempt {attempt}"):
                return
            if attempt == max_attempts:
                raise Halt(f"{label}: checks still failing after {max_attempts} attempts "
                           "(automatic Claude debug escalation arrives in M3)")
            res = self._call(self.gemini, "fix", _prompt("fix", failures=summarize_failures(self.checks)),
                             session_id=session_id)
            session_id = res.session_id or session_id
            self._check_conflict(res)

    # -------------------------------------------------------------- stages

    def _make_plan(self) -> Plan:
        if self.state.size == "small":
            plan = small_task_plan(self.state.task)
        else:
            res = self._call(self.claude, "plan", _prompt("architect", task=self.state.task),
                             max_turns=self.cfg.claude.max_turns.plan, read_only=True)
            for revision in range(self.cfg.budgets.max_plan_revisions + 1):
                try:
                    plan = parse_plan(res.text)
                    break
                except PlanError as e:
                    if revision == self.cfg.budgets.max_plan_revisions:
                        raise Halt(f"plan failed validation: {e}") from e
                    self.events.emit("plan_invalid", error=str(e))
                    res = self._call(
                        self.claude, "plan_revision",
                        f"Your plan failed validation:\n{e}\n\nReply with the corrected, complete plan document only.",
                        session_id=res.session_id, max_turns=5, read_only=True)
            self.log(f"  plan: {len(plan.meta.batches)} batch(es), {len(plan.meta.files)} file pattern(s)")
        (Path(self.state.run_dir) / "FEATURE_PLAN.md").write_text(plan.raw + "\n")
        self.state.batches = {b.id: "pending" for b in plan.meta.batches}
        self.state.save()
        return plan

    def _implement(self) -> None:
        assert self.plan is not None
        for batch in self.plan.meta.batches:
            self.state.batches[batch.id] = "running"
            self.state.save()
            prompt = _prompt("implementer", task=self.state.task, plan=self.plan.raw, batch_id=batch.id,
                             batch_goal=batch.goal, batch_files=", ".join(batch.files), checks=self._checks_desc())
            res = self._call(self.gemini, "implement", prompt)
            self._check_conflict(res)
            try:
                self._fix_loop(f"batch {batch.id}", res.session_id)
            except Halt:
                self.state.batches[batch.id] = "failed"
                raise
            self.state.batches[batch.id] = "done"
            self.state.save()

    def _run_audit(self) -> AuditReport:
        assert self.plan is not None
        changed = self._changed()
        diff = ws.diff(self.wt, self.state.base_sha, self.cfg.ignore_changes)
        limit = self.cfg.audit_max_diff_chars
        if len(diff) > limit:
            diff = diff[:limit] + f"\n... [diff truncated at {limit} chars; read the changed files directly]"
        sensitive = [f for f in changed if matches_any(f, self.cfg.sensitive_paths)]
        prompt = _prompt("auditor", task=self.state.task, plan=self.plan.raw, checks=results_md(self.checks),
                         changed="\n".join(f"- {f}" for f in changed) or "(none)",
                         sensitive=", ".join(sensitive) or "none", diff=diff)
        res = self._call(self.claude, "audit", prompt, max_turns=self.cfg.claude.max_turns.audit, read_only=True)
        try:
            report = parse_audit(res.text)
        except AuditError as e:
            self.events.emit("audit_invalid", error=str(e))
            res = self._call(self.claude, "audit_reformat",
                             f"Your reply was not valid JSON for the required schema ({e}). Reply with the JSON object only.",
                             session_id=res.session_id, max_turns=3, read_only=True)
            try:
                report = parse_audit(res.text)
            except AuditError as e2:
                raise Halt(f"audit output invalid after retry: {e2}") from e2
        run_dir = Path(self.state.run_dir)
        (run_dir / "AUDIT_REPORT.md").write_text(render_audit_md(report))
        (run_dir / "audit.json").write_text(report.model_dump_json(indent=2))
        self.state.findings = report.counts()
        self.state.save()
        self.log(f"  audit: {', '.join(f'{n} {s}' for s, n in report.counts().items())}")
        return report

    def _remediate(self) -> None:
        assert self.audit is not None and self.plan is not None
        blocking = [f for f in self.audit.findings if f.severity in self.cfg.remediate_severities]
        if not blocking:
            self.log("  nothing to remediate")
            return
        findings = "\n\n".join(
            f"[{f.id}] {f.severity.upper()} at {f.location}\nIssue: {f.issue}\nFailure scenario: {f.failure_scenario}\n"
            f"Remediation: {f.remediation}\nVerify by: {f.verification or 'n/a'}" for f in blocking)
        prompt = _prompt("remediation", task=self.state.task, plan=self.plan.raw, findings=findings,
                         checks=self._checks_desc())
        res = self._call(self.gemini, "remediate", prompt)
        self._fix_loop("remediation", res.session_id)
        # M1 records what was sent for remediation; M4 adds per-finding confirmation.
        self.state.remediated = [f.id for f in blocking]
        self.state.save()

    def _final_verify(self) -> None:
        self._scope_check()
        ok = self._verify("final")
        if not self.cfg.verification:
            self.state.status = Status.UNVERIFIED
        elif ok:
            self.state.status = Status.SUCCEEDED
        else:
            raise Halt("final verification failed")

    def _finish(self) -> None:
        try:
            changed = self._changed()
        except Exception:
            changed = []
        path = write_final_report(self.state, self.plan, self.audit, self.checks, changed)
        self.state.save()
        self.events.emit("run_finished", status=self.state.status.value)
        self.log(f"Done: {self.state.status.value}. Report: {path}")
