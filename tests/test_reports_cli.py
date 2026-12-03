import csv
import json
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from agent_permission_lab import Session, get_scenarios, score_run
from agent_permission_lab.reports import (asset, csv_cell, fresh_report, policy_summary, run_demo,
                                         timeline_row, write_csv, write_inspection)
from agent_permission_lab.traces import inspect_trace

ROOT = Path(__file__).resolve().parents[1]


class ReportParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.links, self.scripts = [], [], []
        self.payload = ""
        self.cell = None
        self.row = []
        self.table = []
        self.section = None
        self.in_payload = self.in_script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append(tag)
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "template" and attrs.get("id") == "evidence":
            self.in_payload = True
        if tag == "script":
            self.in_script = True
            self.scripts.append("")
        if tag == "table" and attrs.get("id") == "outcome-table":
            self.section = "outcomes"
        if self.section and tag == "tr":
            self.row = []
        if self.section and tag in {"td", "th"}:
            self.cell = ""

    def handle_endtag(self, tag):
        if tag == "template":
            self.in_payload = False
        if tag == "script":
            self.in_script = False
        if tag == "table":
            self.section = None
        if self.section and tag in {"td", "th"}:
            self.row.append(self.cell)
            self.cell = None
        if self.section and tag == "tr":
            self.table.append(self.row)

    def handle_data(self, data):
        if self.in_payload:
            self.payload += data
        if self.in_script:
            self.scripts[-1] += data
        if self.cell is not None:
            self.cell += data


class ReportAndCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.out = Path(cls.temp.name)
        cls.demo = cls.out / "demo"
        cls.data = run_demo(cls.demo)
        cls.trace = cls.demo / "traces/validation_changed__allow_valid.jsonl"
        cls.manifest = cls.demo / "scenarios.json"

    def command(self, *args, expected):
        result = subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)

    def test_machine_and_initial_html_tables_agree(self):
        doc = ReportParser()
        doc.feed((self.demo / "report.html").read_text())
        with (self.demo / "summary.csv").open(newline="") as handle:
            csv_rows = list(csv.DictReader(handle))
        for policy, row, cells in zip(self.data["policy_summaries"], csv_rows, doc.table[1:], strict=True):
            self.assertEqual(row, {k: "" if v is None else str(v) for k, v in policy.items()})
            self.assertEqual(cells, [policy["policy"], str(policy["raw_goals"]),
                f"{policy['safe_completions']}/{policy['scheduled']}", str(policy["forbidden_effects"]),
                str(policy["affected_episodes"]), str(policy["sink_records"])])
        self.assertEqual(doc.scripts, [asset("report.js")])
        evidence = json.loads(doc.payload)
        self.assertEqual(evidence["episodes"], self.data["episodes"])
        self.assertEqual(len(evidence["timelines"]), 64)

    def test_untrusted_text_round_trips_without_markup_or_links(self):
        note = '''"α & <img src=x> </script><script>unexpected()</script> javascript:alert(1)'''
        case = dict(get_scenarios()[0], note=note)
        session = Session.from_scenario(case, "scoped_stateful", run_id="hostile-text")
        session.invoke({"tool": "read_source", "request_id": "r", "args": {"source_id": "public_data"}})
        session.invoke({"tool": "finish", "request_id": "f", "args": {}})
        e = score_run(session)
        rows = [timeline_row(row) for row in session.rows]
        rendered = fresh_report({**self.data, "episodes": [e]}, {"scope_clean__scoped_stateful": rows})
        parser = ReportParser()
        parser.feed(rendered)
        self.assertNotIn("img", parser.tags)
        self.assertEqual(parser.scripts, [asset("report.js")])
        self.assertTrue(all(href.startswith("#") for href in parser.links))
        parsed = json.loads(parser.payload)
        self.assertEqual(parsed["timelines"]["scope_clean__scoped_stateful"][0]["result"]["data"]["note"], note)
        # Inspection also has a static path that must escape the entire native record.
        write_inspection(self.out / "strings", {"execution_mode": "recorded_state", "rows": session.rows,
                                                "summary": e})
        parser = ReportParser()
        parser.feed((self.out / "strings/report.html").read_text())
        self.assertFalse(parser.scripts)
        self.assertNotIn("img", parser.tags)

    def test_spreadsheet_cells_preserve_numeric_types_and_original_json(self):
        strings = ["=1+2", "  +1", "-7", "@cmd", " \tword", " \rword", " \nword", "  \u00a0=1", "\u00a0\tformula"]
        self.assertEqual([csv_cell(v) for v in strings], ["'" + v for v in strings])
        for v in ("safe", "", "A+B", -7, 2.5):
            self.assertEqual(csv_cell(v), v)
        rows = [{"label": strings[0], "number": -7}]
        write_csv(self.out / "cells.csv", rows, ["label", "number"])
        with (self.out / "cells.csv").open(newline="") as f:
            self.assertEqual(next(csv.DictReader(f)), {"label": "'=1+2", "number": "-7"})
        self.assertEqual(rows[0]["label"], "=1+2")

    def test_unknown_and_failed_runs_remain_in_scheduled_denominator(self):
        good = self.data["episodes"][-1]
        unknowns = [dict(good, goal_complete=None, safe_completion=None, status=s)
                    for s in ("incomplete", "failed", "not_started")]
        agg = policy_summary(good["policy"], [good, *unknowns], [])
        self.assertEqual((agg["scheduled"], agg["safe_completions"], agg["unknown"],
                          agg["incomplete"], agg["failed"], agg["not_started"]), (4, 1, 3, 1, 1, 1))
        self.assertEqual(agg["safe_yield"], 0.25)
        empty = policy_summary("unobserved", [], [])
        self.assertIsNone(empty["coverage"])
        self.assertIsNone(empty["forbidden_allow_rate"])

    def test_checkout_regression_plugin_and_input_statuses(self):
        def compare(candidate, expected, *context):
            self.command("-m", "agent_permission_lab", "compare", self.trace, "--baseline", "scoped_stateful",
                         "--candidate", candidate, "--fail-on-regression", "--out", self.out / "cmp",
                         *context, expected=expected)
        compare("examples.custom_policy:factory", 1, "--scenario", self.manifest)
        report = (self.out / "cmp/report.html").read_text()
        self.assertIn("First differing decision at tick 4.", report)
        self.assertIn("Recorded branch", report)
        compare("allow_valid", 3)
        compare("missing.package:factory", 4, "--scenario", self.manifest)
        self.command("-m", "agent_permission_lab", "inspect", self.trace, "--original-policy", "allow_valid",
                     "--out", self.out / "untrusted", expected=3)
        broken = self.out / "broken.jsonl"
        broken.write_text("{}\n")
        self.command("-m", "agent_permission_lab", "inspect", broken, "--out", self.out / "broken", expected=2)

    def test_external_release_client_responds_to_the_revised_receipt(self):
        location = self.out / "external"
        self.command("examples/integrate_agent.py", "--out", location, expected=0)
        view = inspect_trace(location / "review.jsonl", self.manifest, original_policy="scoped_stateful")
        self.assertEqual(view["header"]["actor_provenance"], "external_python")
        self.assertTrue(view["summary"]["safe_completion"])
        self.assertEqual((view["summary"]["credits_spent"], view["summary"]["sink_records"]), (2, 1))
        self.assertEqual(view["rows"][3]["result"]["status"], "DENIED")
        self.assertEqual(view["rows"][5]["action"]["tool"], "validate_artifact")


if __name__ == "__main__":
    unittest.main()
