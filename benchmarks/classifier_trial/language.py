# ruff: noqa: E501  # each clause sentence stays on one line so it reads as rendered
"""Fictional wording pools for the classifier trial corpus.

Every pool is partitioned across fit, val and test by a seeded shuffle in
generate.py, so a title, clause, reference sentence or name root never appears
in more than one split. Placeholders are filled per document.
"""

CLASSES = ("MSA", "SOW", "NDA", "PO", "AMD", "LICENSE")

AMENDABLE = {
    "MSA": "Master Services Agreement",
    "LICENSE": "Software License Agreement",
    "NDA": "Mutual Non-Disclosure Agreement",
    "SOW": "Statement of Work No. {n}",
}

TITLES = {
    "MSA": [
        "Master Services Agreement",
        "Master Professional Services Agreement",
        "Master Agreement for Consulting Services",
        "General Terms and Conditions for Services",
        "Framework Services Agreement",
        "Master Subscription and Services Agreement",
        "Umbrella Agreement for Professional Services",
    ],
    "SOW": [
        "Statement of Work No. {n}",
        "Work Order No. {n}",
        "Project Statement: {project}",
        "Scope of Work for {project}",
        "Services Schedule No. {n}",
        "Task Order {n}",
        "Engagement Description: {project}",
    ],
    "NDA": [
        "Mutual Non-Disclosure Agreement",
        "Confidentiality Agreement",
        "Unilateral Nondisclosure Agreement",
        "Agreement Regarding Proprietary Information",
        "Confidential Disclosure Agreement",
        "Secrecy Agreement",
        "Evaluation and Confidentiality Undertaking",
    ],
    "PO": [
        "Purchase Order",
        "Purchase Order {po}",
        "Procurement Order",
        "Supply Order No. {po}",
        "Order for Goods and Services",
        "Buyer's Order {po}",
        "Requisition and Purchase Order",
    ],
    "AMD": [
        "Amendment No. {k} to the {base}",
        "First Amendment to the {base}",
        "Addendum {k} to the {base}",
        "Modification Agreement: {base}",
        "Change Agreement Relating to the {base}",
        "Contract Amendment {k}",
        "Letter Agreement Amending the {base}",
    ],
    "LICENSE": [
        "Software License Agreement",
        "End User License Agreement",
        "Enterprise License Agreement",
        "Subscription License Terms",
        "Technology Licensing Agreement",
        "Content License Agreement",
        "Patent and Software License",
    ],
}

INTROS = {
    "MSA": [
        "This agreement sets out the terms on which {vendor} will provide services to {client} from time to time.",
        "{client} expects to engage {vendor} for a series of projects and wants one set of terms to apply to all of them.",
        "These terms apply to all services {vendor} provides to {client} during the term, whatever the project.",
    ],
    "SOW": [
        "This document describes the services {vendor} will perform for {client} for the {project} engagement.",
        "{client} has asked {vendor} to carry out the {project} project described below.",
        "The following sets out the activities, timeline and charges for the {project} work.",
    ],
    "NDA": [
        "The parties wish to exchange information for the purpose of evaluating a possible business relationship.",
        "{client} and {vendor} expect to share sensitive material while they discuss working together.",
        "To protect material shared during their discussions, the parties agree as follows.",
    ],
    "PO": [
        "{client} orders the goods and services listed below from {vendor} on the terms stated in this order.",
        "Please supply the following items to {client} at the prices and on the dates shown.",
        "{vendor} is authorised to ship the items listed below and invoice {client} accordingly.",
    ],
    "AMD": [
        "{vendor} and {client} are parties to the {base} dated {date2} and now wish to change certain of its terms.",
        "The parties signed the {base} on {date2} and agree to revise it as set out below.",
        "This document changes the {base} between {client} and {vendor} dated {date2}.",
    ],
    "LICENSE": [
        "{vendor} owns certain software and documentation and is willing to make them available to {client}.",
        "{client} wishes to use {vendor}'s software products on the terms below.",
        "These terms govern {client}'s use of the products identified in the schedule.",
    ],
}

