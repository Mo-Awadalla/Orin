#!/usr/bin/env python3
"""Build a labeled, fictional six-page legal-packet corpus with tectonic and PDFKit."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
OUTPUT = Path(os.environ.get("INTAKE_CORPUS", str(ROOT / "corpus")))

CASES = [
    {"file": "8f2c91a0.pdf", "quality": "digital", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "final", "signed": True, "asset": "lincoln_signature.png", "pair": "digital"},
    {"file": "19a6e5d3.pdf", "quality": "digital", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "supporting", "signed": False, "asset": "lincoln_signature.png", "pair": "digital"},
    {"file": "a74d30c1.pdf", "quality": "mixed", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "final", "signed": True, "asset": "lincoln_signature.png", "pair": "mixed"},
    {"file": "c03b8e72.pdf", "quality": "mixed", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "supporting", "signed": False, "asset": "lincoln_signature.png", "pair": "mixed"},
    {"file": "5de219bc.pdf", "quality": "clean_scan", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "final", "signed": True, "asset": "lincoln_signature.png", "pair": "clean_scan"},
    {"file": "f6318a04.pdf", "quality": "clean_scan", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "supporting", "signed": False, "asset": "lincoln_signature.png", "pair": "clean_scan"},
    {"file": "2b90cf17.pdf", "quality": "moderate", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "final", "signed": True, "asset": "lincoln_signature.png", "pair": "moderate"},
    {"file": "d4e7a632.pdf", "quality": "moderate", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "supporting", "signed": False, "asset": "lincoln_signature.png", "pair": "moderate"},
    {"file": "e98c140b.pdf", "quality": "severe", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "final", "signed": True, "asset": "lincoln_signature.png", "pair": "severe"},
    {"file": "03ad7f56.pdf", "quality": "severe", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "supporting", "signed": False, "asset": "lincoln_signature.png", "pair": "severe"},
    {"file": "4c02be19.pdf", "quality": "digital", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "final", "signed": True, "asset": "washington_signature.png", "pair": "washington"},
    {"file": "9ad67130.pdf", "quality": "digital", "doc_type": "MSA", "vendor": "Northstar Systems, Inc.", "status": "supporting", "signed": False, "asset": "washington_signature.png", "pair": "washington"},
]
PROFILES = {
    "mixed": (300, 0.90, "mixed-cover"),
    "clean_scan": (300, 0.92, "all"),
    "moderate": (150, 0.64, "all"),
    "severe": (55, 0.18, "all"),
}
MARK_FRAME = [0.1206822, 0.4739483, 0.3221521, 0.5115266]
CANVAS_SIZE = [870, 210]
FILENAME_PREFIX = "AGMT_NorthstarSystemsInc_masterServiceAgreement_"
DATES = {"effective_date": "2025-04-17", "expiration_date": "2026-04-16"}


def run(args: list[str], *, cwd: Path | None = None) -> None:
    environment = os.environ.copy()
    environment["SOURCE_DATE_EPOCH"] = "1744848000"
    environment["TZ"] = "UTC"
    subprocess.run(args, cwd=cwd, env=environment, check=True)


def latex_source(case: dict[str, object]) -> str:
    signed = "\\Signedtrue" if case["signed"] else "\\Signedfalse"
    asset = "sources/" + str(case["asset"]).replace(".jpg", ".png")
    return "\\newif\\ifSigned\n" + signed + "\n" + f"\\newcommand{{\\SignatureAsset}}{{{asset}}}\n" + "\\newcommand{\\PacketStatus}{TRAINING FIXTURE}\n" + "\\input{packet.tex}\n"


def manifest_payload(mark_bounds: dict[str, list[int]]) -> dict[str, object]:
    rows = []
    for case in CASES:
        signed = bool(case["signed"])
        signature_boxes = []
        if signed:
            px0, py0, px1, py1 = mark_bounds[str(case["asset"]).replace(".jpg", ".png")]
            x0, y0, x1, y1 = MARK_FRAME
            width, height = CANVAS_SIZE
            signature_boxes = [{
                "page": 4,
                "bbox": [
                    round(x0 + px0 / width * (x1 - x0), 5),
                    round(y0 + py0 / height * (y1 - y0), 5),
                    round(x0 + px1 / width * (x1 - x0), 5),
                    round(y0 + py1 / height * (y1 - y0), 5),
                ],
            }]
        rows.append({
            "file": case["file"],
            "quality": case["quality"],
            "doc_type": case["doc_type"],
            "vendor": case["vendor"],
            "status": case["status"],
            "legally_binding": False,
            "packet_role": "operative_msa_simulation",
            "pair": case["pair"],
            "filename_prefix": FILENAME_PREFIX,
            "signature_pages": [4] if signed else [],
            "signature_boxes": signature_boxes,
            "page_size_pt": [612, 792],
            "dates": DATES,
        })
    return {"cases": rows}


def main() -> None:
    tectonic = shutil.which("tectonic")
    swift = shutil.which("swift")
    if not tectonic or not swift:
        raise SystemExit("requires tectonic and Swift (macOS PDFKit)")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    marks = subprocess.run(
        [swift, str(ROOT / "prepare_marks.swift"), str(ROOT / "sources")],
        check=True, capture_output=True, text=True,
    )
    mark_bounds = json.loads(marks.stdout)
    labels = manifest_payload(mark_bounds)
    (OUTPUT / "labels.json").write_text(json.dumps(labels, indent=2) + "\n")
    hashes = {}
    with tempfile.TemporaryDirectory(prefix="orin-intake-stress-") as temp_name:
        temp = Path(temp_name)
        shutil.copyfile(ROOT / "packet.tex", temp / "packet.tex")
        (temp / "sources").symlink_to(ROOT / "sources", target_is_directory=True)
        for index, case in enumerate(CASES):
            tex_path = temp / f"packet-{index:02d}.tex"
            tex_path.write_text(latex_source(case))
            run([tectonic, "--keep-logs", "--outdir", str(temp), tex_path.name], cwd=temp)
            built = temp / f"packet-{index:02d}.pdf"
            target = OUTPUT / str(case["file"])
            quality = str(case["quality"])
            if quality == "digital":
                shutil.copyfile(built, target)
            else:
                dpi, jpeg_quality, mode = PROFILES[quality]
                run([swift, str(ROOT / "rasterize.swift"), str(built), str(target), str(dpi), str(jpeg_quality), mode])
            hashes[str(case["file"])] = hashlib.sha256(target.read_bytes()).hexdigest()
            print(f"{case['file']} {quality} status={case['status']} bytes={target.stat().st_size} sha256={hashes[str(case['file'])]}")
    manifest = manifest_payload(mark_bounds)
    for record in manifest["cases"]:
        record["sha256"] = hashes[record["file"]]
    (OUTPUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
