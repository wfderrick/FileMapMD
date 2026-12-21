"""Fictional drawing workflows. Never start CAD software on the test host."""
import json
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cad_tools as cad
import demo
from indexer import Indexer
from library import AppError, Library


def extracted():
    return json.dumps({"version": "AC1032", "units": "Feet", "layers": ["Roads"],
        "properties": {"Title": "Osprey"}, "attributes": [{"tag": "SHEET", "value": "C-402", "block": "Title"}],
        "text": ["Review only"], "references": [{"kind": "Xref", "name": "Survey", "path": "Survey_Base.dwg"},
            {"kind": "Image", "name": "External", "path": r"\\unknown\share\photo.jpg"}],
        "colors": [], "segments": [], "png": None, "entities": 1, "limited": False}).encode()


class DrawingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = Library(self.root / "catalog")

    def upload(self, name="report.dwg"):
        d = self.db.add_document(BytesIO(b"fake"), 4, name, {})
        return dict(document_id=d["id"], version_id=d["version_id"])

    def source(self):
        folder = self.root / "Work"
        folder.mkdir()
        self.file = folder / "Site Plan Rev A.dwg"
        self.file.write_bytes(b"fake")
        self.ref = folder / "Survey_Base.dwg"
        self.ref.write_bytes(b"other")
        self.worker = Indexer(self.db)
        self.addCleanup(self.worker.stop)
        self.sid = self.worker.register(folder, {})["id"]
        self.assertTrue(self.worker.run_once())
        d, = self.db.search_documents({"q": "site", "drawings": "1"})["items"]
        return dict(document_id=d["id"], version_id=d["version_id"])

    def rescan(self):
        self.worker.command(self.sid, "scan")
        self.assertTrue(self.worker.run_once())

    @patch("cad_tools._run", return_value=extracted())
    def test_opt_in_and_search_survives_metadata_but_not_revision(self, reader):
        meta = self.upload()
        doc = meta["document_id"]
        self.assertIsNone(cad.detail(self.db, doc)["report"])
        reader.assert_not_called()
        cad.inspect(self.db, meta)
        self.db.update_document(doc, {"title": "Willow"})
        self.assertEqual(self.db.search_documents({"q":"willow osprey C402 Roads"})["total"], 1)
        self.db.add_revision(doc, BytesIO(b"new"), 3, "latest.dwg", "C")
        self.assertIsNone(cad.detail(self.db, doc)["report"])
        self.assertEqual(self.db.search_documents({"q":"osprey"})["total"], 0)
        with self.assertRaises(AppError):
            cad.inspect(self.db, meta)

    @patch("cad_tools._run", return_value=extracted())
    def test_relative_xref_missing_recovered_and_stale_report(self, _):
        meta = self.source()
        report = cad.inspect(self.db, meta)["report"]
        self.assertEqual([r["state"] for r in report["references"]], ["cataloged", "unverified"])
        self.ref.unlink()
        self.rescan()
        refs = cad.detail(self.db, meta["document_id"])["report"]["references"]
        self.assertEqual(refs[0]["state"], "missing")
        self.ref.write_bytes(b"recovered")
        self.rescan()
        refs = cad.detail(self.db, meta["document_id"])["report"]["references"]
        self.assertEqual(refs[0]["state"], "cataloged")
        self.file.write_bytes(b"different")
        with self.assertRaises(AppError):
            cad.original(self.db, meta)
        self.rescan()
        self.assertIsNone(cad.detail(self.db, meta["document_id"])["report"])
        self.assertFalse(self.db.search_documents({"q":"Osprey"})["items"])
        cad.inspect(self.db, meta)
        self.file.unlink()
        self.rescan()
        self.assertIsNone(cad.detail(self.db, meta["document_id"])["report"])

    @patch("cad_tools.subprocess.Popen")
    def test_open_only_validated_link_current_version_and_enabled_source(self, popen):
        with self.assertRaises(AppError):
            cad.launch(self.db, self.upload())
        with self.assertRaises(AppError):
            cad.launch(self.db, {"path": "unapproved.dwg"})
        meta = self.source()
        exe = self.root / "AutoCAD 2025" / "acad.exe"
        with patch("cad_tools.civil_exe", return_value=exe):
            self.assertTrue(cad.launch(self.db, {**meta,"path":"/other.dwg"})["started"])
            args, = popen.call_args.args
            self.assertEqual(args, [str(exe), "/product", "C3D", str(self.file)])
            self.assertFalse(popen.call_args.kwargs["shell"])
            self.worker.command(self.sid, "disable")
            with self.assertRaises(AppError):
                cad.launch(self.db, meta)
            self.assertEqual(self.db.search_documents({"drawings":"1","storage":"link"})["total"],0)
        popen.assert_called_once()

    def test_filters_and_revisions(self):
        self.upload("data.dgn")
        self.assertEqual(self.db.search_documents({"drawings":"1"})["total"],0)
        meta = self.source()
        (self.file.parent / "Site Plan Rev B.dwg").write_bytes(b"latest")
        self.rescan()
        related, = cad.detail(self.db, meta["document_id"])["related"]
        self.assertTrue(related["later"])
        self.assertTrue(cad._later("9","10"))
        self.assertFalse(cad._later("A","10"))

    def test_rejects_source_changing_during_inspection(self):
        meta = self.source()
        def change(*args):
            self.file.write_bytes(b"unexpected change")
            return extracted()
        with patch("cad_tools._run", side_effect=change), self.assertRaises(AppError):
            cad.inspect(self.db, meta)
        self.assertIsNone(cad.detail(self.db,meta["document_id"])["report"])

    @unittest.skipUnless(cad.READER.is_file(), "Build the optional drawing reader")
    def test_actual_dwg_dxf_and_invalid(self):
        self.db.create_property({"address":"10 Fictional Street"})
        doc = cad.sample(self.db)["document_id"]
        report = cad.detail(self.db, doc)["report"]
        self.assertTrue(report["png"].startswith("iVBOR"))
        self.assertEqual(report["references"][0]["kind"], "Xref")
        self.assertIn("C-402", [a["value"] for a in report["attributes"]])
        self.assertEqual(self.db.search_documents({"q":"Heron C402"})["total"],1)
        drawing = demo._dxf(demo._geometry(0, "Site plan"), "Demo", "26-1234", "Concept")
        item = self.db.add_document(BytesIO(drawing),len(drawing),"sample.dxf",{})
        meta = dict(document_id=item["id"],version_id=item["version_id"])
        self.assertGreater(len(cad.inspect(self.db, meta)["report"]["segments"]), 5)
        self.assertEqual(self.db.search_documents({"q":"concept"})["total"],1)
        cad.forget(self.db,meta)
        self.assertEqual(self.db.search_documents({"q":"concept"})["total"],0)
        with self.assertRaises(AppError):
            cad.inspect(self.db,self.upload("damaged.dwg"))

