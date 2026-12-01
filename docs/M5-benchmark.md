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

1. **For tasks like these, the hybrid costs Claude more than Claude doing the task alone** (2.2–2.3× the cost, ~2× the wall time). The cause is context loading, not output. Fitting the per-token prices to the reported costs (exact to the cent) gives, for Fable 5.2, $16/M for cache writes (every token added to a session's context: system prompt, tools, NeuGo's 15k-token CLAUDE.md, the prompt, each file read), $40/M for output and $0.20/M for cache reads. Cache writes are 71–97% of every call's cost, while output is only $0.02–0.50 per call. The hybrid loads context 2.2–2.4× as many times (T1: 128k tokens written vs 59k for Claude-only; T2: 164k vs 70k), because it starts two sessions, each paying the startup context; the planner explores more than an implementer would, since it must specify everything for another agent; and the auditor re-reads what the planner already read. What Gemini takes over (writing the edits) is the cheap part.
2. **Gemini-only spent $0 of Claude and was correct on both**, with somewhat thinner tests and docs. Claude stays available as the stall diagnoser, which costs ~$0.28 when needed (M3 live test).
3. The plan was not what avoided the T2 trap: all three modes avoided it.

## Recommendation

- **Default to Gemini-only** (`--size small`) for well-specified tasks, with debug escalation on. This is the mode that actually meets the goal of saving Claude tokens. Raise `small_max_files` (5 was too low for T1) and keep the sensitive-path halt.
- **Use the hybrid only where planning earns its cost:** ambiguous or cross-cutting work, sensitive areas (auth, payments), or tasks large enough that implementation output dominates exploration. That case is **not yet measured**: the next benchmark should be a bigger feature task.
- **When Claude quota isn't the constraint, Claude-only beats the hybrid** on cost, time and quality for small work.
- Cheaper hybrid options to try: cap plan length, run the audit only when the diff is large or touches sensitive paths, or make the audit opt-in.

## Follow-up (2026-11-30): audit in the planner's session

`claude.audit_session: plan` runs the audit by resuming the planner's session (if the plan ended under `audit_resume_max_age_s` ago, default 50 min, so the 1-hour prompt cache is still warm). The repo context the planner loaded is then a $0.20/M cache read instead of a $16/M write, and the prompt drops the plan (it's already in context). Both hybrid tasks were re-run with it from the same base commits.

The account's default model changed from Fable 5.2 to Opus 5.5 between the two runs (Opus 5.5 fits $8/M write, $20/M output, $0.20/M read: half the price). To compare like with like, every call below is priced at Fable 5.2 rates from its token counts.

| | T1 fresh audit | T1 resumed audit | T2 fresh audit | T2 resumed audit |
| --- | --- | --- | --- | --- |
| Context written | 54.7k | 19.3k | 76.3k | 10.6k |
| Context read | 67k | 339k | 156k | 95k |
| Turns | 4 | 4 | 12 | 1 |
| **Audit cost (Fable rates)** | $0.91 | **$0.45** | $1.40 | **$0.23** |
| **Hybrid total (Fable rates)** | $2.48 | **$1.69** | $3.37 | **$2.15** |
| Claude-only | $1.15 | | $1.45 | |
| Hybrid / Claude-only | 2.2× | **1.5×** | 2.3× | **1.5×** |

