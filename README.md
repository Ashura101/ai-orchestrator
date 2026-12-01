# ai-orchestrator

Splits coding work between **Claude Code** and **Antigravity CLI** (Gemini), to save Claude usage. A deterministic Python orchestrator decides stage order, retries, budgets and when to stop.

```
small (default):  Gemini implements → verify (Gemini fixes, ≤3 tries; if stuck, Claude diagnoses read-only
                  and Gemini applies its fix once) → FINAL_REPORT.md
                  (halts if it changes more than small_max_files files or touches sensitive paths)
large:            Claude plans (read-only, with web research) → pause: you read FEATURE_PLAN.md and answer
                  its open questions (`ai-work approve`) → for each batch: Gemini implements → verify/fix
                  → Claude reviews that batch's diff → Claude re-checks each finding and drops false ones
                  → Gemini fixes confirmed critical/high/medium findings → Claude confirms each fix
                  (≤2 rounds; an unfixed critical/high halts) → final verify → FINAL_REPORT.md
```

**Which mode:** `large` for vague or feature-sized work: on a vague feature (docs/M5-benchmark.md) it used about half the Claude of Claude doing it alone. `small` for well-specified small jobs: it used no Claude on the M5 small tasks. A project's config can set `default_size`; NeuGo's example sets `large`.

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
ai-work --config ~/Documents/Tool/ai-orchestrator/examples/neugo.ai-work.yaml run "Add X" [--size large] [--mock]
ai-work approve [run-id] [--answers "1: ..., 2: ..." | --answers-file f.md]   # continue a paused large run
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
| `DEBUG_<label>.md` | Claude's diagnosis when a fix loop got stuck |
| `checks/` | Output of every verification run |
| `agy-sandbox.sb` | The macOS sandbox profile agy ran under |
| `agents/NN-<agent>-<role>.json` | Each agent call's prompt, reply and raw JSON |
| `FINAL_REPORT.md` | Outcome, checks, findings, token usage, and how to keep or discard the changes |

Agents never commit. To keep a run's changes, commit in the worktree and merge the branch.

## Safety model

- Claude: `--allowedTools Read,Grep,Glob` plus `--disallowedTools` for every write/exec tool. `ANTHROPIC_API_KEY` is stripped so your logged-in seat is used.
- Gemini (verified with live escape tests in M3):
  - **macOS:** agy runs under `sandbox-exec` with a profile that denies writes anywhere in `$HOME` except the worktree, its git metadata, `~/.gemini` (minus agy's own settings file) and `~/Library/Caches`. This covers agy's file tools *and* every shell command it runs. agy's own `--sandbox` can't nest inside it, and wouldn't help: it lets commands write anywhere in `$HOME`. If a tool agy runs needs another writable path, add it to `gemini.extra_writable`.
  - **All platforms:** per-session `--settings` deny rules stop agy's file tools writing outside the worktree. Elsewhere than macOS, agy's `--sandbox` is used for commands, which does **not** stop them writing in `$HOME`.
  - After every Gemini call the orchestrator fingerprints your repo and puts a warning in the report if it changed (also triggered if you edit your repo mid-run).
  - Reads and network are not restricted.
- Every batch: changed files are compared against the plan's `files`; anything outside halts the run.
- Only the orchestrator's own verification run counts.
- Fix loop: failures go back to the same Gemini session. If an attempt leaves exactly the same failures (parsed from jest/tsc/eslint output, line numbers ignored), or attempts run out, Claude diagnoses read-only and either gives Gemini one guided fix or halts with "plan problem" / "unrelated failure".
- Budgets: Claude calls per run, fix attempts per batch, plan revisions, `debug_escalation` on/off.

## Status

- **M1 (done):** CLI, worktree isolation, state/event log, adapters + mocks, full mocked pipeline, tests.
- **M2 (done):** first live run on NeuGo (7-file refactor, succeeded first try). Follow-ups shipped: quoted front matter + YAML repair, per-criterion audit step, per-call cost on resumed sessions.
- **M3 (done):** agy containment (sandbox-exec + deny rules + repo fingerprint), failure signatures from check output (no JUnit setup needed), Claude debug escalation with a guided fix (verified live: forced stall, Claude found the planted bug plus one more, Gemini applied the fix, $0.28).
- **M5 (done, see `docs/M5-benchmark.md`):** `run --solo` runs a Claude-only baseline (Claude does the whole task with edit + shell tools, inside the same write wall; same checks and fix loop, no plan/audit/escalation). `--base <rev>` reruns a task from the commit an earlier run started on.
- **After M5:** `small` is the default mode (`default_size` in config), with `small_max_files: 15`. The audit resumes the planner's session (`claude.audit_session: plan`, 50–85% cheaper audits). Claude is pinned to Opus 5.5 (`claude.model`).
- **M4 (done):** per-batch review; each finding is verified before remediation (false ones are rejected with evidence), medium findings are remediated too, and Claude confirms every fix (≤2 rounds; an unfixed critical/high halts the run). `FINAL_REPORT.md` lists every finding with its verdict and status. `audit_mode: final` keeps a single end-of-run review.

Run tests: `.venv/bin/pytest -q`
