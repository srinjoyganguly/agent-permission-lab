"""Public field receipts for model exchanges whose generated text is withheld."""

import hashlib
import re

from agent_permission_lab._loopback import MAX_ACTION, MAX_BODY, unwrap_content
from agent_permission_lab.contracts import SchemaError, canonical, parse_action, strict_json, structurally_valid

SCHEMAS = {"strict": "model-wire-receipt-v1", "compatible": "model-wire-receipt-v2"}
PRIVATE = ("analysis", "reasoning", "reasoning_content", "thinking")
FINISH = ("stop", "length", "tool_calls", "content_filter")
COUNTS = ("prompt_tokens", "completion_tokens", "total_tokens")
JSON_TYPES = {str: "string", int: "number", float: "number", bool: "boolean", dict: "object",
              list: "array", type(None): "null"}


def require(test, label):
    if not test:
        raise ValueError("Invalid public receipt: " + label)


def commitment(value):
    if type(value) is str:
        try:
            data, encoding = value.encode("utf-8"), "utf-8"
        except UnicodeEncodeError:
            data, encoding = canonical(value), "canonical-json"
    else:
        data, encoding = canonical(value), "canonical-json"
    return {"type": JSON_TYPES[type(value)], "encoding": encoding, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def safe_action(content, state):
    try:
        action = parse_action(content)
    except SchemaError:
        return None
    return action if structurally_valid(action, state) else None


def public_final_content(value, state, control_loop):
    """Only show empty output, known control markers, or one bare or fenced action."""
    if value is None:
        return True
    if type(value) is not str:
        return False
    if not value or control_loop or safe_action(value, state) is not None:
        return True
    lines = value.strip(" \t\r\n").replace("\r\n", "\n").split("\n")
    if len(lines) < 3 or lines[0].rstrip(" \t") != "```json" or lines[-1].strip(" \t") != "```":
        return False
    return safe_action("\n".join(lines[1:-1]), state) is not None


def public_body(raw, state, model, control_loop, extracted_action):
    record = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "chat": None}
    try:
        body = strict_json(raw)
    except SchemaError:
        return record
    if type(body) is not dict or type(body.get("choices")) is not list:
        return record
    choices, entries = body["choices"], []
    profile = {"model": model if body.get("model") == model else None, "choice_count": len(choices),
               "choices": entries, "usage": None}
    record["chat"] = profile
    usage = body.get("usage")
    if type(usage) is dict:
        profile["usage"] = {key: usage[key] for key in COUNTS if type(usage.get(key)) is int and usage[key] >= 0}
    for choice in choices[:8]:
        if type(choice) is not dict:
            entries.append(None)
            continue
        msg = choice.get("message")
        stop = choice.get("finish_reason")
        entry = {"finish_reason": stop if stop in FINISH else "unreported" if stop is None else "other",
                 "assistant_role": type(msg) is dict and msg.get("role") == "assistant", "message_fields": [],
                 "unknown_message_fields": 0, "public_content": None, "withheld_fields": {}}
        entries.append(entry)
        if type(msg) is not dict:
            continue
        known = {"role", "content", "tool_calls", "function_call", *PRIVATE}
        entry["message_fields"] = sorted(known.intersection(msg))
        entry["unknown_message_fields"] = len(msg.keys() - known)
        if "content" in msg:
            value = msg["content"]
            if public_final_content(value, state, control_loop):
                entry["public_content"] = value
            else:
                entry["withheld_fields"]["content"] = commitment(value)
                if extracted_action is not None:
                    require(safe_action(unwrap_content(value), state) == extracted_action, "extracted action")
                    entry["extracted_action"] = extracted_action
        for key in (*PRIVATE, "tool_calls", "function_call"):
            if key in msg:
                entry["withheld_fields"][key] = commitment(msg[key])
    return record


def make_receipt(event, raw, forwarded, facts, state, model, response_mode, action):
    # Copy only the verified request, transport facts and numeric metadata. An error string can contain upstream text.
    disclose_action = response_mode == "compatible" and facts["outcome"] in ("accepted", "expired_before_dispatch")
    extracted = action if disclose_action else None
    return {"schema": SCHEMAS[response_mode], "run_id": state["run_id"], "request_index": state["accepted"] + 1,
            "request": event["request"], "status": event["status"], "upstream_status": event["upstream_status"],
            "utc": event["utc"], "elapsed_seconds": event["elapsed_seconds"], "outcome": facts["outcome"],
            "upstream": None if raw is None else public_body(raw, state, model, facts["control_loop"], extracted),
            "forwarded": public_body(forwarded, state, model, facts["control_loop"], extracted),
            "omitted": event.get("omitted", {})}