(T1's total also dropped because the plan no longer needed a YAML revision; the audit alone saved $0.46.)

Both runs succeeded. Findings:

- **T1:** the resumed audit raised two real medium findings: the queue card's `dayAndTime` and the calendar's accessibility label have no test pinning their text. These are exactly the gaps T2 was written to close. The earlier fresh T1 audit predates the acceptance-criteria step in the auditor prompt, so it isn't a fair comparison.
- **T2:** both audits raised the same single low finding (no automated test proves the lint rule fires or that the colour ban survives). The resumed audit did it in one turn, without opening any file, working from the diff and what it learned while planning. That is the trade-off: a resumed auditor is reviewing against its own plan, with its own memory of the code, so it is less independent and may skip re-reading. Nothing was missed here, but n=1.

**Verdict:** auditing in the planner's session cuts the audit's cost by 50–85% and the hybrid's overhead over Claude-only from ~2.2× to ~1.5×. The hybrid still costs more than Claude-only on small tasks.

## At Opus 5.5 prices (what runs use from now on)

`claude.model` is now pinned to `claude-opus-5-5`. Its prices are exactly half of Fable 5.2's in every bucket, so every ratio above holds. The resumed-audit hybrid rows are real Opus runs; the other rows are Fable runs repriced from their token counts.

| Mode | T1 | T2 | vs Claude-only |
| --- | --- | --- | --- |
| Gemini-only (now the default) | $0 | $0 | — |
| Claude-only | $0.60 | $0.78 | 1× |
| Hybrid, audit resumes planner session (now the default for `large`) | $0.90 | $1.17 | 1.5× |
| Hybrid, fresh audit | $1.27 | $1.73 | 2.1–2.2× |

When Gemini-only's fix loop stalls, Claude's diagnosis costs about $0.14 (M3 test, repriced).

## Feature benchmark (2026-12-01): a vague task, all on Opus 5.5

Task: "Implement notifications for providers." NeuGo at `0c268d5`. The hybrid (`--size large`, with the plan checkpoint and web research) paused after planning with 7 open questions. The user accepted every default. Claude-only (`--solo`) got the same task plus those 7 decisions written out, so it did not pay to discover them. One run each.

| | Hybrid | Claude-only |
| --- | --- | --- |
| Outcome | pass (all 4 batches first try; audit 1 high + 2 medium; high remediated) | pass (first try) |
| **Claude cost** | **$2.70** (plan $1.60, audit $1.10) | **$5.07** (81 turns, one session) |
| Claude tokens | 26.7k out, 215k written, 2.2M read | 72.6k out, 189k written, 10.5M read |
| Machine time | 37 min (3.5 plan + 34 after approval) | 15 min |
| Change | 35 files, +1812/−140 | 35 files, +1532/−132 |
| Native / dependency changes | none (RNFB 26 pin respected) | none |
| Known issues left | 1 medium: patient Android channels changed from silent to sound on new installs (Notifee channels are silent without `sound`, and fixed once created) | none found at the audit's three points; handles iOS time-sensitive for the two breakthrough categories and documents the missing entitlement |

Notes:

- Claude-only's cost is 4× its exploration-only plan, as predicted: re-reading a growing context over 81 turns ($2.11) plus writing the code ($1.45 of output). The hybrid moved all of that to Gemini (about 135k output tokens across 5 calls).
- The audit ran in a fresh session ($1.10) because the plan was 174 minutes old by then (review wait plus implementation), past the prompt cache. A warm resume would have cost about $0.30.
- The hybrid's audit caught three real issues in Gemini's work, but `remediate_severities` defaults to critical/high, so the medium regression shipped. The high finding's fix also fixed one medium as a side effect.
- Claude-only's quality was checked only at the audit's three points and by spot review, not with a full independent audit. The hybrid's result was fully audited.
- A first Claude-only attempt was killed by `claude.timeout_s: 900` (one session doing a whole feature takes longer); its cost was not recorded. The rerun used 5400.

**Verdict:** on a large, vague feature the hybrid cost about half of Claude-only in Claude usage ($2.70 vs $5.07), the reverse of the small-task result. Claude-only was 2.5× faster and, on this run, made fewer mistakes. To make the hybrid's quality match, remediate medium findings too (Gemini does that work, so it costs no Claude) and confirm the fixes (M4).

### Fair quality check: the same fresh audit on both final results

Both final trees (the hybrid's after remediation) were audited by the standard auditor prompt in a fresh Opus 5.5 session, against the task and the 7 decisions only, with no plan, since Claude-only had none. Each cost about $1. Every finding was then checked by hand, including Notifee's compiled Android code: a channel with no `sound` gets `setSound(null, null)`, so it is silent.

| Finding (as checked) | Hybrid | Claude-only |
| --- | --- | --- |
| Breaks existing behaviour: patient Android channels go from silent to sound on new installs | **yes (medium)**, missed by this audit, caught by the run's own audit | no |
| Quiet-hours time zone never re-synced after the phone's zone changes | **yes (medium)** | no: syncs on start/foreground (see next row) |
| Background zone sync shows an unprompted failure flash | n/a | **yes (medium)** |
| iOS foreground provider push ignores Ring (no sound) | no | **yes (medium)** |
| "Turn on notifications" does nothing in builds without a push provider | plausible (medium) | not flagged |
| Provider already online at sign-in is never asked for permission | flagged (medium) | same behaviour, not flagged |
| Ask happens even if Go online fails | — | low |
| **False positives** | 2 of 5: "vibrate/silent channels still ring" (marked high) and "type→category mapping undocumented" | 0 of 3 |

Result: both have about two real medium issues in the new feature. The hybrid's are worse in kind: it changed existing patient behaviour, and it lacks the zone re-sync. Claude-only is modestly better on quality.

The audit itself is unreliable at this size. Both diffs were over `audit_max_diff_chars` (80k) and were truncated, which likely explains the missed regression. And 2 of the hybrid's 5 findings were wrong. Had the false "high" been remediated automatically, Gemini would have changed the alert channels for no reason. So:

- audit per batch/milestone instead of one truncated diff at the end;
- verify each finding before remediating it, and confirm each fix afterwards (M4);
- then remediate medium findings too.

## Feature benchmark, round 2 (2026-12-01): hybrid with per-batch review (M4)

Same task, same base, approved with the same 7 decisions as answers. The run halted once, because the user's `yarn ios` build pushed the load to ~400 on 10 cores and jest timed out. That led to the load guard, the recheck on "unrelated" and `ai-work resume`, after which it resumed and succeeded. Machine time was ~70 min, excluding the halt.

| | Hybrid v1 (final audit) | Hybrid v2 (per-batch review) | Claude-only |
| --- | --- | --- | --- |
| Claude cost | $2.70 | $6.13 ($4.98 without the overload diagnosis $0.65 and the answers revision $0.50) | $5.07 |
| of which review | $1.10 (1 audit) | $3.38 (4 audits $2.50 + 4 verifications $0.88) | — |
| Machine time | 37 min | ~70 min | 15 min |
| Review findings in-run | 1 high, 2 medium (high fixed) | 5, all low (none sent) | — |

Verified issues in the final result (same fresh audit, every finding checked by hand):

- **Hybrid v2:**
  - high: foreground pushes read the provider's alert prefs from a cache that only the two prefs screens keep alive (60 s), so a provider who turned Ring off still gets ring+vibrate while the app is open;
  - high: after enabling notifications in phone Settings, the device is never registered for push until restart;
  - medium: admin pushes have no deep link (decision 6);
  - medium: quiet-hours time zone never re-synced (decision 3);
  - 2 low.
  - It avoided v1's patient-channel regression, and plays the iOS Ring sound.
- **Claude-only** gets both highs right: it uses the server-chosen channel, and re-registers on return from Settings when permission is granted.

Conclusions:

1. **Per-batch review did not raise quality here and cost 3× the single audit.** Its blind spot is integration across batches. Both highs come from code in one batch (the push resolver, the settings screen) relying on behaviour defined in another (cache lifetime, registration). Each batch looked fine alone; all 5 in-run findings were low.
2. **Implementation variance dominates.** Two hybrid runs of the same plan-and-task differed more from each other than either did from Claude-only, and in different places. n=1 per cell can't separate the pipeline from luck.
3. **Claude-only made the better design calls at the judgement-heavy points** in both comparisons. It also did the whole thing for $5.07 on Opus.
4. Waste fixed: findings below the remediation bar are no longer verified ($0.88 here).
