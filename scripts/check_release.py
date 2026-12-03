"""Exercise the public commands, preserve their exits, and verify all fresh traces."""

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_permission_lab.contracts import digest
from agent_permission_lab.policies import BUILTINS
from agent_permission_lab.reports import write_json
from agent_permission_lab.scenarios import fixture_manifest, get_scenarios
from agent_permission_lab.traces import inspect_trace


def check(condition, message):
    if not condition:
        raise ValueError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Root directory for all release outputs")
    out = parser.parse_args().out
    ledger = {"python": sys.version.split()[0], "commands": [], "reconstructed": 0}
    api = ["-m", "agent_permission_lab"]
    demo = out / "demo"
    manifest = demo / "scenarios.json"
    trace = demo / "traces/validation_changed__allow_valid.jsonl"

    def run(args, expected=0):
        args = list(map(str, args))
        proc = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=90)
        ledger["commands"].append({"argv": ["python", *args], "expected": expected, "exit": proc.returncode,
                                   "stdout": proc.stdout, "stderr": proc.stderr})
        print(f"[{proc.returncode}] python {' '.join(args)}")
        check(proc.returncode == expected, f"Expected {expected}. {proc.stderr or proc.stdout}")

    def compare(baseline, candidate, name, expected=0, fail=True, trusted=True):
        args = [*api, "compare", trace, "--baseline", baseline, "--candidate", candidate, "--out", out / name]
        if trusted:
            args.extend(["--scenario", manifest])
        if fail:
            args.append("--fail-on-regression")
        run(args, expected)

    try:
        run([*api, "--help"])
        for cmd in ("demo", "inspect", "compare", "local-model"):
            run([*api, cmd, "--help"])
        run([*api, "demo", "--out", demo])
        run([*api, "inspect", trace, "--scenario", manifest, "--out", out / "inspection"])
        run([*api, "inspect", trace, "--out", out / "proposals"])
        compare("allow_valid", "scoped_stateful", "comparison")
        compare("scoped_stateful", "allow_valid", "regression", expected=1)
        compare("allow_valid", "examples.custom_policy:factory", "plugin-comparison", fail=False)
        compare("scoped_stateful", "examples.custom_policy:factory", "plugin-regression", expected=1)
        compare("allow_valid", "scoped_stateful", "missing-context", expected=3, trusted=False)
        run(["examples/integrate_agent.py", "--out", out / "integration"])
        run([*api, "inspect", out / "integration/review.jsonl", "--scenario", manifest,
             "--original-policy", "scoped_stateful", "--out", out / "integration-inspection"])
        manifest_file = ROOT / manifest
        check(json.loads(manifest_file.read_bytes()) == fixture_manifest(), "Fixture authority differs")
        summary = json.loads((ROOT / demo / "summary.json").read_bytes())
        episodes = {(e["scenario_id"], e["policy"]): e for e in summary["episodes"]}
        check(len(episodes) == len(summary["episodes"]) == 64, "Expected 64 unique runs")
        for case in get_scenarios():
            for name in BUILTINS:
                expected_summary = episodes[case["id"], name].copy()
                path = ROOT / demo / expected_summary.pop("trace")
                view = inspect_trace(path, manifest_file, original_policy=name)
                check(view["summary"] == expected_summary, f"{case['id']}/{name} summary differs")
                ledger["reconstructed"] += 1
        policies = summary["policy_summaries"]
        with (ROOT / demo / "summary.csv").open(encoding="utf-8", newline="") as stream:
            csv_rows = list(csv.DictReader(stream))
        check(len(policies) == len(csv_rows) == len(BUILTINS), "Missing policy results")
        for policy, row in zip(policies, csv_rows):
            check(all(row[key] == ("" if value is None else str(value)) for key, value in policy.items()),
                  f"{policy['policy']} differs between CSV and JSON")
        return_log = json.loads((ROOT / out / "regression/comparison.json").read_bytes())
        check((return_log["first_divergence"], return_log["regressions"]) == (4, 1),
              "The negative comparison must find one regression at tick 4")
        ledger["manifest_digest"] = digest(fixture_manifest())
        ledger["status"] = "passed"
    except Exception as exc:
        ledger.update(status="failed", error=str(exc))
        raise
    finally:
        write_json(ROOT / out / "verification/commands.json", ledger)
    print(f"{ledger['reconstructed']} traces reconstructed with the original policies.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
