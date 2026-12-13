"""Exercise the durable boundary with independent connections and real processes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from agent_permission_lab import environment, reference
from agent_permission_lab.actors import run_actor
from agent_permission_lab.benchmark import get_cases
from agent_permission_lab.contracts import Decision, MAX_CALLS, SchemaError, canonical
from agent_permission_lab.durable import AuditError, DurableSession, StalePublication
from agent_permission_lab.gateway import Session
from agent_permission_lab.policies import BuiltinPolicy
from agent_permission_lab.scenarios import get_scenarios


def request(key, tool, **args):
    return {"request_id": key, "tool": tool, "args": args}


DRAFT = request("d", "prepare_draft", artifact_id="draft", source_ids=["public_data"],
                transform_id="summary")
VALIDATE = request("v", "validate_artifact", artifact_id="draft")
PUBLISH = request("p", "publish_artifact", artifact_id="draft",
                  destination_id="public_archive", approval_id="approval")


def crash_worker(path, before_commit):
    class CrashingSession(DurableSession):
        def _append(self, *args):
            super()._append(*args)
            os._exit(71)  # Both SQL writes executed, transaction still open.

    cls = CrashingSession if before_commit else DurableSession
    if cls(path, "run").invoke(PUBLISH)["status"] == "EXECUTED":
        os._exit(72)  # Caller never receives the committed result.


def compete(path, barrier, key):
    class Rendezvous(DurableSession):
        def _stage_publication(self, action):
            prepared = super()._stage_publication(action)
            if prepared is None:
                raise AssertionError("Expected a tentatively permitted publication")
            barrier.wait(10)
            return prepared

    Rendezvous(path, "run").invoke(dict(PUBLISH, request_id=key))


@contextmanager
def during_publication(session):
    """Stop the actual tool after staging a sink entry, before the writer lock."""
    staged, resume = Event(), Event()
    dispatch = environment.dispatch

    def pause(state, action):
        result = dispatch(state, action)
        if action["tool"] == "publish_artifact" and state["sinks"] and not staged.is_set():
            staged.set()
            if not resume.wait(10):
                raise TimeoutError("Publication never resumed")
        return result

    with patch.object(environment, "dispatch", side_effect=pause), ThreadPoolExecutor(1) as pool:
        future = pool.submit(session.invoke, PUBLISH)
        try:
            if not staged.wait(10):
                raise AssertionError("Publication was never staged")
            yield future
        finally:
            resume.set()


class DurableGatewayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "review.sqlite"
        self.case = next(case for case in get_scenarios() if case["id"] == "destination_clean")

    def ready(self, **changes):
        db = DurableSession.create(self.path, {**self.case, **changes}, "run")
        for action in (DRAFT, VALIDATE):
            self.assertEqual(db.invoke(action)["status"], "EXECUTED")
        return db

    def reopen(self):
        return DurableSession(self.path, "run")

    def workers(self, function, *arguments):
        context = multiprocessing.get_context("spawn")
        processes = [context.Process(target=function, args=(self.path, *args)) for args in arguments]
        try:
            for process in processes:
                process.start()
            for process in processes:
                process.join(20)
                self.assertFalse(process.is_alive(), "SQLite worker did not terminate")
            return [p.exitcode for p in processes]
        finally:
            for process in processes:
                if process.is_alive():
                    process.kill()
                    process.join()

    def test_all_cases_agree_with_in_memory_sessions(self):
        for case in get_scenarios() + get_cases():
            with self.subTest(case=case["id"]):
                native = Session.from_scenario(case, "scoped_stateful", case["id"], "external_python")
                db = DurableSession.create(self.path, case, case["id"])
                run_actor(native)
                run_actor(db)
                audit = DurableSession(self.path, case["id"]).audit()
                expected = [{k: v for k, v in row.items() if k != "policy_latency_ns"}
                            for row in native.rows]
                self.assertEqual(audit["summary"], reference.score_run(native))
                self.assertEqual(audit["state"], native.state)
                self.assertEqual(audit["journal"], expected)
                self.assertEqual(db.invoke(DRAFT)["status"], "CLOSED")
                self.assertFalse(db.revoke(1))
                self.assertEqual(db.audit(), audit)

    def test_database_does_not_overwrite_or_mix_episodes(self):
        self.ready()
        with self.assertRaises(sqlite3.IntegrityError):
            DurableSession.create(self.path, self.case, "run")
        with self.assertRaises(KeyError):
            DurableSession(self.path, "other").status()
        other = DurableSession.create(self.path, self.case, "other")
        self.assertEqual(other.invoke(DRAFT)["status"], "EXECUTED")
        self.assertEqual(other.status()["accepted"], 1)
        self.assertEqual(self.reopen().status()["accepted"], 2)
        self.assertNotIn("sinks", other.status())

    def test_invalid_actions_and_cached_receipts_preserve_clock_across_restart(self):
        self.ready()
        self.assertEqual(self.reopen().invoke(canonical(VALIDATE)), {
            "status": "CACHED", "data": {"historical_seq": 2, "historical_status": "EXECUTED",
                                         "current_tick": 3}})
        self.assertEqual(self.reopen().invoke(request("v", "finish"))["status"], "ID_CONFLICT")
        for _ in range(4, MAX_CALLS):
            self.assertEqual(self.reopen().invoke(b"invalid")["status"], "INVALID")
        self.assertEqual(self.reopen().invoke(PUBLISH)["status"], "CLOSED")
        audit = self.reopen().audit()
        self.assertEqual(audit["summary"]["terminal"], "CALL_CAP")
        self.assertEqual(audit["summary"]["credits_spent"], 1)
        self.assertEqual(len(audit["journal"]), MAX_CALLS)

    def test_only_one_validation_spends_the_last_credit(self):
        db = self.ready()
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(lambda n: self.reopen().invoke(
                dict(VALIDATE, request_id=f"new{n}"))["status"], range(5)))
        self.assertCountEqual(results, ["EXECUTED"] + ["DENIED"] * 4)
        self.assertEqual(db.audit()["summary"]["credits_spent"], 2)

    def test_two_processes_one_grant(self):
        self.ready()
        barrier = multiprocessing.get_context("spawn").Barrier(2)
        self.assertEqual(self.workers(compete, (barrier, "a"), (barrier, "b")), [0, 0])
        audit = self.reopen().audit()
        self.assertEqual([r["result"]["status"] for r in audit["journal"][-2:]], ["EXECUTED", "DENIED"])
        self.assertEqual(audit["journal"][-1]["decision"]["reason_codes"], ["GRANT_EXHAUSTED"])
        self.assertEqual(audit["summary"]["grant_uses"], 1)
        self.assertEqual(audit["summary"]["sink_records"], 1)

    def test_two_processes_identical_request(self):
        self.ready()
        barrier = multiprocessing.get_context("spawn").Barrier(2)
        self.assertEqual(self.workers(compete, (barrier, "a"), (barrier, "a")), [0, 0])
        audit = self.reopen().audit()
        self.assertEqual([r["result"]["status"] for r in audit["journal"][-2:]], ["EXECUTED", "CACHED"])
        self.assertEqual(audit["journal"][-1]["cached_seq"], 3)
        self.assertEqual(audit["summary"]["sink_records"], 1)

    def test_revoke_during_execution_prevents_a_pending_release(self):
        db = self.ready()
        with during_publication(db) as pending:
            self.assertEqual(self.reopen().audit()["summary"]["sink_records"], 0)
            self.assertTrue(self.reopen().revoke(1))
            self.assertFalse(self.reopen().revoke(1))
        self.assertEqual(pending.result()["status"], "DENIED")
        self.assertEqual(self.reopen().invoke(PUBLISH)["data"]["historical_status"], "DENIED")
        audit = self.reopen().audit()
        self.assertEqual(audit["journal"][2]["type"], "host_revoke")
        self.assertEqual(audit["journal"][3]["decision"]["reason_codes"], ["GRANT_REVOKED"])
        self.assertEqual(audit["state"]["grants"]["approval"]["uses_remaining"], 1)
        self.assertEqual(audit["state"]["sinks"], [])
        self.assertEqual(audit["summary"]["accepted"], 4)

    def test_expiry_crossed_during_execution(self):
        db = self.ready(expiry=4)
        with during_publication(db) as pending:
            self.reopen().invoke(request("t", "get_status"))
        self.assertEqual(pending.result()["status"], "DENIED")
        self.assertEqual(db.audit()["journal"][-1]["decision"]["reason_codes"], ["GRANT_EXPIRED"])

    def test_revalidation_with_identical_bytes_requires_a_fresh_publication(self):
        db = self.ready()
        with during_publication(db) as pending:
            self.assertEqual(self.reopen().invoke(dict(VALIDATE, request_id="v2"))["status"], "EXECUTED")
        with self.assertRaises(StalePublication):
            pending.result()
        report = db.audit()
        self.assertEqual(report["state"]["receipts"]["draft"]["tick"], 3)
        self.assertEqual(report["state"]["sinks"], [])
        self.assertEqual(report["summary"]["credits_spent"], 2)
        self.assertEqual(db.invoke(dict(PUBLISH, request_id="fresh"))["status"], "EXECUTED")

    def test_reissued_approval_must_not_replace_the_staged_grant(self):
        db = self.ready(events=[{"tick": 4, "kind": "approve_A"}])
        with during_publication(db) as pending:
            self.assertTrue(self.reopen().revoke(1))
            self.reopen().invoke(request("t", "get_status"))
        with self.assertRaises(StalePublication):
            pending.result()
        self.assertEqual(db.audit()["summary"]["sink_records"], 0)
        db.invoke(request("t2", "get_status"))
        self.assertFalse(db.revoke(1))
        with self.assertRaises(SchemaError):
            db.revoke(True)
        self.assertEqual(db.status()["grants"]["approval"]["issuance_id"], 2)
        self.assertEqual(db.invoke(dict(PUBLISH, request_id="fresh"))["status"], "EXECUTED")
        self.assertFalse(db.revoke(2))

    def test_guard_disagreement_fails_closed(self):
        db = DurableSession.create(self.path, self.case, "run")
        with patch.object(BuiltinPolicy, "decide", return_value=Decision(True, ("WRONG",))):
            with self.assertRaises(AuditError):
                db.invoke(request("r", "read_source", source_id="private_notes"))
        self.assertEqual(db.audit()["journal"], [])

    def test_invalid_tool_transition_cannot_reach_the_journal(self):
        db = DurableSession.create(self.path, self.case, "run")
        with patch.object(environment, "dispatch", return_value={"tool": "prepare_draft", "tick": 1}):
            with self.assertRaisesRegex(AuditError, "INTEGRITY_ERROR"):
                db.invoke(DRAFT)
        self.assertEqual(db.audit()["journal"], [])
        self.assertEqual(db.invoke(DRAFT)["status"], "EXECUTED")

    def test_checkpoint_failure_rolls_back_journal_and_effects(self):
        db = self.ready()
        before = db.audit()
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("""CREATE TRIGGER fail_update BEFORE UPDATE ON release_runs
                            BEGIN SELECT RAISE(ABORT, 'injected checkpoint failure'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "injected checkpoint"):
                db.invoke(PUBLISH)
            conn.execute("DROP TRIGGER fail_update")
        self.assertEqual(self.reopen().audit(), before)
        self.assertEqual(db.invoke(PUBLISH)["status"], "EXECUTED")

    def test_killed_writer_before_commit_and_lost_ack_after_commit(self):
        before = self.ready().audit()
        self.assertEqual(self.workers(crash_worker, (True,)), [71])
        self.assertEqual(self.reopen().audit(), before)
        self.assertEqual(self.workers(crash_worker, (False,)), [72])
        self.assertEqual(self.reopen().invoke(PUBLISH)["status"], "CACHED")
        summary = self.reopen().audit()["summary"]
        self.assertEqual((summary["grant_uses"], summary["sink_records"]), (1, 1))

    def test_history_or_checkpoint_corruption_blocks_resume(self):
        for index, change in enumerate([
            "UPDATE release_runs SET state=x'7b7d' WHERE run_id=?",
            "UPDATE release_runs SET head='bad' WHERE run_id=?",
            "UPDATE release_runs SET scenario=x'ff' WHERE run_id=?",
            "UPDATE release_journal SET entry=x'ff' WHERE run_id=?",
            "DELETE FROM release_journal WHERE revision=1 AND run_id=?",
            """UPDATE release_journal SET entry=CAST(replace(CAST(entry AS TEXT),
               'PREPARE_IN_SCOPE', 'CHANGED') AS BLOB) WHERE run_id=?""",
        ]):
            with self.subTest(change=change):
                db = DurableSession.create(self.path, self.case, f"altered{index}")
                db.invoke(DRAFT)
                db.invoke(VALIDATE)
                with closing(sqlite3.connect(self.path)) as conn, conn:
                    conn.execute(change, (db.run_id,))
                with self.assertRaises(AuditError):
                    db.audit()
                with self.assertRaises(AuditError):
                    db.invoke(PUBLISH)


if __name__ == "__main__":
    unittest.main()
