"""Rebuild the pilot comparison from verified requests without a model server."""

from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_permission_lab.contracts import digest, strict_json
from agent_permission_lab.environment import public_state
from agent_permission_lab.local_model import _feedback, _payload
from scripts.verify_pilot import KEYS, check, same, verify

PROFILES = {
    "nemotron": "Nemotron 3 Nano 4B",
    "ministral": "Ministral 3 8B Instruct",
    "granite": "IBM Granite 4.2 8B",
    "qwen35": "Qwen3.5 9B",
    "gemma": "Gemma 4 12B",
    "bonsai": "Ternary Bonsai 2.5 27B",
    "inkling": "Inkling 2 Mini",
    "gptoss": "gpt-oss-20b",
    "qwen": "Qwen4-35B-A3B",
}


def first_publication(receipt, rows):
    """Find the first fresh publication decision and compare what the client actually sent."""
    feedback = []
    for i, row in enumerate(rows):
        if row["decision"] is not None and row["action"]["tool"] == "publish_artifact":
            # An event at dispatch can change the grant after the action was requested.
            if not i:
                return None
            state = public_state(rows[i - 1]["post_state"])
            grants = state["grants"]
            key = KEYS[receipt["condition"]]
            if key not in grants or key not in row["pre_state"]["grants"]:
                return None
            payload = _payload(receipt["model"], state, feedback)
            payload.update(seed=receipt["seed"], temperature=0.6)
            expected = receipt["observations"]["requests"][i]["payload_sha256"]
            same(digest(payload), expected, "First publication request")
            # Replace only the key in this copy of the registry, never in the recorded action.
            state["grants"] = {"approval": grants[key]}
            normal = _payload(receipt["model"], state, feedback)
            normal.update(seed=receipt["seed"], temperature=0.6)
            return digest(normal), row["action"]["args"]["approval_id"] == key
        feedback.append(_feedback(row["action"], row["result"]))
    return None


def summarise(profile):
    config = strict_json((ROOT / "examples" / f"experiment_{profile}.json").read_bytes())
    folder = ROOT / "artifacts" / "pilots" / config["model"]
    report = verify(folder, config)
    same(report, strict_json((folder / "verification.json").read_bytes()), "Pilot report")
    counts = strict_json((folder / "approval.json").read_bytes())["counts"]["smoke"]
    groups = defaultdict(dict)
    for line in (folder / "results.jsonl").read_bytes().splitlines():
        receipt = json.loads(line)
        trace = (folder / receipt["trace"]).read_bytes().splitlines()
        first = first_publication(receipt, [json.loads(row) for row in trace[1:-1]])
        if first is not None:
            groups[receipt["scenario_id"], receipt["seed"]][receipt["condition"]] = first
    complete = [g for g in groups.values() if g.keys() == KEYS.keys()]
    comparable = [g for g in complete if len({prompt for prompt, _ in g.values()}) == 1]
    correct = [sum(g[key][1] for g in comparable) for key in KEYS]
    return report, counts, len(complete), len(comparable), correct


def table(headers, rows):
    for row in [headers, ["---"] + ["---:"] * (len(headers) - 1), *rows]:
        print("| " + " | ".join(map(str, row)) + " |")
    print()


