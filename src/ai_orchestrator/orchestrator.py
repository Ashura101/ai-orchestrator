"""The workflow engine. It, not the agents, decides stage order, retries, budgets
and when to stop.

Pipeline (large):  plan (Claude) -> implement batches (Gemini) + verify ->
                   audit (Claude) -> remediate critical/high (Gemini) + verify ->
                   final verify -> report
Pipeline (small):  implement (Gemini) + verify -> final verify -> report
"""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime
from importlib import resources
from pathlib import Path
from string import Template
from typing import Callable

from . import workspace as ws
from .agents.base import Agent, AgentRequest, AgentResult
from .audit import (SEVERITY_ORDER, AuditError, AuditReport, Finding, FindingRecord, parse_audit, parse_fix_checks,
                    parse_verdicts, render_audit_md)
from .config import Config
from .debug import DiagnosisError, parse_diagnosis
from .plan import Plan, PlanError, matches_any, out_of_scope, parse_plan, small_task_plan
from .report import write_final_report
from .signatures import describe, signature
from .state import AgentCall, EventLog, RunState, Stage, Status, now
from .verification import CheckResult, required_passed, results_md, run_checks, summarize_failures


class Halt(Exception):
    """A deliberate stop: a policy, budget or agent problem that needs a human."""


def _prompt(name: str, **values: str) -> str:
    text = resources.files("ai_orchestrator").joinpath("prompts", f"{name}.md").read_text()
    return Template(text).substitute(**values)


def _findings_md(findings: list[Finding]) -> str:
    return "\n\n".join(
        f"[{f.id}] {f.severity.upper()} at {f.location}\nIssue: {f.issue}\nFailure scenario: {f.failure_scenario}\n"
        f"Remediation: {f.remediation}\nVerify by: {f.verification or 'n/a'}" for f in findings)


def _slug(label: str) -> str:
    return label.replace(" ", "-")


def new_run_id() -> str:
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


