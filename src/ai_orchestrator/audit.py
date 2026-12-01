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


class Verdict(BaseModel):
    id: str
    verdict: Literal["confirmed", "rejected"]
    evidence: str = ""
    severity: Severity | None = None  # the verifier may re-grade a confirmed finding

    @field_validator("verdict", "severity", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.lower() if isinstance(v, str) else v


class Verdicts(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)


class FixCheck(BaseModel):
    id: str
    status: Literal["fixed", "not_fixed"]
    evidence: str = ""

    @field_validator("status", mode="before")
    @classmethod
    def _norm(cls, v: object) -> object:
        return v.lower().replace(" ", "_").replace("-", "_") if isinstance(v, str) else v


class FixChecks(BaseModel):
    checks: list[FixCheck] = Field(default_factory=list)
    new_findings: list[Finding] = Field(default_factory=list)  # problems the remediation introduced


class FindingRecord(BaseModel):
    """One finding's life in a run: reported, verified, sent for remediation, confirmed fixed."""

    id: str
    review: str  # which review found it: a batch id, or "final"
    severity: Severity
    location: str
    issue: str
    verdict: Literal["confirmed", "rejected", "unverified"] = "unverified"
    verify_evidence: str = ""
    status: Literal["open", "fixed", "not_sent", "rejected"] = "open"
    fix_evidence: str = ""
    rounds: int = 0


def _json_object(text: str, what: str) -> dict:
    s = text.strip()
    m = _JSON_FENCE.search(s)
    if m:
        s = m.group(1)
    else:
        start, end = s.find("{"), s.rfind("}")
        if start == -1 or end <= start:
            raise AuditError(f"no JSON object found in the {what} reply")
        s = s[start : end + 1]
    try:
        return json.loads(s)
    except json.JSONDecodeError as e:
        raise AuditError(f"{what} JSON is invalid: {e}") from e


def _parse(model, text: str, what: str):
    try:
        return model.model_validate(_json_object(text, what))
    except ValidationError as e:
        raise AuditError(f"{what} JSON is invalid: {e}") from e


def parse_audit(text: str) -> AuditReport:
    return _parse(AuditReport, text, "auditor's")


def parse_verdicts(text: str) -> Verdicts:
    return _parse(Verdicts, text, "verifier's")


def parse_fix_checks(text: str) -> FixChecks:
    return _parse(FixChecks, text, "fix confirmation")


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
