"""Render report.md for one classifier-trial run from its JSON outputs."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

LIMITATIONS = [
    "Document-type decision only. Vendor, dates, execution status, page ownership and filing are not evaluated, "
    "so none of these numbers is a filing accuracy.",
    "The trial text path (pypdfium2 native text, Tesseract fallback at 150 dpi, page 1 only) was written for this "
    "trial. It is not Orin's intake code and its timings are not Orin intake speed.",
    "Orin's type path asks a local FLAN-T5 model first and uses the regex classifier only as a fallback. "
    "FLAN-T5 is not evaluated here; the regex row is that fallback applied to the trial text.",
    "The corpus is fictional and template-generated: six classes, seven title variants and ten key clauses per "
    "class, 24 parametric house styles, standard PDF fonts. Splits share no template, wording pool, house style, "
    "vendor or client, but real legal documents vary far more. This is not legal production accuracy.",
    "Scans are simulated by rasterising and degrading the digital PDFs (rotation, blur, noise, toner fade, stamps, "
    "shadows, JPEG). Real scanner artefacts, handwriting and multi-document bundles are absent.",
    "Abstention cases are seven out-of-taxonomy business document kinds; val and test use different kinds. "
    "The threshold is tuned on 114 val files, so it is noisy.",
    "One corpus seed was run, so variance across template partitions is unmeasured "
    "(rerun generate.py with another --seed to measure it).",
    "Each test document appears in five conditions, so per-file counts are not independent; "
    "the bootstrap resamples documents.",
    "Timings are single-thread stage timings on a shared developer host whose load average is recorded beside them; "
    "treat them as ratios between paths, not capacity. CPU-minute throughput is a calculation from those timings, "
    "not a measured run.",
]


def pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def ms(stat):
    return f"{stat['median_ms']:.1f} / {stat['p95_ms']:.1f}"


def ci(stat):
    lo, hi = stat["ci95"]
    return f"{100 * stat['mean']:+.1f} [{100 * lo:+.1f}, {100 * hi:+.1f}]"


def correct_wrong(summary):
    return f"{pct(summary['type_correct_rate'])} / {pct(summary['wrong_type_rate'])}"


def table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--data", required=True, type=Path)
    args = ap.parse_args()
    m = json.loads((args.run / "metrics.json").read_text())
    t = json.loads((args.run / "timing.json").read_text())
    env = json.loads((args.run / "env.json").read_text())
    leak = json.loads((args.data / "leakage_check.json").read_text())
    docs = [json.loads(line) for line in open(args.data / "documents.jsonl")]
    files = [json.loads(line) for line in open(args.data / "files.jsonl")]
    texts = json.loads((args.run / "cache" / "text.json").read_text())
    preds = defaultdict(list)
    for line in open(args.run / "predictions.jsonl"):
        r = json.loads(line)
        preds[r["model"]].append(r)
    models = list(m["test"])
    learned = [k for k in models if preds[k][0]["top1"] is not None]
    split_of = {d["doc_id"]: d["split"] for d in docs}
    cond_of = {f["file"]: f["condition"] for f in files}
    empty = Counter(cond_of[f] for f, v in texts.items() if len(v["text"].strip()) < 40)
    total = Counter(cond_of.values())

    lines = [
        "# Offline document-type classifier trial",
        "",
        "Scope: which of MSA, SOW, NDA, PO, AMD, LICENSE a page-1 image or page-1 text belongs to, or abstain. "
        "This measures type decisions on fictional template documents only. Correct filing (vendor, dates, status, "
        "output) is measured separately and is not reported here.",
        "",
        "## Corpus",
        "",
    ]
    cnt = Counter((d["split"], "ood" if d["label"] == "ABSTAIN" else "in") for d in docs)
    fcnt = Counter(split_of[f["doc_id"]] for f in files)
    lines.append(
        table(
            ["split", "in-scope docs", "out-of-taxonomy docs", "files"],
            [[s, cnt[(s, "in")], cnt[(s, "ood")], fcnt[s]] for s in ("fit", "val", "test")],
        )
    )
    misleading = sum(1 for d in docs if d["split"] == "test" and d["label"] != "ABSTAIN" and d["names_other_types"])
    lines += [
        "",
        f"Test in-scope documents naming another document type in their text: {misleading} of {cnt[('test', 'in')]}. "
        f"Leakage check passed: {leak['passed']} (no shared template key, wording pool, style, vendor or client "
        "across splits; no normalised line tied to one class in two splits; opaque hex filenames).",
        "",
        "Files across all splits whose trial text path produced under 40 characters "
        "(Tesseract, no image preprocessing): " + ", ".join(f"{c} {empty[c]}/{total[c]}" for c in sorted(total)) + ".",
        "",
        "## Selection on val only",
        "",
    ]
    lines.append(
        table(
            [
                "model",
                "C",
                "abstain below p",
                "val cost at threshold",
                "val cost abstaining on all",
                "val cost without abstention",
                "val top-1 in scope",
                "val median max p in scope / out of taxonomy",
            ],
            [
                [
                    k,
                    v["C"],
                    v["tau"],
                    v["val_cost_at_tau"],
                    v["val_cost_abstain_all"],
                    v["val_cost_without_abstention"],
                    pct(v["val_top1_accuracy_in_scope"]),
                    f"{v['val_median_max_proba_in_scope']:.2f} / {v['val_median_max_proba_out_of_taxonomy']:.2f}",
                ]
                for k, v in m["selection_on_val"].items()
            ],
        )
    )
    lines += [
        "",
        "Cost = 5 x wrong type + 1 x in-scope abstention; fixed before test scoring. The threshold minimises val cost, "
        "so a model only decides a type when that beats sending every in-scope file to review.",
        "",
        "## Test results",
        "",
    ]
    rows = []
    for k in models:
        o, mk = m["test"][k]["overall"], m["test"][k]
        f1 = mk.get("macro_f1_in_scope_no_abstention")
        rows.append(
            [
                k,
                pct(o["type_correct_rate"]),
                pct(o["wrong_type_rate"]),
                pct(o["type_precision_when_decided"]),
                pct(o["review_rate_in_scope"]),
                pct(o["ood_abstention_rate"]),
                pct(mk.get("accuracy_in_scope_no_abstention")),
                "n/a" if f1 is None else f"{f1:.3f}",
            ]
        )
    lines.append(
        table(
            [
                "model",
                "type correct",
                "wrong type",
                "precision when decided",
                "in-scope sent to review",
                "out-of-taxonomy abstained",
                "top-1 accuracy in scope",
                "top-1 macro F1",
            ],
            rows,
        )
    )

    conds = sorted(m["test"][models[0]]["by_condition"])
    lines += ["", "### Type correct / wrong type by condition", ""]
    lines.append(
        table(
            ["model"] + conds, [[k] + [correct_wrong(m["test"][k]["by_condition"][c]) for c in conds] for k in models]
        )
    )

    lines += ["", "### In-scope documents with and without references to other types", ""]
    by_ref = {k: m["test"][k]["in_scope_by_misleading_reference"] for k in models}
    lines.append(
        table(
            ["model", "names another type: correct / wrong", "no such reference: correct / wrong"],
            [[k, correct_wrong(by_ref[k]["True"]), correct_wrong(by_ref[k]["False"])] for k in models],
        )
    )

    lines += ["", "### Out-of-taxonomy abstention by kind", ""]
    kinds = sorted(m["test"][models[0]]["ood_by_kind"])
    lines.append(
        table(
            ["model"] + kinds,
            [[k] + [pct(m["test"][k]["ood_by_kind"][x]["ood_abstention_rate"]) for x in kinds] for k in models],
        )
    )

    lines += ["", "### Top-1 accuracy on in-scope files by condition (no abstention)", ""]
    top1_rows = []
    for k in learned:
        row = [k]
        for c in conds:
            rs = [r for r in preds[k] if r["condition"] == c and r["label"] != "ABSTAIN"]
            row.append(pct(sum(r["top1"] == r["label"] for r in rs) / len(rs)))
        top1_rows.append(row)
    lines.append(table(["model"] + conds, top1_rows))

    lines += ["", "### Post-hoc threshold sweep on test (diagnostic only; the reported threshold was fixed on val)", ""]
    sweep = []
    for k in learned:
        for tau in (0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
            decided = [r for r in preds[k] if max(r["proba"].values()) >= tau]
            ok = sum(r["top1"] == r["label"] for r in decided)
            n = len(preds[k])
            sweep.append([k, tau, pct(ok / n), pct((len(decided) - ok) / n)])
    lines.append(table(["model", "abstain below p", "type correct", "wrong type"], sweep))

    lines += ["", "### Paired document bootstrap (2000 resamples), difference in rate", ""]
    lines.append(
        table(
            ["pair", "type correct: mean [95% CI]", "wrong type: mean [95% CI]"],
            [[p, ci(v["type_correct"]), ci(v["wrong_type"])] for p, v in m["paired_doc_bootstrap"].items()],
        )
    )

    n = t["stages"]["all"]["native_text"]["n"]
    load = t["host_load_average_1_5_15"]
    lines += [
        "",
        "## CPU cost per file (single thread, sequential)",
        "",
        f"{n} timed file runs ({n // 2} files x 2 repetitions). "
        f"Host load average (1, 5, 15 min) before/after: {load['before']} / {load['after']}.",
        "",
    ]
    stage_rows = [[s] + [ms(t["stages"][g][s]) for g in ("digital", "scan")] for s in t["stages"]["all"] if s != "rep"]
    lines.append(table(["stage (ms median / p95)", "digital", "scan"], stage_rows))
    lines += [
        "",
        "OCR stages are zero for digital files because native text is found. "
        "The vision paths render page 1 for every file and never run OCR.",
        "",
    ]
    reps = t["per_rep_end_to_end_median_ms"]
    lines.append(
        table(
            ["path (ms median / p95)", "digital", "scan", "rep 1 median", "rep 2 median"],
            [
                [
                    p,
                    ms(t["end_to_end"]["digital"][p]),
                    ms(t["end_to_end"]["scan"][p]),
                    f"{reps['1'][p]:.1f}",
                    f"{reps['2'][p]:.1f}",
                ]
                for p in t["end_to_end"]["all"]
            ],
        )
    )
    lines += [
        "",
        "`tfidf_text_model_only` is the marginal cost when page-1 text already exists for other reasons.",
        "",
        "### Estimate, not a measurement: correct type decisions per single-thread CPU minute "
        "on the test condition mix (1 digital : 4 scans)",
        "",
    ]
    est = m["throughput_estimate"]["test_condition_mix_estimate"]
    lines.append(
        table(
            ["model", "type correct", "wrong type", "mean s/file", "correct types per CPU-minute"],
            [
                [
                    k,
                    pct(v["type_correct_rate"]),
                    pct(m["test"][k]["overall"]["wrong_type_rate"]),
                    f"{v['mean_single_thread_seconds_per_file']:.3f}",
                    f"{v['estimated_correct_type_decisions_per_cpu_minute']:.1f}",
                ]
                for k, v in est.items()
            ],
        )
    )
    regex = env["regex_reference"]
    lines += [
        "",
        f"Bulk cache builds (parallel, informational): {json.dumps(t['bulk_builds'])}",
        "",
        "## Environment",
        "",
        f"CPU {env['cpu']} ({env['logical_cpus']} logical), {env['platform']}, "
        f"Python {env['python'].split()[0]}, {env['tesseract']}.",
        "",
    ]
    for k, w in env["weights"].items():
        lines.append(
            f"- `{k}`: `{w['repo']}` revision `{w['revision']}`, pytorch_model.bin sha256 "
            f"`{w['pytorch_model.bin_sha256']}`, input {w['size']}px, frozen; "
            "features = full page + top 30% header crop."
        )
    lines += [
        f"- packages: {json.dumps(env['packages'])}",
        f"- dataset sha256: {json.dumps(env['dataset_sha256'])}",
        f"- regex reference: `DocumentTypeClassifier` imported from `{regex['module_file']}`; class source identical "
        f"to baseline `{regex['baseline']}`: {regex['class_source_matches_baseline']}.",
        "",
        "## Limitations",
        "",
    ]
    lines += [f"- {x}" for x in LIMITATIONS]
    lines += [
        "",
        "## Reproduce",
        "",
        "```bash",
        "benchmarks/classifier_trial/run.sh <output-root>   # output-root outside the repository",
        "```",
        "",
    ]
    (args.run / "report.md").write_text("\n".join(lines))
    print(args.run / "report.md")


if __name__ == "__main__":
    main()
