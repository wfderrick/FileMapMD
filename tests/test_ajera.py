"""Ajera job-sheet import, billing-address safety, and folder inheritance."""
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote
from unittest.mock import patch

from ajera import (
    apply_mapping, decide_folder, detect_mapping, folder_queue, import_rows,
    job_key, parse_table, preview_upload,
)
from app import Server
from indexer import Indexer
from library import AppError, Library


AJERA_CSV = """Project Number,Project Name,Client Name,Project Manager Name,Status,Project Address,Project City,Project State,Project Zip,County,Client Address (concatenated),Tax Account,Tax Map,Lot
26-0182,Willow Creek,Pinewick Homes,A. Rivera,Active,1842 Willow Creek Ln,Briar Glen,VA,23041,Summit,100 Developer Plaza Suite 4,08-41-012,25,14
26-0199,Office Fitout,Harbor Point Shops,B. Chen,Active,,,,,,100 Developer Plaza Suite 4,,,
"""

BILLING_ONLY_CSV = """Job Number,Description,Client,Billing Address,City,State,Zip
26-0201,Retail Pad,Harbor Point Shops,100 Developer Plaza,Cedar Vale,VA,23126
"""


def _xlsx_bytes(rows):
    shared = []
    index = {}
    def sid(value):
        if value not in index:
            index[value] = len(shared)
            shared.append(value)
        return index[value]
    sheet_rows = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(row):
            col = chr(65 + c)
            cells.append(f'<c r="{col}{r}" t="s"><v>{sid(value)}</v></c>')
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    shared_xml = (
        f'<sst xmlns="{ns}" count="{len(shared)}" uniqueCount="{len(shared)}">'
        + "".join(f"<si><t>{value}</t></si>" for value in shared)
        + "</sst>"
    )
    sheet_xml = f'<worksheet xmlns="{ns}"><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types></Types>")
        archive.writestr("xl/sharedStrings.xml", shared_xml)
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buffer.getvalue()


class AjeraImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.db = Library(self.home / "data")
        self.worker = Indexer(self.db)
        self.addCleanup(self.worker.stop)

    def test_detects_common_ajera_columns_and_keeps_billing_separate(self):
        headers, rows = parse_table(AJERA_CSV.encode(), "jobs.csv")
        mapping = detect_mapping(headers)
        self.assertEqual(headers[mapping["job_number"]], "Project Number")
        self.assertEqual(headers[mapping["project_name"]], "Project Name")
        self.assertEqual(headers[mapping["client"]], "Client Name")
        self.assertEqual(headers[mapping["site_address"]], "Project Address")
        self.assertEqual(headers[mapping["billing_address"]], "Client Address (concatenated)")
        self.assertEqual(headers[mapping["parcel_id"]], "Tax Account")
        self.assertNotEqual(mapping["site_address"], mapping["billing_address"])
        self.assertEqual(len(rows), 2)

    def test_custom_mapping_and_xlsx(self):
        raw = "Job ID,Title,Site Street,Invoice Address\nCE-44,Barn,12 Oak Rd,9 Billing Ave\n"
        headers, rows = parse_table(raw.encode(), "custom.csv")
        mapping = {"job_number": 0, "project_name": 1, "site_address": 2, "billing_address": 3}
        _, jobs, skipped = apply_mapping(headers, rows, mapping)
        self.assertEqual(skipped, 0)
        self.assertEqual(jobs[0]["job_number"], "CE-44")
        self.assertEqual(jobs[0]["site_address"], "12 Oak Rd")
        self.assertEqual(jobs[0]["billing_address"], "9 Billing Ave")
        xlsx = _xlsx_bytes([
            ["Project", "Project Name", "Project Address", "Client Address"],
            ["26-0300", "Barn", "12 Oak Rd", "9 Billing Ave"],
        ])
        headers, rows = parse_table(xlsx, "jobs.xlsx")
        mapping = detect_mapping(headers)
        self.assertEqual(headers[mapping["job_number"]], "Project")
        self.assertEqual(rows[0][mapping["site_address"]], "12 Oak Rd")

    def test_billing_address_never_creates_or_matches_a_property(self):
        office = self.db.create_property({"address": "100 Developer Plaza Suite 4", "city": "Cedar Vale"})["id"]
        headers, rows = parse_table(AJERA_CSV.encode(), "jobs.csv")
        result = import_rows(self.db, headers, rows, detect_mapping(headers))
        self.assertEqual(result["created"], 2)
        with self.db.connection() as conn:
            stored = {row["job_number"]: dict(row) for row in conn.execute("SELECT * FROM ajera_jobs")}
        willow = stored["26-0182"]
        billing = stored["26-0199"]
        self.assertEqual(willow["billing_address"], "100 Developer Plaza Suite 4")
        self.assertNotEqual(willow["property_id"], office)
        self.assertTrue(willow["property_id"])
        self.assertIn(willow["match_basis"], {"parcel", "site_address", "created", "plat"})
        self.assertIsNone(billing["property_id"])
        self.assertEqual(billing["match_basis"], "billing_clue")
        self.assertEqual(self.db.get_property(office)["document_count"], 0)
        addresses = {row["address"] for row in self.db.search_properties({})["items"]}
        self.assertEqual(addresses, {"100 Developer Plaza Suite 4", "1842 Willow Creek Ln"})

    def test_reimport_upserts_by_normalized_job_number(self):
        headers, rows = parse_table(AJERA_CSV.encode(), "jobs.csv")
        import_rows(self.db, headers, rows, detect_mapping(headers))
        updated = AJERA_CSV.replace("Willow Creek", "Willow Creek Phase 2").replace("26-0182", "260182")
        headers, rows = parse_table(updated.encode(), "jobs.csv")
        result = import_rows(self.db, headers, rows, detect_mapping(headers))
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["updated"], 2)
        with self.db.connection() as conn:
            rows = conn.execute("SELECT job_number, project_name, job_key FROM ajera_jobs ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(job_key(rows[0]["job_number"]), "260182")
        self.assertEqual(rows[0]["project_name"], "Willow Creek Phase 2")

    def _index_folder(self, relative, filename="plan.dxf"):
        root = self.home / "Projects"
        path = root / relative / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        existing = self.worker.status()["items"]
        if not existing:
            self.worker.register(root, {"name": "Projects", "extensions": ["dxf"]})
        else:
            self.worker.command(existing[0]["id"], "scan")
        self.assertTrue(self.worker.run_once())
        return path

    def test_confident_folder_match_inherits_property_without_ocr(self):
        self._index_folder("26-0182 Willow Creek")
        headers, rows = parse_table(AJERA_CSV.encode(), "jobs.csv")
        result = import_rows(self.db, headers, rows, detect_mapping(headers))
        self.assertGreaterEqual(result["auto_linked"], 1)
        docs = self.db.search_documents({"q": "plan"})["items"]
        assigned = [doc for doc in docs if "26-0182" in (doc["source_path"] or "")]
        self.assertTrue(assigned)
        self.assertTrue(all(doc["property_id"] for doc in assigned))
        self.assertEqual(assigned[0]["project_number"], "26-0182")
        extra = self.home / "Projects" / "26-0182 Willow Creek" / "later.dxf"
        extra.write_bytes(b"later")
        self.worker.command(self.worker.status()["items"][0]["id"], "scan")
        self.assertTrue(self.worker.run_once())
        later = self.db.search_documents({"q": "later"})["items"][0]
        self.assertTrue(later["property_id"])

    def test_billing_only_and_partial_folders_need_review(self):
        self._index_folder("26-0201 Retail Pad", "pad.dxf")
        self._index_folder("Harbor Point Shops overflow", "shop.dxf")
        headers, rows = parse_table(BILLING_ONLY_CSV.encode(), "billing.csv")
        import_rows(self.db, headers, rows, detect_mapping(headers))
        queue = folder_queue(self.db, {})
        self.assertGreaterEqual(queue["total"], 1)
        billing = next(item for item in queue["items"] if item["job_number"] == "26-0201")
        self.assertIsNone(billing["property_id"])
        self.assertIn("Billing", billing["reason"])
        pad = self.db.search_documents({"q": "pad"})["items"][0]
        self.assertIsNone(pad["property_id"])
        with self.assertRaises(AppError):
            decide_folder(self.db, {"id": billing["id"], "action": "accept"})
        prop = self.db.create_property({"address": "12 Site Rd", "parcel_id": "99-1"})
        decided = decide_folder(self.db, {"id": billing["id"], "action": "accept", "property_id": prop["id"]})
        self.assertEqual(decided["decision"], "accepted")
        self.assertGreaterEqual(decided["count"], 1)
        self.assertEqual(self.db.search_documents({"q": "pad"})["items"][0]["property_id"], prop["id"])

    def test_preview_token_and_http_import(self):
        preview = preview_upload(self.db, AJERA_CSV.encode(), "jobs.csv")
        self.assertTrue(preview["token"])
        self.assertEqual(preview["mapping"]["job_number"], 0)
        env = patch.dict(os.environ, SITEFILE_POSTGRES_DSN="")
        env.start()
        self.addCleanup(env.stop)
        server = Server(self.home / "http", port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def call(path, body=None, headers=None, status=200):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=15)
            try:
                hdrs = dict(headers or {})
                if body is not None:
                    hdrs.setdefault("X-Sitefile", "1")
                conn.request("GET" if body is None else "POST", path, body=body, headers=hdrs)
                response = conn.getresponse()
                data = response.read()
                self.assertEqual(response.status, status, data[:200])
                return json.loads(data)
            finally:
                conn.close()

        uploaded = call("/api/ajera/preview", AJERA_CSV.encode(), {
            "X-Filename": quote("jobs.csv"),
            "X-Metadata": quote("{}"),
        })
        self.assertEqual(uploaded["row_count"], 2)
        imported = call("/api/ajera/import", json.dumps({
            "token": uploaded["token"], "mapping": uploaded["mapping"],
        }).encode(), {"Content-Type": "application/json"})
        self.assertEqual(imported["jobs"], 2)
        self.assertEqual(call("/api/ajera")["jobs"], 2)
        self.assertIn("items", call("/api/matches/folders"))
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=15)
        try:
            conn.request("GET", "/ajera.js")
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, 200)
            self.assertIn(b"Ajera job sheet", body)
        finally:
            conn.close()