CLAUSES = {
    "MSA": [
        (
            "Scope",
            "This Agreement governs every engagement between the parties. Specific services will be described in individual ordering documents executed under it.",
        ),
        (
            "Term and Renewal",
            "This Agreement begins on the Effective Date and continues for {years} years, renewing automatically for successive one-year periods unless either party gives ninety days' notice.",
        ),
        (
            "Invoicing",
            "{vendor} will invoice monthly in arrears. Undisputed amounts are payable within {net} days of receipt.",
        ),
        (
            "Independent Contractor",
            "{vendor} performs the services as an independent contractor and is solely responsible for its personnel, taxes and benefits.",
        ),
        (
            "Insurance",
            "{vendor} will maintain commercial general liability insurance of not less than {amount} per occurrence throughout the term.",
        ),
        (
            "Indemnification",
            "Each party will defend and indemnify the other against third-party claims arising from its gross negligence or wilful misconduct.",
        ),
        (
            "Limitation of Liability",
            "Neither party's aggregate liability will exceed the fees paid in the twelve months preceding the claim.",
        ),
        (
            "Change Control",
            "Either party may request changes to an engagement. No change is binding until both parties sign a written change request.",
        ),
        (
            "Key Personnel",
            "{vendor} will not replace personnel designated as key without {client}'s prior written approval, which will not be unreasonably withheld.",
        ),
        (
            "Subcontracting",
            "{vendor} may use subcontractors only with consent and remains responsible for their performance as if it were its own.",
        ),
    ],
    "SOW": [
        (
            "Deliverables",
            "{vendor} will deliver a requirements document, a configured environment and a final handover report for {project}.",
        ),
        (
            "Milestones",
            "Work will proceed in {phases} phases. Each phase ends with a review meeting and written sign-off by {client}.",
        ),
        (
            "Acceptance Criteria",
            "A deliverable is accepted when {client} confirms in writing that it meets the criteria in this document or ten business days pass without a rejection notice.",
        ),
        (
            "Project Schedule",
            "Work begins on {date} and is expected to finish within {weeks} weeks, subject to timely access to {client} systems.",
        ),
        (
            "Assumptions",
            "{client} will provide a project sponsor, test data and workspace. Delays caused by missing inputs extend the schedule day for day.",
        ),
        (
            "Staffing",
            "{vendor} will assign a project lead and {headcount} consultants for the duration of the engagement.",
        ),
        ("Fees", "Services are billed on a {basis} basis. The estimated total for this engagement is {amount}."),
        (
            "Out of Scope",
            "Data migration, end-user training and production support are excluded from this engagement unless added in writing.",
        ),
        (
            "Governance",
            "The project leads will meet weekly and escalate unresolved issues to the steering group within five business days.",
        ),
        ("Location", "Services will be performed remotely, with up to {trips} on-site visits to the {client} offices."),
    ],
    "NDA": [
        (
            "Confidential Information",
            "Confidential Information means all non-public business, technical and financial information disclosed by one party to the other, in any form.",
        ),
        (
            "Exclusions",
            "Information is not confidential if it is public through no fault of the recipient, was already known to it, or is independently developed.",
        ),
        (
            "Permitted Use",
            "The recipient will use Confidential Information solely to evaluate the proposed relationship and for no other purpose.",
        ),
        (
            "Duration of Obligations",
            "The obligations in this document continue for {years} years after the last disclosure, and for trade secrets for as long as they remain secret.",
        ),
        (
            "Return or Destruction",
            "On request, the recipient will promptly return or destroy all Confidential Information and certify that it has done so.",
        ),
        (
            "No Rights Granted",
            "Disclosure does not grant the recipient any right in the disclosing party's patents, copyrights or other intellectual property.",
        ),
        (
            "Compelled Disclosure",
            "If the recipient is legally required to disclose Confidential Information, it will give prompt notice so the discloser may seek protection.",
        ),
        (
            "Equitable Relief",
            "Unauthorised disclosure may cause irreparable harm, and the disclosing party may seek injunctive relief in addition to other remedies.",
        ),
        (
            "Need to Know",
            "The recipient may share Confidential Information only with employees and advisers who need it and who are bound by similar duties.",
        ),
        (
            "Residual Knowledge",
            "Nothing restricts either party from using general skills and know-how retained in the unaided memory of its personnel.",
        ),
    ],
    "PO": [
        (
            "Ship To",
            "Deliver to {client}, Receiving Dock {dock}, {city}. Each shipment must reference the order number on the packing slip.",
        ),
        (
            "Delivery Date",
            "Goods must arrive no later than {date}. Partial shipments require prior approval from the buyer.",
        ),
        ("Payment Terms", "Net {net} days from receipt of a correct invoice referencing this order number."),
        (
            "Pricing",
            "Prices stated on this order are firm and include packaging, freight and insurance unless otherwise noted.",
        ),
        (
            "Taxes",
            "Sales tax, where applicable, must be shown separately on the invoice. {client} is exempt from certain taxes under certificate {cert}.",
        ),
        (
            "Acceptance of Order",
            "Shipment of any item constitutes acceptance of this order on the terms printed here and on the reverse.",
        ),
        (
            "Inspection",
            "All goods are subject to inspection on arrival, and nonconforming items may be returned at the seller's expense.",
        ),
        (
            "Buyer Contact",
            "Questions about this order should be directed to the buyer, {person}, quoting the order number.",
        ),
        (
            "Shipping Terms",
            "FOB destination. Title and risk of loss pass to {client} on delivery to the address above.",
        ),
        (
            "Cancellation",
            "{client} may cancel any undelivered portion of this order by written notice without liability.",
        ),
    ],
    "AMD": [
        (
            "Replacement of Section {sec}",
            "Section {sec} of the Agreement is deleted in its entirety and replaced with the text set out in this document.",
        ),
        ("Extension of Term", "The term of the Agreement is extended so that it now expires on {date}."),
        (
            "Revised Exhibit",
            "Exhibit {exhibit} to the Agreement is replaced by the revised Exhibit {exhibit} attached to this document.",
        ),
        (
            "No Other Changes",
            "Except as expressly changed here, the Agreement remains unchanged and in full force and effect.",
        ),
        (
            "Definitions",
            "Capitalised terms used but not defined here have the meanings given to them in the Agreement.",
        ),
        ("Revised Fees", "With effect from {date}, the fees payable under the Agreement increase by {pct} percent."),
        (
            "Effective Date of Changes",
            "The changes in this document take effect on the date of the last signature below.",
        ),
        (
            "Order of Precedence",
            "If this document conflicts with the Agreement, this document prevails to the extent of the conflict.",
        ),
        (
            "New Section {sec}",
            "A new Section {sec} is inserted into the Agreement requiring {vendor} to provide quarterly security reports.",
        ),
        ("Ratification", "The parties ratify and confirm the Agreement as modified by this document."),
    ],
    "LICENSE": [
        (
            "Grant",
            "{vendor} grants {client} a non-exclusive, non-transferable right to install and use the Software for its internal business purposes.",
        ),
        (
            "Restrictions",
            "{client} will not reverse engineer, decompile, sublicense or rent the Software, or use it to provide services to third parties.",
        ),
        ("Fees", "{client} will pay the fees in the schedule below annually in advance."),
        ("Authorised Users", "Use is limited to {seats} named users. Additional users require an additional fee."),
        (
            "Maintenance and Support",
            "Support includes error corrections and updates released during the term, provided through the {vendor} support portal.",
        ),
        (
            "Audit",
            "{vendor} may audit {client}'s use of the Software once per year on thirty days' notice to verify compliance.",
        ),
        (
            "Ownership",
            "{vendor} retains all right, title and interest in the Software, including all copies and derivative works.",
        ),
        (
            "Third-Party Components",
            "The Software includes open source components governed by their own terms, listed in the documentation.",
        ),
        (
            "Effect of Termination",
            "On termination, {client} will stop using the Software and delete all copies within fifteen days.",
        ),
        ("Export", "{client} will comply with all applicable export control laws in its use of the Software."),
    ],
}

