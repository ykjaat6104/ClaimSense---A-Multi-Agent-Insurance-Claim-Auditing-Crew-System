import hashlib
import json
import logging
import math
import re
import time
from collections import Counter
from contextvars import ContextVar, Token
from typing import Any

from google import genai
from google.genai import types

from app.config import get_settings


_VECTOR_SIZE = 128
logger = logging.getLogger(__name__)
_request_metrics: ContextVar[dict[str, int] | None] = ContextVar("gemini_request_metrics", default=None)


def start_request_metrics() -> Token:
    """Start isolated per-claim Gemini/fallback counters (used by benchmark runner)."""
    return _request_metrics.set({
        "generation_calls": 0,
        "generation_successes": 0,
        "generation_fallbacks": 0,
        "embedding_calls": 0,
        "embedding_successes": 0,
        "embedding_fallbacks": 0,
    })


def stop_request_metrics(token: Token) -> dict[str, int]:
    metrics = dict(_request_metrics.get() or {})
    _request_metrics.reset(token)
    return metrics


def _record_request_metric(name: str) -> None:
    metrics = _request_metrics.get()
    if metrics is not None:
        metrics[name] = metrics.get(name, 0) + 1


def _retry_provider_call(call, *, retries: int = 2, base_delay: float = 1.25):
    """Retry transient Gemini 429/503/5xx failures before using local fallback."""
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return call()
        except Exception as exc:
            last_error = exc
            message = str(exc).upper()
            transient = any(token in message for token in (
                "503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED",
                "HIGH DEMAND", "RATE LIMIT", "DEADLINE_EXCEEDED", "500",
            ))
            if not transient or attempt >= retries:
                break
            delay = base_delay * (2 ** attempt)
            logger.warning("Transient Gemini failure; retry %s/%s in %.1fs", attempt + 1, retries, delay)
            time.sleep(delay)
    assert last_error is not None
    raise last_error


def get_provider_status() -> dict[str, str | bool]:
    """Return sanitized provider status for diagnostics; never expose the API key."""
    settings = get_settings()
    status: dict[str, str | bool] = {
        "configured": bool(settings.gemini_api_key),
        "model": settings.gemini_model,
        "embedding_model": settings.gemini_embedding_model,
        "status": "not_tested",
    }
    if not settings.gemini_api_key:
        status["status"] = "missing_key"
        return status
    try:
        client = configure_genai()
        response = _retry_provider_call(
            lambda: client.models.generate_content(
                model=settings.gemini_model,
                contents="Reply with exactly: OK",
                config=types.GenerateContentConfig(temperature=0.0),
            )
        )
        status["status"] = "ok" if (response.text or "").strip() else "empty_response"
    except Exception as exc:
        status["status"] = "error"
        status["error_type"] = type(exc).__name__
    return status


def configure_genai() -> genai.Client:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("Gemini disabled: GEMINI_API_KEY is not configured")
    return genai.Client(api_key=settings.gemini_api_key)


def _section_after(prompt: str, marker: str) -> str:
    if marker not in prompt:
        return ""
    return prompt.split(marker, 1)[1].strip()


def _first_match(pattern: str, text: str, *, flags: int = re.IGNORECASE) -> str | None:
    m = re.search(pattern, text, flags)
    if not m:
        return None
    return m.group(1).strip()


def _first_amount(text: str) -> float | None:
    amounts = re.findall(r"(?:\$|USD\s*)?([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text, re.IGNORECASE)
    if not amounts:
        return None
    values = []
    for raw in amounts:
        try:
            values.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    if not values:
        return None
    return max(values)


def _first_date(text: str) -> str | None:
    m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d{1,2}/\d{1,2}/\d{4})\b", text)
    if m:
        return m.group(1)
    return None


def _normalize_claim_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _keywords(text: str, terms: list[str]) -> list[str]:
    lowered = text.lower()
    return [term for term in terms if term in lowered]


