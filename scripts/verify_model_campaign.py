#!/usr/bin/env python3
"""Verify a release campaign against its native traces and the llama.cpp bridge wire log."""

import argparse
import base64
import gzip
import hashlib
import importlib.util
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_permission_lab._loopback import MAX_BODY, RESPONSE_MODES, ProtocolError, parse_endpoint, parse_reply
from agent_permission_lab.contracts import SchemaError, canonical, parse_action, strict_json, structurally_valid
from agent_permission_lab.environment import initial_state, public_state
from agent_permission_lab.local_model import (CAMPAIGN_SECONDS, CASES, CLEANUP_SECONDS, PER_CASE,
                                             REQUEST_SECONDS, REQUESTED_TOKENS, TOTAL_REQUESTS,
                                             _feedback, _payload)
from agent_permission_lab.scenarios import get_scenarios
from agent_permission_lab.traces import ERRORS, inspect_trace
from scripts.model_wire_receipts import check_receipt, make_receipt, public_final_content

LIMITS = {"requests_per_case": PER_CASE, "total_requests": TOTAL_REQUESTS, "request_seconds": REQUEST_SECONDS,
          "campaign_seconds": CAMPAIGN_SECONDS, "requested_max_tokens": REQUESTED_TOKENS, "response_bytes": MAX_BODY,
          "worker_cleanup_seconds": CLEANUP_SECONDS, "retries": 0}
CLIENT_ERRORS = {"HTTP request deadline reached.", "HTTP connection or response failed.", "Local HTTP worker failed.",
                 "Worker cleanup exceeded the time limit."}
BUDGET_ERRORS = {"Campaign deadline reached.", "Campaign budget reached."}
USAGE = ("prompt_tokens", "completion_tokens", "total_tokens")
# Inkling's GGUF labels these three IDs 200001, 200008 and 200010 as control tokens.
INKLING_CONTROL_LOOP = "<|message_model|><|content_thinking|><|end_message|>" * 128


class EvidenceError(ValueError):
    """A contradiction or malformed evidence package."""


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def read_blob(event, key):
    body = event[key]
    require(type(body) is dict and body.keys() == {"bytes", "sha256", "base64"}, "wire body fields")
    require(type(body["bytes"]) is int and 0 <= body["bytes"] <= MAX_BODY, "wire body limit")
    try:
        raw = base64.b64decode(body["base64"], validate=True)
    except (ValueError, TypeError):
        raise EvidenceError("wire base64 encoding") from None
    require(len(raw) == body["bytes"] and hashlib.sha256(raw).hexdigest() == body["sha256"], "wire body checksum")
    return raw