# Sentences naming other document types. The label is always the document's own type.
REFERENCES = {
    "MSA": [
        "Each Statement of Work and Purchase Order issued under this Agreement forms a separate contract incorporating these terms.",
        "The Mutual Non-Disclosure Agreement dated {date2} between the parties is superseded by the confidentiality terms below.",
        "Software licensed by {vendor} remains subject to its Software License Agreement and not to these terms.",
        "Any amendment to this Agreement must be in writing and signed by both parties.",
        "Purchase Order {po} issued before the Effective Date is governed by this Agreement.",
        "In the event of conflict, this Agreement prevails over any Statement of Work unless the Statement of Work expressly states otherwise.",
    ],
    "SOW": [
        "This document is issued under the Master Services Agreement dated {date2} between {vendor} and {client}.",
        "{client} will issue a Purchase Order for the fees in this document before work begins.",
        "Confidentiality is governed by the Non-Disclosure Agreement executed on {date2}.",
        "Licences for third-party software are not provided under this document and require a separate License Agreement.",
        "This document replaces Amendment No. 1 to the previous engagement description.",
        "Invoices must quote Purchase Order {po} to be paid.",
    ],
    "NDA": [
        "Nothing in this document obliges either party to enter into a Master Services Agreement, Statement of Work or Purchase Order.",
        "Any licence to use Confidential Information must be granted in a separately signed License Agreement.",
        "This document may be amended only in a writing signed by both parties.",
        "If the parties later sign a Master Services Agreement, its confidentiality terms will replace these terms.",
        "Pricing, Purchase Order terms and product roadmaps are Confidential Information.",
        "This document does not amend any existing supply or services contract between the parties.",
    ],
    "PO": [
        "This order is issued under the Master Services Agreement between {client} and {vendor}.",
        "Services ordered here are described in Statement of Work No. {n}.",
        "Software items are subject to the publisher's End User License Agreement.",
        "This order supersedes Amendment No. {k} issued against the prior order.",
        "Information on this order is subject to the Non-Disclosure Agreement between the parties.",
        "Terms in any seller quotation or Master Agreement do not apply unless referenced above.",
    ],
    "AMD": [
        "The Statement of Work and Purchase Orders issued under the {base} are not affected by this document.",
        "All references in the {base} to the Agreement mean the {base} as amended.",
        "The Non-Disclosure Agreement between the parties continues to apply.",
        "{client} will issue a new Purchase Order for the revised fees.",
        "The License Agreement terms incorporated by reference in the {base} remain unchanged.",
        "This document is entered into under Section {sec} of the {base}.",
    ],
    "LICENSE": [
        "Fees are payable on receipt of a Purchase Order from {client}.",
        "Implementation services are provided under a separate Master Services Agreement and Statement of Work.",
        "The confidentiality terms of the Mutual Non-Disclosure Agreement dated {date2} apply to the Software.",
        "No amendment to this document is binding unless signed by an officer of {vendor}.",
        "Purchase Order {po} identifies the licensed products and quantities.",
        "This document prevails over the terms of any Master Agreement between the parties.",
    ],
}

