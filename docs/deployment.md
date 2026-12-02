# Deployment Guide

This guide describes a practical private-pilot deployment path for Orin.

## 1. Prepare configuration

Copy the example file and replace placeholders locally or in your hosting platform's secret manager:

```bash
cp .env.example .env
```

Minimum shared-environment values:

```bash
APP_ENV=production
SECRET_KEY=<generate-a-strong-random-value>
API_KEY=<generate-a-private-pilot-api-key>
BOOTSTRAP_ADMIN_EMAIL=<admin-email>
BOOTSTRAP_ADMIN_PASSWORD=<one-time-strong-password>
CORS_ORIGINS=https://your-domain.example
DATABASE_URL=postgresql://<user>:<password>@<host>:5432/orin
JOB_BACKEND=rq
REDIS_URL=redis://<redis-host>:6379/0
STORAGE_BACKEND=local
UPLOAD_FOLDER=/project/uploads
PROCESSED_FOLDER=/project/processed
```

Do not commit `.env` or any generated secrets.

For an existing deployment, set `DATABASE_URL` and `POSTGRES_DB` to the
existing database before upgrading; changing Compose defaults does not rename
an initialized database or move a SQLite file. Keep the existing Compose
project name (`docker compose -p …`) or explicitly attach its existing volumes.
Set `S3_PREFIX` to the existing storage prefix if you want new uploads to
continue using it. Existing browser sessions and signed download links must be
renewed after the rebrand.

## 2. Local Docker Compose smoke

The compose file uses placeholder defaults so local developers can run the stack without adding secrets to git:

```bash
docker compose config
docker compose up --build
```

Open `http://localhost:5000`. For local Docker, the app service runs migrations before starting Gunicorn.

## 3. Production topology

Recommended components:

- Reverse proxy/load balancer terminating TLS.
- Flask/Gunicorn app container.
- One or more worker containers running `python -m orin.app.worker`.
- Managed PostgreSQL.
- Managed Redis.
- Durable document storage: mounted volume for private pilots or S3-compatible storage for multi-node deployments.

## 4. Release procedure

1. Run CI on the target commit.
2. Build and tag the container image.
3. Back up the database and storage before applying migrations. Keep the previous image tag.
4. Apply migrations: `flask --app run.py db upgrade`.
5. Deploy app and worker with the same image and environment.
6. Smoke test:
   - admin login/token flow,
   - test upload,
   - job completion,
   - download token,
   - worker logs.
7. Rotate bootstrap credentials after first admin setup if no longer needed.

## 5. Rollback

`0021_meeting_enrollments` refuses to downgrade after a recurring meeting
enrollment exists. Older releases cannot enforce its Matter grant. Keep a
compatible release or restore a backup from before enrollment.

`0020_matter_handoffs` refuses to downgrade once a matter exists. Matters
cannot be deleted through the API. Keep a compatible release or restore a
backup from before matter setup.

Before downgrading below `0019_calendar_meeting`, check for meeting watches.
The migration refuses to downgrade if any exist, including revoked and
expired watches. Revocation does not remove their history. Use a compatible
release or restore a pre-calendar backup instead of downgrading that database.

Before downgrading past `0018`, revoke watches with remembered resolutions.
Revocation clears their saved decisions, including expired ones. The
migration refuses to drop the table while any saved decision remains.

Before downgrading past `0017`, stop all workers. Revoke every active open-item
digest through the current API, then follow the applicable rollback below.
The migration refuses to downgrade while an open-item digest is active. An
older worker would otherwise publish an ordinary report without owner review.
Revocation withholds prior digest results as well as pending questions.

To roll back the shared-agent watch release:

1. Stop the new API and all workers.
2. Back up the database and storage before downgrading.
3. From the new image, run `flask --app run.py db downgrade 0010_agent_tasks`
   with access to the production database. This deletes linked watch runs and
   clears their task results and questions. The old watch worker starts a new
   baseline and does not report changes that occurred before that check.
   A weekly retry that has not queued an agent task keeps its slot and deadline.
   The downgrade also removes confirmation keys. Check the existing watches
   before retrying any confirmation that did not return a response.
   In Compose, run the downgrade with `docker compose run --rm app flask
   --app run.py db downgrade 0010_agent_tasks` before switching image tags.
4. Restore the previous `ORIN_WATCH_*` settings. If you use Compose, restore
   the previous `docker-compose.yml` too. The current file does not pass those
   settings to the old `watch-worker`.
5. Start the previous app and worker images together. If you ran the watch
   worker with Compose, start it with the `watches` profile.

