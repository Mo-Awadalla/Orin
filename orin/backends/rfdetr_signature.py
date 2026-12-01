"""RF-DETR visual signature detection backend."""
import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Detection:
    """One visual signature proposal in rendered-page pixels."""

    confidence: float
    bbox: tuple[float, float, float, float]


class SignatureDetectorBackend(ABC):
    """Pluggable visual signature detector interface."""

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this backend is ready."""
        ...

    @abstractmethod
    def detect(self, images: Mapping[int, object]) -> dict[int, tuple[Detection, ...]]:
        """Run inference on rendered PIL Images keyed by one-based source page.

        Returns only the pages that were inspected. An empty tuple means the page
        was inspected and nothing above the threshold was found. A page absent from
        the result was not searched.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable backend name."""
        ...


class RFDETRSignatureBackend(SignatureDetectorBackend):
    """Signature detector backed by a fine-tuned RF-DETR model.

    Loads the model eagerly at instantiation so per-document inference
    has zero startup latency.
    """

    def __init__(self, model_path: str, detection_threshold: float = 0.35):
        self._threshold = detection_threshold
        self._model = None
        self._load(model_path)

    def _load(self, model_path: str) -> None:
        if not os.path.exists(model_path):
            logging.error("RF-DETR model checkpoint not found")
            return
        try:
            from rfdetr import from_checkpoint
            # rfdetr manages device placement internally via ModelContext;
            # do not call .to() or .eval() on the returned object.
            self._model = from_checkpoint(str(model_path))
            logging.info("RF-DETR signature detector loaded")
        except Exception as exc:
            logging.error(f"RF-DETR model load failed: {exc}")

    def is_available(self) -> bool:
        return self._model is not None

    @property
    def name(self) -> str:
        return "rfdetr"

    def detect(self, images: Mapping[int, object]) -> dict[int, tuple[Detection, ...]]:
        """Detect handwritten signatures on rendered pages keyed by one-based source page."""
        if not self.is_available():
            return {}

        inspected = {}
        for page, image in images.items():
            try:
                dets = self._model.predict(image, threshold=self._threshold, include_source_image=False)
                if dets is None:
                    raise ValueError("model returned no prediction")
                inspected[page] = tuple(
                    Detection(round(float(confidence), 4), tuple(round(float(v), 2) for v in box))
                    for box, confidence in zip(dets.xyxy, dets.confidence, strict=True)
                )
            except Exception as exc:
                logging.warning(f"RF-DETR inference failed on page {page}: {exc}")
        return inspected
