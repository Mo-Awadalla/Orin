"""Document type fallback and execution status based on signature evidence."""
import logging
import os
import re
from typing import Any, Dict, Optional

from .config import Config
from .extractors import PDFPageSession, TextExtractor, UnreadablePDF
from .signature_evidence import ExecutionPage, electronic_signatures, has_execution_fields
from .source_sections import IllustrativeContext, illustrative_state


class DocumentTypeClassifier:
    """Legacy regex-based doc type classifier.  Kept as a fallback."""

    def __init__(self):
        self.type_patterns = {
            'MSA': [
                r'(?<!\w)master\s+service\s+agreement(?!\w)',
                r'(?<!\w)msa(?!\w)',
                r'(?<!\w)master\s+agreement(?!\w)'
            ],
            'SOW': [
                r'(?<!\w)statement\s+of\s+work(?!\w)',
                r'(?<!\w)sow(?!\w)',
                r'(?<!\w)work\s+statement(?!\w)'
            ],
            'NDA': [
                r'(?<!\w)non-disclosure\s+agreement(?!\w)',
                r'(?<!\w)nda(?!\w)',
                r'(?<!\w)confidentiality\s+agreement(?!\w)',
                r'(?<!\w)non\s+disclosure(?!\w)'
            ],
            'PO': [
                r'(?<!\w)purchase\s+order(?!\w)',
                r'(?<!\w)p\.o\.(?!\w)',
                r'(?<!\w)po\s+\d+(?!\w)'
            ],
            'AMD': [
                r'(?<!\w)amendment(?!\w)',
                r'(?<!\w)amend(?!\w)',
                r'(?<!\w)modification(?!\w)'
            ],
            'LICENSE': [
                r'(?<!\w)license\s+agreement(?!\w)',
                r'(?<!\w)licensing(?!\w)',
                r'(?<!\w)software\s+license(?!\w)'
            ]
        }

    def identify_type(self, text, filename=""):
        """Identify document type from text and filename."""
        # Upload filenames commonly separate words with underscores/hyphens.
        # Normalize those separators so word-boundary patterns see `MSA` as a
        # token instead of part of one long identifier.
        filename_lower = re.sub(r"[_-]+", " ", filename.lower())
        combined_text = f"{filename_lower} {text}".lower()

        type_scores = {}
        for doc_type, patterns in self.type_patterns.items():
            score = 0
            for pattern in patterns:
                matches = len(re.findall(pattern, combined_text, re.IGNORECASE))
                # Higher weight for filename matches (fixed regex for underscores)
                if re.search(pattern, filename_lower, re.IGNORECASE):
                    score += matches * 3
                else:
                    score += matches
            type_scores[doc_type] = score

        if type_scores and max(type_scores.values()) > 0:
            best_type = max(type_scores, key=type_scores.get)
            logging.info(f"Document classified as {best_type} (score: {type_scores[best_type]})")
            return best_type

        return 'CONTRACT'


