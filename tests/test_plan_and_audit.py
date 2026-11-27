import pytest

from ai_orchestrator.agents.mock import MOCK_PLAN
from ai_orchestrator.audit import AuditError, parse_audit
from ai_orchestrator.plan import PlanError, out_of_scope, parse_plan

BODY = "\n\n## Approach\n\n" + "Detailed approach text. " * 5


def test_parses_mock_plan():
    plan = parse_plan(MOCK_PLAN)
    assert plan.meta.batches[0].id == "b1"


def test_parses_plan_wrapped_in_fence_with_preamble():
    plan = parse_plan("```markdown\nHere is the plan:\n" + MOCK_PLAN + "\n```")
    assert plan.meta.files == ["AI_WORK_MOCK.md"]


def test_rejects_missing_front_matter():
    with pytest.raises(PlanError, match="front matter"):
        parse_plan("## Approach\nno yaml here")


def test_rejects_batch_file_not_in_plan_files():
    text = """---
objective: x
files: [src/a.ts]
batches:
  - id: b1
    goal: g
    files: [src/b.ts]
acceptance_criteria: [works]
---""" + BODY
    with pytest.raises(PlanError, match="missing from top-level"):
        parse_plan(text)


def test_globs_in_scope():
    assert out_of_scope(["src/a/b.ts", "pkg.json"], ["src/*"]) == ["pkg.json"]


def test_audit_parses_fenced_json_and_lowercases_severity():
    text = 'Review:\n```json\n{"summary": "s", "findings": [{"id": "F1", "severity": "HIGH", "location": "a.ts:1", ' \
           '"issue": "i", "failure_scenario": "f", "remediation": "r"}]}\n```'
    report = parse_audit(text)
    assert report.findings[0].severity == "high"
    assert report.counts()["high"] == 1


def test_audit_rejects_garbage():
    with pytest.raises(AuditError):
        parse_audit("looks good to me")


def test_unquoted_colon_in_front_matter_is_repaired():
    # From a live run: Claude wrote an unquoted objective containing `{ weekday: ... }`.
    text = """---
objective: Replace the inline `toLocaleDateString('en-US', { weekday: ... })` calls with "shared" helpers.
files:
  - shared/format/index.ts
  - pods/provider/*.tsx
batches:
  - id: b1
    goal: Add formatWeekday: the short weekday # not a comment
    files: [shared/format/index.ts, pods/provider/*.tsx]
acceptance_criteria:
  - formatWeekday(d) returns "Mon"
---

## Approach
Long enough body text to pass the minimum length check for plans.
"""
    plan = parse_plan(text)
    assert plan.meta.objective.startswith("Replace the inline `toLocaleDateString('en-US', { weekday: ... })`")
    assert plan.meta.objective.endswith('with "shared" helpers.')
    assert plan.meta.batches[0].goal == "Add formatWeekday: the short weekday # not a comment"
    assert plan.meta.batches[0].files == ["shared/format/index.ts", "pods/provider/*.tsx"]
    assert plan.meta.acceptance_criteria == ['formatWeekday(d) returns "Mon"']
