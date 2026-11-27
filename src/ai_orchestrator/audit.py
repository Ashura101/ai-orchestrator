"""Audit findings: JSON returned by the Claude auditor, validated here."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

Severity = Literal["critical", "high", "medium", "low"]
SEVERITY_ORDER = ["critical", "high", "medium", "low"]


class AuditError(ValueError):
    pass


class Finding(BaseModel):
    id: str
    severity: Severity
    location: str
    issue: str
    failure_scenario: str
    remediation: str
    verification: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.lower() if isinstance(v, str) else v


class AuditReport(BaseModel):
    summary: str
    findings: list[Finding] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {s: sum(1 for f in self.findings if f.severity == s) for s in SEVERITY_ORDER}


_JSON_FENCE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)


def parse_audit(text: str) -> AuditReport:
    s = text.strip()
    m = _JSON_FENCE.search(s)
    if m:
        s = m.group(1)
    else:
        start, end = s.find("{"), s.rfind("}")
        if start == -1 or end <= start:
            raise AuditError("no JSON object found in the auditor's reply")
        s = s[start : end + 1]
    try:
        return AuditReport.model_validate(json.loads(s))
    except (json.JSONDecodeError, ValidationError) as e:
        raise AuditError(f"audit JSON is invalid: {e}") from e


def render_audit_md(report: AuditReport) -> str:
    lines = ["# Audit report", "", report.summary, ""]
    if not report.findings:
        lines.append("No findings.")
    ordered = sorted(report.findings, key=lambda f: SEVERITY_ORDER.index(f.severity))
    for f in ordered:
        lines += [
            f"## {f.id} — {f.severity.upper()} — {f.location}",
            "",
            f"**Issue:** {f.issue}",
            "",
            f"**Failure scenario:** {f.failure_scenario}",
            "",
            f"**Remediation:** {f.remediation}",
            "",
        ]
        if f.verification:
            lines += [f"**Verify by:** {f.verification}", ""]
    return "\n".join(lines)
