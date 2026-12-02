# Intake stress specimen corpus

This fixture is a six-page fictional MSA packet with a simulated operative provider execution line. Every page says the packet is training-only and not binding. `legally_binding` is `false` for every case. The `status` field is expected Orin routing for the simulation: a historical mark in the operative test line is labeled `final`, and its otherwise identical blank twin is labeled `supporting`. Neither label makes a legal claim.

## Public-domain source marks

1. Abraham Lincoln, signature facsimile, Wikimedia Commons [file page](https://commons.wikimedia.org/wiki/File:A_Lincoln_signature.png). Commons identifies the work as a signature of Lincoln, lists `PD-old-100-expired` and `CC-PD-Mark`, and attributes the historical signature to Abraham Lincoln (1809–1865). Downloaded original: `sources/lincoln_autograph.png`, 917 × 306 pixels. SHA-256: `2908f00137003b1f5484ce0f282ab96885e7fb20c4fa797885ceea856f845346`.
2. George Washington, signature facsimile, Wikimedia Commons [file page](https://commons.wikimedia.org/wiki/File:George_Washington_signature.png). Commons identifies the author as George Washington (1732–1799), gives `http://www.americanpresidents.org/letters/01.asp` as its source, and marks the work public domain because the author died in 1799 and it was published in the United States before 1 January 1931. Downloaded original: `sources/washington_autograph.png`, 160 × 44 pixels. SHA-256: `5f5b5875b776c6618c24f8e80660a1a20ec07d60b435497d12ccca5edd6b29b7`.

The original downloads are preserved unchanged. `prepare_marks.swift` renders each into a fixed 870 × 210 white canvas and measures ink at luminance below 0.5. The prepared assets are `sources/lincoln_signature.png` and `sources/washington_signature.png`; current SHA-256 values are `1ea0c43d3830fcd958c9a7c717dc8a6ceaab928f00de5a9081838486671f9ba6` and `c4bcfec2409d83532c1c5b6781c2d4f27d4204a43c06b5065d917627d1d0dd3f`. The marks were visually checked against their Commons file pages and the prepared images. A blank twin retains the same fixed white image frame, so the only visual difference there is the handwritten mark.

## Reproduction

From this directory, build the required corpus with:

```sh
INTAKE_CORPUS=/tmp/orin-stress-corpus python3 generate.py
```

To compile just the marked document, run `tectonic packet.tex` in this directory.

Verify the generated pairs with `python3 verify_pairs.py /tmp/orin-stress-corpus/manifest.json` in an environment with Pillow and pypdfium2. This checks every submitted byte against its frozen hash and renders every page. Differences between a marked and blank twin must be confined to the annotated ink, within the tolerance for JPEG and rasterization.

The default output is a relative `corpus/` directory. Requirements are Tectonic, Swift, and macOS PDFKit/AppKit. Tectonic downloads its bundle only if needed. The build fixes `SOURCE_DATE_EPOCH` and `TZ`, emits the human-authored `labels.json` before compiling PDFs, then writes `manifest.json` with each PDF's SHA-256 and the matching-pair identifier. The image profiles use fixed transformations and no random noise.

The 12 opaque PDF names form six content-matched signed/blank pairs. Lincoln's same signature asset runs through digital, mixed, clean-scan, moderate, and severe quality, with each blank twin built from the same source and quality profile. A second Washington signature pair provides another digital control. Mixed quality rasterizes the identity-bearing front-page body while keeping a native text header; the other pages remain vector. Full clean scans use 300 dpi/JPEG 0.92, moderate scans 150 dpi/0.64, and severe scans 55 dpi/0.18. The PDFs are six US Letter pages. Signature pages and ink boxes use one-based page numbers and normalized top-left `[x0,y0,x1,y1]` coordinates. The image frame is `[0.1206822,0.4739483,0.3221521,0.5115266]`; actual thresholded ink boxes are `[193,30,679,175]` for Lincoln and `[166,27,695,176]` for Washington in the 870 × 210-pixel image, mapped into that frame.

The packet has competing near-match entity names, misleading draft/final/superseded references, amendment and exhibit material, effective and expiration dates, pricing/service tables, boilerplate signature language, blank execution lines, routing initials, and a signature-like historical mark only in the operative provider test line. Page 4 is not the final page. The expected routing status and legal-binding flag are labeled independently.
