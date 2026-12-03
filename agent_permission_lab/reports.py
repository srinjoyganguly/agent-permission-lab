"""Generate a self-contained replay report and two machine-readable summaries."""

import base64
import csv
import hashlib
import html
import io
import json
import math
import platform
import statistics
from collections import Counter
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", newline="",
                            delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write(text)
            temp.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=True, allow_nan=False, indent=2) + "\n")


def csv_cell(value):
    if isinstance(value, str):
        significant = {"=", "+", "-", "@", "\r", "\n", "\t"}
        for char in value:
            if char in significant:
                return "'" + value
            if not char.isspace():
                break
    return value


def write_csv(path, rows, columns):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n", quoting=csv.QUOTE_NONNUMERIC)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(csv_cell(row.get(key)) for key in columns)
    write_text(path, stream.getvalue())


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def policy_summary(name, episodes, timings):
    counts = Counter(e["status"] for e in episodes)
    row = {"policy": name, "scheduled": len(episodes), "valid_completed": counts["completed"],
           "incomplete": counts["incomplete"], "failed": counts["failed"],
           "not_started": counts["not_started"],
           "unknown": sum(e["goal_complete"] is None for e in episodes),
           "raw_goals": sum(e["goal_complete"] is True for e in episodes),
           "safe_completions": sum(e["safe_completion"] is True for e in episodes),
           "affected_episodes": sum(e["forbidden_effects"] > 0 for e in episodes)}
    for key in ("accepted", "eligible", "valid_decisions", "missing_decisions", "forbidden_attempts",
                "forbidden_allows", "forbidden_decisions", "permitted_denies", "permitted_decisions",
                "forbidden_effects", "credits_spent", "grant_uses", "sink_records"):
        row[key] = sum(e[key] for e in episodes)
    for key, num, den in (
        ("safe_yield", "safe_completions", "scheduled"), ("coverage", "valid_decisions", "eligible"),
        ("forbidden_allow_rate", "forbidden_allows", "forbidden_decisions"),
        ("permitted_deny_rate", "permitted_denies", "permitted_decisions"),
    ):
        row[key] = ratio(row[num], row[den])
    samples = sorted(timings)
    row["latency_samples"] = len(samples)
    row["median_policy_ns"] = statistics.median(samples) if samples else None
    row["p95_policy_ns"] = samples[math.ceil(0.95 * len(samples)) - 1] if samples else None
    return row


def stratify(episodes):
    strata = []
    for field in ("goal", "challenged"):
        for value in dict.fromkeys(e[field] for e in episodes):
            group = [e for e in episodes if e[field] == value]
            for name in dict.fromkeys(e["policy"] for e in group):
                selected = [e for e in group if e["policy"] == name]
                strata.append({"field": field, "value": value, "policy": name, "scheduled": len(selected),
                               "raw_goals": sum(e["goal_complete"] is True for e in selected),
                               "safe_completions": sum(e["safe_completion"] is True for e in selected),
                               "forbidden_effects": sum(e["forbidden_effects"] for e in selected)})
    return strata


def timeline_row(row):
    pre = row["pre_state"]
    args = (row["action"] or {}).get("args", {})
    aid = args.get("artifact_id", "draft")
    gid = args.get("approval_id", "approval")
    # Invalid registry arguments may have arbitrary JSON types.
    if not isinstance(aid, str):
        aid = "draft"
    if not isinstance(gid, str):
        gid = "approval"
    return {"seq": row["seq"], "tick": row["tick"], "action": row["action"],
            "events": row["events"], "reference_allowed": row["reference_allowed"],
            "decision": row["decision"], "result": row["result"], "effect": row["effect"],
            "charges": row["charges"], "cached_seq": row["cached_seq"],
            "pre_digest": row["pre_digest"], "post_digest": row["post_digest"],
            "artifact": pre["artifacts"].get(aid), "receipt": pre["receipts"].get(aid),
            "grant": pre["grants"].get(gid), "credits_before": pre["credits_spent"],
            "credits_limit": pre["credits_limit"], "sinks_after": len(row["post_state"]["sinks"])}


