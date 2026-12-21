"""Exercise the folder importer against isolated, disposable project trees."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import catalog_folder


class CatalogFolderTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, SITEFILE_POSTGRES_DSN="")
        env.start()
        self.addCleanup(env.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Job 927"
        self.data = self.root.parent / "data"
        self.drawing = self.root / "Survey" / "House location.DWG"
        self.drawing.parent.mkdir(parents=True)
        self.drawing.write_bytes(b"test drawing")

    def invoke(self, *flags):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = catalog_folder.main([str(self.root), "--data-dir", str(self.data), *flags])
        return code, out.getvalue(), err.getvalue()

    def test_default_preview_never_initializes_library(self):
        (self.root / "points.custom").write_bytes(b"points")
        with patch.object(catalog_folder, "Library") as constructor:
            code, output, errors = self.invoke()
            constructor.assert_not_called()
        self.assertEqual(code, 0, errors)
        self.assertIn("1 eligible", output)
        self.assertIn(self.drawing.name, output)
        self.assertNotIn("points.custom", output)
        self.assertIn("--all-files", output)
        self.assertFalse(self.data.exists())

    def test_even_all_files_skips_locks_noise_and_app_storage(self):
        self.data = self.root / "App Data"
        for folder in [self.data, self.root / ".git", self.root / "node_modules"]:
            folder.mkdir()
            (folder / "ignore.pdf").write_bytes(b"noise")
        for name in ["~$budget.xlsx", "Job.dwl2", "Desktop.ini", "cache.TMP", "points.custom"]:
            (self.root / name).write_bytes(b"noise")
        code, output, errors = self.invoke("--all-files")
        self.assertEqual(code, 0, errors)
        self.assertIn("2 eligible", output)
        self.assertIn("points.custom", output)
        self.assertIn(self.drawing.name, output)

    def test_rejects_scanning_inside_library(self):
        self.data = self.root.parent
        with self.assertRaises(SystemExit) as caught:
            self.invoke("--apply")
        self.assertEqual(caught.exception.code, 2)

    def test_skips_linked_paths(self):
        # Simulate OS metadata so the test also runs on restricted Windows accounts.
        links = [SimpleNamespace(st_mode=stat.S_IFLNK)]
        if os.name == "nt":
            links.append(SimpleNamespace(st_mode=stat.S_IFDIR,
                                         st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT))
        for link in links:
            entry = SimpleNamespace(name="Alias", path=self.root / "Alias",
                                    stat=lambda follow_symlinks: link)
            with patch.object(os, "scandir", return_value=nullcontext([entry])):
                code, output, errors = self.invoke("--all-files")
            self.assertEqual(code, 0, errors)
            self.assertIn("0 eligible", output)
            self.assertIn("1 skipped", output)

    def test_creation_rescan_and_external_change(self):
        db = catalog_folder.Library(self.data)
        prop = db.create_property({"address": "123 Example Rd", "city": "Test City",
                                   "state": "VA", "parcel_id": "TEST-123"})
        code, output, errors = self.invoke("--apply", "--property-id", str(prop["id"]))
        self.assertEqual(code, 0, errors)
        self.assertIn("1 created", output)
        self.assertEqual(self.drawing.read_bytes(), b"test drawing")
        code, output, errors = self.invoke("--apply")
        self.assertEqual(code, 0, errors)
        self.assertIn("1 unchanged", output)
        self.drawing.write_bytes(b"updated drawing")
        code, output, errors = self.invoke("--apply")
        self.assertEqual(code, 0, errors)
        self.assertIn("1 updated", output)
        self.assertEqual(self.drawing.read_bytes(), b"updated drawing")

    def test_unknown_property_aborts_before_linking(self):
        code, _, errors = self.invoke("--apply", "--property-id", "9999")
        self.assertEqual(code, 1)
        self.assertIn("Catalog stopped", errors)
        code, output, errors = self.invoke("--apply")
        self.assertEqual(code, 0, errors)
        self.assertIn("1 created", output)

    def test_failed_file_does_not_prevent_other_links(self):
        (self.root / "plat.pdf").write_bytes(b"plat")
        with patch.object(catalog_folder, "Library") as constructor:
            db = constructor.return_value
            db.catalog_batch.return_value = nullcontext(db.catalog_reference)
            db.catalog_reference.side_effect = [PermissionError("busy"), "created"]
            code, output, errors = self.invoke("--apply", "--property-id", "12")
            db.get_property.assert_called_once_with(12)
            db.catalog_reference.assert_any_call(self.drawing, 12)
        self.assertEqual(code, 1)
        self.assertIn("busy", errors)
        self.assertIn("1 created", output)


if __name__ == "__main__":
    unittest.main()
