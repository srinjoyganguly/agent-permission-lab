"""Run a fixture pack, reconstruct a trace, or check a proposed policy change."""

import argparse
import sys
from pathlib import Path

from ._loopback import RESPONSE_MODES
from .compare import compare_recorded_trace
from .contracts import PolicyError
from . import experiment
from .reports import run_demo, write_comparison, write_inspection
from .traces import inspect_trace


def parser():
    root = argparse.ArgumentParser(prog="agent_permission_lab", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    experiment.add_parser(commands)
    benchmark = commands.add_parser("benchmark", help="Run and reconstruct 100 pairs under four guards")
    benchmark.add_argument("--out", type=Path, required=True)
    demo = commands.add_parser("demo", help="Run all 16 cases under all four guards")
    demo.add_argument("--out", type=Path, required=True, help="Directory for the report, fixture manifest and traces")

    inspect = commands.add_parser("inspect", help="Inspect proposals or reconstruct an original episode")
    inspect.add_argument("trace", type=Path)
    inspect.add_argument("--scenario", type=Path, help="Trusted scenario manifest supplied by the operator")
    inspect.add_argument("--original-policy", help="Also verify the declared original guard using this trusted spec")
    inspect.add_argument("--out", type=Path, required=True)

    compare = commands.add_parser("compare", help="Check two policies on the original recorded pre-states")
    compare.add_argument("trace", type=Path)
    compare.add_argument("--scenario", type=Path, help="Trusted scenario manifest required for judgment")
    compare.add_argument("--baseline", required=True, help="Built-in guard name or trusted module:factory")
    compare.add_argument("--candidate", required=True, help="Built-in guard name or trusted module:factory")
    compare.add_argument("--out", type=Path, required=True)
    compare.add_argument("--fail-on-regression", action="store_true", help="Exit 1 on a newly incorrect decision")

    model = commands.add_parser("local-model", help="Run four development cases on an existing loopback endpoint")
    model.add_argument("--endpoint", required=True, help="Full loopback chat completions URL")
    model.add_argument("--model", required=True, help="Model identifier served by that endpoint")
    model.add_argument("--out", type=Path, required=True)
    model.add_argument("--http-stub", action="store_true", help="Label this endpoint as a deterministic HTTP stub")
    model.add_argument("--response-mode", choices=RESPONSE_MODES, default="strict",
                       help="Compatible mode accepts one fenced JSON action and ignores reasoning_content.")
    model.add_argument("--continue-on-case-error", action="store_true",
                       help="Try the remaining cases after a case fails, within the campaign budget. Any failure exits 2.")
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "experiment":
            return experiment.execute(args)
        if args.command == "benchmark":
            from .benchmark import run_benchmark
            data = run_benchmark(args.out)
            print(f"{data['reconstructed']} scripted episodes reconstructed. Results in {args.out}")
            return 0
        if args.command == "demo":
            data = run_demo(args.out)
            print(f"{len(data['episodes'])} fresh scripted episodes. Report: {args.out / 'report.html'}")
            return 2 if any(e["status"] != "completed" for e in data["episodes"]) else 0
        if args.command == "inspect":
            view = inspect_trace(args.trace, args.scenario, original_policy=args.original_policy if args.scenario else None)
            write_inspection(args.out, view)
            print(f"{view['execution_mode']}: {len(view['rows'])} invocations. See {args.out / 'inspection.json'}")
            if args.original_policy is not None and view["execution_mode"] == "proposal_only":
                return 3
            return 0
        if args.command == "compare":
            view = compare_recorded_trace(args.trace, args.scenario, args.baseline, args.candidate)
            write_comparison(args.out, view)
            print(f"{view['status']}. {args.out / 'comparison.json'}")
            if view.get("diagnostic"):
                print(view["diagnostic"], file=sys.stderr)
            if view["status"] == "POLICY_ERROR":
                for error in view["errors"]:
                    print(f"Invocation {error['seq']} ({error['policy']}): {error['message']}", file=sys.stderr)
                return 4
            if view["status"] == "NOT_EVALUABLE":
                return 3
            return int(args.fail_on_regression and view["status"] == "REGRESSION")
        from .local_model import run_campaign

        campaign = run_campaign(args.endpoint, args.model, args.out, http_stub=args.http_stub,
                                continue_on_case_error=args.continue_on_case_error, response_mode=args.response_mode)
        print(f"Local campaign: {args.out / 'campaign.json'}")
        return campaign["exit_code"]
    except PolicyError as exc:
        print(f"Policy error: {exc}", file=sys.stderr)
        return 4
    except (ValueError, OSError) as exc:
        print(f"Input or measurement error: {exc}", file=sys.stderr)
        return 2
