"""Combine independently labeled cohorts without changing any PDF or expectation."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def freeze(cohorts, destination, counts):
    destination.mkdir(parents=True, exist_ok=True)
    rows, source_ids, hashes, names = [], set(), set(), set()
    cohort_hashes = {}
    for manifest in cohorts:
        payload = json.loads(manifest.read_text())
        entries = payload['cases'] if isinstance(payload, dict) else payload
        cohort_hashes[manifest.parent.name] = digest(manifest)
        for row in entries:
            name = row['file']
            if Path(name).name != name or not name.endswith('.pdf'):
                raise ValueError(f'Expected a flat PDF name: {name!r}')
            if row['source_id'] in source_ids or name in names or row['sha256'] in hashes:
                raise ValueError(f'Duplicate underlying document, filename or bytes: {name}')
            if (row['status'] not in {'final', 'supporting', 'review'} or not row['vendor_evidence']
                    or not row['signature_evidence'] or row['pages'] < 1):
                raise ValueError(f'Missing decision evidence for {name}')
            for box in row['signature_boxes']:
                x0, y0, x1, y1 = box['bbox']
                if not (1 <= box['page'] <= row['pages'] and 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                    raise ValueError(f'Invalid ink annotation for {name}: {box}')
            opaque = row['sha256'][:24] + '.pdf'
            src, target = manifest.parent / name, destination / opaque
            if digest(src) != row['sha256']:
                raise ValueError(f'PDF no longer matches its label: {name}')
            if not target.exists():
                shutil.copyfile(src, target)
            if digest(target) != row['sha256']:
                raise ValueError(f'Refusing to replace a frozen file: {name}')
            rows.append({**row, 'cohort_file': name, 'file': opaque})
            source_ids.add(row['source_id'])
            hashes.add(row['sha256'])
            names.add(name)
    if Counter(r['cohort'] for r in rows) != counts:
        raise ValueError(f'Unexpected cohort sizes: {Counter(r["cohort"] for r in rows)}')
    combined = {'cohort_hashes': cohort_hashes, 'cases': sorted(rows, key=lambda r: r['file'])}
    content = json.dumps(combined, indent=2) + '\n'
    result = destination / 'manifest.json'
    if result.exists() and result.read_text() != content:
        raise ValueError('Refusing to change a frozen manifest')
    if not result.exists():
        result.write_text(content)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('cohorts', type=Path, nargs=2)
    args = parser.parse_args()
    path = freeze(args.cohorts, args.destination, {'controlled': 80, 'public': 20})
    print(f'100 distinct cases; {path} sha256={digest(path)}')
