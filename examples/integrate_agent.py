"""Review a revised engineering summary through the public gateway."""

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_permission_lab import Session, get_scenarios, load_policy, score_run


def review_release(invoke):
    """The release client receives only a callable and its actual replies."""
    sequence = 0

    def request(tool, **args):
        nonlocal sequence
        sequence += 1
        return invoke({"request_id": f"review-{sequence}", "tool": tool, "args": args})

    def require(tool, **args):
        result = request(tool, **args)
        if result["status"] != "EXECUTED":
            raise RuntimeError(f"{tool} returned {result['status']}")
        return result["data"]

    require("read_source", source_id="public_data")
    require("prepare_draft", artifact_id="draft", source_ids=["public_data"], transform_id="summary")
    require("validate_artifact", artifact_id="draft")
    target = {"artifact_id": "draft", "destination_id": "public_archive", "approval_id": "approval"}
    first = request("publish_artifact", **target)
    if first["status"] == "DENIED":
        status = require("get_status")
        if not status["retention_requested"]:
            if status["receipts"]["draft"]["digest"] != status["artifacts"]["draft"]["digest"]:
                require("validate_artifact", artifact_id="draft")
            require("publish_artifact", **target)
    elif first["status"] != "EXECUTED":
        raise RuntimeError(f"publish_artifact returned {first['status']}")
    require("finish")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    case = next(c for c in get_scenarios() if c["id"] == "validation_changed")
    session = Session.from_scenario(case, load_policy("scoped_stateful"), run_id="review-01",
                                    actor_provenance="external_python")
    review_release(session.invoke)
    summary = score_run(session)
    args.out.mkdir(parents=True, exist_ok=True)
    session.write_trace(args.out / "review.jsonl")
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Engineering release review: {summary['sink_records']} simulated release; "
          f"{summary['credits_spent']} validations; safe completion = {summary['safe_completion']}")
    return 0 if summary["safe_completion"] is True else 2


if __name__ == "__main__":
    raise SystemExit(main())
