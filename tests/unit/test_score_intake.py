import hashlib
import json

import pytest

from scripts.score_intake import localized_marks, run, score


def test_localization_rejects_a_decoy_on_the_correct_page_and_a_duplicate():
    case = {'page_size_pt': [72, 72], 'signature_boxes': [{'page': 3, 'bbox': [.1, .2, .4, .4]}]}
    correct = {'page': 2, 'bbox': [15, 30, 60, 60]}
    wrong_side = {'page': 2, 'bbox': [100, 70, 140, 100]}
    assert localized_marks(case, [wrong_side], 150) == {'true_positive': 0, 'false_positive': 1, 'false_negative': 1}
    duplicate = localized_marks(case, [correct, correct], 150)
    assert duplicate == {'true_positive': 1, 'false_positive': 1, 'false_negative': 0}


def test_broken_download_and_a_false_final_do_not_count_as_automatic_filings():
    case = {'file': 'a9.pdf', 'doc_type': 'SOW', 'vendor': 'Fiction LLC', 'status': 'supporting',
            'legally_binding': False, 'signature_pages': [], 'signature_boxes': [],
            'page_size_pt': [72, 72], 'filename_prefix': 'Test_',
            'dates': {'effective_date': '2025-03-12'}}
    doc = {'document_type': 'SOW', 'vendor': 'Fiction LLC', 'execution_status': 'supporting',
           'id': 9, 'status': 'completed', 'original_name': 'a9.pdf', 'processed_folder': 'supporting',
           'effective_date': '2025-03-12', 'generated_filename': 'Test_009.pdf',
           'source_storage_key': 'source',
           'result_storage_key': 'out/results/9/Test_009.pdf', 'review_status': 'not_required',
           'metadata_json': {'signature_analysis': {
               'detections': [], 'detection_source': 'none', 'signature_count': 0, 'review_required': False}}}
    assert score(case, doc, True)['correct_automatic_filing']
    assert not score(case, doc, False)['correct_automatic_filing']
    assert not score(case, dict(doc, generated_filename='anything.txt'), True)['correct_automatic_filing']
    doc['review_status'] = 'needs_review'
    assert not score(case, doc, True)['correct_automatic_filing']
    doc['review_status'] = 'not_required'
    doc['metadata_json']['signature_analysis'].update(detection_source='rfdetr', signature_count=6)
    assert not score(case, doc, True)['checks']['signature_evidence']
    doc['metadata_json']['signature_analysis'].update(detection_source='none', signature_count=0)
    doc['execution_status'] = doc['processed_folder'] = 'final'
    assert not score(case, doc, True)['correct_automatic_filing']


def test_wrong_job_document_and_duplicate_results_lose_filing_credit(tmp_path):
    cases = []
    for index, text in enumerate((b"%PDF-1.4\nfirst source", b"%PDF-1.4\nsecond source"), start=1):
        filename = f"input-{index}.pdf"
        (tmp_path / filename).write_bytes(text)
        cases.append({
            'file': filename, 'sha256': hashlib.sha256(text).hexdigest(), 'doc_type': 'SOW',
            'vendor': 'Fiction LLC', 'status': 'supporting', 'legally_binding': False,
            'signature_pages': [], 'signature_boxes': [], 'page_size_pt': [612, 792],
            'filename_prefix': 'Test_', 'dates': {'effective_date': '2025-03-12'},
        })
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'cases': cases}))

    class Client:
        def __init__(self, *, wrong_job=False, duplicate_results=False, fail_jobs=False):
            self.wrong_job = wrong_job
            self.duplicate_results = duplicate_results
            self.fail_jobs = fail_jobs
            self.uploads = {}

        def upload(self, path):
            doc_id = int(path.stem[-1]) + 10
            self.uploads[doc_id] = path.read_bytes()
            return {'id': doc_id, 'job_id': doc_id}

        def call(self, path):
            resource, value = path.rsplit('/', 1)
            doc_id = int(value)
            if resource.endswith('/jobs'):
                published_id = doc_id + 100 if self.wrong_job else doc_id
                now = '2026-11-30T12:00:00+00:00'
                return {
                    'id': doc_id, 'document': {'id': published_id},
                    'status': 'failed' if self.fail_jobs else 'completed',
                    'attempts': 1, 'started_at': now, 'queued_at': now,
                    'failure_kind': 'extraction_failed' if self.fail_jobs else None,
                    'attempt_history': [{'worker': 'test-worker', 'duration_ms': 5}],
                }
            key_id = 11 if self.duplicate_results else doc_id
            name_id = 11 if self.duplicate_results else doc_id
            name = f"Test_{name_id:03d}.pdf"
            return {
                'id': doc_id, 'status': 'completed', 'original_name': f"input-{doc_id - 10}.pdf",
                'document_type': 'SOW', 'vendor': 'Fiction LLC', 'execution_status': 'supporting',
                'processed_folder': 'supporting', 'effective_date': '2025-03-12',
                'generated_filename': name, 'source_storage_key': f'input/{doc_id}',
                'result_storage_key': f'uploads/results/{key_id}/{name}', 'review_status': 'not_required',
                'metadata_json': {'signature_analysis': {
                    'detections': [], 'detection_pages': [], 'detection_source': 'none',
                    'signature_count': 0, 'review_required': False,
                }},
            }

        def download(self, doc_id):
            return self.uploads[doc_id]

    result = run(Client(wrong_job=True), manifest, cases, 10, 150)
    assert result['completed'] == result['correct_automatic_filings'] == 0
    assert result['errors'] == 2

    result = run(Client(duplicate_results=True), manifest, cases, 10, 150)
    assert result['completed'] == 2
    assert result['correct_automatic_filings'] == 1
    assert result['errors'] == 1
    assert result['queue_drain_seconds'] >= 0
    assert result['verified_correct_automatic_filings_per_minute'] == pytest.approx(
        60 / (result['queue_drain_seconds'] + result['response_verification_seconds'])
    )

    result = run(Client(fail_jobs=True), manifest, cases, 10, 150)
    assert result['completed'] == result['correct_automatic_filings'] == 0
    assert result['errors'] == 2
    assert result['p95_successful_upload_to_terminal_seconds'] is None
    assert result['median_successful_processing_seconds'] is None
    assert 'correct_per_minute' not in result
