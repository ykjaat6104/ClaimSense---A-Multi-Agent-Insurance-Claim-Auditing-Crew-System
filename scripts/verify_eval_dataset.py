"""Verify the synthetic evaluation dataset without calling any LLM.

Checks schema, frozen benchmark cases, ground-truth consistency, document
density/clauses/stamps, absence of label giveaways, and how many labeled facts
survive PDF text extraction / RapidOCR.

Numeric formatting in PDFs (e.g. "$130,000.00" for ground truth 130000) is
normalized so formatting differences are not mistaken for OCR loss.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.document_parser import extract_document
BENCHMARK_CASES = ROOT / "benchmarks" / "cases"
SAMPLE_CASES = ROOT / "samples"
FROZEN_MANIFEST = ROOT / "scripts" / "frozen_cases_001_005.sha256"
PRESERVED_BENCHMARK_CASES = frozenset(range(1, 6))
BENCHMARK_COUNT = 30
SAMPLE_COUNT = 5
REQUIRED_FILES = {"claim.pdf", "invoice.pdf", "policy.pdf", "ground_truth.json"}

VALID_DECISIONS = {"APPROVE", "REJECT", "REVIEW"}
FORBIDDEN_GIVEAWAYS = re.compile(
    r"expected\s+decision|ground\s+truth|category\s*:|noisy\s+scan|clean\s+valid|"
    r"approve\s+this\s+claim|reject\s+this\s+claim|fraudulent\s+claim",
    re.I,
)
CLAUSE_PATTERN = re.compile(r"\b[1-6]\.[1-9]\b")


def _fact_in_text(key: str, value: object, text: str) -> bool:
    """Check a ground-truth fact in extracted text, normalizing currency formatting."""
    literal = str(value)
    if literal in text:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = f"{float(value):.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
        integer = number.split(".")[0]
        grouped = f"{int(integer):,}" if integer.isdigit() else integer
        pattern = re.compile(
            r"(?:\$|USD\s*)?\b" + re.escape(grouped) + r"(?:\.0{1,2})?\b",
            re.I,
        )
        return bool(pattern.search(text))
    return False


def _check_frozen_manifest(errors: list[str]) -> int:
    if not FROZEN_MANIFEST.exists():
        errors.append(f"Missing frozen-case hash manifest: {FROZEN_MANIFEST}")
        return 0
    checked = 0
    for line in FROZEN_MANIFEST.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, relpath = line.split(None, 1)
        target = ROOT / "benchmarks" / relpath.strip()
        if not target.exists():
            errors.append(f"Frozen file missing: {relpath}")
            continue
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual != digest:
            errors.append(f"Frozen file changed: {relpath}")
        checked += 1
    return checked


def _check_case(
    folder: Path,
    *,
    expected_id: str,
    is_noisy: bool,
    is_frozen: bool,
    errors: list[str],
) -> tuple[int, int, list[str]]:
    files = {p.name for p in folder.iterdir() if p.is_file()}
    if files != REQUIRED_FILES:
        errors.append(f"{folder.name}: expected exactly {sorted(REQUIRED_FILES)}, found {sorted(files)}")
        return 0, 0, []

    gt = json.loads((folder / "ground_truth.json").read_text())
    if gt.get("case_id") != expected_id:
        errors.append(f"{folder.name}: case_id {gt.get('case_id')!r} != {expected_id!r}")
    expected = gt.get("expected") or {}
    if expected.get("decision") not in VALID_DECISIONS:
        errors.append(f"{folder.name}: invalid expected decision {expected.get('decision')!r}")
    fields = expected.get("extracted_fields") or {}
    if not fields:
        errors.append(f"{folder.name}: no labeled extracted_fields")

    texts: dict[str, str] = {}
    confidences: dict[str, float | None] = {}
    for role in ("claim", "invoice", "policy"):
        result = extract_document(folder / f"{role}.pdf")
        texts[role] = result.text
        confidences[role] = result.average_ocr_confidence
        if FORBIDDEN_GIVEAWAYS.search(result.text):
            errors.append(f"{folder.name}/{role}.pdf: contains label/decision giveaway language")
        # Frozen cases 001-005 predate the dense numbered-policy generator.
        min_chars = 2000 if (role == "policy" and is_frozen) else (3000 if role == "policy" else 100)
        if len(result.text.strip()) < min_chars:
            errors.append(f"{folder.name}/{role}.pdf: text too sparse ({len(result.text)} chars)")
        if role == "policy" and not is_frozen and not CLAUSE_PATTERN.search(result.text):
            errors.append(f"{folder.name}/policy.pdf: no numbered policy clauses found")
        if is_noisy and role == "policy" and "RECEIVED" in result.text:
            errors.append(f"{folder.name}/policy.pdf: unexpected RECEIVED intake stamp")
        if is_noisy and role in ("claim", "invoice"):
            conf = confidences[role]
            if conf is not None and conf >= 0.9 and "RECEIVED" not in result.text:
                errors.append(f"{folder.name}/{role}.pdf: missing RECEIVED stamp on legible noisy scan")

    matched = 0
    missing: list[str] = []
    for key, value in fields.items():
        role = key.split(".", 1)[0]
        if _fact_in_text(key, value, texts.get(role, "")):
            matched += 1
        else:
            missing.append(f"  ~ {expected_id}: {key}={value!r} not OCR-recovered from {role}.pdf")
    return matched, len(fields), missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="Only print the final summary and issues")
    args = parser.parse_args()

    errors: list[str] = []
    frozen_count = _check_frozen_manifest(errors)
    matched_total = field_total = 0
    degraded_fields: list[str] = []

    for case_num in range(1, BENCHMARK_COUNT + 1):
        folder = BENCHMARK_CASES / f"case_{case_num:03d}"
        if not folder.exists():
            errors.append(f"Missing benchmark case: {folder}")
            continue
        matched, total, missing = _check_case(
            folder,
            expected_id=f"EV-{case_num:03d}",
            is_noisy=case_num >= 26,
            is_frozen=case_num in PRESERVED_BENCHMARK_CASES,
            errors=errors,
        )
        matched_total += matched
        field_total += total
        degraded_fields.extend(missing)
        if not args.quiet:
            print(f"Benchmark case {case_num:03d}: {matched}/{total} labeled facts recovered")

    for case_num in range(1, SAMPLE_COUNT + 1):
        folder = SAMPLE_CASES / f"case_{case_num:03d}"
        if not folder.exists():
            errors.append(f"Missing sample case: {folder}")
            continue
        matched, total, missing = _check_case(
            folder,
            expected_id=f"SAMPLE-{case_num:03d}",
            is_noisy=False,
            is_frozen=False,
            errors=errors,
        )
        degraded_fields.extend(missing)
        matched_total += matched
        field_total += total
        if not args.quiet:
            print(f"Sample case {case_num:03d}: {matched}/{total} labeled facts recovered")

    print(f"Frozen cases 001-005 checked: {frozen_count} files")
    print(f"Labeled facts recovered (numeric-normalized): {matched_total}/{field_total}")
    if degraded_fields:
        print(f"OCR-degraded fields on severe noisy scans ({len(degraded_fields)}):")
        for line in degraded_fields:
            print(line)
    if errors:
        print("ERRORS:")
        for error in errors:
            print(f"  ! {error}")
        print("VERIFICATION FAILED")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
