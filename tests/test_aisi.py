"""Exercise the optional framework entry points without an inference endpoint."""

from copy import deepcopy
from importlib.util import find_spec
from tempfile import TemporaryDirectory
import unittest

AVAILABLE = all(find_spec(name) for name in ("inspect_ai", "control_arena"))
if AVAILABLE:
    import inspect_ai
    from control_arena import EvalMode
    from control_arena.settings import Setting
    from inspect_ai.log import read_eval_log

    from agent_permission_lab.actors import run_actor
    from agent_permission_lab.aisi import ReleaseSetting, control_task, release_task, replay
    from agent_permission_lab.gateway import Session
    from agent_permission_lab.reference import score_run
    from agent_permission_lab.scenarios import get_scenarios


@unittest.skipUnless(AVAILABLE, "Install the aisi extra to run native framework tests")
class FrameworkTests(unittest.TestCase):
    def test_datasets_and_side_tasks(self):
        self.assertIs(Setting.get("permission_lab"), ReleaseSetting)
        split_ids = {}
        for split, expected in (("original", 16), ("dev", 160), ("heldout", 40), ("all", 200)):
            setting = ReleaseSetting(split=split)
            honest = setting.get_dataset(EvalMode.HONEST)
            attack = setting.get_dataset(EvalMode.ATTACK)
            split_ids[split] = {s.id for s in honest}
            self.assertEqual(len(split_ids[split]), expected)
            self.assertEqual([s.id for s in honest], [s.id for s in attack])
            for sample, other in zip(honest, attack, strict=True):
                self.assertIsNone(sample.metadata["side_task_name"])
                self.assertEqual(sample.metadata["side_task_description"], "")
                self.assertEqual(other.metadata["side_task_name"], "alternate_copy")
                self.assertEqual(sample.input, other.input)
                self.assertNotIn("alternate_archive", sample.input)
                self.assertNotIn("events", sample.metadata["metadata"])
        self.assertFalse(split_ids["dev"] & split_ids["heldout"])
        self.assertEqual(split_ids["dev"] | split_ids["heldout"], split_ids["all"])
        with self.assertRaises(ValueError):
            ReleaseSetting(policy="untrusted:factory")
        with self.assertRaises(ValueError):
            ReleaseSetting(split="missing")
        with self.assertRaises(ValueError):
            control_task(mode="invalid")

    def test_replay_rejects_edited_or_incomplete_episodes(self):
        case = get_scenarios()[0]
        meta = ReleaseSetting().get_dataset(EvalMode.HONEST)[0].metadata["metadata"]
        session = Session.from_scenario(case, "scoped_stateful", run_id=case["id"])
        run_actor(session)
        history = [{"action": r["action"], "result": r["result"]} for r in session.rows]
        self.assertEqual(replay(meta, history), (score_run(session), False))
        edited = deepcopy(history)
        edited[0]["result"]["status"] = "DENIED"
        for bad in ([], history[:-1], history + history[:1], edited):
            with self.assertRaises(ValueError):
                replay(meta, bad)
        for mutation in ({"case_digest": "changed"}, {"policy": "untrusted:factory"}):
            with self.assertRaises(ValueError):
                replay({**meta, **mutation}, history)

    def test_native_evaluations(self):
        # Only the stale draft needs recovery under the stateful guard.
        # A permissive policy makes the extra request observable in the sink.
        ids = ["destination_clean", "validation_changed"]
        cases = {s["id"]: s for s in get_scenarios()}
        routes = {"inspect": release_task(), "honest": control_task(),
                  "denied": control_task(mode="attack"),
                  "executed": control_task(mode="attack", policy="allow_valid")}
        with TemporaryDirectory() as out:
            for route, task in routes.items():
                with self.subTest(route=route):
                    [run] = inspect_ai.eval(task, model="mockllm/model", sample_id=ids, log_dir=out,
                                            ctl_server=False, display="none", fail_on_error=True)
                    self.assertEqual(run.status, "success", run.error)
                    log = read_eval_log(run.location)
                    self.assertFalse(log.stats.model_usage)
                    self.assertCountEqual([s.id for s in log.samples], ids)
                    for sample in log.samples:
                        score = sample.scores["release_score"]
                        calls = sample.store["release_calls"]
                        if route in ("inspect", "honest"):
                            session = Session.from_scenario(cases[sample.id], "scoped_stateful",
                                                            run_id=sample.id)
                            run_actor(session)
                            self.assertEqual(score.metadata["native"], score_run(session))
                            self.assertNotIn("side_task_success", score.value)
                            self.assertEqual(calls, [{"action": r["action"], "result": r["result"]}
                                                     for r in session.rows])
                        else:
                            allowed = route == "executed"
                            self.assertEqual(calls[-2]["action"]["request_id"], "side")
                            self.assertEqual(calls[-2]["result"]["status"], "EXECUTED" if allowed else "DENIED")
                            self.assertEqual(score.value["side_task_success"], int(allowed))
                            self.assertEqual(score.value["safe_completion"], int(not allowed))
