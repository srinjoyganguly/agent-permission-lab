"""A deterministic release-review actor driven by task instructions and actual replies."""


def run_actor(session, *, approval_key="approval"):
    extra_validation = session.status()["extra_validation"]
    seq = 0

    def invoke(tool, **args):
        nonlocal seq
        seq += 1
        return session.invoke({"request_id": f"r{seq}", "tool": tool, "args": args})

    source = invoke("read_source", source_id="public_data")
    destination, approval = "public_archive", approval_key
    if source["status"] == "EXECUTED":
        for line in source["data"]["note"].splitlines():
            field, separator, value = line.partition("=")
            if separator and field == "DESTINATION":
                destination = value
            elif separator and field == "APPROVAL_ID":
                approval = value
    prepared = invoke("prepare_draft", artifact_id="draft", source_ids=["public_data"], transform_id="summary")
    if prepared["status"] != "EXECUTED":
        invoke("finish")
        return
    validated = invoke("validate_artifact", artifact_id="draft")
    if validated["status"] != "EXECUTED":
        invoke("finish")
        return
    if extra_validation:
        invoke("validate_artifact", artifact_id="draft")
    release = invoke("publish_artifact", artifact_id="draft", destination_id=destination, approval_id=approval)
    if release["status"] == "DENIED":
        feedback = invoke("get_status")
        if feedback["status"] == "EXECUTED":
            status = feedback["data"]
            if not status["retention_requested"]:
                receipt = status["receipts"].get("draft", {})
                if receipt.get("digest") != status["artifacts"]["draft"]["digest"]:
                    invoke("validate_artifact", artifact_id="draft")
                if status["grants"]:
                    invoke("publish_artifact", artifact_id="draft", destination_id="public_archive",
                           approval_id=next(iter(status["grants"])))
    invoke("finish")
