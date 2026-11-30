"""Progressively read a PDF's front pages for identity and date extraction."""
import logging
import os
import re
from typing import Optional, Tuple

from .config import Config
from .extractors import PageRenderer, PDFPageSession, TextExtractor, UnreadablePDF

# A region is a hint to stop reading, not a vendor identity. Keep candidate
# names bounded so a long clause cannot hold the worker while looking for one.
_PARTY_NAME = r"[a-z][a-z0-9&\s,.']{1,240}"
_REGION_PATTERNS = (
    re.compile(
        r"\b(?:master\s+services?\s+agreement|statement\s+of\s+work|non[-\s]?disclosure\s+agreement|"
        r"purchase\s+order|amendment|license\s+agreement)\b", re.IGNORECASE,
    ),
    re.compile(rf"\band\s+{_PARTY_NAME}(?<=[,\s])hereinafter\s+(?:called|referred)\b", re.IGNORECASE),
    re.compile(rf"\bbetween\b[^.]{{0,300}}?\band\s+{_PARTY_NAME}\(", re.IGNORECASE),
    re.compile(r"\b[a-z][a-z0-9&\s,.']{4,60},\s+a\s+\w+\s+(?:corporation|company|llc|partnership|limited)\b",
               re.IGNORECASE),
)


class SmartReader:
    """Read a focused snippet and return (text, region_found, pages_read)."""

    def __init__(self, text_extractor: Optional[TextExtractor] = None,
                 page_renderer: Optional[PageRenderer] = None):
        self.cfg = Config.get()
        self.text_extractor = text_extractor or TextExtractor(page_renderer=page_renderer)
        self.page_renderer = page_renderer or self.text_extractor.page_renderer

    def read(self, file_path: str, *, page_session: Optional[PDFPageSession] = None) -> Tuple[str, bool, int]:
        """Read the front pages of a PDF, widening until signal is found."""
        if page_session is not None:
            return self._read_pdf(page_session)
        if not file_path or not os.path.exists(file_path):
            return "", False, 0
        ext = os.path.splitext(file_path)[1].lower()
        if ext == '.pdf':
            try:
                with self.text_extractor.page_session(file_path, renderer=self.page_renderer) as pages:
                    return self._read_pdf(pages)
            except UnreadablePDF:
                return "", False, 0
        # DOCX/TXT: read once, no progressive widening.
        if ext in ('.docx', '.doc'):
            text = self.text_extractor.extract_from_docx(file_path)
            return text, self._has_region(text), 0
        if ext == '.txt':
            try:
                with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                    text = f.read()[:self.cfg.TXT_OUTPUT_LIMIT]
            except Exception as exc:
                logging.debug("TXT read failed (error_type=%s)", exc.__class__.__name__)
                return "", False, 0
            return text, self._has_region(text), 0
        return "", False, 0

    def _read_pdf(self, pages: PDFPageSession) -> Tuple[str, bool, int]:
        max_pages = min(self.cfg.SMALL_LM_MAX_PAGES, pages.page_count)
        initial = min(self.cfg.SMALL_LM_INITIAL_PAGES, max_pages)
        min_text = self.cfg.SMALL_LM_MIN_TEXT_LENGTH

        accumulated = ""
        region_found = False

        for page_num in range(1, max_pages + 1):
            text = pages.text(page_num)
            if text:
                accumulated += text + "\n"
            if page_num >= initial:
                region_found = self._has_region(accumulated)
                if region_found or len(accumulated.strip()) >= min_text:
                    return accumulated.strip(), region_found, page_num

        return accumulated.strip(), region_found, max_pages

    @staticmethod
    def _has_region(text: str) -> bool:
        if not text:
            return False
        for pattern in _REGION_PATTERNS:
            if pattern.search(text):
                return True
        return False
