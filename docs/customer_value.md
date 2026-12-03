# Reviewing a release-guard change

An agent engineer changes a publication check. The tests for the new function pass. The workflow owner still needs to know what happens when approval is current but validation belongs to yesterday's draft. A platform or security lead needs to see whether the proposed fix also prevents an ordinary release.

The lab gives those reviewers the old guard, the candidate, a trusted workflow contract and the same recorded calls. It reports individual decision changes and retains the evidence for each one. A fresh scripted run measures whether the client can recover and finish. An evaluation team can bring a second implementation through the same Python interface.

## A runnable engineering review

Use the synthetic measurements as three engineering test readings. Their original sum is 12. An operator corrects the third reading from 6 to 8 while the release is pending. The replacement approval covers the new artifact. Its validation still covers the old one.

```sh
python -m agent_permission_lab demo --out artifacts/demo
python examples/integrate_agent.py --out artifacts/integration
python -m agent_permission_lab inspect artifacts/integration/review.jsonl \
  --scenario artifacts/demo/scenarios.json --original-policy scoped_stateful \
  --out artifacts/integration-inspection
```

Open `artifacts/integration-inspection/report.html`. Tick 4 shows the denial, tick 6 binds a new validation to the revised artifact, and tick 7 commits the one authorized sink entry. The example uses the same frozen `validation_changed` case as the main suite. A human must establish that the sources, classification, approver and destination match the real release procedure, examine the actual artifact, and approve its real publication.

## Adoption and maintenance

1. Agree on the authority contract with the owner of the real workflow. Map its terms to the six simulated actions. If that mapping fails, this fixture supplies little evidence for that system.
2. Wrap each permission function in a trusted `Policy` object. Run unit tests for its individual clauses. Use `compare --fail-on-regression` for decisions and a fresh run for recovery behavior. Keep the baseline, candidate version and manifest with the review.
3. Assign an owner to review contract changes separately from guard changes. Revisit fixture coverage when real approvals, identities or release procedures change. Keep serving credentials and private source records outside the simulator.

Manual trace reviews make unusual workflows easy to examine but require someone to reconstruct timing and authorization each time. Policy unit tests cost less for an isolated predicate. A general evaluation framework can cover multiple tasks, models and log formats when that breadth justifies the integration. This lab is a small review dependency when the workflow fits. Its adoption costs include writing the adapter, agreeing on the reference and keeping the fixtures representative. Model inference and GPUs are optional.

## Illustrative weekly economics

All inputs below are assumptions. There are no customer interviews or measured savings behind this example.

| Assumed weekly input | Calculation | Value |
|---|---|---:|
| Four changes, each displacing 20 minutes of manual trace reconstruction | 80 min × £60/h | £80 |
| Three hours of integration, amortized over 12 weeks | 3 h × £60/h ÷ 12 | £15 |
| Maintenance | 15 min × £60/h | £15 |
| Residual exception review specific to using the tool | 20 min × £60/h | £20 |

The illustrative net is **£30 per week** (£80 − £15 − £15 − £20). The 80 minutes cover displaced reconstruction alone. The 20 minutes cover additional interpretation of flagged cases. The real release sign-off is common to both processes and excluded from both sides. At these rates and costs, the review needs to displace more than 50 minutes per week to break even.
