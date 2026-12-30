"""Demo: prove the GitHub Actions regression gate catches & blocks a bad prompt/model change.

Run:
    uv run python scripts/demo_regression_gate.py
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_COST_INCREASE_RATIO = 0.15


def check_gate(baseline: dict, candidate: dict) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if candidate["pass_at_1"] < baseline["pass_at_1"]:
        reasons.append(
            f"pass@1 dropped from {baseline['pass_at_1']:.1%} to {candidate['pass_at_1']:.1%}"
        )
    if baseline["median_cost_usd"] > 0:
        jump = (candidate["median_cost_usd"] - baseline["median_cost_usd"]) / baseline["median_cost_usd"]
        if jump > MAX_COST_INCREASE_RATIO:
            reasons.append(
                f"median cost jumped +{jump:.1%} "
                f"(${baseline['median_cost_usd']:.6f} -> ${candidate['median_cost_usd']:.6f}, limit +15%)"
            )
    return (len(reasons) == 0), reasons


def main() -> int:
    baseline_path = ROOT / "evals" / "baseline.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))

    # Simulated regressed prompt/model PR: weaker patch accuracy + verbose token bloat (+38% cost).
    regressed_candidate = {
        "n_cases": baseline["n_cases"],
        "pass_at_1": round(max(baseline["pass_at_1"] - 0.2, 0.0), 4),
        "median_cost_usd": round(baseline["median_cost_usd"] * 1.38, 6),
    }

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "regressed_eval.json"
        out.write_text(json.dumps(regressed_candidate, indent=2), encoding="utf-8")

    passed, reasons = check_gate(baseline, regressed_candidate)
    print("=== CI REGRESSION GATE SIMULATION ===")
    print(f"Baseline : pass@1={baseline['pass_at_1']:.1%}, median_cost=${baseline['median_cost_usd']:.6f}")
    print(f"Candidate: pass@1={regressed_candidate['pass_at_1']:.1%}, median_cost=${regressed_candidate['median_cost_usd']:.6f}")
    print(f"Gate Passed?: {passed}")
    for r in reasons:
        print(f"  [BLOCKED] {r}")

    assert not passed, "Regression gate MUST block a degraded prompt/model change!"
    print("\nSUCCESS: CI gate caught and blocked the regressed prompt/model change!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
