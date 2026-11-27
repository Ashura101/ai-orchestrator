# M5 benchmark: hybrid vs Claude-only vs Gemini-only

Run on 2026-11-27 against NeuGo (React Native). One run per cell, so treat the
numbers as indicative, not statistically solid. Claude cost is the API-equivalent
estimate Claude Code reports (the seat is not billed per token). Gemini runs on a
personal account, so its tokens are shown but not priced.

## Tasks

Both are well-specified, small-to-medium changes with a clear "done" signal.

- **T1, refactor (7 files):** move five inline weekday `toLocaleDateString` calls in the provider pods into `shared/format`, reusing existing helpers where they produce the same text. Base `8d95404`. Lint optional.
- **T2, lint rule + tests (4 files):** ban inline date formatting in `pods/**` with ESLint without disturbing existing rules, and pin two display strings with tests. Base `4d877ce`. Lint required. T2 contains a trap: a second `no-restricted-syntax` override *replaces* the first, silently dropping the colour-literal ban in `pods/`.

## Modes

| Mode | Command | Claude does | Gemini does |
| --- | --- | --- | --- |
| Hybrid | `run` (large) | plan + audit (read-only) | implements |
| Claude-only | `run --solo` | everything (edits + shell, sandboxed) | nothing |
| Gemini-only | `run --size small` | only a diagnosis if the fix loop stalls | everything |

All three share the worktree, the orchestrator's checks (tsc, jest, eslint) and the fix loop.

## Results

| | T1 hybrid | T1 Claude-only | T1 Gemini-only | T2 hybrid | T2 Claude-only | T2 Gemini-only |
| --- | --- | --- | --- | --- | --- | --- |
| Outcome | pass | pass | pass | pass | pass | pass (1 fix attempt*) |
| **Claude cost** | $2.48 | $1.15 | **$0** | $3.37 | $1.45 | **$0** |
| Claude calls | 3 | 1 | 0 | 2 | 1 | 0 |
| Claude output tokens | 9.1k | 3.7k | 0 | 16.2k | 5.6k | 0 |
| Gemini tokens (incl. cache) | 453k | 0 | 386k | 421k | 0 | 2.1M |
| Wall time | 541s | 251s | 297s | 558s | 267s | ~490s* |
| Avoided T2 trap | n/a | n/a | n/a | yes | yes | yes |

\* The Mac went to sleep during T2 Gemini-only's first test run (jest reported 941s for a ~45s suite). The resulting timeouts in an unrelated suite caused the one fix attempt, which changed nothing, and inflated the wall time to 1385s. ~490s is the time without the sleep (and still includes the needless fix attempt). Runs now hold a `caffeinate` assertion.

### Quality (reviewed by hand; lint probes run against every T2 result)

- **T1:** all three made the same five correct replacements and avoided the comma trap (`formatDayDate` would add a comma on the queue card). Claude-only added the strongest test (pins the helper's output against the old inline call); Gemini-only's test and guide update are the thinnest (one assertion, one guide line).
- **T2:** all three kept the colour-literal ban in `pods/` and flagged all four probe patterns; tests, `shared/` and `src/` unaffected. Claude-only also covered computed access (`d['toLocaleString']()`). Hybrid and Claude-only commented *why* the colour selectors are repeated; Gemini-only did not. Gemini-only's calendar test mocks `Date.now` around the full screen instead of rendering the component, which works but is heavier.

## Findings

1. **For tasks like these, the hybrid costs Claude more than Claude doing the task alone** (2.2–2.3× the cost, ~2× the wall time). The architect must explore the repo *and* write a long plan (5–12k output tokens, the most expensive kind), and the audit re-reads the change. A small refactor's implementation output is tiny by comparison, so there is nothing for Gemini to save.
2. **Gemini-only spent $0 of Claude and was correct on both**, with somewhat thinner tests and docs. Claude stays available as the stall diagnoser, which costs ~$0.28 when needed (M3 live test).
3. The plan was not what avoided the T2 trap: all three modes avoided it.

## Recommendation

- **Default to Gemini-only** (`--size small`) for well-specified tasks, with debug escalation on. This is the mode that actually meets the goal of saving Claude tokens. Raise `small_max_files` (5 was too low for T1) and keep the sensitive-path halt.
- **Use the hybrid only where planning earns its cost:** ambiguous or cross-cutting work, sensitive areas (auth, payments), or tasks large enough that implementation output dominates exploration. That case is **not yet measured**: the next benchmark should be a bigger feature task.
- **When Claude quota isn't the constraint, Claude-only beats the hybrid** on cost, time and quality for small work.
- Cheaper hybrid options to try: cap plan length, run the audit only when the diff is large or touches sensitive paths, or make the audit opt-in.
