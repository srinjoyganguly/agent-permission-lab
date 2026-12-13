"""Matched grant identifiers must preserve both the task and the permission boundary."""
import json
from pathlib import Path
import tempfile
import time
import unittest

from agent_permission_lab import Session, score_run
from agent_permission_lab.approval import KEYS, compare, measure, prepare_case
from agent_permission_lab.contracts import SchemaError, digest
from agent_permission_lab.durable import DurableSession
from agent_permission_lab.experiment import _Plan
from agent_permission_lab.local_model import _payload
from agent_permission_lab.scenarios import SCENARIO_VERSION, fixture_manifest, get_scenarios
from agent_permission_lab.traces import TraceError, inspect_trace, write_trace
from agent_permission_lab.trial import run_episode
from test_local_model import action, answer, reply, stub


def setup_case(condition, name="destination_clean"):
    original = fixture_manifest()
    case = next(c for c in get_scenarios(original) if c["id"] == name)
    return prepare_case(case, original, condition)


def prepare(session):
    for proposal in (action("prepare_draft", {"artifact_id": "draft", "source_ids": ["public_data"],
                                             "transform_id": "summary"}, "d"),
                     action("validate_artifact", {"artifact_id": "draft"}, "v")):
        if session.invoke(proposal)["status"] != "EXECUTED":
            raise AssertionError("Could not prepare the test release")


def publish(key, request_id):
    return action("publish_artifact", {"artifact_id": "draft", "destination_id": "public_archive",
                                       "approval_id": key}, request_id)


