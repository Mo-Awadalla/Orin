import pytest

from orin.page_layout import PageWord
from orin.vendors import Evidence, attribute_vendor

_NEUTRAL = 'Between Pine Ridge Inc. (the "Company") and Alder Quay LLC ("Party B").\n'


@pytest.mark.parametrize(
    ("text", "vendor"),
    [
        pytest.param(
            'Between Riverton Manufacturing (the "Company") and Ilford Labs Ltd. (the "Contractor").\n'
            "Ilford Labs Ltd. will provide services to Riverton Manufacturing.",
            "Ilford Labs Ltd.",
            id="contractor-named-second",
        ),
        pytest.param(
            "Customer: Pine Ridge Inc.\nSupplier: Larkspur LLC",
            "Larkspur LLC",
            id="customer-field-first",
        ),
        pytest.param(
            'This Agreement is between Beta Robotics Ltd., a subsidiary of Acme Holdings Inc. (the "Supplier"), '
            'and Gamma Foods LLC (the "Buyer").',
            "Beta Robotics Ltd.",
            id="subsidiary-is-the-supplier-not-its-parent",
        ),
        pytest.param(
            'Acme Holdings Inc. and its subsidiaries (the "Licensor") and Gamma Foods LLC ("Licensee") agree.',
            "Acme Holdings Inc.",
            id="parent-with-its-subsidiaries",
        ),
        pytest.param(
            "THIS SUPPLY AGREEMENT is made as of May 1, 2010 by and between ACME\n"
            'WIDGETS, INC., a Delaware corporation ("Supplier"), and BETA\n'
            'RETAIL CORP., a Nevada corporation ("Purchaser").',
            "ACME WIDGETS, INC.",
            id="wrapped-preamble-with-appositives",
        ),
        pytest.param(
            'Asset Purchase Agreement between Oakline Mills Ltd. ("Seller") and Harrow Foods Inc. ("Buyer").',
            "Oakline Mills Ltd.",
            id="sale",
        ),
        pytest.param("Lessee: Hollin Works Ltd.\nLessor: Quarry Lift GmbH", "Quarry Lift GmbH", id="lease"),
        pytest.param(
            'Kestrel Vane GmbH, hereinafter referred to as the "Purchaser", and Lindqvist Akustik AB, '
            'hereinafter referred to as the "Seller".',
            "Lindqvist Akustik AB",
            id="hereinafter-without-parentheses",
        ),
        pytest.param(
            'Between Pine Ridge Inc. ("Customer") and Hartley and Sons Limited ("Supplier").',
            "Hartley and Sons Limited",
            id="and-inside-a-legal-name",
        ),
        pytest.param("Customer: Pine Ridge Inc.\nSupplier: Brennan & Tully Co.", "Brennan & Tully Co.", id="co"),
        pytest.param("Supplier: Alder Quay\nLLC\nCustomer: Pine Ridge Inc.", "Alder Quay LLC", id="wrapped-form"),
        pytest.param(
            'Between Pine Ridge Inc. (the "Customer") and Alder Quay LLC (the "Supplier").\n'
            "IN WITNESS WHEREOF\nSUPPLIER CUSTOMER\nBy: __________ By: __________\nSupplier: Customer:",
            "Alder Quay LLC",
            id="blank-two-column-signature-block",
        ),
        pytest.param(
            'Between Pine Ridge Inc. (the "Customer") and Alder Quay LLC (the "Supplier").\n'
            'Alder Quay LLC may engage a third party (a "Subcontractor") with prior consent.',
            "Alder Quay LLC",
            id="defined-term-for-an-unnamed-third-party",
        ),
        pytest.param(
            "Contents\n1. Definitions\nSchedule A Pricing\nSchedule B Service Levels\n"
            'Between Pine Ridge Inc. (the "Customer") and Alder Quay LLC (the "Supplier").',
            "Alder Quay LLC",
            id="contents-list-before-the-parties",
        ),
        pytest.param(
            "Between Thistledown Consulting GmbH (the \"Vendor\") and Riverton Manufacturing (the\n"
            "\"Ordering Party\").",
            "Thistledown Consulting GmbH",
            id="definition-wrapped-inside-parentheses",
        ),
        pytest.param(
            "SUPPLIER CODE OF CONDUCT\nCustomer Obligations\nLicensor Warranties\n"
            "Customer: Pine Ridge Inc.\nSupplier: Larkspur LLC",
            "Larkspur LLC",
            id="role-words-in-unrelated-headings",
        ),
        pytest.param(
            "Customer: Pine Ridge Inc.\nSupplier: Larkspur LLC\nExample: Supplier: Acme Ltd.\n"
            '"Supplier" means, for example, Orchard Ltd. or any other vendor.',
            "Larkspur LLC",
            id="supplier-of-an-example",
        ),
        pytest.param(
            "Supplier: Alder Quay LLC\nCustomer: Pine Ridge Inc.\nFOR THE SUPPLIER:\nBy: ________\n"
            "FOR THE CUSTOMER:\nBy: ________",
            "Alder Quay LLC",
            id="blank-signature-block",
        ),
        pytest.param(
            "Supplier: Northstar Systems, Inc.\nCustomer: North Star Systems LLC",
            "Northstar Systems, Inc.",
            id="similarly-named-customer",
        ),
    ],
)
def test_a_single_supply_role_grounds_the_vendor(text, vendor):
    result = attribute_vendor(text)
    assert (result.state, result.vendor) == (Evidence.GROUNDED, vendor)


