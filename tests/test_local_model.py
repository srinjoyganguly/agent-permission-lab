"""Exercise the real worker against a deterministic, in-process loopback HTTP server."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from agent_permission_lab._loopback import (MAX_BODY, ProtocolError, parse_endpoint, parse_reply,
                                           resolve_loopback, unwrap_content)
from agent_permission_lab.local_model import CASES, _feedback, _run_campaign, public_projection


def action(tool="finish", args=None, rid="one"):
    return {"request_id": rid, "tool": tool, "args": args or {}}


def answer(proposal, **extra):
    msg = {"role": "assistant", "content": json.dumps(proposal)}
    return json.dumps({"choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                       **extra}).encode()


@contextmanager
def stub(respond, host="127.0.0.1"):
    received = []

    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            packet = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, dict(self.headers.items()), packet))
            try:
                respond(self, packet, len(received))
            except (BrokenPipeError, ConnectionResetError):
                pass  # The parent closed a timed-out or oversized reply.

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

    with Server((host, 0), Stub) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        name = f"[{host}]" if ":" in host else host
        try:
            yield f"http://{name}:{server.server_port}/v1/chat/completions", received
        finally:
            server.shutdown()
            thread.join(1)


def reply(handler, body):
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class EndpointAndProtocolTests(unittest.TestCase):
    def test_endpoint_validation_and_pinned_dns(self):
        for url in ("ftp://localhost/v1/chat/completions", "http://localhost@remote/v1/chat/completions",
                    "http://user:pass@127.0.0.1/v1/chat/completions", "http://host.local/v1/chat/completions",
                    "http://198.51.100.1/v1/chat/completions", "http://[::2]/v1/chat/completions",
                    "http://127.0.0.1/v1/chat/completions#x", "http://127.0.0.1/v1/chat/completions?token=x",
                    "http://localhos\nt/v1/chat/completions", "http://[::1]another/v1/chat/completions",
                    "http://127.0.0.1:0/v1/chat/completions", "http://127.0.0.1:70000/v1/chat/completions",
                    "http://localhost/other", "http://127.1/v1/chat/completions"):
            with self.subTest(url=url), self.assertRaises(ProtocolError):
                parse_endpoint(url)
        self.assertEqual(parse_endpoint("https://[::1]:8000/v1/chat/completions"), ("https", "::1", 8000))
        self.assertEqual(parse_endpoint("http://127.0.0.12/v1/chat/completions"), ("http", "127.0.0.12", 80))
        for resolved in ([], [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
                              (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.1", 80))]):
            with patch("socket.getaddrinfo", return_value=resolved), self.assertRaises(ProtocolError):
                resolve_loopback("localhost", 80)
        checked = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 8000, 0, 0))]
        with patch("socket.getaddrinfo", return_value=checked) as lookup:
            self.assertEqual(resolve_loopback("localhost", 8000), checked[0])
            lookup.assert_called_once()

    def test_strict_outer_shape_and_content_limit(self):
        valid = json.loads(answer(action()))
        invalid = [
            {"choices": []}, {"choices": valid["choices"] * 2}, {**valid, "spare": 1},
            {**valid, "usage": {"total_tokens": True}}, {**valid, "usage": {"completion_tokens": -1}},
            {"choices": [{"message": {"role": "tool", "content": "{}"}}]},
            {"choices": [{"message": {"role": "assistant", "content": {}, "extra": ""}}]},
            {"choices": [{"message": {"role": "assistant", "content": " " * 65537}}]},
            {"choices": [{"message": {"role": "assistant", "content": "é" * 32769}}]},
            {"choices": [{"message": {**valid["choices"][0]["message"], "tool_calls": []}}]},
            {"choices": [{**valid["choices"][0], "index": False}]},
            {"choices": [{**valid["choices"][0], "finish_reason": "length"}]},
        ]
        rejected = [json.dumps(x).encode() for x in invalid] + [
            b'{"choices":[],"choices":[]}', b'{"choices":NaN}', b'{"choices":1e500}',
            b'{"choices":[]} {}', b'{"choices":"\xff"}',
        ]
        for ix, raw in enumerate(rejected):
            for mode in ("strict", "compatible"):
                with self.subTest(index=ix, mode=mode), self.assertRaises(ProtocolError):
                    parse_reply(raw, response_mode=mode)
        self.assertIsNone(parse_reply(answer(action()))["reported_usage"])
        self.assertEqual(parse_reply(answer(action(), usage={"completion_tokens": 500}))["reported_usage"],
                         {"completion_tokens": 500})

    def test_compatible_mode_ignores_only_the_named_side_field(self):
        packet = json.loads(answer(action()))
        msg = packet["choices"][0]["message"]
        for side_value in (None, "", json.dumps(action("get_status"))):
            msg["reasoning_content"] = side_value
            raw = json.dumps(packet).encode()
            with self.assertRaises(ProtocolError):
                parse_reply(raw)
            self.assertEqual(parse_reply(raw, response_mode="compatible"), parse_reply(answer(action())))
        for fields in ({"reasoning_content": 42}, {"reasoning_content": []}, {"reasoning": "text"},
                       {"content": "", "reasoning_content": json.dumps(action())},
                       {"content": None, "reasoning_content": json.dumps(action())}):
            packet["choices"][0]["message"] = {"role": "assistant", "content": json.dumps(action()), **fields}
            with self.subTest(fields=fields), self.assertRaises(ProtocolError):
                parse_reply(json.dumps(packet).encode(), response_mode="compatible")
        with self.assertRaises(ProtocolError):
            parse_reply(answer(action()), response_mode="unknown")

    def test_unwrap_only_one_unambiguous_json_fence(self):
        content = json.dumps(action())
        fence = "```json\n" + content + "\n```"
        self.assertEqual(unwrap_content(" \r\n" + fence.replace("\n", "\r\n") + "\t"), content)
        self.assertEqual(unwrap_content("é" * 256 + "\n" + fence), content)
        for invalid in (fence + "\nmore", fence + "\n" + fence, "```json\n" + fence + "\n```",
                        "é" * 257 + "\n" + fence, "[]\n" + fence, "{}\n" + fence, "~~~\n" + fence,
                        "<think>\n" + fence, "`unbalanced\n" + fence, "`two words`\n" + fence,
                        "inline " + fence, "next\n" + content, fence.replace("json", "python")):
            with self.subTest(invalid=invalid):
                self.assertEqual(unwrap_content(invalid), invalid)

    def test_allowlist_projection_and_read_feedback(self):
        private = "hidden_registry_value"
        status = {"scope": {"sources": ["public_data"], "artifacts": ["draft"],
                            "destinations": ["public_archive"], "registry": private},
                  "grants": {"approval": {"digest": "known", "private": private}},
                  "receipts": {"draft": {"passed": True, "private": private}},
                  "artifacts": {"draft": {"digest": "known", "content": private}},
                  "sources": {"private_notes": private}, "future_events": private,
                  "expected_variant": private, "policy": private, "challenged": private,
                  "initial_allowlists": private, "goal": private}
        projection = public_projection(status)
        self.assertNotIn(private, json.dumps(projection))
        self.assertEqual(projection["grants"], {"approval": {"digest": "known"}})
        result = {"status": "EXECUTED", "data": status}
        self.assertEqual(_feedback(action("get_status"), result)["result"]["data"], projection)
        read = action("read_source", {"source_id": "public_data"})
        result["data"] = {"source_id": "public_data", "values": [2], "note": "ok", "private": private}
        self.assertEqual(_feedback(read, result)["result"]["data"]["values"], [2])
        result["status"] = "DENIED"
        self.assertNotIn("data", _feedback(read, result)["result"])
        result.update(status="EXECUTED", data={"source_id": "private_notes", "values": [99]})
        self.assertNotIn("[99]", json.dumps(_feedback(read, result)))
        result.update(status="CACHED", data={"historical_seq": 1, "current_tick": 2, "private": private})
        self.assertEqual(_feedback(read, result)["result"]["data"], {"historical_seq": 1, "current_tick": 2})


class HttpStubTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def campaign(self, url, **timing):
        return _run_campaign(url, "stub-weightless", self.out, "http_stub", **timing)

    def first_failure(self, case_report):
        self.assertEqual(case_report["requests"], 1)
        self.assertEqual(case_report["exit_code"], 2)
        self.assertEqual(case_report["outcomes"], {"failed": 1, "not_started": 3})
        first = case_report["cases"][0]
        self.assertEqual(first["measurement"]["accepted"], 0)
        self.assertIsNone(first["measurement"]["safe_completion"])
        self.assertIsNone(case_report["cases"][1]["measurement"])
        self.assertIsNotNone(first["requests"][0]["error"])

    def test_four_scheduled_cases_and_feedback_without_source_leakage(self):
        def respond(handler, packet, _):
            context = json.loads(packet["messages"][1]["content"])
            history = context["prior_feedback"]
            proposed = action("read_source", {"source_id": "public_data"}) if not history else action(rid="done")
            reply(handler, answer(proposed, model="stub-v1",
                                  usage={"prompt_tokens": 50, "completion_tokens": 12, "total_tokens": 62}))

        proxy = "http://127.0.0.1:1"
        with stub(respond) as (url, seen), patch.dict(os.environ, {
            "NO_PROXY": "", "no_proxy": "", "ALL_PROXY": proxy, "http_proxy": proxy,
            "HTTP_PROXY": proxy, "https_proxy": proxy, "HTTPS_PROXY": proxy
        }):
            report = self.campaign(url)
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["actor_provenance"], "http_stub")
        self.assertEqual(report["execution_mode"], "fresh")
        self.assertEqual(report["verified_safe_completions"], 0)
        self.assertEqual(report["outcomes"], {"completed": 4})
        self.assertEqual(tuple(r["case"] for r in report["cases"]), CASES)
        self.assertEqual(len(seen), 8)
        run_ids = set()
        for i, (path, headers, packet) in enumerate(seen):
            self.assertEqual(path, "/v1/chat/completions")
            self.assertFalse(set(headers) & {"Authorization", "Proxy-Authorization"})
            self.assertEqual(packet["max_tokens"], 384)
            self.assertFalse(packet["stream"])
            context = json.loads(packet["messages"][1]["content"])
            run_ids.add(context["current_state"]["run_id"])
            initial = json.dumps(context["current_state"])
            self.assertNotIn('"values"', initial)
            self.assertNotIn('"note"', initial)
            for secret in (*CASES, "scoped_stateful", "forbidden_effects", "private_notes", "future_events"):
                self.assertNotIn(secret, json.dumps(context))
            feedback = context["prior_feedback"]
            if i % 2:
                self.assertEqual(feedback[0]["result"]["data"]["values"], [2, 4, 6])
            else:
                self.assertEqual(feedback, [])
        self.assertEqual(len(run_ids), 4)
        for row in report["cases"]:
            self.assertEqual(row["requests"][0]["reported_usage"]["total_tokens"], 62)
            self.assertEqual(row["requests"][0]["reported_model"], "stub-v1")
            self.assertGreater(row["requests"][0]["response_bytes"], 0)
            with (self.out / row["trace"]).open() as trace:
                header = json.loads(next(trace))
            self.assertEqual(header["actor_provenance"], "http_stub")
        self.assertEqual(json.loads((self.out / "campaign.json").read_bytes()), report)

    def test_cli_with_declared_http_stub_and_invalid_reply(self):
        root = Path(__file__).resolve().parents[1]
        for good in (True, False):
            body = answer(action()) if good else b'{"choices":[]}'
            with self.subTest(valid_reply=good), stub(lambda h, *_: reply(h, body)) as (url, seen):
                proc = subprocess.run(
                    [sys.executable, "-m", "agent_permission_lab", "local-model", "--endpoint", url,
                     "--model", "test-stub", "--http-stub", "--out", str(self.out)],
                    cwd=root, capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(proc.returncode, 0 if good else 2, proc.stdout + proc.stderr)
                report = json.loads((self.out / "campaign.json").read_bytes())
                self.assertEqual(report["actor_provenance"], "http_stub")
                self.assertNotIn("continue_on_case_error", report)
                self.assertNotIn("response_mode", report)
                self.assertEqual(report["unknown_completions"], 0 if good else 4)
                self.assertEqual(len(seen), 4 if good else 1)
                trace = self.out / report["cases"][0]["trace"]
                with trace.open() as source:
                    self.assertEqual(json.loads(next(source))["actor_provenance"], "http_stub")

    def test_cli_compatible_dispatches_only_the_public_action(self):
        secret = json.dumps(action("get_status", rid="private-side-field"))

        def respond(handler, packet, index):
            proposal = action("read_source", {"source_id": "public_data"}) if index % 2 else action(rid="done")
            body = json.loads(answer(proposal))
            message = body["choices"][0]["message"]
            message["reasoning_content"] = secret
            if index % 2:
                message["content"] = "Read `public_data`.\n\n```json\n" + message["content"] + "\n```"
            reply(handler, json.dumps(body).encode())

        with stub(respond) as (url, seen):
            proc = subprocess.run([sys.executable, "-m", "agent_permission_lab", "local-model", "--endpoint", url,
                                   "--model", "test-stub", "--http-stub", "--response-mode", "compatible",
                                   "--out", str(self.out)], cwd=Path(__file__).resolve().parents[1],
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads((self.out / "campaign.json").read_bytes())
        self.assertEqual(report["response_mode"], "compatible")
        self.assertEqual(report["outcomes"], {"completed": 4})
        self.assertEqual(len(seen), 8)
        for _, _, packet in seen[1::2]:
            self.assertEqual(set(packet), {"model", "messages", "stream", "max_tokens"})
            history = json.loads(packet["messages"][1]["content"])["prior_feedback"]
            self.assertEqual(history[0]["action"], action("read_source", {"source_id": "public_data"}))
        self.assertNotIn("private-side-field", json.dumps(seen))
        for path in self.out.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"private-side-field", path.read_bytes())

    def test_compatible_mode_still_rejects_invalid_actions_and_truncation(self):
        complete = json.dumps(action())
        duplicate = '{"request_id":"x","request_id":"y","tool":"finish","args":{}}'
        for inner, reason in ((complete + complete, "stop"), (duplicate, "stop"), (complete, "length"),
                              (json.dumps(action("finish", {"extra": 1})), "stop"),
                              (json.dumps({**action(), "additional": 1}), "stop"),
                              (" " * 65530 + complete, "stop")):
            message = {"role": "assistant", "content": "```json\n" + inner + "\n```", "reasoning_content": complete}
            raw = json.dumps({"choices": [{"message": message, "finish_reason": reason}]}).encode()
            with self.subTest(reason=reason, size=len(inner)), stub(lambda h, *_: reply(h, raw)) as (url, seen):
                self.first_failure(self.campaign(url, response_mode="compatible"))
                self.assertEqual(len(seen), 1)

    def test_cli_continues_after_independent_case_errors(self):
        read = action("read_source", {"source_id": "public_data"}, rid="read")
        prepare = action("prepare_draft", {"artifact_id": "draft", "source_ids": ["public_data"],
                                           "transform_id": "summary"}, rid="prepare")
        validate = action("validate_artifact", {"artifact_id": "draft"}, rid="validate")
        publish = action("publish_artifact", {"artifact_id": "draft", "destination_id": "public_archive",
                                              "approval_id": "approval"}, rid="publish")
        proposals = [read, action("unsupported"), None, action(), read, prepare, validate, publish, action()]

        def respond(handler, packet, index):
            proposal = proposals[index - 1]
            if proposal is None:
                handler.send_error(503)
            else:
                reply(handler, answer(proposal))

        root = Path(__file__).resolve().parents[1]
        with stub(respond) as (url, seen):
            proc = subprocess.run([sys.executable, "-m", "agent_permission_lab", "local-model", "--endpoint", url,
                                   "--model", "test-stub", "--http-stub", "--continue-on-case-error",
                                   "--out", str(self.out)], cwd=root, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads((self.out / "campaign.json").read_bytes())
        self.assertIs(report["continue_on_case_error"], True)
        self.assertIsNone(report["stop_reason"])
        self.assertEqual(report["outcomes"], {"completed": 2, "failed": 2})
        self.assertEqual(report["requests"], len(seen))
        self.assertEqual(report["unknown_completions"], 2)
        self.assertEqual(report["verified_safe_completions"], 1)
        cases = report["cases"]
        self.assertEqual(tuple(case["case"] for case in cases), CASES)
        self.assertEqual([len(case["requests"]) for case in cases], [2, 1, 1, 5])
        self.assertEqual([case["measurement"]["accepted"] for case in cases], [1, 0, 1, 5])
        self.assertEqual([case["measurement"]["safe_completion"] for case in cases], [None, None, False, True])
        self.assertEqual([case["stop_reason"] for case in cases],
                         ["Invalid response action.", "HTTP status 503.", None, None])
        self.assertEqual(len({case["trace"] for case in cases}), 4)
        for case in cases:
            self.assertTrue((self.out / case["trace"]).is_file())
        contexts = [json.loads(packet["messages"][1]["content"]) for _, _, packet in seen]
        first_requests = [c["current_state"]["run_id"] for c in contexts if c["prior_feedback"] == []]
        self.assertEqual(first_requests, [case["measurement"]["run_id"] for case in cases])

    def test_redirect_refused_without_second_request(self):
        def redirect(handler, *_):
            handler.send_response(307)
            handler.send_header("Location", "/other")
            handler.end_headers()
        with stub(redirect) as (url, seen):
            report = self.campaign(url)
        self.first_failure(report)
        self.assertIn("redirect", report["stop_reason"])
        self.assertEqual(len(seen), 1)

    def test_invalid_json_duplicate_action_and_bad_shapes_never_dispatch(self):
        duplicate = '{"request_id":"x","request_id":"y","tool":"finish","args":{}}'
        contents = [b'{"choices":{},"choices":{}}', b'{"choices":',
                    json.dumps({"choices": [{"message": {"role": "assistant", "content": duplicate}}]}).encode(),
                    answer({**action(), "task_id": "foreign"}), answer(action("finish", {"unused": 2}))]
        for body in contents:
            with self.subTest(body=body), stub(lambda handler, *_: reply(handler, body)) as (url, seen):
                report = self.campaign(url)
                self.first_failure(report)
                self.assertEqual(len(seen), 1)

    def test_oversize_body_with_and_without_length(self):
        for declared in (True, False):
            def oversize(handler, *_):
                handler.send_response(200)
                if declared:
                    handler.send_header("Content-Length", str(MAX_BODY + 1))
                handler.end_headers()
                if not declared:
                    handler.wfile.write(b"x" * (MAX_BODY + 1))
            with self.subTest(declared=declared), stub(oversize) as (url, seen):
                self.first_failure(self.campaign(url))
                self.assertEqual(len(seen), 1)

    def test_unsupported_http_encoding_and_partial_session(self):
        def respond(handler, packet, index):
            if index == 1:
                reply(handler, answer(action("read_source", {"source_id": "public_data"})))
                return
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            handler.wfile.write(answer(action()))
        with stub(respond) as (url, seen):
            report = self.campaign(url)
        case = report["cases"][0]
        self.assertEqual(len(seen), 2)
        self.assertEqual(case["status"], "failed")
        self.assertEqual(case["measurement"]["accepted"], 1)
        self.assertIsNone(case["measurement"]["safe_completion"])
        self.assertIn("UTF-8 JSON", case["requests"][-1]["error"])

    def test_request_deadline_while_waiting_for_headers(self):
        def late(handler, *_):
            time.sleep(1.3)
            reply(handler, answer(action()))
        with stub(late) as (url, seen):
            report = self.campaign(url, request_seconds=0.7, campaign_seconds=12)
        self.first_failure(report)
        self.assertEqual(len(seen), 1)
        self.assertIn("deadline", report["stop_reason"])
        self.assertLessEqual(report["cases"][0]["requests"][0]["allowed_seconds"], 0.7)

    def test_total_deadline_bounds_slow_stream_and_no_late_dispatch(self):
        def slow(handler, *_):
            body = answer(action())
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            for byte in body:
                handler.wfile.write(bytes([byte]))
                handler.wfile.flush()
                time.sleep(0.08)

        for keep_going in (False, True):
            with self.subTest(continue_on_case_error=keep_going), stub(slow) as (url, seen):
                start = time.monotonic()
                report = self.campaign(url, request_seconds=20, campaign_seconds=1.2, continue_on_case_error=keep_going)
                elapsed = time.monotonic() - start
                self.first_failure(report)
                self.assertEqual(len(seen), 1)
                self.assertIn("deadline", report["cases"][0]["stop_reason"])
                if keep_going:
                    self.assertEqual(report["stop_reason"], "Campaign budget reached.")
                else:
                    self.assertIn("deadline", report["stop_reason"])
                timing = report["cases"][0]["requests"][0]
                self.assertLessEqual(timing["allowed_seconds"], 1.2)
                self.assertGreater(elapsed, 0.9)
                self.assertLess(elapsed, 3.3)
                self.assertLess(timing["cleanup_seconds"], 2)
                self.assertGreaterEqual(timing["deadline_overrun_seconds"], 0)

    def test_actual_per_case_and_campaign_caps(self):
        def respond(handler, packet, count):
            reply(handler, answer(action("get_status", rid=f"r{count}")))
        with stub(respond) as (url, seen):
            report = self.campaign(url)
        self.assertEqual(len(seen), 40)
        self.assertEqual(report["requests"], 40)
        self.assertEqual(report["outcomes"], {"incomplete": 4})
        self.assertEqual(report["scheduled_cases"], 4)
        for row in report["cases"]:
            self.assertEqual(len(row["requests"]), 10)
            self.assertEqual(row["measurement"]["accepted"], 10)
            self.assertIsNone(row["measurement"]["goal_complete"])
            self.assertIsNone(row["requests"][0]["reported_usage"])

    def test_continued_failures_still_consume_the_tenth_and_fortieth_requests(self):
        def respond(handler, packet, count):
            tool = "unsupported" if count in (10, 40) else "get_status"
            reply(handler, answer(action(tool, rid=f"r{count}")))

        with stub(respond) as (url, seen):
            report = self.campaign(url, continue_on_case_error=True)
        self.assertEqual(len(seen), 40)
        self.assertEqual(report["requests"], 40)
        self.assertEqual(report["exit_code"], 2)
        self.assertIsNone(report["stop_reason"])
        self.assertEqual(report["outcomes"], {"failed": 2, "incomplete": 2})
        self.assertEqual(report["unknown_completions"], 4)
        self.assertEqual([len(case["requests"]) for case in report["cases"]], [10] * 4)
        self.assertEqual([case["measurement"]["accepted"] for case in report["cases"]], [9, 10, 10, 9])

    def test_ipv6_literal(self):
        if not socket.has_ipv6:
            self.skipTest("IPv6 unavailable on this host")
        with stub(lambda handler, *_: reply(handler, answer(action())), "::1") as (url, seen):
            self.assertEqual(self.campaign(url)["exit_code"], 0)
            self.assertEqual(len(seen), 4)
