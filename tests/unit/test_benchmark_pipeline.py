import pytest

from scripts.benchmark_pipeline import processing_seconds, qualify_concurrency, result_identity


def test_processing_seconds_supports_baseline_job_shape():
    job = {
        "started_at": "2026-08-12T12:00:00+00:00",
        "finished_at": "2026-08-12T12:00:03.250000+00:00",
    }

    assert processing_seconds(job) == 3.25


def test_processing_seconds_supports_durable_attempt_history():
    job = {"attempt_history": [{"duration_ms": 1250}, {"duration_ms": 750}]}

    assert processing_seconds(job) == 2.0


@pytest.mark.parametrize("history", [None, [], [{"duration_ms": None}]])
def test_missing_durable_timing_is_not_reported_as_zero_or_as_job_timing(history):
    job = {"attempt_history": history, "started_at": _time(0), "finished_at": _time(3)}

    assert processing_seconds(job) is None


def test_result_identity_falls_back_for_baseline_documents():
    job = {"document": {"id": 7, "generated_filename": "K_Acme_MSA_007.pdf"}}

    assert result_identity(job) == "K_Acme_MSA_007.pdf"


def _attempt(worker, start, finish, number=1, status="completed"):
    return {
        "attempt_number": number,
        "status": status,
        "worker": worker,
        "started_at": start,
        "finished_at": finish,
    }


def _job(job_id, *attempts):
    return {
        "id": job_id,
        "backend": "rq",
        "status": "completed",
        "attempts": len(attempts),
        "attempt_history": list(attempts),
    }


def _time(seconds):
    return f"2026-08-12T12:00:{seconds:02d}"


def test_positive_overlap_reports_both_jobs_and_named_workers():
    jobs = [
        _job(11, _attempt("worker-a", _time(0), _time(3))),
        _job(12, _attempt("worker-b", "2026-08-12T13:00:01+01:00", _time(4))),
    ]

    proof = qualify_concurrency(jobs, [11, 12], 2, "6fa4900")

    assert proof["status"] == "verified"
    assert proof["peak_attempts"] == 2
    assert proof["witness"] == {
        "started_at": "2026-08-12T12:00:01+00:00",
        "finished_at": "2026-08-12T12:00:03+00:00",
        "attempts": [
            {
                "job_id": 11, "attempt_number": 1, "worker": "worker-a",
                "started_at": "2026-08-12T12:00:00+00:00", "finished_at": "2026-08-12T12:00:03+00:00",
            },
            {
                "job_id": 12, "attempt_number": 1, "worker": "worker-b",
                "started_at": "2026-08-12T12:00:01+00:00", "finished_at": "2026-08-12T12:00:04+00:00",
            },
        ],
    }


def test_touching_attempts_prove_one_worker_but_not_two():
    jobs = [
        _job(11, _attempt("worker-a", _time(0), _time(2))),
        _job(12, _attempt("worker-b", _time(2), _time(4))),
    ]

    assert qualify_concurrency(jobs, [11, 12], 1, "6fa4900")["status"] == "verified"
    proof = qualify_concurrency(jobs, [11, 12], 2, "6fa4900")
    assert proof["status"] == "below_configured"
    assert proof["peak_attempts"] == 1
    assert proof["witness"] is None


def test_zero_length_attempt_cannot_prove_two_workers():
    jobs = [
        _job(11, _attempt("worker-a", _time(0), _time(3))),
        _job(12, _attempt("worker-b", _time(1), _time(1))),
    ]

    assert qualify_concurrency(jobs, [11, 12], 2, "6fa4900")["status"] == "below_configured"


