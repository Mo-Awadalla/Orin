# Document pipeline benchmarks

The benchmark compares the pre-upgrade single worker at revision `19f0b63` with the current durable pipeline at one and two workers. Results are meaningful only when every configuration runs on the same CPU-only host from clean PostgreSQL, Redis, upload, and result volumes.

## What the driver verifies

Each configuration gets one warm-up document followed by batches of 10, 50, and 100 synthetic PDFs. The external HTTP driver records:

- revision and image identity, host CPU/RAM/OS, and dependency versions;
- fixture mix, configured worker count, and `concurrency_qualification` from committed attempt history;
- documents/minute, queue-drain time, and average/p95 processing and end-to-end latency;
- average/peak app-and-worker CPU and RSS;
- retries, failures, unique result identities, and successful PDF downloads.

Timing is informational. A run fails when the queue does not drain, a job fails, result identities are duplicated, or a successful document cannot be downloaded as a PDF.

Current RQ batches also fail unless their attempt history proves the configured concurrency. A two-worker batch needs completed attempts from two different jobs and two named workers that overlap for positive time. A one-worker batch needs one positive completed interval. The driver checks the upper bound across all worker-finished attempts, including retries. Intervals that only touch do not overlap. Missing or invalid records and recovery-closed attempts cannot prove the bound.

The raw JSON records the qualification `status`, any `reason`, the `peak_attempts` supported by the available evidence, and a `witness` when the batch proves the configured count or exceeds it. The witness includes the overlap window and each attempt's job ID, attempt number, worker, and UTC interval. `maximum_observed_concurrency` is a serial polling diagnostic, not a simultaneous count or a pass condition. A failed run does not report `documents_per_minute`.

Only the one-worker baseline at `19f0b63` may report `historical_unverified` without failing for missing attempt history. Its durable peak and witness are `null`. The baseline still reports measured timing when the remaining checks pass.

## Reproducible procedure

Run configurations sequentially on an otherwise idle host. Do not compare GitHub matrix artifacts as if they came from one physical host.

For the current revision, build once and run both concurrency settings. The commands use host port 15000 to avoid common local port-5000 conflicts:

```bash
docker compose down -v --remove-orphans
APP_PORT=15000 WORKER_CONCURRENCY=1 docker compose up -d --build --wait

for size in 10 50 100; do
  python3 scripts/benchmark_pipeline.py \
    --base-url http://localhost:15000 \
    --batch-size "$size" \
    --configured-concurrency 1 \
    --revision "$(git rev-parse HEAD)" \
    --image-digest "$(docker inspect --format='{{.Image}}' "$(docker compose ps -q app)")" \
    --output "benchmarks/raw/upgraded-one-worker-${size}.json"
done

docker compose down -v --remove-orphans
APP_PORT=15000 WORKER_CONCURRENCY=2 docker compose up -d --build --wait

for size in 10 50 100; do
  python3 scripts/benchmark_pipeline.py \
    --base-url http://localhost:15000 \
    --batch-size "$size" \
    --configured-concurrency 2 \
    --revision "$(git rev-parse HEAD)" \
    --image-digest "$(docker inspect --format='{{.Image}}' "$(docker compose ps -q app)")" \
    --output "benchmarks/raw/upgraded-two-workers-${size}.json"
done

docker compose down -v --remove-orphans
```

Run the baseline from a separate worktree after the upgraded stack is down. The baseline Compose file exposes port 3000 and already uses one worker:

```bash
benchmark_root="$(pwd)"
git worktree add ../Orin-baseline 19f0b63
cd ../Orin-baseline
docker compose down -v --remove-orphans
docker compose up -d --build

for size in 10 50 100; do
  python3 "$benchmark_root/scripts/benchmark_pipeline.py" \
    --base-url http://localhost:3000 \
    --batch-size "$size" \
    --configured-concurrency 1 \
    --revision 19f0b63 \
    --image-digest "$(docker inspect --format='{{.Image}}' "$(docker compose ps -q app)")" \
    --output "$benchmark_root/benchmarks/raw/baseline-one-worker-${size}.json"
done

docker compose down -v --remove-orphans
```

The driver supports both the baseline job response and the durable attempt-history response and writes baseline results directly into the current worktree. The synthetic fixtures are committed under `tests/fixtures/`; no real legal documents or third-party downloads are used.

The manual benchmark workflow measures the current revision at one and two workers and uploads raw JSON artifacts. It is useful for individual runs, but its matrix jobs are not a same-host baseline comparison.

## Score filing quality under scan degradation

Build the [fictional LaTeX packet](../tests/fixtures/intake_stress/packet.tex) and its labeled variants using the [fixture instructions and image credits](../tests/fixtures/intake_stress/PROVENANCE.md). Use one generated corpus for both revisions. Run each revision against an isolated database and storage volume on the same host, with the same worker count, model checkpoints and OCR settings. Warm each worker before timing.

