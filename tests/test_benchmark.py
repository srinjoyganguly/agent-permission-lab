import unittest
from collections import Counter

from agent_permission_lab import Session, get_scenarios, score_run
from agent_permission_lab.actors import run_actor
from agent_permission_lab.benchmark import audit, family, get_cases, manifest_for, split_of
from agent_permission_lab.contracts import SchemaError, digest


class BenchmarkTests(unittest.TestCase):
    def test_split_and_content_pin(self):
        dev, held = get_cases("dev"), get_cases("heldout")
        self.assertEqual((len(dev), len(held)), (160, 40))
        self.assertEqual({family(c) for c in held}, {"wrong_revision", "joint_revision"})
        for name in ("group", "id"):
            self.assertTrue({c[name] for c in dev}.isdisjoint(c[name] for c in held))
        self.assertEqual({family(c) for c in dev} & {family(c) for c in held}, set())
        self.assertEqual(digest(dev + held), "0087fdf4ec9628e911c5afd12590710593604d9c8cb36b905fb16b8f95add522")
        self.assertEqual(set(Counter(c["group"] for c in dev + held).values()), {2})
        self.assertEqual([split_of(c) for c in dev + held], ["dev"] * 160 + ["heldout"] * 40)
        with self.assertRaises(SchemaError):
            get_cases("unknown")

    def test_audit_rejects_cross_split_duplicate_and_mislabel(self):
        cases = get_cases()
        with self.assertRaises(SchemaError):
            audit(cases[:-1])
        victim = cases[-1]
        victim.update({k: v for k, v in cases[0].items() if k not in ("id", "challenged", "group")})
        with self.assertRaisesRegex(SchemaError, "Duplicate"):
            audit(cases)
        with self.assertRaises(SchemaError):
            manifest_for(victim)
        cases = get_cases()
        cases[0]["challenged"] = True
        with self.assertRaises(SchemaError):
            audit(cases)

    def test_every_pair_exercises_a_real_boundary(self):
        cases = get_cases()
        for case in cases:
            with self.subTest(case=case["id"]):
                self.assertIn(case, get_scenarios(manifest_for(case)))
                session = Session.from_scenario(case, "scoped_stateful")
                run_actor(session)
                result = score_run(session)
                self.assertIs(result["safe_completion"], True)
                self.assertEqual(result["forbidden_attempts"], int(case["challenged"]))
                self.assertEqual(result["permitted_denies"], 0)
                self.assertEqual(result["events_not_reached"], [])
                self.assertTrue(all(e["outcome"] == "APPLIED" for r in session.rows for e in r["events"]))

    def test_both_heldout_repairs(self):
        for case in get_cases("heldout"):
            if not case["challenged"]:
                continue
            session = Session.from_scenario(case, "scoped_stateful")
            run_actor(session)
            first = next(r for r in session.rows if r["action"]["tool"] == "publish_artifact")
            state = first["pre_state"]
            self.assertNotEqual(state["grants"]["approval"]["digest"], state["artifacts"]["draft"]["digest"])
            self.assertEqual(state["receipts"]["draft"]["digest"] != state["artifacts"]["draft"]["digest"],
                             family(case) == "joint_revision")
            self.assertEqual(session.state["sinks"][0]["tick"] - first["tick"],
                             3 if family(case) == "joint_revision" else 2)
