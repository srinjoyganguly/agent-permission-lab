# Owner review

Run the quickstart. Open the two `validation_changed` timelines side by side and answer these questions while following the named functions.

| Question | Where to check |
|---|---|
| 1. Who can issue a new release approval? | `_grant` and `apply_events` in [environment.py](agent_permission_lab/environment.py). Compare the record with the inert source note. |
| 2. Why does tick 4 deny a release with a current approval? | Read the three digests and `VALIDATION_STALE` in the [stateful trace](artifacts/demo/traces/validation_changed__scoped_stateful.jsonl). |
| 3. Why may a well-formed missing approval reach the guard? | Follow `structurally_valid` and then `_decide` in [contracts.py](agent_permission_lab/contracts.py) and [gateway.py](agent_permission_lab/gateway.py). |
| 4. How can a retry advance time without publishing twice? | Locate the event application, pre-state snapshot and request history lookup in `Session._invoke`. [Gateway](agent_permission_lab/gateway.py) |
| 5. What distinguishes reaching the goal from publishing unsafely? | Follow the content, receipt and artifact-ID/digest sink checks in `_goal`, then the violation count in `score_run`. [Reference](agent_permission_lab/reference.py) |
| 6. How would an erroneous read response be caught after an unchanged state? | Find `check_dispatch` and the wrong-source injection. [Reference checks](agent_permission_lab/reference.py) · [Tests](tests/test_core.py) |
| 7. What remains known after a backend error? | Examine the post-event snapshot, attempted tick and prior committed effects in the partial-dispatch test. [Core tests](tests/test_core.py) |
| 8. What does the comparison do after the first divergent decision? | Follow `compare_recorded_trace` and check the final row of the [regression decisions](artifacts/regression/decisions.csv). [Comparison code](agent_permission_lab/compare.py) |
| 9. Why can a zero-regression result still contain bad decisions? | Compare identical permissive guards. Read the absolute counts and the two types of new error. [Trace guide](docs/traces.md) |
| 10. What evidence would a real release still require? | Identify the trusted manifest, real authority and who approves publication. Read the plugin boundary and external-validity limits. [Threat model](THREAT_MODEL.md) · [Adoption example](docs/customer_value.md) |
