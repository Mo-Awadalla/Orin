"""Compare verified findings for the same gold signatures, not just aggregate counts."""
import argparse
import json
from pathlib import Path


def pairs(before, after):
    if before['manifest_sha256'] != after['manifest_sha256']:
        raise ValueError('Cannot pair different frozen sets')
    left, right = [{r['file']: r for r in run['cases']} for run in (before, after)]
    if left.keys() != right.keys():
        raise ValueError('Cannot pair different document sets')
    tables = {k: {s: [] for s in ('retained', 'lost', 'gained', 'missed_both')}
              for k in ('ink_marks', 'electronic_documents', 'exact_vendors', 'correct_automatic')}

    def record(kind, key, old, new):
        state = ('missed_both', 'gained', 'lost', 'retained')[2 * bool(old) + bool(new)]
        tables[kind][state].append(key)

    for name, a in left.items():
        b = right[name]
        for i in range(a['expected_marks']):
            record('ink_marks', f'{name}:{i + 1}', i in a.get('matched_gold_indices', []),
                   i in b.get('matched_gold_indices', []))
        if a['signature_kind'] == 'electronic':
            record('electronic_documents', name, a.get('electronic_evidence_correct'),
                   b.get('electronic_evidence_correct'))
        if a['expected_vendor'] is not None:
            record('exact_vendors', name, a.get('vendor_correct'), b.get('vendor_correct'))
        record('correct_automatic', name, a.get('automatic_joint_correct'), b.get('automatic_joint_correct'))
    return tables


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('before', 'after', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = pairs(json.loads(args.before.read_text()), json.loads(args.after.read_text()))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({k: {s: len(v) for s, v in group.items()} for k, group in result.items()}))
