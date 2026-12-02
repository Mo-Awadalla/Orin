"""Score a labeled PDF corpus through upload, job, document detail, and download.

Run from the checkout with python -m scripts.score_intake --help.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from scripts.benchmark_pipeline import Client, percentile, processing_seconds


def _iou(a, b):
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - overlap
    return overlap / area if area > 0 else 0.0


def matched_mark_indices(case, detections, dpi):
    """Maximum-cardinality one-to-one assignment, then maximum total IoU."""
    width, height = (math.ceil(points * dpi / 72) for points in case['page_size_pt'])
    predicted = []
    for detection in detections:
        x0, y0, x1, y1 = detection['bbox']
        predicted.append((detection['page'] + 1, (x0 / width, y0 / height, x1 / width, y1 / height)))
    # The public detail response caps the displayed predictions (five by default).
    assignments = {0: (0.0, ())}
    for j, expected in enumerate(case['signature_boxes']):
        choices = [(i, _iou(expected['bbox'], box)) for i, (page, box) in enumerate(predicted)
                   if page == expected['page']]
        previous = tuple(assignments.items())
        for i, overlap in choices:
            if overlap < 0.30:
                continue
            bit = 1 << i
            for used, (total, matched) in previous:
                if not used & bit:
                    key = used | bit
                    candidate = (total + overlap, matched + (j,))
                    if key not in assignments or candidate[0] > assignments[key][0]:
                        assignments[key] = candidate
    return max(assignments.values(), key=lambda v: (len(v[1]), v[0]))[1]


def localized_marks(case, detections, dpi):
    count = len(matched_mark_indices(case, detections, dpi))
    return {'true_positive': count, 'false_positive': len(detections) - count,
            'false_negative': len(case['signature_boxes']) - count}


def score(case, doc, checksum_matches, dpi=150):
    metadata = doc['metadata_json']
    sig = metadata['signature_analysis']
    detections = sig['detections']
    published_pages = sig.get('detection_pages', (d['page'] for d in detections))
    observed_pages = sorted({page + 1 for page in published_pages})
    expected_pages = sorted(set(case['signature_pages']))
    expected_dates = case['dates']
    marks = localized_marks(case, detections, dpi)
    unpublished = sig['signature_count'] - len(detections) if sig['detection_source'] == 'rfdetr' else 0
    expected_name = f"{case['filename_prefix']}{doc['id']:03d}.pdf"
    checks = {
        'document': doc['status'] == 'completed' and doc['original_name'] == case['file'],
        'legal_status_is_known': case.get('legally_binding') is False,
        'type': doc['document_type'] == case['doc_type'],
        'vendor': ' '.join(doc['vendor'].casefold().split()) == ' '.join(case['vendor'].casefold().split()),
        'simulated_status': doc['execution_status'] == case['status'],
        'folder': doc['processed_folder'] == case['status'],
        'dates': all(doc.get(field) == value for field, value in expected_dates.items()),
        'filename': doc['generated_filename'] == expected_name,
        'artifact': bool(checksum_matches and doc['source_storage_key'] and doc['result_storage_key']
                         and Path(doc['result_storage_key']).parts[-3:] == ('results', str(doc['id']), expected_name)
                         and doc['result_storage_key'] != doc['source_storage_key']),
        'signature_evidence': (observed_pages == expected_pages and not unpublished
                               and not marks['false_positive'] and not marks['false_negative']),
        'automatic_review_policy': doc['review_status'] == 'not_required' and not sig['review_required'],
    }
    return {'checks': checks, 'correct_automatic_filing': all(checks.values()),
            'simulated_signature_pages_correct': observed_pages == expected_pages,
            'marks': marks, 'unpublished_boxes': unpublished, 'predicted_pages': observed_pages,
            'predicted': {k: doc.get(k) for k in ('document_type', 'vendor', 'execution_status', 'processed_folder',
                         'generated_filename', 'review_status', *expected_dates)}, 'signature_analysis': sig}


def run(client, manifest, cases, deadline_seconds, dpi):
    if not cases or len({c['file'] for c in cases}) != len(cases):
        raise ValueError('Select a nonempty corpus with a unique file for every case')
    inputs = {c['file']: hashlib.sha256((manifest.parent / c['file']).read_bytes()).hexdigest() for c in cases}
    if len(set(inputs.values())) != len(inputs):
        raise ValueError('Duplicate PDF bytes in the selected corpus')
    if any(c['sha256'] != inputs[c['file']] for c in cases):
        raise ValueError('PDF checksum differs from the frozen manifest')
    rows, pending, job_ids, results = [], {}, set(), {}
    start = time.monotonic()
    deadline = start + deadline_seconds
    for case in cases:
        row = {'expected': case, 'sha256': inputs[case['file']], 'correct_automatic_filing': False}
        rows.append(row)
        submitted = time.monotonic()
        try:
            reply = client.upload(manifest.parent / case['file'])
            job_id = reply['job_id']
            if job_id in job_ids:
                raise ValueError('Multiple corpus entries returned the same job ID')
            job_ids.add(job_id)
            row.update(job_id=job_id, document_id=reply['id'])
            pending[job_id] = row, submitted
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row['error'] = f'Upload: {exc}'
    while pending and time.monotonic() < deadline:
        for job_id, (row, submitted) in list(pending.items()):
            try:
                job = client.call(f'/api/v1/jobs/{job_id}')
                status = job['status']
            except (OSError, ValueError, KeyError, TypeError) as exc:
                row['error'] = f'Job status unavailable: {exc}'
                del pending[job_id]
                continue
            if status not in {'completed', 'failed'}:
                continue
            row.update(job_status=status, observed_e2e_s=time.monotonic() - submitted,
                       processing_s=processing_seconds(job), attempts=job['attempts'],
                       workers=[a['worker'] for a in job['attempt_history']])
            if job['started_at'] and job['queued_at']:
                row['queue_s'] = (datetime.fromisoformat(job['started_at'])
                                  - datetime.fromisoformat(job['queued_at'])).total_seconds()
            if status == 'completed':
                document = job.get('document')
                if job['id'] == job_id and document is not None and document['id'] == row['document_id']:
                    results[job_id] = row['document_id']
                else:
                    row['error'] = 'Completed job does not belong to the uploaded document'
            else:
                row['error'] = job['failure_kind'] or 'Failed job'
            del pending[job_id]
        if pending:
            time.sleep(0.2)
    queue_drain_seconds = time.monotonic() - start
    for row, _ in pending.values():
        row['error'] = 'Job deadline exceeded'
    result_keys = set()
    for row in rows:
        if row.get('job_id') not in results:
            continue
        doc_id = results[row['job_id']]
        try:
            doc = client.call(f'/api/v1/documents/{doc_id}')
            if doc['id'] != row['document_id']:
                raise ValueError('Document detail does not belong to the uploaded document')
            actual_sha = hashlib.sha256(client.download(doc_id)).hexdigest()
            key = doc['result_storage_key']
            if key in result_keys:
                raise ValueError('Duplicate result identity')
            result_keys.add(key)
            row.update(score(row['expected'], doc, actual_sha == row['sha256'], dpi))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row['error'] = f'Download or verification: {exc}'
    n = len(rows)
    completed = len(results)
    correct = sum(row.get('correct_automatic_filing', False) for row in rows)
    successful = [row for row in rows if row.get('job_status') == 'completed' and row.get('job_id') in results]
    terminal_latency = [row['observed_e2e_s'] for row in successful if 'observed_e2e_s' in row]
    processing = [row['processing_s'] for row in successful if 'processing_s' in row]
    marks = Counter()
    for row in rows:
        if row.get('marks') is not None:
            marks.update(row['marks'])
    queue = [row['queue_s'] for row in successful if 'queue_s' in row]
    verified_seconds = time.monotonic() - start
    return {'documents': n, 'completed': completed, 'errors': sum('error' in row for row in rows),
            'correct_automatic_filings': correct, 'queue_drain_seconds': queue_drain_seconds,
            'completed_per_queue_drain_minute': completed * 60 / queue_drain_seconds,
            'response_verification_seconds': verified_seconds - queue_drain_seconds,
            'verified_correct_automatic_filings_per_minute': correct * 60 / verified_seconds,
            'p95_successful_upload_to_terminal_seconds': (
                percentile(terminal_latency, .95) if terminal_latency else None
            ),
            'median_successful_processing_seconds': statistics.median(processing) if processing else None,
            'p95_successful_queue_seconds': percentile(queue, .95) if queue else None,
            'correct_simulated_signature_pages': sum(
                row.get('simulated_signature_pages_correct', False) for row in rows
            ),
            'localized_marks': dict(marks), 'rows': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--quality', action='append', help='Select a predeclared quality stratum. Defaults to all.')
    parser.add_argument('--timeout', type=int, default=28800)
    parser.add_argument('--render-dpi', type=int, default=150)
    args = parser.parse_args()
    cases = json.loads(args.manifest.read_text())['cases']
    selected = [c for c in cases if not args.quality or c['quality'] in args.quality]
    client = Client(args.base_url, os.environ['E2E_API_KEY'])
    result = run(client, args.manifest, selected, args.timeout, args.render_dpi)
    result['manifest_sha256'] = hashlib.sha256(args.manifest.read_bytes()).hexdigest()
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'rows'}))
    marks = result['localized_marks']
    return int(bool(
        result['errors'] or result['correct_automatic_filings'] != result['documents']
        or result['correct_simulated_signature_pages'] != result['documents']
        or marks.get('false_positive') or marks.get('false_negative')
    ))

if __name__ == '__main__':
    raise SystemExit(main())