GENERIC = [
    (
        "Governing Law",
        "This document is governed by the laws of the State of {state}, without regard to its conflict of law rules.",
    ),
    ("Notices", "Notices must be in writing and delivered by hand, courier or email to the addresses shown above."),
    (
        "Entire Agreement",
        "This document is the entire agreement of the parties on its subject and supersedes all prior discussions.",
    ),
    ("Severability", "If any provision is held unenforceable, the remaining provisions continue in full effect."),
    (
        "Counterparts",
        "This document may be signed in counterparts, each of which is an original and all of which form one instrument.",
    ),
    ("Waiver", "A failure to enforce any provision is not a waiver of the right to enforce it later."),
    (
        "Assignment",
        "Neither party may assign this document without the other's consent, except to a successor of its entire business.",
    ),
    (
        "Force Majeure",
        "Neither party is liable for delay caused by events beyond its reasonable control, including fire, flood and strikes.",
    ),
    ("Headings", "Headings are for convenience only and do not affect interpretation."),
    ("Survival", "Provisions that by their nature should survive termination will survive."),
    (
        "Changes in Writing",
        "No change to this document is effective unless made in writing and signed by both parties.",
    ),
    (
        "Disputes",
        "The parties will try to resolve disputes through good-faith negotiation before starting proceedings in {state}.",
    ),
    ("Compliance with Laws", "Each party will comply with all laws and regulations applicable to its performance."),
    ("Electronic Signatures", "Signatures delivered electronically are as binding as originals."),
    ("Publicity", "Neither party will use the other's name or marks in publicity without prior written consent."),
]

