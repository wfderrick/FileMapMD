"""Offline adapter tests. No fixture documents, OCR downloads or temp images."""

from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import ocr_engine as ocr

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None


@unittest.skipIf(Image is None, "Run in the PDF worker environment with Pillow")
class LocalOCRTests(unittest.TestCase):
    def setUp(self):
        ocr._provider.cache_clear()
        self.addCleanup(ocr._provider.cache_clear)

    @patch.object(ocr, "_windows_reader", side_effect=ImportError("private details"))
    @patch.object(ocr, "_find_tesseract", return_value=None)
    def test_absent_providers_are_safe_and_cached(self, find, windows):
        self.assertEqual(ocr.available(), "")
        with self.assertRaises(ocr.OCRUnavailable) as error:
            ocr.recognize(Image.new("L", (32, 32)))
        self.assertNotIn("private", str(error.exception))
        find.assert_called_once()

    @patch.object(ocr.subprocess, "run")
    def test_configured_tesseract_uses_english_and_png_pipes(self, run):
        path = str(Path.cwd() / "Program Files" / "tesseract.exe")
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"Languages:\r\neng\r\nosd\r\n"),
            subprocess.CompletedProcess([], 0, b"Page 42\n\x0c"),
        ]
        with patch.dict(os.environ, SITEFILE_TESSERACT=path):
            self.assertEqual(ocr.available(), "Tesseract")
            self.assertEqual(ocr.recognize(Image.new("RGB", (67, 91), "white")), "Page 42")
        probe, page = run.call_args_list
        self.assertEqual(probe.args[0], [path, "--list-langs"])
        self.assertEqual(page.args[0], [path, "stdin", "stdout", "-l", "eng"])
        self.assertFalse(page.kwargs["shell"])
        self.assertGreater(page.kwargs["timeout"], 0)
        self.assertEqual(page.kwargs["env"]["OMP_THREAD_LIMIT"], "1")
        with Image.open(BytesIO(page.kwargs["input"])) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (67, 91))

    @patch.object(ocr.subprocess, "run")
    def test_relative_config_is_ignored_and_missing_english_is_detected(self, run):
        path = str(Path.cwd() / "tesseract.exe")
        run.return_value = subprocess.CompletedProcess([], 0, b"deu\nosd\n")
        with patch.dict(os.environ, SITEFILE_TESSERACT="relative.exe"), \
                patch.object(ocr.shutil, "which", return_value=path):
            self.assertIsNone(ocr._find_tesseract())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], [path, "--list-langs"])

    @patch.object(ocr, "_provider", return_value=("Tesseract", "private.exe"))
    def test_native_errors_are_redacted(self, provider):
        for problem in (subprocess.TimeoutExpired("private.exe", 1), OSError("private.exe"),
                        subprocess.CompletedProcess([], 1, b"", b"private.exe")):
            with self.subTest(problem=problem), patch.object(ocr, "_tesseract", side_effect=[problem]):
                with self.assertRaises(ocr.OCRError) as error:
                    ocr.recognize(Image.new("L", (32, 32)))
                self.assertNotIn("private", str(error.exception))

    @unittest.skipUnless(sys.platform == "win32", "Windows OCR integration")
    @patch.object(ocr, "_find_tesseract", return_value=None)
    def test_windows_ocr_reads_generated_page_and_handles_blank(self, find):
        if not ocr.available():
            self.skipTest("Windows OCR or the English language pack is not installed")
        self.assertEqual(ocr.available(), "Windows OCR")
        image = Image.new("L", (1413, 370), 255)
        self.assertEqual(ocr.recognize(image), "")
        font = ImageFont.truetype("arial.ttf", 64)
        ImageDraw.Draw(image).multiline_text(
            (50, 50), "Sitefile Project 6789\nReceipt 123 Main Street", font=font, fill=0, spacing=30
        )
        text = ocr.recognize(image)
        self.assertIn("6789", text)
        self.assertIn("Main Street", text)
        self.assertIn("\n", text)


if __name__ == "__main__":
    unittest.main()