Restoring a pre-upgrade backup instead discards every write since the backup.
Neither option preserves reports or questions created by the newer watch worker.

To roll back only private brief support, stop the API and workers, back up the
database, and downgrade to `0014_watch_confirmation`. This removes standing
permission and the brief's application history. Prior proposals and applied
text appear as ordinary private watch reports. Upgrading again does not restore
approval history or standing permission.

## 6. Run proactive watches

A watch is a standing instruction over explicitly selected Orin documents. The
worker checks those documents after the user leaves. Results stay private to
the watch owner. A watch never edits an uploaded document or sends a message.

The watch worker checks the clock and selected documents, then queues a task
for the same agent that handles direct requests. Only the agent worker sends
evidence to the model. Configure `ORIN_AGENT_*` as described below and approve
the endpoint for document text and review notes.

Before upgrading, stop all old API instances, watch workers, and agent workers.
Set `ORIN_AGENT_BASE_URL` explicitly and copy the old model and key only if the
endpoint supports native function calls. Otherwise, configure a compatible
endpoint before starting watch workers. Start the upgraded app and apply migrations.
Start the upgraded workers only after every API instance is on the new release:

```bash
docker compose up -d --build --wait app worker &&
docker compose --profile watches up -d --build watch-worker agent-worker
```

Outside Compose, apply migrations and run `flask --app run.py watches work`
and `flask --app run.py agent work` in separate processes. The Redis and OCR
workers still handle document processing.

In the dashboard, open **Watches** and choose whether Orin can replace this
watch's private working brief:

- **Report only.** No brief changes. This is the default.
- **Propose for one-time approval.** Review the entire replacement and its
  sources in **View runs**. Select **Apply once** to approve that proposal.
- **Replace automatically on source changes.** Confirm standing permission for
  this watch's brief. This option only appears for on-change watches.

Review the instruction, sources, schedule, and permission. Then select
**Confirm and start watch**.

To draft timing from the instruction, select **Suggest timing**. For example,
write `Check every Friday at 09:00 UTC`. Orin can propose a weekly time or a
check when a selected source changes. If the timing is incomplete or
unsupported, choose it manually. A proposal never starts a watch or selects
sources, permissions, or recipients.

API clients can send `{"instruction": "Check every Friday at 09:00 UTC"}`
to `POST /api/v1/watches/timing-draft`. A suggested trigger still requires
confirmation through the watch creation endpoint.

Approval applies to the exact proposal, not to later replacements. A changed
source or a newer brief version invalidates a pending proposal.

Call `POST /api/v1/watches` with a user bearer token and a confirmed watch:

```json
{
  "instruction": "Tell me when a decision changes",
  "source_document_ids": [12, 19],
  "trigger": {"kind": "on_change"},
  "confirmed": true
}
```

To opt in to brief updates over the API, set `brief_mode` to `propose` or
`standing`. Omit the field or use `none` for reports and questions only.
`GET /api/v1/watches` returns the selected `brief_mode`.

If you might retry the request, send an `Idempotency-Key` header with a
canonical UUID. Use the same key and definition for every retry. Orin returns
the existing watch with `200 OK` instead of creating another. A different
definition with the same key returns `409 Conflict`.
Keep the review open in the dashboard to retry the same confirmation. Orin
does not store unconfirmed instructions in the browser after you leave the page.

An `on_change` watch records a baseline before reporting changes. It compares
the latest saved document state and can miss intermediate edits between checks.
If a source becomes temporarily unreadable, the watch keeps the last evaluated
baseline while access still holds. A newer observation can replace a pending
comparison without advancing the baseline. Unchanged checks update watch status
without adding a history entry.
PostgreSQL increments a document revision when watched content or metadata
changes. Each linked watch run records those revisions. A later read or worker
step marks the run superseded if a revision changed, even if the original text
was restored. An on-change watch can still miss an edit that reverts before its
next source check.
A failed change task stays visible. The watch does not retry the same evidence
automatically or advance its baseline after a failure.

To run on the clock even when no source changes, provide a weekly trigger such
as `{"kind":"weekly","weekday":4,"time":"09:00","timezone":"America/New_York"}`.
Monday is `0`. Friday is `4`. A weekly watch skips a local time that does not
exist on a daylight-saving transition and runs once if the time repeats. If its
sources are unreadable or the model evaluation fails, the same slot gets one
retry after one minute. Both failures share that retry. A model retry uses the
same task, rechecks source access and freshness, and stays within the task's
model call budget.
The upgrade preserves a weekly retry already scheduled by the old worker.