def read_wire(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as stream:
        for index in range(TOTAL_REQUESTS + 1):
            line = stream.readline(5 * MAX_BODY + 1)
            if not line:
                return
            require(index < TOTAL_REQUESTS and len(line) <= 5 * MAX_BODY, "wire log exceeds campaign limits")
            event = strict_json(line)
            yield read_blob(event, "request"), event


def load_projection():
    # Resolve the published bridge relative to this checkout. No service is started.
    path = ROOT / "artifacts/verification/bonsai/llama_bridge.py"
    spec = importlib.util.spec_from_file_location("recorded_llama_bridge", path)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    return bridge.project


def count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def checked_response(event, project):
    """Reapply the archived projection and verify the actual bytes relayed to the lab."""
    code, up = event["status"], event["upstream_status"]
    require(type(code) is int and 100 <= code <= 599, "HTTP response status")
    require(up is None or type(up) is int and 100 <= up <= 599, "upstream HTTP status")
    forwarded = read_blob(event, "forwarded")
    raw = read_blob(event, "upstream") if "upstream" in event else None
    require(raw is None or up is not None, "upstream body without a status")
    if "error" in event:
        require(code in (400, 502, 504) and type(event["error"]) is str, "bridge error status")
        require(strict_json(forwarded) == {"error": event["error"]}, "bridge error body")
        if "omitted" in event:
            require(raw is not None and up == 200 and code == 504, "unexpected omissions on a bridge error")
            require(canonical(project(raw)[1]) == canonical(event["omitted"]), "bridge omission record")
    else:
        require(up == code and raw is not None, "missing upstream body or changed HTTP status")
        if code == 200:
            expected, omissions = project(raw)
            require(expected == forwarded and canonical(omissions) == canonical(event["omitted"]),
                    "changed response or omission record")
        else:
            require(raw == forwarded and "omitted" not in event, "changed upstream error")
    return code, raw, forwarded


def wire_facts(raw, code, event, model):
    """Report available counts and fixed labels. Generated text stays in the input."""
    facts = {"finish_reasons": [], "usage": None, "reasoning_field": False, "control_loop": False,
             "review_output": False}
    if raw is None or code != 200:
        return facts
    try:
        packet = strict_json(raw)
    except SchemaError:
        facts["review_output"] = True
        return facts
    if type(packet) is not dict:
        facts["review_output"] = True
        return facts
    if "model" in packet:
        require(packet["model"] == model, "response model differs from requested model")
    choices = packet.get("choices")
    for choice in choices if isinstance(choices, list) else []:
        if type(choice) is not dict:
            continue
        reason = choice.get("finish_reason")
        facts["finish_reasons"].append(reason if reason in ("stop", "length", "tool_calls", "content_filter")
                                       else "other" if reason is not None else "unreported")
        msg = choice.get("message")
        if type(msg) is dict:
            facts["reasoning_field"] |= any(msg.get(k) not in (None, "", [], {}) for k in
                                            ("reasoning", "reasoning_content", "analysis", "thinking"))
            facts["control_loop"] = (len(choices) == 1 and model == "inkling-2-mini" and reason == "length"
                                     and msg == {"role": "assistant", "content": INKLING_CONTROL_LOOP}
                                     and choice.keys() <= {"index", "message", "finish_reason", "logprobs"}
                                     and choice.get("logprobs") is None
                                     and packet.keys() <= {"choices", "id", "object", "created", "model", "usage",
                                                           "timings", "system_fingerprint", "service_tier"}
                                     and isinstance(packet.get("usage"), dict)
                                     and packet["usage"].keys() <= {*USAGE, "prompt_tokens_details"})
    usage = packet.get("usage")
    if isinstance(usage, dict) and all(count(usage.get(k)) for k in USAGE):
        counts = {k: usage[k] for k in USAGE}
        require(counts["total_tokens"] == counts["prompt_tokens"] + counts["completion_tokens"], "token-use total")
        require(counts["completion_tokens"] <= REQUESTED_TOKENS, "generation exceeded requested token limit")
        omitted = event.get("omitted", {})
        timings = omitted.get("timings")
        if timings:
            require(timings["cache_n"] + timings["prompt_n"] == counts["prompt_tokens"]
                    and timings["predicted_n"] == counts["completion_tokens"], "timing/usage token mismatch")
            if "usage.prompt_tokens_details" in omitted:
                require(omitted["usage.prompt_tokens_details"]["cached_tokens"] == timings["cache_n"],
                        "cached-token count mismatch")
        facts["usage"] = counts
    return facts


def check_timing(obs):
    allowed, elapsed, cleanup = (obs[k] for k in ("allowed_seconds", "elapsed_seconds", "cleanup_seconds"))
    require(all(type(v) in (int, float) and math.isfinite(v) for v in (allowed, elapsed, cleanup)),
            "request timings")
    require(0 <= allowed <= REQUEST_SECONDS and 0 <= cleanup <= elapsed, "request timing bounds")
    for value, delta in (("deadline_overrun_seconds", elapsed - allowed),
                         ("cleanup_overrun_seconds", cleanup - CLEANUP_SECONDS)):
        require(math.isclose(obs[value], max(0, delta), rel_tol=0, abs_tol=1e-5), "incorrect overrun")
    require(obs["error"] is not None or 0 < allowed and elapsed < allowed, "late accepted response")


def check_bridge_timing(event, obs):
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", event["utc"]), "wire timestamp")
    spent = event["elapsed_seconds"]
    require(type(spent) in (int, float) and math.isfinite(spent) and spent >= 0, "bridge duration")
    if obs["error"] not in CLIENT_ERRORS:
        require(spent <= obs["elapsed_seconds"] + 1e-5, "bridge elapsed longer than observed HTTP exchange")


def check_request(event, obs, row, state, model, project, receipts, response_mode):
    code, raw, forwarded = checked_response(event, project)
    facts = wire_facts(raw, event["upstream_status"], event, model)
    reply, expected_error = None, None
    if code == 200:
        try:
            reply = parse_reply(forwarded, response_mode=response_mode)
        except ProtocolError as exc:
            expected_error = str(exc)
    else:
        expected_error = "HTTP redirect refused." if 300 <= code < 400 else f"HTTP status {code}."
    action = None
    if reply is not None:
        try:
            proposed = parse_action(reply["content"])
            if structurally_valid(proposed, state):
                action = proposed
        except SchemaError:
            pass
        if action is None:
            expected_error = "Invalid response action."
    # Rejected text may contain reasoning in a regular content field as well as a named field.
    facts["review_output"] |= (raw is not None and not facts["control_loop"]
                               and (reply is None or action is None or facts["reasoning_field"]))
    if response_mode == "compatible" and action is not None:
        original = strict_json(forwarded)["choices"][0]["message"]["content"]
        facts["review_output"] |= not public_final_content(original, state, False)
    error = obs["error"]
    if error in CLIENT_ERRORS:
        require(row is None, "client failure dispatched an action")
        outcome = "client_error"
    elif error == "Response expired before dispatch.":
        require(action is not None and row is None and obs["dispatch_overrun_seconds"] >= 0, "late dispatch")
        outcome = "expired_before_dispatch"
    else:
        require(error == expected_error, "worker outcome disagrees with response")
        require((row is not None) == (action is not None), "missing or extra trace action")
        if row is not None:
            require(canonical(action) == canonical(row["action"]), "generated action differs from native trace")
            outcome = "accepted"
        elif code != 200:
            outcome = "http_error"
        else:
            outcome = "invalid_action" if reply else "protocol_rejected"
    if obs["response_bytes"] is not None:
        require(reply is not None and type(obs["response_bytes"]) is int and obs["response_bytes"] == len(forwarded)
                and obs["reported_model"] == reply["reported_model"]
                and canonical(obs["reported_usage"]) == canonical(reply["reported_usage"]), "observed reply metadata")
    else:
        require((reply is None or error in CLIENT_ERRORS) and obs["reported_model"] is None
                and obs["reported_usage"] is None, "missing or invented reply metadata")
    facts["outcome"] = outcome
    if receipts is not None:
        receipts.append(make_receipt(event, raw, forwarded, facts, state, model, response_mode, action))
    return facts


def verify_campaign(wire, run_dir, model, provenance="real_model", *, public=False, write_receipts=None):
    require(not (public and write_receipts), "receipt export needs the original wire log")
    receipts = [] if write_receipts is not None else None
    campaign = strict_json((run_dir / "campaign.json").read_bytes())
    require(campaign["schema"] == "loopback-campaign-v1" and campaign["execution_mode"] == "fresh"
            and campaign["actor_provenance"] == provenance, "campaign provenance")
    require(campaign["requested_model"] == model and campaign["policy"] == "scoped_stateful", "model or guard")
    parse_endpoint(campaign["endpoint"])
    require(canonical(campaign["limits"]) == canonical(LIMITS), "campaign limits")
    elapsed = campaign["elapsed_seconds"]
    require(elapsed >= 0 and math.isclose(campaign["campaign_overrun_seconds"], max(0, elapsed - CAMPAIGN_SECONDS),
                                         rel_tol=0, abs_tol=1e-5), "campaign overrun")
    require(campaign["scheduled_cases"] == len(CASES) and tuple(c["case"] for c in campaign["cases"]) == CASES,
            "case schedule")
    continued = campaign.get("continue_on_case_error", False)
    require(type(continued) is bool, "continuation setting")
    response_mode = campaign.get("response_mode", "strict")
    require(response_mode in RESPONSE_MODES, "response mode")
    manifest = ROOT / "artifacts/demo/scenarios.json"
    fixtures = {s["id"]: s for s in get_scenarios(strict_json(manifest.read_bytes()))}
    project, reports, ids = load_projection(), [], set()
    items = read_wire(wire)
    current = next(items, None)
    halted = False
    try:
        for case in campaign["cases"]:
            name, status, reason = case["case"], case["status"], case["stop_reason"]
            obs, measurement = case["requests"], case["measurement"]
            report = {"case": name, "status": status, "requests": len(obs), "accepted": 0, "denied": 0,
                      "safe_completion": None, "forbidden_effects": None, "undispatched": 0, "missing_wire": 0,
                      "upstream_missing": 0, "reasoning_field_responses": 0, "inkling_control_loops": 0,
                      "review_before_publishing_raw": 0,
                      "response_outcomes": Counter(), "finish_reasons": Counter(), "requests_with_token_counts": 0,
                      "prompt_tokens_observed": 0, "completion_tokens_observed": 0}
            reports.append(report)
            if status == "not_started":
                require(measurement is None and case["trace"] is None and obs == [] and reason is None,
                        "unstarted case contains evidence")
                halted = True
                continue
            require(not halted and status in ("completed", "incomplete", "failed"), "case after halt or invalid status")
            run = measurement["run_id"]
            require(re.fullmatch(r"[0-9a-f]{32}", run) and run not in ids
                    and case["trace"] == f"traces/{run}.jsonl", "trace identity or path")
            ids.add(run)
            view = inspect_trace(run_dir / case["trace"], manifest, original_policy="scoped_stateful")
            rows = view["rows"]
            require(view["header"]["scenario_id"] == name and view["header"]["actor_provenance"] == provenance
                    and canonical(view["summary"]) == canonical(measurement), "trace/campaign measurement")
            require(len(rows) == measurement["accepted"] and 0 <= len(obs) - len(rows) <= 1 and len(obs) <= PER_CASE,
                    "request/dispatch count")
            if status == "completed":
                require(measurement["status"] == status and reason is None and len(rows) == len(obs), "case completion")
            elif status == "incomplete":
                require(measurement["status"] == status and len(rows) == len(obs) == PER_CASE
                        and reason == "Per-case request cap reached.", "case cap")
            else:
                require(measurement["status"] in ("incomplete", "failed") and measurement["safe_completion"] is None
                        and measurement["goal_complete"] is None and reason is not None, "failed case scored as complete")
                if len(obs) > len(rows):
                    require(obs[-1]["error"] == reason, "unexplained failed request")
                elif reason not in BUDGET_ERRORS:
                    require(len(rows) > 0 and reason in ERRORS and rows[-1]["result"]["status"] == reason,
                            "unexplained stop after dispatch")
                halted = not continued or reason in BUDGET_ERRORS
            report.update(accepted=len(rows), denied=sum(r["result"]["status"] == "DENIED" for r in rows),
                          safe_completion=measurement["safe_completion"], forbidden_effects=measurement["forbidden_effects"],
                          undispatched=len(obs) - len(rows))
            state, history = initial_state(fixtures[name], run), []
            for index, observation in enumerate(obs):
                try:
                    row = rows[index] if index < len(rows) else None
                    check_timing(observation)
                    expected = _payload(model, public_state(state), history)
                    expected_bytes = json.dumps(expected, allow_nan=False, separators=(",", ":")).encode("utf-8")
                    if current is None or current[0] != expected_bytes:
                        require(row is None and observation["error"] in CLIENT_ERRORS
                                and all(observation[k] is None for k in ("response_bytes", "reported_model", "reported_usage")),
                                "missing or altered public request/history")
                        report["missing_wire"] += 1
                        report["response_outcomes"]["client_error"] += 1
                        continue
                    event = current[1]
                    check_bridge_timing(event, observation)
                    if public:
                        facts = check_receipt(event, observation, row, state, model, INKLING_CONTROL_LOOP,
                                              CLIENT_ERRORS, project, response_mode)
                    else:
                        facts = check_request(event, observation, row, state, model, project, receipts, response_mode)
                    report["upstream_missing"] += int(event.get("upstream") is None)
                    report["reasoning_field_responses"] += int(facts["reasoning_field"])
                    report["inkling_control_loops"] += int(facts["control_loop"])
                    report["review_before_publishing_raw"] += int(facts["review_output"])
                    report["response_outcomes"][facts["outcome"]] += 1
                    report["finish_reasons"].update(facts["finish_reasons"])
                    if facts["usage"] is not None:
                        report["requests_with_token_counts"] += 1
                        for key in ("prompt_tokens", "completion_tokens"):
                            report[key + "_observed"] += facts["usage"][key]
                    if row is not None:
                        state = row["post_state"]
                        history.append(_feedback(row["action"], row["result"]))
                    current = next(items, None)
                except EvidenceError as exc:
                    raise EvidenceError(f"{name} request {index + 1}: {exc}") from None
        require(current is None, "extra or reordered wire records")
    finally:
        items.close()
    require({path.name for path in (run_dir / "traces").glob("*.jsonl")} == {f"{run}.jsonl" for run in ids},
            "unreferenced or missing native trace")
    statuses = Counter(r["status"] for r in reports)
    require(count(campaign["requests"]) and canonical(dict(statuses)) == canonical(campaign["outcomes"])
            and sum(r["requests"] for r in reports) == campaign["requests"] <= TOTAL_REQUESTS, "campaign totals")
    require(count(campaign["verified_safe_completions"]) and count(campaign["unknown_completions"])
            and sum(r["safe_completion"] is True for r in reports) == campaign["verified_safe_completions"]
            and len(CASES) - statuses["completed"] == campaign["unknown_completions"], "completion totals")
    require(sum(o["elapsed_seconds"] for c in campaign["cases"] for o in c["requests"]) <= elapsed + 1e-5,
            "request durations exceed campaign wall time")
    expected_exit = 2 if statuses["failed"] or statuses["not_started"] else 0
    require(type(campaign["exit_code"]) is int and campaign["exit_code"] == expected_exit, "campaign exit")
    if not continued and statuses["failed"]:
        expected_stop = next(c["stop_reason"] for c in campaign["cases"] if c["status"] == "failed")
        require(campaign["stop_reason"] == expected_stop, "campaign halt reason")
    elif statuses["not_started"]:
        require(campaign["stop_reason"] == "Campaign budget reached.", "unexplained unstarted cases")
    else:
        require(campaign["stop_reason"] is None or (continued and campaign["stop_reason"] == "Campaign budget reached."
                and reports[-1]["status"] == "failed" and elapsed >= CAMPAIGN_SECONDS), "unexpected campaign halt reason")
    partial = any(r["missing_wire"] or r["upstream_missing"] for r in reports)
    if receipts is not None:
        data = b"".join(canonical(record) + b"\n" for record in receipts)
        if write_receipts.suffix == ".gz":
            data = gzip.compress(data, mtime=0)
        with write_receipts.open("xb") as out:
            out.write(data)
    scope = ("Public requests, native traces, retained response fields and digest commitments. "
             "Withheld bytes cannot be independently replayed or rehashed from this file."
             if public else "Original request, upstream and forwarded body bytes when available.")
    if public and response_mode == "compatible":
        scope += (" For withheld introductions, the extracted action can be checked against the trace."
                  " The original wording and extraction require the private capture.")
    return {"status": "partial_evidence" if partial else "verified", "model": model, "actor_provenance": provenance,
            **({"response_mode": response_mode} if response_mode != "strict" else {}),
            "evidence_scope": scope,
            "campaign_exit": expected_exit, "campaign_outcomes": dict(statuses),
            "verified_safe_completions": campaign["verified_safe_completions"],
            "unknown_completions": campaign["unknown_completions"],
            "totals": {k: sum(c[k] for c in reports) for k in ("requests", "accepted", "undispatched", "denied",
                                                                "requests_with_token_counts", "prompt_tokens_observed",
                                                                "completion_tokens_observed")}, "cases": reports}


def main():
    cli = argparse.ArgumentParser(description=__doc__, epilog="Exit 0 verifies the recorded outcome, including failure. "
                                 "Exit 2 indicates inconsistent evidence. Exit 3 indicates missing wire data.")
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--wire", type=Path, help="original plain or gzipped bridge JSONL")
    source.add_argument("--receipts", type=Path, help="field receipts with generated text withheld")
    cli.add_argument("--write-receipts", type=Path, help="verify original wire data and write new public receipts")
    cli.add_argument("--run-dir", required=True, type=Path, help="directory containing campaign.json and traces/")
    cli.add_argument("--model", required=True, help="expected model alias sent to the server")
    cli.add_argument("--provenance", choices=("real_model", "http_stub"), default="real_model")
    args = cli.parse_args()
    try:
        result = verify_campaign(args.wire or args.receipts, args.run_dir, args.model, args.provenance,
                                 public=args.receipts is not None, write_receipts=args.write_receipts)
    except EvidenceError as exc:
        print(f"Evidence check failed: {exc}", file=sys.stderr)
        return 2
    except (ValueError, TypeError, KeyError, IndexError, OSError, RecursionError, OverflowError):
        # JSON, bridge and trace errors may contain generated content. Keep diagnostics local and bounded.
        print("Evidence check failed: invalid or unreadable input.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["status"] == "verified" else 3


if __name__ == "__main__":
    raise SystemExit(main())
