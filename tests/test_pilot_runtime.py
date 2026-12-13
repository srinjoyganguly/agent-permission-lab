"""Reconcile the published Nemotron observations with the verified pilot receipts."""
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "artifacts/pilots/nemotron-3-nano-4b"


def load(name):
    return json.loads((PILOT / name).read_bytes())


def table(name):
    with (PILOT / name).open(encoding="utf-8", newline="") as data:
        return list(csv.DictReader(data))


class RuntimeTests(unittest.TestCase):
    def test_recorded_denials_and_wrong_keys_overlap(self):
        report = load("verification.json")
        wrong = report["denials_with_wrong_approval_id"]
        reasons = report["denial_reasons"]
        self.assertEqual(sum(reasons.values()), report["guard_decisions"]["denied"])
        self.assertEqual(reasons, {"CREDIT_EXHAUSTED": 58, "GRANT_ABSENT": 10, "VALIDATION_STALE": 9})
        self.assertEqual(wrong, {"GRANT_ABSENT": 10, "VALIDATION_STALE": 7})
        self.assertEqual(sum(wrong.values()), sum(int(r["wrong_id"]) for r in table("episodes.csv")))
        self.assertEqual(report["reference_disagreements"], 0)

    def test_profile_and_instance(self):
        config = load("study.json")["config"]
        runtime = load("runtime.json")
        self.assertEqual(config, json.loads((ROOT / "examples/experiment_nemotron.json").read_bytes()))
        self.assertEqual(runtime["model"]["revision"], config["revision"])
        self.assertEqual(runtime["model"]["repository"], "nvidia/NVIDIA-Nemotron-3-Nano-4B-GGUF")
        self.assertEqual(runtime["model"]["weight"], dict(config["server"]["weights"][0], bytes=2837072864))
        for field in ("study_sha256", "history_sha256"):
            self.assertEqual(runtime[field], load("summary.json")[field])
        server = runtime["server"]
        self.assertEqual(server["alias"], config["model"])
        self.assertEqual(server["runtime_files_sha256"]["llama-server"], config["server"]["sha256"])
        self.assertEqual((server["slots"], server["ctx_size"]), (1, 8192))
        self.assertEqual(server["sampler_observed"]["temperature"], config["temperature"])
        self.assertTrue(server["gpu_device_open"] and server["cuda_backend_mapped"])
        probe = runtime["neutral_probe_excluded"]
        self.assertEqual(server["chat_template_sha256"], probe["template_sha256"])
        self.assertTrue(probe["neutral_json_ok"] and probe["template_closed_thinking"])
        self.assertFalse(probe["nonempty_reasoning"])
        for name in ("memory.csv", "server-timings.csv"):
            self.assertEqual(hashlib.sha256((PILOT / name).read_bytes()).hexdigest(),
                             runtime["files_sha256"][name])

    def test_server_counts_and_order(self):
        rows = table("server-timings.csv")
        runtime = load("runtime.json")
        totals = runtime["server_counts"]
        self.assertEqual(totals["requests"], len(rows))
        self.assertEqual(totals["requests"], load("verification.json")["requests"])
        receipts = [json.loads(line) for line in (PILOT / "results.jsonl").read_bytes().splitlines()]
        requests = [(r["index"], turn, req) for r in receipts
                    for turn, req in enumerate(r["observations"]["requests"], 1)]
        tasks = [int(row["server_task"]) for row in rows]
        self.assertEqual(tasks, sorted(set(tasks)))
        matches = 0
        for (episode, turn, req), observation in zip(requests, rows, strict=True):
            self.assertEqual((int(observation["episode"]), int(observation["turn"])), (episode, turn))
            self.assertGreaterEqual(float(observation["generation_ms"]), 0)
            observed = (int(observation["prompt_tokens"]), int(observation["generated_tokens"]))
            self.assertLessEqual(observed[1], 384)
            usage = req["reported_usage"]
            if usage is None:
                self.assertTrue(req["error"])
                continue
            self.assertEqual(observed, (usage["prompt_tokens"], usage["completion_tokens"]))
            self.assertEqual(sum(observed), usage["total_tokens"])
            matches += 1
        self.assertEqual(matches, totals["matching_client_usage"])
        for name in ("prompt_tokens", "generated_tokens"):
            self.assertEqual(sum(int(row[name]) for row in rows), totals[name])
        self.assertAlmostEqual(sum(r["elapsed_seconds"] for r in receipts),
                               runtime["episode_elapsed_seconds"], places=5)

    def test_board_memory_and_clock(self):
        runtime = load("runtime.json")
        stats, rows = runtime["samples"], table("memory.csv")
        self.assertEqual(stats["count"], len(rows))
        self.assertEqual([r["phase"] for r in rows], ["before"] + ["pilot"] * (len(rows)-2) + ["after"])
        times = [datetime.fromisoformat(row["utc"]) for row in rows]
        self.assertEqual(times, sorted(times))
        self.assertLessEqual(times[0], datetime.fromisoformat(runtime["start_utc"]))
        self.assertGreaterEqual(times[-1], datetime.fromisoformat(runtime["end_utc"]))
        used = [int(r["gpu_used_mib"]) for r in rows]
        self.assertEqual((used[0], max(used), used[-1]),
                         (stats["before_used_mib"], stats["peak_used_mib"], stats["after_used_mib"]))
        self.assertEqual({int(row["gpu_total_mib"]) for row in rows}, {runtime["hardware"]["vram_mib"]})
