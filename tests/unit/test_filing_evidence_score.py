from benchmarks.filing_evidence.score import match_marks, score_case, summarize


def blank():
    case = {'source_id': 'contract-82', 'file': 'b1.pdf', 'cohort': 'controlled', 'family': 'supply',
            'quality': 'native', 'vendor': 'Zinnia PLC', 'status': 'supporting', 'signature_kind': 'none',
            'page_size_pt': [72, 72], 'pages': 1, 'signature_boxes': [], 'sha256': 'same'}
    row = {'download_sha256': 'same', 'job': {'attempts': 1}, 'document': {
        'vendor': 'Zinnia PLC', 'execution_status': 'supporting', 'processed_folder': 'supporting',
        'document_type': 'PO', 'review_status': 'not_required', 'metadata_json': {'signature_analysis': {
            'detections': [], 'detection_source': 'none', 'signature_count': 0, 'signatures_found': [],
            'review_required': False,
        }},
    }}
    return case, row


def test_review_does_not_hide_a_false_final_and_errors_stay_in_the_denominator():
    case, row = blank()
    assert score_case(case, row, 150)['automatic_joint_correct']
    row['document'].update(execution_status='final', processed_folder='final', review_status='needs_review')
    bad = score_case(case, row, 150)
    error = score_case(case, {'error': 'timed out'}, 150)
    report = summarize([bad, error])
    assert (report['blank'], report['false_final'], report['errors']) == (2, 1, 1)
    assert report['unreviewed_false_final'] == 0
    assert report['automatic_joint_correct'] == 0


def test_null_vendor_requires_abstention_and_does_not_earn_automatic_credit():
    case, row = blank()
    case['vendor'] = None
    first = score_case(case, row, 150)
    row['document'].update(vendor='Unknown', review_status='needs_review')
    second = score_case(case, row, 150)
    report = summarize([first, second])
    assert report['unsafe_ambiguous_guesses'] == 1
    assert report['safe_vendor_abstentions'] == 1
    assert report['automatic_joint_correct'] == 0


def test_only_the_matching_page_and_box_counts_while_unpublished_hits_remain_unknown():
    case, _ = blank()
    case.update(pages=2, page_sizes_pt=[[100, 75], [75, 150]], signature_boxes=[{'page': 2, 'bbox': [.2,.2,.4,.4]}])
    analysis = {'detections': [{'page': 1, 'bbox': [15,30,30,60]}, {'page': 0, 'bbox': [15,30,30,60]}],
                'detection_source': 'rfdetr', 'signature_count': 3}
    assert match_marks(case, analysis, 72) == {'true_positive': 1, 'false_positive': 1,
                                               'false_negative': 0, 'unpublished': 1}


def test_electronic_final_requires_the_annotated_signer_not_generic_boilerplate():
    case, row = blank()
    case.update(status='final', signature_kind='electronic',
                signature_evidence='Typed /s/ Nila Wahid appears on the appointment line.')
    doc = row['document']
    doc.update(execution_status='final', processed_folder='final')
    analysis = doc['metadata_json']['signature_analysis']
    analysis.update(detection_source='regex', signature_count=1)
    for signals in (['executed in duplicate'], ['/s/ Maya Walsh']):
        analysis['signatures_found'] = signals
        bad = score_case(case, row, 150)
        assert bad['route_correct'] and not bad['electronic_evidence_correct'] and not bad['automatic_joint_correct']
    analysis['signatures_found'] = ['By: /s/ Nila Wahid']
    assert score_case(case, row, 150)['automatic_joint_correct']


def test_overlapping_predictions_do_not_consume_another_marks_only_match():
    case, _ = blank()
    case['signature_boxes'] = [{'page': 1, 'bbox': [0, 0, .4, .4]}, {'page': 1, 'bbox': [.2, 0, .6, .4]}]
    analysis = {'detections': [{'page': 0, 'bbox': [5, 0, 45, 40]}, {'page': 0, 'bbox': [0, 0, 30, 40]}],
                'signature_count': 2, 'detection_source': 'rfdetr'}
    assert match_marks(case, analysis, 100) == {'true_positive': 2, 'false_positive': 0,
                                                'false_negative': 0, 'unpublished': 0}
