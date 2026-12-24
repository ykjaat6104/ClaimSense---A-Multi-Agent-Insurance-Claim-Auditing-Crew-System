# ClaimSense synthetic benchmark

The benchmark is an offline developer tool. It is not exposed in the frontend and does not affect ordinary user uploads.

## Document parsing support

- Text/CSV: direct text read.
- PDF: use its digital text layer when present; OCR sparse/scanned pages with RapidOCR.
- Images: RapidOCR via ONNX Runtime.
- DOCX: extract paragraphs and table cells with `python-docx` (no OCR needed).

RapidOCR is open-source and runs locally on CPU; the benchmark calls the configured Gemini model for extraction/audit, which may use quota and may receive transient 503s. Runs are sequential and include a pause between cases. It is okay to use `--case-id set11-clear-water` or `--limit 1` for a smoke run before running all 25.

## Cases and labels

There are 25 entirely synthetic cases under `cases/set1` through `cases/set25`:

- Sets 1–10: plain text
- Sets 11–15: scanned-image PDFs (OCR path)
- Sets 16–20: images (OCR path)
- Sets 21–25: DOCX (direct text path)

Each `ground_truth.json` labels a decision, a simple policy-match proxy, and document fields. Those labels are synthetic test expectations—not expert-validated real insurance outcomes.

To regenerate sets 1–10 labels and sets 11–25 documents:

```bash
python benchmarks/generate_cases.py
```

## Run

Run one OCR case first:

```bash
python benchmarks/run_benchmark.py --case-id set11-clear-water
```

Run all 25 cases:

```bash
python benchmarks/run_benchmark.py
```

The all-case run makes many Gemini calls. With free-tier throttling it can take a while and may contain mixed/fallback cases. The runner records actual generation successes/fallbacks per case; `llm` means every tracked generation call for that case succeeded, `mixed` means some fell back.

Reports are written to:

- `benchmarks/results/benchmark_report.json`
- `benchmarks/results/benchmark_report.csv`

Metrics include exact accuracy of labeled extracted fields, non-empty fact coverage, decision agreement, a simplified mediator/policy-match proxy, per-stage time, average/median/P95 total time, and Gemini generation/embedding fallbacks. These synthetic results should not be presented as production accuracy or manual-review speed comparisons. Report `model_mode`, generation success/fallback calls, document-text fact recovery, field accuracy, and P95 timing separately.