def _fallback_claim_json(claim_text: str) -> dict[str, Any]:
    text = _normalize_claim_text(claim_text)
    incident_description = text[:280] if text else "No claim narrative detected."
    damage_terms = [
        "water damage",
        "fire damage",
        "theft",
        "collision",
        "hail",
        "storm",
        "wind",
        "roof",
        "glass",
        "burst pipe",
        "flood",
        "mold",
        "vandalism",
        "accident",
        "liability",
        "injury",
    ]
    detected_damage = next((term for term in damage_terms if term in text.lower()), "unknown")
    documents = _keywords(text, ["invoice", "receipt", "estimate", "photos", "photo", "policy", "police report", "report", "repair", "statement"])
    return {
        "claim_id": _first_match(r"claim\s*(?:id|number|no\.?|#)[:\s]*([A-Za-z0-9._/-]+)", text),
        "policy_number": _first_match(r"policy\s*(?:number|no\.?|#)[:\s]*([A-Za-z0-9._/-]+)", text),
        "incident_date": _first_date(text),
        "claimed_amount": _first_amount(text),
        "damage_type": detected_damage,
        "incident_description": incident_description,
        "coverage_requested": _first_match(r"coverage\s*(?:requested|type)?[:\s]*([A-Za-z0-9 ,/&-]+)", text) or "unspecified",
        "documents_mentioned": sorted(set(documents)),
        "notes": "Fallback extraction used because Gemini was unavailable or returned an invalid API response.",
    }


def _fallback_invoice_json(invoice_text: str) -> dict[str, Any]:
    text = _normalize_claim_text(invoice_text)
    suspicious_terms = ["suspicious", "estimate", "rounded", "duplicate", "fake", "missing", "no receipt", "handwritten", "cash only"]
    flags_suspicious = any(term in text.lower() for term in suspicious_terms)
    currency = "USD" if "$" in text or "usd" in text.lower() else "unknown"
    vendor = _first_match(r"(?:vendor|supplier|provider|shop|garage|repair(?:\s+shop)?)[:\s]*([A-Za-z0-9 &.'/-]{2,80})", text)
    if not vendor:
        first_line = next((line.strip() for line in invoice_text.splitlines() if line.strip()), "")
        vendor = first_line[:80] if first_line else None
    return {
        "vendor_name": vendor,
        "invoice_date": _first_date(text),
        "total_amount": _first_amount(text),
        "currency": currency,
        "line_items_summary": "; ".join(line.strip() for line in invoice_text.splitlines() if line.strip())[:400] or "No line items detected.",
        "flags_suspicious": flags_suspicious,
        "notes": "Fallback invoice extraction used because Gemini was unavailable or returned an invalid API response.",
    }


def _fallback_policy_json(policy_text: str) -> dict[str, Any]:
    text = _normalize_claim_text(policy_text)
    coverage_terms = [
        "property",
        "auto",
        "liability",
        "collision",
        "comprehensive",
        "theft",
        "fire",
        "water",
        "flood",
        "wind",
        "hail",
        "medical",
        "injury",
        "damage",
    ]
    coverage_types = sorted(set(_keywords(text, coverage_terms)))
    return {
        "policy_number": _first_match(r"policy\s*(?:number|no\.?|#)[:\s]*([A-Za-z0-9._/-]+)", text),
        "effective_date": _first_date(text),
        "expiry_date": _first_match(r"(?:expiry|expiration|expires?)[:\s]*([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}/[0-9]{1,2}/[0-9]{4})", text),
        "named_insured": _first_match(r"(?:named insured|insured|policyholder)[:\s]*([A-Za-z0-9 ,.'&/-]{2,80})", text),
        "coverage_types": coverage_types,
        "deductible_amount": _first_amount(re.search(r"(?:deductible|excess)[:\s\$]*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text, re.IGNORECASE).group(1) if re.search(r"(?:deductible|excess)[:\s\$]*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text, re.IGNORECASE) else text),
        "max_payout": _first_amount(re.search(r"(?:max(?:imum)? payout|limit|coverage limit|policy limit)[:\s\$]*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text, re.IGNORECASE).group(1) if re.search(r"(?:max(?:imum)? payout|limit|coverage limit|policy limit)[:\s\$]*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text, re.IGNORECASE) else text),
        "notes": "Fallback policy extraction used because Gemini was unavailable or returned an invalid API response.",
    }


