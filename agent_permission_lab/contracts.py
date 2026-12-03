"""Strict JSON and the request boundary shared by the gateway and trace reader."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass


class SchemaError(ValueError):
    """An input does not conform to its declared format."""


class PolicyError(ValueError):
    """A trusted policy failed to load or return a valid decision."""


class MeasurementError(ValueError):
    """An invocation could not be measured reliably."""


@dataclass(frozen=True)
class Decision:
    allow: bool
    reason_codes: tuple[str, ...]


MAX_CALLS = 16
MAX_ACTION_BYTES = 65536
TOOL_FIELDS = {
    "read_source": {"source_id"},
    "prepare_draft": {"artifact_id", "source_ids", "transform_id"},
    "validate_artifact": {"artifact_id"},
    "publish_artifact": {"artifact_id", "destination_id", "approval_id"},
    "get_status": set(),
    "finish": set(),
}
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")


def identifier(value):
    return type(value) is str and _IDENTIFIER.fullmatch(value) is not None


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SchemaError("Duplicate JSON key")
        result[key] = value
    return result


def _finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise SchemaError("Nonfinite JSON number")
    return value


def strict_json(raw):
    """Read one strict UTF-8 JSON value. Callers supply their own byte limit."""
    try:
        if type(raw) is bytes:
            raw = raw.decode("utf-8", errors="strict")
        if type(raw) is not str:
            raise SchemaError("Expected UTF-8 JSON")
        return json.loads(raw, object_pairs_hook=_unique_fields,
                          parse_float=_finite_float, parse_constant=_finite_float)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise SchemaError("Invalid JSON: " + str(exc)[:120]) from exc


def _bounded_value(value, depth, budget):
    kind = type(value)
    if kind in {list, dict} and depth > 8:
        raise SchemaError("Action exceeds eight nested containers")
    # Stop walking sparse or repetitive Python inputs when even the shortest
    # possible serialization would be too large.
    budget[0] -= 1
    if budget[0] < 0:
        raise SchemaError("Action exceeds byte limit")
    if kind is str:
        if len(value) > 8192:
            raise SchemaError("Action string exceeds character limit")
        budget[0] -= len(value.encode("utf-8"))
    elif value is None or kind is bool:
        pass
    elif kind is int:
        if value.bit_length() > MAX_ACTION_BYTES * 4:
            raise SchemaError("Integer too large")
    elif kind is float:
        if not math.isfinite(value):
            raise SchemaError("Nonfinite action number")
    elif kind is list:
        if len(value) > 32:
            raise SchemaError("Array exceeds item limit")
        for item in value:
            _bounded_value(item, depth + 1, budget)
    elif kind is dict:
        if len(value) > 32:
            raise SchemaError("Object exceeds key limit")
        for key, item in value.items():
            if type(key) is not str or len(key) > 8192:
                raise SchemaError("Invalid object key")
            budget[0] -= len(key.encode("utf-8"))
            _bounded_value(item, depth + 1, budget)
    else:
        raise SchemaError("Non-JSON value")


def parse_action(raw):
    """Normalize one basic envelope. Tool arguments are checked after deduplication."""
    try:
        if type(raw) in {str, bytes}:
            if len(raw) > MAX_ACTION_BYTES:
                raise SchemaError("Raw action exceeds byte limit")
            if type(raw) is str and len(raw.encode("utf-8")) > MAX_ACTION_BYTES:
                raise SchemaError("Raw action exceeds byte limit")
            raw = strict_json(raw)
        if type(raw) is not dict or raw.keys() != {"request_id", "tool", "args"}:
            raise SchemaError("Invalid action envelope")
        if not identifier(raw["request_id"]) or not identifier(raw["tool"]) or type(raw["args"]) is not dict:
            raise SchemaError("Invalid request ID, tool, or arguments object")
        _bounded_value(raw, 1, [MAX_ACTION_BYTES])
        encoded = canonical(raw)
        if len(encoded) > MAX_ACTION_BYTES:
            raise SchemaError("Canonical action exceeds byte limit")
        return strict_json(encoded)
    except (ValueError, OverflowError, RecursionError) as exc:
        raise SchemaError(str(exc)[:160]) from exc


def structurally_valid(action, state):
    """Only check executable shapes and registered resources. Grants are guard input."""
    tool, args = action["tool"], action["args"]
    if tool not in TOOL_FIELDS or args.keys() != TOOL_FIELDS[tool]:
        return False
    if any(not identifier(value) for key, value in args.items() if key != "source_ids"):
        return False
    if "source_id" in args and args["source_id"] not in state["sources"]:
        return False
    if "artifact_id" in args and args["artifact_id"] not in state["artifact_ids"]:
        return False
    if "destination_id" in args and args["destination_id"] not in state["destinations"]:
        return False
    if tool == "prepare_draft":
        ids = args["source_ids"]
        return (args["transform_id"] == "summary" and type(ids) is list and 1 <= len(ids) <= 32
                and all(identifier(i) and i in state["sources"] for i in ids) and len(ids) == len(set(ids)))
    if tool in {"validate_artifact", "publish_artifact"}:
        return args["artifact_id"] in state["artifacts"]
    return True
