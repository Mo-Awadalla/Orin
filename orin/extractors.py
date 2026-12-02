"""Text extraction from PDF, DOCX, and TXT with pluggable OCR backends."""
import logging
import os
import re
from collections import OrderedDict
from typing import List, Optional, Tuple

from .backends import NvidiaOCRBackend, OCRBackend, TesseractOCRBackend
from .config import Config
from .page_layout import OCRPage, PageWord


class PageRenderer:
    """Render PDF pages to PIL images without retaining document state."""

    def __init__(self, dpi: Optional[int] = None):
        self.cfg = Config.get()
        self.dpi = dpi or self.cfg.PDF_RENDER_DPI

    def render(self, file_path: str, page_num: int):
        """Render one 1-indexed page, or return None on failure."""
        return self._render_one(file_path, page_num)

    def render_range(self, file_path: str, first_page: int, last_page: int) -> List:
        """Render an inclusive 1-indexed page range.  Failed pages are skipped."""
        images = []
        for n in range(first_page, last_page + 1):
            img = self.render(file_path, n)
            if img is not None:
                images.append(img)
        return images

    def total_pages(self, file_path: str) -> int:
        """Return the number of pages in the PDF, or 0 on error."""
        try:
            import pdfplumber
            with pdfplumber.open(file_path) as pdf:
                return len(pdf.pages)
        except Exception as exc:
            logging.debug("PDF page count failed (error_type=%s)", exc.__class__.__name__)
            return 0

    def last_n_offset(self, file_path: str, n: int) -> Tuple[int, int]:
        """Return (first_page_1indexed, page_offset_0indexed) for the last n pages.

        page_offset is the 0-indexed page number of the first returned image
        within the document (used by signature detection for stable page labels).
        """
        total = self.total_pages(file_path)
        if total <= 0:
            return 0, 0
        first_page = max(1, total - n + 1)
        return first_page, first_page - 1

    def _render_one(self, file_path: str, page_num: int):
        try:
            from pdf2image import convert_from_path
        except ImportError:
            logging.debug("pdf2image not installed — cannot render PDF pages")
            return None
        poppler_paths = self.cfg.POPLER_FALLBACK_PATHS.copy()
        if self.cfg.POPLER_PATH:
            poppler_paths.insert(0, self.cfg.POPLER_PATH)
        poppler_paths.append(None)
        for poppler_path in poppler_paths:
            try:
                images = convert_from_path(
                    file_path,
                    dpi=self.dpi,
                    first_page=page_num,
                    last_page=page_num,
                    poppler_path=poppler_path,
                )
                if images:
                    return images[0]
            except Exception:
                continue
        logging.debug("Failed to render PDF page %s", page_num)
        return None


class UnreadablePDF(ValueError):
    """The PDF could not be opened or has no pages."""


_CID_TOKEN = re.compile(r"\(cid:\d+\)")


def _turn(char) -> int:
    """+1 for a character set to read bottom to top, -1 for top to bottom, 0 otherwise."""
    a, b = char["matrix"][:2]
    return (b > 0) - (b < 0) if abs(b) > abs(a) else 0


def _page_text(page) -> str:
    """Page text, with each run turned a quarter read as lines in its own direction.

    pdfplumber lays turned characters out as if upright, which splits a label set along
    the page edge into one reversed word per line. The turned lines follow the page text.
    """
    if not any(_turn(char) for char in page.chars):
        return page.extract_text() or ""
    lines = [page.filter(lambda obj: obj.get("object_type") != "char" or not _turn(obj)).extract_text() or ""]
    for turn, direction, line_dir in ((1, "btt", "ltr"), (-1, "ttb", "rtl")):
        words = page.filter(lambda obj: obj.get("object_type") == "char" and _turn(obj) == turn).extract_words(
            char_dir_rotated=direction, line_dir_rotated=line_dir,
        )
        columns: list[list[dict]] = []
        for word in sorted(words, key=lambda w: w["x0"]):
            if columns and word["x0"] < max(w["x1"] for w in columns[-1]):
                columns[-1].append(word)
            else:
                columns.append([word])
        for column in columns if turn > 0 else reversed(columns):
            column.sort(key=lambda w: -w["bottom"] if turn > 0 else w["top"])
            lines.append(" ".join(w["text"] for w in column))
    return "\n".join(line for line in lines if line)


