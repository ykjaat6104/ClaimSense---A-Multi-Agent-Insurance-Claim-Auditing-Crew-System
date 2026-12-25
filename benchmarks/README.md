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
