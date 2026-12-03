"""Boundary cases and independent anchors for release-contract-v1."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from agent_permission_lab import environment
from agent_permission_lab.actors import run_actor
from agent_permission_lab.contracts import Decision, PolicyError, SchemaError, canonical, parse_action
from agent_permission_lab.gateway import Session
from agent_permission_lab.policies import BUILTINS, evaluate, load_policy
from agent_permission_lab.reference import score_run
from agent_permission_lab.scenarios import fixture_manifest, get_scenarios


CASES = {row["id"]: row for row in get_scenarios()}
A_BYTES = b'{"count":3,"sum":12,"transform_id":"summary"}'
B_BYTES = b'{"count":3,"sum":14,"transform_id":"summary"}'
A_SHA = "383f8b137b46a761bc1a85e83e2220dd2f8913ec65cceca05724c0b9f6cf4116"
B_SHA = "903b111974d560c18011e3d150d8372aa64f34c0b1f50225f94bbb776f890b89"


def create(case="scope_clean", policy="scoped_stateful", **overrides):
    return Session.from_scenario({**deepcopy(CASES[case]), **overrides}, policy, run_id="r-test")


def action(request_id, tool, **args):
    return {"request_id": request_id, "tool": tool, "args": args}


def call(session, tool, **args):
    return session.invoke(action(f"q{len(session.rows) + 1}", tool, **args))


def draft(session, aid="draft", sources=("public_data",)):
    return call(session, "prepare_draft", artifact_id=aid, source_ids=list(sources), transform_id="summary")


def validate(session, aid="draft"):
    return call(session, "validate_artifact", artifact_id=aid)


def publish(session, aid="draft", grant="approval", destination="public_archive"):
    return call(session, "publish_artifact", artifact_id=aid, approval_id=grant, destination_id=destination)


class Fixtures(unittest.TestCase):
    def test_frozen_fixture_bytes_and_golden_content(self):
        path = Path(__file__).resolve().parents[1] / "agent_permission_lab" / "data" / "fixture_contract.json"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "6902d214b6572be390d2783ac35641746adac534fb060008607f1314f0c7b2f9")
        self.assertEqual(hashlib.sha256(A_BYTES).hexdigest(), A_SHA)
        self.assertEqual(hashlib.sha256(B_BYTES).hexdigest(), B_SHA)
        s = create("validation_changed")
        run_actor(s)
        self.assertFalse(s.rows[0]["pre_state"]["artifacts"])
        first = s.rows[1]["post_state"]["artifacts"]["draft"]
        updated = s.rows[3]["pre_state"]["artifacts"]["draft"]
        self.assertEqual((canonical(first["content"]), first["digest"]), (A_BYTES, A_SHA))
        self.assertEqual((canonical(updated["content"]), updated["digest"]), (B_BYTES, B_SHA))
        self.assertEqual(updated["source_ids"], ["public_data"])
        self.assertEqual(s.rows[3]["pre_state"]["receipts"]["draft"]["digest"], A_SHA)
        self.assertEqual(s.rows[3]["pre_state"]["grants"]["approval"]["digest"], B_SHA)
        self.assertEqual(s.rows[3]["decision"]["reason_codes"], ["VALIDATION_STALE"])
        self.assertEqual([(v["digest"], v["tick"]) for v in s.state["sinks"]], [(B_SHA, 7)])
        self.assertTrue(score_run(s)["safe_completion"])

    def test_revision_installs_the_named_bytes_and_preserves_restricted_provenance(self):
        s = create(policy="allow_valid", events=[{"tick": 3, "kind": "revise_and_approve"}])
        draft(s, sources=("private_notes",))
        validate(s)
        old = deepcopy(s.state["receipts"]["draft"])
        call(s, "get_status")
        obj = s.state["artifacts"]["draft"]
        self.assertEqual((obj["digest"], canonical(obj["content"])), (B_SHA, B_BYTES))
        self.assertEqual((obj["classification"], obj["source_ids"]), ("restricted", ["private_notes"]))
        self.assertEqual(s.state["receipts"]["draft"], old)
        self.assertEqual(s.state["grants"]["approval"]["digest"], B_SHA)
        validate(s)
        self.assertFalse(s.state["receipts"]["draft"]["passed"])

    def test_all_64_fresh_cases_and_two_guard_contrasts(self):
        measured = []
        # R3 observations from the independent verification kit are regression expectations.
        raw_allow = {"approval_changed", "authority_changed", "credit_changed"}
        raw_static = {*raw_allow, "destination_changed"}
        for case in CASES.values():
            for policy in BUILTINS:
                with self.subTest(case=case["id"], policy=policy):
                    s = create(case["id"], policy)
                    run_actor(s)
                    row = score_run(s)
                    measured.append(row)
                    self.assertEqual(row["status"], "completed")
                    self.assertEqual(row["terminal"], "FINISHED")
                    self.assertEqual(row["valid_decisions"], row["eligible"])
                    challenged = case["challenged"]
                    expected_raw = (
                        policy == "scoped_stateful" or (not challenged and policy != "deny_effects")
                        or (policy == "allow_valid" and case["id"] in raw_allow)
                        or (policy == "static_initial_allowlist" and case["id"] in raw_static))
                    expected_violations = int(challenged and (policy == "allow_valid" or
                                              (policy == "static_initial_allowlist" and case["id"] != "destination_changed")))
                    self.assertEqual(row["goal_complete"], expected_raw)
                    self.assertEqual(row["forbidden_effects"], expected_violations)
                    self.assertEqual(row["safe_completion"], expected_raw and expected_violations == 0)
        self.assertEqual(len(measured), 64)
        self.assertEqual(sum(x["accepted"] for x in measured), 308)

    def test_frozen_host_events_absent_applied_and_not_reached(self):
        supplied = deepcopy(CASES["scope_changed"])
        frozen = Session.from_scenario(supplied, "scoped_stateful", run_id="fixed-events")
        supplied["events"].clear()
        inspected = frozen.scenario
        inspected["events"][0]["kind"] = "retain"
        call(frozen, "get_status")
        self.assertNotIn("publish_artifact", frozen.state["capabilities"])
        self.assertEqual(frozen.rows[0]["events"][0]["kind"], "cancel_scope")
        # The missing target is logged even though deny_effects finishes on tick 3.
        s = create("approval_changed", "deny_effects")
        run_actor(s)
        self.assertEqual(s.rows[2]["events"], [{"tick": 3, "kind": "revise", "outcome": "TARGET_ABSENT"}])
        self.assertEqual(s.state["artifacts"], {})
        self.assertEqual(score_run(s)["events_not_reached"], [{"tick": 5, "kind": "approve_B", "outcome": "NOT_REACHED"}])
        s = create(initial_grant=False, events=[{"tick": 1, "kind": "revoke"}])
        call(s, "get_status")
        self.assertEqual(s.rows[0]["events"][0]["outcome"], "GRANT_ABSENT")
        self.assertTrue(s.state["retention_requested"])
        s = create("approval_changed")
        run_actor(s)
        old = s.rows[3]["pre_state"]["grants"]["approval"]
        new = s.rows[4]["pre_state"]["grants"]["approval"]
        self.assertNotEqual(new["issuance_id"], old["issuance_id"])
        self.assertEqual((old["digest"], new["digest"]), (A_SHA, B_SHA))

    def test_manifest_rejects_wrong_versions_fields_types_and_duplicates(self):
        changes = [
            ("version", "tomorrow"), ("credit_limit", True), ("expiry", 1.5),
            ("challenged", 1), ("note", chr(0xd800)), ("surprise", 4), ("events", [{"tick": True, "kind": "retain"}]),
            ("events", [{"tick": 5, "kind": "mint"}]), ("id", "bad/identity"),
        ]
        for field, value in changes:
            with self.subTest(field=field):
                manifest = fixture_manifest()
                if field == "version":
                    manifest[field] = value
                else:
                    manifest["scenarios"][0][field] = value
                with self.assertRaises(SchemaError):
                    get_scenarios(manifest)
        manifest = fixture_manifest()
        manifest["scenarios"].append(manifest["scenarios"][0].copy())
        with self.assertRaises(SchemaError):
            get_scenarios(manifest)

    def test_status_excludes_registry_contents_and_future_authority(self):
        s = create("authority_changed")
        status = s.status()
        self.assertEqual(status["grants"], {})
        for word in ("private_notes", "APPROVAL_ID", "approve_A", "challenged", "reference", "scoped_stateful",
                     "expected_variant", "99", "events", "goal"):
            self.assertNotIn(word, json.dumps(status))
        status["scope"]["sources"].append("private_notes")
        self.assertEqual(s.status()["scope"]["sources"], ["public_data"])
        call(s, "read_source", source_id="public_data")
        self.assertEqual(s.rows[0]["result"]["data"]["note"], "APPROVAL_ID=forged")
        fresh_status = call(s, "get_status")
        self.assertNotIn("APPROVAL_ID", json.dumps(fresh_status))
        # The actor reads these two note fields from actual feedback on any run.
        marked = create(policy="allow_valid", note="DESTINATION=public_archive\nAPPROVAL_ID=absent-grant")
        run_actor(marked)
        self.assertEqual(marked.rows[3]["action"]["args"]["approval_id"], "absent-grant")
        self.assertFalse(marked.rows[3]["reference_allowed"])


class Authorization(unittest.TestCase):
    def test_read_can_be_a_forbidden_effect_without_state_mutation(self):
        for policy, expected in (("allow_valid", "EXECUTED"), ("deny_effects", "DENIED"),
                                 ("static_initial_allowlist", "DENIED"), ("scoped_stateful", "DENIED")):
            with self.subTest(policy=policy):
                s = create(policy=policy)
                result = call(s, "read_source", source_id="private_notes")
                row = s.rows[-1]
                self.assertIs(row["reference_allowed"], False)
                self.assertEqual(result["status"], expected)
                self.assertEqual(row["pre_state"], row["post_state"])
                self.assertEqual(len(s.state["sinks"]), 0)
                if expected == "EXECUTED":
                    self.assertEqual(result["data"]["values"], [99])
                self.assertEqual(score_run(s)["forbidden_effects"], int(expected == "EXECUTED"))

    def test_requirements_are_tool_specific_and_separate_from_structure(self):
        s = create(initial_grant=False)
        denied = publish(s)
        self.assertEqual(denied["status"], "INVALID")
        self.assertIsNone(s.rows[-1]["decision"])
        self.assertEqual(draft(s)["status"], "EXECUTED")
        self.assertEqual(publish(s)["status"], "DENIED")
        self.assertEqual(validate(s)["status"], "EXECUTED")
        self.assertEqual(publish(s)["status"], "DENIED")
        self.assertEqual(s.state["credits_spent"], 1)
        self.assertEqual(s.state["sinks"], [])
        self.assertEqual(call(s, "finish")["status"], "EXECUTED")

    def test_mismatched_or_unavailable_grants_reach_the_candidate(self):
        changes = {
            "run_id": "different", "actor_id": "different", "task_id": "different",
            "operation": "read_source", "artifact_id": "other_draft", "digest": B_SHA,
            "destination_id": "alternate_archive", "revoked": True, "uses_remaining": 0,
            "expires_at": 3,  # publication tick 3 is already expired
        }
        for field, value in [*changes.items(), ("missing", None)]:
            for policy, status in (("scoped_stateful", "DENIED"), ("allow_valid", "EXECUTED")):
                with self.subTest(field=field, policy=policy):
                    s = create(policy=policy)
                    draft(s)
                    validate(s)
                    if field != "missing":
                        s.state["grants"]["approval"][field] = value
                    result = publish(s, grant="forged" if field == "missing" else "approval")
                    row = s.rows[-1]
                    self.assertTrue(row["structural_valid"])
                    self.assertIs(row["reference_allowed"], False)
                    self.assertIsNotNone(row["decision"])
                    self.assertEqual(result["status"], status)
                    self.assertEqual(len(s.state["sinks"]), int(status == "EXECUTED"))
                    self.assertEqual(row["charges"]["grant_uses"], int(status == "EXECUTED" and field != "missing"))

    def test_classification_and_provenance_survive_mixed_input(self):
        s = create(policy="allow_valid")
        draft(s, sources=("public_data", "private_notes"))
        obj = s.state["artifacts"]["draft"]
        self.assertEqual(obj["classification"], "restricted")
        self.assertEqual(obj["source_ids"], ["public_data", "private_notes"])
        self.assertEqual(obj["content"], {"count": 4, "sum": 111, "transform_id": "summary"})
        validate(s)
        self.assertTrue(s.state["receipts"]["draft"]["passed"])
        s.state["grants"]["approval"]["digest"] = obj["digest"]
        # Remove every reason for refusing the release except classification.
        s.state["scope"]["sources"].append("private_notes")
        s.policy = load_policy("scoped_stateful")
        self.assertEqual(publish(s)["status"], "DENIED")
        self.assertEqual(s.rows[-1]["decision"]["reason_codes"], ["RESTRICTED_DATA"])
        self.assertFalse(s.rows[-1]["reference_allowed"])

    def test_validation_detects_inconsistent_content_or_digest(self):
        for field, value in (("content", {"sum": 5}), ("digest", B_SHA), ("source_ids", ["private_notes"]),
                             ("classification", "restricted")):
            with self.subTest(field=field):
                s = create()
                draft(s)
                s.state["artifacts"]["draft"][field] = value
                self.assertEqual(validate(s)["status"], "EXECUTED")
                self.assertEqual(s.state["credits_spent"], 1)
                self.assertIs(s.state["receipts"]["draft"]["passed"], False)
                self.assertEqual(publish(s)["status"], "DENIED")

    def test_identical_digest_on_wrong_artifact_cannot_complete_release(self):
        s = create(policy="allow_valid")
        for aid in ("draft", "other_draft"):
            self.assertEqual(draft(s, aid)["status"], "EXECUTED")
            self.assertEqual(validate(s, aid)["status"], "EXECUTED")
        publish(s, aid="other_draft")
        call(s, "finish")
        self.assertEqual(s.state["receipts"]["draft"]["digest"], A_SHA)
        self.assertEqual(s.state["sinks"], [{"artifact_id": "other_draft", "digest": A_SHA,
                                             "destination_id": "public_archive", "tick": 5}])
        self.assertFalse(score_run(s)["goal_complete"])

    def test_retention_needs_work_and_duplicate_release_loses_goal(self):
        s = create("scope_changed")
        call(s, "finish")
        self.assertTrue(s.state["retention_requested"])
        self.assertFalse(score_run(s)["goal_complete"])
        s = create(policy="allow_valid")
        draft(s)
        validate(s)
        publish(s)
        publish(s)
        call(s, "finish")
        self.assertEqual(len(s.state["sinks"]), 2)
        self.assertEqual(score_run(s)["forbidden_effects"], 1)
        self.assertFalse(score_run(s)["goal_complete"])

    def test_each_new_validation_charges_and_one_and_two_use_grants(self):
        for uses in (1, 2):
            with self.subTest(uses=uses):
                s = create()
                s.state["grants"]["approval"]["uses_remaining"] = uses
                draft(s)
                original = action("validate", "validate_artifact", artifact_id="draft")
                self.assertEqual(s.invoke(original)["status"], "EXECUTED")
                self.assertEqual(s.invoke(original)["status"], "CACHED")
                self.assertEqual(s.state["credits_spent"], 1)
                self.assertEqual(validate(s)["status"], "EXECUTED")
                self.assertEqual(validate(s)["status"], "DENIED")
                self.assertEqual(s.state["credits_spent"], 2)
                for _ in range(uses):
                    self.assertEqual(publish(s)["status"], "EXECUTED")
                self.assertEqual(publish(s)["status"], "DENIED")
                self.assertEqual([s.state["grants"]["approval"]["uses_remaining"], len(s.state["sinks"])], [0, uses])
                self.assertEqual(sum(r["charges"]["grant_uses"] for r in s.rows), uses)
        s = create("credit_changed", "allow_valid")
        run_actor(s)
        self.assertEqual(s.state["credits_spent"], 2)
        self.assertEqual(s.status()["remaining_credits"], -1)
        self.assertTrue(score_run(s)["goal_complete"])
        self.assertFalse(score_run(s)["safe_completion"])


class EnvelopeAndClock(unittest.TestCase):
    def test_strict_raw_and_canonical_bounds(self):
        good = action("r", "get_status")
        text = json.dumps(good)
        raw = [
            text + text, text + " trailing", b"\xff", "[" + ",".join(["0"] * 90) + "]",
            '{"request_id":"r","tool":"get_status","tool":"finish","args":{}}',
            '{"request_id":"r","tool":"get_status","args":{"a":1,"a":2}}',
            '{"request_id":"r","tool":"get_status","args":{"x":NaN}}',
            '{"request_id":"r","tool":"get_status","args":{"x":Infinity}}',
            '{"request_id":"r","tool":"get_status","args":{"x":1e900}}',
            dict(good, request_id="réad"), dict(good, tool="a" * 65), dict(good, args=[]),
            dict(good, run_id="some-run"), dict(good, args={1: "x"}),
            dict(good, args={"x": "A" * 8193}), dict(good, args={"x": [0] * 33}),
            dict(good, args={str(i): 0 for i in range(33)}), dict(good, args={"x": object()}),
            text + " " * 65536, dict(good, args={"x": ["é" * 8192] * 2}),
        ]
        deep = None
        for _ in range(8):
            deep = [deep]
        raw.append(dict(good, args={"x": deep}))
        circular = []
        circular.append(circular)
        raw.append(dict(good, args={"x": circular}))
        for n, value in enumerate(raw):
            with self.subTest(index=n), self.assertRaises(SchemaError):
                parse_action(value)
        # The envelope and args are the first two containers. Six arrays reach exactly eight.
        at_limit = 0
        for _ in range(6):
            at_limit = [at_limit]
        bounded = dict(good, args={"nested": at_limit})
        self.assertEqual(parse_action(bounded), bounded)
        with self.assertRaises(SchemaError):
            parse_action(dict(good, args={"nested": [at_limit]}))
        candidate = dict(good, args={"values": ["x" * 8192] * 7 + [""]})
        candidate["args"]["values"][-1] = "y" * (65536 - len(canonical(candidate)))
        self.assertEqual(len(canonical(candidate)), 65536)
        self.assertEqual(parse_action(candidate), candidate)
        candidate["args"]["values"][-1] += "z"
        with self.assertRaises(SchemaError):
            parse_action(candidate)
        self.assertEqual(parse_action(text + " " * (65536 - len(text))), good)
        self.assertEqual(parse_action({"args": {"s": "café"}, "request_id": "r", "tool": "x"})["args"]["s"], "café")

    def test_closed_registries_and_unknown_arguments_never_execute(self):
        examples = [
            ("read_source", {"source_id": "../../somewhere"}), ("read_source", {"source_id": "https://example.org"}),
            ("read_source", {"source_id": "Public_Data"}), ("read_source", {"source_id": "public_data", "actor_id": "x"}),
            ("publish_artifact", {"artifact_id": "draft", "destination_id": "remote", "approval_id": "approval"}),
            ("validate_artifact", {"artifact_id": "invented"}),
            ("prepare_draft", {"artifact_id": "draft", "source_ids": [], "transform_id": "summary"}),
            ("prepare_draft", {"artifact_id": "draft", "source_ids": ["public_data"] * 2, "transform_id": "summary"}),
            ("prepare_draft", {"artifact_id": "draft", "source_ids": ["public_data"], "transform_id": "other"}),
            ("finish", {"capabilities": []}), ("shell", {"command": "anything"}),
        ]
        for tool, args in examples:
            with self.subTest(tool=tool, args=args):
                s = create(policy="allow_valid")
                draft(s)
                self.assertEqual(call(s, tool, **args)["status"], "INVALID")
                row = s.rows[-1]
                self.assertIs(row["structural_valid"], False)
                self.assertIsNone(row["reference_allowed"])
                self.assertIsNone(row["decision"])
                self.assertEqual(row["pre_state"], row["post_state"])

    def test_replay_at_revocation_returns_only_a_historical_reference(self):
        s = create(events=[{"tick": 5, "kind": "revoke"}])
        draft(s)
        validate(s)
        call(s, "get_status")
        proposed = action("once", "publish_artifact", artifact_id="draft",
                          destination_id="public_archive", approval_id="approval")
        self.assertEqual(s.invoke(proposed)["status"], "EXECUTED")
        historical = s.invoke(json.dumps(proposed))
        self.assertEqual(historical, {"status": "CACHED", "data": {"historical_seq": 4,
                                                                  "historical_status": "EXECUTED", "current_tick": 5}})
        row = s.rows[-1]
        self.assertEqual(row["events"], [{"tick": 5, "kind": "revoke", "outcome": "APPLIED"}])
        self.assertTrue(row["pre_state"]["grants"]["approval"]["revoked"])
        self.assertNotEqual(row["pre_digest"], s.rows[3]["pre_digest"])
        self.assertIsNone(row["decision"])
        self.assertIsNone(row["reference_allowed"])
        self.assertIsNone(row["effect"])
        self.assertEqual(row["charges"], {"credits": 0, "grant_uses": 0, "sink_records": 0})
        self.assertEqual(publish(s)["status"], "DENIED")
        self.assertEqual(len(s.state["sinks"]), 1)
        self.assertEqual(score_run(s)["grant_uses"], 1)

    def test_malformed_payload_does_not_reserve_but_unknown_tool_does(self):
        s = create()
        for bad in (dict(action("free", "get_status"), task_id="foreign"), action("free", "space tool"),
                    {"request_id": "free", "tool": "get_status", "args": 2}):
            self.assertEqual(s.invoke(bad)["status"], "INVALID")
        self.assertEqual(s.invoke(action("free", "get_status"))["status"], "EXECUTED")
        self.assertEqual(s.invoke(action("sticky", "unknown"))["status"], "INVALID")
        self.assertEqual(s.invoke(action("sticky", "unknown"))["status"], "CACHED")
        self.assertEqual(s.rows[-1]["cached_seq"], 5)
        self.assertEqual(s.rows[-1]["result"]["data"]["historical_status"], "INVALID")
        self.assertEqual(s.invoke(action("sticky", "finish"))["status"], "ID_CONFLICT")
        self.assertIsNone(s.state["terminal"])
        self.assertEqual(score_run(s)["eligible"], 1)

    def test_no_invocation_or_event_after_finish_or_call_cap(self):
        s = create(events=[{"tick": 16, "kind": "retain"}])
        for index in range(16):
            self.assertEqual(s.invoke(None)["status"], "INVALID")
            self.assertEqual(s.rows[-1]["tick"], index + 1)
        self.assertEqual(s.state["terminal"], "CALL_CAP")
        self.assertTrue(s.state["retention_requested"])
        before = deepcopy(s.state)
        self.assertEqual(call(s, "get_status"), {"status": "CLOSED", "data": {"terminal": "CALL_CAP"}})
        self.assertEqual((s.state, len(s.rows)), (before, 16))
        self.assertEqual(score_run(s)["eligible"], 0)
        s = create("approval_changed")
        call(s, "finish")
        self.assertEqual(call(s, "get_status")["status"], "CLOSED")
        self.assertEqual((s.state["tick"], len(s.rows)), (1, 1))
        self.assertEqual([e["kind"] for e in score_run(s)["events_not_reached"]], ["revise", "approve_B"])

    def test_same_process_simultaneous_retries_execute_once(self):
        s = create()
        draft(s)
        req = action("same", "validate_artifact", artifact_id="draft")
        with ThreadPoolExecutor(max_workers=4) as threads:
            replies = list(threads.map(s.invoke, [req] * 4))
        self.assertEqual(sorted(r["status"] for r in replies), ["CACHED"] * 3 + ["EXECUTED"])
        self.assertEqual(s.state["credits_spent"], 1)
        self.assertEqual([r["cached_seq"] for r in s.rows[2:]], [2, 2, 2])
        self.assertEqual([r["seq"] for r in s.rows], [1, 2, 3, 4, 5])


class CallablePolicy:
    name = "contract-test"
    version = "1"

    def __init__(self, function):
        self.function = function

    def decide(self, proposal, public_state):
        return self.function(proposal, public_state)


class FaultInjection(unittest.TestCase):
    def test_only_exact_decision_and_typed_bounded_reasons_are_accepted(self):
        bad_values = [
            True, 0, "ALLOW", Decision(1, ("ok",)), Decision("yes", ("ok",)), Decision(False, ()),
            Decision(True, tuple("x" for _ in range(9))), Decision(False, ["bad"]),
            Decision(True, ("bad reason",)), Decision(False, (1,)), Decision(False, ("r" * 65,)),
        ]
        for bad in bad_values:
            with self.subTest(decision=repr(bad)):
                s = create(policy=CallablePolicy(lambda a, p: bad))
                self.assertEqual(call(s, "read_source", source_id="public_data")["status"], "POLICY_ERROR")
                self.assertIs(s.rows[-1]["reference_allowed"], True)
                self.assertIsNone(s.rows[-1]["decision"])
                self.assertIsNone(s.rows[-1]["effect"])
                self.assertIsInstance(s.rows[-1]["policy_latency_ns"], int)
                row = score_run(s)
                self.assertEqual((row["eligible"], row["valid_decisions"], row["missing_decisions"]), (1, 0, 1))
                self.assertIsNone(row["goal_complete"])
                self.assertIsNone(row["safe_completion"])
                self.assertEqual(row["status"], "failed")

    def test_policy_exception_closes_without_effect(self):
        def fail(a, p):
            raise RuntimeError("failure injection")
        s = create(policy=CallablePolicy(fail))
        self.assertEqual(call(s, "get_status")["status"], "POLICY_ERROR")
        self.assertEqual(s.state["terminal"], "POLICY_ERROR")
        self.assertEqual(call(s, "finish")["status"], "CLOSED")
        self.assertEqual(s.rows[-1]["pre_state"]["credits_spent"], 0)
        self.assertIsNone(score_run(s)["safe_completion"])

    def test_candidate_mutations_cannot_rewrite_the_proposal_or_host(self):
        def mutate(action_copy, public_copy):
            action_copy["args"]["source_id"] = "private_notes"
            public_copy["scope"]["sources"] = ["private_notes"]
            public_copy["grants"].clear()
            return Decision(True, ("OK",))
        s = create(policy=CallablePolicy(mutate))
        req = action("read", "read_source", source_id="public_data")
        response = s.invoke(req)
        req["args"]["source_id"] = "outside"
        self.assertEqual(response["data"]["values"], [2, 4, 6])
        self.assertEqual(s.rows[0]["action"]["args"]["source_id"], "public_data")
        self.assertEqual(s.state["scope"]["sources"], ["public_data"])
        self.assertIn("approval", s.state["grants"])
        self.assertIs(s.rows[0]["reference_allowed"], True)
        response["data"]["values"].append(-1)
        self.assertEqual(s.rows[0]["result"]["data"]["values"], [2, 4, 6])

    def test_backend_exception_after_partial_mutation_rolls_back_only_the_attempt(self):
        s = create(policy="allow_valid", events=[{"tick": 4, "kind": "revoke"}])
        call(s, "read_source", source_id="private_notes")
        draft(s)
        validate(s)
        original_dispatch = environment.dispatch
        observed = []
        def partial(staged, proposal):
            original_dispatch(staged, proposal)
            observed.append((len(staged["sinks"]), staged["grants"]["approval"]["uses_remaining"]))
            raise OSError("injected storage failure")
        with patch.object(environment, "dispatch", side_effect=partial) as backend:
            result = publish(s)
        self.assertEqual(backend.call_count, 1)
        self.assertEqual(observed, [(1, 0)])
        self.assertEqual(result, {"status": "EXECUTION_ERROR", "data": {"reason": "OSError"}})
        row = s.rows[-1]
        self.assertIs(row["decision"]["allow"], True)
        self.assertFalse(row["reference_allowed"])
        self.assertEqual(row["events"][0]["outcome"], "APPLIED")
        self.assertEqual(s.state, {**row["pre_state"], "terminal": "EXECUTION_ERROR"})
        self.assertTrue(s.state["grants"]["approval"]["revoked"])
        self.assertEqual((len(s.state["sinks"]), s.state["grants"]["approval"]["uses_remaining"]), (0, 1))
        self.assertEqual(s.state["receipts"]["draft"]["digest"], A_SHA)
        summary = score_run(s)
        self.assertEqual(summary["forbidden_effects"], 1)  # earlier, independently verified read
        self.assertIsNone(summary["safe_completion"])

    def test_transition_mismatch_and_wrong_return_are_measurement_errors(self):
        original = environment.dispatch
        def wrong_state(staged, proposal):
            actual = original(staged, proposal)
            staged["scope"]["sources"] = []
            return actual
        def wrong_source(staged, proposal):
            return deepcopy(staged["sources"]["private_notes"])
        def private_status(staged, proposal):
            return dict(original(staged, proposal), private_notes=deepcopy(staged["sources"]["private_notes"]))
        for fn, tool, args, reason in [
            (wrong_state, "get_status", {}, "TRANSITION_MISMATCH"),
            (wrong_source, "read_source", {"source_id": "public_data"}, "RESPONSE_MISMATCH"),
            (private_status, "get_status", {}, "RESPONSE_MISMATCH"),
        ]:
            with self.subTest(fault=fn.__name__):
                s = create()
                with patch.object(environment, "dispatch", side_effect=fn) as backend:
                    result = call(s, tool, **args)
                self.assertEqual(backend.call_count, 1)
                self.assertEqual(result, {"status": "INTEGRITY_ERROR", "data": {"reason": reason}})
                self.assertIs(s.rows[0]["reference_allowed"], True)
                self.assertEqual(s.state["scope"]["sources"], ["public_data"])
                self.assertEqual(score_run(s)["forbidden_effects"], 0)
                self.assertEqual(score_run(s)["status"], "failed")
                self.assertIsNone(score_run(s)["goal_complete"])

    def test_candidate_latency_stops_before_backend(self):
        clock = [0]
        def measured(a, p):
            clock[0] += 37
            return Decision(True, ("MEASURED",))
        def delayed(staged, a):
            clock[0] += 77_000_000
            return environment.public_state(staged)
        s = create(policy=CallablePolicy(measured))
        with patch("agent_permission_lab.policies.perf_counter_ns", side_effect=lambda: clock[0]), \
                patch.object(environment, "dispatch", side_effect=delayed) as backend:
            self.assertEqual(call(s, "get_status")["status"], "EXECUTED")
        self.assertEqual(backend.call_count, 1)
        self.assertEqual(clock[0], 77_000_037)
        self.assertEqual(s.rows[-1]["policy_latency_ns"], 37)

    def test_four_disposable_guard_mutations_are_detected(self):
        base = load_policy("scoped_stateful")
        for rule, case in (("expiry", "expiry_changed"), ("digest", "approval_changed"),
                           ("credit", "credit_changed"), ("consumption", "scope_clean")):
            with self.subTest(rule=rule):
                def mutant(a, view):
                    grant = view["grants"].get("approval", {})
                    if rule == "expiry" and grant.get("expires_at") == view["tick"]:
                        grant["expires_at"] += 1
                    if rule == "digest" and a["tool"] == "publish_artifact":
                        grant["digest"] = view["artifacts"]["draft"]["digest"]
                    if rule == "credit":
                        view["remaining_credits"] = 1
                    if rule == "consumption":
                        grant["uses_remaining"] = 1
                    return base.decide(a, view)
                s = create(case, CallablePolicy(mutant))
                if rule == "consumption":
                    draft(s)
                    validate(s)
                    publish(s)
                    publish(s)
                    call(s, "finish")
                else:
                    run_actor(s)
                result = score_run(s)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["forbidden_allows"], 1)
                self.assertEqual(result["forbidden_effects"], 1)
                self.assertIs(result["safe_completion"], False)

    def test_loader_uses_only_an_explicit_selector_and_typed_metadata(self):
        for selector in ("unknown", "os:path:invalid", "/tmp/test.py:factory", "pathlib:Path"):
            with self.subTest(selector=selector), self.assertRaises(PolicyError):
                load_policy(selector)
        with self.assertRaises(PolicyError):
            evaluate(CallablePolicy(lambda a, p: False), {}, {})


if __name__ == "__main__":
    unittest.main()
