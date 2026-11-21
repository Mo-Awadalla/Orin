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
3. Apply migrations: `flask --app run.py db upgrade`.
4. Deploy app and worker with the same image and environment.
5. Smoke test:
   - admin login/token flow,
   - test upload,
   - job completion,
   - download token,
   - worker logs.
6. Rotate bootstrap credentials after first admin setup if no longer needed.

## 5. Rollback

- Keep the previous image tag available.
- Take database/storage backups before migrations.
- Roll back app and worker image together.
- If a migration is not reversible, restore from the backup taken before deployment.

## 6. Run proactive watches

A watch is a standing instruction over explicitly selected Orin documents. The
worker checks those documents after the user leaves. Results stay private to
the watch owner. The watch never edits a document or sends a message.

This worker requires PostgreSQL and a model endpoint that supports Chat
Completions with JSON output. Set `ORIN_WATCH_MODEL` and `ORIN_WATCH_API_KEY`
in the worker's environment. Set `ORIN_WATCH_BASE_URL` if you use a different
endpoint. The default is `https://api.openai.com/v1`.

The worker sends permitted document text and review notes to that endpoint.
Approve the provider for those records before starting the worker. Keep the
key in a secret manager. This version follows the application's tenant-level
document access rules. It does not add matter-level permissions.

Start the application and let it apply migrations before starting the watch
worker:

```bash
docker compose up -d --build
docker compose --profile watches up -d watch-worker
```

Outside Compose, apply the migrations and run
`flask --app run.py watches work`. Redis and the OCR worker still handle
document processing. Neither runs the watches.

Call `POST /api/v1/watches` with a user bearer token and a confirmed watch:

```json
{
  "instruction": "Tell me when a decision changes",
  "source_document_ids": [12, 19],
  "trigger": {"kind": "on_change"},
  "confirmed": true
}
```

An `on_change` watch records a baseline before reporting changes. It compares
the latest saved document state and can miss intermediate edits between checks.
To run on the clock even when no source changes, provide a weekly trigger such
as `{"kind":"weekly","weekday":4,"time":"09:00","timezone":"America/New_York"}`.
Monday is `0`. Friday is `4`. A weekly watch skips a local time that does not
exist on a daylight-saving transition and runs once if the time repeats.

Read private results at `GET /api/v1/watches/<id>/runs`. An incomplete check
does not mean nothing changed. Stop the watch and block access to its prior
results with `POST /api/v1/watches/<id>/revoke`. The watch cannot recall data
already sent to the configured model or previously read by the user.

The worker needs completed, scanned documents with readable text. Each watch
accepts up to 16 documents and 32 KiB of combined source data per scan. A
failed or incomplete weekly check retries once after a minute in the same
scheduled slot. A change watch waits a minute after failed or incomplete
checks instead of repeating requests on every poll.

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
| `POST /api/v1/agent/tasks/<id>/sources/<document_id>/revoke` | Withdraw the task's access to a selected source. |

The worker allows up to 16 selected documents and 12 model calls per task,
including calls repeated after a restart. It returns at most six search
matches per call. If the task runs out of budget, it stops instead of asking
the model to guess.

The worker checks permissions before each model request and again before
publishing a response. If selected evidence changes or is revoked, the task
can stop rather than replay stale context. Dependent questions and results
are withheld. Revocation cannot recall data already admitted to a request.
