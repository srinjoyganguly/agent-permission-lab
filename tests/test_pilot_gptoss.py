"""The public-channel diagnostic cannot replace the scored gpt-oss outcomes."""

from collections import Counter
from datetime import datetime
import json
import unittest

from agent_permission_lab.contracts import digest
from scripts.probe_gptoss import PILOT, PROFILE, ROOT, SUFFIX, classify, rejected_inputs

DIAGNOSTIC = ROOT / "artifacts/diagnostics/gpt-oss-20b/rejected-prompts.json"


class GptOssDiagnosticTests(unittest.TestCase):
    def test_fresh_samples_reuse_only_the_rejected_requests(self):
        runtime = json.loads((PILOT / "runtime.json").read_bytes())
        report = json.loads((PILOT / "verification.json").read_bytes())
        probe = json.loads(DIAGNOSTIC.read_bytes())
        self.assertIs(probe["scored"], False)
        self.assertEqual(report["outcomes"], {"incomplete": 36})
        self.assertEqual(report["guard_decisions"], {"allowed": 2})
        self.assertEqual(probe["history_sha256"], report["history_sha256"])
        self.assertGreater(datetime.fromisoformat(probe["start_utc"]), datetime.fromisoformat(runtime["end_utc"]))
        self.assertEqual(probe["template_append"], SUFFIX)
        base, changed = probe["samples"]
        self.assertEqual((base["arm"], changed["arm"]), ("embedded", "final_prefix"))
        self.assertEqual(base["template_sha256"], runtime["server"]["chat_template_sha256"])
        self.assertNotEqual(changed["template_sha256"], base["template_sha256"])
        expected = [(i, turn, digest(body)) for i, turn, body, _ in rejected_inputs(json.loads(PROFILE.read_bytes()))]
        self.assertEqual(len(expected), 36)
        for arm in probe["samples"]:
            actual = [(r["episode"], r["turn"], r["payload_sha256"]) for r in arm["replies"]]
            self.assertEqual(actual, expected)
            for reply in arm["replies"]:
                self.assertLessEqual(set(reply), {"episode", "turn", "payload_sha256", "public_text",
                                                  "reasoning_present", "finish_reason", "classification", "tool"})
        self.assertEqual(Counter(r["classification"] for r in base["replies"]),
                         {"response_rejected": 35, "invalid_arguments": 1})
        self.assertEqual(sum(not r["public_text"] and r["reasoning_present"] for r in base["replies"]), 35)
        self.assertTrue(all(r["classification"] == "valid" for r in changed["replies"]))
        self.assertEqual(Counter(r["tool"] for r in changed["replies"]), {"read_source": 31, "prepare_draft": 5})
        rerun = DIAGNOSTIC.parent / "compatibility/gpt-oss-20b/runtime.json"
        self.assertEqual(changed["template_sha256"], json.loads(rerun.read_bytes())["server"]["chat_template_sha256"])

    def test_private_field_never_becomes_an_action(self):
        message = {"role": "assistant", "content": "", "reasoning_content": '{"request_id":"x","tool":"finish","args":{}}'}
        raw = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode()
        result = classify(raw, {})
        self.assertEqual(result, {"classification": "response_rejected", "finish_reason": "stop",
                                  "public_text": False, "reasoning_present": True})
        unexpected = json.dumps({"choices": [{"message": message, "finish_reason": "unexpected"}]}).encode()
        self.assertEqual(classify(unexpected, {})["finish_reason"], "other")
