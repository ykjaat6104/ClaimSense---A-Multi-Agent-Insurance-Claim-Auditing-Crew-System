from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import crud
from app.db.models import Claim
from app.services import extraction, report_pdf, risk_scoring
from app.services.document_parser import (
    DocumentExtraction,
    extract_document,
    quality_flags_for_documents,
)

from app.services.hybrid_rag_service import retrieve_policy_context
from app.agents.graph import run_agent_graph
from app.services.decision_signals import compute_deterministic_signals

logger = logging.getLogger(__name__)


def _clamp_for_mediator(value: object) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _log(db: Session, claim: Claim, msg: str) -> None:
    crud.append_log(db, claim, msg)


def _extraction_quality_flags(documents: dict[str, DocumentExtraction]) -> list[str]:
    return quality_flags_for_documents(documents)


def _quality_review_rules(quality_flags: list[str]) -> list[str]:
    """Map extraction quality flags to explicit, machine-readable review rules."""
    joined = " ".join(quality_flags).upper()
    rules = {"EXTRACTION_QUALITY_REVIEW"}
    if "LOW_CONFIDENCE_PAGE" in joined or "LOW_TEXT_VOLUME" in joined:
        rules.add("LOW_OCR_CONFIDENCE")
    if "DOCUMENT_TEXT_EMPTY" in joined or "EMBEDDED_TEXT_SPARSE" in joined:
        rules.add("DOCUMENT_TEXT_UNREADABLE")
    if "NOT_CONFIRMED_IN_SOURCE" in joined or "REQUIRED_FIELD_NOT_EXTRACTED" in joined:
        rules.add("REQUIRED_FACT_NOT_IN_SOURCE")
    return sorted(rules)


def _apply_extraction_quality_gate(mediator: dict, quality_flags: list[str]) -> bool:
    """Force manual review when OCR/text quality or required fields are unreliable."""
    if not quality_flags:
        return False
    mediator["quality_flags"] = sorted(set(quality_flags))
    mediator["decision_before_quality_gate"] = str(mediator.get("decision") or "REVIEW").upper()
    mediator["decision"] = "REVIEW"
    mediator["quality_gate"] = "manual_review_required"
    mediator["triggered_rules"] = sorted(
        set(mediator.get("triggered_rules") or []) | set(_quality_review_rules(quality_flags))
    )
    mediator["uncertainty"] = max(_clamp_for_mediator(mediator.get("uncertainty")), 0.65)
    mediator["rationale"] = (
        str(mediator.get("rationale") or "")
        + " Document extraction was incomplete or low-confidence; manual review is required."
    ).strip()
    return True


_COVERAGE_HARD_VIOLATIONS = frozenset({
    "POLICY_NUMBER_MISMATCH",
    "INCIDENT_OUTSIDE_POLICY_TERM",
    "CLAIM_EXCEEDS_MAX_PAYOUT",
})
_SOFT_EXCLUSION_RULE_PATTERNS = ("EXCLUSION_HINT_", "EXCLUSION_HINTS_", "_EXCLUSION_CHECK")


def _is_blocking_exclusion_rule(rule: str) -> bool:
    """Soft EXCLUSION_HINT_* / *_EXCLUSION_CHECK notes are not exclusion determinations."""
    return ("EXCLUSION" in rule or "FRAUD" in rule) and not any(
        pattern in rule for pattern in _SOFT_EXCLUSION_RULE_PATTERNS
    )


