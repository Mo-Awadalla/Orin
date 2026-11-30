"""Tests for pilot-readiness foundation behavior."""

from orin.backends.nvidia import NvidiaOCRBackend


def test_nvidia_backend_is_not_available_until_implemented(monkeypatch):
    from orin.config import Config

    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test")
    Config._instance = None
    backend = NvidiaOCRBackend()
    assert backend.is_available() is False
    assert backend.pdf_to_text("dummy.pdf") == ""
