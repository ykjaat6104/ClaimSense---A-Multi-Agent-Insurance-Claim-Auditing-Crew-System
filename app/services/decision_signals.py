from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    text = re.sub(r"^[^0-9\-]+", "", text)
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _to_date(value: Any) -> date | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


def _norm_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _money_values(line: str) -> list[float]:
    vals = []
    for raw in re.findall(r"(?:\$|USD\s*|INR\s*)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", line, re.I):
        try:
            vals.append(float(raw.replace(",", "")))
        except ValueError:
            pass
    return vals


def detect_invoice_arithmetic_mismatch(invoice_text: str) -> dict[str, Any]:
    """Detect obvious line-item sum vs stated total mismatch from invoice text.

    Conservative: only reports mismatch when both a stated total and >=2 line amounts
    are confidently parsed and totals disagree materially.
    """
    lines = [ln.strip() for ln in (invoice_text or "").splitlines() if ln.strip()]
    total_labels = re.compile(r"\b(stated total|invoice total|total amount|grand total|amount due|total due|total)\b", re.I)
    skip_labels = re.compile(r"\b(subtotal|tax|vat|gst|discount|balance|deductible|unit amount|quantity|qty)\b", re.I)

    def _next_money(start: int, *, max_ahead: int = 3) -> float | None:
        for j in range(start, min(len(lines), start + max_ahead)):
            vals = _money_values(lines[j])
            if vals:
                return vals[-1]
        return None

    stated_total: float | None = None
    # Prefer explicit total-labeled line; amount may be on same or following line.
    for i, line in enumerate(lines):
        low = line.lower()
        if not total_labels.search(line):
            continue
        if skip_labels.search(line) and not any(k in low for k in ("stated total", "grand total", "total amount", "invoice total", "amount due", "total due")):
            continue
        vals = _money_values(line)
        if vals:
            stated_total = vals[-1]
            break
        nxt = _next_money(i + 1)
        if nxt is not None:
            stated_total = nxt
            break

    # Collect line-item amounts.
    # Preferred path: vertical table layout used by generated invoices:
    #   Description / Quantity / Unit amount / Line amount (headers)
    # followed by repeating blocks: description, qty, unit_amount, line_amount.
    line_amounts: list[float] = []
    header_idx = None
    for i, line in enumerate(lines):
        if line.lower() == "line amount":
            header_idx = i
            break
    if header_idx is not None:
        # parse blocks after header: desc, qty, unit, line
        j = header_idx + 1
        while j < len(lines):
            line = lines[j]
            low = line.lower()
            if total_labels.search(line):
                break
            # skip known non-item lines
            if not line or skip_labels.search(line):
                j += 1
                continue
            # A numeric-only quantity line signals start of a row: qty, unit$, line$
            if re.fullmatch(r"\d+(?:\.\d+)?", line):
                a1 = _money_values(lines[j + 1]) if j + 1 < len(lines) else []
                a2 = _money_values(lines[j + 2]) if j + 2 < len(lines) else []
                if a1 and a2:
                    line_amounts.append(a2[-1])  # line amount
                    j += 3
                    continue
                if a1:
                    line_amounts.append(a1[-1])
                    j += 2
                    continue
            vals = _money_values(line)
            if len(vals) >= 2:
                line_amounts.append(vals[-1])
            j += 1
    else:
        # Fallback: row-based heuristic (conservative)
        for line in lines:
            low = line.lower()
            if total_labels.search(line) or skip_labels.search(line):
                continue
            vals = _money_values(line)
            # only accept obvious single-row table lines containing qty + two money values
            if len(vals) >= 2 and re.search(r"\b\d+\b", line):
                line_amounts.append(vals[-1])

    # Do not dedupe by value: legitimate line items can share the same amount.

    result: dict[str, Any] = {
        "stated_total": stated_total,
        "line_items_sum": round(sum(line_amounts), 2) if line_amounts else None,
        "line_item_count": len(line_amounts),
        "mismatch": False,
    }
    if stated_total is None or len(line_amounts) < 2:
        return result
    line_sum = round(sum(line_amounts), 2)
    result["line_items_sum"] = line_sum
    if abs(line_sum - stated_total) > max(1.0, stated_total * 0.02):
        result["mismatch"] = True
    return result


