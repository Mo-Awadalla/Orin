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
from .identity import explicit_identity
from .ml_model import SmallLMModel
from .smart_reader import SmartReader
from .utils import clean_vendor_for_filename
from .vendors import Evidence, VendorAttribution, attribute_vendor, party_key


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
    error: Optional[str] = None
    # How the vendor was resolved: attribution state, reason and the source claims read.
    vendor_evidence: Dict[str, Any] = field(default_factory=dict)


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
                text_content, region_found, pages_read = self.smart_reader.read(file_path, page_session=pages)
                # Attribute while the opening pages are still in the session's bounded cache; located
                # words are read only if the text has a role header row to split into columns.
                layouts = (pages.layout_words(n) for n in range(1, pages_read + 1)) if pages else ()
                attribution = attribute_vendor(text_content, layouts)
                status, sig_analysis = self.status_classifier.analyze_signatures(text_content, page_session=pages)
            if pages_read:
                logging.debug("SmartReader consumed %s page(s) (region_found=%s)", pages_read, region_found)

            doc_type, vendor_name, vendor_evidence = self._classify_with_lm(text_content, filename, attribution)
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
                error=str(e),
            )

    def _classify_with_lm(self, text_content: str, filename: str, attribution: VendorAttribution):
        """Take the vendor only from source roles; a title, the model or the classifier decides the type.

        Without a grounded supplier the vendor stays empty: a model's vendor output,
        a folder or a filename never chooses it.
        """
        evidence = attribution.trace()
        vendor_name = ""
        if attribution.state is Evidence.GROUNDED:
            vendor_name = self._master_spelling(attribution.vendor)

        explicit = explicit_identity(text_content)
        if explicit is not None and vendor_name and party_key(explicit[1]) == party_key(attribution.vendor):
            return explicit[0], vendor_name, evidence

        cfg = Config.get()
        lm_result = None
        if text_content and cfg.SMALL_LM_ENABLED and self.small_lm.is_available():
            try:
                lm_result = self.small_lm.analyze(text_content)
            except Exception as exc:
                logging.debug(f"SmallLMModel.analyze failed: {exc}")
                lm_result = None

        doc_type = ((lm_result or {}).get("doc_type") or "").upper().strip()
        if lm_result and lm_result.get("vendor"):
            evidence["model_vendor"] = "ignored"
        if not doc_type:
            doc_type = self.doc_type_classifier.identify_type(text_content, filename)
        return doc_type or "CONTRACT", vendor_name, evidence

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