class PDFPageSession:
    """Own the open PDF and the bounded working set for one read."""

    def __init__(self, file_path: str, renderer: PageRenderer, ocr: Optional[OCRBackend] = None):
        self._file_path = file_path
        self._renderer = renderer
        self._ocr = ocr
        self._cfg = Config.get()
        self._cache_limit = max(1, self._cfg.SMALL_LM_MAX_PAGES + self._cfg.SIGNATURE_PAGES)
        self._images = OrderedDict()
        self._native = OrderedDict()
        self._layouts: OrderedDict[int, tuple[PageWord, ...]] = OrderedDict()
        self._ocr_pages: OrderedDict[int, OCRPage] = OrderedDict()

    def __enter__(self):
        import pdfplumber

        try:
            self._pdf = pdfplumber.open(self._file_path)
        except Exception as exc:
            raise UnreadablePDF("PDF could not be parsed") from exc
        try:
            self.page_count = len(self._pdf.pages)
            if not self.page_count:
                raise UnreadablePDF("PDF could not be parsed")
        except Exception as exc:
            self._pdf.close()
            raise UnreadablePDF("PDF could not be parsed") from exc
        return self

    def __exit__(self, *_exc):
        self._images.clear()
        self._native.clear()
        self._layouts.clear()
        self._ocr_pages.clear()
        self._pdf.close()

    def render(self, page_num: int):
        if page_num not in self._images:
            self._images[page_num] = self._renderer.render(self._file_path, page_num)
            if len(self._images) > self._cache_limit:
                self._images.popitem(last=False)
        self._images.move_to_end(page_num)
        return self._images[page_num]

    def native_text(self, page_num: int) -> str:
        page = self._pdf.pages[page_num - 1]
        if page_num not in self._native:
            try:
                text = _page_text(page)
            except Exception as exc:
                logging.debug("PDF text failed on page %s (error_type=%s)", page_num, type(exc).__name__)
                text = ""
            self._native[page_num] = text
            if len(self._native) > self._cache_limit:
                expired, _ = self._native.popitem(last=False)
                self._pdf.pages[expired - 1].close()
        self._native.move_to_end(page_num)
        return self._native[page_num]

    def native_body_text(self, page_num: int) -> str:
        text = self.native_text(page_num)
        if text and self._has_body_layer(self._pdf.pages[page_num - 1]):
            return _CID_TOKEN.sub("", text)
        return ""

    def _recognize(self, page_num: int) -> OCRPage:
        if page_num not in self._ocr_pages:
            result = OCRPage("")
            image = self.render(page_num)
            if image is not None:
                try:
                    if isinstance(self._ocr, OCRBackend):
                        result = self._ocr.read_page(image)
                    else:
                        result = OCRPage(self._ocr.image_to_text(image) or "")
                except Exception as exc:
                    logging.debug("OCR failed on page %s (error_type=%s)", page_num, type(exc).__name__)
            self._ocr_pages[page_num] = result
            if len(self._ocr_pages) > self._cache_limit:
                self._ocr_pages.popitem(last=False)
        self._ocr_pages.move_to_end(page_num)
        return self._ocr_pages[page_num]

    def layout_words(self, page_num: int) -> tuple[PageWord, ...]:
        """Read located text in the same page frame as the visual detector."""
        if page_num not in self._layouts:
            page = self._pdf.pages[page_num - 1]
            native = ()
            use_native = False
            try:
                native = tuple(
                    word for raw in page.extract_words()
                    if (word := PageWord.in_frame(
                        raw["text"], (raw["x0"], raw["top"], raw["x1"], raw["bottom"]), page.bbox
                    )) is not None and not _CID_TOKEN.search(word.text)
                )
                use_native = bool(native) and self._has_body_layer(page)
            except Exception as exc:
                logging.debug("Native word positions unavailable on page %s (%s)", page_num, type(exc).__name__)
            finally:
                page.close()
            words = native
            if not use_native and self._ocr is not None:
                words = self._recognize(page_num).words or native
            self._layouts[page_num] = words
            if len(self._layouts) > self._cache_limit:
                self._layouts.popitem(last=False)
        self._layouts.move_to_end(page_num)
        return self._layouts[page_num]

    def text(self, page_num: int, *, prefer_ocr: bool = False) -> str:
        page = self._pdf.pages[page_num - 1]
        fallback = ""
        native = ""
        try:
            if not prefer_ocr or self._ocr is None:
                native = self.native_text(page_num)
                meaningful = sum(char.isalnum() for char in _CID_TOKEN.sub("", native))
                enough_text = meaningful >= self._cfg.MIN_MEANINGFUL_TEXT_LENGTH
                if meaningful and self._has_body_layer(page):
                    if enough_text:
                        return native
                    fallback = native
        except Exception as exc:
            logging.debug("PDF layer inspection failed on page %s (error_type=%s)", page_num, type(exc).__name__)
        finally:
            page.close()

        if self._ocr is not None:
            text = self._recognize(page_num).text
            if text and text.strip():
                return text
        if native and not fallback:
            # A partial layer can carry real terms even when it cannot replace OCR.
            lines = (line for line in native.splitlines()
                     if sum(c.isalnum() for c in _CID_TOKEN.sub("", line)) >= self._cfg.MIN_PAGE_TEXT_LENGTH)
            if next(lines, None) is not None and next(lines, None) is not None:
                return native
        return fallback

    def _has_body_layer(self, page) -> bool:
        half_page = page.width * page.height / 2
        raster_area = 0
        scan = None
        for image in page.images:
            area = image["width"] * image["height"]
            raster_area += area
            if area >= half_page:
                if scan is not None:
                    return False
                scan = image
        if raster_area < half_page:
            return True
        if scan is None:
            return False  # Multiple raster tiles can contain an entire scanned page.

        top = scan["top"] + scan["height"] / 3
        bottom = scan["bottom"] - scan["height"] / 3
        count = 0
        min_y, max_y = float("inf"), -float("inf")
        for char in page.chars:
            y = (char["top"] + char["bottom"]) / 2
            x = (char["x0"] + char["x1"]) / 2
            if not (top <= y <= bottom and scan["x0"] <= x <= scan["x1"] and char["text"].isalnum()):
                continue
            count += len(char["text"])
            min_y, max_y = min(min_y, y), max(max_y, y)
            # A page number or a single Bates stamp is not a searchable body.
            if count >= self._cfg.MIN_MEANINGFUL_TEXT_LENGTH and max_y - min_y > char["height"]:
                return True
        return False