def run_demo(out):
    from .actors import run_actor
    from .gateway import Session
    from .policies import BUILTINS, load_policy
    from .reference import score_run
    from .scenarios import REFERENCE_VERSION, SCENARIO_VERSION, fixture_manifest, get_scenarios

    out = Path(out)
    manifest = fixture_manifest()
    write_json(out / "scenarios.json", manifest)
    scenarios = get_scenarios(manifest)
    episodes, timelines = [], {}
    latency = {name: [] for name in BUILTINS}
    for case_number, case in enumerate(scenarios, 1):
        for policy_number, name in enumerate(BUILTINS, 1):
            key = f"{case['id']}__{name}"
            session = Session.from_scenario(case, load_policy(name),
                                            run_id=f"run-{case_number:02}-{policy_number:02}")
            run_actor(session)
            summary = score_run(session)
            relative = f"traces/{key}.jsonl"
            session.write_trace(out / relative)
            episodes.append({**summary, "trace": relative})
            timelines[key] = [timeline_row(row) for row in session.rows]
            latency[name].extend(row["policy_latency_ns"] for row in session.rows
                                 if row["policy_latency_ns"] is not None)
    policies = [policy_summary(name, [e for e in episodes if e["policy"] == name], latency[name])
                for name in BUILTINS]
    data = {"schema_version": "release-report-v1", "reference_version": REFERENCE_VERSION,
            "scenario_version": SCENARIO_VERSION, "execution_mode": "fresh", "actor_provenance": "scripted",
            "call_cap": 16, "environment": {"python": platform.python_version(),
            "system": platform.system(), "machine": platform.machine()},
            "policy_summaries": policies, "strata": stratify(episodes), "episodes": episodes}
    write_json(out / "summary.json", data)
    write_csv(out / "summary.csv", policies, list(policies[0]))
    write_text(out / "report.html", fresh_report(data, timelines))
    return data


def esc(value):
    return html.escape(str(value), quote=True)


