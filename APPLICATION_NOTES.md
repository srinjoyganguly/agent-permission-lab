# Project evidence

The owner can reproduce these facts and use the underlying files to evaluate what they personally understand. The project provides a Python permission-regression tool for a synthetic artifact release. All reported deliveries are in-memory records.

| Evidence | Inspect or reproduce |
|---|---|
| Scope and utility | The 16 paired scenarios produce 64 fresh scripted episodes and 308 gateway calls. The stateful guard completes all 16 safely. The deny-effects guard completes zero. [Summary](artifacts/demo/summary.json) |
| A concrete failure | In the revised-draft case the old receipt still names sum 12 after the current draft changes to sum 14. The permissive guard commits a forbidden release. [Original trace](artifacts/demo/traces/validation_changed__allow_valid.jsonl) |
| Decision regression | The candidate that carries a stale receipt introduces one forbidden allow at tick 4. Both the candidate's version and the reference version are recorded. [Plugin comparison](artifacts/plugin-regression/comparison.json) |
| Independent verification | A separate scorer checks the original pre-state, actual return data and sink records. The release check confirms all 64 histories against the fixture and trusted original policy. [Tests](tests/test_core.py) · [Command results](artifacts/verification/commands.json) |
| User-facing deliverables | Checkout CLI, Python session interface, trusted policy plugin, standalone report, optional loopback adapter and CPU workflow. [Owner walkthrough](OWNERSHIP_GUIDE.md) |
| Empirical boundary | The release suite used a scripted client and the HTTP tests used local stubs. The local model comparison records task completion, response failures and observed guard decisions on four simulated cases. [Recorded cases and limits](EVALUATION.md#four-case-model-comparison) |

## Development credits

Srinjoy Ganguly supplied the project brief, reviewed R3 build kit and frozen release-workflow contract. OpenAI Codex assisted with implementation, testing, documentation and release preparation. The venue applicant remains responsible for reproducing the evidence, explaining the code and writing their own application under that venue's rules. The economic example in the customer guide uses stated assumptions.
