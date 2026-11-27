"""Claude's diagnosis when the implementer's fix loop is stuck."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ValidationError, field_validator

from .audit import _JSON_FENCE


class DiagnosisError(ValueError):
    pass


class Diagnosis(BaseModel):
    verdict: Literal["fix", "plan_problem", "unrelated"]
    root_cause: str
    instructions: str = ""

    @field_validator("verdict", mode="before")
    @classmethod
    def _norm(cls, v: str) -> str:
        return str(v).strip().lower().replace("-", "_").replace(" ", "_")


def parse_diagnosis(text: str) -> Diagnosis:
    s = text.strip()
    m = _JSON_FENCE.search(s)
    if m:
        s = m.group(1)
    else:
        start, end = s.find("{"), s.rfind("}")
        if start == -1 or end <= start:
            raise DiagnosisError("no JSON object found in the debugger's reply")
        s = s[start : end + 1]
    try:
        d = Diagnosis.model_validate(json.loads(s))
    except (json.JSONDecodeError, ValidationError) as e:
        raise DiagnosisError(f"diagnosis JSON is invalid: {e}") from e
    if d.verdict == "fix" and not d.instructions.strip():
        raise DiagnosisError("verdict is fix but instructions are empty")
    return d
