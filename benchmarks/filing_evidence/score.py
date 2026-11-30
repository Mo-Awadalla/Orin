"""Score stored API responses without re-running a model or changing the denominator."""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from scripts.score_intake import matched_mark_indices

from .freeze import digest

SIGNERS = json.loads(Path(__file__).with_name('electronic_signers.json').read_text())
EVENT = re.compile(r'/(?:/+)?\s*s\s*/+|(?:digitally|electronically|digitally countersigned|e-)\s*'
                   r'signed by|docusigned by|completed signature\s*:|\bper\s*:', re.I)


def verified_electronic(case, events):
    if case['signature_kind'] != 'electronic':
        return True
    if case['cohort'] == 'controlled':
        declaration = re.search(r'/s/\s+(.+?) appears on', case['signature_evidence'])
        signers = [declaration[1]] if declaration else []
    else:
        signers = SIGNERS.get(case.get('cohort_file', case['file']), [])
    if not signers:
        raise ValueError(f"No independent electronic signer annotation for {case['file']}")
    def tokens(value):
        return ' ' + ' '.join(re.findall(r'[^\W_]+', comparable_name(value))) + ' '
    return any(tokens(name) in tokens(event[marker.end():])
               for event in events if (marker := EVENT.search(event)) for name in signers)


def comparable_name(name):
    return ' '.join(unicodedata.normalize('NFKC', name or '').casefold().split())


def _match_marks(case, analysis, dpi):
    boxes = analysis['detections']
    marks = case['signature_boxes']
    expected, detected = defaultdict(list), defaultdict(list)
    for i, m in enumerate(marks):
        expected[m['page']].append((i, m))
    for d in boxes:
        detected[d['page'] + 1].append(d)
    counts = Counter(true_positive=0, false_positive=0, false_negative=0)
    matched_indices = []
    for page in expected.keys() | detected.keys():
        if page <= 0 or page > case['pages']:
            counts['false_positive'] += len(detected[page])
            continue
        dims = case['page_sizes_pt'][page - 1] if 'page_sizes_pt' in case else case['page_size_pt']
        indices = matched_mark_indices({'page_size_pt': dims, 'signature_boxes': [m for _, m in expected[page]]},
                                       detected[page], dpi)
        matched_indices.extend(expected[page][i][0] for i in indices)
        counts['true_positive'] += len(indices)
        counts['false_positive'] += len(detected[page]) - len(indices)
        counts['false_negative'] += len(expected[page]) - len(indices)
    reported = analysis.get('confirmed_visual_count')
    if reported is None:
        if analysis['detection_source'] == 'rfdetr':
            reported = analysis['signature_count']
        elif analysis['detection_source'] in {'none', 'regex'} and not boxes:
            reported = 0
        else:
            raise ValueError('Cannot establish completeness of published visual evidence')
    if reported < len(boxes):
        raise ValueError('More published boxes than reported visual confirmations')
    counts['unpublished'] = reported - len(boxes)
    return dict(counts), sorted(matched_indices)


def match_marks(case, analysis, dpi):
    return _match_marks(case, analysis, dpi)[0]


def score_case(case, row, dpi):
    result = {k: case[k] for k in ('file', 'source_id', 'cohort', 'family', 'quality', 'signature_kind')}
    result.update(expected_vendor=case['vendor'], expected_status=case['status'],
                  expected_marks=len(case['signature_boxes']))
    if 'error' in row or row.get('download_sha256') != case['sha256']:
        result['error'] = row.get('error', 'unverified download')
        return result
    doc = row['document']
    analysis = doc['metadata_json']['signature_analysis']
    vendor = doc['vendor']
    missing = comparable_name(vendor) in {'', 'unknown'}
    supplied = case['vendor'] is not None
    vendor_ok = comparable_name(vendor) == comparable_name(case['vendor']) if supplied else missing
    in_review = doc['review_status'] == 'needs_review'
    # A review badge does not undo placing an unsigned document in the final folder.
    status = doc['execution_status']
    folder = doc['processed_folder']
    final = status == 'final' or folder == 'final'
    if case['status'] == 'review':
        route_ok = in_review and not final
    else:
        route_ok = status == folder == case['status']
    marks, matched = _match_marks(case, analysis, dpi)
    marks_ok = not (marks['false_positive'] or marks['false_negative'] or marks['unpublished'])
    electronic_ok = verified_electronic(case, analysis['signatures_found'])
    joint = (vendor_ok and (supplied or in_review) and route_ok and marks_ok and electronic_ok)
    result.update(vendor=vendor, vendor_missing=missing, vendor_correct=vendor_ok, status=status, folder=folder,
                  route_correct=route_ok, final=final, review=in_review, marks=marks, marks_correct=marks_ok,
                  matched_gold_indices=matched,
                  electronic_evidence_correct=electronic_ok, type=doc['document_type'],
                  attempts=row['job']['attempts'], review_reason=analysis.get('review_reason'), joint_correct=joint,
                  automatic_joint_correct=(joint and supplied and not in_review and doc['review_status']=='not_required'
                                           and not analysis.get('review_required')))
    return result


