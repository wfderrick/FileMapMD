"""Synthetic mixed PDF. No real files or installed OCR service are needed."""

import math
import sys
import unittest
from unittest.mock import Mock, patch

from pdf_extract import ExtractionError, _scale, _useful, extract


class PdfLimitsTests(unittest.TestCase):
    def test_rejects_paths_invalid_options_and_missing_pdfium(self):
        with patch.dict(sys.modules, {"pypdfium2": None}):
            for value in ("file.pdf", b"", None):
                with self.assertRaisesRegex(ExtractionError, "data"):
                    extract(value)
            for options in ({"max_pages": 0}, {"max_chars": -1}, {"mode": "unknown"}):
                with self.assertRaisesRegex(ExtractionError, "Invalid"):
                    extract(b"pdf", **options)
            with self.assertRaisesRegex(ExtractionError, "pypdfium2"):
                extract(b"pdf")

    def test_scale_for_plan_sheets_and_invalid_sizes(self):
        self.assertEqual(_scale(612, 792), 240 / 72)
        for w, h in ((2592, 1728), (72000, 200), (2700, 2700), (2, 800000)):
            factor = _scale(w, h)
            x, y = math.ceil(w * factor), math.ceil(h * factor)
            self.assertLessEqual(max(x, y), 4000)
            self.assertLessEqual(x * y, 10_000_000)
        for size in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                _scale(size, 612)

    def test_text_quality(self):
        self.assertTrue(_useful("Seawall survey"))
        self.assertFalse(_useful("Page 1"))
        self.assertFalse(_useful("\ufffd" * 100 + "noisy text"))


class PdfExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import pypdfium2
            from PIL import Image
        except (ImportError, OSError):
            raise unittest.SkipTest("Requires optional pypdfium2 and Pillow")
        from pdf_sample import build_sample_pdf
        cls.data = build_sample_pdf()

    def setUp(self):
        self.ocr = Mock()
        self.ocr.available.return_value = "Test OCR"
        self.ocr.recognize.return_value = " Kingfisher\r\ninspection\x00 "
        modules = patch.dict(sys.modules, {"ocr_engine": self.ocr})
        modules.start()
        self.addCleanup(modules.stop)

    def test_text_mode_and_page_limit_never_probe_ocr(self):
        result = extract(self.data, mode="text")
        first, second = result["pages"]
        self.assertEqual(first["method"], "text")
        self.assertIn("Seawall", first["text"])
        self.assertEqual(second, {"number": 2, "method": "blank", "text": ""})
        self.assertFalse(result["truncated"])
        limited = extract(self.data, max_pages=1)
        self.assertEqual(limited["pages"], [first])
        self.assertEqual(limited["total_pages"], 2)
        self.assertTrue(limited["truncated"])
        self.ocr.available.assert_not_called()

    def test_mixed_document_and_progress(self):
        seen = []
        result = extract(self.data, progress=lambda i, n: seen.append((i, n)))
        first, second = result["pages"]
        self.assertEqual(seen, [(1, 2), (2, 2)])
        self.assertEqual(first["method"], "text")
        self.assertEqual(second, {"number": 2, "method": "ocr", "text": "Kingfisher\ninspection"})
        self.assertEqual(result["warnings"], [])
        self.ocr.recognize.assert_called_once()
        self.assertEqual(self.ocr.recognize.call_args.args[0].mode, "L")

    def test_force_ocr_and_character_limit(self):
        result = extract(self.data, mode="ocr", max_chars=25)
        self.assertEqual([p["method"] for p in result["pages"]], ["ocr", "ocr"])
        self.assertEqual(result["pages"][1]["text"], "King")
        self.assertTrue(result["truncated"])
        self.assertEqual(self.ocr.recognize.call_count, 2)
        result = extract(self.data, max_chars=3)
        self.assertEqual(result["pages"], [{"number": 1, "method": "text", "text": "CIV"}])
        self.assertTrue(result["truncated"])

    def test_unavailable_or_failing_ocr_retains_native_text(self):
        self.ocr.available.return_value = ""
        unavailable = extract(self.data, mode="ocr")
        self.ocr.available.assert_called_once()
        self.ocr.recognize.assert_not_called()
        self.ocr.available.return_value = "Test OCR"
        self.ocr.recognize.side_effect = RuntimeError("sensitive details")
        failed = extract(self.data, mode="ocr")
        for result in (unavailable, failed):
            self.assertEqual([p["method"] for p in result["pages"]], ["text", "unread"])
            self.assertIn("Seawall", result["pages"][0]["text"])
            self.assertEqual(len(result["warnings"]), 1)
            self.assertNotIn("sensitive details", str(result))

    def test_blank_ocr_and_cancellation(self):
        self.ocr.recognize.return_value = ""
        result = extract(self.data, mode="ocr")
        self.assertEqual([p["method"] for p in result["pages"]], ["text", "blank"])
        with self.assertRaisesRegex(ExtractionError, "cancelled"):
            extract(self.data, cancelled=Mock(side_effect=[False, True]))
        self.assertEqual(self.ocr.recognize.call_count, 2)

    def test_broken_and_protected_documents(self):
        import pypdfium2 as pdfium
        with self.assertRaisesRegex(ExtractionError, "damaged"):
            extract(b"broken")
        locked = pdfium.PdfiumError("sensitive details", err_code=pdfium.raw.FPDF_ERR_PASSWORD)
        with patch.object(pdfium, "PdfDocument", side_effect=locked):
            with self.assertRaisesRegex(ExtractionError, "password") as caught:
                extract(self.data)
        self.assertNotIn("sensitive details", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
