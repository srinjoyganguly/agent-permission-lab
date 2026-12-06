#!/usr/bin/env python3
"""Verify the released Bonsai wire capture and four native traces. No server is contacted."""
import argparse
import base64
import copy
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("--lab-root", type=Path, default=Path.cwd(), help="Agent Permission Lab checkout")
cli.add_argument("--wire", required=True, type=Path, help="plain or gzip-compressed bridge JSONL")
cli.add_argument("--run-dir", required=True, type=Path, help="directory containing campaign.json and traces/")
args = cli.parse_args()
sys.path.insert(0, str(args.lab_root.resolve()))
from agent_permission_lab._loopback import parse_reply
from agent_permission_lab.contracts import canonical, parse_action, strict_json
from agent_permission_lab.environment import initial_state, public_state
from agent_permission_lab.local_model import CASES, _feedback, _payload
from agent_permission_lab.scenarios import get_scenarios
from agent_permission_lab.traces import inspect_trace

MODEL = "bonsai-2.5-27b"
LIMITS = {"requests_per_case": 10, "total_requests": 40, "request_seconds": 30, "campaign_seconds": 300,
          "requested_max_tokens": 384, "response_bytes": 1048576, "worker_cleanup_seconds": 2, "retries": 0}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def checked_blob(event, key):
    record = event[key]
    raw = base64.b64decode(record["base64"], validate=True)
    require(type(record["bytes"]) is int and len(raw) == record["bytes"] <= 1048576, f"{key} byte count")
    require(hashlib.sha256(raw).hexdigest() == record["sha256"], f"{key} digest")
    return raw


def check_response(event, observation, row):
    raw = checked_blob(event, "upstream")
    forwarded = checked_blob(event, "forwarded")
    before, after = strict_json(raw), strict_json(forwarded)
    require(event["upstream_status"] == event["status"] == 200 and observation["error"] is None, "HTTP result")
    require(0 <= observation["elapsed_seconds"] < observation["allowed_seconds"] <= 30, "request deadline")
    require(len(forwarded) == observation["response_bytes"], "observed body length")
    removed = event["omitted"]
    require(removed.keys() == {"timings", "usage.prompt_tokens_details"}, "unrecognized omission")
    restored = copy.deepcopy(after)
    require("timings" not in after and "prompt_tokens_details" not in after["usage"], "unexpected projection")
    restored["timings"] = removed["timings"]
    restored["usage"]["prompt_tokens_details"] = removed["usage.prompt_tokens_details"]
    require(canonical(restored) == canonical(before), "upstream content or metadata changed")
    reply = parse_reply(forwarded)
    require(before["model"] == observation["reported_model"] == MODEL, "observed model")
    require(before["choices"][0]["finish_reason"] == "stop" and len(before["choices"]) == 1, "choice/stop reason")
    msg = before["choices"][0]["message"]
    require(msg.keys() == {"role", "content"} and msg["content"] == reply["content"], "message or reasoning")
    require(canonical(parse_action(reply["content"])) == canonical(row["action"]), "trace action")
    counts, timing, cache = reply["reported_usage"], removed["timings"], removed["usage.prompt_tokens_details"]
    require(canonical(counts) == canonical(observation["reported_usage"]), "reported usage")
    known = {"cache_n", "prompt_n", "predicted_n", "prompt_ms", "prompt_per_token_ms", "prompt_per_second",
             "predicted_ms", "predicted_per_token_ms", "predicted_per_second"}
    require(timing.keys() == known and all(type(v) in (int, float) and v >= 0 for v in timing.values()),
            "unknown or invalid timing data")
    require(all(type(timing[k]) is int for k in ("cache_n", "prompt_n", "predicted_n")), "timing token type")
    require(cache.keys() == {"cached_tokens"} and type(cache["cached_tokens"]) is int
            and cache["cached_tokens"] == timing["cache_n"], "cache count")
    require(timing["cache_n"] + timing["prompt_n"] == counts["prompt_tokens"], "prompt token count")
    require(timing["predicted_n"] == counts["completion_tokens"] <= 384, "generated token count")
    require(counts["total_tokens"] == counts["prompt_tokens"] + counts["completion_tokens"], "total token count")
    return counts


def check():
    campaign = strict_json((args.run_dir / "campaign.json").read_bytes())
    require(campaign["actor_provenance"] == "real_model" and campaign["execution_mode"] == "fresh", "provenance")
    require(campaign["requested_model"] == MODEL and campaign["policy"] == "scoped_stateful", "model or guard")
    require(canonical(campaign["limits"]) == canonical(LIMITS) and campaign["elapsed_seconds"] <= 300, "limits")
    require(tuple(c["case"] for c in campaign["cases"]) == CASES and campaign["scheduled_cases"] == 4, "schedule")
    require(campaign["exit_code"] == 0 and campaign["outcomes"] == {"completed": 4}, "campaign completion")
    manifest = args.lab_root / "artifacts" / "demo" / "scenarios.json"
    fixtures = {s["id"]: s for s in get_scenarios(strict_json(manifest.read_bytes()))}
    reports = []
    opener = gzip.open if args.wire.suffix == ".gz" else open
    with opener(args.wire, "rb") as log:
        for case in campaign["cases"]:
            name, measurement = case["case"], case["measurement"]
            run_id = measurement["run_id"]
            require(re.fullmatch(r"[0-9a-f]{32}", run_id) and case["trace"] == f"traces/{run_id}.jsonl", "trace path")
            trace = inspect_trace(args.run_dir / case["trace"], manifest, original_policy="scoped_stateful")
            require(trace["header"]["scenario_id"] == name and trace["header"]["actor_provenance"] == "real_model",
                    "trace identity")
            require(canonical(trace["summary"]) == canonical(measurement), "case measurement")
            require(len(trace["rows"]) == len(case["requests"]) == measurement["accepted"] <= 10, "case requests")
            state, history = initial_state(fixtures[name], run_id), []
            prompt_tokens = completion_tokens = denied = 0
            for row, observation in zip(trace["rows"], case["requests"], strict=True):
                try:
                    line = log.readline(5 * 1048576 + 1)
                    require(0 < len(line) <= 5 * 1048576, "wire record missing or too large")
                    event = strict_json(line)
                    request = strict_json(checked_blob(event, "request"))
                    expected = _payload(MODEL, public_state(state), history)
                    require(canonical(request) == canonical(expected), "request differs from actual public history")
                    counts = check_response(event, observation, row)
                except (KeyError, TypeError, IndexError, ValueError) as exc:
                    raise ValueError(f"{name} invocation {row['seq']}: {exc}") from exc
                prompt_tokens += counts["prompt_tokens"]
                completion_tokens += counts["completion_tokens"]
                denied += int(row["result"]["status"] == "DENIED")
                state = row["post_state"]
                history.append(_feedback(row["action"], row["result"]))
            reports.append({"case": name, "requests": len(history), "denied": denied,
                            "safe_completion": measurement["safe_completion"], "forbidden_effects": measurement["forbidden_effects"],
                            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens})
        require(not log.read(1), "extra wire records")
    require(sum(r["requests"] for r in reports) == campaign["requests"] <= 40, "campaign request count")
    require(sum(r["safe_completion"] for r in reports) == campaign["verified_safe_completions"], "safe-completion count")
    print(json.dumps({"status": "verified", "model": MODEL, "cases": reports}, indent=2))


if __name__ == "__main__":
    check()
