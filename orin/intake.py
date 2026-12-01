"""Document intake pipeline: extraction, classification, and naming."""
import logging
import os
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from .classifiers import DocumentStatusClassifier, DocumentTypeClassifier
from .config import Config
from .dates import DateExtractor
from .extractors import TextExtractor
from .identity import TypeEvidence, attribute_type
from .ml_model import SmallLMModel
from .smart_reader import SmartReader
from .utils import clean_vendor_for_filename
from .vendors import Evidence, attribute_vendor


@dataclass
class DocumentRecord:
    """Result of analysing a single document through the intake pipeline."""
    vendor: str
    clean_vendor: str
    doc_type: str
    status: str
    date_str: str
    date_metadata: Dict[str, Any]
    signature_analysis: Dict[str, Any]
    text_content: str
    type_evidence: TypeEvidence
    error: Optional[str] = None
    # How the vendor was resolved: attribution state, reason and the source claims read.
    vendor_evidence: Dict[str, Any] = field(default_factory=dict)

    @property
    def requires_review(self) -> bool:
        return (
            self.type_evidence.requires_review or not self.vendor
            or bool(self.signature_analysis.get("review_required"))
        )

    def retention_category(self, config: Config) -> str:
        if self.type_evidence.requires_review:
            return "review_required"
        return config.get_retention_category(self.doc_type, bool(self.date_metadata.get("expiration_date")))