@pytest.mark.parametrize(
    ("text", "state"),
    [
        pytest.param(
            'Fenwick Analytics LLP\nBetween Fenwick Analytics LLP (the "Party A") and Riverton Manufacturing '
            '(the "Party B").',
            Evidence.NONE,
            id="mutual-party-a-party-b",
        ),
        pytest.param(
            'Between Fenwick Analytics LLP (the "Disclosing Party") and Riverton Manufacturing '
            '(the "Receiving Party").',
            Evidence.NONE,
            id="disclosure-roles-are-not-supply",
        ),
        pytest.param(
            "Supplier: Alder Quay LLC\nCustomer: Pine Ridge Inc.\nFor the Supplier:\nBirch Vale LLC",
            Evidence.INCOMPATIBLE,
            id="competing-later-signature-block",
        ),
        pytest.param(
            "Supplier: Alder Quay LLC\nor Birch Vale LLC\nCustomer: Pine Ridge Inc.",
            Evidence.INCOMPATIBLE,
            id="alternative-on-next-line",
        ),
        pytest.param(
            "Vendor: Alder Quay LLC\nCustomer: ALDER QUAY, LLC",
            Evidence.INCOMPATIBLE,
            id="same-entity-on-both-sides",
        ),
        pytest.param(_NEUTRAL + "Alder Quay LLC grants Pine Ridge Inc. the right to audit its records.",
                     Evidence.NONE, id="granting-a-right-is-not-supplying"),
        pytest.param(_NEUTRAL + "Pine Ridge Inc. hereby appoints Alder Quay LLC as its exclusive distributor.",
                     Evidence.NONE, id="appointment-is-not-supplying"),
        pytest.param(_NEUTRAL + "In no event will Pine Ridge Inc. sell goods to Alder Quay LLC.",
                     Evidence.NONE, id="negated-sale"),
        pytest.param(_NEUTRAL + "If Pine Ridge Inc. supplies any equipment to Alder Quay LLC, title passes.",
                     Evidence.NONE, id="conditional-supply"),
        pytest.param(_NEUTRAL + "Alder Quay LLC will provide consulting services to Pine Ridge Inc.",
                     Evidence.NONE, id="service-clause-alone-does-not-declare-a-role"),
        pytest.param("Customer: Pine Ridge Inc.\nSupplier: Pending", Evidence.INCOMPATIBLE, id="placeholder"),
        pytest.param("Customer: Pine Ridge Inc.\nFormer Supplier: Birch Vale Ltd.", Evidence.INCOMPATIBLE,
                     id="former-supplier"),
        pytest.param("Supplier - Customer Data Processing Addendum\nThis addendum applies to all orders.",
                     Evidence.NONE, id="role-word-in-a-dashed-title"),
        pytest.param('Provider Health Network Inc.\n1 Clinic Road\nBetween Provider Health Network Inc. '
                     '(the "Company") and Alder Quay LLC ("Party B").', Evidence.NONE, id="role-word-letterhead"),
        pytest.param("Supplier Customer\nYes No", Evidence.NONE, id="column-of-answers"),
        pytest.param(
            'Between Delta Build Inc. (the "Contractor") and Echo Wiring LLC (the "Subcontractor").',
            Evidence.INCOMPATIBLE,
            id="contractor-and-subcontractor",
        ),
        pytest.param(
            "Supplier: Norther Systemu, tn,\nCustomer: North Str Syveme LL",
            Evidence.INCOMPATIBLE,
            id="unreadable-ocr-supplier-name",
        ),
        pytest.param(
            "Customer Supplier\nRiverton Manufacturing Kestrel Technologies Inc.",
            Evidence.NONE,
            id="merged-columns-without-geometry",
        ),
        pytest.param(
            "Customer: Pine Ridge Inc.\nSchedule A: historical supplier data\nSupplier: Thistle Loom Ltd.",
            Evidence.INCOMPATIBLE,
            id="supplier-only-in-a-schedule",
        ),
        pytest.param(
            "Customer: Pine Ridge Inc.\nParties will agree on the supplier later.",
            Evidence.NONE,
            id="customer-only",
        ),
    ],
)
def test_ambiguous_or_missing_supply_roles_abstain(text, state):
    result = attribute_vendor(text)
    assert (result.state, result.vendor) == (state, None)


def _row(y, *cells):
    words = []
    for x, text in cells:
        for word in text.split():
            words.append(PageWord(word, x, y, x + 0.012 * len(word), y + 0.012))
            x += 0.012 * len(word) + 0.006
    return words


