"""Synthetic paths only. No access to source folders or databases."""
import unittest
from pathlib import PurePosixPath

from library import AppError
from recognition import recognize, validate_rules


class RecognitionTests(unittest.TestCase):
    def test_relative_paths_and_labeled_identifiers(self):
        path = r"Subdivision Red Oaks\BLK. b\Lot 014a-Section-3\21-0482_HLP Rev B.dwg"
        self.assertEqual(recognize(path), {
            "subdivision": "Red Oaks", "lot": "014A", "section": "3", "block": "B",
            "project_number": "21-0482", "category": "House location", "revision": "B",
            "family": "21 0482 hlp",
        })
        self.assertEqual(recognize(PurePosixPath(path.replace("\\", "/"))), recognize(path))
        hints = recognize("Subdivisions/Saint Mary's/Section IV/Lot 12/Lot #14.dwg")
        self.assertEqual((hints["subdivision"], hints["section"], hints["lot"]), ("Saint Mary's", "IV", "14"))
        self.assertEqual(recognize("Oak Hill Subdivision/plat.dwg")["subdivision"], "Oak Hill")

    def test_projects(self):
        for path, code in (("2024-123 Oak Ridge/sheet.dwg", "2024-123"),
                           ("26-0182_C-301_Water service plan.pdf", "26-0182"),
                           ("SIM-0001 Alder Grove/Survey/Raw/Survey Points.csv", "SIM-0001"),
                           ("Job No. 00172/21-0482.dwg", "00172"),
                           ("project #ce-001/plat.pdf", "CE-001"), ("Proj CE9386.pdf", "CE9386")):
            self.assertEqual(recognize(path)["project_number"], code, path)

    def test_unicode_names_and_ambiguous_labels(self):
        path = "Subdivision García Woods/SECT\u0130ON 4/Lot 7 Lot 8.dwg"
        hints = recognize(path)
        self.assertEqual(hints["subdivision"], "García Woods")
        self.assertFalse(hints["section"])
        self.assertFalse(hints["lot"])
        self.assertFalse(recognize("Lot 7-9.dwg")["lot"])
        self.assertEqual(recognize("Lot 7 - Lot 7.dwg")["lot"], "7")

    def test_no_inference_from_unrelated_numbers_or_word_fragments(self):
        for path in ("03-012345.pdf", "05-03-012345.pdf", "08-41-012.pdf", "01-777777.dwg",
                     "parcel 21-0482.pdf", "Tax ID 21-0482.pdf", "03/012345.pdf", "2024-12-31.pdf",
                     "01-02-2024.pdf", "11-2024.pdf", "20240410.dwg", "21-0482 Oak St.pdf",
                     "1842 Willow Creek Ln.pdf", "C-101.pdf", "21/0482.pdf", "X21-0482.dwg"):
            self.assertEqual(recognize(path)["project_number"], "", path)
        for path in ("lots/plot.pdf", "Subdivision Plat.pdf", "Lottery/Blockade/Secretary/Review.pdf",
                     "Lot grading plan.dwg", "Section view.dwg", "Lot/14.dwg", "Survey points.csv"):
            hints = recognize(path)
            for key in ("lot", "block", "section", "subdivision", "revision"):
                self.assertEqual(hints[key], "", (path, key))

    def test_specific_categories_and_fallback(self):
        for category, name in (
            ("Site plan", "C-101_Site layout plan.dwg"), ("House location", "HLP.pdf"),
            ("Boundary survey", "Boundary survey plat.dwg"), ("Subdivision plat", "Record Plat.pdf"),
            ("Grading plan", "LGP.dwg"), ("Utility plan", "Water service plan.pdf"),
            ("Stormwater", "SWM.dwg"), ("As-built", "As-built survey.dwg"),
            ("Permit", "Permits/issued.pdf"), ("Report", "Soils report.pdf"),
            ("Field data", "Survey control points.csv"), ("Field data", "observations.fbk"),
            ("Other", "platform sport review.pdf"),
        ):
            self.assertEqual(recognize(name)["category"], category, name)

    def test_revisions_group_by_normalized_stem(self):
        base = recognize("C-201 Lot 12 Grading.pdf")
        self.assertEqual(base["revision"], "")
        self.assertEqual(base["family"], "c 201 lot 12 grading")
        for suffix, value in (("Rev. a", "A"), ("revision-01", "01"), ("R03", "03"),
                              ("v2", "2"), ("Rev B2", "B2"), ("REV2a", "2A")):
            item = recognize(f"c_201_LOT-12_grading_{suffix}.dwg")
            self.assertEqual(item["revision"], value)
            self.assertEqual(item["family"], base["family"])
        self.assertNotEqual(recognize("C-201 Lot 13 Grading.pdf")["family"], base["family"])
        self.assertEqual(recognize("Rev B/plot review.pdf")["revision"], "")

    def test_layout_is_root_relative_and_requires_complete_prefix(self):
        rules = {"layout": r"Jobs\*\{subdivision}\{section}\{block}\{lot}"}
        hints = recognize("jobs/2025/Oak Ridge/II/B/002/Old/Lot 3.pdf", rules)
        self.assertEqual([hints[k] for k in ("subdivision", "section", "block", "lot")],
                         ["Oak Ridge", "II", "B", "002"])
        for name in ("Archive/Jobs/2025/Oak Ridge/II/B/002/a.pdf", "Jobs/2025/Oak Ridge/II/B/002.pdf"):
            self.assertFalse(recognize(name, rules)["subdivision"])
        code = recognize("Jobs/AB-105/Design/plot.dwg", {"layout": "Jobs/{project_number}/*"})
        self.assertEqual(code["project_number"], "AB-105")

    def test_custom_prefix_and_aliases(self):
        raw = {"project_prefix": " ce- ", "aliases": "sp=permit; hlp=house location\nGPS=Field data"}
        rules = validate_rules(raw)
        self.assertEqual(rules, {"layout": "", "project_prefix": "CE",
                                 "aliases": "SP=Permit,HLP=House location,GPS=Field data"})
        self.assertEqual(validate_rules(rules), rules)
        item = recognize("ce-003 Blue Haven/sp.pdf", raw)
        self.assertEqual((item["category"], item["project_number"]), ("Permit", "CE-003"))
        self.assertEqual(recognize("ce1234.dwg", raw)["project_number"], "CE1234")
        self.assertFalse(recognize("office1234.dwg", raw)["project_number"])
        self.assertEqual(recognize("SP.pdf")["category"], "Site plan")
        self.assertEqual(recognize("sport.pdf", raw)["category"], "Other")

    def test_invalid_or_ambiguous_rules(self):
        for rules in ([], {"bogus": "x"}, {"layout": False}, {"layout": "{unknown}"},
                      {"layout": "{lot}/../*"}, {"layout": "{lot}/{lot}"}, {"layout": "C:/{lot}"},
                      {"layout": "/*/{lot}"}, {"layout": "Job*/{lot}"}, {"layout": "**/{lot}"},
                      {"aliases": "SPD=Unknown"}, {"aliases": "SP=Permit,sp=Site plan"},
                      {"aliases": ".*=Site plan"}, {"project_prefix": "(a+)+"}):
            for action in (validate_rules, lambda config: recognize("a.dwg", config)):
                with self.assertRaises(AppError, msg=rules):
                    action(rules)


if __name__ == "__main__":
    unittest.main()
