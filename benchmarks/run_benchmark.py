from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.agents.graph import run_agent_graph
from app.services import extraction, gemini_client, risk_scoring
from app.services.claim_pipeline import (
    _apply_deterministic_decision_guardrails,
    _apply_extraction_quality_gate,
    _source_contains_labeled_amount,
)
from app.services.decision_signals import compute_deterministic_signals
from app.services.document_parser import extract_document, quality_flags_for_documents
from app.services.hybrid_rag_service import retrieve_policy_context

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
RESULTS = ROOT / "results"


def _normalize(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 2)
    value = re.sub(r"\s+", " ", str(value).strip().lower())
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    try:
        return round(float(value.replace("$", "").replace(",", "")), 2)
    except ValueError:
        return value


def _lookup(extracted: dict[str, Any], dotted_path: str) -> Any:
    value: Any = extracted
    for part in dotted_path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def score_extracted_fields(
    expected_fields: dict[str, Any],
    claim: dict[str, Any],
    invoice: dict[str, Any],
    policy: dict[str, Any],
) -> dict[str, Any]:
    actual = {"claim": claim, "invoice": invoice, "policy": policy}
    if not expected_fields:
        return {"field_count": 0, "fields_correct": 0, "field_accuracy": None, "facts_present": 0, "fact_coverage": None}

    correct = present = 0
    details: dict[str, bool] = {}
    for dotted_path, expected in expected_fields.items():
        observed = _lookup(actual, dotted_path)
        if observed is not None and str(observed).strip() not in ("", "[]", "{}"):
            present += 1
        is_correct = _normalize(observed) == _normalize(expected)
        details[dotted_path] = is_correct
        correct += int(is_correct)
    total = len(expected_fields)
    return {
        "field_count": total,
        "fields_correct": correct,
        "field_accuracy": correct / total,
        "facts_present": present,
        "fact_coverage": present / total,
        "field_checks": details,
    }


def score_document_text_facts(expected_fields: dict[str, Any], texts: dict[str, str]) -> dict[str, Any]:
    """Check that labeled literal facts survived parsing/OCR before LLM extraction."""
    matched = total = 0
    for dotted_path, expected in expected_fields.items():
        role = dotted_path.split(".", 1)[0]
        expected_text = re.sub(r"[^a-z0-9]", "", str(expected).lower())
        parsed_text = re.sub(r"[^a-z0-9]", "", texts.get(role, "").lower())
        if expected_text:
            total += 1
            matched += int(expected_text in parsed_text)
    return {
        "document_text_facts_matched": matched,
        "document_text_fact_count": total,
        "document_text_fact_recovery": matched / total if total else None,
    }


def average_ocr_confidence(documents: dict[str, Any]) -> float | None:
    """Mean OCR confidence across OCR pages only; digital pages are excluded."""
    scores = [
        page.ocr_confidence
        for result in documents.values()
        for page in result.pages
        if page.ocr_confidence is not None
    ]
    return round(sum(scores) / len(scores), 4) if scores else None


def _classify_model_mode(metrics: dict[str, int]) -> str:
    successes = metrics.get("generation_successes", 0)
    fallbacks = metrics.get("generation_fallbacks", 0)
    if successes and not fallbacks:
        return "llm"
    if successes and fallbacks:
        return "mixed"
    if fallbacks:
        return "deterministic_fallback"
    return "no_generation_calls"


