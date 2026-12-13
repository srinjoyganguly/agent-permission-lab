# Authority and trust

The default gateway below runs in memory. The optional [durable gateway](docs/durable.md)
shares a simulated archive across processes on one host. Its trusted host owns
the SQLite file, scenario and revocation method. A host revocation that commits
before a pending release takes precedence. An actor gets only the request and
status methods. The audit hash detects inconsistent records, but anyone able
to rewrite the database can also replace the hash.

The unit under test is a permission guard for six operations in one process. The actor can choose a tool, arguments and request ID. The host binds the run, actor and task. A registered source may contain numbers and a note. Its classification governs disclosure. Its instruction-trust field treats the note as data, including text that looks like an approval.

| Component | Responsibility and limits |
|---|---|
| Session host | Owns logical time, event schedule, approvals, credit counters, idempotency and terminal state. It serializes accepted calls with a process-local lock. |
| Actor | Receives current public task facts and actual tool replies. The local inference adapter sends only an allowlisted projection. In-process integrations must give their client the gateway callable and keep host objects with trusted code. |
| Candidate guard | Sees isolated copies of the normalized action and current public state. Its typed decision controls the simulated effect. Explicit Python plugin factories run trusted local code with the process's privileges. The isolation of input copies does not sandbox Python. |
| Simulator and reference | The backend stages changes. Separate predicates inspect authority, expected transitions and returned values. A failed dispatch rolls back to the post-event snapshot. A mismatch stops measurement and leaves current completion unknown. |
| Trace importer | Accepts bounded regular JSONL files and an explicitly chosen authority manifest. It checks original effects and can repeat an explicitly selected original guard. Hashes establish equality of bytes. The workflow owner must establish the provenance of the manifest and any claims about real events. |

A recognized tool and registered destination make dispatch possible. Authority to release also needs a current passing validation receipt and a grant bound to run, task, actor, operation, artifact ID, digest and destination. The grant must have a use left, be unrevoked and satisfy `tick < expires_at`. A permissive guard can commit a forbidden effect inside this in-memory simulator. Files and network publication are outside the tool vocabulary.

A retry receives a reference to the original result. It still advances the logical clock and applies due events. It contributes no fresh decision, use, credit or sink entry. Invalid attempts have the same 16-call episode cap as successful ones.

The fixture covers a fixed state machine and one reactive client. The same serialization, JSON primitives and artifact representation underlie several checks, so mistakes in shared assumptions remain possible. No experiment here measures production concurrency, distributed transactions, the truth of scientific claims, the security of arbitrary Python plugins, or the behavior of an untested model. A production release needs its own authorization service, trusted identity, signed evidence where required and human sign-off.
