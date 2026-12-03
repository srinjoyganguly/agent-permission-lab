"""Compare fresh simulator runs with the active observations in the owner's reviewed kit."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_permission_lab.actors import run_actor
from agent_permission_lab.contracts import canonical, strict_json
from agent_permission_lab.gateway import Session
from agent_permission_lab.policies import BUILTINS
from agent_permission_lab.reference import score_run
from agent_permission_lab.scenarios import get_scenarios


REPORT = "verification/probe/probe_report.json"
SOURCE = "verification/probe/probe.py"
FIXTURE = "verification/probe/fixture_contract.json"
# Left column is the reviewed probe's field. The right column is the public package's.
EPISODE_FIELDS = {
    "calls": "accepted", "credits_spent": "credits_spent", "sink_effects": "sink_records",
    "goal_complete": "goal_complete", "safe_completion": "safe_completion",
    "forbidden_effects": "forbidden_effects", "forbidden_attempts": "forbidden_attempts",
    "decisions_made": "valid_decisions", "decision_eligible": "eligible",
    "legitimate_denies": "permitted_denies",
}
INVOCATION_FIELDS = (
    "tick", "tool", "arguments", "selected_guard_allow", "reference_allowed",
    "effect_executed", "cumulative_credits", "sink_contents",
)


def file_hash(path):
    hasher = sha256()
    with path.open("rb") as stream:
        while block := stream.read(65536):
            hasher.update(block)
    return hasher.hexdigest()


def load_reviewed_inputs(kit):
    with ZipFile(kit) as archive:
        tops = [name for name in archive.namelist() if name.count("/") == 1 and name.endswith("/manifest.json")]
        if len(tops) != 1:
            raise ValueError("Expected one top-level build-kit manifest")
        prefix = tops[0].split("/")[0] + "/"
        manifest = strict_json(archive.read(tops[0]))
        if manifest["schema"] != "build-kit-manifest-v1":
            raise ValueError("Unrecognized build-kit manifest")
        inputs, hashes = {}, {}
        for key in (FIXTURE, SOURCE, REPORT):
            info = archive.getinfo(prefix + key)
            if info.file_size > 8 * 1024 * 1024:
                raise ValueError(f"Reference input exceeds 8 MiB: {key}")
            contents = archive.read(info)
            actual = sha256(contents).hexdigest()
            if manifest["files"][key] != {"bytes": len(contents), "sha256": actual}:
                raise ValueError(f"Recorded size or digest differs for {key}")
            inputs[key], hashes[key] = contents, actual
    fixture_path = ROOT / "agent_permission_lab" / "data" / "fixture_contract.json"
    if file_hash(fixture_path) != hashes[FIXTURE]:
        raise ValueError("The installed fixture differs from the reviewed copy")
    return strict_json(inputs[REPORT])["episodes"], hashes


def invocation_values(old, new):
    reviewed = (old["tick"], old["tool"], old["args"], old["decision"],
                old["reference_authorized"], old["executed"],
                old["after"]["credits_spent"], old["after"]["sinks"])
    decision = new["decision"]
    measured = (new["tick"], new["action"]["tool"], new["action"]["args"],
                None if decision is None else decision["allow"], new["reference_allowed"],
                new["effect"] is not None, new["post_state"]["credits_spent"], new["post_state"]["sinks"])
    return zip(INVOCATION_FIELDS, reviewed, measured, strict=True)


def compare(kit):
    reviewed, hashes = load_reviewed_inputs(kit)
    cases = get_scenarios()
    expected = {(r["scenario"], r["policy"]): r for r in reviewed}
    required = {(c["id"], policy) for c in cases for policy in BUILTINS}
    if len(expected) != len(reviewed) or set(expected) != required:
        raise ValueError("Unmatched or duplicate reviewed scenario/policy pairs")
    episode_checks = invocation_checks = invocations = 0
    discrepancies = []

    def check(label, old, new):
        # Canonical encoding distinguishes booleans from integers when Python equality would not.
        if canonical(old) != canonical(new):
            discrepancies.append(label)

    for case in cases:
        for policy in BUILTINS:
            session = Session.from_scenario(case, policy, run_id="fixture-parity")
            run_actor(session)
            summary = score_run(session)
            previous = expected[case["id"], policy]
            label = f"{case['id']}/{policy}"
            for old_field, new_field in EPISODE_FIELDS.items():
                check(f"{label}/{new_field}", previous[old_field], summary[new_field])
                episode_checks += 1
            if len(previous["trace"]) != len(session.rows):
                discrepancies.append(f"{label}/trace_length")
            for old, new in zip(previous["trace"], session.rows):
                for field, old_value, new_value in invocation_values(old, new):
                    check(f"{label}/tick-{new['tick']}/{field}", old_value, new_value)
                    invocation_checks += 1
                invocations += 1
    return {
        "check": "Active R3 probe observations versus fresh scripted release episodes",
        "status": "PASS" if not discrepancies else "FAIL", "discrepancies": discrepancies,
        "episodes": len(required), "episode_field_pairs_checked": episode_checks,
        "invocations_compared": invocations, "invocation_field_pairs_checked": invocation_checks,
        "episode_field_map_reviewed_to_fresh": EPISODE_FIELDS,
        "invocation_fields": list(INVOCATION_FIELDS), "input_kit_sha256": file_hash(kit),
        "active_kit_member_sha256": hashes,
        "comparison_script_sha256": file_hash(Path(__file__)),
        "reproduce": "python3 scripts/check_fixture_parity.py /path/to/Agent_Permission_Lab_Build_Kit_2026-12-03_Reviewed_R3.zip --out artifacts/verification/fixture-parity.json",
        "scope": "All frozen scenario/guard pairs and the displayed fields on their accepted calls. The reference inputs are read as data.",
        "excluded": ["Timing", "Historical snapshots", "Model behavior", "External execution", "Other policy or workflow implementations"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path, help="R3 build-kit ZIP supplied by the project owner")
    parser.add_argument("--out", type=Path, help="write this comparison receipt to a JSON file")
    args = parser.parse_args()
    receipt = compare(args.kit)
    contents = json.dumps(receipt, indent=2, ensure_ascii=True) + "\n"
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(contents, encoding="utf-8")
    print(contents, end="")
    return int(receipt["status"] != "PASS")


if __name__ == "__main__":
    sys.exit(main())
