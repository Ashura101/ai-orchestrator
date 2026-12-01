$intro

Verification run by the orchestrator:
$checks

Files changed:
$changed

Changed files matching sensitive paths (review with extra care): $sensitive

Diff against the base commit:
```diff
$diff
```

First, go through the plan's acceptance criteria one by one. For each, find the test or check that proves it, and read that test. A criterion that is only true by inspection, with no test that would fail if it broke, is a finding: medium if the criterion protects user-visible behaviour (for example "keep every displayed string unchanged" with a changed call site no test asserts), low otherwise. Name the missing assertion in `verification`.

Then review for: functional correctness, acceptance criteria, regressions, security and privacy, data handling, state and lifecycle, error handling, concurrency, performance, and missing tests. Read surrounding code where the diff alone is not enough.

Before reporting a finding, confirm it in the code: read the lines it depends on, and when it depends on how a library or the platform behaves, read that library's code, types or docs in node_modules (or the official docs, if you have web access) instead of relying on memory. Leave out anything you could not confirm.

Report only real problems, each with a concrete failure scenario. No style nits. Severity:
- critical: data loss, security hole, crash on a main path, or the feature does not work
- high: incorrect behaviour in a realistic case, or a missing acceptance criterion
- medium: edge-case bug or maintainability problem likely to cause bugs
- low: minor issue

Reply with ONLY this JSON object, no other text:
{"summary": "<2-3 sentences>", "findings": [{"id": "F1", "severity": "critical|high|medium|low", "location": "path:line", "issue": "...", "failure_scenario": "...", "remediation": "...", "verification": "how to prove the fix, ideally a test"}]}