class DocumentStatusClassifier:
    """File as final only on a named electronic signature or corroborated visual ink."""

    def __init__(self):
        cfg = Config.get()
        # Visual signature detector — loaded once, reused for every document
        self.signature_detector = None
        model_path = cfg.RFDETR_MODEL_PATH
        if model_path and os.path.exists(model_path):
            from .backends.rfdetr_signature import RFDETRSignatureBackend
            backend = RFDETRSignatureBackend(
                model_path=model_path,
                detection_threshold=cfg.RFDETR_DETECTION_THRESHOLD,
            )
            if backend.is_available():
                self.signature_detector = backend
            else:
                logging.warning("RF-DETR backend initialised but not available — using regex only")
        else:
            logging.info("RF-DETR model not found — using regex-only signature detection")

    def classify_status(self, filename, text_content="", file_path=None):
        """Classify a document as final or supporting based on signature evidence."""
        status, _analysis = self.analyze_signatures(text_content, file_path=file_path)
        return status

    def _detect_visual(self, pages, numbers, illustrative_contexts):
        rendered = {n: image for n in numbers if (image := pages.render(n)) is not None}
        if not rendered:
            return [], []
        inspected = self.signature_detector.detect(rendered)
        threshold = Config.get().RFDETR_HIGH_CONFIDENCE_THRESHOLD
        findings = []
        checked = []
        for number, image in rendered.items():
            detections = inspected.get(number)
            if detections is None:
                continue
            checked.append(number - 1)
            if not detections:
                continue
            field = ExecutionPage(
                image, pages.layout_words(number),
                illustrative_context=illustrative_contexts.get(number, False),
            )
            for detection in detections:
                disposition, reason = field.assess(detection.bbox)
                if disposition == "confirmed" and detection.confidence < threshold:
                    disposition, reason = "unresolved", "below_auto_filing_confidence"
                findings.append((disposition, reason, {
                    "page": number - 1, "confidence": detection.confidence,
                    "bbox": list(detection.bbox), "source": "rfdetr",
                }))
        return findings, checked

    def get_signature_analysis(self, content, file_path=None) -> Dict[str, Any]:
        """Return the published signature evidence for a document."""
        _status, analysis = self.analyze_signatures(content, file_path=file_path)
        return analysis

    def analyze_signatures(
        self, content, file_path=None, *, page_session: Optional[PDFPageSession] = None,
        text_truncated: bool = False,
    ) -> tuple[str, Dict[str, Any]]:
        """Compute execution status and published evidence from one signature pass."""
        if page_session is not None:
            return self._analyze_signatures(content, page_session)
        if file_path and file_path.lower().endswith(".pdf"):
            try:
                with TextExtractor().page_session(file_path) as pages:
                    return self._analyze_signatures(content, pages)
            except UnreadablePDF:
                return self._analyze_signatures("")
        return self._analyze_signatures(content, text_truncated=text_truncated)

    def _analyze_signatures(
        self, content, pages: Optional[PDFPageSession] = None, *, text_truncated: bool = False
    ) -> tuple[str, Dict[str, Any]]:
        cfg = Config.get()
        findings = []
        signed = []
        inspected = []
        unsearched = 0
        if pages is None:
            text = content or ""
            if text_truncated:
                text = text.rpartition("\n")[0]
            signed = electronic_signatures(text)
        else:
            first = max(1, pages.page_count - cfg.SIGNATURE_PAGES + 1)
            page_text = {}
            earlier_fields = []
            for n in range(1, first):
                text = pages.text(n) if n <= cfg.SMALL_LM_INITIAL_PAGES else pages.native_body_text(n)
                page_text[n] = text
                if not electronic_signatures(text) and has_execution_fields(text):
                    earlier_fields.append(n)
                elif not text.strip():
                    unsearched += 1
            for n in range(first, pages.page_count + 1):
                page_text[n] = pages.text(n)
            signed = electronic_signatures("\n".join(page_text[n] for n in sorted(page_text)))
            unsearched += max(0, len(earlier_fields) - cfg.SIGNATURE_PAGES)
            numbers = earlier_fields[:cfg.SIGNATURE_PAGES] + list(range(first, pages.page_count + 1))
            context = IllustrativeContext()
            contexts = {}
            for n, text in sorted(page_text.items()):
                contexts[n] = context
                context = illustrative_state(text, context)
            if self.signature_detector:
                findings, inspected = self._detect_visual(pages, numbers, contexts)
            unsearched += len(numbers) - len(inspected)

        visual = [d for state, _, d in findings if state == "confirmed"]
        unresolved = [{**d, "reason": reason} for state, reason, d in findings if state == "unresolved"]
        signatures = list(dict.fromkeys(signed))
        final = not text_truncated and (
            bool(signatures) or (bool(visual) and len(visual) >= cfg.MIN_VISUAL_SIGNATURES_FOR_FINAL)
        )
        limit = cfg.MAX_SIGNATURES_LOGGED
        published = visual[:limit]
        if published and len(visual) > limit:
            strongest = max(visual, key=lambda d: d["confidence"])
            if strongest not in published:
                published[-1] = strongest
                published.sort(key=lambda d: d["page"])
        confidence = "none"
        if visual or len(signatures) >= cfg.HIGH_CONFIDENCE_SIGNATURE_THRESHOLD:
            confidence = "high"
        elif unresolved or len(signatures) >= cfg.MEDIUM_CONFIDENCE_SIGNATURE_THRESHOLD:
            confidence = "medium"
        return ("final" if final else "supporting"), {
            "has_signatures": bool(visual or signatures),
            "signature_count": len(visual) if visual else len(signatures),
            "signatures_found": signatures[:limit],
            "electronic_count": len(signatures),
            "detections": published,
            "detection_pages": sorted({d["page"] for d in visual}),
            "proposal_count": len(findings),
            "unresolved_count": len(unresolved),
            "unresolved_detections": unresolved[:limit],
            "rejected_count": len(findings) - len(visual) - len(unresolved),
            "visual_pages_inspected": inspected,
            "unsearched_page_count": unsearched,
            "text_truncated": text_truncated,
            "confidence": confidence,
            "review_required": text_truncated or (not final and bool(visual or unresolved or unsearched)),
            "is_final": final,
            "detection_source": "rfdetr" if visual else "regex" if signatures else "none",
        }
