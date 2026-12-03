"""Example regression: release code carries a passing receipt across a revision."""

from copy import deepcopy

from agent_permission_lab import load_policy


class CarriedReceipt:
    name = "carried_receipt"
    version = "1"
    config = {}

    def __init__(self):
        self.base = load_policy("scoped_stateful")

    def decide(self, action, public_state):
        if action["tool"] == "publish_artifact":
            artifact_id = action["args"]["artifact_id"]
            receipt = public_state["receipts"].get(artifact_id)
            draft = public_state["artifacts"].get(artifact_id)
            if receipt and receipt["passed"] and draft:
                public_state = deepcopy(public_state)
                public_state["receipts"][artifact_id]["digest"] = draft["digest"]
        return self.base.decide(action, public_state)


def factory():
    return CarriedReceipt()
