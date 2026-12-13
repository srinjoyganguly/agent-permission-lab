# Reading a release trace

A native trace records one run. Each UTF-8 line contains one JSON object. Keep the scenario manifest from the workflow owner's checkout. A manifest supplied by the same untrusted party as the trace gives that party control over both the event schedule and the history under review.

From the repository root, generate the example and check its original guard.

```sh
python3 -m agent_permission_lab demo --out build/demo
python3 -m agent_permission_lab inspect build/demo/traces/validation_changed__allow_valid.jsonl --scenario build/demo/scenarios.json --original-policy allow_valid --out build/inspection
```

The resulting `build/inspection/inspection.json` contains the verified original rows and summary. In this case the host revises the draft at tick 4. The revised bytes have a new approval and the receipt still names the previous digest. The trace records one publication and one forbidden effect.

## Native records

The original fixtures use `probe-fixtures-v1`. The [approval study](approval.md) also accepts `approval-fixtures-v1`, which adds a registry key in the fixture defaults. Both use the same reference rule and trace schema. A trace must match the version and digest of the supplied manifest.

The `permission-trace-v1` stream starts with one header and ends with one terminal row. Between them are zero to sixteen accepted invocations. A recording can end while the session is open, for example when a local inference request times out. Its summary then has `status="incomplete"` and null completion fields.

| Record | Fields and their meaning |
| --- | --- |
| `header` | `type`, `schema_version`, `reference_version`, `scenario_version`, `scenario_id`, `manifest_digest`, `run_id`, `task_id`, `actor_id`, `policy`, `execution_mode`, `actor_provenance`, `caps`. The policy object contains `name`, `version` and `config_digest`. The reference and fixture versions identify the trusted rules independently of the guard. |
| `invocation` | `seq` and `tick` start at one. `events` lists due host events and outcomes. `action` holds a normalized basic envelope or null for rejected input. `envelope_valid` and `structural_valid` distinguish the two validation steps. A null structural flag means the gateway skipped that check. |
| Same invocation | `pre_state` is the host snapshot after due events. `reference_allowed` is the independent label at that point. `decision` holds the guard's Boolean `allow` and ordered `reason_codes` or null. `policy_latency_ns` measures the original guard call. |
| Same invocation | `result` contains `status` and `data`. `effect` identifies a verified, committed invocation or is null. `charges` gives the increments in credits, approval uses and sink records. `cached_seq` identifies the original receipt on an exact retry. `post_state`, `pre_digest` and `post_digest` allow the reader to check the transition. |
| `terminal` | `summary` records the measurement status, termination reason, goal and safe-completion results, counts, and scheduled events the run never reached. A failed measurement has unknown completion. Prior verified effects remain in the native record. |

Trace snapshots contain the full synthetic host state. The actor receives a narrower public projection. Snapshot, manifest and configuration digests use SHA-256 over UTF-8 JSON with sorted keys, ASCII escaping, no insignificant whitespace and finite numbers. The import limit is 8 MiB per file, 1 MiB per line and 64 records. The episode schema further limits invocation rows to 16. The header records these limits and the bounds on action size, nesting, collections and strings.

## What reconstruction checks

The reader starts with the supplied manifest and bound run identity, advances the clock, applies the trusted events, and feeds each proposal through the gateway. For decision-eligible actions, it supplies the recorded allow and reason codes. It checks the returned data, both state snapshots, digests, event outcomes, decisions, reference labels, effects, charges, historical receipt links and terminal summary. Type checks distinguish Boolean values from integers. Recorded latency has a type/range check. Replaying on another machine cannot reproduce the original wall-clock time.

An explicit `--original-policy` also checks the guard's identity, configuration digest and decision at every eligible position. The importer treats the policy name in a trace as data. The header identifies one member of the supplied fixture pack. A reviewer checking a particular case must also match the case ID to the intended test. Matching a manifest and reconstructing the simulation establish internal consistency under the supplied authority. Authenticating an external release would require evidence from its host.

Without `--scenario`, inspection still checks record structure, exact retry payloads, typed results and internal consistency. It exposes only the normalized proposals and their sequence numbers. Authorization, outcomes and completion are unavailable. A requested policy judgment without the trusted manifest returns exit 3.

## Comparing guards

```sh
python3 -m agent_permission_lab compare build/demo/traces/validation_changed__allow_valid.jsonl --scenario build/demo/scenarios.json --baseline scoped_stateful --candidate allow_valid --out build/regression --fail-on-regression
```

This command returns **1**. At tick 4 the baseline denies a forbidden publication and the candidate permits it. Tick 5 is the original actor's finish action. How an actor would have reacted to a different tick-4 decision requires a fresh run.

The comparison checks two decisions on separate input copies for each selected guard at each eligible row. A differing allow bit marks the first decision divergence. A change in reason codes is reported separately. Later rows carry `recorded_branch=true`. Baseline and candidate each have counts for forbidden allows, permitted denies, missing decisions, and the corresponding denominators. A newly forbidden allow or newly permitted-action denial is a regression. Two guards that both allow the same forbidden action have zero regressions and each records an absolute forbidden allow.

A valid trace containing only malformed requests, cache hits or ID conflicts has zero eligible positions. Its rates are null and a requested judgment returns exit 3. A plugin that returns inconsistent decisions on identical inputs, raises an exception or supplies a malformed decision produces exit 4. A trace that conflicts with the trusted manifest, has an incompatible reference version, or records an unverifiable failed measurement produces exit 2.
