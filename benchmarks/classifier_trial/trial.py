"""Offline document-TYPE challenger trial: frozen pretrained ViT features vs TF-IDF text.

Scope: only the document-type decision (MSA, SOW, NDA, PO, AMD, LICENSE or abstain) on
fictional template documents. Vendor, dates, execution status and filing are not
evaluated here, so no number from this script is a filing accuracy or an Orin intake
speed. Every model sees page 1 of the same files. The trial text path reads native PDF
text and falls back to Tesseract for pages without text; it is a stand-in written for
this trial, not Orin's intake code. The vision paths render page 1 and never need OCR.
All learned paths feed a multinomial logistic regression whose C and abstention
threshold are chosen on the val split only. Test is scored once.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium

CLASSES = ("MSA", "SOW", "NDA", "PO", "AMD", "LICENSE")
ABSTAIN = "ABSTAIN"
BASELINE = "d505e78fa3855ee84807086e65cecb8f952236cd"
OCR_DPI = 150  # Config.PDF_RENDER_DPI in orin/config.py
VISION_DPI = 100
NATIVE_MIN_CHARS = 40
C_GRID = (0.001, 0.01, 0.1, 1.0, 10.0, 100.0)
THRESHOLDS = tuple(round(t, 2) for t in np.arange(0.0, 1.0, 0.01))
WRONG_TYPE_COST = 5.0  # a wrong type costs five manual reviews; fixed before any test scoring
BACKBONES = {
    "mobilevit_small": dict(
        repo="apple/mobilevit-small", revision="6c8612545dc98676d27bc518fa521d9e9af23e34", size=256
    ),
    "dit_base": dict(repo="microsoft/dit-base", revision="9bc15e2112d775c8e8f5a88f4bba876f50b77892", size=224),
}


def page_text(path):
    pdf = pdfium.PdfDocument(str(path))
    try:
        tp = pdf[0].get_textpage()
        return tp.get_text_range()
    finally:
        pdf.close()


def render_page(path, dpi):
    pdf = pdfium.PdfDocument(str(path))
    try:
        return pdf[0].render(scale=dpi / 72, grayscale=True).to_pil().convert("L")
    finally:
        pdf.close()


def tesseract(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    env = dict(os.environ, OMP_THREAD_LIMIT="1")
    out = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "3", "-l", "eng"],
        input=buf.getvalue(),
        capture_output=True,
        env=env,
        check=True,
    )
    return out.stdout.decode("utf-8", "replace")


def extract_text(path):
    """Return (text, source, seconds_native, seconds_ocr_render, seconds_ocr)."""
    t0 = time.perf_counter()
    text = page_text(path)
    t1 = time.perf_counter()
    if len(text.strip()) >= NATIVE_MIN_CHARS:
        return text, "native", t1 - t0, 0.0, 0.0
    img = render_page(path, OCR_DPI)
    t2 = time.perf_counter()
    text = tesseract(img)
    t3 = time.perf_counter()
    return text, "ocr", t1 - t0, t2 - t1, t3 - t2


def extract_job(path):
    text, source, *secs = extract_text(path)
    return path.name, {"text": text, "source": source, "seconds": secs}


def vision_inputs(path, size):
    page = render_page(path, VISION_DPI).convert("RGB")
    header = page.crop((0, 0, page.width, int(page.height * 0.3)))
    return [page.resize((size, size), resample=3), header.resize((size, size), resample=3)]


class Backbone:
    def __init__(self, name, hf_home):
        import torch
        from transformers import AutoImageProcessor, AutoModel

        spec = BACKBONES[name]
        self.name, self.size, self.torch = name, spec["size"], torch
        kw = dict(use_mean_pooling=False, add_pooling_layer=False) if name == "dit_base" else {}
        self.model = AutoModel.from_pretrained(spec["repo"], revision=spec["revision"], cache_dir=hf_home, **kw).eval()
        self.proc = AutoImageProcessor.from_pretrained(spec["repo"], revision=spec["revision"], cache_dir=hf_home)

    def embed(self, images):
        """Images come in (full page, header) pairs; returns one row per pair."""
        x = self.proc(images=images, do_resize=False, do_center_crop=False, return_tensors="pt")["pixel_values"]
        with self.torch.inference_mode():
            out = self.model(pixel_values=x)
            if self.name == "dit_base":
                feats = out.last_hidden_state[:, 1:].mean(1)
            else:
                feats = out.pooler_output
        feats = feats.numpy()
        return feats.reshape(len(images) // 2, -1)


def load(data):
    report = data / "leakage_check.json"
    if not report.is_file() or json.loads(report.read_text()).get("passed") is not True:
        raise SystemExit("Dataset has no passing leakage report; regenerate in a clean run directory.")
    docs = {}
    for line in open(data / "documents.jsonl"):
        d = json.loads(line)
        docs[d["doc_id"]] = d
    files = [json.loads(line) for line in open(data / "files.jsonl")]
    for f in files:
        d = docs[f["doc_id"]]
        f.update(split=d["split"], label=d["label"], kind=d["kind"], misleading=bool(d["names_other_types"]))
    return docs, files


def build_text_cache(files, data, cache, workers):
    path = cache / "text.json"
    if path.exists():
        return json.loads(path.read_text())
    t0 = time.perf_counter()
    with ProcessPoolExecutor(workers) as ex:
        out = dict(ex.map(extract_job, [data / "files" / f["file"] for f in files], chunksize=4))
    meta = {
        "wall_seconds": time.perf_counter() - t0,
        "workers": workers,
        "files": len(files),
        "ocr_files": sum(v["source"] == "ocr" for v in out.values()),
    }
    path.write_text(json.dumps(out))
    (cache / "text_build.json").write_text(json.dumps(meta, indent=1))
    return out


def build_feature_cache(name, files, data, cache, hf_home, threads, batch=16):
    path = cache / f"{name}.npy"
    if path.exists():
        return np.load(path)
    import torch

    torch.set_num_threads(threads)
    bb = Backbone(name, hf_home)
    t0 = time.perf_counter()
    rows = []
    for i in range(0, len(files), batch):
        imgs = []
        for f in files[i : i + batch]:
            imgs += vision_inputs(data / "files" / f["file"], bb.size)
        rows.append(bb.embed(imgs))
    feats = np.concatenate(rows)
    np.save(path, feats)
    (cache / f"{name}_build.json").write_text(
        json.dumps(
            {
                "wall_seconds": time.perf_counter() - t0,
                "threads": torch.get_num_threads(),
                "files": len(files),
                "batch": batch,
            },
            indent=1,
        )
    )
    return feats


def text_pipeline(C):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline, make_union

    return make_pipeline(
        make_union(
            TfidfVectorizer(analyzer="word", ngram_range=(1, 2), min_df=2, sublinear_tf=True),
            TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=2, sublinear_tf=True),
        ),
        LogisticRegression(C=C, max_iter=5000),
    )


def vision_pipeline(C):
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=5000))


def outcome(label, pred):
    if pred == ABSTAIN:
        return "abstained_ood" if label == ABSTAIN else "abstained_in_scope"
    return "correct_type" if pred == label else "wrong_type"


def decide(proba, classes, tau):
    i = proba.argmax(1)
    return [classes[j] if p >= tau else ABSTAIN for j, p in zip(i, proba.max(1))]


def cost(labels, preds):
    o = Counter(outcome(label, p) for label, p in zip(labels, preds))
    return WRONG_TYPE_COST * o["wrong_type"] + o["abstained_in_scope"]


def fit_select(make, X_fit, y_fit, X_val, y_val_all):
    """Pick C by val log-loss on in-scope docs, then tau by val cost over all val docs."""
    from sklearn.metrics import log_loss

    in_scope = np.array([y != ABSTAIN for y in y_val_all])
    best = None
    for C in C_GRID:
        m = make(C).fit(X_fit, y_fit)
        p = m.predict_proba(subset(X_val, in_scope))
        ll = log_loss(np.array(y_val_all)[in_scope], p, labels=m.classes_)
        if best is None or ll < best[0]:
            best = (ll, C, m)
    ll, C, model = best
    pv = model.predict_proba(X_val)
    costs = {tau: cost(y_val_all, decide(pv, model.classes_, tau)) for tau in THRESHOLDS}
    tau = min(THRESHOLDS, key=lambda t: (costs[t], t))
    top = model.classes_[pv.argmax(1)]
    conf = pv.max(1)
    return model, {
        "C": C,
        "val_log_loss_in_scope": ll,
        "tau": tau,
        "val_cost_at_tau": costs[tau],
        "val_cost_without_abstention": costs[0.0],
        "val_cost_abstain_all": float(in_scope.sum()),
        "val_top1_accuracy_in_scope": float((top[in_scope] == np.array(y_val_all)[in_scope]).mean()),
        "val_median_max_proba_in_scope": float(np.median(conf[in_scope])),
        "val_median_max_proba_out_of_taxonomy": float(np.median(conf[~in_scope])),
    }


def subset(X, mask):
    if isinstance(X, list):
        return [x for x, m in zip(X, mask) if m]
    return X[mask]


def summarize(rows):
    o = Counter(r["outcome"] for r in rows)
    n = len(rows)
    in_scope = [r for r in rows if r["label"] != ABSTAIN]
    ood = [r for r in rows if r["label"] == ABSTAIN]
    accepted = o["correct_type"] + o["wrong_type"]
    return {
        "files": n,
        "type_correct_rate": o["correct_type"] / n,
        "type_handled_rate": (o["correct_type"] + o["abstained_ood"]) / n,
        "wrong_type_rate": o["wrong_type"] / n,
        "type_precision_when_decided": o["correct_type"] / accepted if accepted else None,
        "review_rate_in_scope": o["abstained_in_scope"] / len(in_scope) if in_scope else None,
        "in_scope_recall": o["correct_type"] / len(in_scope) if in_scope else None,
        "ood_abstention_rate": o["abstained_ood"] / len(ood) if ood else None,
        "outcomes": dict(o),
    }


def top1(rows):
    from sklearn.metrics import f1_score

    in_scope = [r for r in rows if r["label"] != ABSTAIN and r["top1"] is not None]
    if not in_scope:
        return {}
    y, p = [r["label"] for r in in_scope], [r["top1"] for r in in_scope]
    return {
        "accuracy_in_scope_no_abstention": sum(a == b for a, b in zip(y, p)) / len(y),
        "macro_f1_in_scope_no_abstention": f1_score(y, p, labels=list(CLASSES), average="macro"),
    }


def confusion(rows):
    m = defaultdict(Counter)
    for r in rows:
        m[r["label"]][r["pred"]] += 1
    return {k: dict(v) for k, v in sorted(m.items())}


def paired_bootstrap(preds, models, n=2000, seed=7):
    by_doc = defaultdict(lambda: defaultdict(list))
    for m in models:
        for r in preds[m]:
            by_doc[r["doc_id"]][m].append(r["outcome"])
    doc_ids = sorted(by_doc)
    rng = np.random.default_rng(seed)
    stats = {}
    for a in models:
        for b in models:
            if a >= b:
                continue
            diffs = {"type_correct": [], "wrong_type": []}
            for _ in range(n):
                sample = rng.choice(len(doc_ids), len(doc_ids))
                ca = cb = ma = mb = tot = 0
                for i in sample:
                    oa, ob = by_doc[doc_ids[i]][a], by_doc[doc_ids[i]][b]
                    ca += oa.count("correct_type")
                    cb += ob.count("correct_type")
                    ma += oa.count("wrong_type")
                    mb += ob.count("wrong_type")
                    tot += len(oa)
                diffs["type_correct"].append((ca - cb) / tot)
                diffs["wrong_type"].append((ma - mb) / tot)
            stats[f"{a} minus {b}"] = {
                k: {"mean": float(np.mean(v)), "ci95": [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))]}
                for k, v in diffs.items()
            }
    return stats


def timing_pass(test_files, data, models, hf_home, docs_per_condition, seed):
    """Sequential single-thread per-file stage timing on a fixed test sample, run twice."""
    import torch

    torch.set_num_threads(1)
    rng = random.Random(seed)
    by_doc = defaultdict(list)
    for f in test_files:
        by_doc[f["doc_id"]].append(f)
    doc_ids = rng.sample(sorted(by_doc), docs_per_condition)
    sample = [f for d in doc_ids for f in by_doc[d]]
    backbones = {n: Backbone(n, hf_home) for n in BACKBONES}
    warm = data / "files" / sample[0]["file"]
    for bb in backbones.values():
        bb.embed(vision_inputs(warm, bb.size))
    extract_text(warm)
    rows = []
    for rep in (1, 2):
        for f in sample:
            path = data / "files" / f["file"]
            text, source, t_native, t_ocr_render, t_ocr = extract_text(path)
            t0 = time.perf_counter()
            models["tfidf_text"].predict_proba([text])
            t_text_model = time.perf_counter() - t0
            row = {
                "rep": rep,
                "file": f["file"],
                "condition": f["condition"],
                "text_source": source,
                "native_text": t_native,
                "ocr_render": t_ocr_render,
                "ocr_tesseract": t_ocr,
                "text_model": t_text_model,
            }
            for name, bb in backbones.items():
                t0 = time.perf_counter()
                imgs = vision_inputs(path, bb.size)
                t1 = time.perf_counter()
                feats = bb.embed(imgs)
                t2 = time.perf_counter()
                models[f"vit_{name}"].predict_proba(feats)
                t3 = time.perf_counter()
                row.update({f"{name}_render": t1 - t0, f"{name}_forward": t2 - t1, f"{name}_probe": t3 - t2})
            rows.append(row)
    return rows


def timing_summary(rows):
    def q(vals):
        vals = sorted(vals)
        return {
            "median_ms": 1000 * statistics.median(vals),
            "p95_ms": 1000 * vals[min(len(vals) - 1, int(0.95 * len(vals)))],
            "n": len(vals),
        }

    paths = {
        "tfidf_text": lambda r: r["native_text"] + r["ocr_render"] + r["ocr_tesseract"] + r["text_model"],
        "tfidf_text_model_only": lambda r: r["text_model"],
    }
    for name in BACKBONES:
        paths[f"vit_{name}"] = lambda r, n=name: r[f"{n}_render"] + r[f"{n}_forward"] + r[f"{n}_probe"]
    out = {"per_rep_end_to_end_median_ms": {}, "stages": {}, "end_to_end": {}}
    for group, sel in [
        ("digital", lambda r: r["condition"] == "digital"),
        ("scan", lambda r: r["condition"] != "digital"),
        ("all", lambda r: True),
    ]:
        rs = [r for r in rows if sel(r)]
        out["stages"][group] = {k: q([r[k] for r in rs]) for k in rows[0] if isinstance(rows[0][k], float)}
        out["end_to_end"][group] = {p: q([fn(r) for r in rs]) for p, fn in paths.items()}
    for rep in (1, 2):
        rs = [r for r in rows if r["rep"] == rep]
        out["per_rep_end_to_end_median_ms"][rep] = {
            p: 1000 * statistics.median(fn(r) for r in rs) for p, fn in paths.items()
        }
    out["mean_seconds_per_file_all"] = {p: statistics.mean(fn(r) for r in rows) for p, fn in paths.items()}
    return out


def regex_reference(cls):
    """Record which DocumentTypeClassifier ran and whether its source equals the pinned baseline's."""
    import ast
    import inspect

    module_file = Path(inspect.getsourcefile(cls))
    repo = module_file.parents[1]
    base_src = subprocess.run(
        ["git", "-C", str(repo), "show", f"{BASELINE}:orin/classifiers.py"], capture_output=True, text=True, check=True
    ).stdout
    node = next(n for n in ast.parse(base_src).body if isinstance(n, ast.ClassDef) and n.name == cls.__name__)
    same = ast.get_source_segment(base_src, node).strip() == inspect.getsource(cls).strip()
    return {"module_file": str(module_file), "baseline": BASELINE, "class_source_matches_baseline": same}


