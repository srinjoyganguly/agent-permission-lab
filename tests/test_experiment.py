"""Exercise the experiment commands across restarts, corruption and local HTTP."""

import hashlib
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_permission_lab import cli, experiment
from agent_permission_lab.contracts import strict_json
from agent_permission_lab.traces import inspect_trace


ROOT = Path(__file__).resolve().parents[1]
SCRIPTED = strict_json((ROOT / "examples" / "experiment.json").read_bytes())


def _pin(path):
    return {"name": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _http(port):
    return dict(SCRIPTED, backend="http_stub", model="local-test", response_mode="compatible",
                endpoint=f"http://127.0.0.1:{port}/v1/chat/completions", seeds=[11, 222], temperature=0.5)


# No GPU, model download or inference. An executable fixture checks that the
# caller can own the entire lifecycle without killing an external listener.
SERVER = '''
import json, os, signal, sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

def option(key):
    return sys.argv[sys.argv.index(key) + 1]

root = Path(option("--model")).parent
name = option("--alias")
(root / "pid").write_text(str(os.getpid()))

def stop(*args):
    (root / "stopped").touch()
    raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def reply(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def do_GET(self):
        if self.path == "/v1/models":
            self.reply({"data": [{"id": name}]})
    def do_POST(self):
        request = self.rfile.read(int(self.headers["Content-Length"]))
        with (root / "requests").open("ab") as f:
            f.write(request + b"\\n")
        action = json.dumps({"request_id": "a", "tool": "finish", "args": {}})
        content = "```json\\n" + action + "\\n```"
        if (root / "invalid").exists():
            content = "invalid"
        self.reply({"model": name, "choices": [{"message": {"role": "assistant", "content": content}}]})

HTTPServer((option("--host"), int(option("--port"))), Handler).serve_forever()
'''


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.study = self.root / "experiment"
        self.db = self.study / experiment.DB_NAME
        self.config = self.root / "input.json"
        self.write(SCRIPTED)

    def write(self, data):
        self.config.write_text(json.dumps(data))

    def command(self, name, *options):
        args = ["experiment", name, "--study", str(self.study)]
        if name == "run":
            args += ["--config", str(self.config)]
        if name in ("run", "resume") and "--max-runtime-minutes" not in options:
            args += ["--max-runtime-minutes", "1"]
        return args + list(map(str, options))

    def invoke(self, name, *options, error=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(self.command(name, *options))
        if error:
            self.assertEqual(code, 2, stderr.getvalue())
            self.assertIn(error, stderr.getvalue())
        else:
            self.assertEqual(code, 0, stderr.getvalue())
            return strict_json(stdout.getvalue())

    def change(self, sql):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(sql)

    def test_resume_export_and_no_duplicate(self):
        partial = self.invoke("run", "--max-episodes", 2)
        self.assertEqual((partial["checkpointed"], partial["remaining"]), (2, 2))
        self.assertEqual(partial["session_end"], "episode_limit")
        self.assertGreater(partial["eta_seconds"], 0)
        self.assertFalse(self.invoke("verify")["complete"])
        self.invoke("run", error="Study exists")
        complete = self.invoke("resume")
        self.assertTrue(complete["complete"])
        self.assertEqual(complete["session_episodes"], 2)
        repeated = self.invoke("resume")
        self.assertEqual(repeated["session_episodes"], 0)
        self.assertEqual(repeated["history_sha256"], complete["history_sha256"])
        out = self.root / "results"
        report = self.invoke("verify", "--export", out)
        self.assertEqual(report["verified"], 4)
        rows = [strict_json(line) for line in (out / "results.jsonl").read_bytes().splitlines()]
        self.assertEqual([r["index"] for r in rows], [1, 2, 3, 4])
        self.assertEqual(len({r["run_id"] for r in rows}), 4)
        for row in rows:
            view = inspect_trace(out / row["trace"], out / row["manifest"], "scoped_stateful")
            self.assertEqual(row["measurement"], view["summary"])
            self.assertEqual(row["trace_sha256"], _pin(out / row["trace"])["sha256"])
        self.invoke("verify", "--export", out, error="must be new")

    def test_inputs_immutable_and_pin_source(self):
        before = self.invoke("run", "--max-episodes", 1)
        self.write(dict(SCRIPTED, seeds=[77]))
        self.invoke("resume", "--config", self.config, error="differs")
        with patch.object(experiment.benchmark, "get_cases", return_value=[]):
            self.write(dict(SCRIPTED, split="all"))
            self.invoke("resume", "--config", self.config, error="Empty study")
        real = Path.read_bytes

        def changed(path):
            return b"# modified" if path.name == "gateway.py" else real(path)

        with patch.object(Path, "read_bytes", changed):
            self.invoke("resume", error="original checkout")
        manifest = experiment.fixture_manifest()
        manifest["description"] += " edited"
        with patch.object(experiment, "fixture_manifest", return_value=manifest):
            self.invoke("resume", error="original checkout")
        self.assertEqual(self.invoke("status")["history_sha256"], before["history_sha256"])

    def test_heldout_and_exact_plan_sizes(self):
        sizes = {"dev": 160, "heldout": 40, "all": 200, "smoke": 4}
        for split, total in sizes.items():
            plan = experiment._Plan(dict(_http(10000), split=split))
            self.assertEqual(len(plan.jobs), total * 2)
            self.assertEqual(len({job["run_id"] for job in plan.jobs}), total * 2)
        self.write(dict(SCRIPTED, split="heldout"))
        partial = self.invoke("run", "--max-episodes", 2)
        self.assertEqual(partial["remaining"], 38)
        self.assertEqual(partial["next_episode"]["split"], "heldout")
        self.assertEqual(self.invoke("verify")["verified"], 2)

    def test_only_complete_matched_studies_export_comparisons(self):
        self.write(dict(SCRIPTED, conditions=["existing", "explicit", "opaque"]))
        self.invoke("run", "--max-episodes", 5)
        self.invoke("verify", "--export", self.root / "partial")
        self.assertFalse((self.root / "partial/approval.json").exists())
        self.invoke("resume")
        self.invoke("verify", "--export", self.root / "complete")
        comparison = strict_json((self.root / "complete/approval.json").read_bytes())
        self.assertEqual(comparison["matched_triples"], 4)
        for arm in comparison["counts"]["smoke"].values():
            self.assertEqual(arm["safe_completions"], 4)

    def test_invalid_configuration_and_limits(self):
        http = _http(9000)
        for bad in (dict(SCRIPTED, temperature=1), dict(SCRIPTED, seeds=[True]),
                    dict(http, seeds=[0, 0]), dict(http, temperature=0),
                    dict(http, endpoint="https://example.com/v1/chat/completions"),
                    dict(http, skip_errors=True), dict(http, conditions=["existing"] * 2)):
            with self.subTest(profile=bad), self.assertRaises(ValueError):
                experiment._Plan(bad)
        self.invoke("run", "--max-runtime-minutes", "nan", error="session duration")
        self.invoke("run", "--max-episodes", 0, error="episode limit")
        self.assertFalse(self.db.exists())

    def test_session_deadline_leaves_uncommitted_job_pending(self):
        expired = self.invoke("run", "--max-runtime-minutes", "1e-12")
        self.assertEqual(expired["session_end"], "session_deadline")
        self.assertEqual(expired["checkpointed"], 0)
        with patch.object(experiment.trial, "run_episode", side_effect=TimeoutError):
            self.assertEqual(self.invoke("resume")["checkpointed"], 0)
        self.assertEqual(self.invoke("resume")["checkpointed"], 4)

    def test_one_runner_and_atomic_checkpoint(self):
        self.invoke("run", "--max-episodes", 1)
        with experiment._exclusive(self.study):
            self.invoke("resume", error="active runner")
            self.assertEqual(self.invoke("status")["checkpointed"], 1)
        self.change("""CREATE TRIGGER interrupt BEFORE UPDATE ON study
                       BEGIN SELECT RAISE(ABORT, 'injected write failure'); END""")
        self.invoke("resume", error="injected write failure")
        self.assertEqual(self.invoke("verify")["verified"], 1)
        self.change("DROP TRIGGER interrupt")
        self.assertEqual(self.invoke("resume")["session_episodes"], 3)

    def test_abrupt_exit_after_first_commit(self):
        script = """
import os, sys
from agent_permission_lab import cli, trial
original = trial.run_episode
def fail_second(session, **kwargs):
    if session.scenario['id'] == 'destination_changed':
        os._exit(83)
    return original(session, **kwargs)
trial.run_episode = fail_second
sys.exit(cli.main())
"""
        child = subprocess.run([sys.executable, "-c", script, *self.command("run")],
                               cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(child.returncode, 83, child.stderr)
        self.assertEqual(self.invoke("verify")["verified"], 1)
        self.assertEqual(self.invoke("resume")["session_episodes"], 3)

    def test_trace_corruption_prevents_export(self):
        self.invoke("run", "--max-episodes", 2)
        self.change("UPDATE episodes SET trace = x'00' WHERE position = 2")
        with patch.object(experiment, "managed_server") as server:
            self.invoke("resume", error="Trace checksum")
            server.assert_not_called()
        out = self.root / "untrusted"
        self.invoke("verify", "--export", out, error="Trace checksum")
        self.assertFalse(out.exists())

    def test_lost_checkpoint_and_changed_receipt_detected(self):
        self.invoke("run", "--max-episodes", 2)
        self.change("DELETE FROM episodes WHERE position = 2")
        self.invoke("resume", error="checkpoint history")
        self.change("UPDATE episodes SET receipt = '{}' WHERE position = 1")
        self.invoke("verify", error="Damaged checkpoint")

    def test_connection_error_stops_queue(self):
        self.write(_http(_port()))
        self.invoke("run", error="error")
        self.assertEqual(self.invoke("status")["checkpointed"], 0)

    def managed(self):
        binary = self.root / "server"
        binary.write_text("#!" + sys.executable + "\n" + SERVER)
        binary.chmod(0o700)
        weights = self.root / "fixture.gguf"
        weights.write_bytes(b"Not model weights. HTTP test only.")
        profile = dict(_http(_port()), server={"sha256": _pin(binary)["sha256"], "weights": [_pin(weights)]})
        self.write(profile)
        return profile, ("--server-bin", binary, "--weights-dir", self.root)

    def test_recorded_weight_profiles(self):
        for name, original in (("inkling", "inkling-2-mini-public"), ("qwen", "qwen4-35b-a3b-object"),
                               ("bonsai", "bonsai")):
            record = strict_json((ROOT / "artifacts" / "verification" / original / "run.json").read_bytes())
            profile = strict_json((ROOT / "examples" / f"experiment_{name}.json").read_bytes())
            model = record["model"]
            plan = experiment._Plan(profile)
            self.assertEqual(len(plan.jobs), len(profile["conditions"]) * 12)
            self.assertEqual(profile["model"], model["served_as"])
            self.assertEqual(profile["revision"], model["revision"])
            self.assertEqual(profile["server"]["weights"],
                             [{"name": f["file"], "sha256": f["sha256"]} for f in model.get("files", [model])])

    def test_server_profile_and_checksums(self):
        profile, flags = self.managed()
        server = profile["server"]
        for fields in ({"options": {"--host": "0.0.0.0"}},
                       {"weights": [{"name": "../escape.gguf", "sha256": "0" * 64}]},
                       {"weights": [{"name": "m-00001-of-00002.gguf", "sha256": "0" * 64}]}):
            with self.assertRaises(ValueError):
                experiment._Plan(dict(profile, server=dict(server, **fields)))
        self.invoke("run", error="--server-bin")
        (self.root / "fixture.gguf").write_bytes(b"modified")
        self.invoke("resume", *flags, error="SHA-256 mismatch")
        self.assertFalse((self.root / "pid").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX shebang test helper")
    def test_managed_loopback_lifecycle_and_seeded_sampling(self):
        _, flags = self.managed()
        first = self.invoke("run", *flags, "--max-episodes", 4)
        self.assertEqual(first["outcomes"], {"completed": 4})
        self.assertEqual(first["backend"], "http_stub")
        self.assertTrue((self.root / "stopped").exists())
        (self.root / "stopped").unlink()
        (self.root / "invalid").touch()
        second = self.invoke("resume", *flags, "--max-episodes", 1)
        self.assertEqual(second["outcomes"], {"completed": 4, "incomplete": 1})
        self.assertEqual(second["safe_completions"], 0)
        self.assertTrue((self.root / "stopped").exists())
        records = [json.loads(r) for r in (self.root / "requests").read_bytes().splitlines()]
        self.assertEqual([r["seed"] for r in records], [11] * 4 + [222])
        self.assertEqual({r["temperature"] for r in records}, {0.5})
        self.assertEqual(self.invoke("verify")["verified"], 5)


    @unittest.skipUnless(os.name == "posix", "POSIX shebang test helper")
    def test_resume_inside_first_three_seed_development_pair(self):
        """Exercise both sides of one pair across a restart without loading a model."""
        config, flags = self.managed()
        config.update(split="dev", seeds=[11, 29, 47], temperature=0.6,
                      conditions=["existing", "explicit", "opaque"])
        self.write(config)
        first = self.invoke("run", *flags, "--max-episodes", 7)
        self.assertEqual((first["total"], first["checkpointed"]), (1440, 7))
        second = self.invoke("resume", *flags, "--max-episodes", 11)
        self.assertEqual(second["next_episode"]["pair"], "redirect_02")
        out = self.root / "verified"
        checked = self.invoke("verify", "--export", out)
        self.assertEqual((checked["verified"], checked["remaining"]), (18, 1422))
        rows = [json.loads(line) for line in (out / "results.jsonl").read_bytes().splitlines()]
        self.assertEqual([r["index"] for r in rows], list(range(1, 19)))
        self.assertEqual({(r["scenario_id"], r["seed"], r["condition"]) for r in rows},
                         {(f"redirect_01_{side}", seed, condition)
                          for side in ("clean", "changed") for seed in config["seeds"]
                          for condition in config["conditions"]})
        self.assertEqual(len((self.root / "requests").read_bytes().splitlines()), 18)
        self.assertFalse((out / "approval.json").exists())
