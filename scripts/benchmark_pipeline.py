"""External, revision-independent HTTP benchmark driver for Orin."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import statistics
import subprocess
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

BASELINE_REVISIONS = {"19f0b63", "19f0b632f143bacfc68eed2cde019c88e59aaf7f"}
ATTEMPT_STATUSES = {"completed", "failed", "retry_scheduled", "abandoned"}


@dataclass(frozen=True, slots=True)
class AttemptInterval:
    job_id: int
    number: int
    worker: str
    status: str
    started: datetime
    finished: datetime


def _utc_timestamp(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("expected an ISO timestamp")
    timestamp = datetime.fromisoformat(value)
    # The durable API can omit the UTC offset when serializing database timestamps.
    return timestamp.astimezone(timezone.utc) if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)


def _attempt_intervals(job):
    history = job.get("attempt_history")
    if history is None:
        raise ValueError("missing_attempt_history")
    count = job.get("attempts")
    if not isinstance(history, list) or type(count) is not int or count < 1 or len(history) != count:
        raise ValueError("invalid_attempt_history")

    previous_finish = None
    for expected_number, attempt in enumerate(history, 1):
        if not isinstance(attempt, dict):
            raise ValueError("invalid_attempt_history")
        number = attempt.get("attempt_number")
        if type(number) is not int or number != expected_number:
            raise ValueError("invalid_attempt_number")
        status = attempt.get("status")
        if not isinstance(status, str) or status not in ATTEMPT_STATUSES:
            raise ValueError("invalid_attempt_status")
        if number < count:
            allowed = status in ("retry_scheduled", "abandoned")
        elif job["status"] == "completed":
            allowed = status == "completed"
        else:
            allowed = status in ("failed", "abandoned")
            if job.get("failure_kind") == "delivery_failed":
                allowed |= status == "retry_scheduled"
        if not allowed:
            raise ValueError("invalid_attempt_status")
        worker = attempt.get("worker")
        if not isinstance(worker, str) or not worker or worker != worker.strip():
            raise ValueError("invalid_worker_identity")
        try:
            started = _utc_timestamp(attempt.get("started_at"))
            finished = _utc_timestamp(attempt.get("finished_at"))
        except (ValueError, OverflowError) as exc:
            raise ValueError("invalid_attempt_endpoints") from exc
        if finished < started:
            raise ValueError("invalid_attempt_endpoints")
        if previous_finish is not None and started < previous_finish:
            raise ValueError("invalid_attempt_chronology")
        previous_finish = finished
        yield AttemptInterval(job["id"], number, worker, status, started, finished)


def _overlap_witness(intervals):
    return {
        "started_at": max(interval.started for interval in intervals).isoformat(),
        "finished_at": min(interval.finished for interval in intervals).isoformat(),
        "attempts": [
            {
                "job_id": interval.job_id,
                "attempt_number": interval.number,
                "worker": interval.worker,
                "started_at": interval.started.isoformat(),
                "finished_at": interval.finished.isoformat(),
            }
            for interval in intervals
        ],
    }


def qualify_concurrency(results, submitted_job_ids, configured_concurrency, revision):
    """Qualify a batch using only committed processing-attempt evidence."""
    report = {
        "method": "durable_attempt_intervals",
        "status": "unverifiable",
        "reason": None,
        "peak_attempts": None,
        "witness": None,
    }
    if any(type(job_id) is not int or job_id < 1 for job_id in submitted_job_ids):
        return {**report, "reason": "invalid_job_records"}
    expected_ids = set(submitted_job_ids)
    if not expected_ids or len(expected_ids) != len(submitted_job_ids) or len(results) != len(expected_ids):
        return {**report, "reason": "invalid_job_records"}
    observed_ids = set()
    for job in results:
        if not isinstance(job, dict):
            return {**report, "reason": "invalid_job_records"}
        job_id = job.get("id")
        if (type(job_id) is not int or job_id not in expected_ids or job_id in observed_ids
                or job.get("status") not in ("completed", "failed")):
            return {**report, "reason": "invalid_job_records"}
        observed_ids.add(job_id)
        if job.get("backend") != "rq":
            return {**report, "reason": "unsupported_backend", "job_id": job_id}

    if (revision in BASELINE_REVISIONS and configured_concurrency == 1
            and all("attempt_history" not in job and "rq_job_id" not in job for job in results)):
        return {**report, "status": "historical_unverified", "reason": "missing_attempt_history"}

    intervals = []
    has_abandoned = False
    for job in results:
        try:
            for interval in _attempt_intervals(job):
                if interval.status == "abandoned":
                    has_abandoned = True
                elif interval.started < interval.finished:
                    intervals.append(interval)
        except ValueError as exc:
            return {**report, "reason": str(exc), "job_id": job["id"]}

    events = sorted(
        (timestamp, entering, index)
        for index, interval in enumerate(intervals)
        for timestamp, entering in ((interval.started, True), (interval.finished, False))
    )
    active = {}
    peak = 0
    peak_at = None
    witness = None
    conflicting_overlap = False
    # False (finish) sorts before True (start) at the same time: intervals are half-open.
    for timestamp, entering, index in events:
        if not entering:
            del active[index]
            continue
        active[index] = intervals[index]
        if len(active) > peak:
            peak, peak_at = len(active), timestamp
        if len(active) != configured_concurrency or peak > configured_concurrency:
            continue
        workers = {interval.worker for interval in active.values()}
        job_ids = {interval.job_id for interval in active.values()}
        if len(workers) != len(active) or len(job_ids) != len(active):
            conflicting_overlap = True
        elif witness is None and all(interval.status == "completed" for interval in active.values()):
            witness = _overlap_witness(active.values())

    if peak > configured_concurrency:
        at_peak = [interval for interval in intervals if interval.started <= peak_at < interval.finished]
        return {**report, "status": "exceeded_configured", "peak_attempts": peak,
                "witness": _overlap_witness(at_peak)}
    if has_abandoned:
        return {**report, "reason": "abandoned_attempt_has_no_worker_finish"}
    if conflicting_overlap:
        return {**report, "reason": "overlapping_job_or_worker"}
    if witness is None:
        return {**report, "status": "below_configured", "reason": "no_completed_overlap", "peak_attempts": peak}
    return {**report, "status": "verified", "peak_attempts": peak, "witness": witness}


def _latency_summary(values):
    if not values or None in values:
        return None
    return {"average": statistics.mean(values), "p95": percentile(values, 0.95)}


def percentile(values, fraction):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(len(ordered) * fraction + 0.999) - 1))]


def parse_bytes(value):
    match = re.fullmatch(r"([0-9.]+)\s*([A-Za-z]+)", value.strip())
    if not match:
        raise ValueError(f"unrecognized byte value: {value}")
    number, unit = match.groups()
    factors = {"B": 1, "kB": 1000, "KB": 1000, "KiB": 1024, "MB": 1000**2, "MiB": 1024**2,
               "GB": 1000**3, "GiB": 1024**3}
    return float(number) * factors.get(unit, 1)


def monitor_containers(stop, samples):
    while not stop.wait(1):
        try:
            rows = []
            for service in ("app", "worker"):
                output = subprocess.check_output(
                    ["docker", "compose", "stats", "--no-stream", "--format", "json", service], text=True
                )
                rows.extend(json.loads(line) for line in output.splitlines() if line.strip())
            cpu = sum(float(row["CPUPerc"].rstrip("%")) for row in rows)
            rss = sum(parse_bytes(row["MemUsage"].split("/")[0].strip()) for row in rows)
            samples.append((cpu, rss))
        except (FileNotFoundError, subprocess.SubprocessError, KeyError, ValueError, json.JSONDecodeError):
            return


def dependency_versions():
    code = (
        "import importlib.metadata as m, json; "
        "print(json.dumps({p:m.version(p) for p in "
        "['rq','redis','Flask','SQLAlchemy','pdfplumber','pytesseract','pdf2image','rfdetr','torch']}))"
    )
    try:
        return json.loads(subprocess.check_output(
            ["docker", "compose", "exec", "-T", "app", "python", "-c", code], text=True
        ))
    except (FileNotFoundError, subprocess.SubprocessError, json.JSONDecodeError):
        return {"python": platform.python_version()}


def processing_seconds(job):
    """Read processing time from both the baseline and durable-job APIs."""
    if "attempt_history" in job:
        history = job["attempt_history"]
        if not isinstance(history, list) or not history:
            return None
        durations = [attempt.get("duration_ms") for attempt in history if isinstance(attempt, dict)]
        if len(durations) != len(history) or any(type(duration) is not int or duration < 0 for duration in durations):
            return None
        return sum(durations) / 1000
    try:
        started = _utc_timestamp(job.get("started_at"))
        finished = _utc_timestamp(job.get("finished_at"))
    except (ValueError, OverflowError):
        return None
    return (finished - started).total_seconds() if finished >= started else None


def result_identity(job):
    """Return the strongest result identity exposed by the target revision."""
    document = job["document"]
    return (
        document.get("result_storage_key")
        or document.get("generated_filename")
        or f"document-{document['id']}"
    )


class Client:
    def __init__(self, base_url, api_key):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def call(self, path, method="GET", body=None, content_type=None):
        headers = {"X-API-Key": self.api_key, "X-Correlation-ID": str(uuid.uuid4())}
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(self.base_url + path, method=method, data=body, headers=headers)
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read()
            return json.loads(data) if data else None

    def upload(self, path):
        boundary = f"----benchmark-{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
            "Content-Type: application/pdf\r\n\r\n"
        ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        return self.call("/api/v1/upload", "POST", body, f"multipart/form-data; boundary={boundary}")

    def download(self, document_id):
        request = urllib.request.Request(
            self.base_url + f"/api/v1/documents/{document_id}/download",
            headers={"X-API-Key": self.api_key, "X-Correlation-ID": str(uuid.uuid4())},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()


def wait_batch(client, jobs, timeout):
    pending = dict(jobs)
    finished = {}
    maximum_active = 0
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        active = 0
        for job_id, uploaded_at in list(pending.items()):
            job = client.call(f"/api/v1/jobs/{job_id}")
            if job["status"] == "processing":
                active += 1
            if job["status"] in {"completed", "failed"}:
                job["end_to_end_seconds"] = time.monotonic() - uploaded_at
                finished[job_id] = job
                del pending[job_id]
        maximum_active = max(maximum_active, active)
        if pending:
            time.sleep(1)
    if pending:
        raise RuntimeError(f"queue did not drain: {len(pending)} jobs remain")
    return list(finished.values()), maximum_active


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:5000")
    parser.add_argument("--api-key", default=os.environ.get("E2E_API_KEY", "change-me-in-production"))
    parser.add_argument("--batch-size", type=int, choices=(10, 50, 100), required=True)
    parser.add_argument("--configured-concurrency", type=int, choices=(1, 2), required=True)
    parser.add_argument("--revision")
    parser.add_argument("--image-digest", default="unknown")
    parser.add_argument("--timeout", type=int, default=7200)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    revision = args.revision or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    client = Client(args.base_url, args.api_key)
    fixture_dir = Path(__file__).parents[1] / "tests" / "fixtures"
    fixtures = [fixture_dir / "Synthetic_Acme_LLC_scanned_signed_MSA.pdf",
                fixture_dir / "Synthetic_Acme_LLC_scanned_unsigned_agreement.pdf"]

    # Identical warm-up for each implementation/concurrency configuration.
    warmup = client.upload(fixtures[0])
    wait_batch(client, {warmup["job_id"]: time.monotonic()}, args.timeout)
    batch_started = time.monotonic()
    resource_samples = []
    monitor_stop = threading.Event()
    monitor = threading.Thread(target=monitor_containers, args=(monitor_stop, resource_samples), daemon=True)
    monitor.start()
    jobs = {}
    submitted_job_ids = []
    for index in range(args.batch_size):
        uploaded = client.upload(fixtures[index % len(fixtures)])
        job_id = uploaded["job_id"]
        if job_id == warmup["job_id"]:
            raise RuntimeError("measured batch reused the warm-up job ID")
        submitted_job_ids.append(job_id)
        jobs[job_id] = time.monotonic()
    results, maximum_active = wait_batch(client, jobs, args.timeout)
    drain_seconds = time.monotonic() - batch_started
    monitor_stop.set()
    monitor.join(timeout=2)
    if not resource_samples:
        raise RuntimeError("no Docker resource samples were collected for app and worker")

    qualification = qualify_concurrency(results, submitted_job_ids, args.configured_concurrency, revision)
    admissible = qualification["status"] in {"verified", "historical_unverified"}
    successful = [job for job in results if job["status"] == "completed"]
    processing = [processing_seconds(job) for job in results] if admissible else []
    e2e = [job["end_to_end_seconds"] for job in results]
    result_keys = [result_identity(job) for job in successful]
    counts = [job.get("attempts") for job in results]
    retries = sum(max(0, count - 1) for count in counts) if all(
        type(count) is int and count >= 0 for count in counts
    ) else None
    download_failures = []
    for job in successful:
        try:
            content = client.download(job["document"]["id"])
            if not content.startswith(b"%PDF"):
                download_failures.append({"document_id": job["document"]["id"], "error": "invalid_pdf"})
        except Exception as exc:
            download_failures.append({"document_id": job["document"]["id"], "error": exc.__class__.__name__})
    failed = len(results) - len(successful)
    unique_results = len(set(result_keys))
    passed = admissible and not (failed or download_failures or len(result_keys) != unique_results)
    report = {
        "revision": revision,
        "image_digest": args.image_digest,
        "host": {
            "cpu_count": os.cpu_count(),
            "ram_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") if hasattr(os, "sysconf") else None,
            "os": platform.platform(),
        },
        "dependency_versions": dependency_versions(),
        "fixture_mix": {fixtures[0].name: (args.batch_size + 1) // 2, fixtures[1].name: args.batch_size // 2},
        "configured_concurrency": args.configured_concurrency,
        "batch_size": args.batch_size,
        "documents_per_minute": len(successful) / drain_seconds * 60 if passed else None,
        "processing_latency_seconds": _latency_summary(processing),
        "end_to_end_latency_seconds": _latency_summary(e2e),
        "cpu_percent": {
            "average": statistics.mean(sample[0] for sample in resource_samples),
            "peak": max(sample[0] for sample in resource_samples),
        },
        "rss_bytes": {
            "average": statistics.mean(sample[1] for sample in resource_samples),
            "peak": max(sample[1] for sample in resource_samples),
        },
        "retries": retries,
        "failures": failed,
        "queue_drain_seconds": drain_seconds,
        "maximum_observed_concurrency": maximum_active,
        "concurrency_qualification": qualification,
        "unique_result_count": unique_results,
        "downloadable_result_count": len(successful) - len(download_failures),
        "download_failures": download_failures,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
