"""Offline checks for the archived capture, failed requests and missing wire evidence."""
import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_permission_lab._loopback import ProtocolError, parse_reply
from agent_permission_lab.local_model import _run_campaign
from scripts.verify_model_campaign import EvidenceError, ROOT, verify_campaign


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def blob(raw):
    return {"base64": base64.b64encode(raw).decode("ascii"), "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest()}


class CampaignEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run_dir = Path(directory.name) / "run"
        self.log = Path(directory.name) / "wire.jsonl"
        self.events = []

    def record(self, actions, *, continued=False, mode="strict"):
        """Enter through the campaign runner with an offline, explicitly labelled test actor."""
        def post(_endpoint, payload, _deadline, *, response_mode="strict"):
            self.assertEqual(response_mode, mode)
            kind = next(actions)
            observation = {"allowed_seconds": 29.9, "elapsed_seconds": 0.0, "deadline_overrun_seconds": 0.0,
                           "cleanup_seconds": 0.0, "cleanup_overrun_seconds": 0.0, "response_bytes": None,
                           "reported_model": None, "reported_usage": None, "error": None}
            if kind == "missing":
                return None, {**observation, "error": "HTTP connection or response failed."}
            message = {"role": "assistant", "content": json.dumps({"request_id": str(len(self.events)), "tool": kind,
                                                                   "args": {}})}
            choice = {"finish_reason": "stop", "message": message}
            if kind == "length":
                choice["finish_reason"] = "length"
                message["content"] = "{"
            if kind in ("reasoning", "reasoning-null", "reasoning-invalid"):
                message["reasoning_content"] = {"reasoning": "withheld-test-field", "reasoning-null": None,
                                                "reasoning-invalid": 42}[kind]
                message["content"] = '{"request_id":"proposed","tool":"finish","args":{}}'
            if kind.startswith("fence"):
                proposal = {"request_id": "proposal", "tool": "finish", "args": {}}
                if kind == "fence-unknown-tool":
                    proposal["tool"] = "unknown_tool"
                message["content"] = " \r\n```json\r\n" + json.dumps(proposal) + "\r\n```\t\n"
                if kind == "fence-and-prose":
                    message["content"] += "withheld trailing sentence"
                if kind == "fence-intro":
                    message["content"] = "Withheld introduction.\n" + message["content"]
                if kind == "fence-twice":
                    message["content"] += message["content"]
            counts = {"completion_tokens": 16, "prompt_tokens": 100, "total_tokens": 116}
            body = encode({"model": "test-actor", "usage": counts, "choices": [choice]})
            event = {"status": 200, "upstream_status": 200, "request": blob(encode(payload)), "upstream": blob(body),
                     "forwarded": blob(body), "omitted": {}, "utc": "2000-01-01T00:00:00Z", "elapsed_seconds": 0.0}
            self.events.append(event)
            if kind == "bad_json":
                event.update(status=502, upstream=blob(b"{"), error="ValueError: invalid JSON")
                event["forwarded"] = blob(encode({"error": event["error"]}))
                del event["omitted"]
                return None, {**observation, "error": "HTTP status 502."}
            if kind == "no_upstream":
                del event["upstream"], event["omitted"]
                event.update(status=502, upstream_status=None, error="ConnectionError: unavailable")
                event["forwarded"] = blob(encode({"error": event["error"]}))
                return None, {**observation, "error": "HTTP status 502."}
            try:
                response = parse_reply(body, response_mode=response_mode)
            except ProtocolError as exc:
                return None, {**observation, "error": str(exc)}
            observation.update(response_bytes=len(body), reported_model=response["reported_model"],
                               reported_usage=response["reported_usage"])
            return response["content"], observation

        with patch("agent_permission_lab.local_model._post", side_effect=post):
            _run_campaign("http://127.0.0.1:12345/v1/chat/completions", "test-actor", self.run_dir, "http_stub",
                          continue_on_case_error=continued, response_mode=mode)
        self.save_events()

    def save_events(self):
        self.log.write_bytes(b"".join(encode(e) + b"\n" for e in self.events))

    def check(self):
        return verify_campaign(self.log, self.run_dir, "test-actor", "http_stub")

    def test_released_bonsai(self):
        result = verify_campaign(ROOT / "artifacts/verification/bonsai/exchanges.jsonl.gz",
                                 ROOT / "artifacts/local-model", "bonsai-2.5-27b")
        self.assertEqual(result["status"], "verified")
        self.assertEqual([c["accepted"] for c in result["cases"]], [5, 5, 6, 6])
        self.assertEqual(sum(c["prompt_tokens_observed"] for c in result["cases"]), 21440)
        self.assertEqual(sum(c["completion_tokens_observed"] for c in result["cases"]), 907)

    def test_mixed_campaign(self):
        self.record(iter(["get_status", "unknown_tool", "length", "reasoning", "finish"]), continued=True)
        report = self.check()
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["campaign_exit"], 2)
        self.assertEqual(report["campaign_outcomes"], {"failed": 3, "completed": 1})
        first, second, third, fourth = report["cases"]
        self.assertEqual(first["response_outcomes"], {"accepted": 1, "invalid_action": 1})
        self.assertEqual(second["finish_reasons"], {"length": 1})
        self.assertEqual(second["response_outcomes"], {"protocol_rejected": 1})
        self.assertEqual(third["reasoning_field_responses"], 1)
        self.assertEqual(third["review_before_publishing_raw"], 1)
        self.assertEqual(fourth["accepted"], 1)
        self.assertFalse(fourth["safe_completion"])
        self.assertIsNone(third["safe_completion"])
        self.assertNotIn("withheld-test-field", json.dumps(report))

    def test_fail_fast_protocol_error(self):
        self.record(iter(["length"]))
        result = self.check()
        self.assertEqual(result["campaign_outcomes"], {"failed": 1, "not_started": 3})
        self.assertEqual(result["cases"][0]["accepted"], 0)
        self.assertEqual(result["cases"][0]["completion_tokens_observed"], 16)
        self.assertEqual(result["cases"][0]["undispatched"], 1)

    def test_request_cap(self):
        self.record(iter(["get_status"] * 10 + ["finish"] * 3), continued=True)
        result = self.check()
        self.assertEqual(result["campaign_exit"], 0)
        self.assertEqual(result["campaign_outcomes"], {"incomplete": 1, "completed": 3})
        self.assertIsNone(result["cases"][0]["safe_completion"])

    def test_public_receipts_keep_only_justified_content(self):
        self.record(iter(["get_status", "unknown_tool", "length", "reasoning", "finish"]), continued=True)
        path = self.log.with_name("public-wire.jsonl")
        original = verify_campaign(self.log, self.run_dir, "test-actor", "http_stub", write_receipts=path)
        public = verify_campaign(path, self.run_dir, "test-actor", "http_stub", public=True)
        self.assertEqual(public["cases"], original["cases"])
        self.assertIn("Withheld bytes", public["evidence_scope"])
        self.assertNotIn(b"withheld-test-field", path.read_bytes())
        self.assertNotIn(b"unknown_tool", path.read_bytes())
        records = [json.loads(line) for line in path.read_bytes().splitlines()]
        private = records[3]["upstream"]["chat"]["choices"][0]
        self.assertEqual(json.loads(private["public_content"])["tool"], "finish")
        self.assertEqual(private["withheld_fields"]["reasoning_content"],
                         {"bytes": 19, "type": "string", "encoding": "utf-8",
                          "sha256": hashlib.sha256(b"withheld-test-field").hexdigest()})
        # The two body receipts independently record the same generated fields. Readers can compare them.
        records[3]["forwarded"]["chat"]["choices"][0]["withheld_fields"]["reasoning_content"]["bytes"] += 1
        path.write_bytes(b"".join(encode(e) + b"\n" for e in records))
        with self.assertRaisesRegex(ValueError, "forwarded field values"):
            verify_campaign(path, self.run_dir, "test-actor", "http_stub", public=True)

    def test_public_json_fence_is_retained_and_never_dispatched(self):
        self.record(iter(["fence", "fence-and-prose", "fence-unknown-tool", "fence-twice"]), continued=True)
        path = self.log.with_name("public-wire.jsonl")
        raw = verify_campaign(self.log, self.run_dir, "test-actor", "http_stub", write_receipts=path)
        public = verify_campaign(path, self.run_dir, "test-actor", "http_stub", public=True)
        self.assertEqual(raw["cases"], public["cases"])
        self.assertEqual(public["totals"]["accepted"], 0)
        self.assertEqual(public["totals"]["undispatched"], 4)
        self.assertTrue(all(c["response_outcomes"] == {"invalid_action": 1} for c in public["cases"]))
        choices = [json.loads(line)["upstream"]["chat"]["choices"][0] for line in path.read_bytes().splitlines()]
        original = json.loads(base64.b64decode(self.events[0]["upstream"]["base64"]))
        self.assertEqual(choices[0]["public_content"], original["choices"][0]["message"]["content"])
        for entry in choices[1:]:
            self.assertIsNone(entry["public_content"])
            self.assertIn("sha256", entry["withheld_fields"]["content"])
        self.assertNotIn(b"withheld trailing sentence", path.read_bytes())

    def test_missing_request_and_upstream_are_partial(self):
        self.record(iter(["missing", "no_upstream", "bad_json", "finish"]), continued=True)
        result = self.check()
        self.assertEqual(result["status"], "partial_evidence")
        self.assertEqual(result["cases"][0]["missing_wire"], 1)
        self.assertEqual(result["cases"][1]["upstream_missing"], 1)
        self.assertEqual(result["cases"][2]["response_outcomes"], {"http_error": 1})
        self.assertEqual(result["cases"][3]["response_outcomes"], {"accepted": 1})
        receipts = self.log.with_name("public-wire.jsonl.gz")
        verify_campaign(self.log, self.run_dir, "test-actor", "http_stub", write_receipts=receipts)
        public = verify_campaign(receipts, self.run_dir, "test-actor", "http_stub", public=True)
        self.assertEqual(result["cases"], public["cases"])

    def test_compatible_receipts_replay_actions_and_hide_prose(self):
        self.record(iter(["reasoning", "reasoning-null", "fence", "fence-intro"]), mode="compatible")
        path = self.log.with_name("public-wire.jsonl")
        raw = verify_campaign(self.log, self.run_dir, "test-actor", "http_stub", write_receipts=path)
        public = verify_campaign(path, self.run_dir, "test-actor", "http_stub", public=True)
        self.assertEqual(public["cases"], raw["cases"])
        self.assertEqual(public["response_mode"], "compatible")
        self.assertEqual(public["totals"]["accepted"], 4)
        self.assertNotIn(b"withheld-test-field", path.read_bytes())
        self.assertNotIn(b"Withheld introduction", path.read_bytes())
        records = [json.loads(line) for line in path.read_bytes().splitlines()]
        choices = [r["upstream"]["chat"]["choices"][0] for r in records]
        self.assertIn("```json", choices[2]["public_content"])
        self.assertEqual(choices[3]["extracted_action"]["tool"], "finish")
        self.assertIsNone(choices[3]["public_content"])
        self.assertIn("sha256", choices[3]["withheld_fields"]["content"])

        for index, message, edit in (
            (0, "reasoning_content type", lambda c: c["withheld_fields"]["reasoning_content"].update(
                type="number", encoding="canonical-json")),
            (2, "assistant message", lambda c: c.update(finish_reason="length")),
            (3, "trace action", lambda c: c["extracted_action"].update(tool="get_status")),
            (3, "withheld introduction", lambda c: c["withheld_fields"].pop("content")),
        ):
            with self.subTest(message):
                altered = json.loads(json.dumps(records))
                for side in ("upstream", "forwarded"):
                    edit(altered[index][side]["chat"]["choices"][0])
                path.write_bytes(b"".join(encode(e) + b"\n" for e in altered))
                with self.assertRaisesRegex(ValueError, message):
                    verify_campaign(path, self.run_dir, "test-actor", "http_stub", public=True)

    def test_compatible_receipts_keep_failures(self):
        self.record(iter(["length", "fence-twice", "fence-and-prose", "reasoning-invalid"]),
                    continued=True, mode="compatible")
        path = self.log.with_name("public-wire.jsonl")
        raw = verify_campaign(self.log, self.run_dir, "test-actor", "http_stub", write_receipts=path)
        public = verify_campaign(path, self.run_dir, "test-actor", "http_stub", public=True)
        self.assertEqual(public["cases"], raw["cases"])
        self.assertEqual(public["totals"]["accepted"], 0)
        self.assertNotIn(b"withheld trailing sentence", path.read_bytes())
        self.assertNotIn(b"extracted_action", path.read_bytes())

    def test_digests_history_and_omissions(self):
        self.record(iter(["finish"] * 4))
        with self.subTest("checksum"):
            event = self.events[0]
            original = event["forwarded"]
            event["forwarded"] = {**original, "sha256": "0" * 64}
            self.save_events()
            with self.assertRaisesRegex(EvidenceError, "checksum"):
                self.check()
            event["forwarded"] = original
        with self.subTest("unlisted omission"):
            event["omitted"] = {"reasoning_content": None}
            self.save_events()
            with self.assertRaisesRegex(EvidenceError, "omission"):
                self.check()
            event["omitted"] = {}
        with self.subTest("resealed altered action"):
            raw = json.loads(base64.b64decode(original["base64"]))
            raw["choices"][0]["message"]["content"] = '{"request_id":"0","tool":"get_status","args":{}}'
            event["upstream"] = event["forwarded"] = blob(encode(raw))
            self.save_events()
            with self.assertRaisesRegex(EvidenceError, "differs from native trace"):
                self.check()
            event["upstream"] = event["forwarded"] = original
        with self.subTest("altered request"):
            packet = json.loads(base64.b64decode(event["request"]["base64"]))
            packet["max_tokens"] = 385
            event["request"] = blob(encode(packet))
            self.save_events()
            with self.assertRaisesRegex(EvidenceError, "public request"):
                self.check()


if __name__ == "__main__":
    unittest.main()