def compute_deterministic_signals(
    *,
    structured_claim: dict[str, Any] | None,
    structured_invoice: dict[str, Any] | None,
    structured_policy: dict[str, Any] | None,
    raw_claim_text: str = "",
    raw_invoice_text: str = "",
    raw_policy_text: str = "",
) -> dict[str, Any]:
    claim = structured_claim or {}
    invoice = structured_invoice or {}
    policy = structured_policy or {}

    claim_policy = _norm_text(claim.get("policy_number"))
    policy_policy = _norm_text(policy.get("policy_number"))
    policy_number_match: bool | None = None
    if claim_policy and policy_policy:
        policy_number_match = claim_policy == policy_policy

    incident_date = _to_date(claim.get("incident_date"))
    effective = _to_date(policy.get("effective_date"))
    expiry = _to_date(policy.get("expiry_date"))
    incident_in_policy_term: bool | None = None
    if incident_date and effective and expiry:
        incident_in_policy_term = effective <= incident_date <= expiry

    claimed = _to_float(claim.get("claimed_amount"))
    inv_total = _to_float(invoice.get("total_amount"))
    max_payout = _to_float(policy.get("max_payout"))
    deductible = _to_float(policy.get("deductible_amount"))

    amounts_match: bool | None = None
    if claimed is not None and inv_total is not None:
        amounts_match = abs(claimed - inv_total) <= max(1.0, max(claimed, inv_total) * 0.02)

    within_max_payout: bool | None = None
    if claimed is not None and max_payout is not None:
        within_max_payout = claimed <= max_payout + 0.01

    invoice_math = detect_invoice_arithmetic_mismatch(raw_invoice_text)

    missing_critical_fields: list[str] = []
    if not claim.get("claim_id"):
        missing_critical_fields.append("claim.claim_id")
    if not claim.get("policy_number"):
        missing_critical_fields.append("claim.policy_number")
    if incident_date is None:
        missing_critical_fields.append("claim.incident_date")
    if claimed is None:
        missing_critical_fields.append("claim.claimed_amount")
    if inv_total is None:
        missing_critical_fields.append("invoice.total_amount")
    if not policy.get("policy_number"):
        missing_critical_fields.append("policy.policy_number")
    if effective is None:
        missing_critical_fields.append("policy.effective_date")
    if expiry is None:
        missing_critical_fields.append("policy.expiry_date")
    if deductible is None:
        missing_critical_fields.append("policy.deductible_amount")
    if max_payout is None:
        missing_critical_fields.append("policy.max_payout")

    # Exclusion hint: surface policy exclusion lines for the LLM/judge (not a hard rule).
    damage = _norm_text(claim.get("damage_type") or claim.get("incident_type") or "")
    desc = _norm_text(claim.get("incident_description") or claim.get("description") or "")
    claim_text_norm = f"{damage} {desc}"
    claim_tokens = {t for t in re.findall(r"[a-z]{4,}", claim_text_norm) if t not in {"damage", "claim", "loss", "insured", "policy", "incident", "accidental", "sudden", "covered", "property", "caused", "result", "from", "that", "with", "after"}}
    exclusion_hints: list[str] = []
    relevant_exclusion_hints: list[str] = []
    for line in (raw_policy_text or "").splitlines():
        ln = line.strip()
        low = ln.lower()
        if not ln:
            continue
        if any(k in low for k in ("not covered", "excluded", "exclusion", "does not apply", "no coverage")):
            short = ln[:280]
            exclusion_hints.append(short)
            hint_tokens = set(re.findall(r"[a-z]{4,}", low))
            if claim_tokens and (claim_tokens & hint_tokens):
                relevant_exclusion_hints.append(short)
    exclusion_hints = exclusion_hints[:8]
    relevant_exclusion_hints = relevant_exclusion_hints[:6]

    # Hard violations that justify REJECT when evidence is clear.
    hard_violations: list[str] = []
    if policy_number_match is False:
        hard_violations.append("POLICY_NUMBER_MISMATCH")
    if incident_in_policy_term is False:
        hard_violations.append("INCIDENT_OUTSIDE_POLICY_TERM")
    if within_max_payout is False:
        hard_violations.append("CLAIM_EXCEEDS_MAX_PAYOUT")
    if invoice_math.get("mismatch"):
        hard_violations.append("INVOICE_ARITHMETIC_MISMATCH")

    # Clean approval signal: no hard violations, no missing critical fields, key checks pass/unknown-safe.
    core_ok = (
        policy_number_match is not False
        and incident_in_policy_term is not False
        and within_max_payout is not False
        and amounts_match is not False
        and not invoice_math.get("mismatch")
    )
    has_critical_missing = any(
        f in missing_critical_fields
        for f in (
            "claim.claim_id", "claim.policy_number", "claim.incident_date", "claim.claimed_amount",
            "invoice.total_amount", "policy.policy_number", "policy.effective_date", "policy.expiry_date",
            "policy.deductible_amount", "policy.max_payout",
        )
    )

    return {
        "policy_number_match": policy_number_match,
        "incident_in_policy_term": incident_in_policy_term,
        "claim_within_max_payout": within_max_payout,
        "claim_invoice_amounts_match": amounts_match,
        "invoice_arithmetic": invoice_math,
        "missing_critical_fields": missing_critical_fields,
        "hard_violations": hard_violations,
        "core_checks_passed": core_ok and not has_critical_missing,
        "has_critical_missing_fields": has_critical_missing,
        "exclusion_hints": exclusion_hints,
        "relevant_exclusion_hints": relevant_exclusion_hints,
        "amounts": {
            "claimed_amount": claimed,
            "invoice_total_amount": inv_total,
            "max_payout": max_payout,
            "deductible_amount": deductible,
        },
        "dates": {
            "incident_date": incident_date.isoformat() if incident_date else None,
            "effective_date": effective.isoformat() if effective else None,
            "expiry_date": expiry.isoformat() if expiry else None,
        },
    }
