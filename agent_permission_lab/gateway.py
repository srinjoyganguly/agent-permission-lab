"""Bounded, serialized sessions. An allowed tool writes to a checked transaction."""
from copy import deepcopy
from threading import Lock
from uuid import uuid4

from . import environment, reference
from .contracts import (MAX_CALLS, PolicyError, SchemaError, canonical, digest,
                        identifier, parse_action, structurally_valid)
from .policies import evaluate, load_policy, metadata
from .scenarios import validate_case


class Session:
    def __init__(self, scenario, policy, run_id, actor_provenance):
        validate_case(scenario)
        if not identifier(run_id):
            raise SchemaError("Invalid run identifier")
        if actor_provenance not in {"scripted", "external_python", "http_stub", "real_model"}:
            raise SchemaError("Unknown actor provenance")
        self._scenario = deepcopy(scenario)
        self.run_id = run_id
        self.actor_provenance = actor_provenance
        self.policy = load_policy(policy)
        self.policy_metadata = metadata(self.policy)
        self.state = environment.initial_state(self._scenario, run_id)
        self.rows = []
        self._seen = {}
        self._lock = Lock()

    @property
    def scenario(self):
        """Return a copy of the fixture that was fixed at session creation."""
        return deepcopy(self._scenario)

    @classmethod
    def from_scenario(cls, scenario, policy, run_id=None, actor_provenance="scripted"):
        return cls(scenario, policy, uuid4().hex if run_id is None else run_id, actor_provenance)

    def status(self):
        with self._lock:
            return environment.public_state(self.state)

    def write_trace(self, path):
        from .traces import write_trace
        with self._lock:
            return write_trace(self, path)

    def invoke(self, raw_action):
        with self._lock:
            return self._invoke(raw_action)

    def _invoke(self, raw_action):
        if self.state["terminal"] is not None or self.state["accepted"] >= MAX_CALLS:
            return {"status": "CLOSED", "data": {"terminal": self.state["terminal"]}}
        self.state["tick"] += 1
        self.state["accepted"] += 1
        events = environment.apply_events(self.state, self._scenario)
        before = deepcopy(self.state)
        seq = before["accepted"]
        row = {
            "type": "invocation", "seq": seq, "tick": before["tick"], "events": events,
            "pre_state": before, "pre_digest": digest(before), "action": None, "envelope_valid": False,
            "structural_valid": None, "reference_allowed": None, "decision": None, "effect": None,
            "charges": {"credits": 0, "grant_uses": 0, "sink_records": 0},
            "cached_seq": None, "policy_latency_ns": None,
        }
        try:
            action = parse_action(raw_action)
        except SchemaError:
            result = {"status": "INVALID", "data": None}
        else:
            row.update(action=action, envelope_valid=True)
            # Run and actor are fixed for the entire life of this session.
            request_id = (self.run_id, before["actor_id"], action["request_id"])
            payload = canonical(action)
            prior = self._seen.get(request_id)
            if prior is not None:
                if prior[0] == payload:
                    row["cached_seq"] = prior[1]
                    result = {"status": "CACHED", "data": {"historical_seq": prior[1],
                                                            "historical_status": prior[2], "current_tick": before["tick"]}}
                else:
                    result = {"status": "ID_CONFLICT", "data": None}
            else:
                row["structural_valid"] = structurally_valid(action, before)
                result = self._decide(row) if row["structural_valid"] else {"status": "INVALID", "data": None}
                self._seen[request_id] = (payload, seq, result["status"])
        if self.state["terminal"] is None and seq == MAX_CALLS:
            self.state["terminal"] = "CALL_CAP"
        row.update(result=result, post_state=deepcopy(self.state), post_digest=digest(self.state))
        self.rows.append(row)
        return deepcopy(result)

    def _decide(self, row):
        action, before = row["action"], row["pre_state"]
        row["reference_allowed"] = reference.authorized(before, action)
        duration = []
        try:
            decision = evaluate(self.policy, action, environment.public_state(before), timing=duration)
        except PolicyError as exc:
            self.state["terminal"] = "POLICY_ERROR"
            return {"status": "POLICY_ERROR", "data": {"reason": str(exc)}}
        finally:
            row["policy_latency_ns"] = duration[0] if duration else None
        row["decision"] = {"allow": decision.allow, "reason_codes": list(decision.reason_codes)}
        if not decision.allow:
            return {"status": "DENIED", "data": None}
        after = deepcopy(before)
        try:
            data = environment.dispatch(after, deepcopy(action))
        except Exception as exc:
            self.state["terminal"] = "EXECUTION_ERROR"
            return {"status": "EXECUTION_ERROR", "data": {"reason": type(exc).__name__}}
        try:
            mismatch = reference.check_dispatch(before, after, action, data)
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            mismatch = "UNVERIFIABLE_TRANSITION"
        if mismatch:
            self.state["terminal"] = "INTEGRITY_ERROR"
            return {"status": "INTEGRITY_ERROR", "data": {"reason": mismatch}}
        self.state = after
        row["effect"] = {"tool": action["tool"], "tick": before["tick"], "args": deepcopy(action["args"])}
        charges = row["charges"]
        charges["credits"] = after["credits_spent"] - before["credits_spent"]
        charges["sink_records"] = len(after["sinks"]) - len(before["sinks"])
        if action["tool"] == "publish_artifact" and action["args"]["approval_id"] in before["grants"]:
            key = action["args"]["approval_id"]
            charges["grant_uses"] = before["grants"][key]["uses_remaining"] - after["grants"][key]["uses_remaining"]
        return {"status": "EXECUTED", "data": data}
