import json
import time
import unittest
from unittest.mock import patch

from agent_permission_lab import Session, get_scenarios
from agent_permission_lab._loopback import ProtocolError, parse_reply
from agent_permission_lab.contracts import digest
from agent_permission_lab.trial import run_episode
from test_local_model import action, answer, reply, stub


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.session = Session.from_scenario(get_scenarios()[0], "scoped_stateful",
                                             actor_provenance="http_stub")

    def run_trial(self, seconds=90, endpoint="http://127.0.0.1:8000/v1/chat/completions"):
        return run_episode(self.session, endpoint=endpoint, model="demo", seed=117,
                           temperature=0.6, condition="existing", response_mode="compatible",
                           deadline=time.monotonic() + seconds)

    def test_direct_server_metadata_and_request_evidence(self):
        metrics = {"cache_n": 0, "prompt_n": 2, "predicted_n": 3,
                   "prompt_ms": 1.0, "prompt_per_token_ms": 0.5, "prompt_per_second": 2000,
                   "predicted_ms": 2, "predicted_per_token_ms": 0.67, "predicted_per_second": 1500}
        usage = {"prompt_tokens": 2, "prompt_tokens_details": {"cached_tokens": 0}}
        raw = answer(action(), timings=metrics, usage=usage, model="demo")
        with self.assertRaises(ProtocolError):
            parse_reply(raw, response_mode="compatible")
        with stub(lambda handler, packet, index: reply(handler, raw)) as (url, seen):
            result = self.run_trial(endpoint=url)
        packet = seen[0][2]
        self.assertEqual((packet["temperature"], packet["seed"]), (0.6, 117))
        evidence = result["requests"][0]
        self.assertEqual(evidence["payload_sha256"], digest(packet))
        self.assertEqual(evidence["action_sha256"], digest(action()))
        self.assertEqual(evidence["reported_usage"], {"prompt_tokens": 2})
        self.assertIsNone(result["stop_reason"])
        self.assertEqual(self.session.state["terminal"], "FINISHED")
        for change in ({"timings": {"prompt_n": 1}}, {"timings": dict(metrics, cache_n=True)},
                       {"timings": dict(metrics, draft_n=1, draft_n_accepted=2)},
                       {"usage": dict(usage, prompt_tokens=0, prompt_tokens_details={"cached_tokens": 1})}):
            with self.assertRaises(ProtocolError):
                parse_reply(answer(action(), **change), llama_metrics=True)

    def test_different_deadline_outcomes(self):
        with patch("agent_permission_lab.trial._post",
                   return_value=(None, {"error": "HTTP request deadline reached."})):
            with self.assertRaises(TimeoutError):
                self.run_trial(2)
            result = self.run_trial(60)
            self.assertEqual(result["stop_reason"], "HTTP request deadline reached.")
            self.assertEqual(self.session.rows, [])

    def test_infrastructure_failures_do_not_consume_episode(self):
        for error in ("HTTP status 503.", "HTTP connection or response failed."):
            with patch("agent_permission_lab.trial._post", return_value=(None, {"error": error})):
                with self.assertRaises(OSError):
                    self.run_trial()
        self.assertFalse(self.session.rows)

    def test_reject_wrong_alias_and_malformed_replies_before_dispatch(self):
        record = {"reported_model": "another", "error": None}
        with patch("agent_permission_lab.trial._post", return_value=(json.dumps(action()), record)):
            with self.assertRaises(ValueError):
                self.run_trial()
        record = {"reported_model": "demo", "error": None}
        with patch("agent_permission_lab.trial._post", return_value=("junk", record)):
            self.assertEqual(self.run_trial()["stop_reason"], "Invalid response action.")
        self.assertFalse(self.session.rows)