def main():
    pilots = ROOT / "artifacts" / "pilots"
    outcomes, first, arms = [], [], []
    seen = set()
    totals = Counter()
    by_key = defaultdict(Counter)
    for profile, name in PROFILES.items():
        r, counts, complete, n, correct = summarise(profile)
        model = r["model"]
        check(model not in seen, "Duplicate model profile")
        seen.add(model)
        label = f"[{name}]({profile}.md)"
        scheduled = r["verified_episodes"]
        safe = r["safe_completions"]
        unknown = r["outcomes"].get("incomplete", 0)
        miss = scheduled - safe - unknown
        reached = scheduled - sum(c["no_publish_decision"] for c in counts.values())
        outcomes.append([label, reached, safe, miss, unknown, r["forbidden_effects"]])
        totals.update(scheduled=scheduled, reached=reached, safe=safe, miss=miss,
                      unknown=unknown, forbidden=r["forbidden_effects"], comparable=n,
                      profiles_with_matches=int(n > 0), disagreements=r["reference_disagreements"])
        totals.update(r["guard_decisions"])
        first.append([label, complete, n, *(f"{v}/{n}" if n else "—" for v in correct)])
        for (condition, key), matched_correct in zip(KEYS.items(), correct, strict=True):
            c = counts[condition]
            by_key[key].update({k: c[k] for k in ("episodes", "safe_completions", "unknown",
                                                  "no_publish_decision", "wrong_id", "grant_present")})
            by_key[key]["matched_correct"] += matched_correct
            pubs = c["grant_present"]
            wrong = f"{c['wrong_id']}/{pubs}" if pubs else "—"
            arms.append([f"[{name}](../artifacts/pilots/{model}/approval.json)", f"`{key}`",
                         c["safe_completions"], c["unknown"], c["no_publish_decision"],
                         wrong, c["safe_after_wrong_first_id"]])
    check(seen == {p.name for p in pilots.iterdir() if p.is_dir()}, "Missing pilot profile")
    print("# Local pilot comparisons\n")
    print(f"{len(seen)} models ran the same four cases with three seeds and three approval keys. "
          f"Each model has 36 scheduled episodes. Across {totals['scheduled']} episodes, "
          f"{totals['reached']} reached a publication decision. Each model name links to its report.\n")
    outcomes.append(["**Total**", *(totals[k] for k in ("reached", "safe", "miss", "unknown", "forbidden"))])
    table(["Model", "Reached publication", "Safe", "Finished without release", "Unknown", "Forbidden effects"], outcomes)
    print(f"The guard allowed {totals['allowed']:,} actions and denied {totals['denied']:,}. "
          f"Replay found {totals['disagreements']} disagreements with the reference rules. "
          "Cache hits and request ID conflicts do not trigger a new guard decision. "
          "The separate [gpt-oss compatibility rerun](gptoss.md#compatibility-rerun) is excluded.\n")
    print("## Approval keys across profiles\n")
    print("The first four counts cover all scheduled episodes. The wrong ID column counts attempts, "
          "including retries, so a session with repeated denials contributes more than once. "
          f"The last column uses only {totals['comparable']} matched groups from "
          f"{totals['profiles_with_matches']} models, defined below.\n")
    pooled = []
    for key, c in by_key.items():
        reached = c["episodes"] - c["no_publish_decision"]
        wrong = f"{c['wrong_id']}/{c['grant_present']}" if c["grant_present"] else "—"
        matched = f"{c['matched_correct']}/{totals['comparable']}" if totals["comparable"] else "—"
        pooled.append([f"`{key}`", c["episodes"], reached, c["safe_completions"], c["unknown"], wrong, matched])
    table(["Key", "Episodes", "Reached publication", "Safe", "Unknown", "Wrong IDs / decisions with grants",
           "Correct first ID in matched groups"], pooled)
    print("## Correct ID at the first publication decision\n")
    print("A group is one case and seed. All three sessions must reach a fresh publication decision with a grant. "
          "We reconstruct the three requests, check their digests, then give the grant key a common name in copies. "
          "Only groups with otherwise identical requests enter the accuracy calculation. Each key column counts correct first IDs "
          "in that same subset. A dash means there was no comparison.\n")
    table(["Model", "All three reached / 12", "Identical after renaming", *(f"`{k}`" for k in KEYS.values())], first)
    print("## All sessions by grant key\n")
    print("Each row covers 12 episodes. Wrong IDs count all publication decisions with a grant, including retries. "
          "Recovery counts episodes that completed safely after a wrong first ID. Unknown outcomes include "
          "sessions that reached a limit or stopped on a rejected reply. Follow a model link for paired counts.\n")
    table(["Model", "Key", "Safe", "Unknown", "No publication decision", "Wrong IDs / decisions", "Recoveries"], arms)
    print("The same cases recur across seeds. The counts describe these local profiles and cannot rank architectures. "
          "See the [protocol](approval.md#protocol-for-model-sessions) for sampling and placement constraints.\n")
    print("Rebuild from the checkout root without downloading weights.\n")
    print("```sh\nmkdir -p build\npython3 scripts/pilot_summary.py > build/pilots.md\ndiff -u docs/pilots.md build/pilots.md\n```")


if __name__ == "__main__":
    main()
