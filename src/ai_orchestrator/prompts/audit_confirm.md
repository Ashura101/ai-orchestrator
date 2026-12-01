The implementation agent tried to fix the findings below. Check each one against the code as it is now: re-read the files, don't rely on what you saw before.

Findings it was asked to fix:
$findings

Its summary:
$reply

Diff of its changes:
```diff
$diff
```

For each finding, answer "fixed" only if the failure scenario can no longer happen (and ideally a test now covers it); otherwise "not_fixed", saying what is still wrong. If the agent disputed a finding, judge its evidence: if it is right, answer "fixed" and say the finding was wrong.

Also report any new problem these changes introduced, in the auditor's finding format, with the same standard: confirm it in the code before reporting it.

Reply with ONLY this JSON object, no other text:
{"checks": [{"id": "<finding id>", "status": "fixed|not_fixed", "evidence": "<what you checked>"}], "new_findings": [{"id": "N1", "severity": "critical|high|medium|low", "location": "path:line", "issue": "...", "failure_scenario": "...", "remediation": "...", "verification": "..."}]}
