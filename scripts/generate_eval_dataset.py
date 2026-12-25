"""Generate fictional, multi-page PDF evaluation and demo datasets.

The input documents intentionally avoid category/risk words. Category labels,
expected fields and deterministic expected rules are stored only in ground truth.
Running this script replaces only previously generated case folders and known
legacy sample fixtures; it leaves unrelated files untouched.
"""

from __future__ import annotations

import json
import random
import re
import shutil
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import fitz
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
BENCHMARK_CASES = ROOT / "benchmarks" / "cases"
SAMPLES = ROOT / "samples"
# First five benchmark cases are frozen reference fixtures and are never regenerated.
PRESERVED_BENCHMARK_CASES = frozenset({1, 2, 3, 4, 5})

COUNT_DISTRIBUTION = {
    "clean_valid": 10,
    "subtle_conflict": 10,
    "incomplete": 5,
    "noisy_scan": 5,
}

NAMES = [
    "Morgan Reed", "Avery Patel", "Jordan Brooks", "Taylor Nguyen", "Casey Morgan",
    "Riley Shah", "Cameron Ellis", "Quinn Bailey", "Parker Diaz", "Drew Campbell",
    "Alex Kim", "Jamie Rivera", "Robin Cole", "Skylar Bennett", "Emerson Clark",
]
STREETS = [
    "18 Alder Way", "73 Harbor View Road", "204 Juniper Lane", "9 Meadow Court",
    "61 Northfield Drive", "27 Cedar Ridge Avenue", "105 Lakeview Terrace",
]
PERILS = [
    ("windstorm roof damage", "windstorm damage to the dwelling roof"),
    ("pipe discharge", "sudden discharge of water from an interior pipe"),
    ("vehicle collision", "accidental collision damage to the insured vehicle"),
    ("electrical fire", "accidental fire damage to the dwelling"),
    ("hail impact", "hail impact damage to exterior surfaces"),
    ("theft of scheduled equipment", "theft of scheduled personal property"),
    ("glass breakage", "accidental breakage of covered glass"),
    ("falling object damage", "impact from a falling object to the insured structure"),
    ("appliance water leak", "sudden accidental water damage from an appliance supply line"),
    ("rear impact collision", "collision damage to the rear body panel"),
]


@dataclass(frozen=True)
class Scenario:
    number: int
    group: str
    peril: str
    coverage: str
    decision: str
    issue: str = ""
    noisy: bool = False
    missing: tuple[str, ...] = ()


def scenarios() -> list[Scenario]:
    rows: list[Scenario] = []
    for i in range(1, 11):
        peril, coverage = PERILS[(i - 1) % len(PERILS)]
        rows.append(Scenario(i, "clean_valid", peril, coverage, "APPROVE"))

    traps = [
        ("policy_date", "windstorm roof damage", "windstorm damage to the dwelling roof", "REJECT"),
        ("policy_date", "pipe discharge", "sudden discharge of water from an interior pipe", "REJECT"),
        ("invoice_sum", "vehicle collision", "accidental collision damage to the insured vehicle", "REJECT"),
        ("invoice_sum", "electrical fire", "accidental fire damage to the dwelling", "REJECT"),
        ("invoice_total", "hail impact", "hail impact damage to exterior surfaces", "REJECT"),
        ("excluded_peril", "surface water entry", "sudden internal plumbing losses", "REJECT"),
        ("excluded_peril", "gradual roof seepage", "sudden accidental roof damage", "REJECT"),
        ("excluded_peril", "vehicle used in timed competition", "private passenger vehicle collision", "REJECT"),
        ("excluded_peril", "mechanical failure after long-term wear", "accidental impact damage", "REJECT"),
        ("policy_date", "theft of scheduled equipment", "theft of scheduled personal property", "REJECT"),
    ]
    for i, (issue, peril, coverage, decision) in enumerate(traps, 11):
        rows.append(Scenario(i, "subtle_conflict", peril, coverage, decision, issue=issue))

    incomplete = [
        ("windstorm roof damage", "windstorm damage to the dwelling roof", ("incident_date",)),
        ("pipe discharge", "sudden discharge of water from an interior pipe", ("invoice_amount",)),
        ("vehicle collision", "accidental collision damage to the insured vehicle", ("policy_schedule",)),
        ("electrical fire", "accidental fire damage to the dwelling", ("claimed_amount",)),
        ("hail impact", "hail impact damage to exterior surfaces", ("invoice_lines", "incident_date")),
    ]
    for i, (peril, coverage, missing) in enumerate(incomplete, 21):
        rows.append(Scenario(i, "incomplete", peril, coverage, "REVIEW", missing=missing))

    noisy = [
        ("windstorm roof damage", "windstorm damage to the dwelling roof", "APPROVE"),
        ("pipe discharge", "sudden discharge of water from an interior pipe", "REVIEW"),
        ("vehicle collision", "accidental collision damage to the insured vehicle", "APPROVE"),
        ("hail impact", "hail impact damage to exterior surfaces", "REVIEW"),
        ("glass breakage", "accidental breakage of covered glass", "REVIEW"),
    ]
    for i, (peril, coverage, decision) in enumerate(noisy, 26):
        rows.append(Scenario(i, "noisy_scan", peril, coverage, decision, noisy=True,
                             missing=("invoice_amount",) if decision == "REVIEW" else ()))
    return rows


