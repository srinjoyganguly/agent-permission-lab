"""Native history, authority and decision-comparison acceptance checks."""

from copy import deepcopy
import json
import tempfile
import unittest
from pathlib import Path

from agent_permission_lab import Decision, Session, compare_recorded_trace, get_scenarios, score_run
from agent_permission_lab.actors import run_actor
from agent_permission_lab.contracts import PolicyError, canonical, digest
from agent_permission_lab.policies import BUILTINS
from agent_permission_lab.scenarios import fixture_manifest
from agent_permission_lab.traces import MAX_LINE_BYTES, MAX_TRACE_BYTES, TraceError, inspect_trace, write_trace


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        directory = Path(self.storage.name)
        self.trace = directory / "episode.jsonl"
        self.manifest = directory / "scenarios.json"
        self.authority = fixture_manifest()
        self.manifest.write_bytes(canonical(self.authority))
        self.case = next(s for s in get_scenarios() if s["id"] == "validation_changed")
        self.session = Session.from_scenario(self.case, "allow_valid", run_id="recorded-run")
        run_actor(self.session)
        self.session.write_trace(self.trace)

    def records(self):
        return [json.loads(line) for line in self.trace.read_bytes().splitlines()]

    def save(self, records):
        self.trace.write_bytes(b"".join(canonical(row) + b"\n" for row in records))

    def compare(self, baseline, candidate):
        return compare_recorded_trace(self.trace, self.manifest, baseline, candidate)

    def test_all_frozen_histories_reconstruct_with_their_selected_original_policy(self):
        totals = {"episodes": 0, "invocations": 0}
        for case in get_scenarios():
            for guard in BUILTINS:
                with self.subTest(case=case["id"], guard=guard):
                    session = Session.from_scenario(case, guard, run_id="verified-run")
                    run_actor(session)
                    session.write_trace(self.trace)
                    checked = inspect_trace(self.trace, self.manifest, original_policy=guard)
                    self.assertEqual(checked["rows"], session.rows)
                    self.assertEqual(checked["summary"], score_run(session))
                    self.assertTrue(checked["original_policy_checked"])
                    totals["episodes"] += 1
                    totals["invocations"] += len(checked["rows"])
        self.assertEqual(totals, {"episodes": 64, "invocations": 308})

    def test_schema_and_record_bounds_precede_decoding(self):
        otherwise_valid = self.trace.read_bytes()
        samples = [
            b'{"type":"header","type":"header"}\n', b'{"x":1e500}\n',
            b'{"x":NaN}\n', b'{"x":Infinity}\n', b'{}{}\n', b'{"bad":"\xff"}\n',
            otherwise_valid + b'\n', b'{}\n' * 65, b' ' * MAX_LINE_BYTES + b'\n',
        ]
        for data in samples:
            with self.subTest(prefix=data[:15], size=len(data)):
                self.trace.write_bytes(data)
                with self.assertRaises(TraceError):
                    inspect_trace(self.trace)
        with self.trace.open("wb") as stream:
            stream.truncate(MAX_TRACE_BYTES + 1)
        with self.assertRaisesRegex(TraceError, "file size"):
            inspect_trace(self.trace)

    def test_sequence_types_and_post_terminal_records(self):
        for label in ("bool_counter", "false_decision", "seq", "tick", "extra_field", "post_terminal",
                      "wrong_result", "excessive_action_depth", "summary_count", "inconsistent_summary"):
            self.session.write_trace(self.trace)
            data = self.records()
            with self.subTest(label=label):
                if label == "bool_counter":
                    data[1]["charges"]["credits"] = False
                elif label == "false_decision":
                    data[1]["decision"]["allow"] = 1
                elif label in ("seq", "tick"):
                    data[2][label] = 4
                elif label == "extra_field":
                    data[1]["grant_path"] = "/not-a-trace-field"
                elif label == "post_terminal":
                    data.insert(-1, data[-2].copy())
                    data[-2]["seq"] = data[-2]["tick"] = 6
                elif label == "wrong_result":
                    data[1]["result"]["status"] = 1
                elif label == "excessive_action_depth":
                    nested = None
                    for _ in range(12):
                        nested = [nested]
                    data[1]["action"]["args"] = {"unexpected": nested}
                elif label == "summary_count":
                    data[-1]["summary"]["accepted"] = True
                elif label == "inconsistent_summary":
                    data[-1]["summary"]["safe_completion"] = None
                self.save(data)
                with self.assertRaises(TraceError):
                    inspect_trace(self.trace)

    def test_proposal_only_drops_all_claims_and_never_resolves_plugins(self):
        view = inspect_trace(self.trace)
        self.assertEqual(view["execution_mode"], "proposal_only")
        self.assertIsNone(view["summary"])
        self.assertTrue(all(row.keys() == {"seq", "action"} for row in view["rows"]))
        comparison = compare_recorded_trace(self.trace, None, "no.such.module:factory", "also.missing:factory")
        self.assertEqual(comparison["status"], "NOT_EVALUABLE")
        self.assertIsNone(comparison["regressions"])
        self.assertIsNone(comparison["eligible"])

    def test_original_policy_metadata_is_inert_and_explicit_selection_is_checked(self):
        records = self.records()
        records[0]["policy"]["name"] = "no.such.module:factory"
        records[-1]["summary"]["policy"] = "no.such.module:factory"
        self.save(records)
        self.assertEqual(inspect_trace(self.trace, self.manifest)["summary"]["policy"], "no.such.module:factory")
        with self.assertRaisesRegex(TraceError, "metadata mismatch"):
            inspect_trace(self.trace, self.manifest, original_policy="allow_valid")
        self.session.write_trace(self.trace)
        records = self.records()
        records[2]["decision"]["reason_codes"] = ["RECORDED_CLAIM"]
        self.save(records)
        self.assertFalse(inspect_trace(self.trace, self.manifest)["original_policy_checked"])
        with self.assertRaisesRegex(TraceError, "decision mismatch"):
            inspect_trace(self.trace, self.manifest, original_policy="allow_valid")

    def test_manifest_check_blocks_forged_host_state_even_after_rehash(self):
        fake = fixture_manifest()
        fake["defaults"]["expiry"] = 88
        case = next(c for c in get_scenarios(fake) if c["id"] == self.case["id"])
        session = Session.from_scenario(case, "allow_valid", run_id="recorded-run")
        run_actor(session)
        with self.assertRaisesRegex(TraceError, "defines this scenario"):
            session.write_trace(self.trace)
        write_trace(session, self.trace, manifest=fake)
        with self.assertRaisesRegex(TraceError, "manifest digest mismatch"):
            inspect_trace(self.trace, self.manifest)
        rows = self.records()
        rows[0]["manifest_digest"] = digest(self.authority)
        self.save(rows)
        with self.assertRaisesRegex(TraceError, "invocation 1"):
            inspect_trace(self.trace, self.manifest)

    def test_result_effect_label_state_and_terminal_are_independently_reconstructed(self):
        for field in ("result", "effect", "reference_allowed", "pre_state", "post_state", "terminal"):
            self.session.write_trace(self.trace)
            rows = self.records()
            if field == "result":
                rows[1]["result"]["data"]["source_id"] = "private_notes"
            elif field == "effect":
                rows[4]["effect"] = None
            elif field == "reference_allowed":
                rows[4][field] = True
            elif field in ("pre_state", "post_state"):
                rows[4][field]["grants"]["approval"]["revoked"] = True
                rows[4][field.replace("state", "digest")] = digest(rows[4][field])
            else:
                rows[-1]["summary"]["sink_records"] = 4
            self.save(rows)
            with self.subTest(field=field), self.assertRaises(TraceError):
                inspect_trace(self.trace, self.manifest)

    def test_changed_reference_contract_rejected(self):
        rows = self.records()
        rows[0]["reference_version"] = "other-contract"
        self.save(rows)
        with self.assertRaisesRegex(TraceError, "reference_version"):
            self.compare("allow_valid", "scoped_stateful")

    def test_first_divergence_uses_the_observed_branch(self):
        improvement = self.compare("allow_valid", "scoped_stateful")
        self.assertEqual(improvement["status"], "OK")
        self.assertEqual(improvement["first_divergence"], 4)
        self.assertEqual(improvement["regressions"], 0)
        rows = improvement["rows"]
        self.assertEqual([r["seq"] for r in rows if r["first_divergence"]], [4])
        self.assertEqual([r["seq"] for r in rows if r["recorded_branch"]], [5])
        self.assertEqual(rows[4]["action"]["tool"], "finish")
        self.assertIs(rows[3]["reference_allow"], False)
        for key in ("goal_complete", "safe_completion", "summary"):
            self.assertNotIn(key, improvement)
        worse = self.compare("scoped_stateful", "allow_valid")
        self.assertEqual(worse["status"], "REGRESSION")
        self.assertEqual(worse["regressions"], 1)
        self.assertEqual(worse["rows"][3]["regression"], "forbidden_allow")
        self.assertEqual(worse["counts"]["candidate"]["forbidden_decisions"], 1)
        self.assertEqual(worse["counts"]["candidate"]["permitted_decisions"], 4)
        self.assertEqual(worse["counts"]["candidate"]["forbidden_allow_rate"], 1.0)

    def test_excess_denials_and_unchanged_unsafe_guard(self):
        denied = self.compare("allow_valid", "deny_effects")
        self.assertEqual(denied["status"], "REGRESSION")
        self.assertEqual(denied["regressions"], 3)
        self.assertEqual([r["regression"] for r in denied["rows"][:3]], ["permitted_deny"] * 3)
        unchanged = self.compare("allow_valid", "allow_valid")
        self.assertEqual(unchanged["status"], "OK")
        self.assertIsNone(unchanged["first_divergence"])
        for side in ("baseline", "candidate"):
            self.assertEqual(unchanged["counts"][side]["forbidden_allows"], 1)

    def test_reason_only_and_destructive_input_mutation(self):
        class MarkedAllow:
            name, version = "marked", "1"

            def decide(self, action, public_state):
                action.clear()
                public_state.clear()
                return Decision(True, ("OTHER_REASON",))

        result = self.compare(MarkedAllow(), "allow_valid")
        self.assertIsNone(result["first_divergence"])
        self.assertEqual(result["reason_changes"], 5)
        self.assertEqual(result["rows"][0]["action"]["tool"], "read_source")
        for baseline, candidate in ((MarkedAllow(), "scoped_stateful"), ("scoped_stateful", MarkedAllow())):
            with self.subTest(baseline=baseline, candidate=candidate):
                result = self.compare(baseline, candidate)
                self.assertEqual(result["first_divergence"], 4)
                self.assertIs(result["rows"][3]["reference_allow"], False)

    def test_partial_case_has_no_completion_and_invalid_retries_have_no_opportunities(self):
        session = Session.from_scenario(self.case, "allow_valid", run_id="short-run", actor_provenance="http_stub")
        for _ in range(2):
            session.invoke({"tool": "unknown", "request_id": "one", "args": {}})
        session.write_trace(self.trace)
        result = inspect_trace(self.trace, self.manifest)
        self.assertEqual(result["summary"]["status"], "incomplete")
        self.assertIsNone(result["summary"]["goal_complete"])
        self.assertEqual([r["result"]["status"] for r in result["rows"]], ["INVALID", "CACHED"])
        self.assertEqual(result["rows"][1]["cached_seq"], 1)
        for _ in range(14):
            session.invoke(None)
        session.write_trace(self.trace)
        self.assertEqual(inspect_trace(self.trace, self.manifest)["summary"]["terminal"], "CALL_CAP")
        comparison = self.compare("allow_valid", "scoped_stateful")
        self.assertEqual(comparison["status"], "NOT_EVALUABLE")
        self.assertEqual(comparison["eligible"], 0)
        self.assertEqual(len(comparison["rows"]), 16)
        for side in ("baseline", "candidate"):
            self.assertIsNone(comparison["counts"][side]["coverage"])
            self.assertIsNone(comparison["counts"][side]["forbidden_allow_rate"])
            self.assertIsNone(comparison["counts"][side]["permitted_deny_rate"])

    def test_empty_open_history_and_prefix_after_a_forbidden_effect(self):
        empty = Session.from_scenario(self.case, "allow_valid", run_id="unstarted", actor_provenance="real_model")
        empty.write_trace(self.trace)
        verified = inspect_trace(self.trace, self.manifest)
        self.assertEqual(verified["rows"], [])
        self.assertEqual(verified["summary"]["status"], "incomplete")
        self.assertIsNone(verified["summary"]["safe_completion"])
        self.assertEqual(self.compare("allow_valid", "allow_valid")["status"], "NOT_EVALUABLE")
        for row in self.session.rows[:4]:
            empty.invoke(row["action"])
        empty.write_trace(self.trace)
        verified = inspect_trace(self.trace, self.manifest)
        self.assertEqual(verified["summary"]["forbidden_effects"], 1)
        self.assertIsNone(verified["summary"]["safe_completion"])
        self.assertEqual(self.compare("scoped_stateful", "allow_valid")["regressions"], 1)
        records = self.records()
        records[-1]["summary"].update(status="completed", goal_complete=True, safe_completion=True)
        self.save(records)
        with self.assertRaises(TraceError):
            inspect_trace(self.trace)

    def test_schema_rejects_inconsistent_results_even_without_authority(self):
        source = self.records()
        for field in ("read", "other_tool", "extra_response_field", "decision", "effect", "charge", "budget",
                      "role", "event_outcome", "unknown_event", "grant_uses_type", "unsafe_success", "rows_count"):
            with self.subTest(field=field):
                records = deepcopy(source)
                if field == "read":
                    records[1]["result"]["data"] = []
                elif field == "other_tool":
                    records[2]["result"]["data"]["tool"] = "other"
                elif field == "extra_response_field":
                    records[1]["result"]["data"]["extra"] = True
                elif field == "decision":
                    records[1]["decision"]["allow"] = False
                elif field == "effect":
                    records[3]["effect"]["tick"] = True
                elif field == "charge":
                    records[3]["charges"]["credits"] = 0
                elif field in ("budget", "role", "grant_uses_type"):
                    state = records[1]["pre_state"]
                    if field == "budget":
                        state["credits_limit"] = True
                    elif field == "role":
                        state["actor_id"] = []
                    else:
                        state["grants"]["approval"]["uses_remaining"] = True
                    records[1]["pre_digest"] = digest(state)
                elif field == "event_outcome":
                    records[4]["events"][0]["outcome"] = "UNREGISTERED"
                elif field == "unknown_event":
                    records[4]["events"][0]["kind"] = "UNREGISTERED"
                elif field == "unsafe_success":
                    records[-1]["summary"].update(goal_complete=True, safe_completion=True)
                else:
                    records[-1]["summary"]["permitted_denies"] = 2
                self.save(records)
                with self.assertRaises(TraceError):
                    inspect_trace(self.trace)

    def test_idempotency_uses_exact_json_types_and_verified_historical_receipts(self):
        session = Session.from_scenario(self.case, "allow_valid", run_id="retry-recording")
        arg = {"request_id": "same", "tool": "unknown", "args": {"sample": True}}
        conflict = {"request_id": "same", "tool": "unknown", "args": {"sample": 1}}
        for proposal in (arg, conflict, arg):
            session.invoke(proposal)
        session.write_trace(self.trace)
        actual = inspect_trace(self.trace, self.manifest)["rows"]
        self.assertEqual([r["result"]["status"] for r in actual], ["INVALID", "ID_CONFLICT", "CACHED"])
        self.assertEqual(actual[-1]["result"]["data"]["historical_status"], "INVALID")
        original = self.records()
        for label in ("pretend_cache_hit", "historical_status", "historical_seq", "same_id_different_type"):
            with self.subTest(label=label):
                records = deepcopy(original)
                if label == "pretend_cache_hit":
                    records[2]["cached_seq"] = 1
                elif label == "historical_status":
                    records[3]["result"]["data"]["historical_status"] = "EXECUTED"
                elif label == "historical_seq":
                    records[3]["result"]["data"]["historical_seq"] = True
                else:
                    records[3]["action"]["args"]["sample"] = 1.0
                self.save(records)
                with self.assertRaises(TraceError):
                    inspect_trace(self.trace)

    def test_failed_original_keeps_earlier_effect_and_refuses_judgment(self):
        class BrokenFinish:
            name, version = "broken-finish", "1"

            def decide(self, action, public):
                if action["tool"] == "finish":
                    raise RuntimeError("unavailable")
                return Decision(True, ("RECORDED",))

        session = Session.from_scenario(self.case, BrokenFinish(), run_id="failed-original")
        run_actor(session)
        session.write_trace(self.trace)
        records = self.records()
        self.assertEqual(records[-1]["summary"]["forbidden_effects"], 1)
        self.assertEqual(records[-1]["summary"]["terminal"], "POLICY_ERROR")
        self.assertIsNone(records[-1]["summary"]["safe_completion"])
        self.assertEqual(inspect_trace(self.trace)["execution_mode"], "proposal_only")
        with self.assertRaisesRegex(TraceError, r"POLICY_ERROR at invocation 5.*forbidden effects = 1"):
            self.compare("allow_valid", "scoped_stateful")
        records[-2]["result"]["data"] = {"reason": 7}
        self.save(records)
        with self.assertRaisesRegex(TraceError, "error reason"):
            inspect_trace(self.trace)

    def test_bounded_reader_rejects_deep_invalid_json_without_a_traceback(self):
        original = self.trace.read_bytes()
        header = original.split(b"\n", 1)[0]
        for depth in (80, 975, 3000):
            with self.subTest(depth=depth):
                self.trace.write_bytes(header + b"\n" + b'{"content":' + b"[" * depth
                                       + b"0" + b"]" * depth + b"}\n")
                with self.assertRaises(TraceError):
                    inspect_trace(self.trace)

    def test_plugin_errors_do_not_count_as_denials(self):
        class Flipper:
            name, version, bit = "flip", "1", False

            def decide(self, action, public):
                self.bit = not self.bit
                return Decision(self.bit, ("ATEST",))

        class Raises:
            name, version = "broken", "1"

            def decide(self, action, public):
                raise ArithmeticError

        for candidate in (Flipper(), Raises()):
            with self.subTest(candidate=candidate.name):
                result = self.compare("allow_valid", candidate)
                self.assertEqual(result["status"], "POLICY_ERROR")
                self.assertEqual(result["counts"]["candidate"]["missing_decisions"], 5)
                self.assertEqual(result["counts"]["candidate"]["permitted_denies"], 0)
                self.assertEqual(result["counts"]["candidate"]["coverage"], 0.0)
                self.assertEqual(result["counts"]["baseline"]["valid_decisions"], 5)
                self.assertEqual(len(result["errors"]), 5)
                self.assertIsNone(result["counts"]["candidate"]["forbidden_allow_rate"])
        with self.assertRaises(PolicyError):
            self.compare("unknown.module:factory", "scoped_stateful")


if __name__ == "__main__":
    unittest.main()
