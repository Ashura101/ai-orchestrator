# ai-orchestrator

> **This project failed to meet its core requirement.** Using Gemini (Antigravity CLI) as the coding agent and Claude as the judgement layer did **not** save Claude tokens at comparable quality on the work it was built for: vague, feature-sized tasks. For that work, use Claude on its own.

## Why it failed (v0.2.0 findings)

Measured on NeuGo (React Native) with Claude Opus 5.5. Claude cost is the API-equivalent figure Claude Code reports, which is a proxy for seat usage. Full data: [`docs/M5-benchmark.md`](docs/M5-benchmark.md).

**Vague feature** ("Implement notifications for providers", 34–35 files, ~1,500–2,000 lines):

| | Hybrid, one final audit | Hybrid, review per batch | Claude only |
| --- | --- | --- | --- |
| Claude cost | $2.70 | $6.13 | $5.07 |
| Machine time | 37 min | ~70 min | **15 min** |
| Verified high issues left | 0 | 2 | **0** |
| Verified medium issues left | 2–3, incl. a regression to existing patient behaviour | 2 | 2 |

**Small, well-specified tasks** (a 7-file refactor; an ESLint rule plus tests):

| | Hybrid | Claude only | Gemini only |
| --- | --- | --- | --- |
| Claude cost | $0.90–1.73 | $0.60–0.78 | **$0** |
| Result | correct | correct, best tests | correct, thinner tests |

The reasons:

1. **What costs Claude is loading context, not writing code.** About 70–97% of every call's cost is reading the repo into the session. The hybrid still makes Claude explore the repo to plan, and again to review. It only removes the cheap part, the code output. On small tasks, plan plus audit cost Claude 1.5–2.2× what Claude doing the whole task cost.
2. **On vague features, the saving comes from cutting review, and that cuts quality.** The cheapest hybrid used about half of Claude-only's usage, but the code was worse and took 2.5× longer.
3. **Adding review didn't buy the quality back.** Reviewing each batch, verifying every finding and confirming every fix cost more than Claude-only ($6.13 vs $5.07) and still left two high-severity bugs. Each batch looked fine on its own; the bugs sat where one batch relied on another.
4. **Splitting judgement from implementation loses the judgement where it counts.** The planner doesn't write the code and the implementer doesn't have the judgement. In both comparisons Claude-only made the better calls on the hard parts: Android channel semantics, re-registering for push after a permission change, the iOS Time Sensitive entitlement.
5. **Gemini's output varies a lot between runs, and review can't reliably catch it.** Two hybrid runs of the same task failed in different places. The audits also produced false positives (2 of 5 in one audit, including one marked high) and missed a known regression when a large diff was truncated.

**What did work:**

- **Gemini-only for small, well-specified tasks**: no Claude at all, and correct on both tasks.
- **The orchestration around any agent**:
  - an isolated git worktree, so your repo is never touched;
  - a macOS sandbox wall for the agent;
  - the project's own checks, with a fix loop;
  - Claude stall diagnosis;
  - `resume`, and a wait while the machine is overloaded;
  - a final report.
- **The plan checkpoint**: Claude lists open questions with recommended defaults before any code is written. This was the most useful single output, and it works just as well in front of Claude-only.

**Recommendation:**

- Vague or feature-sized work: Claude only (`run --solo`), ideally after a plan-and-questions checkpoint. About $5 per feature on Opus 5.5.
- Small, well-defined jobs: Gemini only (`--size small`).
- The hybrid (`--size large`) is worth using only when Claude quota is the hard limit and you will review the result yourself.

**Caveats:** one run per setup, one repo, one feature task and two small tasks. The direction was the same in every comparison; the exact ratios are not reliable.

Untested idea: reverse the roles, with Claude implementing and Gemini reviewing. Reviews would cost no Claude.

---

## Original README (v0.1.0)

The design as built and tested. Everything below still works as described.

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

### Setup

```bash
cd ~/Documents/Tool/ai-orchestrator
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
ln -s "$PWD/.venv/bin/ai-work" ~/.local/bin/ai-work   # optional: put ai-work on PATH
```

Requires `claude` (logged in) and `agy` (signed in once interactively) on PATH.

### Use

```bash
cd ~/Documents/Work/NeuGo
ai-work --config ~/Documents/Tool/ai-orchestrator/examples/neugo.ai-work.yaml run "Add X" [--size large] [--mock]
ai-work approve [run-id] [--answers "1: ..., 2: ..." | --answers-file f.md]   # continue a paused large run
ai-work resume [run-id]   # continue a halted run from the batch it stopped in
ai-work status            # latest run
ai-work list
```

`--mock` runs the whole pipeline with scripted agents: no model calls, good for checking config and verification commands.

### Where things go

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

### Safety model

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

### Status

- **M1 (done):** CLI, worktree isolation, state/event log, adapters + mocks, full mocked pipeline, tests.
- **M2 (done):** first live run on NeuGo (7-file refactor, succeeded first try). Follow-ups shipped: quoted front matter + YAML repair, per-criterion audit step, per-call cost on resumed sessions.
- **M3 (done):** agy containment (sandbox-exec + deny rules + repo fingerprint), failure signatures from check output (no JUnit setup needed), Claude debug escalation with a guided fix (verified live: forced stall, Claude found the planted bug plus one more, Gemini applied the fix, $0.28).
- **M5 (done, see `docs/M5-benchmark.md`):** `run --solo` runs a Claude-only baseline (Claude does the whole task with edit + shell tools, inside the same write wall; same checks and fix loop, no plan/audit/escalation). `--base <rev>` reruns a task from the commit an earlier run started on.
- **After M5:** `small` is the default mode (`default_size` in config), with `small_max_files: 15`. The audit resumes the planner's session (`claude.audit_session: plan`, 50–85% cheaper audits). Claude is pinned to Opus 5.5 (`claude.model`).
- **M4 (done):** per-batch review; each finding is verified before remediation (false ones are rejected with evidence), medium findings are remediated too, and Claude confirms every fix (≤2 rounds; an unfixed critical/high halts the run). `FINAL_REPORT.md` lists every finding with its verdict and status. `audit_mode: final` keeps a single end-of-run review.

Run tests: `.venv/bin/pytest -q`