def _apply_deterministic_decision_guardrails(mediator: dict, signals: dict[str, Any]) -> bool:
    """Apply evidence-based decision guardrails before the extraction quality gate.

    This prevents the LLM from defaulting to REVIEW on clean, consistent cases and
    ensures clear violations are not softened into REVIEW.
    """
    if not signals:
        return False
    hard = list(signals.get("hard_violations") or [])
    missing = list(signals.get("missing_critical_fields") or [])
    current = str(mediator.get("decision") or "REVIEW").upper()
    changed = False

    if hard:
        mediator["decision_before_guardrails"] = current
        mediator["decision"] = "REJECT"
        mediator["triggered_rules"] = sorted(set(mediator.get("triggered_rules") or []) | set(hard))
        coverage_hard = [r for r in hard if r in _COVERAGE_HARD_VIOLATIONS]
        if coverage_hard:
            mediator["coverage_violation"] = max(_clamp_for_mediator(mediator.get("coverage_violation")), 0.9)
        elif not (signals.get("relevant_exclusion_hints") or []) and not any(
            _is_blocking_exclusion_rule(str(r)) for r in (mediator.get("triggered_rules") or [])
        ):
            # Invoice arithmetic is an invoice anomaly, not evidence of a coverage mismatch.
            mediator["coverage_violation"] = min(_clamp_for_mediator(mediator.get("coverage_violation")), 0.3)
        mediator["invoice_anomaly"] = max(
            _clamp_for_mediator(mediator.get("invoice_anomaly")),
            0.9 if "INVOICE_ARITHMETIC_MISMATCH" in hard else _clamp_for_mediator(mediator.get("invoice_anomaly")),
        )
        mediator["timing_suspicion"] = max(
            _clamp_for_mediator(mediator.get("timing_suspicion")),
            0.9 if "INCIDENT_OUTSIDE_POLICY_TERM" in hard else _clamp_for_mediator(mediator.get("timing_suspicion")),
        )
        mediator["missing_docs"] = max(_clamp_for_mediator(mediator.get("missing_docs")), 0.0)
        mediator["uncertainty"] = min(_clamp_for_mediator(mediator.get("uncertainty")), 0.25)
        mediator["rationale"] = (
            str(mediator.get("rationale") or "").strip()
            + f" Deterministic checks found hard violations: {', '.join(hard)}."
        ).strip()
        changed = current != "REJECT"
    elif missing:
        mediator["decision_before_guardrails"] = current
        mediator["decision"] = "REVIEW"
        mediator["triggered_rules"] = sorted(set(mediator.get("triggered_rules") or []) | {"REQUIRED_INFORMATION_MISSING"})
        mediator["missing_docs"] = max(_clamp_for_mediator(mediator.get("missing_docs")), 0.7)
        mediator["uncertainty"] = max(_clamp_for_mediator(mediator.get("uncertainty")), 0.55)
        mediator["rationale"] = (
            str(mediator.get("rationale") or "").strip()
            + f" Required information is missing: {', '.join(missing)}."
        ).strip()
        changed = current != "REVIEW"
    elif signals.get("core_checks_passed") and current == "REVIEW":
        # LLM often defaults to REVIEW; promote to APPROVE only when deterministic evidence is
        # complete and consistent and no relevant exclusion/fraud signals are present.
        cov = _clamp_for_mediator(mediator.get("coverage_violation"))
        inv = _clamp_for_mediator(mediator.get("invoice_anomaly"))
        tim = _clamp_for_mediator(mediator.get("timing_suspicion"))
        miss = _clamp_for_mediator(mediator.get("missing_docs"))
        triggered = {str(r).upper() for r in (mediator.get("triggered_rules") or [])}
        exclusion_like = any(_is_blocking_exclusion_rule(r) for r in triggered)
        relevant_exclusions = signals.get("relevant_exclusion_hints") or []
        # Promote clean, complete, internally consistent cases to APPROVE. The LLM often defaults
        # to REVIEW for normal deductible/administrative notes or soft EXCLUSION_HINT_* notes;
        # those are not decision-quality signals. Do not promote when there are relevant
        # exclusion hints or explicit fraud/exclusion rules.
        if not exclusion_like and not relevant_exclusions:
            mediator["decision_before_guardrails"] = current
            mediator["decision"] = "APPROVE"
            mediator["coverage_violation"] = min(cov, 0.15)
            mediator["invoice_anomaly"] = min(inv, 0.15)
            mediator["timing_suspicion"] = min(tim, 0.15)
            mediator["missing_docs"] = min(miss, 0.15)
            mediator["uncertainty"] = min(_clamp_for_mediator(mediator.get("uncertainty")), 0.25)
            # Keep useful soft notes but don't let them force REVIEW.
            soft_rules = [r for r in (mediator.get("triggered_rules") or []) if str(r).upper() not in {"EXTRACTION_QUALITY_REVIEW", "REQUIRED_FACT_NOT_IN_SOURCE"}]
            mediator["triggered_rules"] = sorted(set(soft_rules))
            mediator["rationale"] = (
                str(mediator.get("rationale") or "").strip()
                + " Deterministic checks found no hard violations and required fields are consistent."
            ).strip()
            changed = True
    return changed


_PURE_AMOUNT_PATTERN = re.compile(r"^(?:\$|USD\s*|INR\s*)\s*\d[\d,]*(?:\.\d{1,2})?$", re.I)


def _source_contains_labeled_amount(text: str, labels: tuple[str, ...]) -> bool:
    """Require a source-labeled amount so line-item numbers cannot masquerade as totals.

    Noisy scans can OCR a right-aligned total before its left-aligned label. That
    preceding standalone amount is only accepted when it is the third consecutive
    pure currency amount (unit amount + line amount + total); a bare two-amount run
    is just the last line item and does not confirm a stated total.
    """
    lines = [line.strip() for line in text.splitlines()]
    label_pattern = re.compile(r"(?:" + "|".join(re.escape(label) for label in labels) + r")", re.I)
    amount_pattern = re.compile(r"(?:\$|USD\s*|INR\s*)\s*\d[\d,]*(?:\.\d{1,2})?", re.I)
    for index, line in enumerate(lines):
        if not label_pattern.search(line):
            continue
        candidates = [line]
        if index + 1 < len(lines):
            candidates.append(lines[index + 1])
        if any(amount_pattern.search(candidate) for candidate in candidates):
            return True
        consecutive_amounts = 0
        prev = index - 1
        while prev >= 0 and _PURE_AMOUNT_PATTERN.match(lines[prev]):
            consecutive_amounts += 1
            prev -= 1
        if consecutive_amounts >= 3:
            return True
    return False


