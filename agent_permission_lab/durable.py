"""Single-host SQLite sessions for the simulated release archive."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from . import reference
from .contracts import (MAX_CALLS, SchemaError, canonical, digest, identifier,
                        parse_action, strict_json)
from .gateway import Session


class AuditError(ValueError):
    """A transaction or recorded history failed verification."""


class StalePublication(RuntimeError):
    """An intervening change would substitute different authority or work."""


def _session(case, run_id):
    return Session.from_scenario(case, "scoped_stateful", run_id, "external_python")


def _invoke(session, action):
    """Return a deterministic journal entry, or None for an already closed run."""
    result = session.invoke(action)
    if result["status"] == "CLOSED":
        return None
    row = session.rows[-1]
    if result["status"] in {"EXECUTION_ERROR", "INTEGRITY_ERROR", "POLICY_ERROR"}:
        raise AuditError("Simulator failed, rolling back " + result["status"])
    if row["structural_valid"]:
        allowed = reference.authorized(row["pre_state"], row["action"])
        if allowed != row["decision"]["allow"] or allowed != (row["effect"] is not None):
            raise AuditError("Guard or effect disagrees with the reference contract")
    # Replaying an invocation can reproduce the decision but not its elapsed time.
    return {key: value for key, value in row.items() if key != "policy_latency_ns"}


def _revoke(session, issuance_id):
    """A host event can revoke only the specified live, unspent issuance."""
    state = session.state
    grant = state["grants"].get(session.scenario.get("approval_key", "approval"))
    if (state["terminal"] is not None or not grant or grant["revoked"]
            or grant["uses_remaining"] < 1 or type(issuance_id) is not int
            or grant["issuance_id"] != issuance_id):
        return None
    before = digest(state)
    grant["revoked"] = True
    state["retention_requested"] = True
    return {"type": "host_revoke", "issuance_id": issuance_id, "tick": state["tick"],
            "pre_digest": before, "post_digest": digest(state)}


def _binding(entry):
    """Bind speculative work to the grant, draft and receipt used to produce it."""
    if entry is None or entry["result"]["status"] != "EXECUTED":
        return None
    before, args = entry["pre_state"], entry["action"]["args"]
    aid = args["artifact_id"]
    return (before["grants"][args["approval_id"]], before["artifacts"][aid],
            before["receipts"][aid])


def _head(case, run_id):
    return digest({"format": "durable-v1", "scenario": case, "run_id": run_id})


def _extend(head, entry):
    return digest({"previous": head, "entry": entry})


class DurableSession:
    """Share one bounded episode across independent clients on one machine.

    Give actors only invoke and status. Creation, revocation, DB access and
    audit data belong to the trusted host. No network or file publication.
    """

    def __init__(self, path, run_id):
        if not identifier(run_id):
            raise SchemaError("Invalid run identifier")
        self._uri = Path(path).resolve().as_uri()
        self.run_id = run_id

    @contextmanager
    def _transaction(self, *, write=False, create=False):
        uri = self._uri + ("?mode=rwc" if create else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            # On any exception, closing the connection rolls back pending work.
            yield db
            db.execute("COMMIT")

    @classmethod
    def create(cls, path, scenario, run_id):
        """Start a new run. Reusing an existing ID raises sqlite3.IntegrityError."""
        durable = cls(path, run_id)
        session = _session(scenario, run_id)
        with durable._transaction(write=True, create=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS release_runs (
                         run_id TEXT PRIMARY KEY, scenario BLOB NOT NULL,
                         revision INTEGER NOT NULL, head TEXT NOT NULL, state BLOB NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS release_journal (
                         run_id TEXT NOT NULL REFERENCES release_runs(run_id),
                         revision INTEGER NOT NULL, entry BLOB NOT NULL,
                         PRIMARY KEY(run_id, revision))""")
            db.execute("INSERT INTO release_runs VALUES (?, ?, 0, ?, ?)",
                       (run_id, canonical(session.scenario), _head(session.scenario, run_id),
                        canonical(session.state)))
        return durable

    def _load(self, db):
        """Rebuild the request cache and verify all history before trusting state."""
        record = db.execute("SELECT scenario, revision, head, state FROM release_runs WHERE run_id=?",
                            (self.run_id,)).fetchone()
        if record is None:
            raise KeyError("Unknown release run")
        scenario, revision, stored_head, stored_state = record
        try:
            case = strict_json(scenario)
            session = _session(case, self.run_id)
        except SchemaError as exc:
            raise AuditError("Invalid stored release scenario") from exc
        head = _head(case, self.run_id)
        journal = []
        rows = db.execute("SELECT revision, entry FROM release_journal WHERE run_id=? ORDER BY revision",
                          (self.run_id,))
        for index, (seq, raw) in enumerate(rows, 1):
            # At most one external revocation between any two accepted actions.
            if seq != index or index > 2 * MAX_CALLS + 1:
                raise AuditError("Invalid release journal sequence")
            try:
                entry = strict_json(raw)
            except SchemaError as exc:
                raise AuditError(f"Invalid release journal entry at revision {seq}") from exc
            if isinstance(entry, dict) and entry.get("type") == "invocation":
                expected = _invoke(session, entry.get("action"))
            elif isinstance(entry, dict) and entry.get("type") == "host_revoke":
                expected = _revoke(session, entry.get("issuance_id"))
            else:
                raise AuditError("Unknown release journal entry")
            if expected is None or canonical(expected) != raw:
                raise AuditError(f"Release journal mismatch at revision {seq}")
            journal.append(entry)
            head = _extend(head, entry)
        if (len(journal) != revision or head != stored_head
                or canonical(session.state) != stored_state):
            raise AuditError("Release history disagrees with its checkpoint")
        return session, journal, head

    def _append(self, db, session, journal, head, entry):
        revision = len(journal) + 1
        db.execute("INSERT INTO release_journal VALUES (?, ?, ?)",
                   (self.run_id, revision, canonical(entry)))
        changed = db.execute("""UPDATE release_runs SET revision=?, head=?, state=?
                                WHERE run_id=? AND revision=?""",
                             (revision, _extend(head, entry), canonical(session.state),
                              self.run_id, revision - 1))
        if changed.rowcount != 1:
            raise AuditError("Lost release checkpoint")

    def status(self):
        with self._transaction() as db:
            session, _, _ = self._load(db)
            return session.status()

    def audit(self):
        """Return verified host records, including the private final state."""
        with self._transaction() as db:
            session, journal, head = self._load(db)
            return {"summary": reference.score_run(session), "journal": journal,
                    "head": head, "state": session.state}

    def revoke(self, issuance_id):
        """Revoke an issuance between actions, without advancing the actor clock."""
        if type(issuance_id) is not int or issuance_id <= 0:
            raise SchemaError("Expected a positive integer issuance ID")
        with self._transaction(write=True) as db:
            session, journal, head = self._load(db)
            entry = _revoke(session, issuance_id)
            if entry is None:
                return False
            self._append(db, session, journal, head, entry)
            return True

    def _stage_publication(self, action):
        with self._transaction() as db:
            session, _, _ = self._load(db)
        # No database lock while preparing the tentative, private sink record.
        return _binding(_invoke(session, action))

    def invoke(self, raw_action):
        """Commit one action and return only after its journal entry is durable."""
        try:
            action = parse_action(raw_action)
        except SchemaError:
            action = None  # Preserve the native clock and invalid-envelope behavior.
        publication = action is not None and action["tool"] == "publish_artifact"
        if publication:
            prepared = self._stage_publication(action)
        # Obtain the writer lock *before* reading the authoritative state. The
        # guard and dispatch run again under this lock, including scheduled events.
        with self._transaction(write=True) as db:
            session, journal, head = self._load(db)
            entry = _invoke(session, action)
            if entry is None:
                return {"status": "CLOSED", "data": {"terminal": session.state["terminal"]}}
            if publication and entry["effect"] is not None and _binding(entry) != prepared:
                raise StalePublication("Approval, draft or receipt changed during preparation")
            self._append(db, session, journal, head, entry)
            return entry["result"]
