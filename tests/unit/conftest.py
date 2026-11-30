"""Unit-only isolation for optional/heavy document dependencies."""

import sys
from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def isolate_optional_modules(monkeypatch):
    for name in ("pdfplumber", "docx", "pandas", "pytesseract", "pdf2image", "PIL", "PIL.Image"):
        if name not in sys.modules:
            monkeypatch.setitem(sys.modules, name, MagicMock())
