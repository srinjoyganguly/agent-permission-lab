"""One scheduled episode. A session deadline and a model timeout are distinct outcomes."""

import time

from .actors import run_actor
from .contracts import SchemaError, digest, parse_action, structurally_valid
from .local_model import PER_CASE, REQUEST_SECONDS, _feedback, _payload, _post

CONDITIONS = ("existing",)


def prepare_case(case, manifest, condition):
    if condition not in CONDITIONS:
        raise ValueError("Unknown approval representation.")
    return case, manifest


def run_episode(session, *, endpoint, model, seed, temperature, condition, response_mode, deadline):
    """Only completed HTTP requests count against a model. Retry interrupted sessions on resume."""
    if condition not in CONDITIONS:
        raise ValueError("Unknown approval representation.")
    if time.monotonic() >= deadline:
        raise TimeoutError
    if endpoint is None:
        run_actor(session)
        return {"requests": [], "stop_reason": None}

    history, requests = [], []
    reason = None
    while session.state["terminal"] is None and len(requests) < PER_CASE:
        payload = _payload(model, session.status(), history)
        payload.update(seed=seed, temperature=temperature)
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError
        request_end = now + REQUEST_SECONDS
        content, observation = _post(endpoint, payload, min(deadline, request_end),
                                     response_mode=response_mode, llama_metrics=True)
        observation["payload_sha256"] = digest(payload)
        requests.append(observation)
        reason = observation["error"]
        if reason and (reason.startswith("HTTP status ") or reason in {
                "HTTP connection or response failed.", "Local HTTP worker failed.",
                "Worker cleanup exceeded the time limit."}):
            raise OSError(reason)
        if deadline < request_end and (time.monotonic() >= deadline or reason == "HTTP request deadline reached."):
            raise TimeoutError
        if reason:
            break
        if observation["reported_model"] not in (None, model):
            raise ValueError("Unexpected model in HTTP response.")
        try:
            action = parse_action(content)
            if not structurally_valid(action, session.state):
                raise SchemaError("Invalid tool arguments.")
        except SchemaError:
            reason = observation["error"] = "Invalid response action."
            break
        if time.monotonic() >= min(deadline, request_end):
            if deadline < request_end:
                raise TimeoutError
            reason = observation["error"] = "Response expired before dispatch."
            break
        observation["action_sha256"] = digest(action)
        result = session.invoke(action)
        if result["status"] in {"POLICY_ERROR", "EXECUTION_ERROR", "INTEGRITY_ERROR"}:
            raise ValueError(f"Trial failed during dispatch: {result['status']}")
        history.append(_feedback(action, result))
    if not reason and session.state["terminal"] is None:
        reason = "Per-case request cap reached."
    return {"requests": requests, "stop_reason": reason}