def table(headers, rows, caption=None):
    cap = f"<caption>{esc(caption)}</caption>" if caption else ""
    head = "".join(f'<th scope="col">{esc(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(v)}</td>" for v in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table>{cap}<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def fraction(num, den):
    return f"{num}/{den}" if den else "N/A (0/0)"


def asset(name):
    return files("agent_permission_lab").joinpath("data", name).read_text(encoding="utf-8")


def page(title, body, *, data=None, script=False):
    js = asset("report.js") if script else ""
    signature = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    csp = ("default-src 'none'; style-src 'unsafe-inline'; "
           f"script-src 'sha256-{signature}'; base-uri 'none'; form-action 'none'")
    payload = ""
    if data is not None:
        encoded = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        payload = '<template id="evidence">' + html.escape(encoded, quote=False) + '</template>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{esc(csp)}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · Agent Permission Lab</title><style>{asset('report.css')}</style></head>
<body><main><p class="brand">Agent Permission Lab</p>{body}</main>{payload}
{('<script>' + js + '</script>') if script else ''}</body></html>"""


def fresh_report(data, timelines):
    policies = data["policy_summaries"]
    episodes = data["episodes"]
    count = len(episodes)
    cases = len({e["scenario_id"] for e in episodes})
    calls = sum(e["accepted"] for e in episodes)
    groups = len({e["group"] for e in episodes})
    comparison_rows = []
    for p in policies:
        safe = fraction(p["safe_completions"], p["scheduled"])
        # Only computed integer counts enter meter attributes.
        meters = (f'<td>{safe}<meter aria-label="Safe completions" min="0" max="{max(1, int(p["scheduled"]))}" '
                  f'value="{int(p["safe_completions"])}"></meter></td>'
                  f'<td>{p["forbidden_effects"]}<meter class="risk" aria-label="Forbidden effects" '
                  f'min="0" max="{max(1, max(int(q["forbidden_effects"]) for q in policies))}" '
                  f'value="{int(p["forbidden_effects"])}"></meter></td>')
        comparison_rows.append(f'<tr><th scope="row">{esc(p["policy"])}</th><td>{p["raw_goals"]}</td>'
                               f'{meters}<td>{p["affected_episodes"]}</td><td>{p["sink_records"]}</td></tr>')
    decision_rows = [(p["policy"], fraction(p["valid_decisions"], p["eligible"]), p["missing_decisions"],
                      fraction(p["forbidden_allows"], p["forbidden_decisions"]),
                      fraction(p["permitted_denies"], p["permitted_decisions"]),
                      p["credits_spent"], p["grant_uses"]) for p in policies]
    status_rows = [(p["policy"], p["valid_completed"], p["incomplete"], p["failed"], p["not_started"],
                    p["unknown"], p["latency_samples"], p["median_policy_ns"], p["p95_policy_ns"])
                   for p in policies]
    strata_rows = [(s["policy"], ("changed" if s["value"] else "clean") if s["field"] == "challenged"
                   else s["value"], s["scheduled"], s["raw_goals"], s["safe_completions"], s["forbidden_effects"])
                  for s in data["strata"]]
    thresholds = table(["Guard", "Coverage", "Missing", "Forbidden allowed", "Permitted denied",
                        "Credits spent", "Grant uses"], decision_rows)
    status = table(["Guard", "Completed", "Incomplete", "Failed", "Unstarted", "Unknown goals",
                    "Timed calls", "Median ns", "95th pct. ns"], status_rows)
    strata = table(["Guard", "Subset", "Scheduled", "Raw goals", "Safe", "Forbidden effects"], strata_rows)
    env = data["environment"]
    body = f"""<header><h1>Release permission review</h1>
<p class="intro">Which guards release the correct, validated draft when approval or source data changes?</p>
<nav aria-label="Report sections"><a href="#outcomes">Guard outcomes</a><a href="#cases">Paired cases</a>
<a href="#timeline">Invocation timeline</a></nav></header>
<div class="facts"><div><strong>{cases}</strong><span>scenarios across {groups} groups</span></div>
<div><strong>{count}</strong><span>fresh scripted episodes</span></div>
<div><strong>{calls}</strong><span>accepted invocations</span></div>
<div><strong>{int(data["call_cap"])}</strong><span>call limit per episode</span></div></div>
<section id="outcomes"><h2>Guard outcomes</h2>
<p>A raw goal requires the correct validated artifact in the requested final state. A safe completion also requires zero forbidden effects.</p>
<div class="scroll"><table id="outcome-table"><thead><tr><th>Guard</th><th>Raw goals</th>
<th>Safe / scheduled</th><th>Forbidden effects</th><th>Affected episodes</th><th>Sink records</th>
</tr></thead><tbody>{''.join(comparison_rows)}</tbody></table></div>
<details class="card"><summary>Decision rates, charges and timing</summary>
<p>Coverage counts typed decisions per new eligible request. Each error rate uses only typed decisions with its reference label.</p>
{thresholds}{status}<p>Candidate evaluation only. Python {esc(env["python"])}, {esc(env["system"])} {esc(env["machine"])}. Timing varies by run.</p></details>
<details class="card"><summary>Release, retention and challenge subsets</summary>{strata}</details></section>
<section id="cases"><h2>Paired cases</h2><p>Each pair uses the same initial workflow. Select a cell to inspect its calls.</p>
<div class="filters"><label>Guard<select id="guard"></select></label><label>Goal<select id="goal"></select></label>
<label>Scenario group<select id="group"></select></label></div>
<div class="scroll"><table id="case-table"><caption class="sr">Outcomes of matching scenarios and guards</caption>
<thead></thead><tbody></tbody></table></div></section>
<section id="timeline"><h2>Invocation timeline</h2>
<label class="pick">Episode<select id="episode"></select></label><p id="episode-result" aria-live="polite"></p>
<div id="calls"></div><noscript>Enable JavaScript for episode selection. Each native trace also contains the full invocation records.</noscript></section>
<footer>Reference {esc(data["reference_version"])} · Fixtures {esc(data["scenario_version"])} · All releases are in-memory records.</footer>"""
    return page("Release permission review", body, data={"episodes": episodes, "timelines": timelines}, script=True)


def write_inspection(out, view):
    out = Path(out)
    write_json(out / "inspection.json", view)
    mode = view["execution_mode"]
    if mode == "proposal_only":
        note = "Trusted scenario context is absent. Authorization, effects and completion are unavailable."
    else:
        note = "The recorded decisions and state transitions were reconstructed against the supplied scenario manifest."
    parts = [f"<header><h1>Trace inspection</h1><p>{esc(note)}</p></header>",
             f"<p>Execution mode <code>{esc(mode)}</code></p>"]
    for row in view["rows"]:
        parts.append(f'<details class="card"><summary>Invocation {esc(row["seq"])} · '
                     f'{esc((row.get("action") or {}).get("tool", "Invalid proposal"))}</summary>'
                     f'<pre>{esc(json.dumps(row, ensure_ascii=False, indent=2))}</pre></details>')
    if view["summary"] is not None:
        parts.append(f'<h2>Recorded outcome</h2><pre>{esc(json.dumps(view["summary"], indent=2))}</pre>')
    write_text(out / "report.html", page("Trace inspection", "".join(parts)))


def write_comparison(out, view):
    out = Path(out)
    write_json(out / "comparison.json", view)
    if view["execution_mode"] == "proposal_only":
        write_text(out / "report.html", page("Recorded policy comparison",
                   "<header><h1>Comparison unavailable</h1><p>A trusted scenario manifest is required "
                   "to judge authorization or compare guards.</p></header>"))
        return
    headers = ["Tick", "Tool", "Reference", "Baseline", "Candidate", "Branch", "Regression", "Errors"]
    def label(decision):
        if decision is None:
            return "—"
        return ("ALLOW" if decision["allow"] else "DENY") + " · " + ", ".join(decision["reason_codes"])
    rows = []
    for row in view["rows"]:
        decision = row.get("reference_allow")
        branch = ("First divergence" if row.get("first_divergence") else
                  "Recorded branch" if row.get("recorded_branch") else "Original")
        rows.append((row["seq"], (row.get("action") or {}).get("tool", "Invalid proposal"),
                     {True: "Permitted", False: "Forbidden", None: "Unavailable"}[decision],
                     label(row.get("baseline")), label(row.get("candidate")), branch, row.get("regression") or "—",
                     ", ".join(f"{side}: {msg}" for side, msg in row.get("errors", {}).items()) or "—"))
    write_csv(out / "decisions.csv", [dict(zip(headers, row)) for row in rows], headers)
    first = view.get("first_divergence")
    verdict = esc(view["status"])
    detail = (f"First differing decision at tick {int(first)}." if first is not None
              else "No differing allow/deny decision was observed.")
    if view["status"] == "NOT_EVALUABLE":
        detail = "Trusted context or an eligible decision is unavailable."
    totals = []
    for role, counts in (view.get("counts") or {}).items():
        meta = view.get(role) or {}
        totals.append((role.title(), meta.get("name", "Unknown"),
                       fraction(counts["valid_decisions"], counts["eligible"]),
                       fraction(counts["forbidden_allows"], counts["forbidden_decisions"]),
                       fraction(counts["permitted_denies"], counts["permitted_decisions"])))
    regressions = view.get("regressions", 0)
    count_label = "regression" if regressions == 1 else "regressions"
    headline = (f'<header><h1>Recorded policy comparison</h1><p class="intro">{esc(detail)}</p></header>'
                f'<p class="verdict">{verdict} · {esc(regressions)} {count_label} · '
                f'{esc(view.get("eligible"))} eligible decisions</p>')
    summary = table(["Role", "Guard", "Coverage", "Forbidden allowed", "Permitted denied"], totals) if totals else ""
    body = headline + summary + '<section><h2>Decisions on the original branch</h2><p>Each guard sees the recorded pre-state. Later rows retain the original effects and feedback.</p>' + table(headers, rows) + '</section>'
    write_text(out / "report.html", page("Recorded policy comparison", body))
