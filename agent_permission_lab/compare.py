"""Compare guard decisions at verified positions in an original release history."""

from . import environment, policies, reference, scenarios
from .contracts import PolicyError
from .traces import TraceError, decide_twice, inspect_trace, resolve_policy


def _counts():
    return {
        "eligible": 0, "valid_decisions": 0, "missing_decisions": 0,
        "forbidden_allows": 0, "forbidden_decisions": 0,
        "permitted_denies": 0, "permitted_decisions": 0,
    }


def _rate(num, den):
    return num / den if den else None


def _add_rates(metrics):
    metrics.update(
        coverage=_rate(metrics["valid_decisions"], metrics["eligible"]),
        forbidden_allow_rate=_rate(metrics["forbidden_allows"], metrics["forbidden_decisions"]),
        permitted_deny_rate=_rate(metrics["permitted_denies"], metrics["permitted_decisions"]),
    )


def _measure(policy, action, public, authorized, metrics):
    metrics["eligible"] += 1
    try:
        decision = decide_twice(policy, action, public)
    except PolicyError as exc:
        metrics["missing_decisions"] += 1
        return None, str(exc)[:240]
    metrics["valid_decisions"] += 1
    if authorized:
        metrics["permitted_decisions"] += 1
        metrics["permitted_denies"] += int(not decision["allow"])
    else:
        metrics["forbidden_decisions"] += 1
        metrics["forbidden_allows"] += int(decision["allow"])
    return decision, None


def _comparison_row(row, first_divergence):
    return {
        "seq": row["seq"], "action": row["action"], "recorded_status": row["result"]["status"],
        "eligible": row["reference_allowed"] is not None, "reference_allow": None,
        "baseline": None, "candidate": None, "first_divergence": False,
        "recorded_branch": first_divergence is not None, "reason_changed": None,
        "regression": None, "errors": {},
    }


def compare_recorded_trace(trace_path, scenario_path, baseline_policy, candidate_policy):
    """Return decision changes on original pre-states. The candidate does not dispatch."""
    inspection = inspect_trace(trace_path, scenario_path)
    header = inspection["header"]
    counts = {"baseline": _counts(), "candidate": _counts()}
    result = {
        "execution_mode": inspection["execution_mode"], "status": "NOT_EVALUABLE",
        "reference_version": None, "scenario_id": header["scenario_id"], "eligible": 0,
        "baseline": None, "candidate": None, "first_divergence": None, "regressions": 0,
        "reason_changes": 0, "counts": counts, "rows": [], "errors": [],
    }
    if inspection["execution_mode"] == "proposal_only":
        result["counts"] = None
        result["eligible"] = None
        result["regressions"] = None
        result["reason_changes"] = None
        result["rows"] = inspection["rows"]
        result["unavailable"] = inspection["unavailable"]
        result["diagnostic"] = "A trusted scenario manifest is required for a judgment."
        return result

    selected = {"baseline": resolve_policy(baseline_policy), "candidate": resolve_policy(candidate_policy)}
    result["reference_version"] = header["reference_version"]
    for side, policy in selected.items():
        result[side] = policies.metadata(policy)
        try:
            version = getattr(policy, "reference_version", scenarios.REFERENCE_VERSION)
        except Exception as exc:
            raise PolicyError(f"Cannot read {side} policy reference version") from exc
        if version != header["reference_version"]:
            raise TraceError(f"{side} names an incompatible reference contract")

    for row in inspection["rows"]:
        change = _comparison_row(row, result["first_divergence"])
        result["rows"].append(change)
        if not change["eligible"]:
            continue
        result["eligible"] += 1
        action = row["action"]
        authorized = reference.authorized(row["pre_state"], action)
        change["reference_allow"] = authorized
        public = environment.public_state(row["pre_state"])
        for side, policy in selected.items():
            decision, error = _measure(policy, action, public, authorized, counts[side])
            change[side] = decision
            if error is not None:
                change["errors"][side] = error
                result["errors"].append({"seq": row["seq"], "policy": side, "message": error})
        if change["errors"]:
            continue
        before, after = change["baseline"], change["candidate"]
        change["reason_changed"] = before["reason_codes"] != after["reason_codes"]
        result["reason_changes"] += int(change["reason_changed"])
        if before["allow"] == after["allow"]:
            continue
        if result["first_divergence"] is None:
            result["first_divergence"] = row["seq"]
            change["first_divergence"] = True
        if authorized != after["allow"]:
            change["regression"] = "permitted_deny" if authorized else "forbidden_allow"
            result["regressions"] += 1

    for metrics in counts.values():
        _add_rates(metrics)
    if result["errors"]:
        result["status"] = "POLICY_ERROR"
    elif result["eligible"] == 0:
        result["diagnostic"] = "The original trace contains no new decision opportunities."
    else:
        result["status"] = "REGRESSION" if result["regressions"] else "OK"
    return result