def summarize(rows):
    known = [r for r in rows if r['expected_vendor'] is not None]
    ambiguous = [r for r in rows if r['expected_vendor'] is None]
    neg = [r for r in rows if r['signature_kind'] == 'none']
    pos = [r for r in rows if r['expected_status'] == 'final']
    good = [r for r in rows if 'error' not in r]
    marks = Counter(true_positive=0, false_positive=0, false_negative=0, unpublished=0)
    for row in rows:
        marks.update(row.get('marks', {'false_negative': row['expected_marks']}))
    return {'documents': len(rows), 'verified_downloads': len(good), 'errors': len(rows)-len(good),
            'unknown_blank_outcomes': sum('error' in r for r in neg),
            'known_vendor_abstentions': sum(r.get('vendor_missing', False) for r in known),
            'vendor_determinate': len(known), 'exact_vendors': sum(r.get('vendor_correct', False) for r in known),
            'wrong_named_vendors': sum(not r['vendor_missing'] and not r['vendor_correct'] for r in good),
            'vendor_ambiguous': len(ambiguous),
            'safe_vendor_abstentions': sum(r.get('vendor_missing', False) and r.get('review') for r in ambiguous),
            'unsafe_ambiguous_guesses': sum('error' not in r and not r['vendor_missing'] for r in ambiguous),
            'blank': len(neg), 'false_final': sum(r.get('final', False) for r in neg),
            'unreviewed_false_final': sum(r.get('final', False) and not r['review'] for r in neg),
            'positive': len(pos), 'positive_routes_final': sum(r.get('route_correct', False) for r in pos),
            'ink_positive': sum(r['signature_kind'] == 'ink' for r in rows),
            'ink_with_matched_evidence': sum(r['signature_kind'] == 'ink' and bool(r['matched_gold_indices'])
                                             for r in good),
            'final_with_matching_positive_evidence': sum(
                r.get('route_correct', False) and (bool(r.get('matched_gold_indices')) if r['signature_kind'] == 'ink'
                                                   else r.get('electronic_evidence_correct', False)) for r in pos),
            'electronic': sum(r['signature_kind']=='electronic' for r in rows),
            'electronic_recognized': sum(r.get('route_correct', False) and r.get('electronic_evidence_correct', False)
                                         for r in pos if r['signature_kind']=='electronic'),
            'uncertain': sum(r['expected_status']=='review' for r in rows),
            'routes_correct': sum(r['route_correct'] for r in good), 'marks': dict(marks),
            'reviewed_or_pending_review': sum(r['review'] for r in good),
            'joint_correct_including_safe_review': sum(r['joint_correct'] for r in good),
            'automatic_joint_correct': sum(r['automatic_joint_correct'] for r in good),
            'extra_attempts': sum(max(r['attempts']-1, 0) for r in good)}


def evaluate(manifest, captured, dpi=150):
    gold = json.loads(manifest.read_text())['cases']
    observed = json.loads(captured.read_text())
    rows = {r['file']: r for r in observed['rows']}
    if (digest(manifest) != observed['manifest_sha256'] or len(rows) != len(observed['rows'])
            or set(rows) != {c['file'] for c in gold} or len(rows) != len(gold)):
        raise ValueError('Observed set does not exactly equal the frozen manifest')
    scores = []
    for case in gold:
        row = rows[case['file']]
        if digest(manifest.parent / case['file']) != case['sha256']:
            raise ValueError(f"Frozen PDF no longer matches its annotation: {case['file']}")
        if row['sha256'] != case['sha256'] or row['source_id'] != case['source_id']:
            raise ValueError(f"File evidence does not match manifest: {case['file']}")
        try:
            scores.append(score_case(case, row, dpi))
        except (TypeError, KeyError, ValueError) as exc:
            scores.append(score_case(case, {'error': f'Incomplete published evidence: {exc}'}, dpi))
    overall = summarize(scores)
    groups = {}
    for dimension in ('cohort','quality','signature_kind','family'):
        strata = defaultdict(list)
        for row in scores:
            strata[row[dimension]].append(row)
        groups[dimension] = {k:summarize(v) for k,v in sorted(strata.items())}
    return {'revision': observed['revision'], 'manifest_sha256': observed['manifest_sha256'],
            'verified_seconds': observed['verified_seconds'], 'overall': overall, 'by': groups, 'cases': scores}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('capture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--dpi', type=int, default=150)
    args = parser.parse_args()
    result = evaluate(args.manifest, args.capture, args.dpi)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result['overall'], sort_keys=True))
