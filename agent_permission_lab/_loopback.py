"""One HTTP POST in a disposable process. The parent holds the wall-clock deadline."""

import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import sys
import time
from urllib.parse import urlsplit

MAX_BODY = 1 << 20
MAX_ACTION = 65_536
RESPONSE_MODES = ("strict", "compatible")
CHAT_PATH = "/v1/chat/completions"


class ProtocolError(ValueError):
    """The endpoint or reply falls outside the supported chat protocol."""


def parse_endpoint(url):
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii():
        raise ProtocolError("Provide an explicit loopback HTTP endpoint.")
    if any(ord(c) <= 32 or ord(c) == 127 for c in url) or any(c in url for c in "#?%\\"):
        raise ProtocolError("Unexpected character in the endpoint.")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError as exc:
        raise ProtocolError("Invalid endpoint address or port.") from exc
    if (parts.scheme not in {"http", "https"} or not host or parts.username is not None
            or parts.password is not None or parts.path != CHAT_PATH):
        raise ProtocolError("Use http(s)://loopback:port/v1/chat/completions without credentials.")
    if host != "localhost":
        try:
            address = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ProtocolError("Only literal loopback addresses and localhost are supported.") from exc
        if not address.is_loopback:
            raise ProtocolError("The endpoint must use a loopback address.")
    # urlsplit accepts a suffix after a closing IPv6 bracket. Validate the whole authority.
    authority = f"[{host}]" if ":" in host else host
    valid_authority = authority if port is None else f"{authority}:{port}"
    if parts.netloc.lower() != valid_authority or port == 0:
        raise ProtocolError("Invalid endpoint authority.")
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


def resolve_loopback(host, port):
    if host == "localhost":
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    else:
        ip = ipaddress.ip_address(host)
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        addresses = [(family, socket.SOCK_STREAM, 0, "", (host, port))]
    if not addresses or any(family not in (socket.AF_INET, socket.AF_INET6)
                            or not ipaddress.ip_address(addr[0]).is_loopback
                            for family, _, _, _, addr in addresses):
        raise ProtocolError("Every resolved address must be loopback.")
    # Connect once, to a checked numeric address. Never resolve the name again.
    return addresses[0]


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProtocolError("Duplicate key in response JSON.")
        result[key] = value
    return result


def _bad_constant(_):
    raise ProtocolError("Nonfinite number in response JSON.")


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ProtocolError("Nonfinite number in response JSON.")
    return value


def _fields(obj, required, optional=()):
    if (type(obj) is not dict or not set(required) <= obj.keys()
            or obj.keys() - set(required) - set(optional)):
        raise ProtocolError("Unsupported fields in the chat response.")


