import pytest

from orin.dates import DateExtractor

METADATA_KEYS = {
    'effective_date', 'expiration_date', 'signature_date',
    'renewal_date', 'termination_date', 'review_date',
}


def effective(text):
    return DateExtractor().extract_dates_with_metadata(text)['effective_date']


@pytest.mark.parametrize('text, expected', [
    ('Effective date: 9 October 2023', '2023-10-09'),
    ('EFFECTIVE DATE - 2022-03-14', '2022-03-14'),
    ('Effective Date : March 14, 2022', '2022-03-14'),
    ('Date effective: Monday, 3 July 2023', '2023-07-03'),
    ('Commencement date = 21st of November, 2019', '2019-11-21'),
    ('This lease is effective as of the 5th day of June, 2021.', '2021-06-05'),
    ('Effective date:\n12/28/2020', '2020-12-28'),
    ('Effective Sept. 30, 2018', '2018-09-30'),
])
def test_labeled_effective_date_formats(text, expected):
    assert effective(text) == expected


def test_standalone_label_beats_later_distracting_dates():
    text = (
        'SERVICES AGREEMENT\n'
        'Effective date: 9 October 2023\n'
        'Amendment date: 9 October 2023    Proposed effective date: 2 January 2024\n'
        'Superseded amendment dated 11 August 2023. Renewal requires notice.\n'
        'Dates and references. Effective date 2023-10-09. Proposed change date 2024-01-02.\n'
    )
    assert effective(text) == '2023-10-09'


def test_qualified_labels_before_operative_label_are_skipped():
    text = (
        'Previous effective date: 5 May 2021\n'
        'Amendment No. 3 effective date: 19 May 2021\n'
        'Effective date: 6 June 2022\n'
    )
    assert effective(text) == '2022-06-06'


@pytest.mark.parametrize('reference', ['No. 3', 'ref. 3', 'sec. 3'])
def test_numbered_reference_does_not_end_the_qualifier_clause(reference):
    text = f'Amendment {reference} effective date: 19 May 2021\nEffective date: 6 June 2022'
    assert effective(text) == '2022-06-06'


def test_only_a_proposed_effective_date_is_not_reported_as_effective():
    assert effective('Proposed effective date: 1 July 2024\nPending countersignature.') is None


@pytest.mark.parametrize('opening', ['Effective date:', '2022 contract effective date:'])
def test_qualifier_in_an_earlier_sentence_does_not_hide_the_operative_label(opening):
    text = f'The previous agreement expired. {opening} 6 June 2022. Commencing on 1 July 2023.'
    assert effective(text) == '2022-06-06'


@pytest.mark.parametrize('opening', ['Effective date:', '2023 contract effective date:'])
def test_qualifier_in_an_earlier_sentence_does_not_hide_a_conflicting_label(opening):
    text = f'Extension requested. {opening} 18 July 2023\nEffective date: 22 September 2023\n'
    assert effective(text) is None


def test_abbreviations_inside_a_date_do_not_end_the_qualifier_clause():
    text = 'Superseded Mon. Jan. 6, 2020 effective date: 6 January 2020\nEffective date: 1 March 2021\n'
    assert effective(text) == '2021-03-01'


def test_range_keeps_start_and_other_metadata_is_not_overwritten():
    meta = DateExtractor().extract_dates_with_metadata(
        'Effective date: 2 February 2024 through 1 February 2025\n'
        'This agreement expires on 30 June 2027.\n'
    )
    assert set(meta) == METADATA_KEYS
    assert meta['effective_date'] == '2024-02-02'
    assert meta['expiration_date'] == '2027-06-30'


@pytest.mark.parametrize('text, expected', [
    ('The tenancy commencing on August 1, 2023.', '2023-08-01'),
    ('Coverage beginning on 2019-04-02; renewals are monthly.', '2019-04-02'),
])
def test_unlabeled_fallbacks_still_apply(text, expected):
    assert effective(text) == expected


@pytest.mark.parametrize('text', [
    'No dates are mentioned in this memo.',
    'Eff3ctive dat3: l7 Apri1 2O25 ~~ #@! |||| ;;; \x0c',
    'Effective upon signature by both parties.',
])
def test_missing_or_unreadable_effective_date_is_none(text):
    meta = DateExtractor().extract_dates_with_metadata(text)
    assert set(meta) == METADATA_KEYS
    assert meta['effective_date'] is None


def test_competing_effective_dates_do_not_fall_back_to_a_commencement_guess():
    assert effective("Effective date: 18 July 2023\nEffective date: 22 September 2023\n"
                     "Performance beginning on June 1, 2024.") is None


def test_repeated_labels_for_the_same_calendar_date_agree():
    assert effective("Effective date: 18 July 2023\nEffective Date: 2023-07-18") == "2023-07-18"
