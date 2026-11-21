------------------------- MODULE DocumentJobLease -------------------------
EXTENDS Naturals

CONSTANTS MaxAttempts, CheckPublicationLease
Attempts == 1..MaxAttempts

VARIABLES generation, lease, jobStatus, docStatus, jobLock, phase,
          recovery, expired, staleCommit, uncheckedPublication

Init ==
    /\ generation = 0
    /\ lease = 0
    /\ jobStatus = "queued"
    /\ docStatus = "pending"
    /\ jobLock = 0
    /\ phase = [a \in Attempts |-> "not_started"]
    /\ recovery = "idle"
    /\ expired = FALSE
    /\ staleCommit = FALSE
    /\ uncheckedPublication = FALSE

Owns(a) == lease = a /\ jobStatus = "processing"

Start(a) ==
    /\ a = generation + 1
    /\ jobStatus = "queued"
    /\ jobLock = 0
    /\ generation' = a
    /\ lease' = a
    /\ jobStatus' = "processing"
    /\ docStatus' = "processing"
    /\ phase' = [phase EXCEPT ![a] = "analyzing"]
    /\ expired' = FALSE
    /\ UNCHANGED <<jobLock, recovery, staleCommit, uncheckedPublication>>

Expire ==
    /\ jobStatus = "processing" /\ ~expired
    /\ expired' = TRUE
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase,
                   recovery, staleCommit, uncheckedPublication>>

Heartbeat(a) ==
    /\ Owns(a) /\ expired /\ jobLock = 0
    /\ expired' = FALSE
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase,
                   recovery, staleCommit, uncheckedPublication>>

ObserveStale ==
    /\ recovery = "idle" /\ generation < MaxAttempts
    /\ jobStatus = "processing" /\ expired
    /\ recovery' = "observed"
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock, phase,
                   expired, staleCommit, uncheckedPublication>>

RecoverCommit ==
    /\ recovery = "observed" /\ jobLock = 0
    /\ LET stillStale == jobStatus = "processing" /\ expired IN
        /\ lease' = IF stillStale THEN 0 ELSE lease
        /\ jobStatus' = IF stillStale THEN "pending" ELSE jobStatus
        /\ recovery' = IF stillStale THEN "enqueue" ELSE "idle"
    /\ UNCHANGED <<generation, docStatus, jobLock, phase, expired,
                   staleCommit, uncheckedPublication>>

EnqueueReplacement ==
    /\ recovery = "enqueue" /\ jobLock = 0
    /\ jobStatus' = "queued"
    /\ recovery' = "done"
    /\ UNCHANGED <<generation, lease, docStatus, jobLock, phase, expired,
                   staleCommit, uncheckedPublication>>

LockForPublication(a) ==
    /\ phase[a] = "analyzing" /\ jobLock = 0
    /\ jobLock' = a
    /\ phase' = [phase EXCEPT ![a] = "checking"]
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, recovery, expired,
                   staleCommit, uncheckedPublication>>

CheckLease(a) ==
    /\ phase[a] = "checking" /\ jobLock = a
    /\ phase' = [phase EXCEPT ![a] = IF Owns(a) \/ ~CheckPublicationLease
                                     THEN "publishing" ELSE "failure"]
    /\ jobLock' = IF phase'[a] = "failure" THEN 0 ELSE a
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, recovery, expired,
                   staleCommit, uncheckedPublication>>

Fail(a) ==
    /\ phase[a] \in {"analyzing", "publishing", "committing"}
    /\ phase' = [phase EXCEPT ![a] = "failure"]
    /\ jobLock' = IF jobLock = a THEN 0 ELSE jobLock
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, recovery, expired,
                   staleCommit, uncheckedPublication>>

Publish(a) ==
    /\ phase[a] = "publishing" /\ jobLock = a
    /\ phase' = [phase EXCEPT ![a] = "committing"]
    /\ uncheckedPublication' = (uncheckedPublication \/ ~Owns(a))
    /\ UNCHANGED <<generation, lease, jobStatus, docStatus, jobLock,
                   recovery, expired, staleCommit>>

CommitSuccess(a) ==
    /\ phase[a] = "committing" /\ jobLock = a
    /\ jobLock' = 0
    /\ jobStatus' = "completed" /\ docStatus' = "completed" /\ lease' = 0
    /\ phase' = [phase EXCEPT ![a] = "done"]
    /\ staleCommit' = (staleCommit \/ (a < generation))
    /\ UNCHANGED <<generation, recovery, expired, uncheckedPublication>>

FinishFailure(a) ==
    /\ phase[a] = "failure" /\ jobLock = 0
    /\ phase' = [phase EXCEPT ![a] = "done"]
    /\ jobStatus' = IF Owns(a) THEN "retry_scheduled" ELSE jobStatus
    /\ docStatus' = IF Owns(a) THEN "pending" ELSE docStatus
    /\ lease' = IF Owns(a) THEN 0 ELSE lease
    /\ staleCommit' = (staleCommit \/ (Owns(a) /\ a < generation))
    /\ UNCHANGED <<generation, jobLock, recovery, expired, uncheckedPublication>>

Next ==
    \/ \E a \in Attempts: Start(a) \/ Heartbeat(a) \/ LockForPublication(a)
                          \/ CheckLease(a) \/ Fail(a) \/ Publish(a)
                          \/ CommitSuccess(a) \/ FinishFailure(a)
    \/ Expire \/ ObserveStale \/ RecoverCommit \/ EnqueueReplacement

NoSupersededCommit == ~staleCommit
ObservedLeaseLossPreventsPublication == ~uncheckedPublication

=============================================================================
