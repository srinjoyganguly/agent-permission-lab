#!/usr/bin/env python3
"""Loopback transport for llama.cpp b13023 and the Agent Permission Lab smoke campaign."""

import argparse
import base64
import hashlib
import http.client
import json
import math
import os
import select
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PATH = "/v1/chat/completions"
BODY_LIMIT = 1 << 20
TIMEOUT = 30.0
LLAMA_COMMIT = "7258196bf3df9cd7d78e8a00111f5412cf8c55da"
COUNT_FIELDS = {"cache_n", "prompt_n", "predicted_n"}
RATE_FIELDS = {"prompt_ms", "prompt_per_token_ms", "prompt_per_second",
               "predicted_ms", "predicted_per_token_ms", "predicted_per_second"}
DRAFT_FIELDS = {"draft_n", "draft_n_accepted"}


class InvalidReply(ValueError):
    pass


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InvalidReply("duplicate JSON key")
        obj[key] = value
    return obj


def finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise InvalidReply("nonfinite JSON number")
    return value


def parse(raw):
    return json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=unique,
                      parse_constant=finite_float, parse_float=finite_float)


def count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def serialize(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def project(raw):
    """Remove only b13023's timing record and nested cache count. Return both omissions."""
    obj = parse(raw)
    if type(obj) is not dict:
        raise InvalidReply("expected a JSON object")
    removed = {}
    if "timings" in obj:
        t = obj["timings"]
        required = RATE_FIELDS | COUNT_FIELDS
        if type(t) is not dict or t.keys() not in (required, required | DRAFT_FIELDS):
            raise InvalidReply("unsupported llama.cpp timing fields")
        if any(not count(t[k]) for k in COUNT_FIELDS | (DRAFT_FIELDS & t.keys())):
            raise InvalidReply("invalid timing token count")
        for key in RATE_FIELDS:
            value = t[key]
            if not (count(value) or type(value) is float and math.isfinite(value) and value >= 0):
                raise InvalidReply("invalid duration or token rate")
        if "draft_n" in t and t["draft_n_accepted"] > t["draft_n"]:
            raise InvalidReply("invalid accepted draft count")
        removed["timings"] = obj.pop("timings")
    usage = obj.get("usage")
    if type(usage) is dict and "prompt_tokens_details" in usage:
        details = usage["prompt_tokens_details"]
        if (type(details) is not dict or details.keys() != {"cached_tokens"}
                or not count(details["cached_tokens"]) or not count(usage.get("prompt_tokens"))
                or details["cached_tokens"] > usage["prompt_tokens"]):
            raise InvalidReply("unsupported cached-token detail")
        removed["usage.prompt_tokens_details"] = usage.pop("prompt_tokens_details")
    # The regular lab parser sees every other field, including every assistant message.
    return (serialize(obj) if removed else raw), removed


def evidence(raw):
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "base64": base64.b64encode(raw).decode("ascii")}


def read_body(file, headers, *, required):
    lengths = headers.get_all("Content-Length", [])
    if len(lengths) > 1 or (lengths and not (lengths[0].isascii() and lengths[0].isdecimal()
                                            and len(lengths[0]) <= 10)):
        raise ValueError("invalid Content-Length")
    size = int(lengths[0]) if lengths else None
    if size is None and required or size is not None and size > BODY_LIMIT:
        raise ValueError("missing or excessive body length")
    if lengths and headers.get("Transfer-Encoding") is not None:
        raise ValueError("ambiguous framing")
    raw = file.read(size if size is not None else BODY_LIMIT + 1)
    if len(raw) > BODY_LIMIT or size is not None and len(raw) != size:
        raise ValueError("oversize or incomplete body")
    return raw


def require_json(headers):
    if headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ValueError("encoded body")
    if (headers.get("Content-Type") is not None
            and (headers.get_content_type() != "application/json"
                 or headers.get_content_charset("utf-8") != "utf-8")):
        raise ValueError("expected UTF-8 JSON")


