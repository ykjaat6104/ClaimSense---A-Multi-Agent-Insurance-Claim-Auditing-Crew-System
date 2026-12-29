# ClaimSense synthetic benchmark

The benchmark is an offline developer tool. It is not exposed in the frontend and does not affect ordinary user uploads.

## Document parsing support

- Text/CSV: direct text read for user uploads and older local fixtures.
- PDF: use its digital text layer when present; OCR sparse/scanned pages with RapidOCR and record per-page confidence/latency.
- Images: RapidOCR via ONNX Runtime.
- DOCX: extract paragraphs and table cells with `python-docx` (no OCR needed).

RapidOCR is open-source and runs locally on CPU; the benchmark calls the configured Gemini model for extraction/audit, which may use quota and may receive transient 503s. Runs are sequential and include a pause between cases. Use `--case-id EV-026` or `--limit 1` for a smoke run before running the full set.

## Cases and labels

There are 30 entirely synthetic PDF cases under `cases/case_001` through `cases/case_030`. Each directory contains exactly `claim.pdf`, `invoice.pdf`, `policy.pdf`, and `ground_truth.json`.

- Cases 001–010: clean valid claims
- Cases 011–020: subtle date, invoice arithmetic, and buried policy-exclusion conflicts
- Cases 021–025: incomplete documents
- Cases 026–030: degraded scan PDFs, with expected approve/review outcomes
- Policy forms are 5–8 pages, with coverage terms, schedules, limits, deductibles, and case-specific provisions

Each `ground_truth.json` labels a decision, a simple policy-match proxy, and document fields. Those labels are synthetic test expectations—not expert-validated real insurance outcomes.

To replace/regenerate the ignored benchmark cases and the five mixed sample cases:

```bash
python scripts/generate_eval_dataset.py
```

To verify the dataset offline (schema, frozen cases 001–005, density, clauses, stamps, no label giveaways, and parsed text facts) without calling Gemini:

```bash
python scripts/verify_eval_dataset.py
```

Cases 001–005 are frozen byte-for-byte; their SHA-256 hashes live in `scripts/frozen_cases_001_005.sha256`.

### Expected OCR degradation on severe noisy scans

Benchmark cases 027, 029, and 030 and sample case 005 deliberately contain severe scan noise on `claim.pdf` and `invoice.pdf`. RapidOCR confidence on those pages falls to ~0.75–0.88, so some literal claim/policy references, dates, vendor names, and currency values are corrupted (e.g. `CLM-2026-486800` read as `CLA6 2026 466800`). With numeric formatting normalized (`$130,000.00` matches `130000`), verification recovers 384/406 labeled facts across 30 benchmark and 5 sample cases; all 22 missing literals are on those four severe noisy cases, which are labeled `REVIEW`. The ingestion quality gate forces `REVIEW` whenever low-confidence pages or unconfirmed source amounts are detected. These remaining missing literals are expected scan degradation, not dataset defects. Increasing OCR DPI is intentionally avoided because parse latency and Render free-tier memory (512 MB) are already constrained.

## Decision guardrails and proxy metric

`app/services/decision_signals.py` computes deterministic evidence from the parsed documents: policy number, incident date vs. policy term, claimed amount vs. max payout, claim/invoice amount agreement, invoice line-item arithmetic, missing critical fields, and policy exclusion hints. `app/services/claim_pipeline.py` and `benchmarks/run_benchmark.py` apply the same guardrails before the ingestion quality gate:

- Hard violations (`POLICY_NUMBER_MISMATCH`, `INCIDENT_OUTSIDE_POLICY_TERM`, `CLAIM_EXCEEDS_MAX_PAYOUT`, `INVOICE_ARITHMETIC_MISMATCH`) force `REJECT`. Only coverage-related violations raise `coverage_violation`; invoice arithmetic raises `invoice_anomaly` instead.
- Missing critical fields force `REVIEW` with `REQUIRED_INFORMATION_MISSING`.
- Complete, internally consistent claims with no hard violations, no relevant exclusion hints, and no explicit fraud/exclusion rules are promoted from LLM-default `REVIEW` to `APPROVE`. Soft `EXCLUSION_HINT_*` and `*_EXCLUSION_CHECK` notes are kept as annotations but do not block promotion.
- A missing labeled invoice total (e.g. a bare `Stated total` label with no amount) fails the source-amount check and forces `REVIEW`; a right-aligned total read before its label on a noisy scan is only accepted when three consecutive currency amounts precede the label.
- The ingestion quality gate remains authoritative for low-confidence, empty, or unconfirmed-amount extractions and forces `REVIEW` with explicit rule evidence.

`policy_match_proxy_agreement` is a simplified proxy: `predicted_coverage_match = (coverage_violation <= 0.35)` compared to `expected.coverage_match`. It is not a full policy interpretation score. Incomplete documents and severe scan noise can still produce proxy disagreements on OCR-degraded cases; the safety gate is intentionally not relaxed to chase those.

### Latest validation

The latest full 30-case `llm`-only run reported `decision_agreement=0.9667` (29/30) and `policy_match_proxy_agreement=0.8667` (26/30), with 0 generation/embedding fallbacks, `field_accuracy=0.9569`, `document_text_fact_recovery=0.9626`, 5 quality-gate cases, and P95 total time 102.3s. The sole decision miss (EV-016) was a conservative `REVIEW` on an exclusion case where the LLM emitted a soft `EXCLUSION_HINT_5.3A` rule despite deterministic `relevant_exclusion_hints`; no case was falsely approved. The 4 proxy misses (EV-023, EV-027, EV-029, EV-030) are expected incomplete/OCR-degradation cases.

## Run

Run one OCR case first:

```bash
python benchmarks/run_benchmark.py --case-id EV-026
```

Run all 30 cases:

```bash
python benchmarks/run_benchmark.py
```

The all-case run makes many Gemini calls. With free-tier throttling it can take a while and may contain mixed/fallback cases. The runner records actual generation successes/fallbacks per case; `llm` means every tracked generation call for that case succeeded, `mixed` means some fell back.

Reports are written to:

- `benchmarks/results/benchmark_report.json`
- `benchmarks/results/benchmark_report.csv`

Metrics include exact accuracy of labeled extracted fields, non-empty fact coverage, decision agreement, a simplified mediator/policy-match proxy, per-stage time, average/median/P95 total time, and Gemini generation/embedding fallbacks. These synthetic results should not be presented as production accuracy or manual-review speed comparisons. Report `model_mode`, generation success/fallback calls, document-text fact recovery, field accuracy, and P95 timing separately.
