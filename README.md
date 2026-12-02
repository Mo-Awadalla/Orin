# Orin

Orin is a proactive AI agent for legal teams. Give it a standing instruction
and choose what it may read and do. Orin follows up when the work changes or
a deadline approaches, without waiting for a fresh prompt. It shows its
sources, asks when a decision is needed, and stays quiet when nothing needs
attention. You can inspect its work and revoke its authority.

## What Orin is built to do

Suppose a signed amendment changes a contract's notice deadline. Orin's goal
is to show which clause changed, cite both versions, and flag the reminder
that now needs review. If the documents disagree, Orin should ask which one
governs. An approval for the old reminder does not authorize a different one.
Orin should remember when the issue is resolved so it does not keep alerting
the lawyer about it.

Contract deadlines and private meeting briefs are examples of what the same
agent can handle, not separate products. The priority is reliable follow-through
inside the tools legal teams already use. Teams is a candidate interface.
The legal writing harness comes later, after research with practitioners.
The default for new documents will be LaTeX where the recipient's workflow
allows it. Revisions should preserve the format required for review or redlines.

## What works today

- **Document processing.** Orin extracts text and contract metadata, organizes
  files, and makes processed documents searchable.
- **Agent and watches on `main`.** A signed-in user can start a read-only agent
  task or confirm a watch over selected Orin documents. The agent can look up
  passages, ask a question, resume after an answer, and return a cited result.
  Watches can check for changes or run weekly.
