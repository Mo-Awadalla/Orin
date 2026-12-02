"""Check frozen PDF twins independently of Orin's models and OCR."""
import argparse
import hashlib
import json
from collections import defaultdict
from contextlib import closing
from pathlib import Path

import pypdfium2
from PIL import ImageChops


def raster(document, page_number):
    with closing(document[page_number]) as page, closing(page.render(scale=2)) as bitmap:
        return bitmap.to_pil().convert("L")


def verify(manifest):
    root = manifest.parent
    cases = json.loads(manifest.read_text())["cases"]
    labels = json.loads((root / "labels.json").read_text())["cases"]
    if [{k: v for k, v in case.items() if k != "sha256"} for case in cases] != labels:
        raise ValueError("Final manifest does not match the pre-prediction labels")
    pairs = defaultdict(dict)
    seen = set()
    for case in cases:
        digest = hashlib.sha256((root / case["file"]).read_bytes()).hexdigest()
        pair = pairs[case["pair"]]
        if digest != case["sha256"] or digest in seen or case["status"] in pair:
            raise ValueError(f"Changed or duplicate input: {case['file']}")
        seen.add(digest)
        pair[case["status"]] = case
    if not pairs:
        raise ValueError("Empty corpus")

    report = {}
    for name, pair in pairs.items():
        marked, blank = pair["final"], pair["supporting"]
        if marked["quality"] != blank["quality"] or blank["signature_boxes"] or blank["signature_pages"]:
            raise ValueError(f"Invalid blank control for {name}")
        mark, = marked["signature_boxes"]
        if marked["signature_pages"] != [mark["page"]]:
            raise ValueError(f"Inconsistent marked page number for {name}")
        observed = None
        with pypdfium2.PdfDocument(root / marked["file"]) as a, pypdfium2.PdfDocument(root / blank["file"]) as b:
            if len(a) != len(b):
                raise ValueError(f"Different page counts in {name}")
            for i in range(len(a)):
                left, right = raster(a, i), raster(b, i)
                if left.size != right.size:
                    raise ValueError(f"Different page sizes in {name}, page {i + 1}")
                # Ignore small antialiasing and JPEG differences, not moved text.
                delta = ImageChops.difference(left, right).point(lambda level: 255 if level > 48 else 0).getbbox()
                if i + 1 != mark["page"]:
                    if delta is not None:
                        raise ValueError(f"Twins differ on unmarked page {i + 1} of {name}")
                    continue
                if delta is None:
                    raise ValueError(f"Missing visible mark in {name}")
                observed = [v / left.size[j % 2] for j, v in enumerate(delta)]
        if observed is None or max(abs(a - b) for a, b in zip(observed, mark["bbox"], strict=True)) > 0.012:
            raise ValueError(f"Visible difference in {name} is not confined to the labeled ink: {observed}")
        report[name] = {"expected": mark["bbox"], "observed": observed}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    print(json.dumps(verify(parser.parse_args().manifest), indent=2))
