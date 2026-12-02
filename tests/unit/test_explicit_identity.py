import pytest

from orin.identity import explicit_identity


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "\n\f  Master Services Agreement\n\n"
            "Customer: Rivenshade Archives Ltd.\nSupplier Legal Name: eKestrel Signal, Inc.\n"
            "Services will be ordered under a separate Statement of Work.",
            ("MSA", "eKestrel Signal, Inc."),
            id="exact-heading-over-inline-reference",
        ),
        pytest.param(
            "Statement of\u00a0Work\r\nEffective Date: 1 May 2027\r\n"
            "Service Provider\r\nÅngström & Solaire GmbH\r\nClient: New Harbor Research LLC",
            ("SOW", "Ångström & Solaire GmbH"),
            id="stacked-role-and-name",
        ),
        pytest.param(
            "Private and Confidential\nMutual Non‑Disclosure Agreement\n"
            "This Agreement is entered into between Rill Dock Ltd. (“Client”) and "
            "nuMosaic, S.A. (“Service Provider”).\nThe parties agree to protect shared designs.",
            ("NDA", "nuMosaic, S.A."),
            id="quoted-preamble-definition",
        ),
        pytest.param(
            "Master Services Agreement\n"
            "This Master Services Agreement is entered into as of 7 July 2027 by and between:\n"
            "Dock Lantern Inc. (the “Customer”);\n"
            "and eSpire für Werkzeuge GmbH (the “Supplier”).",
            ("MSA", "eSpire für Werkzeuge GmbH"),
            id="dated-preamble-and-stacked-party-definitions",
        ),
        pytest.param(
            "PURCHASE ORDER\nOrder Number: 0192\n"
            "Buyer: Hawthorn Lift Ltd.    Supplier: Needle & Quay Oy\n"
            "Supplier: NEEDLE & QUAY OY\nDeliver by the last day of May.",
            ("PO", "Needle & Quay Oy"),
            id="columns-and-repeat-of-same-entity",
        ),
        pytest.param(
            "Purchase Order\nVendor Legal Entity: Candela y Hilo S.L.",
            ("PO", "Candela y Hilo S.L."),
            id="explicit-legal-entity-field",
        ),
        pytest.param(
            "PURCHASE ORDER\nSupplier: Needle & Quay Oy\tBuyer — Hawthorn Lift Ltd.",
            ("PO", "Needle & Quay Oy"),
            id="tab-separated-buyer-using-dash-delimiter",
        ),
        pytest.param(
            "Amendment\nParties\nVendor: Cartograph North LLC\n"
            "Counterparty: Clearfen Centre Ltd.\nThis amends clause 2 of the Master Services Agreement.",
            ("AMD", "Cartograph North LLC"),
            id="amendment-not-underlying-agreement",
        ),
        pytest.param(
            "Software License Agreement\nRidge & Orbit PLC (\"Provider\")\n"
            "Licensee: Clapperbank Computing Inc.",
            ("LICENSE", "Ridge & Orbit PLC"),
            id="unprefixed-party-definition",
        ),
        pytest.param(
            "Service Agreement\nProvider — mioRiver Pty Ltd.\nClient: Grey Canal Ltd.",
            ("CONTRACT", "mioRiver Pty Ltd."),
            id="generic-service-contract-with-explicit-role",
        ),
        pytest.param(
            "Statement of Work\nVendor: eKestrel Signal, l.L.c.\nSupplier: EKESTREL SIGNAL LLC\n"
            "Customer: eKestrel Signal, l.L.p.",
            ("SOW", "eKestrel Signal, l.L.c."),
            id="punctuation-and-case-variants-preserve-source-and-distinct-forms",
        ),
        pytest.param(
            "Statement of Work\nVendor: Cedar Span LLC\nCustomer: Cedarspan, LLC",
            ("SOW", "Cedar Span LLC"),
            id="separate-name-words-are-not-equivalent-to-one-word",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nSupplier address: 10 Harbor Road",
            ("PO", "Alder Quay LLC"),
            id="ordinary-supplier-metadata-does-not-declare-another-party",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\n"
            "The terms of Statement of Work No. 2 apply to this order.",
            ("PO", "Alder Quay LLC"),
            id="inline-reference-to-a-numbered-agreement-is-not-a-second-document",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\n\f"
            "Statement of Work No. 2\nThe scope is provided for reference.",
            ("PO", "Alder Quay LLC"),
            id="numbered-caption-alone-is-not-another-party-block",
        ),
    ],
)
def test_explicit_identity_requires_a_heading_and_direct_role(text, expected):
    assert explicit_identity(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "Delivery cover sheet\nDocuments attached:\n\nSTATEMENT OF WORK\nVendor: Thistle Loom Ltd.",
            id="standalone-referenced-title-after-cover-sheet",
        ),
        pytest.param(
            "Related agreement: Statement of Work\nSupplier: Thistle Loom Ltd.",
            id="inline-referenced-title-with-explicit-supplier",
        ),
        pytest.param(
            "STATEMENT OF WORK\nFor reference only\nSupplier: Thistle Loom Ltd.",
            id="reference-copy-with-heading-and-role",
        ),
        pytest.param(
            "STATEMENT OF WORK\nSupplier: Thistle Loom Ltd.\nSoftware License Agreement (Draft)",
            id="draft-competing-title",
        ),
        pytest.param(
            "STATEMENT OF WORK\nSupplier: Thistle Loom Ltd.\nPurchase Order (Draft for comments)",
            id="competing-heading-annotated-as-discussion-draft",
        ),
        pytest.param(
            "DRAFT — STATEMENT OF WORK\nSupplier: Thistle Loom Ltd.",
            id="draft-is-not-a-clean-heading",
        ),
        pytest.param(
            "STATEMENT OF WORK\nSupplier: Thistle Loom Ltd.\n\fPURCHASE ORDER\nBuyer: Sternbank Ltd.",
            id="multiple-document-headings",
        ),
        pytest.param(
            "STATEMENT OF WORK\nSTATEMENT OF WORK\nSupplier: Thistle Loom Ltd.",
            id="repeated-heading-can-be-a-merged-document",
        ),
        pytest.param(
            "Statement of Work\nCustomer: Evening Bell Ltd.\nCounterparty: Thistle Loom GmbH",
            id="counterparty-and-customer-do-not-imply-vendor",
        ),
        pytest.param(
            "Statement of Work\nVendor / Customer: Thistle Loom Ltd.\nSupplier: Evening Bell GmbH",
            id="combined-role-cannot-be-ignored-in-favor-of-another-field",
        ),
        pytest.param(
            "Statement of Work\nProvider: Thistle Loom Ltd.\nCustomer: THISTLE LOOM LTD.",
            id="same-entity-assigned-incompatible-roles",
        ),
        pytest.param(
            "Statement of Work\nCompany: Thistle Loom Ltd.\nContract owner: Evening Bell GmbH",
            id="legal-entities-without-a-supplier-role",
        ),
        pytest.param(
            "Statement of Work\nSupplier: Thistle Loom Ltd.\nVendor: Evening Bell GmbH",
            id="different-entities-across-supplier-role-synonyms",
        ),
        pytest.param(
            "Statement of Work\nSuppliers: Thistle Loom Ltd. and Evening Bell GmbH",
            id="multiple-suppliers-in-a-single-field",
        ),
        pytest.param(
            "Statement of Work\nSupplier: Thistle Loom Ltd. and Evening Bell GmbH",
            id="single-role-with-more-than-one-legal-entity",
        ),
        pytest.param(
            "Statement of Work\nSupplier: TBD\nProvider: Thistle Loom Ltd.",
            id="unresolved-supplier-field-alongside-valid-provider",
        ),
        pytest.param(
            "Statement of Work\nVendor: on behalf of Thistle Loom Ltd.",
            id="agent-label-does-not-name-the-supplying-entity",
        ),
        pytest.param(
            "Statement of Work\nVendor: See attached pricing from Thistle Loom Ltd.",
            id="supplier-field-refers-to-source-instead-of-identifying-entity",
        ),
        pytest.param(
            "Statement of Work\nVendor: To be provided by Thistle Loom Ltd.",
            id="supplier-field-contains-a-prose-placeholder",
        ),
        pytest.param(
            "Statement of Work\nThis copy originally identified Thistle Loom Ltd. (\"Supplier\")",
            id="prose-qualified-name-is-not-a-party-definition",
        ),
        pytest.param(
            "Statement of Work\nThistle Loom Ltd. (\"Supplier\") and Evening Bell GmbH",
            id="incomplete-party-definition-does-not-rule-out-competing-supplier",
        ),
        pytest.param(
            "Statement of Work\nProvider: Thistle Loom Ltd.\n"
            "Evening Bell GmbH (\"Supplier\") remains subject to onboarding.",
            id="qualified-competing-role-is-not-silently-dropped",
        ),
        pytest.param(
            "Statement of Work\nSupplier: Thistle Loom\nContract file: Thistle_Loom_Ltd_SOW.pdf",
            id="trade-name-cannot-be-completed-from-file-name",
        ),
        pytest.param(
            "Statement of Work\nThis document specifies regional entitlements.\n"
            "Schedule A: historical supplier data\nSupplier: Thistle Loom Ltd.",
            id="supplier-only-in-a-schedule",
        ),
        pytest.param(
            "STATEMENT OF WORK\nThis document lists candidate providers.\n"
            "Between Sternbank Ltd. (\"Customer\") and Thistle Loom Ltd. (\"Vendor\").",
            id="claimed-vendor-outside-opening-party-context",
        ),
        pytest.param(
            "Statement of Work\nSupplier: Thistle Loom Ltd.\n\n"
            "Operations are described below.\n\nFor the Supplier:\nEvening Bell GmbH",
            id="conflicting-later-signature-block",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nOR\nBirch Vale LLC\nFinal selection pending.",
            id="unfinished-alternative-on-separate-lines",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nor Birch Vale LLC",
            id="alternative-continues-declaration-on-next-line",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nBirch Vale LLC",
            id="bare-second-entity-in-opening-party-block",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay or Birch Vale LLC",
            id="inline-plain-english-alternative-sharing-one-legal-form",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay OR Birch Vale LLC",
            id="capitalized-alternative-sharing-one-legal-form",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nCo-supplier: Birch Vale LLC",
            id="qualified-supplier-declaration",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nAlternate Supplier: TBD",
            id="pending-qualified-supplier-declaration",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC; Fulfillment partner: Birch Vale LLC",
            id="unrecognized-party-declaration-in-neighboring-field",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nFulfillment partner: Birch Vale LLC",
            id="unrecognized-party-declaration-in-opening-block",
        ),
        pytest.param(
            "Statement of Work\nVendor: Alder Quay LLC\nCustomer: Alder Quay, LLC",
            id="same-entity-rival-role-with-optional-comma",
        ),
        pytest.param(
            "Statement of Work\nVendor: Alder Quay, l.L.c.\nCustomer: ALDER QUAY LLC",
            id="same-entity-rival-role-with-legal-form-punctuation-and-case",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nCo-supplier\nBirch Vale LLC",
            id="qualified-supplier-with-stacked-name",
        ),
        pytest.param(
            "Statement of Work\nSupplier: Alder Quay LLC\n(previous vendor)\nCurrent supplier: Birch Vale LLC",
            id="qualified-supplier-after-opening-block",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\nDelivery is due Friday.\n"
            "For the supplier: Alder Quay LLC\nor Birch Vale LLC",
            id="later-repeated-party-declaration-with-unfinished-alternative",
        ),
        pytest.param(
            "Purchase Order\nSupplier: Alder Quay LLC\n\fSTATEMENT OF WORK NO. 2\nSupplier: Alder Quay LLC",
            id="numbered-title-opens-second-document-with-its-own-supplier",
        ),
        pytest.param(
            "Statement of Work No. 2\nSupplier: Alder Quay LLC",
            id="numbered-title-alone-does-not-establish-document-type",
        ),
    ],
)
def test_explicit_identity_abstains_without_unambiguous_source_evidence(text):
    assert explicit_identity(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "Cobalt Registry | Document ID: CR-781\n"
            "Software License Agreement\nINSTRUMENTATION AND CALIBRATION\n"
            "Document ID: CR-781\n"
            "This document is provided for administrative recordkeeping.\n"
            "It identifies the parties to the license below.\n"
            "Licensee: Iron Orchard Research Ltd.\nProvider: Moss & Loom GmbH\n"
            "1. License grant\n"
            "\fCobalt Registry | Document ID: CR-781\n"
            "Provider: MOSS & LOOM GMBH\nLicensee: Iron Orchard Research Ltd.",
            ("LICENSE", "Moss & Loom GmbH"),
            id="letterhead-and-administrative-note-before-adjacent-roles",
        ),
        pytest.param(
            "Private and Confidential\nKittiwake Records — Contract Ref. 20649/A\n"
            "Statement of Work\nField Sensor Commissioning\n"
            "Service Provider Legal Name — Bright Estuary, Inc.    Client: East Tern PLC\n"
            "Scope of work\nCommission six sensors in October.",
            ("SOW", "Bright Estuary, Inc."),
            id="reference-letterhead-and-one-row-parties",
        ),
    ],
)
def test_explicit_identity_reads_structured_contract_cover(text, expected):
    assert explicit_identity(text) == expected


