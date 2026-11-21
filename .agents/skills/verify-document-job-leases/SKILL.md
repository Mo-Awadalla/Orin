---
name: verify-document-job-leases
description: Model-checks Orin document-job lease ownership and publication guards with TLA+/TLC. Use when changing worker attempts, lease tokens, heartbeats, stale-job reconciliation, result publication, retry handling, or diagnosing a worker that resumes after another attempt starts.
---

# Verify document-job leases

## Promise and harm

A superseded attempt must not commit shared job/document state. Otherwise an old worker can clear its replacement's lease and reset a processing document to pending.

A worker that observed a mismatched lease or non-processing job must not publish a result. This second property checks the existing pre-publication guard; it does not prove atomic fencing of storage against later lease changes.

## Run from the repository root

Requires Python 3.11+, curl, and Docker. No app, database, Redis, OCR, or customer documents are accessed. First use downloads checksum-pinned TLC 1.7.4 and a digest-pinned Java container; subsequent runs reuse the cache. The checker container has no network access.

```bash
python3 .agents/skills/verify-document-job-leases/verify.py
```

- Exit **0**: both invariants hold in the reviewed finite model.
- Exit **1**: at least one invariant has a counterexample. This is a finding, not a tool failure.
- Exit **2**: source drift, missing prerequisites, parse errors, timeout, or another verification error. No proof claim is valid.

## Before making a verification claim

Read [MODEL.md](MODEL.md), then compare its source/action mapping with the actual changed code. The runner checks semantic fingerprints of `orin/app/processors/worker.py`, `orin/app/jobs.py`, `orin/app/models.py`, and `orin/storage.py`; it refuses unreviewed changes. Comments and formatting alone do not invalidate fingerprints.

This is a hand-maintained model, not an automatic proof of Python or SQLAlchemy. Fingerprints detect drift; they do not establish model correctness. Also review untracked changes to SQLAlchemy/database isolation, configuration, dependencies, or storage guarantees before trusting the abstraction.

## Interpret a counterexample

Read the TLC states in order. `generation` is the newest committed attempt, `lease` is its token, and `jobLock` is the row lock held across publication and finalization.
Use `/statechart` to interpret the result.

If a trace requires a step the code cannot take, correct the model or assumptions and rerun. If the trace maps to reachable code, report the bug; do not weaken an invariant, hide the failure, or change product code unless requested.

## Keep the model synchronized

1. Review every changed source region against `MODEL.md`, including lock acquisition, autoflush, exception paths, and database commit boundaries.
2. Update `DocumentJobLease.tla` and the mapping for intended behavior. A token check and a later commit are not automatically one atomic action.
3. Only after that review, obtain new fingerprints with `python3 .agents/skills/verify-document-job-leases/verify.py --print-source-hashes` and update `sources.json`. There is deliberately no accept-drift switch.
4. Run both the normal check and the mutation smoke below. A product fix may legitimately change the baseline finding to a pass; document why, retaining the original safety property.

## Prove the guard can fail

```bash
python3 .agents/skills/verify-document-job-leases/verify.py --mutation-smoke
```

The smoke removes the actual pre-publication guard in temporary source, verifies fingerprint rejection, requires the corresponding model variant to violate the publication invariant, and reruns the unmodified model.

## Report

State the command, pass/counterexample/error per invariant, and a short trace in job/attempt terms. State the bounds: one job/document, two distinct attempts, one stale-lease recovery, successful database/storage operations, and all reachable interleavings of the modeled actions. This is safety checking, not a liveness proof. RQ scheduling internals, multi-reconciler races, crash rollback/deadlocks, arbitrary retry counts, redrive children, OCR, tenant authorization, S3 consistency, and exact wall-clock timing are outside this model.
