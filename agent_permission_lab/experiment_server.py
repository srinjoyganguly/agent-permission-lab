"""One foreground llama-server per experiment session, started only by explicit opt-in."""

import hashlib
import http.client
import re
import socket
import subprocess
import time
from contextlib import contextmanager

from ._loopback import parse_endpoint
from .contracts import strict_json

# Fixed endpoint, weights and identity flags cannot be overridden by a profile.
_OPTIONS = {
    "--device", "--fit", "--threads", "--gpu-layers", "--n-cpu-moe", "--load-mode", "--lazy-mode",
    "-ot", "--batch-size", "--ubatch-size", "--threads-batch", "--cache-ram",
    "--reasoning", "--reasoning-effort", "--chat-template-kwargs", "--json-schema",
}


def _sha(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value)


def _file(entry, suffix):
    return (type(entry) is dict and entry.keys() == {"name", "sha256"}
            and type(entry["name"]) is str and entry["name"].endswith(suffix)
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}", entry["name"])
            and _sha(entry["sha256"]))


def validate_server(config):
    scheme, host, _ = parse_endpoint(config["endpoint"])
    if (scheme, host) != ("http", "127.0.0.1") or config["model"].startswith("-"):
        raise ValueError("Managed servers require http://127.0.0.1 and a plain model alias.")
    profile = config["server"]
    if (type(profile) is not dict or not {"sha256", "weights"} <= profile.keys()
            or profile.keys() - {"sha256", "weights", "template", "options"}
            or not _sha(profile["sha256"])):
        raise ValueError("Provide the server SHA-256 and weight checksums.")
    weights = profile["weights"]
    if (type(weights) is not list or not 1 <= len(weights) <= 128
            or not all(_file(w, ".gguf") for w in weights)):
        raise ValueError("Expected a list of GGUF files with lowercase SHA-256 digests.")
    names = [w["name"] for w in weights]
    # llama.cpp opens siblings automatically. Verify *all* of them before loading shard one.
    first = re.fullmatch(r"(.+)-\d{5}-of-(\d{5})\.gguf", names[0])
    if first:
        count = int(first[2])
        if count != len(names) or names != [f"{first[1]}-{i+1:05d}-of-{count:05d}.gguf" for i in range(count)]:
            raise ValueError("List every model shard in order.")
    elif len(names) != 1:
        raise ValueError("Expected one model file or a complete GGUF shard set.")
    if "template" in profile and not _file(profile["template"], ".jinja"):
        raise ValueError("Expected a pinned Jinja template.")
    options = profile.get("options", {})
    if (type(options) is not dict or options.keys() - _OPTIONS
            or any(type(value) is not str or not value or value.startswith("-") or "\x00" in value
                   for value in options.values())):
        raise ValueError("Unsupported llama-server options.")


def _checked(path, expected, deadline):
    if not path.is_file():
        raise ValueError(f"Missing regular file: {path.name}")
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 << 20):
            if time.monotonic() >= deadline:
                raise TimeoutError("Session ended during checksum verification.")
            checksum.update(chunk)
    if checksum.hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path.name}")
    return str(path)


def _ready(host, port, model, timeout):
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", "/v1/models")
        response = conn.getresponse()
        if response.status != 200:
            return False
        body = strict_json(response.read(1 << 20))
        data = body.get("data") if isinstance(body, dict) else None
        if (type(data) is not list or len(data) != 1 or type(data[0]) is not dict
                or data[0].get("id") != model):
            raise ValueError("Managed server did not report the configured alias.")
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


@contextmanager
def managed_server(config, binary, weights_dir, deadline):
    """Own only the process started here. External endpoints are never stopped."""
    if "server" not in config:
        if binary is not None or weights_dir is not None:
            raise ValueError("Server paths require a managed server profile.")
        yield None
        return
    if binary is None or weights_dir is None:
        raise ValueError("Pass --server-bin and --weights-dir to opt into managed inference.")
    profile = config["server"]
    _, host, port = parse_endpoint(config["endpoint"])
    executable = _checked(binary.resolve(), profile["sha256"], deadline)
    files = [_checked(weights_dir / entry["name"], entry["sha256"], deadline)
             for entry in profile["weights"]]
    command = [executable, "--model", files[0], "--alias", config["model"],
               "--host", host, "--port", str(port), "--ctx-size", "8192",
               "--parallel", "1", "--flash-attn", "on", "--no-mmproj", "--no-ui",
               "--jinja", "--sleep-idle-seconds", "60"]
    if "template" in profile:
        template = profile["template"]
        command += ["--chat-template-file", _checked(weights_dir / template["name"], template["sha256"], deadline)]
    for option, value in sorted(profile.get("options", {}).items()):
        command.extend([option, value])
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))  # refuse an already occupied endpoint
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             start_new_session=True)
    try:
        startup = min(deadline, time.monotonic() + 180)
        while (remaining := startup - time.monotonic()) > 0:
            if child.poll() is not None:
                raise OSError("Managed server exited during startup.")
            if _ready(host, port, config["model"], min(1, remaining)):
                yield child
                return
            time.sleep(min(0.1, remaining))
        raise OSError("Managed server did not become ready in time.")
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