@pytest.mark.parametrize(
    "opening",
    [
        pytest.param("Delivery cover sheet\nDocuments attached:\nSOFTWARE LICENSE AGREEMENT\n", id="delivery-wrapper"),
        pytest.param("Cover Sheet | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\n", id="indexed-delivery-wrapper"),
        pytest.param("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\nAttachments:\n",
                     id="attachment-list"),
        pytest.param("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\nTABLE OF CONTENTS\n", id="contents"),
        pytest.param("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\nExhibit A: Prior parties\n",
                     id="exhibit"),
        pytest.param("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\nAmendment No. 2\n", id="amendment"),
        pytest.param("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\n2. Fees and charges\n", id="terms"),
        pytest.param(
            "West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\n"
            "This document is provided for filing. Licensee shall pay by the tenth of each month.\n",
            id="operative-language-inside-prologue",
        ),
        pytest.param(
            "West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\n"
            "Document ID: WD-68\n",
            id="mismatched-reference",
        ),
        pytest.param("West Docks | Document ID: WD-67\n\fSOFTWARE LICENSE AGREEMENT\n", id="title-on-another-page"),
        pytest.param("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\n\f", id="roles-on-another-page"),
    ],
)
def test_explicit_identity_does_not_treat_body_or_attachment_roles_as_cover_roles(opening):
    assert explicit_identity(opening + "Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.") is None


