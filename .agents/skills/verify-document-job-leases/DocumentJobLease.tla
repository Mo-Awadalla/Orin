------------------------- MODULE DocumentJobLease -------------------------
EXTENDS Naturals

CONSTANTS MaxAttempts, CheckPublicationLease
Attempts == 1..MaxAttempts

VARIABLES generation, lease, jobStatus, docStatus, jobLock, phase,
          recovery, retryScan, expired, staleCommit, uncheckedPublication

Init ==
    /\ generation = 0
    /\ lease = 0
    /\ jobStatus = "queued"
    /\ docStatus = "pending"
    /\ jobLock = 0
    /\ phase = [a \in Attempts |-> "not_started"]
    /\ recovery = "idle"
    /\ retryScan = 0
    /\ expired = FALSE
    /\ staleCommit = FALSE
    /\ uncheckedPublication = FALSE

Owns(a) == lease = a /\ jobStatus = "processing"

Start(a) ==
    /\ a > generation
    /\ jobStatus \in {"queued", "pending", "retry_scheduled", "processing"}
    /\ jobLock = 0
    /\ generation' = a
    /\ lease' = a
    /\ jobStatus' = "processing"
    /\ docStatus' = "processing"
    /\ phase' = [phase EXCEPT ![a] = "analyzing"]
    /\ expired' = FALSE
    /\ UNCHANGED <<jobLock, recovery, retryScan, staleCommit, uncheckedPublication>>

Expire ==
    /\ jobStatus = "processing" /\ ~expired
    /\ expired' = TRUE
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase,
                   recovery, retryScan, staleCommit, uncheckedPublication>>

Heartbeat(a) ==
    /\ Owns(a) /\ expired /\ jobLock = 0
    /\ expired' = FALSE
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase,
                   recovery, retryScan, staleCommit, uncheckedPublication>>

ObserveStale ==
    /\ recovery = "idle" /\ retryScan = 0
    /\ jobStatus = "processing" /\ expired
    /\ recovery' = "observed"
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase,
                   retryScan, expired, staleCommit, uncheckedPublication>>

RecoverCommit(broker) ==
    /\ recovery = "observed" /\ jobLock = 0
    /\ LET revoke == jobStatus = "processing" /\ expired /\ broker \in {"absent", "ended"}
           retry == revoke /\ broker = "absent" /\ generation < MaxAttempts
       IN /\ lease' = IF revoke THEN 0 ELSE lease
          /\ jobStatus' = IF retry THEN "pending" ELSE IF revoke THEN "failed" ELSE jobStatus
          /\ docStatus' = IF revoke THEN (IF retry THEN "pending" ELSE "failed") ELSE docStatus
          /\ recovery' = IF retry THEN "enqueue" ELSE IF revoke THEN "done" ELSE "idle"
    /\ UNCHANGED <<generation, jobLock, phase, retryScan, expired, staleCommit, uncheckedPublication>>

EnqueueReplacement ==
    /\ jobLock = 0 /\ (recovery = "enqueue" \/ (jobStatus = "pending" /\ lease = 0))
    /\ jobStatus' = IF jobStatus = "pending" /\ lease = 0 THEN "queued" ELSE jobStatus
    /\ recovery' = IF recovery = "enqueue" THEN "done" ELSE recovery
    /\ UNCHANGED <<generation, lease, docStatus, jobLock, phase, retryScan, expired,
                   staleCommit, uncheckedPublication>>

ObserveRetry ==
    /\ retryScan = 0 /\ recovery \in {"idle", "done"} /\ jobStatus = "retry_scheduled"
    /\ retryScan' = generation
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase, recovery,
                   expired, staleCommit, uncheckedPublication>>

ReleaseRetry(target) ==
    /\ retryScan # 0 /\ jobLock = 0
    /\ retryScan' = 0
    /\ jobStatus' = IF retryScan = generation /\ jobStatus = "retry_scheduled" /\ lease = 0
                    THEN target ELSE jobStatus
    /\ UNCHANGED <<generation, lease, docStatus, jobLock, phase, recovery, expired,
                   staleCommit, uncheckedPublication>>

