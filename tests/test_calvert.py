"""Fictional responses only. Tests never request data from the Maryland portal."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import calvert
from library import AppError, Library


ROW = dict(zip(calvert.KEYS + calvert.ADDRESS,
               ("05", "02", "000001", "201 Fictional Rd", "Demo Town", "20000")))


def fake(rows):
    return patch("calvert.urlopen", return_value=BytesIO(json.dumps(rows).encode()))


class CalvertTests(unittest.TestCase):
    def test_preview_and_restricted_query(self):
        with TemporaryDirectory() as tmp, fake([ROW]) as get, redirect_stdout(StringIO()) as out:
            target = Path(tmp) / "uninitialized"
            self.assertEqual(calvert.main(["--account", "05-02-000001", "--data-dir", str(target)]), 0)
            self.assertFalse(target.exists())
            self.assertNotIn("Fictional", out.getvalue())
            query = parse_qs(urlsplit(get.call_args.args[0].full_url).query)
            self.assertEqual(query["$limit"], ["2"])
            self.assertIn("='000001'", query["$where"][0])
            self.assertNotIn("owner", query["$select"][0])

    def test_rejects_invalid_numbers_before_fetch(self):
        with fake([]) as get:
            for invalid in ("000001", "03-02-000001", "02-000001' or 1=1", "02-12"):
                with self.assertRaises(ValueError):
                    calvert.fetch(invalid)
            get.assert_not_called()

    def test_rejects_ambiguous_or_unrelated_records(self):
        for rows in ([], [ROW, ROW], [{**ROW, calvert.KEYS[0]: "06"}], [{}]):
            with fake(rows), self.assertRaises(AppError):
                calvert.fetch("02-000001")

    def test_preserves_existing_edits_and_separates_counties(self):
        with TemporaryDirectory() as tmp, fake([ROW]):
            db = Library(Path(tmp))
            record = calvert.fetch("02000001")
            db.create_property({"county": "Charles", "parcel_id": "02-000001"})
            self.assertTrue(calvert.add_if_new(db, record))
            candidate = db.search_properties({"q": "Fictional"})["items"][0]
            db.update_property(candidate["id"], {"county": "Calvert County", "address": "Corrected",
                                                 "parcel_id": "05 02 000001"})
            self.assertFalse(calvert.add_if_new(db, record))
            self.assertEqual(db.get_property(candidate["id"])["address"], "Corrected")
            self.assertEqual(db.stats()["properties"], 2)