- **Shared watch and agent runtime in review.** [PR #11](https://github.com/Mo-Awadalla/Orin/pull/11)
  makes a watch wake the same agent as a direct request. A live-model run used
  fictional records to verify two successive changes, citations from both
  versions, preservation of older reports, and watch revocation. Teams delivery,
  calendar updates, and other external actions are not part of that proof.

## Run locally with Docker

Authenticate with GitHub before cloning this private repository:

```bash
git clone https://github.com/Mo-Awadalla/Orin.git
cd Orin
docker compose up --build
```

Open [localhost:5000](http://localhost:5000) and sign in with the configured
bootstrap account to upload a document. The default stack starts document
processing. See the [deployment guide](docs/deployment.md) for setup and, on
`main`, the optional watch and headless agent workers. Use fictional documents
until the model endpoint is approved for your legal data.

If you move an existing checkout, keep its Compose project name with
`docker compose -p <existing-project> up --build` to reuse its volumes.
See the deployment guide before changing database or storage settings.
By default, Compose uses the checkout directory name as the project name.

## Document processing features

- **Document classification.** Orin can identify an MSA, SOW, NDA, purchase order, amendment, or license. It determines document type separately from the supplier. A document can identify a supplier even if its title is unclear.
- **Execution-status routing.** A named electronic signing event or corroborated ink in an execution field can route a file to `_final`. An unresolved detector proposal stays in `_supporting` and requires review unless other signature evidence confirms execution. Filing status does not prove legal execution.
- **Smart Naming** — `K_VendorName_documentType_001.pdf` or `YYYYMMDD_Vendor_Original.pdf`
- **Folder organization.** Imports file documents into each vendor's `_final` or `_supporting` folder. The next import skips those output folders. In flat mode, the organizer uses its metadata sidecars to recognize unchanged outputs.
- **Date Extraction** — effective, expiration, renewal, and review dates from content
- **Contract Lifecycle Dashboard** — surfaces overdue and upcoming expiration, renewal, review, and termination dates
- **Full-Text Contract Search** — searches filenames, vendors, and persisted extracted document text
- **Vendor matching.** Orin looks for the party the document identifies as supplying the goods, services, or rights. Filenames and folder names do not identify the supplier. If Orin cannot ground a unique supplier in the document, the vendor stays `Unknown` and the upload requires review.
- **Pluggable OCR Backends** — Tesseract (default, local) or NVIDIA (NeMo / Triton / TAO, stub ready)
- **Retention Category Mapping** — auto-assigns retention policies (long_term, indefinite, short_term, tied_to_parent)
- **REST API** — upload documents, poll job status, retrieve metadata (type, vendor, execution status, dates, retention category, generated filename)
- **PostgreSQL persistence** — all document records stored with checksum, file size, and full metadata
- **Docker-ready** — single `docker compose up` spins up the app + database

## Benchmarks

The repository includes an external API-to-worker benchmark for the pre-upgrade single-worker revision and the current bounded worker pipeline. See [benchmarks/README.md](benchmarks/README.md) for the same-host procedure, correctness criteria, raw JSON schema, and pending measured comparison. Throughput numbers are intentionally not claimed until the complete baseline/one-worker/two-worker matrix has been measured on one host.

## Manual Install

```bash
git clone https://github.com/Mo-Awadalla/Orin.git
cd Orin
pip install -r requirements.txt
```

### Quick local development (no Docker)

For the fastest non-Docker loop, run the Flask app with SQLite:

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
DATABASE_URL=sqlite:///orin.db \
UPLOAD_FOLDER=./uploads \
PROCESSED_FOLDER=./processed \
SECRET_KEY=dev-local-secret \
.venv/Scripts/python run.py
```

Open `http://localhost:5000`. Build the React app first if you want Flask to serve the latest frontend:

```bash
cd frontend
npm ci
npm run build
cd ..
```

SQLite is for local development only. Use PostgreSQL for shared environments and pilots.

### Production and pilot environment guidance

Local development can use SQLite and local `uploads/` / `processed/` folders. Do not use those defaults for shared pilots or production.

Before sharing an instance, set explicit environment values:

```bash
SECRET_KEY=<strong-random-secret>
API_KEY=<private-pilot-api-key>
DOWNLOAD_TOKEN_TTL_SECONDS=300
RATE_LIMIT_ENABLED=1
RATE_LIMIT_AUTH_PER_MINUTE=10
RATE_LIMIT_UPLOAD_PER_MINUTE=30
CORS_ORIGINS=https://your-domain.example
DATABASE_URL=postgresql://user:password@db:5432/orin
UPLOAD_FOLDER=/srv/orin/uploads
PROCESSED_FOLDER=/srv/orin/processed
JOB_BACKEND=rq
REDIS_URL=redis://localhost:6379/0
AUTO_CREATE_DB=0
```

Browser users should sign in through `POST /api/v1/auth/login`; the React app stores the returned bearer token and sends it on API requests. Do not embed `API_KEY` values in frontend builds. `API_KEY` is only for private server-to-server or scripted API clients that can keep the key secret and send `X-API-Key: API_KEY_VALUE` or `Authorization: Bearer API_KEY_VALUE`.

Avoid committing `.env` files or uploaded/processed documents.

Use database migrations instead of startup table creation, and run the web app behind a production WSGI server with the worker as a separate process:

```bash
AUTO_CREATE_DB=0 flask --app run.py db upgrade
JOB_BACKEND=rq gunicorn --bind 0.0.0.0:5000 --workers 2 --threads 4 --timeout 120 run:app
AUTO_CREATE_DB=0 python -m orin.app.worker
```

The worker command is a supervisor. It keeps exactly `WORKER_CONCURRENCY` RQ workers alive (default `2`), preloads one RF-DETR intake pipeline in each worker, enables the RQ scheduler, and restarts workers that exit unexpectedly. Jobs have three total attempts with 10- and 60-second retry delays and a default 900-second timeout.

### Job recovery and operations

Durable jobs move through `pending → queued → processing → completed`. A transient storage, connection, or timeout failure schedules a retry. Corrupt documents and deterministic extraction errors fail immediately. Attempts heartbeat every 15 seconds and own a 90-second lease. An expired heartbeat alone does not authorize redispatch. Reconciliation leaves registered executions and scheduled retries to RQ. It reports unowned started records as `orphaned` and unreadable broker state as `broker_unavailable`; neither is treated as a missing delivery.

The uploaded source remains immutable in `source_storage_key`. Results publish separately to a deterministic document-ID location in `result_storage_key`; `stored_path` continues to point to the downloadable file for API compatibility. Duplicate uploads remain distinct documents, while duplicate execution of one job is idempotent.

Operational commands:

```bash
flask --app run.py jobs reconcile
flask --app run.py jobs retry <failed-job-id>
flask --app run.py jobs health
```

Admins can also redrive a failed job with `POST /api/v1/jobs/<id>/retry`. A new child inherits its parent's correlation ID. If the document already has an active job, redrive returns that job instead. A completed, reviewed document cannot be reopened by retrying an older failure. `GET /api/v1/jobs/<id>` reports queue and retry timing, failure kind, RQ ID, duration, lineage, and attempt history. RQ delivery numbers can skip in that history when a delivery failed before it could claim the job in PostgreSQL.

`/healthz` is dependency-free process liveness. `/readyz` checks PostgreSQL, Redis, writable storage, and a current worker heartbeat advertising OCR and signature capabilities. `/metrics` exposes PostgreSQL/Redis-derived Prometheus queue depth, scheduled depth, active jobs, configured/ready workers, duration histogram, retries, and cumulative terminal outcomes. Metric labels deliberately exclude tenants, filenames, document IDs, and correlation IDs.

Logs are JSON on stdout for job lifecycle events and carry only low-risk identifiers and execution telemetry; document text, party names, credentials, and full paths are excluded.

The Docker image defaults to `gunicorn` instead of Flask's development server. `docker compose up --build` also runs the database migration before starting `gunicorn`, and disables startup table creation in the app and worker containers with `AUTO_CREATE_DB=0`.

### Customer-readiness features

The app includes the first customer-grade controls beyond the private API key gate:

- User accounts with tenant scoping and roles: `admin`, `reviewer`, `user`.
- Bootstrap the first admin with `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` before first startup.
- Login endpoint: `POST /api/v1/auth/login`; use the returned bearer token for API calls.
- Browser downloads should mint a short-lived token with `POST /api/v1/documents/<id>/download-token`, then call `GET /api/v1/documents/<id>/download?download_token=...`.
- Basic in-memory per-client rate limits cover login and upload endpoints for single-process private pilots/tests.
- Baseline security headers are applied to every Flask response (CSP, nosniff, referrer, frame, and permissions policies).
- Manual review/correction endpoint and UI on the document detail page.
- Audit trail events for login, upload, processing, and manual updates.
- Built-in malware scanning for empty/EICAR files, plus optional `MALWARE_SCANNER=clamav`.
- Object storage abstraction with `STORAGE_BACKEND=s3` when `boto3` and AWS credentials are configured.
- Redis/RQ worker process via `python -m orin.app.worker` and docker-compose `worker` service.

### Prerequisites

**Tesseract OCR + Poppler** (required for PDF text extraction):
```bash
# macOS
brew install tesseract poppler

# Ubuntu/Debian
sudo apt-get install tesseract-ocr poppler-utils

# Windows — download from https://github.com/UB-Mannheim/tesseract/wiki
# Then set the path in .env: TESSERACT_PATH=C:\\Program Files\\Tesseract-OCR\\tesseract.exe
```

**NVIDIA OCR** (interface only; implementation still required before use):
```bash
# The backend intentionally reports unavailable until image_to_text/pdf_to_text
# are implemented with a real NVIDIA client.
export OCR_BACKEND=nvidia
export NVIDIA_API_KEY=nvapi-your-key-here
```

## Configuration

Copy the example env file and fill in your values:

```bash
cp .env.example .env
```

Key variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `OCR_BACKEND` | `tesseract` | `tesseract` or `nvidia` |
| `NVIDIA_API_KEY` | — | Your NVIDIA API key (required only if `OCR_BACKEND=nvidia`) |
| `NVIDIA_API_BASE_URL` | `https://integrate.api.nvidia.com/v1` | NVIDIA API endpoint |
| `NVIDIA_OCR_MODEL` | `nvidia/nemotron-ocr-v2` | Model identifier |
| `TESSERACT_PATH` | auto-detect | Override Tesseract binary path |
| `POPLER_PATH` | auto-detect | Override Poppler binary path (pdf2image) |
| `DOWNLOAD_TOKEN_TTL_SECONDS` | `300` | Seconds before signed document download tokens expire |
| `RATE_LIMIT_ENABLED` | `1` | Enable in-memory login/upload rate limiting |
| `RATE_LIMIT_AUTH_PER_MINUTE` | `10` | Login attempts allowed per client per window |
| `RATE_LIMIT_UPLOAD_PER_MINUTE` | `30` | Upload attempts allowed per client per window |

`.env` is gitignored — never commit it.

## Web API

Start the server:

```bash
docker compose up       # Docker
# or
python run.py           # Manual — requires PostgreSQL running
```

**Upload a document:**
```bash
curl -X POST http://localhost:5000/api/v1/upload \
  -H "Authorization: Bearer REPLACE_WITH_LOGIN_TOKEN" \
  -F "file=@/path/to/contract.pdf"
```

Response:
```json
{"id": 1, "job_id": 1, "status": "pending", "job_status": "completed"}
```

**Mint a browser download token and download:**
```bash
curl -s -X POST http://localhost:5000/api/v1/documents/1/download-token \
  -H "Authorization: Bearer REPLACE_WITH_LOGIN_TOKEN" > download-token.json
# Copy the download_token value from download-token.json into the URL below.
curl -L "http://localhost:5000/api/v1/documents/1/download?download_token=REPLACE_WITH_DOWNLOAD_TOKEN" -o contract.pdf
```

**Check job status:**
```bash
curl http://localhost:5000/api/v1/jobs/1 \
  -H "Authorization: Bearer PASTE_LOGIN_TOKEN"
```

Response:
```json
{
  "id": 1,
  "original_name": "contract.pdf",
  "status": "completed",
  "document_type": "MSA",
  "vendor": "Acme Corp",
  "execution_status": "executed",
  "effective_date": "2024-01-01",
  "expiration_date": "2026-12-31",
  "retention_category": "long_term",
  "generated_filename": "K_AcmeCorp_MasterServiceAgreement_001.pdf",
  "created_at": "2026-05-24T10:00:00"
}
```

## CLI Usage

```python
from orin import DocumentProcessor

processor = DocumentProcessor("/path/to/contracts")
processor.process_contracts_enhanced()
processor.print_summary()
```

### With NVIDIA OCR

```python
from orin import DocumentProcessor
from orin.backends import NvidiaOCRBackend

ocr = NvidiaOCRBackend()
processor = DocumentProcessor("/path/to/contracts", ocr_backend=ocr)
processor.process_contracts_enhanced()
```

Or set the env var:
```bash
export OCR_BACKEND=nvidia
export NVIDIA_API_KEY=nvapi-your-key-here
python your_script.py
```

### Sort files by year

```python
processor = DocumentProcessor("/path/to/contracts")
processor.sort_files_by_year("/path/to/archive", year_threshold=2017)
```

## Project Structure

```
Orin/
├── orin/              # Main package
│   ├── config.py              # Centralized config (env vars, constants)
│   ├── processor.py           # DocumentProcessor orchestrator
│   ├── extractors.py          # TextExtractor (PDF, DOCX, TXT + OCR)
│   ├── classifiers.py         # DocumentTypeClassifier + DocumentStatusClassifier
│   ├── dates.py               # DateExtractor
│   ├── vendors.py             # Supplier attribution from source party roles
│   ├── intake.py              # DocumentIntake pipeline (stateless)
│   ├── storage.py             # StorageBackend abstraction
│   ├── utils.py               # File ops, naming, hashing
│   ├── run.py                 # Flask app entry point
│   └── backends/              # Pluggable OCR backends
│       ├── base.py            # OCRBackend ABC
│       ├── tesseract.py       # Tesseract + pdf2image
│       ├── nvidia.py          # NVIDIA OCR stub
│       └── rfdetr_signature.py # RF-DETR visual signature detector
├── orin/app/          # Flask web application
│   ├── __init__.py            # create_app() factory
│   ├── config_loader.py       # Env var → Flask config
│   ├── extensions.py          # Flask-SQLAlchemy db instance
│   ├── models.py              # Document SQLAlchemy model
│   ├── main/routes.py         # Main blueprint routes
│   ├── api/routes.py          # Upload + job status API
│   └── processors/
│       └── worker.py           # Background document processor
├── models/                    # RF-DETR checkpoint
├── tests/                     # Pytest suite
├── benchmarks/                # Reproducible benchmark procedure and raw JSON
├── scripts/benchmark_pipeline.py # External HTTP benchmark driver
├── Dockerfile                 # Container definition
├── docker-compose.yml         # App + PostgreSQL orchestration
├── .env.example               # Env var template
├── requirements.txt          # Dependencies
└── README.md                  # This file
```

## Running Tests

```bash
pytest tests/ -v
```

Coverage report:
```bash
pytest tests/ --cov=orin --cov-report=term-missing
```

The default suite keeps unit tests fast, while `tests/e2e/test_real_pipeline.py` exercises real HTTP, PostgreSQL, Redis/RQ, Tesseract, Poppler, RF-DETR, storage, metadata, and downloads when `RUN_REAL_E2E=1`. Nightly workflows add worker-loss recovery and 10/50/100-document queue drains. See [benchmarks/README.md](benchmarks/README.md) for performance runs.

### Optional frontend Playwright e2e smoke

A lightweight Playwright scaffold lives under `frontend/e2e`. It is optional and is not wired into CI because browser installation and a running backend/frontend add setup cost.

Install the browser once:

```bash
cd frontend
npm run e2e:install
```

Run against an already running backend and frontend:

```bash
# terminal 1: backend, for example http://127.0.0.1:5000
# terminal 2: frontend, optionally point Vite's /api proxy at the backend
cd frontend
VITE_API_PROXY_TARGET=http://127.0.0.1:5000 npm run dev -- --host 127.0.0.1

# terminal 3: Playwright
cd frontend
E2E_BASE_URL=http://127.0.0.1:5173 \
E2E_API_URL=http://127.0.0.1:5000 \
E2E_ADMIN_EMAIL=admin@example.com \
E2E_ADMIN_PASSWORD=password123 \
npm run e2e
```

`E2E_BASE_URL` (or `BASE_URL`) controls the browser target. `E2E_API_URL` (or `API_URL`) controls direct API checks for job/detail/download assertions. The authenticated upload flow is skipped unless admin credentials are supplied; the protected-route redirect smoke still runs. If you want Playwright to start the Vite server for you, set `E2E_START_FRONTEND=1`.

## Design Decisions

This system was productized from a script originally built for processing large volumes of legal contracts containing privileged party names, signatures, and sensitive terms. The architecture reflects lessons learned from that domain:

- **Document type, supplier and execution are separate decisions.** An unambiguous opening heading can establish a supported type. A recognized outside document, such as an invoice with a number and amount due, goes to review. A suggested type from the filename, rules, or local model requires review when the source does not establish the type. Source party roles determine the supplier regardless of document title. Orin uses the PDF text layer when it contains the document body and uses OCR for scans. Signature analysis inspects trailing pages and a bounded number of earlier pages with execution fields. The same evidence determines routing and appears in the document detail. Orin does not verify cryptographic signatures or whether every required party executed the document.

- **Local document processing.** The default OCR, classification, and signature detection run locally. Model-backed agent features are separate and can send authorized evidence to the configured endpoint.

- **Runs on commodity hardware** — No GPU required. Tesseract OCR runs on CPU. RF-DETR works with CPU-only PyTorch (the Docker image ships the CPU wheel). The system is designed to work on a standard laptop or a modest cloud VM.

- **Pluggable backend architecture** — The `OCRBackend` abstract base class and `NvidiaOCRBackend` stub are wired so you can swap in a GPU-backed OCR backend without touching the pipeline. Same pattern for storage: swap `LocalStorageBackend` for S3 or GCS with zero pipeline changes.

- **Retention category mapping.** Orin applies a retention policy only when the source establishes a supported type. Otherwise, retention requires review.

- **Stateless intake pipeline.** `DocumentIntake.analyze(file_path, original_name=...)` returns a `DocumentRecord`. The original name can inform type and date fallbacks, not vendor identity. The caller moves files and persists metadata.

## Document Types

| Type | Abbreviation | Description |
|------|-------------|-------------|
| MSA | AGMT | Master Service Agreement |
| SOW | AGMT | Statement of Work |
| NDA | AGMT | Non-Disclosure Agreement |
| PO | K | Purchase Order |
| AMD | AMD | Amendment |
| LICENSE | K | License Agreement |
| CONTRACT | K | General Contract |

## Retention Categories

| Category | Document Types | Duration |
|----------|---------------|----------|
| `long_term` | MSA / Contract / Agreement (with expiration) | 7+ years |
| `indefinite` | NDA, License | Permanent |
| `contracts` | SOW | Tied to parent MSA |
| `short_term` | PO, Invoice | 3-7 years |
| `tied_to_parent` | Amendment | Same as parent |
| `review_required` | Unknown / uncategorized | Manual review |

## Known Limitations

- **Execution status detection combines regex + visual ML** — The system uses two signals: (1) deterministic regex scans extracted text for execution-language keywords ("in witness whereof", signature blocks, e-signature platform markers) to classify a document as executed or supporting, and (2) RF-DETR (a fine-tuned computer vision model) detects handwritten signature strokes in document images for a second confidence layer. RF-DETR requires the checkpoint at `models/checkpoint_best_total.pth` — if unavailable the system falls back to regex-only mode. The regex layer cannot distinguish between a draft that mentions signatures and a fully executed contract; visual detection helps close that gap but is not definitive on its own.

- **CPU model cost** — Real integration tests use Tesseract, Poppler, and RF-DETR and are intentionally separated from the fast unit lane. Nightly recovery/load tests can take substantially longer on CPU-only runners.

- **NVIDIA backend is a stub** — The `NvidiaOCRBackend` class has the interface wired but the actual API calls are not implemented. Fill in `image_to_text()` and `pdf_to_text()` with your NVIDIA API client when ready.

## License

MIT