FailUndelivered ==
    /\ jobStatus \in {"pending", "queued", "retry_scheduled"} /\ lease = 0 /\ jobLock = 0
    /\ jobStatus' = "failed" /\ docStatus' = "failed"
    /\ UNCHANGED <<generation, lease, jobLock, phase, retryScan, recovery, expired,
                   staleCommit, uncheckedPublication>>

LockForPublication(a) ==
    /\ phase[a] = "analyzing" /\ jobLock = 0
    /\ jobLock' = a
    /\ phase' = [phase EXCEPT ![a] = "checking"]
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, recovery, retryScan, expired,
                   staleCommit, uncheckedPublication>>

CheckLease(a) ==
    /\ phase[a] = "checking" /\ jobLock = a
    /\ phase' = [phase EXCEPT ![a] = IF Owns(a) \/ ~CheckPublicationLease
                                     THEN "publishing" ELSE "failure"]
    /\ jobLock' = IF phase'[a] = "failure" THEN 0 ELSE a
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, recovery, retryScan, expired,
                   staleCommit, uncheckedPublication>>

Fail(a) ==
    /\ phase[a] \in {"analyzing", "publishing", "committing"}
    /\ phase' = [phase EXCEPT ![a] = "failure"]
    /\ jobLock' = IF jobLock = a THEN 0 ELSE jobLock
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, recovery, retryScan, expired,
                   staleCommit, uncheckedPublication>>

Publish(a) ==
    /\ phase[a] = "publishing" /\ jobLock = a
    /\ phase' = [phase EXCEPT ![a] = "committing"]
    /\ uncheckedPublication' = (uncheckedPublication \/ ~Owns(a))
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock,
                   recovery, retryScan, expired, staleCommit>>

CommitSuccess(a) ==
    /\ phase[a] = "committing" /\ jobLock = a
    /\ jobLock' = 0
    /\ jobStatus' = "completed" /\ docStatus' = "completed" /\ lease' = 0
    /\ phase' = [phase EXCEPT ![a] = "done"]
    /\ staleCommit' = (staleCommit \/ (a < generation))
    /\ UNCHANGED <<generation, recovery, retryScan, expired, uncheckedPublication>>

FinishFailure(a, transient) ==
    /\ phase[a] = "failure" /\ jobLock = 0
    /\ phase' = [phase EXCEPT ![a] = "done"]
    /\ LET retry == transient /\ generation < MaxAttempts IN
       /\ jobStatus' = IF Owns(a) THEN (IF retry THEN "retry_scheduled" ELSE "failed") ELSE jobStatus
       /\ docStatus' = IF Owns(a) THEN (IF retry THEN "pending" ELSE "failed") ELSE docStatus
    /\ lease' = IF Owns(a) THEN 0 ELSE lease
    /\ staleCommit' = (staleCommit \/ (Owns(a) /\ a < generation))
    /\ UNCHANGED <<generation, jobLock, recovery, retryScan, expired, uncheckedPublication>>

Next ==
    \/ \E a \in Attempts: Start(a) \/ Heartbeat(a) \/ LockForPublication(a)
                          \/ CheckLease(a) \/ Fail(a) \/ Publish(a)
                          \/ CommitSuccess(a) \/ (\E t \in BOOLEAN: FinishFailure(a, t))
    \/ Expire \/ ObserveStale \/ EnqueueReplacement \/ ObserveRetry \/ FailUndelivered
    \/ \E b \in {"absent", "ended", "unresolved"}: RecoverCommit(b)
    \/ \E s \in {"pending", "queued", "retry_scheduled"}: ReleaseRetry(s)

NoSupersededCommit == ~staleCommit
ObservedLeaseLossPreventsPublication == ~uncheckedPublication

=============================================================================
