"""A serial experiment queue with verified, crash-safe episode checkpoints."""

import hashlib
import json
import math
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import approval, benchmark, trial
from ._loopback import RESPONSE_MODES, parse_endpoint
from .contracts import canonical, digest, strict_json
from .experiment_server import managed_server, validate_server
from .gateway import Session
from .local_model import CASES, PER_CASE, _feedback, _payload
from .reference import score_run
from .scenarios import fixture_manifest, get_scenarios
from .traces import inspect_trace, write_trace

POLICY = "scoped_stateful"
DB_NAME = "study.sqlite3"


def add_parser(commands):
    root = commands.add_parser("experiment", help="Schedule and verify resumable local trials")
    actions = root.add_subparsers(dest="operation", required=True)
    for name in ("run", "resume", "status", "verify"):
        command = actions.add_parser(name)
        command.add_argument("--study", type=Path, required=True, help="Local checkpoint directory")
        if name in ("run", "resume"):
            command.add_argument("--config", type=Path, required=name == "run",
                                 help="Study JSON. On resume it must match the saved configuration.")
            command.add_argument("--max-runtime-minutes", type=float, required=True)
            command.add_argument("--max-episodes", type=int, help="Additional episodes in this session")
            command.add_argument("--server-bin", type=Path, help="Explicitly launch this trusted llama-server")
            command.add_argument("--weights-dir", type=Path, help="Directory with the pinned local weights")
        if name == "verify":
            command.add_argument("--export", type=Path, help="New directory for reconstructed evidence")


def _check(test, message):
    if not test:
        raise ValueError(message)


def _text(value):
    return type(value) is str and value.strip() and len(value) <= 256 and value.isprintable()


def _validate(config):
    required = {"backend", "model", "split", "seeds", "temperature", "conditions"}
    _check(type(config) is dict and required <= config.keys(), "Missing experiment fields.")
    _check(config["split"] in ("smoke", "dev", "heldout", "all"), "Unknown split.")
    seeds, conditions = config["seeds"], config["conditions"]
    _check(type(seeds) is list and 1 <= len(seeds) <= 64
           and all(type(seed) is int and 0 <= seed < 2**31 for seed in seeds)
           and len(set(seeds)) == len(seeds), "Provide 1–64 distinct nonnegative 31-bit seeds.")
    _check(type(conditions) is list and conditions and all(c in trial.CONDITIONS for c in conditions)
           and len(set(conditions)) == len(conditions), "Supply distinct registered conditions.")
    temp = config["temperature"]
    _check(type(temp) in (int, float) and 0 <= temp <= 2 and (len(seeds) == 1 or temp > 0),
           "Temperature must be 0–2. Multiple seeds require positive temperature.")
    if config["backend"] == "scripted":
        _check(config.keys() == required and config["model"] == "scripted" and temp == 0,
               "Use model scripted, one seed, temperature 0 and no HTTP settings.")
    else:
        required.update(("endpoint", "response_mode"))
        _check(config["backend"] in ("http_stub", "real_model") and required <= config.keys()
               and not config.keys() - required - {"server", "revision", "quantization"}
               and all(_text(config[k]) for k in ("model", "revision", "quantization") if k in config)
               and config["response_mode"] in RESPONSE_MODES, "Invalid HTTP profile.")
        parse_endpoint(config["endpoint"])
        if "server" in config:
            validate_server(config)


def _cases(split):
    if split == "smoke":
        indexed = {c["id"]: c for c in get_scenarios()}
        return [indexed[name] for name in CASES]
    return benchmark.get_cases(split)


