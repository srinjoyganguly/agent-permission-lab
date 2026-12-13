# Release verification

The scripted CPU release is reproducible from the checkout. The checked-in demonstration was generated under CPython 3.11.15 on Linux x86_64 (WSL2). Its actor completed 64 scheduled episodes and submitted 308 accepted requests. All 64 original histories reconstructed from the separately supplied fixture manifest with their explicitly selected original guards.

## Expanded checks

The [CPU workflow](.github/workflows/cpu.yml) replays the published model reports,
reconstructs 800 scripted [benchmark](docs/benchmark.md) episodes and runs the
[three-key control](docs/approval.md) across a restart. The [framework workflow](.github/workflows/aisi.yml)
runs Inspect and both ControlArena modes and compares the resulting counts.
The [SQLite tests](docs/durable.md) also exercise writer contention and process failure.
The commands below reproduce the original demonstration in a separate directory.

## Reproduce the release

Run at the repository root with Python 3.11 or newer. The HTTP transport tests need an ephemeral loopback listener. The demo and recorded comparisons run offline.

```sh
python -m unittest discover -s tests -v
python scripts/check_release.py --out build/original
```

The release checker runs each CLI from a new process, checks the exit, writes the report and both directions of comparison, executes the external Python client and compares the JSON and CSV. Candidate timing samples will change on a new run. The command ledger retains stdout, stderr and the expected and observed exit for each command. [Release commands](artifacts/verification/commands.json)

| Check | Observed result |
|---|---|
| Original release tests | 65 tests passed on CPython 3.11.15 and 3.12.3. [3.11 log](artifacts/verification/tests-python311.txt) · [3.12 log](artifacts/verification/tests-python312.txt) |
| Published model runs | The response-handling checkout passed 81 tests locally. The CPU workflow runs the suite and replays the original model runs and response experiments on Python 3.11 and 3.12. Each replay must reproduce its recorded verification report byte for byte. [Workflow](.github/workflows/cpu.yml) · [Model comparison](EVALUATION.md#response-handling-experiments) |
| Native round-trip | All 64 histories and all 308 decisions reconstructed. Input/schema/reference errors use exit 2. Missing authority or zero opportunities for a requested judgment uses exit 3. Plugin errors use exit 4. |
| Stale receipt | The permissive-to-stateful comparison exits 0. The reverse exits 1 at tick 4. The faulty example plugin also exits 1 against the stateful baseline. [Negative check](artifacts/regression/comparison.json) |
| Original fixture | Active R3 fixture file SHA-256 `6902d214b6572be390d2783ac35641746adac534fb060008607f1314f0c7b2f9`. Canonical manifest digest `ed6873f85219347f17fe790e042d02cde63b1f6ced8c90d89b877940b9211282`. |
| Independent fixture parity | Zero discrepancies in 640 episode-field and 2,464 invocation-field comparisons. The kit's four feasibility scripts also exited 0 in a temporary directory. [Parity receipt and reproduction command](artifacts/verification/fixture-parity.json) · [Feasibility runner output](artifacts/verification/reviewed-probe.json) |
| Browser | Headless Chrome 158.0.8127.91 rendered the initial table, all three case filters, a changed timeline, the recorded regression and the 390-pixel layout. The hostile note displayed as text and created no image or executable script. [Browser observations](artifacts/verification/browser.json) · [Desktop](artifacts/verification/report-desktop.png) · [Mobile](artifacts/verification/report-mobile.png) · [Timeline](artifacts/verification/report-timeline.png) · [Comparison](artifacts/verification/report-comparison.png) |
| Optional transport | Tests exercise the public CLI, loopback HTTP, IPv4/IPv6, limits, proxy isolation and failed or unstarted cases. The 6 December model runs distinguish rejected responses from actions the guard received. [Runs and replay results](EVALUATION.md#four-case-model-comparison) |

## Contract audit

The reviewed Word brief and active ZIP fixture specify one simulated workflow and eight paired groups. The original archive passed its CRC check and all 109 recorded sizes and SHA-256 values matched. The project includes the active fixture bytes and compact verification outputs. Historical review snapshots, private inputs and the build prompt stay outside the release.

The audit followed stale validation, request-ID retries, the tick at expiry, grant consumption, validation credit charges, rollback after partial dispatch, wrong-source returns and recorded-branch comparison through the code and tests. It also checked terminal records, incomplete traces and field types without trusted authority. The original ID/digest and scope semantics were preserved. The transaction stages the proposed effect and commits it after the independent check. An integrity error therefore retains the last verified state plus the attempted tick and due host events.

The mobile audit initially expected the entire 390-pixel viewport to be usable for content. Chrome reserves 15 pixels for its vertical scrollbar. The corrected check compared the document width with the actual 375-pixel content width and confirmed that horizontal scrolling stays within the table. The report includes static outcome tables, keyboard-operable filters and escaped text, plus exact counts in JSON and CSV.

## Verified checkout and Git identity

The clean-clone audit ran against commit `41da73f45e3f3bc14d6307c6ad6467063b6c93b7` on `main`. Git records the project owner's existing public identity as `srinjoyganguly <35863175+srinjoyganguly@users.noreply.github.com>`. The published repository is [srinjoyganguly/agent-permission-lab](https://github.com/srinjoyganguly/agent-permission-lab).

The audit cloned a separate Git object database, checked the initial worktree, ran both test suites, executed every shell and Python example in the README, and installed the package with networking disabled. From a directory outside the clone, the installed console command generated a second set of 64 traces. Every deterministic summary field matched the checked-in demo. The follow-up commit contains the verification record and screenshot. Hosted checks are attached to the revision they tested. [Clean-checkout records](artifacts/verification/fresh-checkout.json) · [GitHub workflow runs](https://github.com/srinjoyganguly/agent-permission-lab/actions/workflows/cpu.yml)

GitHub Actions completed both Python jobs successfully on the published verification commit `7262a4d6caa114c4b72654f835e8aeda71a0ee3f`. Each job ran the unit suite and the CLI release checker on Ubuntu. The full hosted logs are attached to [CPU release checks, run 1](https://github.com/srinjoyganguly/agent-permission-lab/actions/runs/47219051366).

## Owner handoff

Check the stale receipt against both digest fields, rerun the negative regression and review the limits before using the evidence in a portfolio. The local model evidence covers four simulated cases on one laptop. Production use and customer adoption require separate evidence. [Ten review questions](OWNERSHIP_GUIDE.md) · [Evaluation scope](EVALUATION.md)
