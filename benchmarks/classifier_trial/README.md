# Offline document-type classifier trial

This is an offline experiment, not a production model. It asks one question: on held-out fictional documents, does a frozen pretrained vision transformer with a linear probe decide the document type (MSA, SOW, NDA, PO, AMD, LICENSE, or abstain) better or more cheaply than a TF-IDF text classifier with the same probe? It does not evaluate vendor, dates, execution status or filing, and its text path is a stand-in written for the trial, not Orin's intake.

## Run

```bash
benchmarks/classifier_trial/run.sh /tmp/classifier-trial   # any root outside the repository
```

The script creates an isolated uv venv (Python 3.12, `requirements.txt`), downloads the two pinned checkpoints once, generates the corpus, runs the trial with two OCR processes and two torch threads, and writes `run/report.md`. It needs `tesseract` on `PATH`. No hosted inference is used; after the one-time download the trial runs with `HF_HUB_OFFLINE=1`.

Use a fresh output root for each trial. A run with a failed leakage check cannot be scored. The trial does not reuse cached features from another run.

## Result on the held-out template split

The 870 test files are five renderings of 174 distinct fictional documents. Of the 174, 144 belong to one of the six supported types. Top-1 accuracy below uses only those in-scope files and forces a choice. The last two columns use all test files and the thresholds selected on validation.

| Model | In-scope top-1 accuracy | Wrong type, all files | Correct automatic type, all files |
|---|---:|---:|---:|
| TF-IDF text | 77.4% | 0.3% | 4.9% |
| MobileViT small | 35.1% | 0.2% | 0.5% |
| DiT base | 28.1% | 0.0% | 0.0% |
| Orin legacy regex fallback | n/a | 47.9% | 11.7% |

Neither vision model earned a place in the filing path on this evidence. At its validation threshold, TF-IDF sent 94.0% of in-scope files to review. Forced to choose, its accuracy fell from 95.1% on digital test documents to 16.0% on the worst scans. The reference regex runs on trial text. The comparison does not measure production filing or evaluate FLAN-T5. `run/report.md` contains the stage timings and per-condition results.

## Files

- `language.py` holds the fictional wording pools: titles, intros, clauses, cross-type reference sentences, party roles, table vocabularies and out-of-taxonomy kinds.
- `generate.py` partitions every pool, house style, vendor and client into fit, val and test with a seeded shuffle, renders digital PDFs with reportlab and simulated scans at four degradation levels, and fails if `leakage_check.json` finds any cross-split overlap.
- `trial.py` extracts page-1 text (native, else Tesseract at 150 dpi), extracts frozen features from `apple/mobilevit-small` and `microsoft/dit-base` at pinned revisions, fits the same logistic-regression probe per path, picks C and the abstention threshold on val, scores test once, and times every stage single-threaded. Orin's legacy regex type classifier runs on the same trial text as a reference.
- `report.py` renders `report.md` from the run's JSON.

## Outputs (under the run root)

- `dataset/files/*.pdf` with opaque hex names; labels live only in `dataset/documents.jsonl`.
- `run/predictions.jsonl` holds every test prediction with class probabilities.
- `run/metrics.json`, `run/timing.json`, `run/timing_rows.jsonl`, `run/env.json` and `run/report.md`.
