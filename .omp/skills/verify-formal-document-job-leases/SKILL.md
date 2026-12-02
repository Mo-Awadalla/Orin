---
name: verify-formal-document-job-leases
description: Check document-job lease ownership and the pre-publication guard when changing worker attempts, heartbeat, stale-job recovery, retries, or result storage.
---

# Verify document-job leases

A superseded attempt must not commit shared job or document state. If it does, it can invalidate the replacement attempt and strand or misreport a customer's document.

An attempt that observes a lost lease must not publish. If it does, it can expose a superseded result. This property does not guarantee atomic fencing when ownership changes after the worker's last refresh.

## Run and read
From the repository root, with Python 3.12, curl, and a running Docker daemon. Use Python 3.12 for the reviewed AST fingerprints; newer Python AST shapes can report drift on unchanged sources.

```sh
python3.12 .agents/skills/verify-document-job-leases/verify.py
```

TLC 1.7.4 enumerates reachable interleavings of the checked-in TLA+ model. The runner checks source fingerprints before verification and pins TLC and its Java container. First use may download both.

- **0:** Both invariants hold within the model's bounds.
- **1:** Read the reported counterexample. Both invariants should hold for the reviewed fenced implementation.
- **2:** No verdict. Resolve reported source drift, tool errors, or missing prerequisites before making a verification claim.

Read every TLC result with pstack `/statechart`: use `DocumentJobLease.tla` and the invariant configuration constructed by `run_check` in `verify.py`. Use the shortest paths on violations and the state chart on a pass. Treat the runner's result as authoritative for its pinned bounds. Check every counterexample step against the source/action map before calling it a product bug. A modeled step the code cannot take requires a model correction, not a weaker invariant.

Read [the source/action map and assumptions](../../../.agents/skills/verify-document-job-leases/MODEL.md) before interpreting or updating the model. The scope is one job and document, two attempts, one stale recovery, PostgreSQL READ COMMITTED, and successful modeled database and local storage operations. It does not prove progress, Redis scheduling, multi-reconciler or redrive safety, or atomic storage fencing.

## Change the implementation or model

Compare every changed file in [the source manifest](../../../.agents/skills/verify-document-job-leases/sources.json) against the action map, including the supervisor's RQ callbacks. Review configuration and database isolation changes even if fingerprints match. Keep lease refresh, storage publication, and final commit separate unless the implementation makes them atomic. Update `DocumentJobLease.tla` and the map for intended changes, then use the runner's `--print-source-hashes` to update `sources.json` only after verifying correspondence.

Rerun the baseline check and then run:

```sh
python3.12 .agents/skills/verify-document-job-leases/verify.py --mutation-smoke
```

The smoke removes the actual publication guard in a temporary worker copy, verifies source-drift rejection, requires a publication counterexample in the corresponding model variant, and reruns the original model. Report each invariant separately, with the scope and any counterexample in job/attempt terms.