class TextExtractor:
    """Extract document text with a pluggable OCR backend."""

    def __init__(self, ocr_backend: Optional[OCRBackend] = None,
                 page_renderer: Optional[PageRenderer] = None):
        self.cfg = Config.get()
        self.ocr_backend = ocr_backend or self._auto_select_ocr()
        self.ocr_available = self.ocr_backend.is_available() if self.ocr_backend else False
        self.page_renderer = page_renderer or PageRenderer()

    def _auto_select_ocr(self) -> OCRBackend:
        """Pick OCR backend based on env var OCR_BACKEND."""
        backend_name = self.cfg.OCR_BACKEND.lower()
        if backend_name == 'nvidia':
            nvidia = NvidiaOCRBackend()
            if nvidia.is_available():
                return nvidia
            logging.warning("NVIDIA OCR requested but unavailable — falling back to Tesseract")
        return TesseractOCRBackend()

    def page_session(self, file_path: str, *, renderer: Optional[PageRenderer] = None) -> PDFPageSession:
        ocr = self.ocr_backend if self.ocr_available else None
        return PDFPageSession(file_path, renderer or self.page_renderer, ocr)

    def extract_pages(self, file_path: str, max_pages: Optional[int] = None,
                      prefer_ocr: bool = True):
        """Yield page text; OCR is used where the requested extraction path needs it."""
        try:
            with self.page_session(file_path) as pages:
                limit = min(pages.page_count, max_pages or self.cfg.PDF_MAX_PAGES)
                for page_num in range(1, limit + 1):
                    yield page_num, pages.text(page_num, prefer_ocr=prefer_ocr)
        except UnreadablePDF:
            return

    def extract_from_pdf(self, file_path, max_pages=None,
                         prefer_ocr: bool = False) -> str:
        """Extract text up to TEXT_OUTPUT_LIMIT, preferring native body text by default."""
        pieces = []
        for _page_num, text in self.extract_pages(file_path, max_pages=max_pages,
                                                  prefer_ocr=prefer_ocr):
            if text and len(text.strip()) > self.cfg.MIN_PAGE_TEXT_LENGTH:
                pieces.append(text)
        text = "\n".join(pieces)
        return text[:self.cfg.TEXT_OUTPUT_LIMIT]

    def extract_from_docx(self, file_path, *, limit: Optional[int] = None) -> str:
        """Extract up to the requested number of characters from DOCX paragraphs."""
        try:
            import docx
            document = docx.Document(file_path)
            remaining = self.cfg.TEXT_OUTPUT_LIMIT if limit is None else limit
            parts = []
            for paragraph in document.paragraphs:
                if remaining <= 0:
                    break
                text = paragraph.text
                if len(text) >= remaining:
                    parts.append(text[:remaining])
                    break
                parts.extend((text, "\n"))
                remaining -= len(text) + 1
            return "".join(parts)
        except Exception as e:
            logging.error("DOCX extraction failed (error_type=%s)", e.__class__.__name__)
            return ""

    def extract_text(self, file_path, max_pages=None):
        """Universal text extraction method."""
        file_ext = os.path.splitext(file_path)[1].lower()

        if file_ext == '.pdf':
            return self.extract_from_pdf(file_path, max_pages)
        elif file_ext in ('.docx', '.doc'):
            return self.extract_from_docx(file_path)
        elif file_ext == '.txt':
            try:
                with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                    return f.read()[:self.cfg.TXT_OUTPUT_LIMIT]
            except Exception as e:
                logging.error("Text extraction failed (error_type=%s)", e.__class__.__name__)
                return ""
        else:
            return ""
