"""Logical filing labels shared by intake and document review."""
import os

from .config import Config

FINAL_EXECUTION_STATUSES = frozenset({"final", "signed"})


def enhanced_filename(clean_vendor: str, doc_type: str | None, original_filename: str, unique_id: int) -> str:
    """K_Vendor_type_001.ext"""
    cfg = Config.get()
    abbreviation = cfg.TYPE_ABBREVIATIONS.get(doc_type, "K")
    type_desc = cfg.TYPE_DESCRIPTIONS.get(doc_type, "document")
    file_ext = os.path.splitext(original_filename)[1]
    return f"{abbreviation}_{clean_vendor}_{type_desc}_{unique_id:03d}{file_ext}"


def filing_folder(execution_status: str | None) -> str:
    """Only a final or signed document files as final; every other status is supporting."""
    return "final" if execution_status in FINAL_EXECUTION_STATUSES else "supporting"