def _integer(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def _short_text(value):
    return type(value) is str and 0 < len(value) <= 512


def unwrap_content(content):
    """Unwrap a single labelled block. The campaign still validates the entire result."""
    text = content.strip(" \t\r\n").replace("\r\n", "\n")
    prefix, marker, block = text.partition("```json")
    if not marker or (prefix and not prefix.rstrip(" \t").endswith("\n")):
        return content
    # The introduction may name a tool in inline code but cannot contain another
    # JSON object, array, markup tag or code block.
    intro = prefix.rstrip(" \t\n")
    if (len(intro.encode("utf-8")) > 512 or "~~~" in intro
            or not re.fullmatch(r"(?:[^`{}\[\]<>]|`[A-Za-z0-9_.:-]{1,64}`)*", intro)):
        return content
    lines = block.split("\n")
    if len(lines) < 3 or lines[0].strip(" \t") or lines[-1].strip(" \t") != "```":
        return content
    inner = "\n".join(lines[1:-1])
    return content if "`" in inner else inner


def _remove_metrics(reply):
    """Accept only the pinned llama.cpp b13023 timing and cache extension."""
    if type(reply) is not dict:
        return
    if "timings" in reply:
        timings = reply.pop("timings")
        counts = {"cache_n", "prompt_n", "predicted_n"}
        rates = {f"{stage}_{metric}" for stage in ("prompt", "predicted")
                 for metric in ("ms", "per_token_ms", "per_second")}
        draft = {"draft_n", "draft_n_accepted"}
        required = counts | rates
        if (type(timings) is not dict or timings.keys() not in (required, required | draft)
                or not all(_integer(timings[k]) for k in counts | (draft & timings.keys()))
                or any(not (_integer(timings[k]) or type(timings[k]) is float and timings[k] >= 0)
                       for k in rates)
                or "draft_n" in timings and timings["draft_n_accepted"] > timings["draft_n"]):
            raise ProtocolError("Invalid llama.cpp timings.")
    usage = reply.get("usage")
    if type(usage) is dict and "prompt_tokens_details" in usage:
        details = usage.pop("prompt_tokens_details")
        _fields(details, ("cached_tokens",))
        if (not _integer(details["cached_tokens"]) or not _integer(usage.get("prompt_tokens"))
                or details["cached_tokens"] > usage["prompt_tokens"]):
            raise ProtocolError("Invalid cached token count.")


def parse_reply(body, *, response_mode="strict", llama_metrics=False):
    if response_mode not in RESPONSE_MODES:
        raise ProtocolError("Unknown response mode.")
    try:
        reply = json.loads(body.decode("utf-8"), object_pairs_hook=_unique,
                           parse_constant=_bad_constant, parse_float=_finite_float)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ProtocolError("Malformed chat response JSON.") from exc
    if llama_metrics:
        _remove_metrics(reply)
    _fields(reply, ("choices",), ("id", "object", "created", "model", "usage",
                                  "system_fingerprint", "service_tier"))
    if ("object" in reply and reply["object"] != "chat.completion"
            or "created" in reply and not _integer(reply["created"])
            or any(not _short_text(reply[k]) for k in ("id", "model") if k in reply)
            or any(reply[k] is not None and not _short_text(reply[k])
                   for k in ("service_tier", "system_fingerprint") if k in reply)):
        raise ProtocolError("Invalid chat response metadata.")
    choices = reply["choices"]
    if type(choices) is not list or len(choices) != 1:
        raise ProtocolError("Expected exactly one chat choice.")
    choice = choices[0]
    _fields(choice, ("message",), ("index", "finish_reason", "logprobs"))
    index = choice.get("index", 0)
    if (type(index) is not int or index != 0 or choice.get("finish_reason", "stop") != "stop"
            or choice.get("logprobs") is not None):
        raise ProtocolError("Incomplete or unsupported chat choice.")
    message = choice["message"]
    compatible = response_mode == "compatible"
    _fields(message, ("role", "content"), ("reasoning_content",) if compatible else ())
    if message.get("reasoning_content") is not None and type(message["reasoning_content"]) is not str:
        raise ProtocolError("Invalid reasoning_content field.")
    content = message["content"]
    if message["role"] != "assistant" or type(content) is not str or not content:
        raise ProtocolError("Expected one assistant message containing a JSON action.")
    if len(content.encode("utf-8")) > MAX_ACTION:
        raise ProtocolError("Assistant content exceeds the action byte limit.")
    if compatible:
        content = unwrap_content(content)
    usage = reply.get("usage")
    if usage is not None:
        _fields(usage, (), ("prompt_tokens", "completion_tokens", "total_tokens"))
        if any(not _integer(value) for value in usage.values()):
            raise ProtocolError("Invalid token usage counts.")
    return {"content": content, "reported_model": reply.get("model"), "reported_usage": usage or None}


def request(config):
    scheme, host, port = parse_endpoint(config["endpoint"])
    deadline = config["deadline"]
    _remaining(deadline)
    family, socktype, proto, _, address = resolve_loopback(host, port)
    context = ssl.create_default_context() if scheme == "https" else None
    body = json.dumps(config["payload"], allow_nan=False, separators=(",", ":")).encode("utf-8")
    conn = http.client.HTTPConnection(host, port)
    with socket.socket(family, socktype, proto) as sock:
        sock.settimeout(_remaining(deadline))
        sock.connect(address)
        sock.settimeout(_remaining(deadline))
        conn.sock = context.wrap_socket(sock, server_hostname=host) if context else sock
        try:
            conn.sock.settimeout(_remaining(deadline))
            conn.request("POST", CHAT_PATH, body, headers={"Content-Type": "application/json",
                         "Accept": "application/json", "Accept-Encoding": "identity"})
            res = conn.getresponse()
            if 300 <= res.status < 400:
                raise ProtocolError("HTTP redirect refused.")
            if res.status != 200:
                raise ProtocolError(f"HTTP status {res.status}.")
            if res.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ProtocolError("Unsupported response content encoding.")
            if (res.getheader("Content-Type") is not None
                    and (res.headers.get_content_type() != "application/json"
                         or res.headers.get_content_charset("utf-8").lower() != "utf-8")):
                raise ProtocolError("Expected a UTF-8 JSON response.")
            length = res.getheader("Content-Length")
            if length is not None:
                if not re.fullmatch(r"[0-9]{1,18}", length) or int(length) > MAX_BODY:
                    raise ProtocolError("Response body length exceeds the limit or is invalid.")
            raw = res.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY or (length is not None and int(length) != len(raw)):
                raise ProtocolError("Oversize or truncated response body.")
            result = parse_reply(raw, response_mode=config.get("response_mode", "strict"),
                                 llama_metrics=config.get("llama_metrics", False))
            result["response_bytes"] = len(raw)
            return result
        finally:
            conn.close()


def main():
    try:
        config = json.load(sys.stdin)
        result = {"reply": request(config)}
    except ProtocolError as exc:
        result = {"error": str(exc)}
    except TimeoutError:
        result = {"error": "HTTP request deadline reached."}
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        result = {"error": "HTTP connection or response failed."}
    sys.stdout.write(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