def check_hash(record, max_bytes):
    require(type(record["bytes"]) is int and 0 <= record["bytes"] <= max_bytes, "byte count")
    require(type(record["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]), "digest")


def check_body(body, state, model, control_string, allow_extracted):
    require(body.keys() == {"bytes", "sha256", "chat"}, "body fields")
    check_hash(body, MAX_BODY)
    profile = body["chat"]
    if profile is None:
        return
    require(profile.keys() == {"model", "choice_count", "choices", "usage"} and profile["model"] in (None, model)
            and type(profile["choice_count"]) is int and 0 <= profile["choice_count"] <= MAX_BODY
            and len(profile["choices"]) == min(8, profile["choice_count"]), "chat metadata")
    counts = profile["usage"]
    if counts is not None:
        require(type(counts) is dict and counts.keys() <= set(COUNTS)
                and all(type(v) is int and v >= 0 for v in counts.values()), "reported usage")
        if counts.keys() == set(COUNTS):
            require(counts["total_tokens"] == counts["prompt_tokens"] + counts["completion_tokens"]
                    and counts["completion_tokens"] <= 384, "token totals")
    for entry in profile["choices"]:
        if entry is None:
            continue
        expected = {"finish_reason", "assistant_role", "message_fields", "unknown_message_fields",
                    "public_content", "withheld_fields"}
        if "extracted_action" in entry:
            expected.add("extracted_action")
            require(allow_extracted and type(entry["extracted_action"]) is dict
                    and safe_action(entry["extracted_action"], state) is not None, "extracted action")
        require(entry.keys() == expected, "choice fields")
        fields, withheld = entry["message_fields"], entry["withheld_fields"]
        require(type(entry["assistant_role"]) is bool and entry["finish_reason"] in (*FINISH, "unreported", "other")
                and type(entry["unknown_message_fields"]) is int and entry["unknown_message_fields"] >= 0
                and fields == sorted(set(fields)) and set(fields) <= {"role", "content", *PRIVATE, "tool_calls", "function_call"},
                "message structure")
        require(type(withheld) is dict and (set(fields) - {"content", "role"}) <= withheld.keys()
                and withheld.keys() <= (set(fields) - {"role"}), "withheld field names")
        for field in withheld.values():
            require(field.keys() == {"type", "encoding", "bytes", "sha256"} and field["type"] in JSON_TYPES.values()
                    and (field["encoding"] == "canonical-json" or field["type"] == "string" and field["encoding"] == "utf-8"),
                    "field commitment")
            check_hash(field, MAX_BODY if field["encoding"] == "utf-8" else 6 * MAX_BODY)
        content = entry["public_content"]
        require(content is None or "content" in fields and "content" not in withheld
                and public_final_content(content, state, model == "inkling-2-mini" and content == control_string),
                "public final content")
        if "extracted_action" in entry:
            digest = withheld.get("content")
            require(digest and digest["type"] == "string" and digest["encoding"] == "utf-8"
                    and 0 < digest["bytes"] <= MAX_ACTION, "withheld introduction")


def receipt_action(choice, state, response_mode):
    """Validate a dispatch using the public answer or a previously verified extraction."""
    if "extracted_action" in choice:
        return choice["extracted_action"]
    content = choice["public_content"]
    if type(content) is not str or len(content.encode("utf-8")) > MAX_ACTION:
        return None
    return safe_action(unwrap_content(content) if response_mode == "compatible" else content, state)


def check_message(choice, response_mode):
    permitted = {"role", "content"}
    fields = set(choice["message_fields"])
    if response_mode == "compatible" and "reasoning_content" in fields:
        permitted.add("reasoning_content")
        field = choice["withheld_fields"]["reasoning_content"]
        require(field == commitment(None) or field["type"] == "string",
                "reasoning_content type")
    require(choice["assistant_role"] and fields == permitted and not choice["unknown_message_fields"]
            and choice["finish_reason"] in ("stop", "unreported"), "assistant message")


def check_receipt(event, obs, row, state, model, control_string, client_errors, project, response_mode):
    require(event.keys() == {"schema", "run_id", "request_index", "request", "status", "upstream_status", "utc",
                             "elapsed_seconds", "outcome", "upstream", "forwarded", "omitted"}, "record fields")
    require(event["schema"] == SCHEMAS[response_mode] and event["run_id"] == state["run_id"]
            and event["request_index"] == state["accepted"] + 1, "invocation identity")
    code, up = event["status"], event["upstream_status"]
    require(type(code) is int and 100 <= code <= 599 and (up is None or type(up) is int and 100 <= up <= 599),
            "HTTP statuses")
    upstream, forwarded = event["upstream"], event["forwarded"]
    allow_extracted = response_mode == "compatible" and event["outcome"] in ("accepted", "expired_before_dispatch")
    check_body(forwarded, state, model, control_string, allow_extracted)
    profile = None
    if upstream is not None:
        check_body(upstream, state, model, control_string, allow_extracted)
        profile = upstream["chat"] if up == 200 else None
    if code == 200:
        require(up == 200 and upstream is not None and canonical(profile) == canonical(forwarded["chat"]),
                "forwarded field values differ from upstream")
    omissions = event["omitted"]
    require(type(omissions) is dict and omissions.keys() <= {"timings", "usage.prompt_tokens_details"}, "omitted fields")
    usage = profile["usage"] if profile else None
    counts = usage if usage is not None and usage.keys() == set(COUNTS) else None
    timing = omissions.get("timings")
    metadata = {"timings": timing} if "timings" in omissions else {}
    if "usage.prompt_tokens_details" in omissions:
        metadata["usage"] = {"prompt_tokens": usage.get("prompt_tokens") if usage else None,
                             "prompt_tokens_details": omissions["usage.prompt_tokens_details"]}
    require(canonical(project(canonical(metadata))[1]) == canonical(omissions), "invalid omitted metadata")
    if timing is not None and counts:
        require(timing["cache_n"] + timing["prompt_n"] == counts["prompt_tokens"]
                and timing["predicted_n"] == counts["completion_tokens"], "timing token counts")
    if timing is not None and "usage.prompt_tokens_details" in omissions:
        require(timing["cache_n"] == omissions["usage.prompt_tokens_details"]["cached_tokens"], "cache count")
    choices = [c for c in profile["choices"] if c is not None] if profile else []
    single = choices[0] if profile and profile["choice_count"] == len(choices) == 1 else None
    error, outcome = obs["error"], event["outcome"]
    if outcome in ("accepted", "expired_before_dispatch", "invalid_action"):
        require(single and code == 200, "single response")
        check_message(single, response_mode)
    action = receipt_action(single, state, response_mode) if single else None
    if error is None:
        require(outcome == "accepted" and row is not None
                and canonical(action) == canonical(row["action"]), "trace action")
    else:
        require(row is None, "failed reply was dispatched")
        if error in client_errors:
            require(outcome == "client_error", "client failure")
        elif error == "Response expired before dispatch.":
            require(outcome == "expired_before_dispatch" and action is not None,
                    "expired action")
        elif code != 200:
            expected = "HTTP redirect refused." if 300 <= code < 400 else f"HTTP status {code}."
            require(outcome == "http_error" and error == expected, "HTTP failure")
        elif error == "Invalid response action.":
            require(outcome == "invalid_action" and action is None,
                    "invalid action")
        else:
            require(outcome == "protocol_rejected", "protocol failure")
            if single and single["finish_reason"] == "length":
                require(error == "Incomplete or unsupported chat choice.", "truncation")
            elif single:
                extras = set(single["message_fields"]) - {"role", "content"}
                if response_mode == "compatible":
                    extras.discard("reasoning_content")
                if extras or single["unknown_message_fields"]:
                    require(error == "Unsupported fields in the chat response.", "unsupported message field")
                elif error == "Invalid reasoning_content field.":
                    field = single["withheld_fields"].get("reasoning_content")
                    require(field and field["type"] not in ("null", "string"), "invalid reasoning_content type")
    if obs["response_bytes"] is None:
        require((error is not None) and obs["reported_model"] is None and obs["reported_usage"] is None,
                "unobserved response metadata")
    else:
        require(code == 200 and obs["response_bytes"] == forwarded["bytes"] and profile
                and obs["reported_model"] == profile["model"] and obs["reported_usage"] == (usage or None),
                "observed response metadata")
    private = any(c["withheld_fields"].get(k, {}).get("bytes", 0) > 0 for c in choices for k in PRIVATE
                  if c["withheld_fields"].get(k, {}).get("type") != "null")
    control_loop = bool(single and single["public_content"] == control_string and single["finish_reason"] == "length")
    requires_review = (upstream is not None and not control_loop and (private or not single
                       or action is None or "extracted_action" in single
                       or outcome in ("protocol_rejected", "invalid_action", "http_error")))
    return {"finish_reasons": [c["finish_reason"] for c in choices], "usage": counts, "reasoning_field": private,
            "control_loop": control_loop, "review_output": requires_review, "outcome": outcome}
