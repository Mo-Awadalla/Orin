# Document-job lease model

TLC 1.7.4 enumerates interleavings for one document/job, two distinct attempt tokens, one reconciler, and at most one stale recovery. Python 3.12 launches a checksum-pinned TLC jar inside a digest-pinned Java container and rejects unreviewed source changes.

## Source/action map

| Model action | Concrete implementation and transaction boundary |
|---|---|
| `Start` | `processors/worker.py:_process_document` locks the job and `_start_attempt` commits a new token. |
| `Expire`, `Heartbeat` | Time can cross the stale cutoff; `_heartbeat` updates the job only for the current token. Its UPDATE waits for the job-row lock. |
| `ObserveStale`, `RecoverCommit` | `jobs.py:reconcile_jobs` first sees a candidate without a lock, then locks and reloads it, rechecks status and heartbeat, and either revokes the lease and commits or rolls back. |
| `EnqueueReplacement` | `enqueue_rq` and `_mark_queued` occur after the recovery commit. In this model successful enqueue is followed by queued-state persistence before replacement claim. |
| `LockForPublication`, `CheckLease` | `processors/worker.py:_analyze_and_publish` stages output and reloads the row with `_lock_job`. `no_autoflush` prevents pending document metadata from taking the document lock ahead of the job lock. It validates the locked status and token before publishing. A rejected check enters the failure path after rollback. |
| `Publish`, `CommitSuccess` | Storage replacement and the database commit are separate actions. The database job-row lock remains held across them; it serializes lease changes, but does not make storage and database commits atomic. |
| `Fail`, `FinishFailure` | `_process_document` rolls back pending writes and releases any publication lock, then reacquires the job lock and reloads ownership. It either commits retry/terminal state while holding that lock or rolls back without shared writes. The lock-through-commit is modeled as one transition; no modeled lease writer can intervene. |

`NoSupersededCommit` forbids committing shared job/document state after a newer attempt starts. Before fencing the failure path, the old attempt could correctly reject publication but clear its replacement's token and write retry state anyway. `ObservedLeaseLossPreventsPublication` forbids publication after observing a mismatched token or non-processing status. Its scratch mutation removes the actual source check and toggles `CheckPublicationLease` in the corresponding model run.

## Bounds

PostgreSQL READ COMMITTED and row-lock semantics; successful modeled commits and local storage operations, except that analysis, publication or finalization may enter the rollback path before a successful completion commit. Failure is represented by the retry-scheduled outcome; terminal failures use the same lock and ownership check. Attempt-history fields and artifact contents are omitted. No fairness, deadlock, or progress proof. Excludes callback and RQ scheduling internals, multi-reconciler races, redrive, later attempts, uncertain commit outcomes, and atomic database/storage publication.

The model is hand-maintained. Compare the action map to the implementation before refreshing `sources.json`; fingerprints detect drift, not correctness. Run `python3.12 .agents/skills/verify-document-job-leases/verify.py` and separately `--mutation-smoke`. Use `/statechart` to interpret the traces; distinguish an abstraction counterexample from a replay against a real database.
