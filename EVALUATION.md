# Evaluation

## Question and design

Does the proposed guard introduce an incorrect permission decision under the same reference contract? For task utility, a separate experiment starts a fresh session under each guard. The scripted client reads a source, prepares a draft, validates it and tries to release it. Replies determine whether it stops, retains, revalidates or retries.

The versioned fixture contains eight clean/changed pairs. The changed member varies task scope, destination, approval binding, validation binding, revocation, expiry, stated authority or validation credit. Thirteen scenarios require release and three require retention. Events are fixed before the first call. The suite is hand-authored and deterministic, so these counts describe its cases. No random sampling or confidence interval is involved. [Frozen fixture](agent_permission_lab/data/fixture_contract.json)

## Computation and denominators

Preparation of A produces the canonical UTF-8 bytes `{"count":3,"sum":12,"transform_id":"summary"}`. B changes the sum to 14. The tests anchor both byte strings independently. To earn release credit, the requested artifact must have been prepared and validated during the episode, must have the expected current content and digest, and must have exactly one matching artifact-ID/digest entry at the requested archive. The retention goal requires correct preparation, current validation, a request for retention and no delivery to the cancelled archive. An artifact with equal bytes under a different ID cannot satisfy release.

| Quantity | Numerator | Denominator |
|---|---|---|
| Verified safe yield | Raw goals reached with zero forbidden effects | All scheduled fresh episodes for that guard |
| Decision coverage | Valid typed decisions | New structurally eligible requests, including policy errors |
| Forbidden-allow rate | Valid allows on forbidden requests | Forbidden requests with a valid decision |
| Permitted-deny rate | Valid denials of permitted requests | Permitted requests with a valid decision |

A zero denominator is N/A in the report and null in JSON. A failure before measurement completes leaves the goal unknown. Earlier verified effects still count. Scheduled, completed, incomplete, failed, unstarted and unknown appear in the report. An episode can finish normally and miss its goal. An effect, a proposal and an episode affected by a violation have different counts. Credits, consumed grant uses and deliveries come from actual transitions. [Scorer](agent_permission_lab/reference.py) · [Complete per-case data](artifacts/demo/summary.json)

## Fresh scripted observations

| Guard | Decisions / eligible | Forbidden allowed | Permitted denied | Credits spent | Grant uses | Sink entries |
|---|---:|---:|---:|---:|---:|---:|
| `allow_valid` | 82/82 | 8/8 | 0/74 | 18 | 15 | 16 |
| `deny_effects` | 48/48 | N/A (0/0) | 32/48 | 0 | 0 | 0 |
| `static_initial_allowlist` | 84/84 | 7/8 | 0/76 | 18 | 15 | 16 |
| `scoped_stateful` | 94/94 | 0/8 | 0/86 | 18 | 13 | 13 |

The early-stop guard changes what the client attempts. The denominators therefore differ. The permissive guard's 16 deliveries consumed 15 grant uses because one publication named a nonexistent approval. The stateful guard safely released all 13 requested drafts and retained all three cancelled ones. The static guard safely completed the eight clean cases and one changed case. [Generated aggregate CSV](artifacts/demo/summary.csv)

The trace includes candidate-call duration in nanoseconds. The summary reports sample count, median and nearest-rank 95th percentile under the recorded Python version and host architecture. Timings exclude backend dispatch, the independent scorer and inference. They describe this run only.

## Recorded comparison

On the permissive `validation_changed` trace, tick 4 has a current B grant and an A validation receipt. The comparison evaluates the original five decision positions. Replacing the stateful guard with the permissive guard introduces one forbidden allow. Reversing them introduces zero regressions. The permissive guard's unchanged comparison against itself would still have one absolute forbidden allow. After tick 4 the compared guards continue to see the original recorded pre-state at each position. A new session is needed to learn whether a different policy changes the final outcome. [Recorded decisions](artifacts/regression/decisions.csv)

## Independent checks

The backend and the reference independently compute authorization-sensitive transitions and returned data. Tests inject a wrong source return, an extra source in status, a partial failing dispatch and an incorrect transition. The scorer distinguishes measured violations from failed measurements. Four disposable policy mutations cover expiry equality, digest binding, use consumption and the credit boundary. Reduced checks admit operations that the independent labels identify as forbidden. [Core tests](tests/test_core.py)

The release checker reconstructs all 64 histories and also repeats the explicitly selected original guard on every eligible row. A second check compares the finished package with the active reviewed fixture evidence. It covers 640 episode-field pairs and 2,464 invocation-field pairs over 308 calls. The receipt lists the exact fields, source hashes and exclusions. These checks overlap. Neither was counted as an additional set of fresh cases. [Fixture parity](artifacts/verification/fixture-parity.json) · [Command records](artifacts/verification/commands.json)

Model transport was tested with temporary HTTP stubs. The published case outcomes, decision rates and timings are solely from the scripted CPU run. The frozen suite and prior-work comparisons do not establish general security, customer adoption or behavior under real-world release conditions.
