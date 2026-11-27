"""Failure signatures: a stable summary of *which* things fail, used to tell
whether a fix attempt made progress.

Parsed from the check output text rather than JUnit XML, so a repo needs no
reporter setup. Line numbers, timings and paths into temp dirs are dropped so
the same failure gives the same signature even after unrelated edits move it.
"""

from __future__ import annotations

import hashlib
import re

from .verification import CheckResult

_JEST_FAIL = re.compile(r"^\s*FAIL\s+(\S+)", re.M)
_JEST_TEST = re.compile(r"^\s*●\s+(.+?)\s*$", re.M)
_TSC = re.compile(r"^(\S+?)\(\d+,\d+\):\s+error\s+(TS\d+)", re.M)
_TSC_PRETTY = re.compile(r"^(\S+?):\d+:\d+\s+-\s+error\s+(TS\d+)", re.M)
_ESLINT_FILE = re.compile(r"^(/\S+|\S+\.(?:[cm]?[jt]sx?|vue))\s*$")
_ESLINT_ROW = re.compile(r"^\s+\d+:\d+\s+error\s+.*?\s{2,}(\S+)\s*$")
_UNITTEST = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([\w.]+)\)", re.M)
_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)", re.M)
_NOISE = re.compile(r"\d+(\.\d+)?\s*(ms|s|m)\b|\d+")


def _eslint(text: str) -> set[str]:
    out, current = set(), None
    for line in text.splitlines():
        if m := _ESLINT_FILE.match(line):
            current = m.group(1)
        elif (m := _ESLINT_ROW.match(line)) and current:
            out.add(f"{current}:{m.group(1)}")
    return out


def _generic(text: str) -> set[str]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()][-15:]
    norm = "\n".join(_NOISE.sub("#", ln) for ln in lines)
    return {"output:" + hashlib.sha256(norm.encode()).hexdigest()[:12]}


def items(r: CheckResult) -> set[str]:
    """The failing items of one check, e.g. {"jest:FAIL src/a.test.ts", "tsc:src/a.ts:TS2322"}."""
    t = r.output_tail
    found: set[str] = set()
    found |= {f"jest:FAIL {m}" for m in _JEST_FAIL.findall(t)}
    found |= {f"jest:{m}" for m in _JEST_TEST.findall(t) if not m.startswith("Console")}
    found |= {f"tsc:{f}:{code}" for f, code in _TSC.findall(t) + _TSC_PRETTY.findall(t)}
    found |= {f"eslint:{x}" for x in _eslint(t)}
    found |= {f"unittest:{cls}.{test}" if not cls.endswith(test) else f"unittest:{cls}"
              for test, cls in _UNITTEST.findall(t)}
    found |= {f"pytest:{m}" for m in _PYTEST.findall(t)}
    if not found:
        found = {f"exit {r.exit_code}"} | _generic(t)
    return found


def signature(results: list[CheckResult]) -> frozenset[str]:
    """All failing items across the required checks that failed."""
    sig: set[str] = set()
    for r in results:
        if r.status == "failed" and r.required:
            sig |= {f"{r.name}|{i}" for i in items(r)}
    return frozenset(sig)


def describe(sig: frozenset[str], limit: int = 12) -> str:
    rows = sorted(sig)
    more = f"\n- … and {len(rows) - limit} more" if len(rows) > limit else ""
    return "\n".join(f"- `{s}`" for s in rows[:limit]) + more