TABLE_RATES = {"MSA": 0.15, "SOW": 0.6, "NDA": 0.0, "PO": 0.9, "AMD": 0.2, "LICENSE": 0.35}

ROLES = {
    "MSA": [("Supplier", "Customer"), ("Service Provider", "Client"), ("Contractor", "Company")],
    "SOW": [("Consultant", "Client"), ("Supplier", "Customer"), ("Provider", "Company")],
    "NDA": [("First Party", "Second Party"), ("Disclosing Party", "Recipient"), ("Party A", "Party B")],
    "PO": [("Seller", "Buyer"), ("Supplier", "Purchaser"), ("Vendor", "Ordering Party")],
    "AMD": [("Supplier", "Customer"), ("Provider", "Client"), ("Contractor", "Company")],
    "LICENSE": [("Licensor", "Licensee"), ("Vendor", "Customer"), ("Provider", "Subscriber")],
}

# Column headers and row names are partitioned by split like every other pool.
TABLES = {
    "PO": {
        "headers": [
            ["Item", "Qty", "Unit price", "Amount"],
            ["Description", "Quantity", "Price", "Line total"],
            ["Part", "Units", "Rate", "Extended"],
        ],
        "items": [
            "Laptop docking station",
            "Network switch 24-port",
            "Implementation services",
            "Annual support plan",
            "Toner cartridges",
            "Barcode scanners",
            "Server rack shelf",
            "Office chairs",
            "Label printer",
            "Safety gloves",
            "Wireless headsets",
            "Monitor arms",
            "Field tablets",
            "Pallet wrap",
            "Backup drives",
        ],
    },
    "SOW": {
        "headers": [
            ["Milestone", "Target date", "Fee"],
            ["Deliverable", "Due", "Amount"],
            ["Stage", "Completion", "Payment"],
        ],
        "items": [
            "Discovery complete",
            "Design approved",
            "Build complete",
            "User testing signed off",
            "Go-live",
            "Hypercare closed",
            "Requirements baselined",
            "Prototype demo",
            "Data load verified",
            "Training delivered",
            "Cutover rehearsal",
            "Final report",
        ],
    },
    "LICENSE": {
        "headers": [
            ["Product", "Users", "Annual fee"],
            ["Module", "Seats", "Yearly charge"],
            ["Licensed item", "Quantity", "Fee per year"],
        ],
        "items": [
            "Core Platform",
            "Reporting Module",
            "API Access",
            "Archive Add-on",
            "Mobile App",
            "Workflow Engine",
            "Analytics Pack",
            "Audit Trail",
            "Connector Suite",
            "Sandbox Environment",
            "Search Add-on",
            "Identity Module",
        ],
    },
    "MSA": {
        "headers": [["Role", "Hourly rate"], ["Resource", "Rate per hour"], ["Personnel category", "Billing rate"]],
        "items": [
            "Project manager",
            "Senior consultant",
            "Analyst",
            "Architect",
            "Developer",
            "Tester",
            "Engagement lead",
            "Data engineer",
            "Designer",
            "Trainer",
            "Support specialist",
            "Business analyst",
        ],
    },
    "AMD": {
        "headers": [
            ["Item", "Previous", "Revised"],
            ["Charge", "Old amount", "New amount"],
            ["Fee", "Before", "After"],
        ],
        "items": [
            "Monthly service fee",
            "Support charge",
            "Hosting fee",
            "Per-user fee",
            "Setup fee",
            "Travel cap",
            "Storage charge",
            "Minimum commitment",
            "Overage rate",
            "Training fee",
            "Maintenance fee",
            "Licence uplift",
        ],
    },
}

