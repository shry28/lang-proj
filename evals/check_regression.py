"""GitHub Actions regression gate for agent evals.

Fails with non-zero exit code if:
- pass@1 drops below the baseline, OR
- median run cost jumps by more than 15%.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "evals"))

from test_eval_suite import run_and_write_report

MAX_COST_INCREASE_RATIO = 0.15


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, default=ROOT / "evals" / "baseline.json")
    parser.add_argument("--report", type=Path, default=ROOT / "reports" / "latest_eval.json")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="ci_eval_") as tmp:
        current = run_and_write_report(args.report, Path(tmp))

    print(f"Current eval report: pass@1={current['pass_at_1']:.2%}, median_cost=${current['median_cost_usd']:.6f}")

    if not args.baseline.exists():
        print(f"No baseline found at {args.baseline}; run with current report saved as baseline.")
        return 0

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    base_pass = float(baseline["pass_at_1"])
    base_cost = float(baseline["median_cost_usd"])

    failed = False
    if current["pass_at_1"] < base_pass:
        print(f"REGRESSION: pass@1 dropped from {base_pass:.2%} to {current['pass_at_1']:.2%}")
        failed = True

    if base_cost > 0:
        cost_jump = (current["median_cost_usd"] - base_cost) / base_cost
        if cost_jump > MAX_COST_INCREASE_RATIO:
            print(
                f"REGRESSION: median cost jumped {cost_jump:.1%} "
                f"(${base_cost:.6f} -> ${current['median_cost_usd']:.6f}, max allowed +15%)"
            )
            failed = True

    if failed:
        return 1
    print("OK: No regressions detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