@pytest.mark.parametrize(
    "declarations",
    [
        pytest.param("Provider: Ledge & Reed PLC", id="no-opposing-party"),
        pytest.param("Provider: Ledge & Reed PLC\nBuyer account: 7793\nLicensee: Oxeye Labs Ltd.", id="nonadjacent"),
        pytest.param("Provider: Ledge & Reed PLC\nLicensee: LEDGE & REED, P.L.C.", id="same-entity-in-both-roles"),
        pytest.param("Provider / Licensee: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.", id="combined-roles"),
        pytest.param("Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.\nCo-provider: Ledge & Reeds PLC",
                     id="rival"),
        pytest.param("Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.\nSupplier: Ledge & Reeds PLC",
                     id="near-name"),
        pytest.param("Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.\nDocuments attached:",
                     id="transmittal-list"),
        pytest.param("Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.\n\fPURCHASE ORDER", id="split-document"),
        pytest.param(
            "Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.\n\fSTATEMENT OF WORK NO. 2\n"
            "Provider: Ledge & Reed PLC",
            id="numbered-split-document",
        ),
        pytest.param("Provider: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.\nNot for execution", id="draft"),
        pytest.param("Prov1der: Ledge & Reed PLC\nLicensee: Oxeye Labs Ltd.", id="damaged-role"),
        pytest.param("Provider: Le�ge & Reed PLC\nLicensee: Oxeye Labs Ltd.", id="damaged-entity"),
    ],
)
def test_explicit_identity_abstains_when_structured_cover_parties_are_unclear(declarations):
    assert explicit_identity("West Docks | Document ID: WD-67\nSOFTWARE LICENSE AGREEMENT\n" + declarations) is None