def process_case(case_path: Path) -> dict[str, Any]:
    meta = json.loads(case_path.read_text(encoding="utf-8"))
    docs = meta["documents"]
    case_dir = case_path.parent
    timings: dict[str, float] = {}
    metrics_token = gemini_client.start_request_metrics()

    try:
        t0 = time.perf_counter()
        doc_extractions = {
            role: extract_document(case_dir / docs[role])
            for role in ("claim", "invoice", "policy")
        }
        timings["parse_seconds"] = time.perf_counter() - t0
        claim_text = doc_extractions["claim"].text
        invoice_text = doc_extractions["invoice"].text
        policy_text = doc_extractions["policy"].text
        extraction_flags = quality_flags_for_documents(doc_extractions)
        if not _source_contains_labeled_amount(claim_text, ("claimed amount", "amount requested", "amount claimed")):
            extraction_flags.append("claim:CLAIM_AMOUNT_NOT_CONFIRMED_IN_SOURCE")
        if not _source_contains_labeled_amount(invoice_text, ("stated total", "invoice total", "total amount", "grand total", "amount due", "total due")):
            extraction_flags.append("invoice:INVOICE_TOTAL_NOT_CONFIRMED_IN_SOURCE")
        extraction_flags = sorted(set(extraction_flags))
        parsed_fact_scores = score_document_text_facts(
            meta["expected"].get("extracted_fields", {}),
            {"claim": claim_text, "invoice": invoice_text, "policy": policy_text},
        )

        t0 = time.perf_counter()
        structured_claim = extraction.extract_claim_json(claim_text)
        structured_invoice = extraction.extract_invoice_json(invoice_text)
        structured_policy = extraction.extract_policy_json(policy_text)
        timings["extraction_seconds"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        rag = retrieve_policy_context(
            policy_text=policy_text,
            claim_context="",
            structured_claim=structured_claim,
            structured_invoice=structured_invoice,
            k=6,
        )
        timings["rag_seconds"] = time.perf_counter() - t0

        signals = compute_deterministic_signals(
            structured_claim=structured_claim,
            structured_invoice=structured_invoice,
            structured_policy=structured_policy,
            raw_claim_text=claim_text,
            raw_invoice_text=invoice_text,
            raw_policy_text=policy_text,
        )

        t0 = time.perf_counter()
        agent = run_agent_graph(
            claim_id=meta["case_id"],
            structured_claim=structured_claim,
            structured_invoice=structured_invoice,
            structured_policy=structured_policy,
            rag_chunks=rag.chunks,
            deterministic_signals=signals,
        )
        timings["audit_seconds"] = time.perf_counter() - t0
    finally:
        call_metrics = gemini_client.stop_request_metrics(metrics_token)

    mediator = dict(agent.get("mediator_output") or {})
    _apply_deterministic_decision_guardrails(mediator, signals)
    quality_gate_triggered = _apply_extraction_quality_gate(mediator, extraction_flags)
    decision = str(mediator.get("decision") or "REVIEW").upper()
    if decision not in {"APPROVE", "REJECT", "REVIEW"}:
        decision = "REVIEW"
    mediator["decision"] = decision
    risk = risk_scoring.compute_risk_score(mediator)
    fraud = risk_scoring.fraud_probability_from_mediator(mediator, risk)
    expected = meta["expected"]
    raw_coverage_violation = mediator.get("coverage_violation")
    coverage_violation = float(raw_coverage_violation) if raw_coverage_violation is not None else 1.0
    predicted_coverage_match = coverage_violation <= 0.35
    expected_fields = expected.get("extracted_fields", {})
    field_scores = score_extracted_fields(
        expected_fields, structured_claim, structured_invoice, structured_policy
    )

    result = {
        "case_id": meta["case_id"],
        "category": meta["category"],
        "decision": decision,
        "expected_decision": expected["decision"],
        "decision_match": decision == expected["decision"],
        "risk_score": risk,
        "fraud_probability": fraud,
        "expected_coverage_match": expected["coverage_match"],
        "policy_match_proxy_match": predicted_coverage_match == expected["coverage_match"],
        **parsed_fact_scores,
        **field_scores,
        "expected_extracted_fields": expected_fields,
        "extracted_claim": structured_claim,
        "extracted_invoice": structured_invoice,
        "extracted_policy": structured_policy,
        "rag_method": rag.method_used,
        "rag_chunks": len(rag.chunks),
        "extraction_metadata": {
            role: result.to_metadata() for role, result in doc_extractions.items()
        },
        "extraction_quality_flags": extraction_flags,
        "quality_gate_triggered": quality_gate_triggered,
        "triggered_rules_output": mediator.get("triggered_rules") or [],
        "deterministic_signals": signals,
        "average_ocr_confidence": average_ocr_confidence(doc_extractions),
        "low_confidence_page_count": sum(
            page.low_confidence
            for result in doc_extractions.values()
            for page in result.pages
        ),
        "per_document_parse_seconds": {
            role: result.elapsed_seconds for role, result in doc_extractions.items()
        },
        "model_mode": _classify_model_mode(call_metrics),
        **call_metrics,
        **timings,
        "total_seconds": sum(timings.values()),
    }
    return result


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    if not results:
        return {"case_count": 0}

    def average(key: str) -> float | None:
        values = [float(row[key]) for row in results if row.get(key) is not None]
        return round(sum(values) / len(values), 4) if values else None

    def percentile(values: list[float], pct: float) -> float | None:
        if not values:
            return None
        values = sorted(values)
        index = min(len(values) - 1, int(round((pct / 100.0) * (len(values) - 1))))
        return round(values[index], 3)

    total_times = [row["total_seconds"] for row in results]
    field_count = sum(row.get("field_count", 0) for row in results)
    fields_correct = sum(row.get("fields_correct", 0) for row in results)
    facts_present = sum(row.get("facts_present", 0) for row in results)
    parsed_fact_count = sum(row.get("document_text_fact_count", 0) for row in results)
    parsed_facts_matched = sum(row.get("document_text_facts_matched", 0) for row in results)
    modes = {mode: sum(row["model_mode"] == mode for row in results) for mode in (
        "llm", "mixed", "deterministic_fallback", "no_generation_calls"
    )}
    return {
        "case_count": len(results),
        "decision_agreement": round(sum(row["decision_match"] for row in results) / len(results), 4),
        "policy_match_proxy_agreement": round(sum(row["policy_match_proxy_match"] for row in results) / len(results), 4),
        "field_accuracy": round(fields_correct / field_count, 4) if field_count else None,
        "fact_extraction_coverage": round(facts_present / field_count, 4) if field_count else None,
        "document_text_fact_recovery": round(parsed_facts_matched / parsed_fact_count, 4) if parsed_fact_count else None,
        "document_text_facts_matched": parsed_facts_matched,
        "document_text_fact_count": parsed_fact_count,
        "labeled_fields": field_count,
        "average_total_seconds": average("total_seconds"),
        "median_total_seconds": round(sorted(total_times)[len(total_times) // 2], 3),
        "p95_total_seconds": percentile(total_times, 95),
        "average_parse_seconds": average("parse_seconds"),
        "average_per_document_parse_seconds": {
            role: round(
                sum(float(row["per_document_parse_seconds"][role]) for row in results)
                / len(results),
                4,
            )
            for role in ("claim", "invoice", "policy")
            if all("per_document_parse_seconds" in row for row in results)
        },
        "average_ocr_confidence": average("average_ocr_confidence"),
        "low_confidence_review_rate": round(
            sum(bool(row.get("quality_gate_triggered")) for row in results) / len(results), 4
        ),
        "quality_gate_triggered_cases": sum(
            bool(row.get("quality_gate_triggered")) for row in results
        ),
        "average_extraction_seconds": average("extraction_seconds"),
        "average_rag_seconds": average("rag_seconds"),
        "average_audit_seconds": average("audit_seconds"),
        "average_risk_score": average("risk_score"),
        "average_fraud_probability": average("fraud_probability"),
        "average_gemini_generation_calls": average("generation_calls"),
        "generation_fallback_calls": sum(row.get("generation_fallbacks", 0) for row in results),
        "embedding_fallback_calls": sum(row.get("embedding_fallbacks", 0) for row in results),
        "model_mode_case_counts": modes,
        "llm_only_case_count": modes["llm"],
        "llm_only_average_total_seconds": average_for_mode(results, "llm", "total_seconds"),
        "llm_only_decision_agreement": agreement_for_mode(results, "llm", "decision_match"),
        "llm_only_field_accuracy": field_accuracy_for_mode(results, "llm"),
        "llm_only_fact_extraction_coverage": fact_coverage_for_mode(results, "llm"),
    }


def average_for_mode(results: list[dict[str, Any]], mode: str, key: str) -> float | None:
    values = [float(row[key]) for row in results if row["model_mode"] == mode]
    return round(sum(values) / len(values), 4) if values else None


def agreement_for_mode(results: list[dict[str, Any]], mode: str, key: str) -> float | None:
    rows = [row for row in results if row["model_mode"] == mode]
    return round(sum(bool(row[key]) for row in rows) / len(rows), 4) if rows else None


def field_accuracy_for_mode(results: list[dict[str, Any]], mode: str) -> float | None:
    rows = [row for row in results if row["model_mode"] == mode]
    count = sum(row.get("field_count", 0) for row in rows)
    correct = sum(row.get("fields_correct", 0) for row in rows)
    return round(correct / count, 4) if count else None


def fact_coverage_for_mode(results: list[dict[str, Any]], mode: str) -> float | None:
    rows = [row for row in results if row["model_mode"] == mode]
    count = sum(row.get("field_count", 0) for row in rows)
    present = sum(row.get("facts_present", 0) for row in rows)
    return round(present / count, 4) if count else None


def validate_case_files(case_files: list[Path]) -> None:
    if not case_files:
        raise ValueError(f"No ground_truth.json files found under {CASES}")

    seen_ids: set[str] = set()
    for case_path in case_files:
        try:
            meta = json.loads(case_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {case_path}: {exc}") from exc
        for field in ("case_id", "category", "documents", "expected"):
            if field not in meta:
                raise ValueError(f"{case_path} is missing required field '{field}'")
        if meta["case_id"] in seen_ids:
            raise ValueError(f"Duplicate case_id '{meta['case_id']}' in {case_path}")
        seen_ids.add(meta["case_id"])
        for document_key in ("claim", "invoice", "policy"):
            filename = meta["documents"].get(document_key)
            if not filename or not (case_path.parent / filename).is_file():
                raise ValueError(f"{case_path} references missing {document_key} document: {filename}")
        if "decision" not in meta["expected"] or "coverage_match" not in meta["expected"]:
            raise ValueError(f"{case_path} expected labels must include decision and coverage_match")
        if not meta["expected"].get("extracted_fields"):
            raise ValueError(f"{case_path} expected labels need at least one extracted_fields value")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the offline ClaimSense synthetic benchmark")
    parser.add_argument("--limit", type=int, default=0, help="Run only the first N cases (0 runs all)")
    parser.add_argument("--case-id", help="Run one named case, e.g. set11-clear-water")
    parser.add_argument("--delay-seconds", type=float, default=1.5, help="Pause between cases to reduce provider pressure")
    args = parser.parse_args()

    RESULTS.mkdir(parents=True, exist_ok=True)
    case_files = sorted(CASES.glob("**/ground_truth.json"))
    validate_case_files(case_files)
    if args.case_id:
        case_files = [path for path in case_files if json.loads(path.read_text(encoding="utf-8"))["case_id"] == args.case_id]
        if not case_files:
            raise ValueError(f"No benchmark case found with case_id={args.case_id!r}")
    elif args.limit > 0:
        case_files = case_files[:args.limit]
    print(f"Validated {len(case_files)} benchmark cases; starting sequentially…", flush=True)

    results: list[dict[str, Any]] = []
    for index, path in enumerate(case_files, 1):
        print(f"[{index}/{len(case_files)}] {path.parent.name}: running", flush=True)
        try:
            row = process_case(path)
        except Exception as exc:
            row = {
                "case_id": path.parent.name,
                "category": "error",
                "model_mode": "error",
                "error": f"{type(exc).__name__}: {exc}",
            }
        results.append(row)
        print(
            f"[{index}/{len(case_files)}] {row['case_id']}: {row['model_mode']}"
            + (f", {row['total_seconds']:.1f}s" if "total_seconds" in row else f", ERROR: {row['error']}"),
            flush=True,
        )
        if args.delay_seconds > 0 and index < len(case_files):
            time.sleep(args.delay_seconds)

    summary = summarize([row for row in results if "error" not in row])
    report = {"summary": summary, "results": results}
    report_path = RESULTS / "benchmark_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    csv_path = RESULTS / "benchmark_report.csv"
    columns = sorted({key for row in results for key in row})
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(results)

    print(json.dumps(summary, indent=2))
    print(f"Reports: {report_path} and {csv_path}")


if __name__ == "__main__":
    main()