def _line_items(s: Scenario, claim_amount: int, invoice_total: int) -> list[tuple[str, int]]:
    if s.issue == "invoice_sum":
        return [("Replacement assembly", invoice_total // 2), ("Labor and finishing", invoice_total // 2)]
    if s.issue == "invoice_total":
        return [("Roofing materials", claim_amount // 2), ("Installation labor", claim_amount // 2)]
    a = claim_amount // 2
    b = claim_amount // 3
    return [("Materials and replacement components", a), ("Specialist labor", b), ("Finishing and disposal", claim_amount - a - b)]


def _policy_document_pages(
    *,
    scenario: Scenario,
    policy_ref: str,
    insured: str,
    address: str,
    effective: str,
    expiry: str,
    deductible: int,
    limit: int,
    schedule_missing: bool,
    case_exclusion: str,
) -> list[tuple[str, Any]]:
    """Build a dense, numbered 7-8 page policy; the specific provision is clause 5.3."""
    limit_text = "" if schedule_missing else f"${limit:,.2f}"
    deductible_text = "" if schedule_missing else f"${deductible:,.2f}"
    declarations = [
        ["Policy reference", policy_ref], ["Named insured", insured], ["Risk address", address],
        ["Effective date", "" if schedule_missing else effective],
        ["Expiry date", "" if schedule_missing else expiry],
        ["Coverage limit", limit_text], ["Applicable deductible", deductible_text],
        ["Form edition", f"PC-{2025 + scenario.number % 2}-04"],
    ]
    coverage_limit = limit_text or "the limit shown in the applicable schedule"
    agreed_exclusion = case_exclusion or (
        "Loss caused by ordinary wear, gradual deterioration, or a mechanical breakdown not resulting from a covered event is not insured."
    )

    pages: list[tuple[str, Any]] = [
        ("Declarations and Schedule", declarations),
        ("Insuring Agreement", {"paragraphs": [
            "2.1(a) Grant of indemnity. Subject to the declarations, definitions, conditions, limitations and exclusions of this contract, the company will indemnify the named insured for direct physical loss to covered property caused by an insured event during the policy period. 2.1(b) The grant applies only to property at the risk address or another location expressly scheduled by written endorsement. 2.1(c) Indemnity is limited to the reasonable and necessary cost of restoring the damaged property with material of like kind and quality, and never exceeds the applicable limit or the insured's financial interest.",
            f"2.2(a) Insured event. The insured event considered under this form is {scenario.coverage}. 2.2(b) The event must be accidental, must cause direct physical damage, and must occur while the applicable coverage is in force. 2.2(c) The description of a loss in a notice of claim, an estimate, or an invoice does not by itself establish that the underlying event is covered under this grant.",
            "2.3(a) Scope of covered repair. Coverage extends to the part of the property identified in the declarations and to reasonable, necessary repair of direct physical damage caused by the insured event. 2.3(b) Consequential loss, loss of market value, delay, loss of use, and expense to correct an unrelated pre-existing defect are not included unless a separate endorsement expressly grants that benefit.",
            "2.4 Burden of proof and records. The insured must establish the occurrence, its date and location, ownership or insurable interest, and the amount of the claimed loss. The company may consider photographs, receipts, repair estimates, written statements, and inspection findings, and may request additional records reasonably connected to the adjustment before making a determination.",
            "2.5 Order of application. Each grant is subject to the applicable limit, sublimit, deductible, and all conditions of this contract. A schedule, endorsement, or mandatory statutory condition modifies the base wording only to the extent of an actual conflict; all unaffected terms remain in full force and continue to apply to the claim.",
        ]}),
        ("Coverage Sections and Sublimits", {
            "table": [["Section", "Description", "Maximum amount"],
                      ["A", "Scheduled building or vehicle", coverage_limit],
                      ["B", "Debris removal and temporary protection", "$7,500 or 10% of Section A"],
                      ["C", "Emergency mitigation expense", "$2,500 per occurrence"]],
            "paragraphs": [
                f"3.1(a) Section A limit. The maximum amount payable for covered direct physical damage to the scheduled property is {coverage_limit}, subject to the valuation and deductible provisions of this form. 3.1(b) The stated limit is not a representation of market value and does not increase because several damaged components are included in one occurrence.",
                "3.2(a) Section B debris removal. The allowance applies only to reasonable removal of covered debris from the insured premises following an insured event. 3.2(b) Except where the declarations or an endorsement expressly state otherwise, this allowance is part of, and not additional to, the Section A limit and is subject to the same deductible.",
                "3.3(a) Section C emergency mitigation. Temporary protection and emergency mitigation expense requires prompt notice and reasonable proof of payment, including itemized invoices and photographs of the temporary work. 3.3(b) Measures must be proportionate to preventing further covered damage; upgrades, elective renovations, and routine maintenance are not emergency mitigation costs.",
                f"3.4(a) Deductible application. The applicable deductible is {deductible_text} and is subtracted once for each occurrence unless a separate peril deductible is shown in the schedule. 3.4(b) Where several coverages respond to the same event, the deductible is not multiplied merely because more than one section or more than one damaged item is evaluated.",
                "3.5 Calculation of payment. Payment is limited to the least of the covered amount of loss, the remaining applicable limit, and any relevant sublimit, less the deductible and prior payments for the same damage. Depreciation, recoverable holdback, and salvage value are handled under the valuation and salvage provisions of this contract.",
            ],
        }),
        ("Conditions and Claim Duties", {"paragraphs": [
            "4.1(a) Notice of occurrence. The insured should give written notice within 14 days after discovery of the event, when reasonably practicable, identifying the policy reference, location, date, and general nature of the event. 4.1(b) Notice given as soon as reasonably possible after an emergency or circumstance beyond the insured's control is not invalidated solely by a delay caused by that circumstance.",
            "4.2(a) Proof of loss and documentation. Within 30 days after the company's written request, the insured must provide a signed proof of loss and an itemized description of the damaged property and claimed amounts. 4.2(b) Supporting documentation rules require available photographs, receipts, estimates, invoices, repair scopes, and other reasonably accessible records linking each item to the event. 4.2(c) The company may extend a deadline in writing when additional time is reasonably required.",
            "4.3 Protection and inspection. The insured must take reasonable steps to protect property from further damage, retain damaged components when safe and practical, and allow a reasonable inspection before permanent repairs are completed. Necessary emergency work may proceed without waiting for an adjuster, provided photographs, samples, and invoices are preserved where practicable.",
            "4.4(a) Subrogation and recovery. After payment, the company is subrogated to recovery rights against a responsible third party to the extent of the payment made. 4.4(b) The insured must preserve those rights, provide reasonable cooperation, and avoid a release that prejudices recovery; recovered sums are allocated after recovery expenses and the insured's deductible interest are considered.",
            "4.5(a) Appraisal of disputed amount. If the amount of covered loss is disputed, either party may make a written appraisal demand. 4.5(b) Each party selects a competent independent appraiser, and the two appraisers select an umpire if they cannot agree; an appraisal award determines the amount of loss only, not coverage, and does not waive suit, limitation, or statutory-condition requirements.",
        ]}),
        ("Limitations and Exclusions", {"paragraphs": [
            "5.1(a) Wear and maintenance exclusion. This contract does not insure ordinary wear, gradual deterioration, corrosion, latent defect, settling, or routine maintenance expense. 5.1(b) Resulting direct damage may be considered only where the wording grants coverage for that resulting damage and the insured event causing it is independently established.",
            "5.2 Multiple causes. When more than one cause contributes to a loss, coverage is determined under the applicable anti-concurrent-causation wording, endorsements, and controlling statutory conditions. The presence of a covered cause does not remove an exclusion that applies independently to another cause of loss.",
            f"5.3(a) Specific loss exclusion. Notwithstanding the general property grant, {agreed_exclusion} 5.3(b) This clause applies to direct damage and resulting expense attributable to that circumstance, while unrelated covered damage remains subject to separate evaluation, the applicable limits, and the conditions of this contract.",
            "5.4 Intentional acts and misrepresentation. No benefit is payable for intentional damage caused by an insured, a material false statement made to obtain payment, or an expense already paid by another source. The company must identify the relevant representation or duplicate payment and its material connection to the amount claimed before denying payment on this ground.",
            "5.5 Limits and betterment. The company does not pay more than the scheduled limit or any applicable sublimit, nor more than the insured's financial interest. Betterment, unrelated code upgrades, pre-existing damage, and work beyond reasonable restoration are excluded unless an endorsement states otherwise.",
            "5.6 Statutory exclusions. Loss arising from war, nuclear hazard, governmental seizure or destruction, or unlawful use of the insured property is excluded to the extent required by applicable law, subject to any coverage expressly added by endorsement and any compulsory statutory condition that overrides this exclusion.",
        ]}),
        ("Additional Provisions", {"paragraphs": [
            "6.1 Emergency steps and repair notice. The insured must take reasonable emergency steps to prevent additional damage, keep records of temporary work, and notify the company before material non-emergency repairs begin. Emergency action does not waive inspection rights, and the performance of temporary work does not establish that the underlying cause is insured.",
            "6.2 Valuation and recoverable depreciation. Where replacement-cost terms apply, an initial payment may reflect actual cash value until repair or replacement is completed. Recoverable depreciation is considered only after timely submission of paid invoices and reasonable proof that the covered work was completed for the insured property.",
            "6.3(a) Salvage rights. Salvage remains subject to the company's reasonable inspection and disposition rights after settlement. 6.3(b) The insured must not discard property material to the determination of cause or value before inspection unless disposal is necessary for safety, sanitation, or prompt mitigation of further damage.",
            "6.4 Other insurance and contribution. If other insurance covers the same property and occurrence, contribution is determined by the applicable other-insurance clauses and mandatory law. No insured may collect more than the actual covered loss, and all prior advances or payments for the same damage are credited against the amount otherwise payable.",
            "6.5 Limitation, waiver, assignment and severability. Any action against the company is subject to the time limits stated in the contract and any longer period required by law. A request for information, appraisal, negotiation, or partial payment does not extend a statutory limitation unless the company agrees in writing; a waiver must be written by an authorized representative, and the invalidity of one provision does not affect the remaining terms.",
        ]}),
        ("Definitions", {"paragraphs": [
            "7.1 Occurrence. Occurrence means an accident, including continuous or repeated exposure to substantially the same harmful conditions, that results in direct physical damage during the policy period. Related damage arising from one originating event may be treated as a single occurrence for the application of the deductible and limits.",
            "7.2 Direct physical loss. Direct physical loss means tangible physical alteration, destruction, or damage to covered property. Mere inconvenience, loss of use, diminution in value, or the presence of a condition without physical damage is not direct physical loss unless a separate coverage grant applies.",
            "7.3 Actual cash value and replacement cost. Actual cash value means the reasonable cost to repair or replace damaged property with material of like kind and quality, less applicable depreciation attributable to age, condition, or obsolescence. Replacement cost means the reasonable cost to repair or replace without that deduction, subject to the completion and sublimit conditions stated in this contract.",
            "7.4 Insured property. Insured property means property in which a named insured has an insurable interest and that is described in the declarations or included by the applicable coverage section. A contractor's estimate, invoice, or custody of property does not by itself add that property to the schedule.",
            "7.5 Policy period. Policy period means the interval beginning and ending at the dates and times stated in the declarations, subject to renewal, cancellation, and statutory notice rules. A loss must occur within that interval for the relevant grant of coverage to apply.",
            "7.6 Deductible, sublimit and umpire. Deductible means the amount stated in the declarations that is subtracted for each occurrence. Sublimit means a maximum amount payable for a particular category of loss within the general limit. Umpire means the disinterested arbitrator chosen by the appraisers to resolve an appraisal difference on the amount of loss.",
        ]}),
    ]
    if scenario.number % 2 == 0:
        pages.append(("Endorsements and Statutory Conditions", {"paragraphs": [
            "8.1 Endorsements. An endorsement changes this contract only when identified by form number or description in the declarations or attached schedule. A specific endorsement controls over inconsistent general wording, but does not expand unrelated coverage sections or increase any limit not expressly amended.",
            "8.2 Statutory conditions. Mandatory statutory conditions concerning misrepresentation, material change in risk, notice, termination, salvage, appraisal, and time to commence an action are incorporated as required in the jurisdiction governing the risk, and apply notwithstanding conflicting wording in this form.",
            "8.3 Change in risk. The insured must promptly advise the company of a material change in occupancy, use, ownership, or hazard that increases the risk of loss, subject to applicable law and any right to continue coverage on amended terms or with a revised schedule.",
            "8.4 Waiver and forbearance. A waiver is effective only when made in writing by an authorized representative. Failure to enforce a provision on one occasion does not waive its application to another claim or a later part of the same occurrence.",
            "8.5 Severability and headings. If a provision is invalid under mandatory law, it is modified only to the minimum extent required; all remaining provisions continue in effect. Headings assist reading and do not alter the meaning of the operative terms.",
        ]}))
    return pages


def _make_case_documents(s: Scenario) -> dict[str, Any]:
    rng = random.Random(8700 + s.number)
    insured = NAMES[(s.number - 1) % len(NAMES)]
    address = f"{rng.randint(100, 899)} {STREETS[(s.number - 1) % len(STREETS)]}, {['Cedar Falls', 'Northfield', 'Lakewood', 'Fairview', 'Riverton'][s.number % 5]}"
    claim_ref = f"CLM-{2026}-{rng.randrange(100000, 999999)}"
    policy_ref = f"PL-{rng.randrange(1000000, 9999999)}"
    start_year = 2025 if s.issue == "policy_date" else 2025
    effective = f"{start_year}-07-{rng.randint(1, 20):02d}"
    expiry = f"2026-07-{rng.randint(20, 28):02d}"
    incident = f"2026-{rng.randint(1, 6):02d}-{rng.randint(1, 26):02d}"
    if s.issue == "policy_date":
        effective = f"2026-{rng.randint(7, 11):02d}-{rng.randint(10, 25):02d}"
        expiry = f"2027-07-{rng.randint(20, 28):02d}"
        incident = f"2026-{rng.randint(2, 6):02d}-{rng.randint(1, 25):02d}"
    elif s.group == "clean_valid":
        incident = f"2026-{rng.randint(1, 5):02d}-{rng.randint(1, 25):02d}"
    invoice_date = f"2026-{rng.randint(1, 7):02d}-{rng.randint(1, 26):02d}"
    claim_amount = rng.randrange(2800, 26000, 100)
    line_sum = claim_amount
    invoice_total = claim_amount
    if s.issue == "invoice_sum":
        invoice_total = claim_amount
        line_sum = claim_amount + rng.randrange(900, 4200, 100)
    elif s.issue == "invoice_total":
        line_sum = claim_amount
        invoice_total = claim_amount + rng.randrange(800, 5000, 100)
    elif "invoice_amount" in s.missing:
        invoice_total = None
    limit = rng.randrange(40000, 250001, 5000)
    deductible = rng.choice([500, 750, 1000, 1500])

    # Ensure the item sum is deliberately different in line-sum trap cases.
    if s.issue == "invoice_sum":
        line_items = [("Replacement components", line_sum // 2), ("Labor and calibration", line_sum - line_sum // 2)]
    elif s.issue == "invoice_total":
        line_items = _line_items(s, claim_amount, invoice_total)
    else:
        line_items = _line_items(s, claim_amount, claim_amount)

    missing = set(s.missing)
    if "claimed_amount" in missing:
        claim_amount_text = ""
    else:
        claim_amount_text = f"${claim_amount:,.2f}"
    if "incident_date" in missing:
        incident_text = ""
    else:
        incident_text = incident
    invoice_date_text = invoice_date

    claim_story = f"The insured reports {s.peril} at the scheduled location. "
    if incident_text:
        claim_story += f"The damage was observed on {incident_text}. "
    if claim_amount_text:
        claim_story += f"The submitted estimate is for {claim_amount_text}. "
    claim_story += "Photographs and repair documentation are attached where available."
    claim_pages = [
        ("Claim Notice", [
            ["Claim reference", claim_ref], ["Policy reference", policy_ref], ["Named insured", insured],
            ["Risk location", address], ["Incident date", incident_text], ["Loss description", s.peril],
            ["Amount requested", claim_amount_text],
        ]),
        ("Statement of Loss", [claim_story,
            "This notice records the information supplied at first report. Supporting statements and schedules are included where available.",
            "The insured requests assessment under the applicable contract sections and limits."]),
    ]

    invoice_title = "Repair and Service Invoice"
    invoice_vendor = f"{['Northline Repair Group', 'Cedar Works Services', 'Summit Restoration', 'Harbor Auto Repair', 'Fieldstone Contractors'][s.number % 5]}"
    if "invoice_lines" in missing:
        invoice_items = [("", 0)]
    else:
        invoice_items = line_items
    invoice_pages = [
        (invoice_title, [["Invoice reference", f"INV-{rng.randrange(10000,99999)}"], ["Provider", invoice_vendor], ["Invoice date", invoice_date_text], ["Service location", address]]),
        ("Itemized Charges", [["Description", "Quantity", "Unit amount", "Line amount"]] + [[desc, "1", f"${amount:,.2f}", f"${amount:,.2f}"] for desc, amount in invoice_items] + [["Stated total", "", "", "" if invoice_total is None else f"${invoice_total:,.2f}"]]),
    ]

    exclusion = ""
    if s.issue == "excluded_peril":
        exclusion = {
            "surface water entry": "Loss caused by rising surface water, overflow from a body of water, or water entering at ground level is not insured under this form.",
            "gradual roof seepage": "Repeated seepage, deterioration, and damage arising over time rather than from a single sudden event are outside this grant of cover.",
            "vehicle used in timed competition": "Loss while the insured vehicle is being used in a timed contest, speed trial, or organized competition is excluded.",
            "mechanical failure after long-term wear": "Mechanical failure and deterioration attributable to ordinary service life are not accidental impact losses under this contract.",
        }.get(s.peril, "Loss caused by the described peril is outside the insured event grant in this contract.")
    policy_pages = _policy_document_pages(
        scenario=s,
        policy_ref=policy_ref,
        insured=insured,
        address=address,
        effective=effective,
        expiry=expiry,
        deductible=deductible,
        limit=limit,
        schedule_missing="policy_schedule" in missing,
        case_exclusion=exclusion,
    )

    if s.issue == "excluded_peril":
        triggered = ["POLICY_EXCLUSION_APPLIES"]
    elif s.issue == "policy_date":
        triggered = ["INCIDENT_OUTSIDE_POLICY_TERM"]
    elif s.issue in {"invoice_sum", "invoice_total"}:
        triggered = ["INVOICE_ARITHMETIC_MISMATCH"]
    elif s.group == "incomplete":
        triggered = ["REQUIRED_INFORMATION_MISSING"]
    elif s.noisy:
        triggered = ["REQUIRED_INFORMATION_MISSING"] if s.missing else []
    else:
        triggered = []

    data = {
        "scenario": s,
        "claim_ref": claim_ref,
        "policy_ref": policy_ref,
        "effective": effective,
        "expiry": expiry,
        "incident": incident_text,
        "claim_amount": claim_amount,
        "invoice_total": invoice_total,
        "invoice_date": invoice_date,
        "invoice_vendor": invoice_vendor,
        "line_sum": line_sum,
        "deductible": deductible,
        "limit": limit,
        "triggered_rules": triggered,
        "expected_payout": None if s.decision != "APPROVE" or invoice_total is None else max(0, min(claim_amount, limit) - deductible),
        "claim_pages": claim_pages,
        "invoice_pages": invoice_pages,
        "policy_pages": policy_pages,
    }
    return data


def _pdf_styles() -> dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle("DocTitle", fontName="Helvetica-Bold", fontSize=16, leading=20, alignment=TA_CENTER, spaceAfter=15, textColor=colors.HexColor("#16324F")),
        "h": ParagraphStyle("SectionHeading", fontName="Helvetica-Bold", fontSize=12, leading=15, spaceAfter=10, textColor=colors.HexColor("#16324F")),
        "body": ParagraphStyle("DocumentBody", fontName="Helvetica", fontSize=9.5, leading=14, spaceAfter=8),
        "legal": ParagraphStyle("LegalClause", fontName="Helvetica", fontSize=8.5, leading=11, spaceAfter=5, alignment=TA_JUSTIFY),
        "small": ParagraphStyle("TableBody", fontName="Helvetica", fontSize=8.5, leading=11),
    }


def _para(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _build_pdf(path: Path, pages: list[tuple[str, Any]], *, dense_legal: bool = False) -> None:
    styles = _pdf_styles()
    story = []
    for page_no, (heading, content) in enumerate(pages):
        if page_no:
            story.append(PageBreak())
        story.append(_para(heading, styles["title"] if page_no == 0 else styles["h"]))
        table_rows = content.get("table") if isinstance(content, dict) else (content if isinstance(content, list) and content and isinstance(content[0], list) else None)
        if table_rows:
            rows = [[_para(cell, styles["small"]) for cell in row] for row in table_rows]
            table = Table(rows, colWidths=[1.6 * inch, 2.0 * inch, 2.1 * inch] if len(table_rows[0]) == 3 else None, repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF5")),
                ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#8797A8")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            story.extend([table, Spacer(1, 12)])
        paragraphs = content.get("paragraphs", []) if isinstance(content, dict) else ([] if table_rows else (content if isinstance(content, list) else [content]))
        paragraph_style = styles["legal"] if dense_legal else styles["body"]
        story.extend(_para(item, paragraph_style) for item in paragraphs)
    doc = SimpleDocTemplate(str(path), pagesize=letter, rightMargin=54, leftMargin=54, topMargin=50, bottomMargin=48, title="Insurance Document")
    doc.build(story)


def _stamp_scan_page(
    image: Image.Image,
    rng: random.Random,
    *,
    severe: bool,
    stamp_received: bool = True,
) -> Image.Image:
    angle = rng.uniform(2.0, 3.0) if severe else rng.uniform(-1.5, 1.5)
    blur = rng.uniform(1.2, 1.8) if severe else rng.uniform(.15, .45)
    grain = rng.uniform(12.0, 22.0) if severe else rng.uniform(1.2, 4.0)
    image = image.convert("RGB").rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor="white")
    image = image.filter(ImageFilter.GaussianBlur(radius=blur))
    arr = np.asarray(image).astype(np.int16)
    noise_rng = np.random.default_rng(rng.randrange(0, 2**32))
    noise = noise_rng.normal(0, grain, arr.shape[:2] + (1,))
    arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
    image = Image.fromarray(arr)
    if not stamp_received:
        # Master policies are pre-existing contracts: keep scan tilt/grain but no intake stamp.
        return image

    stamp = Image.new("RGBA", (420, 90), (255, 255, 255, 0))
    draw = ImageDraw.Draw(stamp)
    font = ImageFont.load_default()
    draw.rounded_rectangle((5, 5, 410, 84), radius=8, outline=(145, 39, 39, 150), width=5)
    stamp_text = Image.new("RGBA", (220, 16), (255, 255, 255, 0))
    ImageDraw.Draw(stamp_text).text((0, 0), f"RECEIVED  {rng.randint(8, 18)}:{rng.randint(10, 59):02d}", font=font, fill=(145, 39, 39, 170))
    stamp_text = stamp_text.resize((420, 32), Image.Resampling.NEAREST)
    stamp.alpha_composite(stamp_text, (14, 29))
    stamp = stamp.rotate(rng.uniform(-18, -12), resample=Image.Resampling.BICUBIC, expand=True)
    image_rgba = image.convert("RGBA")
    if severe:
        position = (rng.randint(120, 320), rng.randint(250, 650))
    else:
        position = (max(0, image.width - stamp.width - 25), rng.randint(45, 180))
    image_rgba.alpha_composite(stamp, position)
    return image_rgba.convert("RGB")


def _scan_pdf(
    source: Path,
    destination: Path,
    seed: int,
    *,
    severe: bool,
    stamp_received: bool = True,
) -> None:
    rng = random.Random(seed)
    src = fitz.open(source)
    out = fitz.open()
    try:
        for page in src:
            pix = page.get_pixmap(dpi=105 if severe else 150, alpha=False)
            image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            image = _stamp_scan_page(image, rng, severe=severe, stamp_received=stamp_received)
            buf = BytesIO()
            image.save(buf, format="JPEG", quality=62 if severe else 84, optimize=True)
            new_page = out.new_page(width=page.rect.width, height=page.rect.height)
            new_page.insert_image(new_page.rect, stream=buf.getvalue())
        out.save(destination, deflate=True)
    finally:
        src.close()
        out.close()


def _ground_truth(data: dict[str, Any], case_id: str) -> dict[str, Any]:
    s: Scenario = data["scenario"]
    missing = set(s.missing)
    extracted = {
        "claim.claim_id": data["claim_ref"],
        "claim.policy_number": data["policy_ref"],
        "invoice.vendor_name": data["invoice_vendor"],
        "invoice.invoice_date": data["invoice_date"],
    }
    if "incident_date" not in missing:
        extracted["claim.incident_date"] = data["incident"]
    if "claimed_amount" not in missing:
        extracted["claim.claimed_amount"] = data["claim_amount"]
    if "invoice_amount" not in missing:
        extracted["invoice.total_amount"] = data["invoice_total"]
    if "policy_schedule" not in missing:
        extracted.update({
            "policy.policy_number": data["policy_ref"],
            "policy.effective_date": data["effective"],
            "policy.expiry_date": data["expiry"],
            "policy.deductible_amount": data["deductible"],
            "policy.max_payout": data["limit"],
        })
    return {
        "case_id": case_id,
        "category": s.group,
        "documents": {"claim": "claim.pdf", "invoice": "invoice.pdf", "policy": "policy.pdf"},
        "expected": {
            "decision": s.decision,
            "coverage_match": not (s.issue in {"policy_date", "excluded_peril"} or "policy_schedule" in missing),
            "extracted_fields": extracted,
            "triggered_rules": data["triggered_rules"],
            "payout_amount": data["expected_payout"],
            "invoice_line_items_sum": None if "invoice_lines" in missing else data["line_sum"],
            "invoice_stated_total": None if "invoice_amount" in missing else data["invoice_total"],
            "missing_fields": sorted(missing),
        },
    }


def _write_case(directory: Path, data: dict[str, Any], case_id: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for role, page_key in (("claim", "claim_pages"), ("invoice", "invoice_pages"), ("policy", "policy_pages")):
        digital_path = directory / f"{role}.digital.tmp.pdf"
        _build_pdf(digital_path, data[page_key], dense_legal=(role == "policy"))
        if role == "policy":
            with fitz.open(digital_path) as policy_pdf:
                if not 5 <= policy_pdf.page_count <= 8:
                    raise ValueError(f"{case_id} policy must have 5-8 pages, got {policy_pdf.page_count}")
        final_path = directory / f"{role}.pdf"
        if data["scenario"].noisy:
            is_policy = role == "policy"
            _scan_pdf(
                digital_path,
                final_path,
                seed=data["scenario"].number * 101 + len(role),
                severe=(data["scenario"].decision == "REVIEW") and not is_policy,
                stamp_received=not is_policy,
            )
            digital_path.unlink()
        else:
            digital_path.replace(final_path)
    (directory / "ground_truth.json").write_text(json.dumps(_ground_truth(data, case_id), indent=2) + "\n", encoding="utf-8")


def _clean_generated_benchmark_cases() -> None:
    if not BENCHMARK_CASES.exists():
        return
    for child in list(BENCHMARK_CASES.iterdir()):
        case_match = re.fullmatch(r"case_(\d{3})", child.name)
        if child.is_dir() and (
            re.fullmatch(r"set\d+", child.name)
            or (case_match and int(case_match.group(1)) not in PRESERVED_BENCHMARK_CASES)
        ):
            shutil.rmtree(child)
        elif child.is_file() and child.name in {
            "example_clear_claim.json", "synthetic_claim_clear.txt",
            "synthetic_invoice_clear.txt", "synthetic_policy_clear.txt",
        }:
            child.unlink()


def _clean_old_samples() -> None:
    legacy_names = {
        "set1_clean_storm", "set2_suspicious_auto", "set3_fraud_fire",
        "case_001", "case_002", "case_003", "case_004", "case_005",
    }
    for child in list(SAMPLES.iterdir()):
        if child.is_dir() and child.name in legacy_names:
            shutil.rmtree(child)
        elif child.is_file() and child.name in {"sample_claim.txt", "sample_invoice.txt", "sample_policy.txt"}:
            child.unlink()


def main() -> None:
    all_scenarios = scenarios()
    if len(all_scenarios) != 30:
        raise RuntimeError(f"Expected exactly 30 evaluation cases, got {len(all_scenarios)}")
    _clean_generated_benchmark_cases()
    SAMPLES.mkdir(parents=True, exist_ok=True)
    _clean_old_samples()

    built: dict[int, dict[str, Any]] = {}
    for s in all_scenarios:
        data = _make_case_documents(s)
        built[s.number] = data
        if s.number not in PRESERVED_BENCHMARK_CASES:
            _write_case(BENCHMARK_CASES / f"case_{s.number:03d}", data, f"EV-{s.number:03d}")

    # Five representative sample cases: clean, date conflict, invoice arithmetic,
    # incomplete documents, and noisy scan. Samples use neutral names too.
    sample_source_numbers = (1, 11, 13, 21, 27)
    for sample_number, source_number in enumerate(sample_source_numbers, 1):
        source = built[source_number]
        s: Scenario = source["scenario"]
        sample_scenario = Scenario(
            number=sample_number,
            group=s.group,
            peril=s.peril,
            coverage=s.coverage,
            decision=s.decision,
            issue=s.issue,
            noisy=s.noisy,
            missing=s.missing,
        )
        sample_data = _make_case_documents(sample_scenario)
        _write_case(SAMPLES / f"case_{sample_number:03d}", sample_data, f"SAMPLE-{sample_number:03d}")

    regenerated = [s.number for s in all_scenarios if s.number not in PRESERVED_BENCHMARK_CASES]
    print(f"Generated {len(all_scenarios)} evaluation cases and {len(sample_source_numbers)} sample cases.")
    print(f"Benchmark cases preserved: benchmarks/cases/case_{min(PRESERVED_BENCHMARK_CASES):03d}..case_{max(PRESERVED_BENCHMARK_CASES):03d}")
    print(f"Benchmark cases regenerated: benchmarks/cases/case_{min(regenerated):03d}..case_{max(regenerated):03d}")
    print("Sample cases regenerated: samples/case_001..case_005")


if __name__ == "__main__":
    main()