def process_claim(db: Session, claim_id: uuid.UUID) -> Claim:
    settings = get_settings()
    claim = crud.get_claim(db, claim_id)
    if claim is None:
        raise ValueError("Claim not found")

    claim.status = "processing"
    claim.error_message = None
    db.add(claim)
    db.commit()
    db.refresh(claim)

    try:
        _log(db, claim, "Extracting document data…")
        claim_p = Path(claim.claim_file_path) if claim.claim_file_path else None
        invoice_p = Path(claim.invoice_file_path) if claim.invoice_file_path else None
        policy_p = Path(claim.policy_file_path) if claim.policy_file_path else None
        for label, p in ("claim", claim_p), ("invoice", invoice_p), ("policy", policy_p):
            if p is None or not p.exists():
                raise FileNotFoundError(f"Missing or invalid file for {label}")

        extracted_docs = {
            "claim": extract_document(claim_p),  # type: ignore[arg-type]
            "invoice": extract_document(invoice_p),  # type: ignore[arg-type]
            "policy": extract_document(policy_p),  # type: ignore[arg-type]
        }
        claim_text_raw = extracted_docs["claim"].text
        invoice_text = extracted_docs["invoice"].text
        policy_text = extracted_docs["policy"].text
        evidence_chunks: list[str] = []
        evidence_metadata: list[dict] = []
        evidence_extractions: dict[str, DocumentExtraction] = {}
        for ep in claim.evidence_file_paths or []:
            pth = Path(ep)
            if pth.exists():
                extracted_evidence = extract_document(pth)
                evidence_extractions[pth.name] = extracted_evidence
                evidence_chunks.append(
                    f"--- Evidence: {pth.name} ---\n{extracted_evidence.text}"
                )
                evidence_metadata.append({"filename": pth.name, **extracted_evidence.to_metadata()})
        evidence_blob = "\n\n".join(evidence_chunks) if evidence_chunks else ""
        claim_text = claim_text_raw + (f"\n\n{evidence_blob}" if evidence_blob else "")
        claim.raw_texts = {
            "claim": claim_text_raw,
            "invoice": invoice_text,
            "policy": policy_text,
            "evidence": evidence_blob or None,
            "extraction_metadata": {
                label: result.to_metadata() for label, result in extracted_docs.items()
            } | {"evidence": evidence_metadata},
        }
        all_extracted_docs = {
            **extracted_docs,
            **{f"evidence:{name}": result for name, result in evidence_extractions.items()},
        }
        extraction_flags = _extraction_quality_flags(all_extracted_docs)
        if not _source_contains_labeled_amount(claim_text_raw, ("claimed amount", "amount requested", "amount claimed")):
            extraction_flags.append("claim:CLAIM_AMOUNT_NOT_CONFIRMED_IN_SOURCE")
        if not _source_contains_labeled_amount(invoice_text, ("stated total", "invoice total", "total amount", "grand total", "amount due", "total due")):
            extraction_flags.append("invoice:INVOICE_TOTAL_NOT_CONFIRMED_IN_SOURCE")
        for label, result in all_extracted_docs.items():
            if not result.text.strip() and f"{label}:DOCUMENT_TEXT_EMPTY" not in extraction_flags:
                extraction_flags.append(f"{label}:DOCUMENT_TEXT_EMPTY")
        if extraction_flags:
            logger.warning("Claim %s document extraction quality flags: %s", claim.id, extraction_flags)
        for label, result in all_extracted_docs.items():
            for page in result.pages:
                if page.source == "rapidocr":
                    logger.info(
                        "OCR page audit claim=%s document=%s page=%s confidence=%s elapsed=%.4fs low_confidence=%s",
                        claim.id, label, page.page_number, page.ocr_confidence,
                        page.elapsed_seconds, page.low_confidence,
                    )
        if claim.past_claims_csv_path and Path(claim.past_claims_csv_path).exists():
            claim.past_claims_meta = crud.summarize_past_claims_csv(Path(claim.past_claims_csv_path))
            db.add(claim)
            db.commit()
            n = (claim.past_claims_meta or {}).get("row_count", 0)
            _log(db, claim, f"Past claims CSV indexed ({n} rows) for reference.")
        db.add(claim)
        db.commit()
        _log(db, claim, "Document text extraction complete.")

        _log(db, claim, "Structuring claim, invoice, and policy data…")
        claim.structured_claim = extraction.extract_claim_json(claim_text)
        claim.structured_invoice = extraction.extract_invoice_json(invoice_text)
        claim.structured_policy = extraction.extract_policy_json(policy_text)
        required_fields = {
            "claim": (claim.structured_claim or {}, ("claim_id", "incident_date", "claimed_amount")),
            "invoice": (claim.structured_invoice or {}, ("total_amount",)),
            "policy": (claim.structured_policy or {}, ("effective_date", "expiry_date", "deductible_amount", "max_payout")),
        }
        for document_label, (fields, names) in required_fields.items():
            for field_name in names:
                value = fields.get(field_name)
                if value is None or (isinstance(value, str) and not value.strip()):
                    extraction_flags.append(f"{document_label}:REQUIRED_FIELD_NOT_EXTRACTED:{field_name}")
        extraction_flags = sorted(set(extraction_flags))
        db.add(claim)
        db.commit()

        _log(db, claim, "Matching policy clauses (hybrid RAG)…")
        hybrid_result = retrieve_policy_context(
            policy_text=policy_text,
            claim_context="",
            structured_claim=claim.structured_claim or {},
            structured_invoice=claim.structured_invoice or {},
            k=6,
        )
        chunks = hybrid_result.chunks
        claim.rag_chunks = chunks
        claim.rag_method_used = hybrid_result.method_used
        claim.clause_relationships = hybrid_result.clause_relationships
        db.add(claim)
        db.commit()
        _log(db, claim, f"Retrieved {len(chunks)} relevant policy excerpts ({hybrid_result.method_used}).")

        _log(db, claim, "Running risk analysis…")
        signals = compute_deterministic_signals(
            structured_claim=claim.structured_claim or {},
            structured_invoice=claim.structured_invoice or {},
            structured_policy=claim.structured_policy or {},
            raw_claim_text=claim_text_raw,
            raw_invoice_text=invoice_text,
            raw_policy_text=policy_text,
        )
        agent_out = run_agent_graph(
            claim_id=str(claim.id),
            structured_claim=claim.structured_claim or {},
            structured_invoice=claim.structured_invoice or {},
            structured_policy=claim.structured_policy or {},
            rag_chunks=chunks,
            deterministic_signals=signals,
        )
        claim.approve_argument = agent_out.get("approve_argument")
        claim.reject_argument = agent_out.get("reject_argument")
        med = agent_out.get("mediator_output") or {}
        med = dict(med)
        med["deterministic_signals"] = signals
        med["rag_method_used"] = hybrid_result.method_used
        med["rag_chunks_count"] = len(chunks)
        med["rag_chunks"] = chunks[:12]
        med["model_mode"] = med.get("model_mode") or "llm"

        # Do not let missing RAG evidence look as good as verified policy match.
        if hybrid_result.method_used == "failed" or not chunks:
            med["missing_docs"] = max(_clamp_for_mediator(med.get("missing_docs")), 0.6)
            med["coverage_violation"] = max(_clamp_for_mediator(med.get("coverage_violation")), 0.5)
            med["rationale"] = (
                str(med.get("rationale") or "")
                + " Policy retrieval was unavailable, so this result is low-confidence."
            ).strip()

        _apply_deterministic_decision_guardrails(med, signals)

        if extraction_flags:
            _apply_extraction_quality_gate(med, extraction_flags)
            _log(db, claim, "Document extraction quality is low; final decision routed to REVIEW.")

        med["document_extraction"] = {
            label: result.to_metadata() for label, result in extracted_docs.items()
        }
        claim.mediator_output = med

        risk = risk_scoring.compute_risk_score(med)
        fraud = risk_scoring.fraud_probability_from_mediator(med, risk)
        claim.risk_score = risk
        claim.fraud_probability = fraud
        decision = str(med.get("decision") or "REVIEW").upper()
        if decision not in {"APPROVE", "REJECT", "REVIEW"}:
            decision = "REVIEW"
        claim.decision = decision
        db.add(claim)
        db.commit()

        _log(db, claim, "Generating report PDF…")
        reports_dir = settings.reports_dir
        pdf_path = reports_dir / f"{claim.id}.pdf"
        claim.report_pdf_path = report_pdf.build_pdf_report(claim, pdf_path)
        claim.status = "completed"
        db.add(claim)
        db.commit()
        _log(db, claim, "Analysis complete — report ready.")
        db.refresh(claim)
        return claim

    except Exception as e:  # noqa: BLE001 — surface pipeline errors to API
        claim.status = "failed"
        claim.error_message = str(e)
        db.add(claim)
        db.commit()
        _log(db, claim, f"FAILED: {e}")
        db.refresh(claim)
        return claim