class DocumentIntake:
    """Document intake: extract, classify, name.

    Stateless — same inputs always produce the same record.
    File movement, metadata persistence, and registry updates
    are the caller's responsibility.
    """

    def __init__(
        self,
        text_extractor: Optional[TextExtractor] = None,
        date_extractor: Optional[DateExtractor] = None,
        doc_type_classifier: Optional[DocumentTypeClassifier] = None,
        status_classifier: Optional[DocumentStatusClassifier] = None,
        vendor_master_list: Optional[list] = None,
        small_lm: Optional[SmallLMModel] = None,
        smart_reader: Optional[SmartReader] = None,
        ocr_backend=None,
    ):
        self.text_extractor = text_extractor or TextExtractor(ocr_backend=ocr_backend)
        self.date_extractor = date_extractor or DateExtractor()
        self.doc_type_classifier = doc_type_classifier or DocumentTypeClassifier()
        self.status_classifier = status_classifier or DocumentStatusClassifier()
        self.vendor_master_list = vendor_master_list or []
        self.small_lm = small_lm or SmallLMModel()
        self.smart_reader = smart_reader or SmartReader(text_extractor=self.text_extractor)

    # -- public interface --------------------------------------------------

    def analyze(self, file_path: str, *, original_name: Optional[str] = None) -> DocumentRecord:
        """Extract, classify, and analyse a single document.

        Args:
            file_path: Path to the document file.
            original_name: The uploaded file's own name when `file_path` is a scratch copy. A
                name or folder only labels where a file is kept: it may inform the type and
                date, never the vendor.

        Returns:
            DocumentRecord with analysis results, or with error set if processing failed.
        """
        filename = original_name or os.path.basename(file_path)

        try:
            pdf_session = (
                self.text_extractor.page_session(file_path)
                if file_path.lower().endswith(".pdf") else nullcontext()
            )
            with pdf_session as pages:
                preview = self.smart_reader.read(file_path, page_session=pages)
                text_content = preview.text
                first_page = pages.text(1) if pages and preview.pages_read > 1 else None
                type_evidence = attribute_type(text_content, first_page=first_page)
                # Attribute parties before signature scanning can evict the opening pages.
                layouts = (pages.layout_words(n) for n in range(1, preview.pages_read + 1)) if pages else ()
                attribution = attribute_vendor(text_content, layouts)
                status, sig_analysis = self.status_classifier.analyze_signatures(
                    text_content, page_session=pages, text_truncated=preview.text_truncated,
                )
            if preview.pages_read:
                logging.debug("SmartReader consumed %s page(s) (region_found=%s)", preview.pages_read, preview.region_found)

            vendor_name = self._master_spelling(attribution.vendor) if attribution.state is Evidence.GROUNDED else ""
            vendor_evidence = attribution.trace()
            if type_evidence.state == "unsupported":
                doc_type = "CONTRACT"
            elif type_evidence.doc_type:
                doc_type = type_evidence.doc_type
            else:
                doc_type, ignored_vendor = self._suggest_doc_type(text_content, filename)
                if ignored_vendor:
                    vendor_evidence["model_vendor"] = "ignored"
            clean_vendor = clean_vendor_for_filename(vendor_name)

            date_str = self.date_extractor.extract_date_from_text(text_content, filename)
            date_metadata = self.date_extractor.extract_dates_with_metadata(text_content)

            logging.info("Intake analysis complete (type=%s, status=%s, vendor_state=%s)",
                         doc_type, status, vendor_evidence["state"])

            return DocumentRecord(
                vendor=vendor_name,
                clean_vendor=clean_vendor,
                doc_type=doc_type,
                status=status,
                date_str=date_str,
                date_metadata=date_metadata,
                signature_analysis=sig_analysis,
                text_content=text_content,
                type_evidence=type_evidence,
                vendor_evidence=vendor_evidence,
            )

        except Exception as e:
            logging.error("Intake analysis failed (error_type=%s)", e.__class__.__name__)
            return DocumentRecord(
                vendor="",
                clean_vendor="",
                doc_type="",
                status="",
                date_str="",
                date_metadata={},
                signature_analysis={},
                text_content="",
                type_evidence=TypeEvidence("unreadable"),
                error=str(e),
            )

    def _suggest_doc_type(self, text_content: str, filename: str) -> tuple[str, bool]:
        lm_result = None
        if text_content and Config.get().SMALL_LM_ENABLED and self.small_lm.is_available():
            try:
                lm_result = self.small_lm.analyze(text_content)
            except Exception as exc:
                logging.debug("SmallLMModel.analyze failed (error_type=%s)", exc.__class__.__name__)
        suggestion = lm_result or {}
        label = (suggestion.get("doc_type") or "").upper().strip()
        return label or self.doc_type_classifier.identify_type(text_content, filename) or "CONTRACT", bool(
            suggestion.get("vendor")
        )

    def _master_spelling(self, vendor_name: str) -> str:
        """Use a master-list spelling only for the same source spelling."""
        source_key = " ".join(vendor_name.casefold().split())
        return next(
            (name for name in self.vendor_master_list
             if " ".join(name.casefold().split()) == source_key),
            vendor_name,
        )

    def generate_filename(
        self,
        record: DocumentRecord,
        unique_id: int,
        naming_format: str = "enhanced",
    ) -> str:
        """Generate a filename for the analysed document.

        Separated from analyse() so the caller can manage the unique-ID counter
        (which depends on vendor + doc_type, only known after analysis).
        """
        if naming_format == "enhanced":
            return self._enhanced_filename(
                record.clean_vendor, record.doc_type,
                record.text_content,  # not used but kept for signature
                unique_id,
            )
        else:
            return self._simple_filename(
                record.clean_vendor,
                record.text_content,  # will be replaced by caller with original filename
                record.date_str,
            )

    def generate_filename_from_original(
        self,
        record: DocumentRecord,
        original_filename: str,
        unique_id: int,
        naming_format: str = "enhanced",
    ) -> str:
        """Generate a filename, given the original filename for extension extraction."""
        if naming_format == "enhanced":
            return self._enhanced_filename(
                record.clean_vendor, record.doc_type,
                original_filename, unique_id,
            )
        else:
            return self._simple_filename(
                record.clean_vendor, original_filename, record.date_str,
            )

    # -- internal helpers --------------------------------------------------

    def _enhanced_filename(self, clean_vendor, doc_type, original_filename, unique_id) -> str:
        """K_Vendor_type_001.ext"""
        cfg = Config.get()
        abbreviation = cfg.TYPE_ABBREVIATIONS.get(doc_type, "K")
        type_desc = cfg.TYPE_DESCRIPTIONS.get(doc_type, "document")
        file_ext = os.path.splitext(original_filename)[1]
        return f"{abbreviation}_{clean_vendor}_{type_desc}_{unique_id:03d}{file_ext}"

    def _simple_filename(self, clean_vendor, original_filename, date_str) -> str:
        """YYYYMMDD_Vendor_OriginalFile.ext"""
        prefix = f"{date_str}_{clean_vendor}_" if date_str else f"{clean_vendor}_"
        return f"{prefix}{original_filename}"