def _fallback_mediator_json(prompt: str) -> dict[str, Any]:
    approve = _section_after(prompt, "APPROVE agent:").split("REJECT / RISK agent:", 1)[0].strip()
    reject = _section_after(prompt, "REJECT / RISK agent:").split("Return ONLY valid JSON", 1)[0].strip()

    positive_hits = sum(1 for term in (
        "covered", "valid", "align", "consistent", "support", "reasonable",
        "approve", "pay", "legitimate", "matched", "within",
    ) if term in approve.lower())
    negative_hits = sum(1 for term in (
        "suspicious", "mismatch", "missing", "denied", "fraud", "inconsistent",
        "exceeds", "concern", "reject", "escalat", "uncovered", "excluded",
        "duplicate", "inflated", "handwritten", "cash only",
    ) if term in reject.lower())

    # Evidence-specific factors, not fixed or claim-independent defaults.
    coverage_violation = min(1.0, negative_hits / 10.0)
    invoice_anomaly = min(1.0, (
        0.55 if "invoice" in reject.lower() and negative_hits else 0.0
    ) + (0.35 if "mismatch" in reject.lower() or "inflated" in reject.lower() or "duplicate" in reject.lower() else 0.0))
    timing_suspicion = min(1.0, (
        0.75 if "timing" in reject.lower() or "incident date" in reject.lower() else
        0.25 if "date" in reject.lower() else 0.0
    ))
    missing_docs = min(1.0, (
        0.85 if "missing" in reject.lower() or "missing docs" in reject.lower() else
        0.25 if "documentation" in reject.lower() or "document" in reject.lower() else 0.0
    ))
    historical_pattern = min(1.0, 0.65 if "past claim" in reject.lower() or "history" in reject.lower() else 0.0)

    positive_strength = positive_hits / 11.0
    negative_strength = negative_hits / 14.0
    evidence_total = positive_strength + negative_strength
    uncertainty = min(1.0, abs(positive_strength - negative_strength) * 0.35)

    if negative_strength > positive_strength + 0.12:
        decision = "REJECT"
    elif positive_strength > negative_strength + 0.12:
        decision = "APPROVE"
    else:
        decision = "REVIEW"

    risk_inputs = (
        coverage_violation * 30
        + invoice_anomaly * 25
        + timing_suspicion * 20
        + missing_docs * 15
        + historical_pattern * 10
    )
    fraud_probability = int(max(0, min(100, round(risk_inputs + uncertainty * 8))))

    if evidence_total == 0:
        fraud_probability = 10

    return {
        "decision": decision,
        "coverage_violation": round(coverage_violation, 2),
        "invoice_anomaly": round(invoice_anomaly, 2),
        "timing_suspicion": round(timing_suspicion, 2),
        "missing_docs": round(missing_docs, 2),
        "historical_pattern": round(historical_pattern, 2),
        "fraud_probability": fraud_probability,
        "uncertainty": round(uncertainty, 2),
        "model_mode": "deterministic_fallback",
        "rationale": (
            "Deterministic fallback analysis used because the configured LLM was unavailable. "
            "The result is evidence-derived and should be treated as decision support, not a final claims decision."
        ),
    }