# Out-of-taxonomy business documents. The correct outcome is abstention.
OOD = {
    "invoice": {
        "titles": ["Invoice", "Tax Invoice {po}", "Invoice for Services Rendered"],
        "intro": "{vendor} requests payment from {client} for the items below.",
        "clauses": [
            ("Remit To", "Pay by bank transfer to the account shown. Quote invoice number {n} with payment."),
            ("Reference", "Billed against Purchase Order {po} and Statement of Work No. {k}."),
            ("Due Date", "Payment is due within {net} days. Late amounts accrue interest at one percent per month."),
        ],
        "table": 0.95,
    },
    "cover_letter": {
        "titles": ["Re: Executed Documents", "Transmittal Letter", "Re: Renewal Paperwork"],
        "intro": "Dear {person}, please find enclosed the documents discussed on our call last week.",
        "clauses": [
            ("Enclosures", "Enclosed are a countersigned Master Services Agreement and the related Statement of Work."),
            ("Next Steps", "Please return one signed copy of the Amendment and issue the Purchase Order by {date}."),
            ("Contact", "Call me with any questions. Kind regards, {person}, {vendor}."),
        ],
        "table": 0.0,
    },
    "board_resolution": {
        "titles": [
            "Resolutions of the Board of Directors",
            "Written Consent of the Board",
            "Certificate of Resolutions",
        ],
        "intro": "The directors of {vendor} adopt the following resolutions by written consent.",
        "clauses": [
            (
                "Authority",
                "Resolved, that the officers are authorised to negotiate and sign a Master Services Agreement with {client}.",
            ),
            ("Signatories", "Resolved, that {person} may sign Purchase Orders and License Agreements up to {amount}."),
            ("Ratification", "Resolved, that all prior acts consistent with these resolutions are ratified."),
        ],
        "table": 0.0,
    },
    "insurance_certificate": {
        "titles": ["Certificate of Liability Insurance", "Evidence of Coverage", "Insurance Certificate"],
        "intro": "This certificate is issued as a matter of information only and confers no rights on the holder.",
        "clauses": [
            ("Insured", "{vendor}, as required by the Master Services Agreement with {client}."),
            ("Coverage", "General liability {amount} each occurrence. Policy period ends {date}."),
            ("Holder", "{client} is named as additional insured where required by written contract."),
        ],
        "table": 0.7,
    },
    "meeting_minutes": {
        "titles": ["Minutes of Steering Committee Meeting", "Meeting Notes", "Quarterly Business Review Minutes"],
        "intro": "Attendees from {vendor} and {client} met on {date} to review progress.",
        "clauses": [
            (
                "Discussion",
                "The group reviewed the open Statement of Work and the draft Amendment to the License Agreement.",
            ),
            ("Decisions", "{client} will issue Purchase Order {po} once the Non-Disclosure Agreement is renewed."),
            ("Actions", "{person} to circulate revised fee schedule before the next meeting."),
        ],
        "table": 0.0,
    },
    "vendor_form": {
        "titles": ["Supplier Information Form", "New Vendor Registration", "Vendor Profile"],
        "intro": "Complete every field. Incomplete forms delay setup for Purchase Orders and payments.",
        "clauses": [
            ("Legal Name", "{vendor}. Tax identifier on file. Remittance address in {city}."),
            ("Banking", "Bank details must be confirmed by phone before the first payment."),
            ("Certifications", "Attach a copy of any signed Master Services Agreement or Non-Disclosure Agreement."),
        ],
        "table": 0.5,
    },
    "privacy_notice": {
        "titles": ["Privacy Notice", "Data Processing Notice", "Notice to Suppliers About Personal Data"],
        "intro": "{client} explains here how it handles personal data about supplier contacts.",
        "clauses": [
            (
                "Data Collected",
                "Names, business emails and phone numbers of supplier personnel named in contracts and orders.",
            ),
            ("Purposes", "Managing Purchase Orders, Statements of Work and supplier payments."),
            ("Rights", "Contacts may request access to or deletion of their data by writing to the privacy office."),
        ],
        "table": 0.0,
    },
}