@contextmanager
def cancel_late(client, upstream, deadline):
    """Close the upstream socket on the absolute deadline or if the lab disconnects."""
    done = threading.Event()
    def watch():
        while not done.wait(0.04):
            expired = time.monotonic() >= deadline
            try:
                if expired or (select.select([client], [], [], 0)[0]
                               and client.recv(1, socket.MSG_PEEK) == b""):
                    upstream.shutdown(socket.SHUT_RDWR)
                    return
            except OSError:
                return
    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(0.2)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != PATH:
            self.send_error(404)
            return
        start = time.monotonic()
        deadline = start + TIMEOUT
        self.connection.settimeout(TIMEOUT)
        event = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "upstream_status": None}
        code, body, media = 400, b"", "application/json"
        try:
            require_json(self.headers)
            request = read_body(self.rfile, self.headers, required=True)
            event["request"] = evidence(request)
            if self.headers.get_content_type() != "application/json":
                raise ValueError("expected a JSON request")
            # Restrict this one-run bridge to the lab's non-streaming request shape.
            packet = parse(request)
            if (type(packet) is not dict or packet.keys() != {"model", "stream", "max_tokens", "messages"}
                    or packet["stream"] is not False or type(packet["max_tokens"]) is not int
                    or packet["max_tokens"] != 384):
                raise ValueError("expected the lab request shape")
            code = 502
            conn = http.client.HTTPConnection(HOST, self.server.upstream_port,
                                              timeout=max(0.001, deadline - time.monotonic()))
            try:
                conn.connect()
                conn.auto_open = False
                with cancel_late(self.connection, conn.sock, deadline):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("deadline reached before POST")
                    conn.request("POST", PATH, body=request,
                                 headers={"Content-Type": self.headers["Content-Type"],
                                          "Accept": "application/json", "Accept-Encoding": "identity"})
                    with conn.getresponse() as res:
                        event["upstream_status"] = res.status
                        raw = read_body(res, res.headers, required=False)
                        event["upstream"] = evidence(raw)
                        if res.status != 200:
                            code, body, media = res.status, raw, res.getheader("Content-Type", media)
                        else:
                            require_json(res.headers)
                            body, event["omitted"] = project(raw)
                            code = 200
                    if time.monotonic() >= deadline:
                        code = 504
                        raise TimeoutError("upstream deadline reached")
            finally:
                conn.close()
        except (ValueError, OSError, http.client.HTTPException, RecursionError) as exc:
            event["error"] = type(exc).__name__ + ": " + str(exc)[:160]
            body, media = serialize({"error": event["error"]}), "application/json"
            if isinstance(exc, TimeoutError):
                code = 504
            elif code != 400:
                code = 502
        event.update(status=code, elapsed_seconds=time.monotonic()-start, forwarded=evidence(body))
        # Persist the input, upstream response and exact projected bytes before replying.
        self.server.audit.write(serialize(event) + b"\n")
        self.server.audit.flush()
        try:
            self.send_response(code)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # The lab's parent deadline can cancel its connection first.


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listen-port", type=int, default=18638)
    ap.add_argument("--upstream-port", type=int, default=18637)
    ap.add_argument("--audit-log", type=Path, required=True,
                    help="fresh JSONL path for the original request, raw replies and projected bytes")
    args = ap.parse_args()
    if not all(1 <= n <= 65535 for n in (args.listen_port, args.upstream_port)) or args.listen_port == args.upstream_port:
        ap.error("use distinct local ports in 1..65535")
    with HTTPServer((HOST, args.listen_port), Handler) as server:
        fd = os.open(args.audit_log, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as server.audit:
            server.upstream_port = args.upstream_port
            print(f"Ready at http://{HOST}:{args.listen_port}{PATH}; upstream {HOST}:{args.upstream_port}", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