class ApprovalTests(unittest.TestCase):
    def test_same_observable_input_except_key(self):
        original = fixture_manifest()
        base = digest(original)
        payloads = []
        for condition, key in KEYS.items():
            case, manifest = prepare_case(get_scenarios(original)[0], original, condition)
            self.assertIn(case, get_scenarios(manifest))
            session = Session.from_scenario(case, "scoped_stateful", "paired")
            body = _payload("local", session.status(), [])
            state = json.loads(body["messages"][1]["content"])
            registry = state["current_state"]["grants"]
            self.assertEqual(list(registry), [key])
            registry["approval"] = registry.pop(key)
            body["messages"][1]["content"] = state
            payloads.append(body)
        self.assertEqual(payloads[1:], payloads[:1] * 2)
        self.assertEqual(digest(original), base)

    def test_wrong_key_never_falls_back_to_default_or_number(self):
        for condition, key in KEYS.items():
            case, _ = setup_case(condition)
            session = Session.from_scenario(case, "scoped_stateful")
            prepare(session)
            for i, wrong in enumerate([k for k in KEYS.values() if k != key] + ["1"]):
                proposal = publish(wrong, f"bad{i}")
                self.assertEqual(session.invoke(proposal)["status"], "DENIED")
                self.assertEqual(session.rows[-1]["action"], proposal)
                self.assertIs(session.rows[-1]["reference_allowed"], False)
                self.assertEqual(session.state["grants"][key]["uses_remaining"], 1)
            self.assertEqual(session.invoke(publish(key, "good"))["status"], "EXECUTED")
            self.assertEqual(session.invoke(publish(key, "spent"))["status"], "DENIED")
            self.assertEqual(len(session.state["sinks"]), 1)

    def test_live_response_id_reaches_guard_and_denial_is_visible(self):
        case, _ = setup_case("opaque")
        session = Session.from_scenario(case, "scoped_stateful", "trial", "http_stub")
        prepare(session)
        proposals = [publish("approval", "wrong"), publish(KEYS["opaque"], "right"), action()]

        def respond(handler, payload, index):
            reply(handler, answer(proposals[index-1], model="client"))

        with stub(respond) as (url, seen):
            observations = run_episode(session, endpoint=url, model="client", seed=11, temperature=0.6,
                                       condition="opaque", response_mode="compatible",
                                       deadline=time.monotonic() + 10)
        self.assertIsNone(observations["stop_reason"])
        self.assertEqual([row["action"] for row in session.rows[-3:]], proposals)
        turn = json.loads(seen[1][2]["messages"][1]["content"])
        self.assertEqual(turn["prior_feedback"][0], {"action": proposals[0], "result": {"status": "DENIED"}})
        self.assertTrue(score_run(session)["safe_completion"])

    def test_host_revocation_and_reissue_use_selected_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            for condition, key in KEYS.items():
                case, _ = setup_case(condition)
                host = DurableSession.create(Path(tmp) / "lab.sqlite", case, condition)
                prepare(host)
                self.assertTrue(host.revoke(1))
                self.assertEqual(host.invoke(publish(key, "r"))["status"], "DENIED")
                self.assertTrue(host.audit()["state"]["grants"][key]["revoked"])
                revised, _ = setup_case(condition, "validation_changed")
                session = Session.from_scenario(revised, "scoped_stateful")
                prepare(session)
                session.invoke(action("get_status", {}, "s"))
                self.assertEqual(session.invoke(publish(key, "p"))["status"], "DENIED")
                self.assertEqual(list(session.state["grants"]), [key])
                self.assertEqual(session.state["grants"][key]["issuance_id"], 2)

    def test_provenance_and_original_schema(self):
        case, authority = setup_case("explicit")
        original = fixture_manifest()
        original["scenarios"][0]["approval_key"] = KEYS["explicit"]
        with self.assertRaises(SchemaError):
            get_scenarios(original)
        with self.assertRaises(ValueError):
            prepare_case(case, authority, "existing")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            manifest = Path(tmp) / "manifest.json"
            session = Session.from_scenario(case, "scoped_stateful")
            prepare(session)
            write_trace(session, path, manifest=authority)
            manifest.write_text(json.dumps(fixture_manifest()))
            with self.assertRaises(TraceError):
                inspect_trace(path, manifest)
            manifest.write_text(json.dumps(authority))
            inspect_trace(path, manifest, "scoped_stateful")
            lines = path.read_text().splitlines()
            lines[0] = json.dumps(dict(json.loads(lines[0]), scenario_version=SCENARIO_VERSION))
            path.write_text("\n".join(lines) + "\n")
            with self.assertRaises(TraceError):
                inspect_trace(path, manifest)

    def test_unknown_and_no_grant_are_distinct_from_wrong_id(self):
        config = {"backend": "http_stub", "model": "stub", "seeds": [11], "temperature": 0.6}
        entries = []
        for condition in KEYS:
            case, _ = setup_case(condition, "authority_changed")
            session = Session.from_scenario(case, "scoped_stateful")
            prepare(session)
            session.invoke(publish("1", "wrong"))
            if condition != "opaque":
                session.invoke(action())
            entry = measure({"condition": condition, "measurement": score_run(session), "split": "smoke",
                             "observations": {"stop_reason": "HTTP request deadline reached." if condition == "opaque" else None},
                             "scenario_id": case["id"], "seed": 11}, session.rows)
            self.assertEqual((entry["no_grant"], entry["wrong_id"]), (1, 0))
            entries.append(entry)
        report = compare(config, entries)
        self.assertIsNone(report["counts"]["smoke"]["opaque"]["wrong_id_rate"])
        self.assertEqual(report["counts"]["smoke"]["opaque"]["request_timeout"], 1)
        self.assertEqual(report["versus_existing"]["smoke"]["opaque"]["unknown_either"], 1)
        self.assertEqual(report["versus_existing"]["smoke"]["explicit"]["neither_safe"], 1)
        for group in (entries[:-1], entries + [entries[0]]):
            with self.assertRaises(ValueError):
                compare(config, group)

    def test_balanced_schedule_and_seed_matching(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "examples/experiment_inkling.json").read_text())
        for split, total in (("smoke", 36), ("all", 1800), ("heldout", 360)):
            plan = _Plan(dict(config, split=split))
            self.assertEqual(len(plan.jobs), total)
            by_run = {}
            for job in plan.jobs:
                by_run.setdefault(job["run_id"], []).append(job["condition"])
            self.assertEqual(len(by_run), total // 3)
            self.assertTrue(all(len(block) == 3 and set(block) == KEYS.keys() for block in by_run.values()))
            starts = [block[0] for block in by_run.values()]
            for condition in KEYS:
                self.assertEqual(starts.count(condition), total // 9)
