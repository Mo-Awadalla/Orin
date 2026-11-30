import hashlib
import json

import pytest

from benchmarks.filing_evidence.capture import capture
from benchmarks.filing_evidence.freeze import freeze


def frozen(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    original = root / 'a.pdf'
    original.write_bytes(b'original document')
    case = {'file': 'a.pdf', 'source_id': 'purchase', 'cohort': 'source', 'status': 'supporting',
            'vendor_evidence': 'Seller controls delivery', 'signature_evidence': 'Blank field', 'pages': 1,
            'sha256': hashlib.sha256(original.read_bytes()).hexdigest(), 'signature_boxes': []}
    manifest = root / 'manifest.json'
    manifest.write_text(json.dumps([case]))
    path = freeze([manifest], tmp_path / 'frozen', {'source': 1})
    name = json.loads(path.read_text())['cases'][0]['file']
    return path, name, original


class AcceptedDocument:
    def __init__(self, name):
        self.name = name
        self.calls = []

    def upload(self, path):
        raise AssertionError('Never resubmit a reconciled accepted document')

    def call(self, path):
        self.calls.append(path)
        if path == '/readyz':
            return {'status': 'ok', 'ready_workers': 2}
        if path == '/api/v1/jobs/9':
            return {'id': 9, 'document_id': 7, 'status': 'completed'}
        if path == '/api/v1/documents/7':
            return {'id': 7, 'status': 'completed', 'original_name': self.name, 'source_storage_key': 'in/7',
                    'result_storage_key': 'out/7', 'generated_filename': 'filed.pdf'}
        raise ValueError(path)

    def download(self, doc_id):
        assert doc_id == 7
        return b'original document'


def test_reconcile_uncertain_delivery_and_preserve_source_bytes(tmp_path):
    manifest, name, original = frozen(tmp_path)
    original.write_bytes(b'replaced original source')
    assert (manifest.parent / name).read_bytes() == b'original document'
    client, target = AcceptedDocument(name), tmp_path / 'observed.json'
    case = json.loads(manifest.read_text())['cases'][0]
    previous = {**case, 'document_id': 7, 'job_id': 9, 'error': 'timeout after receipt'}
    journal = target.with_suffix('.jsonl')
    journal.write_text(json.dumps(previous) + '\n')
    with pytest.raises(ValueError, match='every input'):
        capture(client, manifest, target, 'example', 1, 1, 20, {})
    with pytest.raises(ValueError, match='identity changed'):
        capture(client, manifest, target, 'example', 1, 1, 20, {name: {'id': 7, 'job_id': 99}})
    result = capture(client, manifest, target, 'example', 1, 1, 20, {name: {'id': 7, 'job_id': 9}})
    assert result['errors'] == 0 and result['rows'][0]['download_sha256'] == case['sha256']
    assert client.calls.count('/api/v1/jobs/9') == 1
    assert json.loads(journal.read_text().splitlines()[0])['error'] == 'timeout after receipt'
    assert len(journal.read_text().splitlines()) == 2


def test_confirmed_absent_upload_can_resume_but_durable_acceptance_cannot(tmp_path):
    manifest, name, _ = frozen(tmp_path)
    target = tmp_path / 'observed.json'
    case = json.loads(manifest.read_text())['cases'][0]
    target.with_suffix('.jsonl').write_text(json.dumps({**case, 'error': 'no response from upload'}) + '\n')
    accepted = {'id': 7, 'job_id': 9}

    class UploadClient(AcceptedDocument):
        def upload(self, path):
            self.calls.append(f'upload:{path.name}')
            return accepted

    client = UploadClient(name)
    receipt_dir = tmp_path / 'observed-receipts'
    receipt_dir.mkdir()
    receipt_path = receipt_dir / (name + '.json')
    receipt_path.write_text(json.dumps(accepted))
    with pytest.raises(ValueError, match='identity changed'):
        capture(client, manifest, target, 'example', 1, 1, 20, {name: None})
    assert f'upload:{name}' not in client.calls
    receipt_path.unlink()
    result = capture(client, manifest, target, 'example', 1, 1, 20, {name: None})
    assert result['errors'] == 0 and client.calls.count(f'upload:{name}') == 1