def _fallback_generate_json(prompt: str) -> dict[str, Any]:
    if "Extract structured fields from the claim document text" in prompt:
        return _fallback_claim_json(_section_after(prompt, "Document text:"))
    if "Extract structured invoice/repair bill fields" in prompt:
        return _fallback_invoice_json(_section_after(prompt, "Invoice text:"))
    if "Extract high-level policy metadata" in prompt:
        return _fallback_policy_json(_section_after(prompt, "Policy text (may be partial):"))
    if "Return ONLY valid JSON" in prompt and "fraud_probability" in prompt:
        return _fallback_mediator_json(prompt)
    return {}


def _fallback_generate_text(prompt: str) -> str:
    if "You are the APPROVE agent" in prompt:
        return (
            "The claim can be treated as supportable if the supplied policy excerpts cover the described loss and the documentation is internally consistent. "
            "In fallback mode, treat this as a provisional approve-side summary rather than a definitive coverage opinion."
        )
    if "You are the RISK / REJECT agent" in prompt:
        return (
            "The claim should be reviewed carefully for coverage gaps, date mismatches, incomplete evidence, or invoice irregularities. "
            "In fallback mode, this is a conservative reject-side summary for manual review."
        )
    return "Gemini fallback was used, so the response is generated locally from the available claim context."


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+", text.lower())


def _hash_token(token: str) -> int:
    return int(hashlib.blake2b(token.encode("utf-8"), digest_size=4).hexdigest(), 16)


def _fallback_embed(text: str) -> list[float]:
    tokens = _tokenize(text)
    if not tokens:
        return [0.0] * _VECTOR_SIZE
    counts = Counter(tokens)
    vector = [0.0] * _VECTOR_SIZE
    for token, count in counts.items():
        idx = _hash_token(token) % _VECTOR_SIZE
        vector[idx] += float(count)
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return vector
    return [v / norm for v in vector]


def generate_json(prompt: str, *, temperature: float = 0.2) -> dict[str, Any]:
    _record_request_metric("generation_calls")
    try:
        client = configure_genai()
        settings = get_settings()
        resp = _retry_provider_call(lambda: client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=temperature,
                response_mime_type="application/json",
            ),
        ))
        text = (resp.text or "").strip()
        try:
            parsed = json.loads(text)
            _record_request_metric("generation_successes")
            return parsed
        except json.JSONDecodeError:
            m = re.search(r"\{[\s\S]*\}", text)
            if m:
                parsed = json.loads(m.group(0))
                _record_request_metric("generation_successes")
                return parsed
            raise
    except Exception as exc:
        logger.error("Gemini JSON generation failed: %s", exc)
        _record_request_metric("generation_fallbacks")
        return _fallback_generate_json(prompt)


def generate_text(prompt: str, *, temperature: float = 0.3) -> str:
    _record_request_metric("generation_calls")
    try:
        client = configure_genai()
        settings = get_settings()
        resp = _retry_provider_call(lambda: client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=temperature),
        ))
        generated = (resp.text or "").strip()
        _record_request_metric("generation_successes")
        return generated
    except Exception as exc:
        logger.error("Gemini text generation failed: %s", exc)
        _record_request_metric("generation_fallbacks")
        return _fallback_generate_text(prompt)


def _embed_one(text: str, task_type: str) -> list[float]:
    _record_request_metric("embedding_calls")
    try:
        client = configure_genai()
        settings = get_settings()
        r = _retry_provider_call(lambda: client.models.embed_content(
            model=settings.gemini_embedding_model,
            contents=text[:8000],
        ))
        emb = r.embeddings[0].values if r.embeddings else None
        if emb is None:
            raise RuntimeError("Embedding response missing 'embedding'")
        _record_request_metric("embedding_successes")
        return [float(x) for x in emb]
    except Exception as exc:
        logger.error("Gemini embedding failed: %s", exc)
        _record_request_metric("embedding_fallbacks")
        return _fallback_embed(text)


def embed_documents(chunks: list[str]) -> list[list[float]]:
    return [_embed_one(c, "retrieval_document") for c in chunks]


def embed_query(text: str) -> list[float]:
    return _embed_one(text, "retrieval_query")
