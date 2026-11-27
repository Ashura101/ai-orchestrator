"""FEATURE_PLAN parsing and validation.

A plan is YAML front matter (machine-checked) followed by Markdown (for humans
and the implementer). The orchestrator only validates structure; it cannot judge
whether the plan is good.
"""

from __future__ import annotations

import fnmatch
import re

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator


class PlanError(ValueError):
    pass


def matches_any(path: str, patterns: list[str]) -> bool:
    return any(path == p or fnmatch.fnmatch(path, p) for p in patterns)


def out_of_scope(changed: list[str], patterns: list[str]) -> list[str]:
    return [f for f in changed if not matches_any(f, patterns)]


class Batch(BaseModel):
    id: str
    goal: str
    files: list[str] = Field(min_length=1)


class PlanMeta(BaseModel):
    objective: str
    files: list[str] = Field(min_length=1)
    batches: list[Batch] = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> "PlanMeta":
        ids = [b.id for b in self.batches]
        if len(set(ids)) != len(ids):
            raise ValueError("batch ids must be unique")
        for b in self.batches:
            stray = [f for f in b.files if not matches_any(f, self.files)]
            if stray:
                raise ValueError(f"batch {b.id} lists files missing from top-level `files`: {stray}")
        return self


class Plan(BaseModel):
    meta: PlanMeta
    body: str
    raw: str
    is_small: bool = False


# `key: value` or `- value` lines whose value is plain text (not quoted, not a flow list/map).
_PLAIN_SCALAR = re.compile(r"^(\s*(?:- )?(?:[A-Za-z_]+:[ \t]+|- ))(?![\"'\[{|>&*!]|$)(.+?)\s*$")


def _quote_plain_scalars(front: str) -> str:
    """Best-effort repair for the most common model error: unquoted text containing `: ` or `#`."""
    out = []
    for line in front.splitlines():
        m = _PLAIN_SCALAR.match(line)
        if m and not line.lstrip().startswith("#"):
            value = m.group(2).replace("\\", "\\\\").replace('"', '\\"')
            line = f'{m.group(1)}"{value}"'
        out.append(line)
    return "\n".join(out)


_WRAPPING_FENCE = re.compile(r"^```[\w-]*\s*\n(.*)\n```\s*$", re.S)
_DELIM = re.compile(r"(?m)^---\s*$")


def parse_plan(text: str) -> Plan:
    s = text.strip()
    m = _WRAPPING_FENCE.match(s)
    if m:
        s = m.group(1).strip()
    first = _DELIM.search(s)
    if not first:
        raise PlanError("missing YAML front matter (a block between two `---` lines)")
    s = s[first.start():]
    parts = _DELIM.split(s, maxsplit=2)
    if len(parts) < 3:
        raise PlanError("front matter is not closed with a `---` line")
    try:
        data = yaml.safe_load(parts[1])
    except yaml.YAMLError as e:
        try:
            data = yaml.safe_load(_quote_plain_scalars(parts[1]))
        except yaml.YAMLError:
            raise PlanError(f"front matter is not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise PlanError("front matter must be a YAML mapping")
    try:
        meta = PlanMeta.model_validate(data)
    except ValidationError as e:
        raise PlanError(f"front matter failed validation: {e}") from e
    body = parts[2].strip()
    if len(body) < 50:
        raise PlanError("the Markdown body after the front matter is missing or too short")
    return Plan(meta=meta, body=body, raw=s)


def small_task_plan(task: str) -> Plan:
    note = "No architect plan: this is a small task. Keep the change minimal and local."
    return Plan(
        meta=PlanMeta(
            objective=task,
            files=["*"],
            batches=[Batch(id="b1", goal=task, files=["*"])],
            acceptance_criteria=["The task as stated is done and the configured checks pass."],
        ),
        body=note,
        raw=f"({note})",
        is_small=True,
    )