From the checkout, with `E2E_API_KEY` set for the isolated stack, run:

```sh
python -m scripts.score_intake /path/to/corpus/manifest.json \
  --base-url http://127.0.0.1:15000 --output score.json
```

The report separates queue drain from output verification. Queue drain counts jobs that complete. It does not measure classification accuracy. `verified_correct_automatic_filings_per_minute` credits only documents that match the pre-scoring labels for type, vendor, simulated status, folder, filename, dates, review policy, visual evidence and downloaded bytes. Its denominator includes the serial detail and download checks. A referral to manual review earns no automatic-filing credit. `final` and `supporting` are simulated signature-mark routing targets, not legal-execution labels. Every specimen sets `legally_binding` to `false`. The scorer matches one-based labeled pages and normalized boxes one to one at intersection over union of at least 0.30. It rejects boxes omitted from the published detail response. Each nonzero exit keeps its scored report and indicates at least one case missed the automatic-filing contract.

These are matched variants of one fictional contract packet. They show how scan quality affects this workload. They do not predict the duration or accuracy of a fresh 10,000-document customer backlog.

## Test vendor and signature decisions on distinct documents

Use `benchmarks/filing_evidence` to build 80 fictional transactions across six contract families. Each transaction has one capture quality. Fetch 20 unmodified public SEC exhibits from [CUAD, by The Atticus Project](https://www.atticusprojectai.org/cuad/). `public_manifest.json` pins the source URLs and hashes. The vendor and execution annotations belong to this test, not to CUAD. The public exhibits keep their original content. Only fictional specimens use the [historical signature facsimiles](../tests/fixtures/intake_stress/PROVENANCE.md).

With ReportLab, Pillow and pypdfium2 installed, prepare one set for both revisions:

```sh
F=benchmarks/filing_evidence
python -m benchmarks.filing_evidence.controlled --output "$RUN/controlled"
python "$F/public_fetch.py" "$F/public_manifest.json" "$RUN/public"
cp "$F/public_manifest.json" "$RUN/public/manifest.json"
python -m benchmarks.filing_evidence.freeze "$RUN/corpus" "$RUN/controlled/manifest.json" "$RUN/public/manifest.json"
```

Scanned and mixed PDFs normalize PDFium's generated creation time and trailer ID before recording each byte hash. The text, raster data and page content remain covered by the ordinary SHA-256 manifest.

If a capture ends with errors, reconcile every input against the server and pass the receipt map with the same `--output` path. This appends reconciled rows to the existing journal and replaces only an error report for the same frozen manifest. A completed report or an error report not preserved in the journal is refused. Existing accepted-receipt files are kept unchanged.

Save the printed manifest digest as `PIN`. On each isolated stack, set `E2E_API_KEY`, `URL`, `REVISION` and `ARM`. Use the exact worker revision, local model weights and OCR settings. Send only the opaque filename and PDF bytes:

```sh
python -m benchmarks.filing_evidence.capture "$RUN/corpus/manifest.json" --base-url "$URL" \
  --revision "$REVISION" --pin-manifest "$PIN" --output "$RUN/$ARM.json"
python -m benchmarks.filing_evidence.score "$RUN/corpus/manifest.json" "$RUN/$ARM.json" "$RUN/$ARM-scores.json"
```

To see which individual signatures were kept, lost or gained, run `python -m benchmarks.filing_evidence.compare "$RUN/before-scores.json" "$RUN/after-scores.json" "$RUN/paired.json"`. The scores distinguish exact supplier names, reviewed abstentions, blank documents in `final`, matches to labeled ink and named electronic evidence. The joint measure covers vendor, signature evidence, review, routing and downloaded bytes. It does not grade dates, document type or legal validity. A single pass measures accuracy on this set, not sustained throughput.

For buyer-first, rotated party labels, ambiguous vendors, and ink outside signing fields, generate the separate [crossover controls](../tests/fixtures/filing_crossover/SOURCES.md) and capture each six-document set with `--expected-count 6`. Do not combine those development controls with the 100-document denominator.

## Measured comparison

No throughput claim is published until all nine comparison runs have been collected on the same host. Replace `pending` only with values computed from the checked-in raw JSON; never use estimates or results from different machines.

| Configuration | Batch | Docs/min | Avg / p95 processing | Avg / p95 E2E | Drain | Durable peak | Result |
|---|---:|---:|---:|---:|---:|---:|---|
| Baseline `19f0b63`, 1 worker | 10/50/100 | pending | pending | pending | pending | pending | pending |
| Upgraded, 1 worker | 10/50/100 | pending | pending | pending | pending | pending | pending |
| Upgraded, 2 workers | 10/50/100 | pending | pending | pending | pending | pending | pending |

Once measured, add this README bullet with the actual same-batch values: “Reworked document processing with bounded workers and idempotent retries, increasing throughput from X to Y documents per minute while preserving recoverable job state.”
