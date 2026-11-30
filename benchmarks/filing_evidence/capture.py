"""Submit each frozen document once and preserve its public filing result for offline scoring."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from scripts.benchmark_pipeline import Client

from .freeze import digest


def capture_one(client, root, case, deadline, receipt=None, accepted=None):
    path = root / case['file']
    row = {'file': path.name, 'source_id': case.get('source_id', path.name), 'sha256': case['sha256']}
    start = time.monotonic()
    try:
        reply = client.upload(path) if receipt is None else receipt
        row['upload_receipt'] = reply
        row.update(document_id=reply['id'], job_id=reply['job_id'])
        if accepted is not None:
            accepted(path.name, reply)
        since = time.monotonic()
        while since - start < deadline:
            job = client.call(f"/api/v1/jobs/{row['job_id']}")
            if job['id'] != row['job_id'] or job['document_id'] != row['document_id']:
                raise ValueError('job does not belong to uploaded document')
            if job['status'] in ('completed', 'failed'):
                break
            time.sleep(.7)
            since = time.monotonic()
        else:
            raise TimeoutError('job did not terminate before deadline')
        row['terminal_s'] = time.monotonic() - start
        row['job'] = job
        if job['status'] != 'completed':
            raise ValueError(f"terminal job failure: {job['failure_kind']}")
        doc = client.call(f"/api/v1/documents/{row['document_id']}")
        row['document'] = doc
        if (doc['id'] != row['document_id'] or doc['original_name'] != path.name or doc['status'] != 'completed'
                or not doc['source_storage_key'] or not doc['result_storage_key']
                or doc['result_storage_key'] == doc['source_storage_key'] or not doc['generated_filename']):
            raise ValueError('wrong document or missing published artifact')
        row['download_sha256'] = hashlib.sha256(client.download(doc['id'])).hexdigest()
        if row['download_sha256'] != case['sha256']:
            raise ValueError('published bytes differ from the frozen document')
    except Exception as exc:
        row['error'] = f'{type(exc).__name__}: {exc}'
    row['verified_s'] = time.monotonic() - start
    return row


def capture(client, manifest, output, revision, count, window, timeout, receipts=None, pin=None):
    payload = json.loads(manifest.read_text())
    frozen_hash = digest(manifest)
    if pin is not None and frozen_hash != pin:
        raise ValueError('Manifest differs from the independently pinned digest')
    cases = payload['cases']
    if len(cases) != count or len({c['sha256'] for c in cases}) != count:
        raise ValueError(f'Expected {count} distinct inputs')
    if any(digest(manifest.parent / c['file']) != c['sha256'] for c in cases):
        raise ValueError('Input file changed after corpus freeze')
    existing_report = None
    if output.exists():
        if receipts is None:
            raise FileExistsError(output)
        existing_report = json.loads(output.read_text())
        if (existing_report.get('manifest_sha256') != frozen_hash or existing_report.get('revision') != revision
                or existing_report.get('errors', 0) < 1 or not existing_report.get('rows')):
            raise ValueError('Only an error report for this frozen cohort and revision can be reconciled in place')
    health = client.call('/readyz')
    if health['status'] != 'ok' or health['ready_workers'] < 1:
        raise RuntimeError(f'No healthy workers: {health}')
    journal = output.with_suffix('.jsonl')
    previous = ([json.loads(line) for line in journal.read_text().splitlines()]
                if journal.exists() and receipts is not None else [])
    if existing_report is not None and any(row not in previous for row in existing_report['rows']):
        raise ValueError('Existing error report is not preserved in the capture journal')
    by_name = {case['file']: case for case in cases}
    if receipts is not None and receipts.keys() != by_name.keys():
        raise ValueError('Reconcile every input; use null only for a confirmed absence on the server')
    receipt_dir = journal.with_name(journal.stem + '-receipts')
    if receipts is not None:
        for name, receipt in receipts.items():
            accepted = receipt_dir / (name + '.json')
            if accepted.is_file() and json.loads(accepted.read_text()) != receipt:
                raise ValueError('Job identity changed; reconcile this upload before resuming')
    saved = {}
    for row in previous:
        name = row['file']
        if name not in by_name or row['sha256'] != by_name[name]['sha256']:
            raise ValueError('Journal is not for this frozen cohort')
        receipt = receipts.get(name)
        if receipt is None and 'error' in row and not {'document_id', 'job_id'}.intersection(row):
            continue
        if receipt is None or any(row[k] != receipt[v] for k, v in (('document_id', 'id'), ('job_id', 'job_id'))
                                  if k in row):
            raise ValueError('Job identity changed; reconcile this upload before resuming')
        if 'error' not in row or row.get('job', {}).get('status') == 'failed':
            saved[name] = row
    rows = list(saved.values())
    start = time.monotonic()
    receipt_dir.mkdir(exist_ok=receipts is not None)

    def record_receipt(name, reply):
        dst = receipt_dir / (name + '.json')
        value = {k: reply[k] for k in ('id', 'job_id')}
        if dst.exists():
            if json.loads(dst.read_text()) != value:
                raise ValueError(f'Conflicting server acceptance for {name}')
            return
        tmp = dst.with_suffix('.tmp')
        tmp.write_text(json.dumps(value))
        tmp.replace(dst)

    with journal.open('a' if receipts is not None else 'x') as log, ThreadPoolExecutor(max_workers=window) as workers:
        futures = [workers.submit(capture_one, client, manifest.parent, case, timeout,
                                  (receipts or {}).get(case['file']), record_receipt)
                   for case in cases if case['file'] not in saved]
        for future in as_completed(futures):
            row = future.result()
            rows.append(row)
            log.write(json.dumps(row, separators=(',', ':')) + '\n')
            log.flush()
            if len(rows) % 25 == 0 or len(rows) == len(cases):
                print(f"{output.stem}: {len(rows)}/{len(cases)} responses", flush=True)
    errors = sum('error' in r for r in rows)
    for key in ('job_id', 'document_id'):
        ids = [row[key] for row in rows if key in row]
        if len(set(ids)) != len(ids):
            raise ValueError(f'Non-unique {key}; all raw responses retained in {journal}')
    keys = [row['document']['result_storage_key'] for row in rows if 'error' not in row]
    if len(set(keys)) != len(keys):
        raise ValueError(f'Reused published artifact key; raw responses retained in {journal}')
    if digest(manifest) != frozen_hash or any(digest(manifest.parent / c['file']) != c['sha256'] for c in cases):
        raise ValueError('Frozen evidence changed during capture')
    result = {'manifest_sha256': frozen_hash, 'revision': revision, 'input_count': len(cases),
              'resumed': receipts is not None,
              'ready': health, 'http_window': window, 'verified_seconds': time.monotonic() - start,
              'errors': errors, 'rows': sorted(rows, key=lambda row: row['file'])}
    temporary = output.with_suffix(output.suffix + '.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(output)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--expected-count', type=int, default=100)
    parser.add_argument('--window', type=int, default=6)
    parser.add_argument('--job-deadline', type=int, default=600)
    parser.add_argument('--receipts', type=Path,
                        help='Reconciled server receipts by opaque filename, including all prior submissions')
    parser.add_argument('--pin-manifest', help='Independently recorded SHA-256 of the frozen manifest')
    args = parser.parse_args()
    report = capture(Client(args.base_url, os.environ['E2E_API_KEY']), args.manifest, args.output, args.revision,
                     args.expected_count, args.window, args.job_deadline,
                     json.loads(args.receipts.read_text()) if args.receipts else None, args.pin_manifest)
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}), flush=True)
    sys.exit(bool(report['errors']))
