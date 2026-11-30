"""Words in the displayed page's normalized, top-left coordinate system."""
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PageWord:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    confidence: float | None = None  # OCR confidence in [0, 1]; native words have no OCR score.

    @classmethod
    def in_frame(cls, text, box, frame, confidence=None):
        left, top, right, bottom = frame
        x0, y0, x1, y1 = box
        x0, x1 = max(left, x0), min(right, x1)
        y0, y1 = max(top, y0), min(bottom, y1)
        if not text.strip() or x0 >= x1 or y0 >= y1:
            return None
        return cls(text, (x0-left)/(right-left), (y0-top)/(bottom-top),
                   (x1-left)/(right-left), (y1-top)/(bottom-top), confidence)


@dataclass(frozen=True, slots=True)
class OCRPage:
    text: str
    words: tuple[PageWord, ...] = ()