To prepare a private pre-meeting brief, choose **Prepare for a meeting** and
import an `.ics` file. Importing previews the event without starting a watch.
Choose the documents and how many minutes before the meeting to begin, then
review and confirm. Orin may update that private brief when the selected
sources materially change. Identical checks stay quiet. The watch stops
preparing at meeting start. It does not send to attendees or edit documents.

Use a file of at most 64 KiB with one timed event. Prefer a UTC export. An
IANA timezone is supported if the file does not redefine it and every
occurrence has an unambiguous local time.

For recurring preparation, import a weekly series with
`RRULE:FREQ=WEEKLY;COUNT=n`, where `n` is 2 to 52. Choose a Matter for which
you have an active grant, then choose one date or the entire list of future
dates. Review the dates, the Matter's documents, and when preparation starts.
Confirm the selection. Only a confirmed series can suggest the same Matter
on a later import. Orin never infers the Matter from an invitation.

When the listed dates end, import a renewed series with the same calendar
UID. Orin can suggest the prior Matter without revoking the earlier briefs.
To replace dates that are still upcoming, revoke their enrollment first.
Orin does not apply edits to individual recurring dates from `.ics` files.

An enrollment authorizes one private brief per selected date. Revoking a
watch stops one date. Revoking an enrollment stops all its dates. Revoking
its Matter grant also stops preparation and withholds results. A new grant
does not reopen that enrollment.

Orin rejects unsupported recurrence rules, date exceptions, all-day events,
floating times, tentative events, cancellations, and replies. Import is not
a subscription. Reimporting unchanged details does not start another
watch. If a standalone meeting moves, revoke its watch before confirming an
updated file. To cancel an upcoming date, revoke its watch.

API clients preview the event with `POST /api/v1/watches/meeting-draft`.
Send the `.ics` file in a multipart `file` field. The response returns the
event title, `starts_at` and an owner-bound `event_token`. For a standalone
event, send a trigger with `kind: "meeting"`, `event_token` and integer `lead_minutes`,
along with `brief_mode: "standing"` and the usual confirmed definition.
The token expires after one hour. If a retry outlives it, check **Your watches**
before previewing the file again. The same confirmed definition still returns
its previous watch ID after a fresh import.

For an imported series, the preview adds `event.occurrence_starts_at` and,
when available, `remembered_matter_id`. Use the active `grant_id` from
`GET /api/v1/matters`.
Send `POST /api/v1/watches/meeting-enrollments` with `event_token`, `matter_id`,
`grant_id`, `instruction`, integer `lead_minutes`, and `confirmed: true`.
Set `selection` to `"series"` or `{"starts_at": "<one listed date>"}`.
Send a canonical UUID in `Idempotency-Key`. To recover a confirmation after
a lost response, look up the receipt at
`GET /api/v1/watches/meeting-enrollments/<confirmation_uuid>`.
The command returns `{id, watch_ids}` with `201` for new enrollment or `200`
for an exact replay. A conflicting selection returns `409`. Use
`POST /api/v1/watches/meeting-enrollments/<id>/revoke` to stop that enrollment
and hide its earlier briefs. A change to pinned source access also ends
preparation. Restoring access does not reopen the enrollment.

For an unresolved-only weekly digest, choose **Open items only** or set
`report_mode` to `open_items` in the watch definition. The default `summary`
keeps the ordinary report format. Open-item digests do not update a brief.

Orin classifies cited items from the selected sources. If an item's status is
uncertain, open the watch's run and mark the item open or resolved. Orin does
not publish the digest until every uncertain item in that draft has been
reviewed. The finished digest contains only exact excerpts for open items.
**Mark open** applies to the current draft without changing a saved decision.
**Mark resolved** also suppresses the same quoted item in later digests from
this watch while every selected source remains unchanged. An edit triggers
reassessment even if someone restores the previous text. Select **Forget resolution**
in the watch history to remove the saved decision without changing completed reports.

API clients can use the task's pending `question.kind` to distinguish item
review from ordinary clarification. For `item_status`, send `open` or
`resolved` in `answer`, with that question's `question_id`.
The run-history response includes current `remembered_resolutions` for an
open-item digest. To remove one, call
`POST /api/v1/watches/<id>/resolutions/<resolution_id>/forget`.

Read private results at `GET /api/v1/watches/<id>/runs`. A run with a `task_id`
links to the normal agent task. Read its trace or answer its pending question
through the agent endpoints below. If the documents change, earlier reports and
questions remain readable with `superseded: true` while you retain access to
the sources. Superseded questions cannot resume. A queued or running task on
an older snapshot stops without publishing a result.
For a brief proposal, the run also includes `brief_action`. Its `state` is
`pending`, `applied`, `stale`, or `unavailable`. Applied replacements record the
`revision` and `authority`; `current` identifies the installed, readable revision.

