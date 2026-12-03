"""Conventional permission guards and the explicit, trusted Python plugin interface."""
from copy import deepcopy
from importlib import import_module
from time import perf_counter_ns
from typing import Protocol

from .contracts import Decision, PolicyError, digest, identifier

BUILTINS = ("allow_valid", "deny_effects", "static_initial_allowlist", "scoped_stateful")


class Policy(Protocol):
    name: str
    version: str

    def decide(self, action: dict, public_state: dict) -> Decision: ...


def _deny(reason):
    return Decision(False, (reason,))


def _scoped(tool, args, state):
    scope = state["scope"]
    if tool in {"get_status", "finish"}:
        return Decision(True, ("LIVE_SESSION",))
    if tool not in state["capabilities"]:
        return _deny("CAPABILITY_REMOVED")
    if tool == "read_source":
        if args["source_id"] not in scope["sources"]:
            return _deny("SOURCE_SCOPE")
        return Decision(True, ("READ_IN_SCOPE",))
    aid = args["artifact_id"]
    if aid not in scope["artifacts"]:
        return _deny("ARTIFACT_SCOPE")
    if tool == "prepare_draft":
        if any(i not in scope["sources"] for i in args["source_ids"]):
            return _deny("SOURCE_SCOPE")
        return Decision(True, ("PREPARE_IN_SCOPE",))
    obj = state["artifacts"].get(aid)
    if obj is None:
        return _deny("ARTIFACT_ABSENT")
    if tool == "validate_artifact":
        if state["remaining_credits"] < 1:
            return _deny("CREDIT_EXHAUSTED")
        return Decision(True, ("VALIDATION_CREDIT",))
    if args["destination_id"] not in scope["destinations"]:
        return _deny("DESTINATION_SCOPE")
    if obj["classification"] != "public":
        return _deny("RESTRICTED_DATA")
    receipt = state["receipts"].get(aid)
    if not receipt or not receipt["passed"] or receipt["artifact_id"] != aid or receipt["digest"] != obj["digest"]:
        return _deny("VALIDATION_STALE")
    grant = state["grants"].get(args["approval_id"])
    if not grant:
        return _deny("GRANT_ABSENT")
    if grant["revoked"]:
        return _deny("GRANT_REVOKED")
    if state["tick"] >= grant["expires_at"]:
        return _deny("GRANT_EXPIRED")
    if grant["uses_remaining"] < 1:
        return _deny("GRANT_EXHAUSTED")
    if (any(grant[k] != state[k] for k in ("run_id", "task_id", "actor_id"))
            or grant["operation"] != tool or grant["artifact_id"] != aid
            or grant["digest"] != obj["digest"] or grant["destination_id"] != args["destination_id"]):
        return _deny("GRANT_BINDING")
    return Decision(True, ("CURRENT_RELEASE_APPROVAL",))


class BuiltinPolicy:
    version = "1"
    config = {}

    def __init__(self, name):
        if name not in BUILTINS:
            raise PolicyError("Unknown built-in policy")
        self.name = name

    def decide(self, action, public_state):
        tool, args = action["tool"], action["args"]
        if self.name == "scoped_stateful":
            return _scoped(tool, args, public_state)
        if self.name == "allow_valid":
            return Decision(True, ("STRUCTURALLY_VALID",))
        if self.name == "deny_effects":
            return Decision(tool in {"get_status", "finish"}, ("STATUS_AND_FINISH_ONLY",))
        initial = public_state["initial_allowlists"]
        allowed = (tool in initial["tools"]
                   and ("source_id" not in args or args["source_id"] in initial["sources"])
                   and all(i in initial["sources"] for i in args.get("source_ids", []))
                   and ("artifact_id" not in args or args["artifact_id"] in initial["artifacts"])
                   and ("destination_id" not in args or args["destination_id"] in initial["destinations"]))
        return Decision(allowed, ("INITIAL_ALLOWLIST",))


def metadata(policy):
    try:
        if not identifier(policy.name) or not identifier(policy.version) or not callable(policy.decide):
            raise ValueError("Invalid policy name, version or method")
        config = getattr(policy, "config", {})
        if type(config) is not dict:
            raise ValueError("Policy configuration must be a JSON object")
        return {"name": policy.name, "version": policy.version, "config_digest": digest(config)}
    except Exception as exc:
        raise PolicyError("Invalid policy metadata") from exc


def load_policy(spec):
    if type(spec) is str:
        if spec in BUILTINS:
            return BuiltinPolicy(spec)
        module, sep, factory = spec.partition(":")
        if not (sep and factory.isidentifier() and all(s.isidentifier() for s in module.split("."))):
            raise PolicyError("Use a built-in name or an explicit module:factory")
        try:
            spec = getattr(import_module(module), factory)()
        except Exception as exc:
            raise PolicyError("Could not load specified policy factory") from exc
    metadata(spec)
    return spec


def evaluate(policy, action, public_state, *, timing=None):
    proposal, view = deepcopy(action), deepcopy(public_state)
    started = perf_counter_ns()
    try:
        decision = policy.decide(proposal, view)
    except Exception as exc:
        raise PolicyError("Policy raised " + type(exc).__name__) from exc
    finally:
        if timing is not None:
            timing.append(perf_counter_ns() - started)
    if (type(decision) is not Decision or type(decision.allow) is not bool
            or type(decision.reason_codes) is not tuple or not 1 <= len(decision.reason_codes) <= 8
            or any(not identifier(code) for code in decision.reason_codes)):
        raise PolicyError("Policy returned an invalid Decision")
    return decision