class Orchestrator:
    def __init__(self, cfg: Config, claude: Agent, gemini: Agent, log: Callable[[str], None] = print):
        self.cfg = cfg
        self.claude = claude
        self.gemini = gemini
        self.log = log
        self._loadavg = lambda: os.getloadavg()[0]
        self._sleep = time.sleep
        self._recheck_passed = False
        self.plan: Plan | None = None
        self.checks: list[CheckResult] = []

    # ------------------------------------------------------------------ run

    def run(self, repo: Path, task: str, size: str = "large", base: str | None = None) -> RunState:
        """size: "large" (plan, implement, audit), "small" (implement only) or "solo" (benchmark
        baseline: the implementer agent does the whole task alone; no plan, audit or escalation).
        base: commit to branch from (default: HEAD)."""
        if size not in ("small", "large", "solo"):
            raise ValueError("size must be 'small', 'large' or 'solo'")
        self._init(repo, task, size, base)
        return self._execute(Stage.PLAN)

    def approve(self, state_path: Path, answers: str | None = None) -> RunState:
        """Continue a run paused after its plan. answers: the user's reply to the plan's open questions
        (or any change requests); Claude revises the plan with them first. Edits made directly to
        FEATURE_PLAN.md are honoured as well."""
        self.state = RunState.load(state_path)
        if self.state.status is not Status.AWAITING_APPROVAL:
            raise ValueError(f"run {self.state.run_id} is {self.state.status.value}, not awaiting approval")
        self.root = Path(self.state.repo)
        self.events = EventLog(Path(self.state.run_dir) / "events.jsonl")
        self.state.status = Status.RUNNING
        self.state.answers = answers or None
        self.events.emit("plan_approved", answers=bool(answers))
        self.log(f"Run {self.state.run_id}  ({self.state.size}): plan approved" + (" with answers" if answers else ""))
        plan_file = Path(self.state.run_dir) / "FEATURE_PLAN.md"
        try:
            try:
                plan = parse_plan(plan_file.read_text())
            except PlanError as e:
                raise Halt(f"FEATURE_PLAN.md no longer parses after editing: {e}") from e
            if answers:
                session = next((c.session_id for c in reversed(self.state.calls)
                                if c.agent == "claude" and c.role.startswith("plan") and c.session_id), None)
                res = self._call(self.claude, "plan_answers", _prompt("plan_answers", plan=plan.raw, answers=answers),
                                 session_id=session, max_turns=self.cfg.claude.max_turns.plan, read_only=True)
                plan = self._validated_plan(res)
            self._save_plan(plan)
        except Halt as h:
            self._halted(h)
            self._finish()
            return self.state
        return self._execute(Stage.IMPLEMENT)

    def resume(self, state_path: Path) -> RunState:
        """Continue a halted run after its plan: finished batches are kept, the halted batch starts again
        from its checks (its code stays), then the run carries on as normal."""
        self.state = RunState.load(state_path)
        if self.state.status is not Status.HALTED:
            raise ValueError(f"run {self.state.run_id} is {self.state.status.value}, not halted")
        plan_file = Path(self.state.run_dir) / "FEATURE_PLAN.md"
        if self.state.stage is Stage.PLAN or not plan_file.exists():
            raise ValueError(f"run {self.state.run_id} halted before its plan was ready; start a new run")
        self.root = Path(self.state.repo)
        self.events = EventLog(Path(self.state.run_dir) / "events.jsonl")
        self.plan = parse_plan(plan_file.read_text())
        self.events.emit("resumed", after=self.state.halt_reason)
        self.log(f"Run {self.state.run_id}  ({self.state.size}): resuming after: {self.state.halt_reason}")
        self.state.status, self.state.halt_reason = Status.RUNNING, None
        self.state.save()
        return self._execute(Stage.IMPLEMENT)

    def _execute(self, start: Stage) -> RunState:
        size = self.state.size
        try:
            if start is Stage.PLAN:
                self._stage(Stage.PLAN)
                self.plan = self._make_plan()
                if size == "large" and self.cfg.plan_approval == "always":
                    self.state.status = Status.AWAITING_APPROVAL
                    self.events.emit("awaiting_approval")
                    return self.state
            self._stage(Stage.IMPLEMENT)
            self._implement()
            if size == "large" and self.cfg.audit_mode == "final":
                self._stage(Stage.AUDIT)
                self._review("final", "the whole change", self.state.base_sha)
            self._stage(Stage.FINAL_VERIFY)
            self._final_verify()
            self._stage(Stage.DONE)
        except Halt as h:
            self._halted(h)
        except Exception as e:
            self.state.status = Status.FAILED
            self.state.halt_reason = f"internal error: {e!r}"
            self.events.emit("failed", error=repr(e))
            raise
        finally:
            self._finish()
        return self.state

    # ------------------------------------------------------------ plumbing

    def _halted(self, h: Halt) -> None:
        self.state.status = Status.HALTED
        self.state.halt_reason = str(h)
        self.events.emit("halted", reason=str(h))
        self.log(f"HALTED: {h}")

    def _init(self, repo: Path, task: str, size: str, base_rev: str | None = None) -> None:
        root = ws.repo_root(repo)
        base = ws.baseline(root)
        if base_rev:
            base.head = ws.git(root, "rev-parse", "--verify", f"{base_rev}^{{commit}}").strip()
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
            self.log(f"  note: {len(base.dirty)} uncommitted change(s) in your repo are NOT visible to agents (run starts from a commit)")
        if base_rev:
            self.log(f"  base:     {base_rev} ({base.head[:10]})")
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

    def _wait_for_quiet(self) -> None:
        limit = self.cfg.check_load_limit * (os.cpu_count() or 1)
        if self.cfg.check_load_limit <= 0 or self._loadavg() <= limit:
            return
        start, warned = time.monotonic(), False
        while (load := self._loadavg()) > limit:
            if time.monotonic() - start > self.cfg.check_load_wait_s:
                msg = f"Checks ran on an overloaded machine (load {load:.0f} on {os.cpu_count()} cores); timing failures may not be real."
                self.state.warnings.append(msg)
                self.log(f"  WARNING: {msg}")
                return
            if not warned:
                self.log(f"  machine busy (load {load:.0f} on {os.cpu_count()} cores); waiting before running checks")
                self.events.emit("waiting_for_load", load=round(load, 1))
                warned = True
            self._sleep(30)
        self.events.emit("load_ok", waited_s=round(time.monotonic() - start))

    def _verify(self, label: str) -> bool:
        self._wait_for_quiet()
        self.checks = run_checks(self.cfg.verification, self.wt)
        self.state.verification = {r.name: r.status for r in self.checks}
        self.state.save()
        ok = required_passed(self.checks)
        log_dir = Path(self.state.run_dir) / "checks"
        log_dir.mkdir(exist_ok=True)
        slug = _slug(label)
        for r in self.checks:
            (log_dir / f"{slug}-{r.name}.log").write_text(
                f"$ {r.command}\n# exit {r.exit_code}, {r.duration_s}s\n\n{r.output_tail}")
        self.events.emit("verified", label=label, ok=ok, results={r.name: r.status for r in self.checks})
        if self.checks:
            self.log(f"  checks: {'pass' if ok else 'FAIL'} ({', '.join(f'{r.name}={r.status}' for r in self.checks)})")
        return ok

    def _scope_check(self) -> None:
        assert self.plan is not None
        if self.state.size == "solo":  # the baseline runs as Claude would on its own: no scope limits
            return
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

    def _fix_loop(self, label: str, goal: str, session_id: str | None, first_reply: str = "") -> None:
        """Verify; on failure, resume the same Gemini session with the failures. If a fix attempt
        leaves exactly the same failures, or attempts run out, escalate to Claude for a diagnosis
        and give Gemini one guided attempt before halting."""
        max_attempts = self.cfg.budgets.max_attempts_per_batch
        history = [first_reply]
        prev: frozenset[str] | None = None
        for attempt in range(1, max_attempts + 1):
            self._scope_check()
            if self._verify(f"{label} attempt {attempt}"):
                return
            sig = signature(self.checks)
            self.events.emit("failure_signature", label=label, attempt=attempt, items=sorted(sig))
            stuck = prev is not None and sig == prev
            if stuck or attempt == max_attempts:
                why = ("The last fix attempt left exactly the same failures" if stuck
                       else f"{attempt} attempts did not fix them")
                if stuck:
                    self.log("  no progress: same failures as the previous attempt")
                self._recheck_passed = False
                session_id = self._escalate(label, goal, why, sig, history, session_id)
                if self._recheck_passed:
                    return
                self._scope_check()
                if self._verify(f"{label} after diagnosis"):
                    return
                raise Halt(f"{label}: checks still failing after Claude's diagnosis and a guided fix "
                           f"(see DEBUG_{_slug(label)}.md). Failing:\n{describe(signature(self.checks))}")
            prev = sig
            res = self._call(self.gemini, "fix", _prompt("fix", failures=summarize_failures(self.checks)),
                             session_id=session_id)
            history.append(res.text)
            session_id = res.session_id or session_id
            self._check_conflict(res)

    def _escalate(self, label: str, goal: str, why: str, sig: frozenset[str], history: list[str],
                  session_id: str | None) -> str | None:
        """Claude diagnoses read-only; Gemini applies the fix. Returns Gemini's session id."""
        if not self.cfg.budgets.debug_escalation or self.state.size == "solo":
            raise Halt(f"{label}: {why}. Failing:\n{describe(sig)}")
        self.log("  escalating to Claude for a diagnosis")
        diff = ws.diff(self.wt, self.state.base_sha, self.cfg.ignore_changes)
        limit = self.cfg.audit_max_diff_chars
        if len(diff) > limit:
            diff = diff[:limit] + f"\n... [diff truncated at {limit} chars; read the changed files directly]"
        said = "\n\n".join(f"Attempt {i}:\n{(t or '(no reply)').strip()[-1500:]}"
                            for i, t in enumerate(history, 1))
        plan = self.plan.raw if self.plan is not None else "(none)"
        prompt = _prompt("debugger", task=self.state.task, goal=goal, plan=plan, why=why,
                         signature=describe(sig, limit=40), failures=summarize_failures(self.checks),
                         history=said, diff=diff)
        res = self._call(self.claude, "debug", prompt, max_turns=self.cfg.claude.max_turns.debug, read_only=True)
        try:
            dx = parse_diagnosis(res.text)
        except DiagnosisError as e:
            self.events.emit("diagnosis_invalid", error=str(e))
            res = self._call(self.claude, "debug_reformat",
                             f"Your reply was not valid for the required schema ({e}). Reply with the JSON object only.",
                             session_id=res.session_id, max_turns=3, read_only=True)
            try:
                dx = parse_diagnosis(res.text)
            except DiagnosisError as e2:
                raise Halt(f"{label}: debugger output invalid after retry: {e2}") from e2
        (Path(self.state.run_dir) / f"DEBUG_{_slug(label)}.md").write_text(
            f"# Diagnosis: {label}\n\n**Verdict:** {dx.verdict}\n\n**Why escalated:** {why}\n\n"
            f"**Failing:**\n{describe(sig, limit=40)}\n\n## Root cause\n\n{dx.root_cause}\n\n"
            f"## Instructions\n\n{dx.instructions or '(none)'}\n")
        self.events.emit("diagnosis", label=label, verdict=dx.verdict, root_cause=dx.root_cause)
        self.log(f"  diagnosis: {dx.verdict}: {dx.root_cause}")
        if dx.verdict == "plan_problem":
            raise Halt(f"{label}: Claude diagnosed a problem in the plan: {dx.root_cause}")
        if dx.verdict == "unrelated":
            # Often the environment (an overloaded machine, a flaky test): check once more before halting.
            self.log("  re-running the checks once before halting")
            if self._verify(f"{label} recheck"):
                self._recheck_passed = True
                return session_id
            raise Halt(f"{label}: the failure looks unrelated to this change: {dx.root_cause}")
        res = self._call(self.gemini, "guided_fix",
                         _prompt("guided_fix", root_cause=dx.root_cause, instructions=dx.instructions),
                         session_id=session_id)
        self._check_conflict(res)
        return res.session_id or session_id

    # -------------------------------------------------------------- stages

    def _make_plan(self) -> Plan:
        if self.state.size in ("small", "solo"):
            plan = small_task_plan(self.state.task)
        else:
            res = self._call(self.claude, "plan", _prompt("architect", task=self.state.task),
                             max_turns=self.cfg.claude.max_turns.plan, read_only=True)
            plan = self._validated_plan(res)
        self._save_plan(plan)
        return plan

    def _validated_plan(self, res: AgentResult) -> Plan:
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
        return plan

    def _save_plan(self, plan: Plan) -> None:
        self.plan = plan
        (Path(self.state.run_dir) / "FEATURE_PLAN.md").write_text(plan.raw + "\n")
        self.state.batches = {b.id: "pending" for b in plan.meta.batches}
        self.state.save()

    def _implement(self) -> None:
        assert self.plan is not None
        for batch in self.plan.meta.batches:
            if self.state.batches.get(batch.id) == "done":
                continue
            resuming = self.state.batches.get(batch.id) == "failed"
            self.state.batches[batch.id] = "running"
            self.state.save()
            if self.state.size == "solo":
                prompt = _prompt("solo", task=self.state.task, checks=self._checks_desc())
            else:
                prompt = _prompt("implementer", task=self.state.task, plan=self.plan.raw, batch_id=batch.id,
                                 batch_goal=batch.goal, batch_files=", ".join(batch.files), checks=self._checks_desc())
            review = self.state.size == "large" and self.cfg.audit_mode == "per_batch"
            before = None
            if review:
                before = self.state.batch_snapshots.get(batch.id) if resuming else None
                before = before or (self.state.base_sha if resuming else ws.snapshot(self.wt, self.cfg.ignore_changes))
                self.state.batch_snapshots[batch.id] = before
            if resuming:
                # The batch's code is already in the worktree: start again from its checks.
                self.log(f"  resuming batch {batch.id}: re-running its checks")
                session_id, reply = None, ""
            else:
                res = self._call(self.gemini, "implement", prompt)
                self._check_conflict(res)
                session_id, reply = res.session_id, res.text
            try:
                self._fix_loop(f"batch {batch.id}", batch.goal, session_id, reply)
                if before is not None:
                    self._stage(Stage.AUDIT)
                    self._review(batch.id, f"batch {batch.id} of {len(self.plan.meta.batches)}: {batch.goal}", before)
                    self._stage(Stage.IMPLEMENT)
            except Halt:
                self.state.batches[batch.id] = "failed"
                raise
            self.state.batches[batch.id] = "done"
            self.state.save()

    # -------------------------------------------------------------- review

    def _review(self, review_id: str, scope: str, since: str) -> None:
        """Audit the change since `since` (a commit or snapshot tree), verify each finding, have Gemini
        fix the confirmed ones, and confirm each fix. Halts if a critical/high finding stays unfixed."""
        assert self.plan is not None
        x = self.cfg.ignore_changes
        after = ws.snapshot(self.wt, x)
        diff = ws.diff_between(self.wt, since, after, x)
        if not diff.strip():
            self.log(f"  review {review_id}: no changes")
            return
        changed = ws.changed_between(self.wt, since, after, x)
        limit = self.cfg.audit_max_diff_chars
        if len(diff) > limit:
            diff = diff[:limit] + f"\n... [diff truncated at {limit} chars; read the changed files directly]"
        sensitive = [f for f in changed if matches_any(f, self.cfg.sensitive_paths)]
        session = self._review_session()
        if session:
            intro = (
                "Change of role: you planned this task earlier in this session, and may have reviewed earlier "
                "parts of it. Another model has now implemented the next part, and you are reviewing its work. "
                "Judge the code, not your intentions: do not assume it followed the plan. Files you read before "
                "may have changed, so re-read any file you rely on. You have read-only access to the repository "
                "in the current directory, which contains the changes. Your plan above is the plan to check against.")
        else:
            intro = (
                "You are an independent code reviewer in an automated coding pipeline. Another model implemented "
                "the change below. Do not trust that it is correct: verify against the code. You have read-only "
                "access to the repository in the current directory, which contains the changes.\n\n"
                f"Task:\n{self.state.task}\n\nPlan the implementation was meant to follow:\n{self.plan.raw}")
        if review_id != "final":
            intro += (f"\n\nReview scope: {scope}. The diff below covers only this part; earlier parts were "
                      "reviewed already and later ones are still to come, so don't report what a later batch of "
                      "the plan will add. Judge this part in the context of the whole repository.")
        prompt = _prompt("auditor", intro=intro, checks=results_md(self.checks),
                         changed="\n".join(f"- {f}" for f in changed), sensitive=", ".join(sensitive) or "none",
                         diff=diff)
        res = self._call(self.claude, "audit", prompt, session_id=session,
                         max_turns=self.cfg.claude.max_turns.audit, read_only=True)
        report = self._parsed(res, parse_audit, "audit")
        session = res.session_id or session
        prefix = "" if review_id == "final" else f"{review_id}-"
        details: dict[str, Finding] = {}
        records: list[FindingRecord] = []
        for f in report.findings:
            f.id = prefix + f.id
            details[f.id] = f
            records.append(FindingRecord(id=f.id, review=review_id, severity=f.severity, location=f.location, issue=f.issue))
        self._append_audit(review_id, scope, report)
        self.state.reviews.append(review_id)
        self.state.finding_log += records
        self.state.save()
        # Verify only what would be sent for fixing: checking a finding nobody will act on costs Claude for nothing.
        if self.cfg.verify_findings and any(r.severity in self.cfg.remediate_severities for r in records):
            res = self._call(self.claude, "audit_verify", _prompt("audit_verify", findings=_findings_md(report.findings)),
                             session_id=session, max_turns=self.cfg.claude.max_turns.audit, read_only=True)
            verdicts = {v.id.removeprefix(prefix): v for v in self._parsed(res, parse_verdicts, "audit_verify").verdicts}
            for r in records:
                v = verdicts.get(r.id.removeprefix(prefix))
                if v is None:
                    continue  # no verdict: keep it, unverified
                r.verdict, r.verify_evidence = v.verdict, v.evidence
                if v.verdict == "rejected":
                    r.status = "rejected"
                elif v.severity:
                    r.severity = details[r.id].severity = v.severity
        to_fix = [r for r in records if r.status != "rejected" and r.severity in self.cfg.remediate_severities]
        for r in records:
            if r.status == "open" and r not in to_fix:
                r.status = "not_sent"
        self.state.save()
        n_conf = sum(r.verdict == "confirmed" for r in records)
        n_rej = sum(r.verdict == "rejected" for r in records)
        self.log(f"  review {review_id}: {len(records)} finding(s)"
                 + (f", {n_conf} confirmed, {n_rej} rejected" if self.cfg.verify_findings and records else "")
                 + (f"; {len(to_fix)} to fix" if to_fix else ""))
        for rnd in range(1, self.cfg.budgets.max_remediation_rounds + 1):
            if not to_fix:
                break
            to_fix = self._remediation_round(review_id, rnd, to_fix, details, records, session)
        unfixed = [r for r in records if r.status == "open"]
        blocking = [r for r in unfixed if r.severity in self.cfg.halt_unfixed_severities]
        self.state.remediated = [r.id for r in self.state.finding_log if r.status == "fixed"]
        self.state.findings = {s: sum(1 for r in self.state.finding_log if r.severity == s and r.status != "rejected")
                               for s in SEVERITY_ORDER}
        self.state.save()
        if blocking:
            raise Halt(f"review {review_id}: {len(blocking)} critical/high finding(s) still unfixed after "
                       f"{self.cfg.budgets.max_remediation_rounds} round(s): {', '.join(r.id for r in blocking)}")

    def _remediation_round(self, review_id: str, rnd: int, to_fix: list[FindingRecord], details: dict[str, Finding],
                           records: list[FindingRecord], session: str | None) -> list[FindingRecord]:
        assert self.plan is not None
        x = self.cfg.ignore_changes
        text = "\n\n".join(_findings_md([details[r.id]]) + (f"\nPrevious attempt did not fix it: {r.fix_evidence}"
                                                             if r.fix_evidence else "") for r in to_fix)
        before = ws.snapshot(self.wt, x)
        res = self._call(self.gemini, "remediate", _prompt("remediation", task=self.state.task, plan=self.plan.raw,
                                                           findings=text, checks=self._checks_desc()))
        self._fix_loop(f"remediation {review_id}", "Fix the review findings sent for remediation.", res.session_id, res.text)
        for r in to_fix:
            r.rounds = rnd
        diff = ws.diff_between(self.wt, before, ws.snapshot(self.wt, x), x)
        limit = self.cfg.audit_max_diff_chars
        if len(diff) > limit:
            diff = diff[:limit] + f"\n... [diff truncated at {limit} chars; read the changed files directly]"
        res = self._call(self.claude, "audit_confirm",
                         _prompt("audit_confirm", findings="\n\n".join(_findings_md([details[r.id]]) for r in to_fix),
                                 reply=res.text.strip()[-4000:] or "(none)", diff=diff or "(no changes)"),
                         session_id=session, max_turns=self.cfg.claude.max_turns.audit, read_only=True)
        checks = self._parsed(res, parse_fix_checks, "audit_confirm")
        status = {c.id: c for c in checks.checks}
        still: list[FindingRecord] = []
        for r in to_fix:
            c = status.get(r.id)
            if c is not None and c.status == "fixed":
                r.status, r.fix_evidence = "fixed", c.evidence
            else:
                r.fix_evidence = c.evidence if c else "no confirmation returned"
                still.append(r)
        for i, f in enumerate(checks.new_findings, 1):
            f.id = f"{review_id}-R{rnd}N{i}" if review_id != "final" else f"R{rnd}N{i}"
            details[f.id] = f
            r = FindingRecord(id=f.id, review=review_id, severity=f.severity, location=f.location, issue=f.issue,
                              verdict="confirmed", verify_evidence="introduced by remediation (found while confirming fixes)")
            if f.severity in self.cfg.remediate_severities:
                still.append(r)
            else:
                r.status = "not_sent"
            records.append(r)
            self.state.finding_log.append(r)
        fixed = sum(r.status == "fixed" for r in to_fix)
        self.log(f"  review {review_id}: round {rnd}: {fixed}/{len(to_fix)} fixed"
                 + (f", {len(checks.new_findings)} new" if checks.new_findings else ""))
        self.state.save()
        return still

    def _parsed(self, res: AgentResult, parse, role: str):
        try:
            return parse(res.text)
        except AuditError as e:
            self.events.emit(f"{role}_invalid", error=str(e))
            res = self._call(self.claude, f"{role}_reformat",
                             f"Your reply was not valid JSON for the required schema ({e}). Reply with the JSON object only.",
                             session_id=res.session_id, max_turns=3, read_only=True)
            try:
                return parse(res.text)
            except AuditError as e2:
                raise Halt(f"{role} output invalid after retry: {e2}") from e2

    def _append_audit(self, review_id: str, scope: str, report: AuditReport) -> None:
        run_dir = Path(self.state.run_dir)
        md = run_dir / "AUDIT_REPORT.md"
        body = render_audit_md(report).replace("# Audit report", f"## Review {review_id}: {scope}", 1)
        body = body.replace("\n## ", "\n### ")
        md.write_text((md.read_text() + "\n" if md.exists() else "# Audit report\n\n") + body + "\n")
        log = run_dir / "audit.json"
        data = json.loads(log.read_text()) if log.exists() else []
        data.append({"review": review_id, "scope": scope, **report.model_dump()})
        log.write_text(json.dumps(data, indent=2))

    def _review_session(self) -> str | None:
        """The Claude session to review in: the latest planning or review session, if config asks to
        reuse it and its prompt cache is likely still warm. None starts a fresh session."""
        if self.cfg.claude.audit_session != "plan":
            return None
        calls = [c for c in self.state.calls if c.agent == "claude" and c.ok and c.session_id
                 and (c.role.startswith("plan") or c.role.startswith("audit"))]
        if not calls:
            return None
        last = calls[-1]
        try:
            ended = datetime.fromisoformat(last.started_at).timestamp() + (last.duration_s or 0)
        except (TypeError, ValueError):
            return None
        age = time.time() - ended
        if age > self.cfg.claude.audit_resume_max_age_s:
            self.events.emit("audit_resume_skipped", age_s=round(age))
            self.log(f"  last Claude session is {age / 60:.0f} min old; reviewing in a fresh session")
            return None
        self.events.emit("audit_resume", session_id=last.session_id, age_s=round(age))
        return last.session_id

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
        path = write_final_report(self.state, self.plan, self.checks, changed)
        self.state.save()
        if self.state.status is Status.AWAITING_APPROVAL:
            plan_file = Path(self.state.run_dir) / "FEATURE_PLAN.md"
            self.log(f"Plan ready for review: {plan_file}")
            self.log("  Read it (see 'Open questions' at the end), then continue with one of:")
            self.log(f"    ai-work approve {self.state.run_id}")
            self.log(f"    ai-work approve {self.state.run_id} --answers \"1: ..., 2: ...\"")
            self.log(f"    ai-work approve {self.state.run_id} --answers-file answers.md")
            self.log("  You can also edit FEATURE_PLAN.md before approving.")
            return
        self.events.emit("run_finished", status=self.state.status.value)
        self.log(f"Done: {self.state.status.value}. Report: {path}")
