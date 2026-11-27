from ai_orchestrator.signatures import items, signature
from ai_orchestrator.verification import CheckResult


def _r(name, out, code=1, status="failed", required=True):
    return CheckResult(name=name, command="x", required=required, status=status, exit_code=code,
                       duration_s=1.0, output_tail=out)


JEST = """
FAIL shared/format/format.test.ts (5.1 s)
  ● formatWeekday: the short weekday name, local day

    expect(received).toBe(expected) // Object.is equality

      at Object.toBe (shared/format/format.test.ts:83:48)

  ● shifts format › weekdayAndDay › uppercases

  ● Console

    console.warn
PASS pods/provider/shifts/format.test.ts
Tests:       2 failed, 46 passed, 48 total
Time:        18.427 s
"""

TSC = """shared/format/index.ts(45,3): error TS2322: Type 'number' is not assignable to type 'string'.
pods/provider/queue/components/cards.tsx(22,6): error TS2304: Cannot find name 'formatWeekday'.
"""

ESLINT = """
/Users/me/wt/pods/provider/shifts/format.ts
  1:20  error  'formatShortDate' is defined but never used  @typescript-eslint/no-unused-vars

/Users/me/wt/shared/format/index.ts
  9:1  error  Unexpected console statement  no-console

✖ 2 problems (2 errors, 0 warnings)
"""


def test_jest_items():
    assert items(_r("tests", JEST)) == {
        "jest:FAIL shared/format/format.test.ts",
        "jest:formatWeekday: the short weekday name, local day",
        "jest:shifts format › weekdayAndDay › uppercases",
    }


def test_tsc_items_ignore_line_numbers():
    moved = TSC.replace("(45,3)", "(51,3)").replace("(22,6)", "(23,6)")
    assert items(_r("typecheck", TSC)) == items(_r("typecheck", moved)) == {
        "tsc:shared/format/index.ts:TS2322", "tsc:pods/provider/queue/components/cards.tsx:TS2304"}


def test_eslint_items():
    assert items(_r("lint", ESLINT)) == {
        "eslint:/Users/me/wt/pods/provider/shifts/format.ts:@typescript-eslint/no-unused-vars",
        "eslint:/Users/me/wt/shared/format/index.ts:no-console",
    }


def test_generic_output_ignores_timings_and_numbers():
    a = items(_r("custom", "Checking...\nfound 3 problems in 1.2s\nFAILED"))
    b = items(_r("custom", "Checking...\nfound 4 problems in 0.9s\nFAILED"))
    c = items(_r("custom", "Checking...\nmissing config file\nFAILED"))
    assert a == b and a != c


def test_signature_covers_failed_required_checks_only():
    sig = signature([_r("typecheck", TSC), _r("tests", "", 0, "passed"), _r("lint", ESLINT, required=False)])
    assert sig == {"typecheck|tsc:shared/format/index.ts:TS2322",
                   "typecheck|tsc:pods/provider/queue/components/cards.tsx:TS2304"}