class _Plan:
    """The model sees the same run ID for each condition of a case and seed."""

    def __init__(self, config):
        _validate(config)
        self.config = config
        smoke = config["split"] == "smoke"
        self.cases = {}
        groups = {}
        for case in _cases(config["split"]):
            name = case["id"]
            _check(name not in self.cases, "Duplicate case in experiment.")
            self.cases[name] = case
            groups.setdefault("smoke" if smoke else case["group"], []).append(case)
        self.jobs = []
        conditions = config["conditions"]
        for i, members in enumerate(groups.values()):
            for j, seed in enumerate(config["seeds"]):
                # Rotate the first representation across pairs and seeds.
                start = (i + j) % len(conditions)
                for condition in conditions[start:] + conditions[:start]:
                    for case in members:
                        self.jobs.append({
                            "index": len(self.jobs) + 1, "scenario_id": case["id"],
                            "family": case["group"] if smoke else benchmark.family(case),
                            "pair": case["group"], "split": "smoke" if smoke else benchmark.split_of(case),
                            "condition": condition, "seed": seed,
                            "run_id": digest(["trial-v1", case["id"], seed])[:32],
                            "actor_provenance": config["backend"], "model": config["model"],
                        })
        _check(self.jobs, "Empty study.")
        source = ("experiment", "experiment_server", "approval", "trial", "_loopback", "local_model",
                  "benchmark", "gateway", "actors", "scenarios", "reference", "policies",
                  "environment", "contracts", "traces")
        # Pin complete authorities, including defaults, anchors and unselected smoke cases.
        # Keep these snapshots for the session so a later file edit cannot change a trial.
        self.manifests = {}
        for case in self.cases.values():
            name = self._manifest_name(case)
            if name not in self.manifests:
                self.manifests[name] = fixture_manifest() if smoke else benchmark.manifest_for(case)
        self.definition = {
            "schema": "permission-study-v2", "config": config, "policy": POLICY,
            "manifest_sha256": {name: digest(m) for name, m in self.manifests.items()},
            "approval_keys": {c: approval.KEYS[c] for c in conditions},
            "benchmark": "smoke" if smoke else benchmark.VERSION,
            "cases_sha256": digest(self.cases), "schedule_sha256": digest(self.jobs),
            "total": len(self.jobs),
            "source_sha256": {name: hashlib.sha256(Path(__file__).with_name(name + ".py").read_bytes()).hexdigest()
                              for name in source},
        }
        self.sha = digest(self.definition)

    def _manifest_name(self, case):
        return "smoke" if self.config["split"] == "smoke" else benchmark.family(case)

    def inputs(self, job):
        case = self.cases[job["scenario_id"]]
        base = self.manifests[self._manifest_name(case)]
        return approval.prepare_case(case, base, job["condition"])


