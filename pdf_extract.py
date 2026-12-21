"""Read PDF bytes in a single worker, with optional local OCR per page."""

from contextlib import closing
from functools import cache
import math


class ExtractionError(Exception):
    """Safe to show without revealing file or document details."""


def _clean(text):
    return text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _useful(text):
    # A page number or a handful of stray glyphs can overlay an entire scan.
    letters = sum(char.isalnum() for char in text)
    return letters >= 8 and letters * 5 >= len(text)


def _native(page, remaining):
    with closing(page.get_textpage()) as layer:
        # Bound the Python buffer even for a very dense plan. Allow headroom
        # for PDFium line endings and whitespace before enforcing the budget.
        limit = max(4096, 2 * remaining)
        if layer.count_chars() > limit:
            return _clean(layer.get_text_range(count=limit)), True
        return _clean(layer.get_text_bounded()), False


def _scale(width, height):
    if not all(math.isfinite(d) and d > 0 for d in (width, height)):
        raise ValueError("Invalid page dimensions.")
    # 240 dpi, with rounding room for PDFium's ceiling to whole pixels.
    # Neither side can exceed 4,000 pixels or the area 10 megapixels.
    return min(240 / 72, 3999 / max(width, height), math.sqrt(9_990_000 / (width * height)))


def _read_page(page, mode, remaining, get_engine, warnings):
    try:
        native, clipped = _native(page, remaining)
        fallback = ("text" if native else "blank", native, clipped)
    except Exception:
        warnings.add("Some PDF text layers could not be read.")
        native = ""
        fallback = ("unread", "", False)
    if mode == "text" or (mode == "auto" and _useful(native)):
        return fallback

    try:
        engine = get_engine()
        if engine is None:
            warnings.add("Local OCR is unavailable.")
        else:
            with closing(page.render(scale=_scale(*page.get_size()), grayscale=True,
                                     limit_image_cache=True)) as bitmap:
                # PIL shares the PDFium buffer until the image is closed.
                with closing(bitmap.to_pil()) as image:
                    text = _clean(engine.recognize(image))
            if text:
                return "ocr", text, False
            if not native:
                return "blank", "", False
            warnings.add("OCR returned no text on some pages. PDF text was retained.")
    except ImportError:
        warnings.add("Local OCR or image support is unavailable.")
    except Exception:
        warnings.add("OCR failed on one or more pages.")
    return fallback if native else ("unread", "", False)


def extract(data: bytes, *, mode="auto", max_pages=100, max_chars=120000,
            progress=None, cancelled=None) -> dict:
    """Return ordered page records, document length, truncation and warnings.

    progress(number, total_pages) runs before each page. A truthy cancelled()
    stops the job. "blank" means no text was found using the selected method.
    """
    if not isinstance(data, bytes) or not data:
        raise ExtractionError("PDF data is missing or invalid.")
    if mode not in ("text", "auto", "ocr"):
        raise ExtractionError("Invalid extraction mode.")
    if any(type(n) is not int or n <= 0 for n in (max_pages, max_chars)):
        raise ExtractionError("Invalid PDF extraction limits.")
    try:
        import pypdfium2 as pdfium
    except (ImportError, OSError):
        raise ExtractionError("PDF support is unavailable. Install pypdfium2.") from None
    try:
        document = pdfium.PdfDocument(data)
    except Exception as error:
        if getattr(error, "err_code", None) in (pdfium.raw.FPDF_ERR_PASSWORD,
                                                pdfium.raw.FPDF_ERR_SECURITY):
            raise ExtractionError("This PDF is password-protected or encrypted.") from None
        raise ExtractionError("The PDF is damaged or unsupported.") from None

    @cache
    def get_engine():
        # Avoid probing local executables for native-only documents.
        try:
            import ocr_engine
            return ocr_engine if ocr_engine.available() else None
        except (ImportError, OSError):
            return None

    pages, warnings = [], set()
    remaining = max_chars
    truncated = False
    with closing(document):
        total = len(document)
        for number in range(1, min(max_pages, total) + 1):
            if cancelled and cancelled():
                raise ExtractionError("PDF extraction cancelled.")
            if progress:
                progress(number, total)
            try:
                with closing(document[number - 1]) as page:
                    method, text, clipped = _read_page(page, mode, remaining, get_engine, warnings)
            except Exception:
                warnings.add("One or more PDF pages could not be opened.")
                method, text, clipped = "unread", "", False
            truncated |= clipped or len(text) > remaining
            text = text[:remaining]
            pages.append({"number": number, "method": method, "text": text})
            remaining -= len(text)
            if not remaining:
                break
    return {"pages": pages, "total_pages": total,
            "truncated": truncated or len(pages) < total, "warnings": sorted(warnings)}
