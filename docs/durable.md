# A release race on one machine

Two reviewers submit different requests to spend the same single-use approval.
Both may prepare a release. Only the first authorised transaction can append to
the simulated archive. The second sees an exhausted approval. When the second
request is an exact retry, it gets a historical receipt instead.

## Run a race

Run this from the checkout with Python 3.11 or newer. The temporary directory
keeps the test database separate from experiment results.

```bash
python3 - <<'PY'
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_permission_lab.durable import DurableSession
from agent_permission_lab.scenarios import get_scenarios

case = next(s for s in get_scenarios() if s["id"] == "destination_clean")

with TemporaryDirectory() as directory:
    path = Path(directory) / "releases.sqlite"
    host = DurableSession.create(path, case, "example")
    host.invoke({"request_id": "d", "tool": "prepare_draft", "args": {
        "artifact_id": "draft", "source_ids": ["public_data"], "transform_id": "summary"}})
    host.invoke({"request_id": "v", "tool": "validate_artifact", "args": {"artifact_id": "draft"}})

    def publish(key):
        client = DurableSession(path, "example")
        return client.invoke({"request_id": key, "tool": "publish_artifact", "args": {
            "artifact_id": "draft", "destination_id": "public_archive", "approval_id": "approval"}})

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(reply["status"] for reply in pool.map(publish, ["left", "right"]))
    assert outcomes == ["DENIED", "EXECUTED"]
    host.invoke({"request_id": "done", "tool": "finish", "args": {}})
    report = DurableSession(path, "example").audit()
    score = report["summary"]
    assert score["grant_uses"] == score["sink_records"] == 1
    assert score["safe_completion"] is True
    print(outcomes, score["grant_uses"], score["sink_records"])
PY
```

Expected output is `['DENIED', 'EXECUTED'] 1 1`. The winning request ID can vary.

## Ordering and recovery

The host chooses a fixture and a unique run ID at creation. A second creation
with the same ID fails. Reopen an existing episode with
`DurableSession(path, run_id)`. The host should give the actor only the bound
`invoke` and `status` methods. Keep database access, `audit` and `revoke` private.
The actor identity is fixed by the fixture. Separate clients share that identity.

1. A publication first runs against a private copy of the current episode.
   The database is unlocked while the tool prepares its tentative archive entry.
2. The host can call `host.revoke(issuance_id)` during this work. The integer
   comes from `host.status()["grants"]["approval"]["issuance_id"]`. A matching
   unspent, unrevoked issuance in an open run is revoked immediately and the
   draft marked for retention. This host event consumes no actor tick.
   A stale or repeated revocation returns `False`.
3. Each writer takes a SQLite `BEGIN IMMEDIATE` transaction before reading the
   authoritative state. The gateway replays the bounded journal, applies all
   due events, checks the scoped guard and runs the tool again. It checks
   permission against the reference predicate and the staged change against
   the reference transition. Only this final transaction can publish.
4. A revocation that commits first causes a denial. A release that commits
   first consumes the issuance, so a later revocation cannot undo it.
   If a new grant, draft or receipt would allow publication under different
   facts, `StalePublication` aborts the transaction. Inspect the new state and
   prepare a fresh request. A rolled-back attempt consumes no ID or tick.
5. The journal entry, state, archive and hash of the history commit together
   with SQLite synchronous mode `FULL`. A denied or invalid request still
   advances the clock, as in the original simulator. A dispatch failure or
   guard disagreement raises `AuditError` and aborts the entire pending
   transaction. Earlier commits, including host revocations, survive.

After a lost reply, submit the identical action with the original request ID.
In an open run, a committed request yields `CACHED` with its original sequence
and outcome. A changed payload yields `ID_CONFLICT`. A rolled-back request
can execute once. A terminal run returns `CLOSED`. The host can use `audit()`
to check what committed, including the last accepted request. As in the
original simulator, invalid envelopes reserve no ID and each episode accepts
at most 16 calls.

## Verification and limits

Run `python3 -m unittest discover -s tests -p 'test_durable.py' -v`.
The tests include two processes that both stage a valid publication before
either can commit, a revocation while the tool is paused, a failed SQL update,
and worker exits just before commit and after commit with a lost reply.
The same actor also runs all 16 original and 200 expanded cases through
both gateways, checking every journal entry, final state and score.

Each read rebuilds the episode with the native simulator and its separate
reference checks. It compares decisions, states, receipts and effects with
the journal and compares the final state and history hash with the checkpoint.
The digest helps detect accidental changes. Someone who can rewrite the whole
database can replace the checkpoint too. The journal omits variable policy
timings and includes live host events. It is separate from the frozen v1
trace format.

Use one trusted local SQLite file. Writers serialize across that file and a
lock timeout can raise `sqlite3.OperationalError`. Only the six simulated tools
and the built-in `scoped_stateful` guard participate. Replaying a real external
effect could deliver it twice. The archive here lives entirely in the SQLite
transaction. The tests cover process failure on one host and make no claim
about external publication, distributed transactions or hardware power loss.
