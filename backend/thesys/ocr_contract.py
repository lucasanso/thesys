"""Limits shared by the PDF extractor and the local OCR service."""

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_PIXELS = 6_250_000
MAX_OCR_TEXT = 160_000
MIN_OCR_CONFIDENCE = 0.65
ROCM_OCR_FAILED = 75
