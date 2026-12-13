#!/usr/bin/env python3
"""Resample rejected gpt-oss requests with two Harmony prefixes. Never dispatch actions."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_permission_lab._loopback import ProtocolError, parse_reply
from agent_permission_lab.contracts import SchemaError, digest, parse_action, strict_json, structurally_valid
from agent_permission_lab.environment import initial_state, public_state
from agent_permission_lab.experiment_server import managed_server
from agent_permission_lab.local_model import REQUEST_SECONDS, _feedback, _payload
from agent_permission_lab.scenarios import fixture_manifest
from scripts.verify_pilot import KEYS, check, read, schedule, verify

PILOT = ROOT / "artifacts/pilots/gpt-oss-20b"
PROFILE = ROOT / "examples/experiment_gptoss.json"
FINAL_PROFILE = ROOT / "examples/experiment_gptoss_final.json"
SUFFIX = "{%- if add_generation_prompt %}<|channel|>final<|message|>{%- endif %}"


def rejected_inputs(config):
    cases, _ = schedule(config, fixture_manifest())
    for line in read(PILOT / "results.jsonl").splitlines():
        episode = strict_json(line)
        requests = episode["observations"]["requests"]
        rows = [strict_json(r) for r in read(PILOT / episode["trace"]).splitlines()[1:-1]]
        check(len(rows) + 1 == len(requests) and requests[-1]["error"], "Expected final rejection")
        case = dict(cases[episode["scenario_id"]], approval_key=KEYS[episode["condition"]])
        state = rows[-1]["post_state"] if rows else initial_state(case, episode["run_id"])
        history = [_feedback(r["action"], r["result"]) for r in rows]
        body = _payload(config["model"], public_state(state), history)
        body.update(seed=episode["seed"], temperature=config["temperature"])
        check(digest(body) == requests[-1]["payload_sha256"], "Rejected prompt mismatch")
        yield episode["index"], len(requests), body, state


def classify(raw, state):
    """Keep only presence flags and a tool label for a valid action, never the reply."""
    choice = strict_json(raw)["choices"][0]
    message = choice["message"]
    content = message.get("content")
    finish = choice.get("finish_reason")
    result = dict(public_text=isinstance(content, str) and bool(content),
                  reasoning_present=bool(message.get("reasoning_content")),
                  finish_reason=finish if finish in ("stop", "length", "tool_calls") else "other")
    try:
        reply = parse_reply(raw, response_mode="compatible", llama_metrics=True)
        action = parse_action(reply["content"])
    except ProtocolError:
        return dict(result, classification="response_rejected")
    except SchemaError:
        return dict(result, classification="invalid_envelope")
    if not structurally_valid(action, state):
        return dict(result, classification="invalid_arguments")
    return dict(result, classification="valid", tool=action["tool"])


def request(port, path, body=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=REQUEST_SECONDS)
    try:
        connection.request("GET" if body is None else "POST", path,
                           None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        check(response.status == 200, f"Unexpected HTTP status {response.status}")
        return response.read(2 << 20)
    finally:
        connection.close()


def final_template(template):
    changed = (template + SUFFIX).encode()
    expected = strict_json(read(FINAL_PROFILE))["server"]["template"]["sha256"]
    check(sha256(changed).hexdigest() == expected, "Unexpected final template")
    return changed


def probe(config, binary, directory, save_template=False):
    report = verify(PILOT, config)
    inputs = list(rejected_inputs(config))
    port = urlsplit(config["endpoint"]).port
    original = strict_json(read(PILOT / "runtime.json"))["server"]["chat_template_sha256"]
    result = dict(schema="gptoss-rejection-probe-v1", scored=False, history_sha256=report["history_sha256"],
                  start_utc=datetime.now(timezone.utc).isoformat(), template_append=SUFFIX, samples=[])
    with TemporaryDirectory(prefix="harmony-") as temp:
        folder = Path(temp)
        for weight in config["server"]["weights"]:
            (folder / weight["name"]).symlink_to((directory / weight["name"]).resolve(strict=True))
        expected = original
        prompts = {}
        for arm in ("embedded", "final_prefix"):
            samples = []
            with managed_server(config, binary, folder, time.monotonic() + 300):
                template = strict_json(request(port, "/props"))["chat_template"]
                check(sha256(template.encode()).hexdigest() == expected, "Unexpected template")
                for index, turn, body, state in inputs:
                    rendered = strict_json(request(port, "/apply-template", {"messages": body["messages"]}))["prompt"]
                    if arm == "embedded":
                        prompts[index] = rendered
                    else:
                        check(rendered == prompts[index] + "<|channel|>final<|message|>", "Unexpected prompt change")
                    raw = request(port, "/v1/chat/completions", body)
                    check(strict_json(raw)["model"] == config["model"], "Wrong model alias")
                    samples.append(dict(episode=index, turn=turn, payload_sha256=digest(body), **classify(raw, state)))
            result["samples"].append(dict(arm=arm, template_sha256=expected, replies=samples))
            print(arm, Counter(r["classification"] for r in samples), flush=True)
            if arm == "embedded":
                changed = final_template(template)
                expected = sha256(changed).hexdigest()
                (folder / "final.jinja").write_bytes(changed)
                setting = dict(name="final.jinja", sha256=expected)
                config = dict(config, server=dict(config["server"], template=setting))
        if save_template:
            with (directory / "final.jinja").open("xb") as output:
                output.write(changed)
    result["end_utc"] = datetime.now(timezone.utc).isoformat()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-bin", type=Path, required=True)
    parser.add_argument("--weights-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--save-template", action="store_true",
                        help="Save the verified second template as final.jinja beside the weights")
    args = parser.parse_args()
    if args.out.exists() or args.out.resolve().is_relative_to(PILOT):
        parser.error("Choose a fresh file outside the scored pilot")
    if args.save_template and (args.weights_dir / "final.jinja").exists():
        parser.error("Use a weights directory without an existing final.jinja")
    evidence = probe(strict_json(read(PROFILE)), args.server_bin, args.weights_dir, args.save_template)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(evidence, stream, indent=2)
        stream.write("\n")