@pytest.mark.parametrize("same_worker", [False, True], ids=["same-job", "same-worker"])
def test_overlapping_attempts_with_the_same_identity_cannot_prove_two_workers(same_worker):
    first = _attempt("worker-a", _time(0), _time(3), status="retry_scheduled")
    if same_worker:
        jobs = [
            _job(11, _attempt("worker-a", _time(0), _time(3))),
            _job(12, _attempt("worker-a", _time(1), _time(4))),
        ]
    else:
        jobs = [_job(11, first, _attempt("worker-b", _time(1), _time(4), number=2))]

    proof = qualify_concurrency(jobs, [job["id"] for job in jobs], 2, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["witness"] is None


def test_retry_gap_is_not_counted_as_work():
    jobs = [
        _job(
            11,
            _attempt("worker-a", _time(0), _time(1), status="retry_scheduled"),
            _attempt("worker-a", _time(5), _time(6), number=2),
        ),
        _job(12, _attempt("worker-b", _time(2), _time(4))),
    ]

    proof = qualify_concurrency(jobs, [11, 12], 2, "6fa4900")

    assert proof["status"] == "below_configured"
    assert proof["peak_attempts"] == 1


def test_retry_attempt_alone_cannot_prove_successful_overlap():
    jobs = [
        _job(
            11,
            _attempt("worker-a", _time(0), _time(3), status="retry_scheduled"),
            _attempt("worker-a", _time(5), _time(6), number=2),
        ),
        _job(12, _attempt("worker-b", _time(1), _time(2))),
    ]

    proof = qualify_concurrency(jobs, [11, 12], 2, "6fa4900")

    assert proof["status"] == "below_configured"
    assert proof["peak_attempts"] == 2
    assert proof["witness"] is None


def test_upper_bound_counts_retries_even_after_a_valid_overlap():
    jobs = [
        _job(11, _attempt("worker-a", _time(0), _time(5))),
        _job(12, _attempt("worker-b", _time(1), _time(6))),
        _job(
            13,
            _attempt("worker-c", _time(2), _time(4), status="retry_scheduled"),
            _attempt("worker-c", _time(7), _time(8), number=2),
        ),
    ]

    proof = qualify_concurrency(jobs, [11, 12, 13], 2, "6fa4900")

    assert proof["status"] == "exceeded_configured"
    assert proof["peak_attempts"] == 3
    assert proof["witness"]["finished_at"] == "2026-08-12T12:00:04+00:00"
    assert [attempt["job_id"] for attempt in proof["witness"]["attempts"]] == [11, 12, 13]


def test_reconciliation_time_cannot_certify_worker_overlap_or_its_bound():
    jobs = [
        _job(
            11,
            _attempt("worker-lost", _time(0), _time(5), status="abandoned"),
            _attempt("worker-a", _time(5), _time(7), number=2),
        ),
        _job(12, _attempt("worker-b", _time(2), _time(6))),
    ]

    proof = qualify_concurrency(jobs, [11, 12], 2, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["peak_attempts"] is None


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("backend", "thread", "unsupported_backend"),
        ("attempt_history", None, "missing_attempt_history"),
        ("attempt_history", {}, "invalid_attempt_history"),
        ("attempts", 2, "invalid_attempt_history"),
    ],
)
def test_unsupported_or_incomplete_job_data_fails_qualification(field, value, reason):
    job = _job(11, _attempt("worker-a", _time(0), _time(2)))
    job[field] = value

    proof = qualify_concurrency([job], [11], 1, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["reason"] == reason
    assert proof["peak_attempts"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("worker", "  "),
        ("attempt_number", 0),
        ("status", "processing"),
        ("started_at", "2026-08-12"),
        ("finished_at", None),
        ("finished_at", _time(0)),
    ],
)
def test_malformed_attempt_fails_qualification(field, value):
    attempt = _attempt("worker-a", _time(1), _time(2))
    attempt[field] = value

    proof = qualify_concurrency([_job(11, attempt)], [11], 1, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["peak_attempts"] is None


def test_duplicate_attempt_numbers_do_not_complete_the_history():
    job = _job(
        11,
        _attempt("worker-a", _time(0), _time(1), status="retry_scheduled"),
        _attempt("worker-b", _time(2), _time(4)),
    )

    assert qualify_concurrency([job], [11], 1, "6fa4900")["status"] == "unverifiable"


def test_reverse_retry_chronology_cannot_supply_a_completed_overlap():
    jobs = [
        _job(
            11,
            _attempt("worker-a", _time(8), _time(10), status="retry_scheduled"),
            _attempt("worker-b", _time(0), _time(3), number=2),
        ),
        _job(12, _attempt("worker-c", _time(1), _time(5))),
    ]

    proof = qualify_concurrency(jobs, [11, 12], 2, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["reason"] == "invalid_attempt_chronology"
    assert proof["witness"] is None


@pytest.mark.parametrize("earlier_failure", [False, True])
def test_attempt_statuses_must_agree_with_the_terminal_job(earlier_failure):
    previous = _attempt("worker-a", _time(0), _time(1), status="failed")
    if earlier_failure:
        job = _job(11, previous, _attempt("worker-a", _time(1), _time(3), number=2))
    else:
        previous["status"] = "retry_scheduled"
        job = _job(11, previous)
        job["status"] = "failed"
    jobs = [job, _job(12, _attempt("worker-b", _time(0), _time(3)))]

    proof = qualify_concurrency(jobs, [11, 12], 1, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["reason"] == "invalid_attempt_status"


@pytest.mark.parametrize("submitted_ids", [[11, 12], [11, 11]], ids=["wrong-job", "duplicate-receipt"])
def test_only_distinct_submitted_jobs_can_qualify_the_batch(submitted_ids):
    job = _job(11, _attempt("worker-a", _time(0), _time(2)))

    proof = qualify_concurrency([job, job], submitted_ids, 1, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["reason"] == "invalid_job_records"


@pytest.mark.parametrize(
    ("revision", "workers", "status"),
    [
        ("19f0b63", 1, "historical_unverified"),
        ("19f0b632f143bacfc68eed2cde019c88e59aaf7f", 1, "historical_unverified"),
        ("19f0b63", 2, "unverifiable"),
        ("19f0b63000000000000000000000000000000000", 1, "unverifiable"),
        ("6fa4900", 1, "unverifiable"),
        ("6fa4900", 2, "unverifiable"),
    ],
)
def test_only_the_exact_single_worker_baseline_can_lack_history(revision, workers, status):
    job = {
        "id": 11, "backend": "rq", "status": "completed", "attempts": 1,
        "started_at": _time(0), "finished_at": _time(3),
    }

    proof = qualify_concurrency([job], [11], workers, revision)

    assert proof["status"] == status
    assert proof["peak_attempts"] is None
    assert proof["witness"] is None


def test_complete_two_worker_witness_does_not_excuse_missing_history_for_a_third_job():
    jobs = [
        _job(11, _attempt("worker-a", _time(0), _time(3))),
        _job(12, _attempt("worker-b", _time(1), _time(4))),
        _job(13, _attempt("worker-a", _time(4), _time(5))),
    ]
    del jobs[2]["attempt_history"]

    proof = qualify_concurrency(jobs, [11, 12, 13], 2, "6fa4900")

    assert proof["status"] == "unverifiable"
    assert proof["reason"] == "missing_attempt_history"
    assert proof["witness"] is None


def test_historical_label_does_not_excuse_missing_history_on_a_durable_job():
    job = _job(11, _attempt("worker-a", _time(0), _time(2)))
    job["rq_job_id"] = "document-job-11"
    del job["attempt_history"]

    proof = qualify_concurrency([job], [11], 1, "19f0b63")

    assert proof["status"] == "unverifiable"
    assert proof["reason"] == "missing_attempt_history"