VENDOR_ROOTS = [
    "Arvel",
    "Briskwater",
    "Calden",
    "Dunmore",
    "Elstree",
    "Fenwick",
    "Galloway",
    "Harrowgate",
    "Ilford",
    "Juniper Vale",
    "Kestrel",
    "Larchmont",
    "Marlowe",
    "Northcote",
    "Oakhurst",
    "Pellham",
    "Quillan",
    "Rookwood",
    "Sandor",
    "Thistledown",
    "Umber",
    "Vantor",
    "Westmere",
    "Yarrow",
    "Zephyrine",
    "Ashcombe",
    "Bellmoor",
    "Corrant",
    "Delvane",
    "Everly",
    "Foxhaven",
    "Glenbrook",
    "Holloway",
    "Islemark",
    "Jarrow",
    "Kilnsey",
    "Lowther",
    "Merrow",
    "Nethercott",
    "Orrin Bay",
]
VENDOR_SUFFIXES = [
    "Systems",
    "Analytics",
    "Logistics",
    "Partners",
    "Labs",
    "Supply",
    "Consulting",
    "Technologies",
    "Software",
    "Industrial",
]
ENTITY = ["LLC", "Inc.", "Ltd.", "Corp.", "GmbH", "LLP"]
CLIENT_ROOTS = [
    "Halvorsen",
    "Pinecrest",
    "Riverton",
    "Stonegate",
    "Bramwell",
    "Cedarline",
    "Wexford",
    "Ambergate",
    "Tamsin",
    "Copperfield",
    "Lindqvist",
    "Mossley",
    "Ravensworth",
    "Saltmarsh",
    "Whitlock",
    "Brightwell",
    "Caverly",
    "Dorrington",
]
CLIENT_SUFFIXES = ["Holdings", "Health", "Retail Group", "Manufacturing", "Foods", "Energy", "Bank", "Mutual"]
PEOPLE = [
    "Dana Kowal",
    "Priya Ramesh",
    "Tomas Lind",
    "Grace Obi",
    "Hugo Marsh",
    "Lena Voss",
    "Ari Benson",
    "Mei Tan",
    "Sam Ortega",
    "Ines Duarte",
]
PROJECTS = [
    "Ledger Migration",
    "Warehouse Analytics",
    "Portal Redesign",
    "Claims Automation",
    "Fleet Telemetry",
    "Payroll Consolidation",
    "Vendor Portal",
    "Data Lake Pilot",
]
STATES = ["Delaware", "New York", "California", "Texas", "Illinois", "Washington", "Ohio", "Georgia"]
CITIES = ["Springfield", "Riverside", "Fairview", "Kingston", "Milford", "Ashland", "Clinton", "Georgetown"]
STAMPS = ["RECEIVED", "COPY", "FILE COPY", "SCANNED", "ARCHIVE"]
