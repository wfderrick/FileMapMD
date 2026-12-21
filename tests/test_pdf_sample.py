from contextlib import closing
from importlib.util import find_spec
import unittest

from pdf_sample import build_sample_pdf


@unittest.skipUnless(find_spec("pypdfium2"), "Optional PDF reader is not installed")
class PdfSampleTests(unittest.TestCase):
    def test_mixed_report_is_reproducible_and_requires_ocr_for_page_two(self):
        import pypdfium2 as pdfium

        sample = build_sample_pdf()
        self.assertEqual(sample, build_sample_pdf())
        self.assertNotIn(b"Kingfisher", sample)
        with pdfium.PdfDocument(sample) as document:
            self.assertEqual(len(document), 2)
            cover, report = document[0], document[1]
            text = cover.get_textpage().get_text_bounded()
            for term in ("Seawall", "620 Harbor Point Rd", "26-0168", "08-43-018",
                         "Mara Finch", "Fictional demo record"):
                self.assertIn(term, text)
            self.assertEqual(report.get_textpage().count_chars(), 0)
            image, = report.get_objects()
            self.assertIsInstance(image, pdfium.PdfImage)
            with closing(report.render(grayscale=True)) as bitmap:
                self.assertGreater(len(set(bitmap.buffer)), 2)


if __name__ == "__main__":
    unittest.main()
