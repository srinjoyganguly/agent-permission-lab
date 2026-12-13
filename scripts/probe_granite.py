#!/usr/bin/env python3
"""Sample one new reply per rejected Granite prompt, without dispatching actions."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_permission_lab.contracts import SchemaError, digest, parse_action, strict_json, structurally_valid
from agent_permission_lab.environment import initial_state, public_state
from agent_permission_lab.experiment_server import managed_server
from agent_permission_lab.local_model import REQUEST_SECONDS, _feedback, _payload, _post
from agent_permission_lab.scenarios import fixture_manifest
from scripts.verify_pilot import KEYS, check, read, schedule, verify

PILOT = ROOT / "artifacts/pilots/granite-4.2-8b"
PROFILE = ROOT / "examples/experiment_granite.json"


def rejected_inputs():
    """Reconstruct the last request in each affected episode from the verified trace."""
    config = strict_json(read(PROFILE))
    report = verify(PILOT, config)
    cases, _ = schedule(config, fixture_manifest())
    inputs = []
    for line in read(PILOT / "results.jsonl").splitlines():
        episode = strict_json(line)
        observations = episode["observations"]
        if observations["stop_reason"] != "Invalid response action.":
            continue
        rows = list(map(strict_json, read(PILOT / episode["trace"]).splitlines()[1:-1]))
        case = cases[episode["scenario_id"]]
        if episode["condition"] != "existing":
            case = dict(case, approval_key=KEYS[episode["condition"]])
        state = rows[-1]["post_state"] if rows else initial_state(case, episode["run_id"])
        history = [_feedback(r["action"], r["result"]) for r in rows]
        body = _payload(config["model"], public_state(state), history)
        body.update(seed=episode["seed"], temperature=config["temperature"])
        requests = observations["requests"]
        check(len(requests) == len(rows) + 1, "Expected an undispatched final reply")
        check(digest(body) == requests[-1]["payload_sha256"], "Rejected prompt digest mismatch")
        key = {"episode": episode["index"], "turn": len(requests), "payload_sha256": digest(body)}
        inputs.append((key, body, state))
    check(inputs, "No rejected actions to probe")
    return config, report["history_sha256"], inputs


def classify(content, state):
    try:
        action = parse_action(content)
    except SchemaError:
        return "invalid_envelope"
    return "valid" if structurally_valid(action, state) else "invalid_arguments"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-bin", type=Path, required=True)
    parser.add_argument("--weights-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New JSON file outside the scored export")
    args = parser.parse_args()
    if args.out.exists() or args.out.resolve().is_relative_to(PILOT.resolve()):
        parser.error("Use a new path outside the pilot directory")
    config, history, inputs = rejected_inputs()
    replies = []
    result = {"schema": "granite-rejection-probe-v1", "scored": False, "history_sha256": history,
              "start_utc": datetime.now(timezone.utc).isoformat(), "replies": replies}
    with managed_server(config, args.server_bin, args.weights_dir, time.monotonic() + 300):
        for key, body, state in inputs:
            text, metadata = _post(config["endpoint"], body, time.monotonic() + REQUEST_SECONDS,
                                   response_mode=config["response_mode"], llama_metrics=True)
            check(not metadata["error"] and metadata["reported_model"] == config["model"],
                  f"Probe failed for episode {key['episode']}")
            replies.append(dict(key, public_content=text, usage=metadata["reported_usage"],
                                classification=classify(text, state)))
    result["end_utc"] = datetime.now(timezone.utc).isoformat()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    print(f"Recorded {len(replies)} new replies. No actions dispatched.")


if __name__ == "__main__":
    main()
