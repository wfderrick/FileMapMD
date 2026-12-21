from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from folder_import import FolderImport
from library import AppError, Library


class FolderImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.db = Library(base / "data")
        self.importer = FolderImport(self.db)
        self.folder = base / "Project 17"
        self.plan = self.folder / "Survey" / "Site plan.dwg"
        self.plan.parent.mkdir(parents=True)
        self.plan.write_bytes(b"drawing")
        chooser = patch("folder_import.choose_folder", return_value=self.folder)
        self.pick = chooser.start()
        self.addCleanup(chooser.stop)

    def test_preview_apply_and_rescan(self):
        (self.folder / "~$budget.xlsx").touch()
        (self.folder / "unknown.custom").touch()
        prop = self.db.create_property({"parcel_id": "17"})
        preview = self.importer.preview()
        token = preview.pop("token")
        self.assertEqual(preview, {
            "folder": str(self.folder), "eligible": 1, "skipped": 1, "other": 1, "errors": 0,
            "created": 0, "updated": 0, "unchanged": 0,
            "sample": [str(self.plan.relative_to(self.folder))],
        })
        self.assertEqual(self.db.stats()["documents"], 0)
        report = self.importer.apply(token, prop["id"])
        self.assertEqual(report, {**preview, "created": 1})
        self.assertEqual(self.db.get_property(prop["id"])["document_count"], 1)
        self.assertEqual(self.importer.apply(self.importer.preview()["token"], None)["unchanged"], 1)
        self.plan.write_bytes(b"revised drawing")
        self.assertEqual(self.importer.apply(self.importer.preview()["token"], None)["updated"], 1)
        self.assertEqual(self.db.stats()["documents"], 1)

    def test_only_latest_preview_is_valid_and_only_once(self):
        old = self.importer.preview()["token"]
        token = self.importer.preview()["token"]
        for invalid in (old, str(self.folder), None, "☃"):
            with self.assertRaises(AppError):
                self.importer.apply(invalid, None)
        self.importer.apply(token, None)
        with self.assertRaises(AppError):
            self.importer.apply(token, None)
        token = self.importer.preview()["token"]
        self.pick.return_value = None
        self.assertEqual(self.importer.preview(), {"cancelled": True})
        with self.assertRaises(AppError):
            self.importer.apply(token, None)

    def test_invalid_folders_and_property(self):
        for invalid in (self.db.data_dir, self.db.files, self.plan, self.folder / "missing"):
            self.pick.return_value = invalid
            with self.assertRaises(AppError):
                self.importer.preview()
        self.pick.return_value = self.folder
        with self.assertRaises(AppError):
            self.importer.apply(self.importer.preview()["token"], 9999)
        token = self.importer.preview()["token"]
        with patch("folder_import.is_link", return_value=True), self.assertRaises(AppError):
            self.importer.apply(token, None)
        self.assertEqual(self.db.stats()["documents"], 0)

    def test_busy_chooser_rejects_overlapping_requests(self):
        def while_busy():
            for action in (self.importer.preview, lambda: self.importer.apply("token", None)):
                with self.assertRaises(AppError) as caught:
                    action()
                self.assertEqual(caught.exception.status, 409)
            return None

        self.pick.side_effect = while_busy
        self.assertEqual(self.importer.preview(), {"cancelled": True})

    def test_bounded_transactions_and_samples(self):
        for i in range(100):
            (self.folder / f"{i}.pdf").touch()
        with patch.object(self.db, "catalog_batch", wraps=self.db.catalog_batch) as batch:
            preview = self.importer.preview()
            self.assertEqual(len(preview["sample"]), 5)
            self.assertEqual(batch.call_count, 0)
            report = self.importer.apply(preview["token"], None)
            self.assertEqual(batch.call_count, 2)
            self.assertEqual(report["created"], 101)
            self.assertEqual(len(report["sample"]), 5)


if __name__ == "__main__":
    unittest.main()
