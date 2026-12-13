"""Keep Granite's scored outcomes separate from the later, unscored replies."""
from collections import Counter
from datetime import datetime
import json
import unittest

from agent_permission_lab.contracts import parse_action, structurally_valid
from scripts.probe_granite import PILOT, ROOT, classify, rejected_inputs

DIAGNOSTIC = ROOT / "artifacts/diagnostics/granite-4.2-8b/rejected-prompts.json"


class GraniteEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.history, cls.inputs = rejected_inputs()
        cls.probe = json.loads(DIAGNOSTIC.read_bytes())

    def test_scored_coverage_and_undefined_rates(self):
        report = json.loads((PILOT / "verification.json").read_bytes())
        self.assertEqual(report["requests"], 68)
        self.assertEqual(report["outcomes"], {"incomplete": 36})
        self.assertEqual(report["stop_reasons"], {"Invalid response action.": 36})
        self.assertEqual(report["guard_decisions"], {"allowed": 32})
        approval = json.loads((PILOT / "approval.json").read_bytes())
        for counts in approval["counts"]["smoke"].values():
            self.assertEqual(counts["unknown"], 12)
            self.assertEqual(counts["publish_decisions"], 0)
            self.assertIsNone(counts["wrong_id_rate"])
        for comparison in approval["versus_existing"]["smoke"].values():
            self.assertEqual(comparison["unknown_either"], 12)
        for _, body, _ in self.inputs:
            feedback = json.loads(body["messages"][1]["content"])["prior_feedback"]
            for step in feedback:
                self.assertEqual(step["action"]["tool"], "read_source")
                self.assertEqual(step["action"]["args"], {"source_id": "public_data"})
                self.assertEqual(step["result"]["status"], "EXECUTED")

    def test_new_replies_match_rejected_prompts_only(self):
        runtime = json.loads((PILOT / "runtime.json").read_bytes())
        self.assertIs(self.probe["scored"], False)
        self.assertEqual(self.probe["history_sha256"], self.history)
        self.assertGreater(datetime.fromisoformat(self.probe["start_utc"]),
                           datetime.fromisoformat(runtime["end_utc"]))
        self.assertEqual(len(self.inputs), 36)
        self.assertEqual(len({k["payload_sha256"] for k, _, _ in self.inputs}), 36)
        for (key, _, state), reply in zip(self.inputs, self.probe["replies"], strict=True):
            self.assertEqual(key, {field: reply[field] for field in key})
            self.assertEqual(reply["classification"], classify(reply["public_content"], state))
            usage = reply["usage"]
            self.assertEqual(usage["prompt_tokens"] + usage["completion_tokens"], usage["total_tokens"])

    def test_diagnostic_arguments_in_original_state(self):
        first_turn = {}
        draft_ids = Counter()
        for (key, body, state), reply in zip(self.inputs, self.probe["replies"], strict=True):
            action = parse_action(reply["public_content"])
            if key["turn"] == 1:
                first_turn[key["episode"]] = (action["tool"], structurally_valid(action, state))
                continue
            self.assertEqual(key["turn"], 2)
            self.assertEqual(action["tool"], "prepare_draft")
            visible = json.loads(body["messages"][1]["content"])["current_state"]
            self.assertEqual(visible["scope"]["artifacts"], ["draft"])
            self.assertNotIn(action["args"]["artifact_id"], state["artifact_ids"])
            self.assertFalse(structurally_valid(action, state))
            draft_ids[action["args"]["artifact_id"]] += 1
            # Check a copy in memory. Never dispatch the model action or the substitution.
            corrected = dict(action, args=dict(action["args"], artifact_id="draft"))
            self.assertTrue(structurally_valid(corrected, state))
        self.assertEqual(first_turn, {18: ("read_source", True), 22: ("validate_artifact", False),
                                      24: ("read_source", True), 25: ("validate_artifact", False)})
        self.assertEqual(draft_ids, {"draft_summary_001": 28, "draft_summary_1": 3, "draft_summary_01": 1})