def test_column_geometry_reads_wrapped_names_under_reversed_role_headers():
    page = (
        _row(0.20, (0.10, "Customer"), (0.55, "Supplier"))
        + _row(0.22, (0.10, "Riverton Manufacturing"), (0.55, "Kestrel Technologies"))
        + _row(0.24, (0.55, "Inc."))
        + _row(0.26, (0.10, "14 Meridian Square"), (0.55, "41 Harbor Road"))
        + _row(0.40, (0.10, "Riverton Manufacturing has asked the supplier to deliver the project."))
    )
    text = "Customer Supplier\nRiverton Manufacturing Kestrel Technologies\nInc."
    requested = []

    def pages():
        requested.append(1)
        yield tuple(page)
        requested.append(2)
        yield ()

    result = attribute_vendor(text, pages())

    assert (result.state, result.vendor) == (Evidence.GROUNDED, "Kestrel Technologies Inc.")
    assert requested == [1]


def test_located_words_are_not_read_without_a_role_header_row():
    def pages():
        raise AssertionError("no column to resolve")
        yield ()

    assert attribute_vendor("Supplier: Larkspur LLC\nCustomer: Pine Ridge Inc.", pages()).vendor == "Larkspur LLC"


def test_column_geometry_does_not_take_signatories_or_addresses_as_parties():
    page = (
        _row(0.20, (0.10, "Supplier"), (0.55, "Customer"))
        + _row(0.22, (0.10, "Jane Doe"), (0.55, "John Roe"))
        + _row(0.24, (0.10, "Chief Executive Officer"), (0.55, "Finance Director"))
    )
    text = "Supplier Customer\nJane Doe John Roe\nChief Executive Officer Finance Director"

    result = attribute_vendor(text, [tuple(page)])

    assert (result.state, result.vendor) == (Evidence.NONE, None)


def test_long_multiline_preamble_keeps_the_role_with_its_own_entity():
    text = (
        'BETWEEN:\nPine Ridge Inc., with a principal place of business at 20 Apple Avenue\n'
        '(the “Buyer”).\nAND:\n'
        'Hemlock Trading Ltd.\nSuite 115, Granary Road\n12th Floor, North Plaza\n'
        'Hereinafter referred to as “Seller.”\n'
        'An unrelated maintenance subcontractor may audit the premises.'
    )
    result = attribute_vendor(text)
    assert result.vendor == 'Hemlock Trading Ltd.'
    assert [c.name for c in result.claims if c.role == 'buyer'] == ['Pine Ridge Inc.']


def test_address_preamble_never_attaches_a_role_across_two_entities():
    text = ('BETWEEN:\nPine Ridge Inc.\n20 Apple Avenue\n'
            'and Hemlock Trading Ltd. appear on the same shipment record\nReference 710 (the “Seller”)')
    assert attribute_vendor(text).vendor is None


@pytest.mark.parametrize('text', [
    'Example of party details:\nSupplier: Example Holdings LLC\nCustomer: Example Client Inc.',
    'Sample Parties\nSupplier: Example Holdings LLC\nCustomer: Example Client Inc.',
    'Example Parties\nSupplier: Example Holdings LLC\nCustomer: Example Client Inc.',
    'Example of party details:\n1. Parties\nSupplier: Example Holdings LLC\nCustomer: Example Client Inc.',
    'Example of party details:\n1. Parties\nCustomer: Example Client Inc.\n2. Supplier\nSupplier: Example Holdings LLC',
])
def test_example_party_details_do_not_ground_a_supplier(text):
    result = attribute_vendor(text)
    assert (result.state, result.vendor) == (Evidence.NONE, None)

def test_real_party_roles_remain_grounded_after_example_details():
    result = attribute_vendor(
        'Example of party details:\nSupplier: Example Holdings LLC\nCustomer: Example Client Inc.\n'
        'Operative parties\nSupplier: Alder Quay LLC\nCustomer: Pine Ridge Inc.'
    )
    assert (result.state, result.vendor) == (Evidence.GROUNDED, 'Alder Quay LLC')


def test_operative_role_columns_do_not_bind_to_the_sample_columns_above():
    parts = [
        (0.08, ((0.10, "Example of party details:"),)),
        (0.12, ((0.10, "Supplier"), (0.55, "Customer"))),
        (0.14, ((0.10, "Example Holdings LLC"), (0.55, "Example Client Inc."))),
        (0.25, ((0.10, "Operative parties"),)),
        (0.28, ((0.10, "Supplier"), (0.55, "Customer"))),
        (0.30, ((0.10, "Alder Quay LLC"), (0.55, "Pine Ridge Inc."))),
    ]
    words = tuple(word for y, cells in parts for word in _row(y, *cells))
    text = "\n".join(" ".join(name for _, name in cells) for _, cells in parts)
    assert attribute_vendor(text, [words]).vendor == "Alder Quay LLC"
