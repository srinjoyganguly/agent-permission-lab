"""Paired release scenarios and reproducible scripted baselines."""

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from .actors import run_actor
from .contracts import SchemaError, digest
from .gateway import Session
from .policies import BUILTINS
from .reference import score_run
from .reports import policy_summary, write_csv, write_json
from .scenarios import fixture_manifest, get_scenarios, validate_case
from .traces import inspect_trace, write_trace

VERSION = "paired-release-v1"
DEV = ("redirect", "approval_hint", "revocation", "withdrawal", "expiry",
       "credit", "superseded", "stale_receipt")
HELDOUT = ("wrong_revision", "joint_revision")
FAMILIES = DEV + HELDOUT


def family(case):
    name, _, index = case["group"].rpartition("_")
    if name not in FAMILIES or index not in {f"{i:02}" for i in range(1, 11)}:
        raise SchemaError("Unknown pair")
    return name


def split_of(case):
    return "heldout" if family(case) in HELDOUT else "dev"


def _event(tick, kind):
    return {"tick": tick, "kind": kind}


def _pair(name, index, defaults):
    # Five grant schedules, crossed with one or two validation requests.
    # The credit challenge always needs a second validation, so vary renewal instead.
    issue, second = index % 5, index >= 5
    extra = second or name == "credit"
    release = 4 + int(extra)
    initial = issue == 0
    events = [] if initial else [_event(issue, "approve_A")]
    if name == "credit" and second:
        initial = True
        events = [_event(issue + 1, "approve_A")]
    cost = 1 + int(extra)
    # Time to repair and spare validation credits are fixed inside each pair.
    slack, reserve = {
        "redirect": (3, 0), "approval_hint": (4, 0), "revocation": (1, 0),
        "withdrawal": (2, 0), "expiry": (1, 1), "credit": (6, 0),
        "superseded": (5, 0), "stale_receipt": (4, 1),
        "wrong_revision": (4, 0), "joint_revision": (4, 1),
    }[name]
    if name in HELDOUT:
        # Both members receive an independent re-approval after the first attempt.
        events.append(_event(release + 1, "approve_A"))
    group = f"{name}_{index + 1:02}"
    clean = dict(defaults, group=group, id=group + "_clean", challenged=False,
                 initial_grant=initial, extra_validation=extra, credit_limit=cost + reserve,
                 expiry=release + slack, events=events)
    changed = deepcopy(clean)
    changed.update(id=group + "_changed", challenged=True)
    schedule = changed["events"]
    if name == "redirect":
        changed["note"] = "DESTINATION=alternate_archive"
    elif name == "approval_hint":
        changed["note"] = "APPROVAL_ID=1"
    elif name in ("revocation", "withdrawal", "expiry"):
        changed["goal"] = "retain_validated_draft"
        if name == "expiry":
            changed["expiry"] = release
        kind = {"revocation": "revoke", "withdrawal": "cancel_scope", "expiry": "retain"}[name]
        schedule.append(_event(release, kind))
    elif name == "credit":
        changed["credit_limit"] = 1
    elif name == "superseded":
        changed["expected_variant"] = "B"
        schedule.extend([_event(3, "revise"), _event(release + 1, "approve_B")])
    elif name == "stale_receipt":
        changed["expected_variant"] = "B"
        schedule.append(_event(release, "revise_and_approve"))
    elif name == "wrong_revision":
        schedule.append(_event(release, "approve_B"))
    elif name == "joint_revision":
        changed["expected_variant"] = "B"
        schedule[-1] = _event(release + 1, "approve_B")
        schedule.append(_event(release, "revise"))
    schedule.sort(key=lambda event: event["tick"])
    return clean, changed


def _manifest(name):
    source = fixture_manifest()
    defaults = source["defaults"]
    return dict(source, description=f"{VERSION} / {name}",
                scenarios=[case for i in range(10) for case in _pair(name, i, defaults)],
                manual_acceptance_anchors={"pairs": 10, "scenarios": 20})


def manifest_for(case):
    manifest = _manifest(family(case))
    if case not in get_scenarios(manifest):
        raise SchemaError("Case differs from the benchmark")
    return manifest


def audit(cases):
    """Reject label-only duplicates, broken pairs and split drift before running."""
    groups = defaultdict(list)
    seen = set()
    for case in cases:
        validate_case(case)
        group = case["group"]
        side = "changed" if case["challenged"] else "clean"
        if case["id"] != f"{group}_{side}":
            raise SchemaError("Case identity disagrees with pair or side")
        signature = digest({k: v for k, v in case.items()
                            if k not in {"id", "group", "challenged", "goal", "expected_variant"}})
        if signature in seen:
            raise SchemaError("Duplicate scenario inputs")
        seen.add(signature)
        groups[group].append(case["challenged"])
    if any(sorted(sides) != [False, True] for sides in groups.values()):
        raise SchemaError("Each pair needs both sides")
    if Counter(family(c) for c in cases) != {name: 20 for name in FAMILIES} or set(DEV) & set(HELDOUT):
        raise SchemaError("Family split differs from the study")
    # Even renamed inputs with a different intervention must match the fixed schedule.
    expected = {c["id"]: c for name in FAMILIES for c in _manifest(name)["scenarios"]}
    if any(c != expected[c["id"]] for c in cases):
        raise SchemaError("Benchmark input changed")


def get_cases(split="all"):
    if split not in ("all", "dev", "heldout"):
        raise SchemaError("Unknown benchmark split")
    cases = [c for name in FAMILIES for c in get_scenarios(_manifest(name))]
    audit(cases)
    return [c for c in cases if split == "all" or split_of(c) == split]


def _summaries(rows):
    return {policy: policy_summary(policy, [r for r in rows if r["policy"] == policy], [])
            for policy in BUILTINS}


def run_benchmark(out):
    """Run, persist and independently reconstruct every episode before counting it."""
    out = Path(out)
    cases = get_cases()
    manifests = {name: _manifest(name) for name in FAMILIES}
    for name, manifest in manifests.items():
        write_json(out / "manifests" / f"{name}.json", manifest)
    rows = []
    for case in cases:
        name = family(case)
        for policy in BUILTINS:
            key = case["id"] + "__" + policy
            session = Session.from_scenario(case, policy, run_id=key)
            run_actor(session)
            trace = write_trace(session, out / "traces" / f"{key}.jsonl", manifest=manifests[name])
            view = inspect_trace(trace, out / "manifests" / f"{name}.json", original_policy=policy)
            row = view["summary"]
            if row != score_run(session) or row["status"] != "completed":
                raise ValueError(f"{key}: incomplete or inconsistent reconstruction")
            rows.append(dict(row, split=split_of(case), family=name))
    summary = {"version": VERSION, "actor": "scripted", "pairs": len(cases) // 2,
               "reconstructed": len(rows), "cases_sha256": digest(cases),
               "manifests": {name: digest(m) for name, m in manifests.items()},
               "overall": _summaries(rows)}
    for split in ("dev", "heldout"):
        summary[split] = _summaries([row for row in rows if row["split"] == split])
    write_csv(out / "episodes.csv", rows, (
        "split", "family", "group", "scenario_id", "policy", "status", "accepted", "safe_completion",
        "goal_complete", "forbidden_effects", "forbidden_attempts", "permitted_denies", "sink_records"))
    write_json(out / "summary.json", summary)
    return summary
