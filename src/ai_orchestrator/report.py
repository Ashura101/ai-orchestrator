"""FINAL_REPORT.md generation. Written for every run, including halted ones."""

from __future__ import annotations

from pathlib import Path

from .audit import SEVERITY_ORDER
from .plan import Plan
from .state import RunState, Status
from .verification import CheckResult, results_md

_HEADLINE = {
    Status.SUCCEEDED: "Succeeded: all required checks passed",
    Status.UNVERIFIED: "Finished UNVERIFIED: no verification commands are configured",
    Status.AWAITING_APPROVAL: "Paused: the plan is waiting for your review",
    Status.HALTED: "Halted: needs your decision",
    Status.FAILED: "Failed: orchestrator error",
    Status.RUNNING: "Incomplete",
}


def _usage_table(state: RunState) -> str:
    if not state.calls:
        return "No agent calls."
    rows = [
        "| # | Agent | Role | Model | OK | Time | Input | Output | Cache read | Cache write |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for i, c in enumerate(state.calls, 1):
        u = c.usage
        rows.append(
            f"| {i} | {c.agent} | {c.role} | {c.model or 'default'} | {'yes' if c.ok else 'no'} | {c.duration_s:.0f}s "
            f"| {u.get('input', '')} | {u.get('output', '')} | {u.get('cache_read', '')} | {u.get('cache_write', '')} |"
        )
    totals = {}
    for agent in sorted({c.agent for c in state.calls}):
        calls = [c for c in state.calls if c.agent == agent]
        tok = sum(
            sum(v for k, v in c.usage.items() if k in ("input", "output", "cache_read", "cache_write", "thinking") and isinstance(v, int))
            for c in calls
        )
        totals[agent] = f"{len(calls)} call{'' if len(calls) == 1 else 's'}, {tok:,} tokens incl. cache"
        costs = [c.usage.get("cost_usd") for c in calls if isinstance(c.usage.get("cost_usd"), (int, float))]
        if costs:
            totals[agent] += f", ~${sum(costs):.2f} API-equivalent"
    rows.append("")
    rows += [f"- **{a}:** {t}" for a, t in totals.items()]
    return "\n".join(rows)


def write_final_report(
    state: RunState,
    plan: Plan | None,
    checks: list[CheckResult],
    changed: list[str],
) -> Path:
    wt, br = state.worktree, state.branch
    lines = [
        f"# Final report: {_HEADLINE[state.status]}",
        "",
        f"- **Task:** {state.task}",
        f"- **Run:** `{state.run_id}` (size: {state.size})",
        f"- **Base:** `{state.base_sha[:10]}` on `{state.base_branch}`",
        f"- **Worktree:** `{wt}` (branch `{br}`)",
    ]
    if state.halt_reason:
        lines.append(f"- **Stopped because:** {state.halt_reason}")
    for w in state.warnings:
        lines.append(f"- **Warning:** {w}")
    if state.dirty_files:
        lines.append(
            f"- **Note:** your repo had {len(state.dirty_files)} uncommitted change(s). "
            "The run was based on HEAD, so the agents did not see them."
        )
    lines += ["", "## Plan", ""]
    if plan is None:
        lines.append("No plan was produced.")
    elif plan.is_small:
        lines.append("Small task: no architect plan.")
    else:
        lines.append(f"**Objective:** {plan.meta.objective}")
        lines += ["", "**Acceptance criteria:**"] + [f"- {c}" for c in plan.meta.acceptance_criteria]
    if state.batches:
        lines += ["", "| Batch | Status |", "| --- | --- |"] + [f"| {b} | {s} |" for b, s in state.batches.items()]
    lines += ["", "## Files changed", ""]
    lines += [f"- `{f}`" for f in changed] if changed else ["None."]
    lines += ["", "## Verification (last orchestrator run)", "", results_md(checks)]
    if checks:
        lines += ["", "Output of every check run: `checks/` in the run folder."]
    lines += ["", "## Review", ""]
    if not state.reviews:
        lines.append("Not run (small task)." if state.size in ("small", "solo") else "Not run (the run stopped before a review).")
    else:
        log = state.finding_log
        lines.append(f"Reviews: {', '.join(state.reviews)}. " + (
            f"{len(log)} finding(s): {sum(r.status == 'fixed' for r in log)} fixed, "
            f"{sum(r.status == 'open' for r in log)} open, {sum(r.status == 'rejected' for r in log)} rejected as wrong, "
            f"{sum(r.status == 'not_sent' for r in log)} not sent for fixing (severity below the remediation bar)."
            if log else "No findings."))
        if log:
            lines += ["", "| ID | Severity | Location | Issue | Verified | Status |", "| --- | --- | --- | --- | --- | --- |"]
            for r in sorted(log, key=lambda r: (SEVERITY_ORDER.index(r.severity), r.id)):
                issue = r.issue.replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {r.id} | {r.severity} | `{r.location}` | {issue} | {r.verdict} | **{r.status}** |")
            open_ = [r for r in log if r.status == "open"]
            if open_:
                lines += ["", "Still open (not fixed after the last round):"]
                lines += [f"- {r.id}: {r.fix_evidence}" for r in open_]
        lines.append("")
        lines.append("Full details: `AUDIT_REPORT.md` in the run folder; every agent call: `agents/`.")
    lines += ["", "## Agent usage", "", _usage_table(state)]
    lines += [
        "",
        "## Next steps",
        "",
        "The agents did not commit anything. The changes are uncommitted files in the worktree.",
        "",
        f"- Review: `cd {wt} && git status && git diff`",
        f"- Keep: `cd {wt} && git add -A && git commit -m \"...\"`, then in your repo `git merge {br}`",
        f"- Discard: `git worktree remove --force {wt} && git branch -D {br}` (run from your repo)",
        "",
    ]
    path = Path(state.run_dir) / "FINAL_REPORT.md"
    path.write_text("\n".join(lines))
    return path