The `0012_watch_source_revisions` migration marks older reports and questions
superseded because they have no recorded source revision. It recovers the
baseline from the last successful result or the before snapshot of a later
unresolved change. The scheduler does not replay failed or explicitly revoked
occurrences with the same evidence.
If an older schema lacks the information needed to recover the latest revoked
observation, the next check records a fresh baseline without replaying that change.

An incomplete check does not mean nothing changed. The watch accepts up to 16
processed, scan-clean documents and 32 KiB of combined source data per check.
A change task can cite the authorized observations before and after the change.
Watch and agent tasks follow tenant-level document access rules, not
matter-level permissions.

The dashboard lists unreadable sources identified at the latest check. It also
shows the last time Orin could read every selected source. A complete source
check means the evidence was readable, not that the model found no issue.

Stop the watch with `POST /api/v1/watches/<id>/revoke`. Revocation blocks
linked tasks and withholds previous results. It cannot recall text already
admitted to a model request.
When a check finds that the owner or a selected source lost access, Orin clears
linked reports and questions. A document's tenant transfer changes its access
revision, so restoring it to the original tenant does not bring back old content.

### Share one watch result inside Orin

A tenant admin defines a matter and grants access separately from sharing.
Matter access does not change who can open documents in the tenant library.
No role, meeting attendee, or existing library access counts as a matter grant.

1. With an active tenant admin's bearer token, send `POST /api/v1/matters`
   with `name` and `source_document_ids`. Include all documents that may
   contribute to the shared watch result, not just its citations.
2. For each person who needs access, send `POST /api/v1/matters/<id>/grants`
   with `user_id` and an `Idempotency-Key` containing a UUID. Reuse the key
   only for retries. To grant access again after revocation, use a new key.
   Give the watch owner and intended recipient separate grants.
   `GET /api/v1/matters` distinguishes the caller's active grant (`granted`)
   from a matter they can see as an admin.
3. In the watch history, open the current report, choose the matter and one
   eligible recipient, then confirm. The recipient sees the confirmed text
   and citations under **Handoffs**, not the watch, its questions, or later
   results. Nothing is sent outside Orin.
4. Revoke a receipt in **Handoffs** to stop future access. To remove someone's
   matter access, send `POST /api/v1/matters/<id>/grants/<grant_id>/revoke`.
   Regranting access and replaying a confirmation do not reopen a receipt.
   Edits to the supporting evidence also make the shared report unavailable.
   These actions cannot recall text someone already viewed.

## 7. Run the headless agent

The agent takes a goal and documents selected by a signed-in user. It can
search those documents, read excerpts, ask the owner a question, and return a
cited result. It cannot edit documents or send messages.

Use PostgreSQL 15 or later and a Chat Completions endpoint with function tool
support. Set `ORIN_AGENT_BASE_URL`, `ORIN_AGENT_MODEL`, and `ORIN_AGENT_API_KEY` in
the agent worker's environment. Keep the key in a secret manager or a local
secret file outside the repository. The worker sends authorized excerpts to
that endpoint. Use fictional records until the provider is approved for the
data. A loopback HTTP endpoint can exercise the protocol without a commercial
key.

```bash
flask --app run.py db upgrade
flask --app run.py agent work
```

Use a user bearer token for these requests. A shared API key cannot own a task.

| Request | Behavior |
| --- | --- |
| `POST /api/v1/agent/tasks` | Send `goal` and `source_document_ids` to queue a task. |
| `GET /api/v1/agent/tasks/<id>` | Inspect state, tool activity, a pending question, or a cited result. |
| `POST /api/v1/agent/tasks/<id>/answer` | Send `question_id` and `answer` to continue a waiting task. |
| `POST /api/v1/agent/tasks/<id>/approve-brief` | Send no body. Apply the exact replacement or replay a current approval with `204`. Stale evidence returns `409`; an unavailable proposal returns `404`. |
| `POST /api/v1/agent/tasks/<id>/sources/<document_id>/revoke` | Withdraw the task's access to a selected source. |

The worker allows up to 16 selected documents and 12 model calls per task,
including calls repeated after a restart. It accepts up to four independent
search or read actions per model response and returns at most six matches per
search. Questions, reports, and brief replacements must be sent alone.
If the task runs out of budget, it stops instead of asking the model to guess.

The worker checks permissions before each model request and again before
publishing a response. Changed evidence prevents a task from replaying stale
context or publishing a new result. Loss of access withholds dependent
questions and results. Revocation cannot recall data already admitted to a
request.
