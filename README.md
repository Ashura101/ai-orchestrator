# ai-orchestrator

Splits coding work between **Claude Code** (plans and audits, read-only) and **Antigravity CLI** (implements), to save Claude usage. A deterministic Python orchestrator decides stage order, retries, budgets and when to stop.

```
large:  Claude plan → Gemini implements each batch → orchestrator verifies (Gemini fixes, ≤3 tries)
        → Claude audit → Gemini fixes critical/high findings → final verify → FINAL_REPORT.md
small:  Gemini implements → verify → FINAL_REPORT.md   (halts if it grows or touches sensitive paths)
```

## Setup

```bash
cd ~/Documents/Tool/ai-orchestrator
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
ln -s "$PWD/.venv/bin/ai-work" ~/.local/bin/ai-work   # optional: put ai-work on PATH
```

Requires `claude` (logged in) and `agy` (signed in once interactively) on PATH.

## Use

```bash
cd ~/Documents/Work/NeuGo
ai-work --config ~/Documents/Tool/ai-orchestrator/examples/neugo.ai-work.yaml run "Add X" [--size small] [--mock]
ai-work status            # latest run
ai-work list
```

`--mock` runs the whole pipeline with scripted agents: no model calls, good for checking config and verification commands.

## Where things go

Each run lives in `~/.ai-work/runs/<repo>/<run-id>/`:

| Path | What |
| --- | --- |
| `worktree/` | Git worktree on branch `ai-work/<run-id>`, created from HEAD. All agent edits happen here. Your repo is never modified. |
| `state.json` | Current run state |
| `events.jsonl` | Append-only event log |
| `FEATURE_PLAN.md`, `AUDIT_REPORT.md`, `audit.json` | Artifacts |
| `agents/NN-<agent>-<role>.json` | Each agent call's prompt, reply and raw JSON |
| `FINAL_REPORT.md` | Outcome, checks, findings, token usage, and how to keep or discard the changes |

Agents never commit. To keep a run's changes, commit in the worktree and merge the branch.

## Safety model

- Claude: `--allowedTools Read,Grep,Glob` plus `--disallowedTools` for every write/exec tool. `ANTHROPIC_API_KEY` is stripped so your logged-in seat is used.
- Gemini: `--mode accept-edits --sandbox` in the worktree. **Known gap:** `--sandbox` only restricts terminal commands; agy's file tool can write outside the worktree (found in M0). Containment is an M3 task, so don't leave real runs unattended yet.
- Every batch: changed files are compared against the plan's `files`; anything outside halts the run.
- Only the orchestrator's own verification run counts.
- Budgets: Claude calls per run, fix attempts per batch, plan revisions.

## Status

- **M1 (done):** CLI, worktree isolation, state/event log, adapters + mocks, full mocked pipeline, tests.
- **M2 (done):** first live run on NeuGo (7-file refactor, succeeded first try). Follow-ups shipped: quoted front matter + YAML repair, per-criterion audit step, per-call cost on resumed sessions.
- **M3:** Claude debug escalation, error signatures from JUnit output, agy containment.
- **M4:** per-finding remediation confirmation.
- **M5:** Claude-only vs hybrid benchmark.

Run tests: `.venv/bin/pytest -q`
