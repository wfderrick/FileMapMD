"""Offline Maryland directory tests. No real account data or network calls."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from library import AppError, Library
import maryland as md


class DirectoryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Library(Path(tmp.name))
        self.dir = md.Directory(self.db)
        self.addCleanup(self.dir.close)

    def populate(self):
        return md.sync(self.dir.path, sample=md._fictional())

    def test_searchable_even_without_a_company_property(self):
        self.assertEqual(self.dir.search({})["total"], 0)
        self.populate()
        for term in ("Heron Reach", "lot 16", "section 3", "99-000001", "0599000001", "Sample Harbor"):
            self.assertGreater(self.dir.search({"q": term})["total"], 0, term)
        self.assertEqual(self.db.stats()["properties"], 0)
        page = self.dir.search({"page": "2", "limit": "2"})
        self.assertEqual(page["total"], 4)
        self.assertEqual(len(page["items"]), 2)
        self.assertFalse(page["items"][-1]["address"])
        self.assertEqual(page["items"][-1]["acres"], "1.25")

    def test_labeled_lot_does_not_match_unrelated_numbers(self):
        rows = md._fictional()
        rows[0][md.FIELDS[12]] = "5A"
        rows[0][md.FIELDS[18]] = "LT 5A SEC 3"
        rows[1][md.FIELDS[12]] = ""
        rows[1][md.FIELDS[18]] = "LT 5 SEC 3"
        rows[2][md.FIELDS[18]] = "LT 14 SEC 5"
        md.sync(self.dir.path, sample=rows)
        result, = self.dir.search({"q": "Heron lot 5 sec 3"})["items"]
        self.assertEqual(result["parcel_id"], "99-000002")
        self.assertEqual(self.dir.search({"q": "LT 5"})["total"], 1)
        self.assertEqual(self.dir.search({"q": "Lot 5A"})["total"], 1)
        self.assertEqual(self.dir.search({"q": "Lot 5 section 5"})["total"], 0)

    def test_source_validation_coords_and_units(self):
        row = md._fictional()[0]
        self.assertEqual(md._acreage("0.3000", "A"), "0.3")
        self.assertEqual(md._acreage("43560", "S"), "1")
        self.assertEqual(md._acreage("0", "A"), "")
        self.assertEqual(md._acreage("123", "unknown"), "")
        self.assertEqual(md.normalize(row)["longitude"], "")
        with self.assertRaises(AppError):
            md.normalize({**row, md.KEYS[0]: "04"})
        with self.assertRaises(AppError):
            md.normalize({**row, md.ACCOUNT: "0599000002"})

    def test_failed_or_cancelled_refresh_does_not_publish(self):
        before = self.populate()
        row = md._fictional()[0]
        with self.assertRaises(AppError):
            md.sync(self.dir.path, sample=[row, row])
        with self.assertRaises(AppError):
            md.sync(self.dir.path, sample=[row], cancelled=lambda: True)
        with patch("maryland._source", side_effect=[(1, 20), (1, 21)]), patch("maryland._read", return_value=[row]):
            with self.assertRaisesRegex(AppError, "updated"):
                md.sync(self.dir.path)
        self.assertEqual(self.dir.status()["refreshed"], before["refreshed"])
        self.assertEqual(self.dir.search({})["total"], 4)

    def test_pagination_keeps_queries_public_and_previous_snapshot_visible(self):
        self.populate()
        requests = []
        rows = md._fictional()[:3]

        def read(params):
            requests.append(params)
            self.assertEqual(self.dir.search({})["total"], 4)
            return rows[:2] if len(requests) == 1 else rows[2:]

        with patch("maryland._source", return_value=(3, 21)), patch("maryland._read", read), patch("maryland.BATCH", 2):
            md.sync(self.dir.path)
        self.assertEqual(self.dir.status()["total"], 3)
        self.assertEqual(requests[1]["$where"], md.COUNTY + " AND " + md.ACCOUNT + ">'0599000002'")
        self.assertNotIn("owner", requests[0]["$select"])
        self.assertNotIn("Heron", str(requests))

    def test_duplicate_protection_and_staff_edits(self):
        snapshot = self.populate()
        pan = "99-000001"
        meta = dict(account=pan, refreshed=snapshot["refreshed"], subdivision="Review Estate")
        with self.assertRaises(AppError):
            self.dir.adopt({**meta, "refreshed": "old"})
        self.db.create_property({"parcel_id": pan, "county": "Charles"})

        def save(_):
            try:
                return self.dir.adopt(meta)["id"]
            except AppError as exc:
                self.assertEqual(exc.status, 409)
                return None

        with ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(save, range(2)))
        self.assertEqual(ids.count(None), 1)
        pid = next(i for i in ids if i)
        self.db.update_property(pid, {"parcel_id": "05 99.000001", "address": "Corrected"})
        for i in range(2):
            self.db.add_document(BytesIO(bytes([i])), 1, "report.pdf",
                                 {"property_id": pid, "project_number": "P11"})
        self.populate()
        record, = self.dir.search({"account": pan})["items"]
        company, = record["company"]
        self.assertEqual((company["documents"], company["projects"]), (2, 1))
        self.assertEqual(company["address"], "Corrected")
        self.assertEqual(self.db.get_property(pid)["subdivision"], "Review Estate")
        self.assertEqual(self.db.get_property(pid)["tax_map"], "0021")
        self.assertEqual(self.db.get_property(pid)["grid"], "0014")
        self.assertEqual(self.db.get_property(pid)["parcel_no"], "0101")
        self.assertEqual(md.account_for(self.db.get_property(pid)), pan)
        self.assertEqual(self.db.stats()["properties"], 2)

    def test_refresh_cli_accepts_county_slug(self):
        parser_src = Path(md.__file__).read_text(encoding="utf-8")
        self.assertIn('--county', parser_src)
        self.assertIn('choices=sorted(COUNTIES)', parser_src)
        self.assertEqual(md.COUNTIES["frederick"]["file"], "frederick-directory.sqlite3")

    def test_no_live_refresh_in_demo(self):
        sample = md.Directory(self.db, demo=True)
        with patch("maryland._read") as read, self.assertRaises(AppError):
            sample.start()
        read.assert_not_called()