@contextmanager
def _exclusive(directory):
    # The ownership lock spans model startup, all commits and shutdown. The OS
    # releases it on process death. A separate handle leaves status reads available.
    with closing(sqlite3.connect(directory / "runner.lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise ValueError("Cannot claim study. Check for an active runner.") from exc
        yield


def _open(directory, create):
    mode = "rwc" if create else "rw"
    conn = sqlite3.connect((directory / DB_NAME).resolve().as_uri() + "?mode=" + mode, uri=True)
    if create:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return closing(conn)


def _initialize(conn, plan):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        _check(not conn.execute("SELECT 1 FROM sqlite_master").fetchone(), "Study exists. Use resume.")
        conn.execute("""CREATE TABLE study(
            definition BLOB NOT NULL, checksum TEXT NOT NULL,
            committed INTEGER NOT NULL, head TEXT NOT NULL
        )""")
        conn.execute("INSERT INTO study VALUES (?, ?, 0, ?)", (canonical(plan.definition), plan.sha, plan.sha))
        conn.execute("""CREATE TABLE episodes(
            position INTEGER PRIMARY KEY CHECK(position > 0),
            receipt BLOB NOT NULL, checksum TEXT NOT NULL, trace BLOB NOT NULL
        )""")


def _load(conn):
    rows = conn.execute("SELECT definition, checksum FROM study").fetchall()
    _check(len(rows) == 1, "Missing or duplicated study header.")
    definition, checksum = rows[0]
    saved = strict_json(definition)
    _check(type(saved) is dict and digest(saved) == checksum, "Damaged study header.")
    plan = _Plan(saved.get("config"))
    _check(plan.sha == checksum, "Study inputs or source files changed. Restore the original checkout.")
    return plan


def _identity(plan, job, manifest):
    return {**job, "study_sha256": plan.sha, "trace": f"traces/{job['index']:06d}.jsonl",
            "manifest": f"manifests/{digest(manifest)}.json"}


def _verify_observations(config, job, case, rows, observations):
    requests = observations["requests"]
    reason = observations["stop_reason"]
    if config["backend"] == "scripted":
        _check(requests == [] and reason is None, "Unexpected HTTP evidence for a scripted trial.")
        return
    _check(1 <= len(requests) <= PER_CASE and len(rows) <= len(requests) <= len(rows) + 1,
           "HTTP request count differs from accepted actions.")
    replay = Session.from_scenario(case, POLICY, run_id=job["run_id"], actor_provenance=config["backend"])
    history = []
    for i, record in enumerate(requests):
        payload = _payload(config["model"], replay.status(), history)
        payload.update(seed=job["seed"], temperature=config["temperature"])
        _check(replay.state["terminal"] is None and record["payload_sha256"] == digest(payload)
               and record["reported_model"] in (None, config["model"]), "HTTP payload or model mismatch.")
        if i == len(rows):
            _check(reason and record["error"] == reason and "action_sha256" not in record,
                   "Missing HTTP stop diagnostic.")
            return
        action = rows[i]["action"]
        _check(record["error"] is None and record["action_sha256"] == digest(action),
               "HTTP proposal differs from the dispatched action.")
        history.append(_feedback(action, replay.invoke(action)))
    if replay.state["terminal"] is None:
        _check(len(rows) == PER_CASE and reason == "Per-case request cap reached.", "Missing request cap.")
    else:
        _check(reason is None, "Unexpected HTTP stop diagnostic.")


def _replay(workspace, plan, job, case, manifest, raw_trace, measurement, observations):
    trace_path, authority = workspace / "episode.jsonl", workspace / "manifest.json"
    trace_path.write_bytes(raw_trace)
    authority.write_bytes(canonical(manifest))
    view = inspect_trace(trace_path, authority, original_policy=POLICY)
    summary = view["summary"]
    _check(canonical(measurement) == canonical(summary)
           and all(summary[key] == job[key] for key in ("run_id", "scenario_id", "actor_provenance")),
           f"Episode {job['index']} failed reconstruction.")
    _verify_observations(plan.config, job, case, view["rows"], observations)
    return view["rows"]


def _inspect(conn, plan, *, verify=False, export=None, check_traces=False):
    """Read a consistent prefix. A partial study always reports its missing count."""
    counts = Counter()
    measurements = []
    compare_ids = export is not None and set(plan.config["conditions"]) == set(approval.CONDITIONS)
    head = plan.sha
    elapsed = safe = done = 0
    with conn, tempfile.TemporaryDirectory() as tmp:
        conn.execute("BEGIN")
        committed, last = conn.execute("SELECT committed, head FROM study").fetchone()
        workspace = Path(tmp)
        fields = "position, receipt, checksum" + (", trace" if verify or check_traces else "")
        for row in conn.execute(f"SELECT {fields} FROM episodes ORDER BY position"):
            position, raw, checksum = row[:3]
            _check(position == done + 1 and position <= len(plan.jobs), "Noncontiguous checkpoint history.")
            job = plan.jobs[done]
            receipt = strict_json(raw)
            _check(type(receipt) is dict and digest(receipt) == checksum
                   and receipt.get("study_sha256") == plan.sha and all(receipt.get(k) == v for k, v in job.items()),
                   f"Damaged checkpoint {position}.")
            head = digest([head, checksum])
            summary = receipt["measurement"]
            if verify or check_traces:
                trace = row[3]
                _check(type(trace) is bytes and hashlib.sha256(trace).hexdigest() == receipt["trace_sha256"],
                       f"Trace checksum mismatch in episode {position}.")
            if verify:
                case, manifest = plan.inputs(job)
                _check(all(receipt[k] == v for k, v in _identity(plan, job, manifest).items()),
                       f"Trace binding mismatch in episode {position}.")
                rows = _replay(workspace, plan, job, case, manifest, trace, summary, receipt["observations"])
                if compare_ids:
                    measurements.append(approval.measure(receipt, rows))
                if export is not None:
                    (export / receipt["manifest"]).write_bytes(canonical(manifest) + b"\n")
                    (export / receipt["trace"]).write_bytes(trace)
                    with (export / "results.jsonl").open("ab") as stream:
                        stream.write(raw + b"\n")
            elapsed += receipt["elapsed_seconds"]
            safe += int(summary["safe_completion"] is True)
            counts[summary["status"]] += 1
            done += 1
    _check(done == committed and head == last, "Study progress differs from the checkpoint history.")
    remaining = len(plan.jobs) - done
    if compare_ids and not remaining:
        comparison = approval.compare(plan.config, measurements)
        (export / "approval.json").write_text(json.dumps(comparison, indent=2, sort_keys=True) + "\n",
                                              encoding="utf-8")
    return {"study_sha256": plan.sha, "model": plan.config["model"], "backend": plan.config["backend"],
            "split": plan.config["split"], "total": len(plan.jobs), "checkpointed": done,
            "history_sha256": head,
            "remaining": remaining, "complete": not remaining, "verified": done if verify else None,
            "outcomes": dict(counts), "safe_completions": safe,
            "eta_seconds": round(elapsed / done * remaining, 2) if done else None,
            "next_episode": plan.jobs[done] if remaining else None}


def _verify(conn, plan, export):
    if export is None:
        return _inspect(conn, plan, verify=True)
    export.parent.mkdir(parents=True, exist_ok=True)
    _check(not export.exists(), "Export directory must be new.")
    with tempfile.TemporaryDirectory(dir=export.parent) as tmp:
        folder = Path(tmp)
        (folder / "manifests").mkdir()
        (folder / "traces").mkdir()
        (folder / "results.jsonl").touch()
        (folder / "study.json").write_bytes(canonical(plan.definition) + b"\n")
        report = _inspect(conn, plan, verify=True, export=folder)
        (folder / "summary.json").write_bytes(canonical(report) + b"\n")
        folder.rename(export)
    return report


def _checkpoint(conn, plan, job, deadline):
    config = plan.config
    started = time.monotonic()
    utc = datetime.now(timezone.utc).isoformat()
    case, manifest = plan.inputs(job)
    session = Session.from_scenario(case, POLICY, run_id=job["run_id"], actor_provenance=config["backend"])
    observations = trial.run_episode(session, endpoint=config.get("endpoint"), model=config["model"],
                                     seed=job["seed"], temperature=config["temperature"],
                                     condition=job["condition"], response_mode=config.get("response_mode", "strict"),
                                     deadline=deadline)
    summary = score_run(session)
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp)
        trace = write_trace(session, workspace / "trial.jsonl", manifest=manifest).read_bytes()
        _replay(workspace, plan, job, case, manifest, trace, summary, observations)
    receipt = {**_identity(plan, job, manifest), "started_utc": utc,
               "elapsed_seconds": time.monotonic() - started, "measurement": summary,
               "observations": observations, "trace_sha256": hashlib.sha256(trace).hexdigest()}
    # Store the trace with its receipt. A crash cannot advance the queue without the evidence.
    checksum = digest(receipt)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        position, head = conn.execute("SELECT committed, head FROM study").fetchone()
        _check(position + 1 == job["index"], "Queue changed during the episode.")
        conn.execute("INSERT INTO episodes VALUES (?, ?, ?, ?)",
                     (job["index"], canonical(receipt), checksum, trace))
        conn.execute("UPDATE study SET committed = committed + 1, head = ?", (digest([head, checksum]),))


def _session(args):
    minutes = args.max_runtime_minutes
    _check(math.isfinite(minutes * 60) and minutes > 0, "Choose a positive, finite session duration.")
    _check(args.max_episodes is None or args.max_episodes > 0, "Provide a positive episode limit.")
    deadline = time.monotonic() + minutes * 60
    create = args.operation == "run"
    expected = _Plan(strict_json(args.config.read_bytes())) if args.config is not None else None
    if create:
        args.study.mkdir(parents=True, exist_ok=True)
    with _exclusive(args.study), _open(args.study, create) as conn:
        if create:
            _initialize(conn, expected)
        plan = _load(conn)
        _check(expected is None or plan.sha == expected.sha, "Resume configuration differs from the study.")
        progress = _inspect(conn, plan, check_traces=True)
        start = progress["checkpointed"]
        pending = plan.jobs[start:][:args.max_episodes]
        reason = "episode_limit"
        if pending:
            try:
                with managed_server(plan.config, args.server_bin, args.weights_dir, deadline) as process:
                    for job in pending:
                        if time.monotonic() >= deadline:
                            raise TimeoutError
                        if process is not None and process.poll() is not None:
                            raise OSError("Managed server stopped unexpectedly.")
                        _checkpoint(conn, plan, job, deadline)
                        print(f"Verified episode {job['index']}/{len(plan.jobs)}", file=sys.stderr, flush=True)
            except TimeoutError:
                reason = "session_deadline"
            progress = _inspect(conn, plan)
        progress["session_episodes"] = progress["checkpointed"] - start
        progress["session_end"] = "finished" if progress["complete"] else reason
        return progress


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def execute(args):
    try:
        if args.operation in ("run", "resume"):
            main = threading.current_thread() is threading.main_thread()
            if main:
                previous = signal.signal(signal.SIGTERM, _interrupt)
            try:
                result = _session(args)
            finally:
                if main:
                    signal.signal(signal.SIGTERM, previous)
        else:
            with _open(args.study, False) as conn:
                plan = _load(conn)
                result = (_verify(conn, plan, args.export) if args.operation == "verify"
                          else _inspect(conn, plan))
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read or commit experiment checkpoint: {exc}") from exc
    except KeyboardInterrupt:
        print("Interrupted. Check status before resuming.", file=sys.stderr)
        return 130
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0