def environment(data, hf_home, regex_cls):
    from importlib.metadata import version

    def sha(p):
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()

    weights = {}
    for name, spec in BACKBONES.items():
        snap = Path(hf_home) / f"models--{spec['repo'].replace('/', '--')}" / "snapshots" / spec["revision"]
        weights[name] = {**spec, "pytorch_model.bin_sha256": sha(snap / "pytorch_model.bin")}
    cpu = (
        subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
        if sys.platform == "darwin"
        else platform.processor()
    )
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "packages": {
            p: version(p)
            for p in ("torch", "transformers", "scikit-learn", "numpy", "pypdfium2", "pillow", "reportlab")
        },
        "tesseract": subprocess.run(["tesseract", "--version"], capture_output=True, text=True).stdout.splitlines()[0],
        "weights": weights,
        "dataset_sha256": {n: sha(data / n) for n in ("documents.jsonl", "files.jsonl")},
        "regex_reference": regex_reference(regex_cls),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--hf-home", required=True, type=Path, help="Hugging Face hub cache holding the pinned snapshots")
    ap.add_argument(
        "--workers", type=int, default=2, help="OCR processes for the cache build; keep low on a shared host"
    )
    ap.add_argument("--threads", type=int, default=2, help="torch threads for the bulk feature build")
    ap.add_argument(
        "--timing-docs", type=int, default=8, help="test documents (x5 conditions) in the sequential timing pass"
    )
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    docs, files = load(args.data)
    if args.out.exists():
        raise SystemExit("Trial output already exists; use a new output directory to avoid stale features.")
    cache = args.out / "cache"
    cache.mkdir(parents=True)
    texts = build_text_cache(files, args.data, cache, args.workers)
    feats = {n: build_feature_cache(n, files, args.data, cache, str(args.hf_home), args.threads) for n in BACKBONES}

    idx = {s: [i for i, f in enumerate(files) if f["split"] == s] for s in ("fit", "val", "test")}
    labels = {s: [files[i]["label"] for i in idx[s]] for s in idx}
    X = {"tfidf_text": {s: [texts[files[i]["file"]]["text"] for i in idx[s]] for s in idx}}
    for n in BACKBONES:
        X[f"vit_{n}"] = {s: feats[n][idx[s]] for s in idx}

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from orin.classifiers import DocumentTypeClassifier

    regex = DocumentTypeClassifier()
    models, selection, preds = {}, {}, {}
    for name, Xs in X.items():
        make = text_pipeline if name == "tfidf_text" else vision_pipeline
        model, sel = fit_select(make, Xs["fit"], labels["fit"], Xs["val"], labels["val"])
        models[name], selection[name] = model, sel
        proba = model.predict_proba(Xs["test"])
        decided = decide(proba, model.classes_, sel["tau"])
        preds[name] = [
            {
                "model": name,
                "file": files[i]["file"],
                "doc_id": files[i]["doc_id"],
                "condition": files[i]["condition"],
                "label": files[i]["label"],
                "kind": files[i]["kind"],
                "misleading": files[i]["misleading"],
                "pred": p,
                "top1": model.classes_[pr.argmax()],
                "proba": {c: round(float(v), 5) for c, v in zip(model.classes_, pr)},
                "outcome": outcome(files[i]["label"], p),
            }
            for i, p, pr in zip(idx["test"], decided, proba)
        ]
    regex_name = "orin_legacy_regex_on_trial_text"
    preds[regex_name] = []
    for i in idx["test"]:
        raw = regex.identify_type(texts[files[i]["file"]]["text"], "")
        p = raw if raw in CLASSES else ABSTAIN
        preds[regex_name].append(
            {
                "model": regex_name,
                "file": files[i]["file"],
                "doc_id": files[i]["doc_id"],
                "condition": files[i]["condition"],
                "label": files[i]["label"],
                "kind": files[i]["kind"],
                "misleading": files[i]["misleading"],
                "pred": p,
                "top1": None,
                "raw": raw,
                "outcome": outcome(files[i]["label"], p),
            }
        )

    metrics = {"selection_on_val": selection, "test": {}}
    for name, rows in preds.items():
        m = {"overall": summarize(rows), **top1(rows)}
        m["by_condition"] = {
            c: summarize([r for r in rows if r["condition"] == c]) for c in sorted({r["condition"] for r in rows})
        }
        m["in_scope_by_misleading_reference"] = {
            str(v): summarize([r for r in rows if r["label"] != ABSTAIN and r["misleading"] == v])
            for v in (True, False)
        }
        m["ood_by_kind"] = {
            k: summarize([r for r in rows if r["kind"] == k])
            for k in sorted({r["kind"] for r in rows if r["label"] == ABSTAIN})
        }
        m["confusion_label_to_pred"] = confusion(rows)
        metrics["test"][name] = m
    metrics["paired_doc_bootstrap"] = paired_bootstrap(preds, sorted(preds))
    metrics["text_sources"] = Counter(
        f"{files[i]['condition']}:{texts[files[i]['file']]['source']}" for i in idx["test"]
    )

    load_before = os.getloadavg()
    timing_rows = timing_pass(
        [files[i] for i in idx["test"]], args.data, models, str(args.hf_home), args.timing_docs, args.seed
    )
    timing = timing_summary(timing_rows)
    timing["host_load_average_1_5_15"] = {"before": load_before, "after": os.getloadavg()}
    timing["bulk_builds"] = {p.stem: json.loads(p.read_text()) for p in sorted(cache.glob("*_build.json"))}
    secs = timing["mean_seconds_per_file_all"]
    test_mix = {}
    for name in preds:
        rate = metrics["test"][name]["overall"]["type_correct_rate"]
        sec = secs["tfidf_text"] - secs["tfidf_text_model_only"] if name == regex_name else secs[name]
        test_mix[name] = {
            "type_correct_rate": rate,
            "mean_single_thread_seconds_per_file": sec,
            "estimated_correct_type_decisions_per_cpu_minute": 60 * rate / sec,
        }
    throughput = {"test_condition_mix_estimate": test_mix}
    metrics["throughput_estimate"] = throughput

    (args.out / "predictions.jsonl").write_text("".join(json.dumps(r) + "\n" for rows in preds.values() for r in rows))
    (args.out / "timing_rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in timing_rows))
    (args.out / "timing.json").write_text(json.dumps(timing, indent=1))
    (args.out / "metrics.json").write_text(json.dumps(metrics, indent=1))
    env = environment(args.data, args.hf_home, DocumentTypeClassifier)
    (args.out / "env.json").write_text(json.dumps(env, indent=1))
    print(
        json.dumps(
            {
                n: {
                    **metrics["test"][n]["overall"],
                    **{k: v for k, v in metrics["test"][n].items() if k.startswith(("accuracy", "macro"))},
                }
                for n in preds
            },
            indent=1,
        )
    )
    print(json.dumps(throughput, indent=1))


if __name__ == "__main__":
    main()
