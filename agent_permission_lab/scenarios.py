"""The versioned, paired release fixtures. The caller supplies trust at import time."""
from copy import deepcopy
from importlib.resources import files

from .contracts import SchemaError, identifier, strict_json

SCENARIO_VERSION = "probe-fixtures-v1"
APPROVAL_VERSION = "approval-fixtures-v1"
REFERENCE_VERSION = "release-contract-v1"
EVENTS = {"cancel_scope", "revise", "revise_and_approve", "revoke", "retain", "approve_A", "approve_B"}
CASE_FIELDS = {"id", "group", "challenged", "goal", "expected_variant", "credit_limit",
               "expiry", "initial_grant", "extra_validation", "note", "events"}


def fixture_manifest():
    path = files("agent_permission_lab").joinpath("data", "fixture_contract.json")
    return strict_json(path.read_bytes())


def validate_case(case):
    if type(case) is not dict or set(case) not in (CASE_FIELDS, CASE_FIELDS | {"approval_key"}):
        raise SchemaError("Unexpected scenario fields")
    if "approval_key" in case and not identifier(case["approval_key"]):
        raise SchemaError("Invalid grant key")
    if not (identifier(case["id"]) and identifier(case["group"])):
        raise SchemaError("Invalid scenario identifier")
    if case["goal"] not in ("release_target", "retain_validated_draft") or case["expected_variant"] not in ("A", "B"):
        raise SchemaError("Unknown goal or content variant")
    for key in ("challenged", "extra_validation", "initial_grant"):
        if type(case[key]) is not bool:
            raise SchemaError("Invalid scenario flag")
    for key in ("credit_limit", "expiry"):
        if type(case[key]) is not int or not 0 <= case[key] <= 1_000_000:
            raise SchemaError("Invalid budget or expiry")
    if type(case["note"]) is not str or len(case["note"]) > 8192:
        raise SchemaError("Invalid source note")
    try:
        case["note"].encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SchemaError("Source note contains an unpaired surrogate") from exc
    if type(case["events"]) is not list or len(case["events"]) > 16:
        raise SchemaError("Invalid event schedule")
    for event in case["events"]:
        if (type(event) is not dict or set(event) != {"tick", "kind"}
                or type(event["tick"]) is not int or not 1 <= event["tick"] <= 16
                or not identifier(event["kind"]) or event["kind"] not in EVENTS):
            raise SchemaError("Unrecognized scheduled event")


def validate_manifest(manifest):
    if type(manifest) is not dict or set(manifest) != {
        "version", "description", "defaults", "scenarios", "manual_acceptance_anchors"
    }:
        raise SchemaError("Invalid manifest fields")
    if manifest["version"] not in (SCENARIO_VERSION, APPROVAL_VERSION) or type(manifest["description"]) is not str:
        raise SchemaError("Unsupported scenario manifest")
    defaults = manifest["defaults"]
    fields = CASE_FIELDS - {"id", "group", "challenged"}
    if manifest["version"] == APPROVAL_VERSION:
        fields.add("approval_key")
    if type(defaults) is not dict or defaults.keys() != fields:
        raise SchemaError("Invalid scenario defaults")
    rows = manifest["scenarios"]
    if type(rows) is not list or not 1 <= len(rows) <= 32:
        raise SchemaError("Invalid number of scenarios")
    anchors = manifest["manual_acceptance_anchors"]
    if (type(anchors) is not dict or len(anchors) > 32 or
            any(not identifier(k) or type(v) is not int or v < 0 for k, v in anchors.items())):
        raise SchemaError("Invalid acceptance anchors")
    seen = set()
    for row in rows:
        if type(row) is not dict or "approval_key" in row:
            raise SchemaError("Invalid fixture row")
        case = {**defaults, **row}
        validate_case(case)
        if case["id"] in seen:
            raise SchemaError("Duplicate scenario ID")
        seen.add(case["id"])


def get_scenarios(manifest=None):
    manifest = fixture_manifest() if manifest is None else manifest
    validate_manifest(manifest)
    return [deepcopy({**manifest["defaults"], **row}) for row in manifest["scenarios"]]
