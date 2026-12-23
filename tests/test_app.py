import json
import os
from unittest.mock import patch
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote

from app import Server


class HttpTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, SITEFILE_POSTGRES_DSN="")
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        server = Server(Path(temp.name), port=0)
        self.addCleanup(server.server_close)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, path, body=None, *, status=200, headers=None, write_header=True, raw=False):
        method = "GET" if body is None else "POST"
        headers = dict(headers or {})
        if method == "POST" and write_header:
            headers["X-Sitefile"] = "1"
        if isinstance(body, dict):
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, status, (method, path, data[:200]))
            if not raw and response.headers.get_content_type() == "application/json":
                return json.loads(data)
            return response.headers, data
        finally:
            conn.close()

    def test_homepage_uses_filemap_branding(self):
        headers, data = self.request("/", raw=True)
        self.assertIn(b"<title>FileMapMD", data)
        self.assertIn(b">FileMapMD</a>", data)
        self.assertIn(b'href="/logo.svg"', data)
        logo_headers, logo = self.request("/logo.svg", raw=True)
        self.assertEqual(logo_headers.get_content_type(), "image/svg+xml")
        self.assertIn(b'viewBox="0 0 32 32"', logo)
        self.assertIn(b"#EAAA00", logo)
        self.assertIn(b"#C8102E", logo)
        self.assertNotIn(b"Sitefile", data)
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertTrue(headers["ETag"])
        again = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            again.request("GET", "/", headers={"If-None-Match": headers["ETag"]})
            cached = again.getresponse()
            cached.read()
            self.assertEqual(cached.status, 304)
        finally:
            again.close()
        gzip_conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            gzip_conn.request("GET", "/app.js", headers={"Accept-Encoding": "gzip"})
            packed = gzip_conn.getresponse()
            body = packed.read()
            self.assertEqual(packed.status, 200)
            self.assertEqual(packed.headers["Content-Encoding"], "gzip")
            self.assertGreater(len(body), 20)
        finally:
            gzip_conn.close()

    def test_server_readiness_discloses_no_paths(self):
        for prefix in ("", "/demo"):
            status = self.request(prefix + "/api/deployment")
            self.assertFalse(status["postgres"] or status["views"] or status["backup"])
            self.assertNotIn("root", status)
            headers, data = self.request(prefix + "/api/deployment/guide")
            self.assertIn("attachment", headers["Content-Disposition"])
            self.assertIn(b"FileMapMD", data)

    def test_pdf_control_isolation_and_mixed_demo_search(self):
        import time
        self.request("/api/pdf/sample", {}, status=403)
        self.request("/api/pdf", {"action": "pause"}, write_header=False, status=403)
        self.request("/api/pdf", {"action": "queue", "path": "unapproved.pdf"}, status=400)
        self.request("/demo/api/pdf", {"action": "pause"})
        self.assertEqual(self.request("/api/pdf")["controls"]["paused"], 0)
        tools = self.request("/demo/api/pdf")["tools"]
        if not tools["pdf"]:
            self.skipTest("Install the optional PDF reader for the mixed demo")
        sid = self.request("/demo/api/pdf/sample", {})["document_id"]
        self.assertEqual(sid, self.request("/demo/api/pdf/sample", {})["document_id"])
        url = f"/demo/api/documents/{sid}/pdf"
        self.assertEqual(self.request(url)["job"]["state"], "queued")
        self.request("/demo/api/pdf", {"action": "resume"})
        until = time.monotonic() + 30
        while time.monotonic() < until:
            detail = self.request(url)
            if detail["job"]["state"] not in ("queued", "running"):
                break
            time.sleep(0.1)
        self.assertEqual(detail["job"]["total_pages"], 2, detail["job"])
        for term, number, method in (("Seawall", 1, "text"), ("Kingfisher", 2, "ocr")):
            if method == "ocr" and not tools["ocr"]:
                self.assertEqual(detail["job"]["state"], "partial")
                continue
            doc, = self.request("/demo/api/documents?q=" + term)["items"]
            self.assertEqual(doc["pdf_hit"]["method"], method)
            self.assertEqual(doc["pdf_hit"]["number"], number)
            self.assertEqual(self.request("/api/documents?q=" + term)["total"], 0)
        self.request("/demo/api/pdf", {"action": "forget", "document_id": sid})
        self.assertEqual(self.request(url)["pages"], [])
        self.assertEqual(self.request("/demo/api/documents?q=Seawall")["total"], 0)

    def test_drawing_controls_and_originals_are_isolated(self):
        self.request("/api/cad/sample", {}, status=403)
        self.request("/api/cad/open", {"path":"unapproved.dwg"}, status=400)
        self.request("/api/cad/inspect", {}, status=403, write_header=False)
        d = self.request("/demo/api/documents?drawings=1&storage=link")["items"][0]
        meta = dict(document_id=d["id"], version_id=d["version_id"])
        for action in ("open","path"):
            self.request("/demo/api/cad/"+action, meta, status=403)
        self.assertIsNone(self.request("/demo/api/documents/"+str(d["id"])+"/cad")["report"])
        if self.request("/demo/api/cad")["reader"]:
            self.request("/demo/api/cad/sample", {})
            self.assertEqual(self.request("/demo/api/documents?q=heron+C402")["total"], 1)
            self.assertEqual(self.request("/api/documents?q=heron+C402")["total"], 0)

    def test_demo_directory_review_and_isolation(self):
        self.request("/demo/api/calvert/refresh", {}, status=403)
        self.assertEqual(self.request("/api/calvert/status")["total"], 0)
        page = self.request("/demo/api/calvert/directory?account=99-000001")
        account, = page["items"]
        self.assertEqual(account["company"], [])
        data = {"account": account["parcel_id"], "refreshed": page["status"]["refreshed"]}
        saved = self.request("/demo/api/calvert/add", data, status=201)
        self.request("/demo/api/calvert/add", data, status=409)
        self.assertEqual(self.request("/demo/api/properties/" + str(saved["id"]))["calvert_account"], data["account"])
        self.assertEqual(self.request("/api/info")["properties"], 0)
        self.request("/api/calvert/refresh", {}, write_header=False, status=403)
        for asset in ("/maryland.js", "/maryland.css"):
            self.assertTrue(self.request(asset)[1])

    def test_property_create_update_read_and_search(self):
        lot = self.request("/api/properties", {"address": "8 Lime Rd"}, status=201)
        url = f"/api/properties/{lot['id']}"
        self.request(url, {"parcel_id": "R-3342"})
        self.assertEqual(self.request(url)["address"], "8 Lime Rd")
        found = self.request("/api/properties?q=lime+R3342")
        self.assertEqual([p["id"] for p in found["items"]], [lot["id"]])
        self.request(url + "/delete", {}, status=404)
        self.assertEqual(self.request("/api/info")["properties"], 1)

    def test_cad_upload_and_download(self):
        name = "Lot #2 – García's 50% + topo.dwg"
        content = b"AC1032\x00\xff\r\n" + bytes(range(256)) * 4100
        headers = {"X-Filename": quote(name),
                   "X-Metadata": quote(json.dumps({"title": "Final elevations"}))}
        doc = self.request("/api/documents", content, headers=headers, status=201)
        self.assertEqual(doc["filename"], name)
        found = self.request("/api/documents?q=garcia+elevations&format=CAD")
        self.assertEqual([d["id"] for d in found["items"]], [doc["id"]])
        response, body = self.request(f"/api/files/{doc['version_id']}?preview=1")
        self.assertEqual(body, content)
        self.assertEqual(response["Content-Disposition"], f"attachment; filename*=UTF-8''{quote(name)}")

    def test_demo_isolated_and_pdf_previewed_inline(self):
        real = self.request("/api/properties", {"address": "1 Testville Drive"}, status=201)
        self.assertEqual(self.request("/demo/api/properties?q=testville")["total"], 0)
        files = self.request("/demo/api/documents?format=PDF")["items"]
        self.assertTrue(files)
        url = f"/api/files/{files[0]['version_id']}?preview=1"
        response, body = self.request("/demo" + url)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("inline"))
        self.assertTrue(body.startswith(b"%PDF-"))
        self.request(url, status=404)
        self.assertEqual(self.request("/api/documents")["total"], 0)
        self.assertEqual(self.request("/api/properties")["items"], [real])

    def test_reject_nonlocal_and_malformed_requests(self):
        self.request("/api/info", headers={"Host": "elsewhere.invalid"}, status=403)
        self.request("/api/info", headers={"Origin": "https://elsewhere.invalid"}, status=403)
        self.request("/api/info", headers={"Sec-Fetch-Site": "cross-site"}, status=403)
        self.request("/api/properties", {"address": "8 Lime Rd"}, write_header=False, status=403)
        for malformed in (b"{", b"[]", b"null"):
            self.request("/api/properties", malformed, status=400)
        self.assertEqual(self.request("/api/info")["properties"], 0)

    def test_no_direct_access_to_storage_or_source_paths(self):
        for path in ("/data/library.sqlite3", "/app.py", "/api/files/../library.sqlite3",
                     "/api/files/%2e%2e%2flibrary.sqlite3", "/api/files?path=library.sqlite3"):
            with self.subTest(path=path):
                self.request(path, status=404)

    def test_import_via_native_selection_and_confirm(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            file = folder / "House location.dwg"
            file.write_bytes(b"sample only")
            self.request("/api/folders/apply", {"token": str(folder)}, status=409)
            self.request("/demo/api/folders/preview", {}, status=403)
            with patch("folder_import.choose_folder", return_value=folder):
                preview = self.request("/api/folders/preview", {})
            self.assertEqual(preview["eligible"], 1)
            self.assertEqual(self.request("/api/info")["documents"], 0)
            prop = self.request("/api/properties", {"parcel_id": "Parcel-42"}, status=201)
            apply = {"token": preview["token"], "property_id": prop["id"]}
            self.assertEqual(self.request("/api/folders/apply", apply)["created"], 1)
            self.request("/api/folders/apply", apply, status=409)
            result = self.request("/api/documents?format=CAD&q=parcel42")
            self.assertEqual(result["items"][0]["category"], "House location")
            self.assertEqual(file.read_bytes(), b"sample only")

    def test_revision_and_partial_metadata_edits(self):
        doc = self.request("/api/documents", b"first", status=201,
                           headers={"X-Filename": "plan.dwg"})
        path = "/api/documents/" + str(doc["id"])
        self.request(path, {"title": "Grading", "revision": "A", "tags": "proposal"})
        result = self.request(path + "/revisions", b"second", status=201,
                              headers={"X-Filename": "new.dwg",
                                       "X-Metadata": quote(json.dumps({"revision": "B"}))})
        self.assertEqual([v["revision"] for v in result["versions"]], ["B", "A"])
        self.assertEqual(result["title"], "Grading")
        self.assertEqual(self.request("/api/documents?q=proposal+plan")["total"], 1)
        for v, payload in zip(result["versions"], (b"second", b"first")):
            _, content = self.request(f"/api/files/{v['id']}")
            self.assertEqual(content, payload)

    def test_source_picker_rules_and_blocked_browser_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            (folder / "Survey.dwg").write_bytes(b"fixture")
            self.request("/api/sources", {"root": str(folder)}, status=409)
            self.request("/demo/api/sources/choose", {}, status=403)
            with patch("folder_import.choose_folder", return_value=folder):
                selection = self.request("/api/sources/choose", {})
            token = selection["token"]
            source = self.request("/api/sources", {"token": token, "name": "Survey",
                                  "extensions": "dwg,pdf"}, status=201)
            self.request("/api/sources", {"token": token}, status=409)
            url = f'/api/sources/{source["id"]}/'
            self.request(url + "settings", {"root": "somewhere else"}, status=400)
            self.assertEqual(self.request(url + "pause", {})["state"], "paused")
            self.assertEqual(self.request(url + "settings", {"interval_minutes": 45})["interval_minutes"], 45)
            self.assertEqual(self.request(url + "disable", {})["state"], "disabled")
            self.assertEqual(self.request("/api/sources")["items"][0]["root"], str(folder))

    def test_sample_review_cannot_change_live_library(self):
        self.assertEqual(len(self.request("/demo/api/sources")["items"]), 2)
        entries = self.request("/demo/api/matches")["items"]
        self.assertEqual(len(entries), 2)
        record = entries[0]
        answer = dict(document_id=record["document_id"], property_id=record["property_id"], action="accept")
        self.request("/api/matches", answer, status=409)
        self.request("/demo/api/matches", answer)
        self.assertEqual(self.request("/demo/api/matches")["total"], 1)
        self.assertEqual(self.request("/api/info")["documents"], 0)

    def test_calvert_preview_is_explicit_and_read_only(self):
        record = {"address": "53 Test Ave", "county": "Calvert", "state": "MD", "parcel_id": "01-777777"}
        with patch("calvert.fetch", return_value=record) as fetch:
            self.request("/demo/api/calvert/preview", {"account": "01-777777"}, status=403)
            fetch.assert_not_called()
            self.assertEqual(self.request("/api/calvert/preview", {"account": "01-777777"}), record)
            self.assertEqual(self.request("/api/info")["properties"], 0)
            self.request("/api/properties", record, status=201)
            self.request("/api/calvert/preview", {"account": "01-777777"}, status=409)


    def wait_pilot(self, prefix="/api"):
        import time
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = self.request(prefix + "/pilot")
            if state["state"] not in ("running", "stopping"):
                return state
            time.sleep(.03)
        self.fail("Pilot did not finish in time.")

    def test_folder_pilot_filters_no_registration_or_private_report_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            plan = root / "Private House Location.dwg"
            plan.write_bytes(b"simulation")
            (root / "Private.pdf").write_bytes(b"excluded")
            (root / "Retired").mkdir()
            (root / "Retired" / "House.dwg").write_bytes(b"excluded")
            with patch("folder_import.choose_folder", return_value=root):
                source = self.request("/api/sources/choose", {})
                self.request("/api/pilot/start", {"mode": "folder", "token": source["token"]}, status=409)
                choice = self.request("/api/pilot/choose", {})
            options = {"mode": "folder", "token": choice["token"], "limit": 100,
                       "extensions": "dwg", "exclude": "Retired"}
            self.request("/api/sources", {"token": choice["token"]}, status=409)
            self.request("/api/pilot/start", {**options, "exclude": "../private"}, status=400)
            self.request("/demo/api/pilot/start", options, status=403)
            self.request("/api/pilot/start", options, status=202)
            self.request("/api/pilot/start", options, status=409)
            state = self.wait_pilot()
            self.assertEqual(state["state"], "finished", state)
            report, = state["reports"]
            self.assertTrue(report["filtered"])
            self.assertEqual(report["first"]["created"], 1)
            self.assertEqual(report["first"]["categories"]["House location"], 1)
            self.assertEqual(report["repeat"]["unchanged"], 1)
            self.assertEqual(report["first"]["skipped"], 2)
            self.assertEqual(plan.read_bytes(), b"simulation")
            self.assertEqual(self.request("/api/sources")["items"], [])
            self.assertEqual(self.request("/api/info")["documents"], 0)
            for private in (root.name, "Private", "Retired", choice["token"]):
                self.assertNotIn(private, json.dumps(state))
            export = "/api/pilot/report?run=" + quote(report["finished_at"])
            headers, data = self.request(export, raw=True)
            self.assertTrue(headers["Content-Disposition"].startswith('attachment; filename="filemapmd-folder-'))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(json.loads(data), report)
            self.request("/demo" + export, status=404)
            self.request("/api/pilot/report?run=missing", status=404)

    def test_pilot_routes_and_sample_isolation(self):
        for asset in ("/pilot.js", "/pilot.css"):
            self.assertTrue(self.request(asset)[1])
        self.request("/demo/api/pilot/choose", {}, status=403)
        for body in ({"mode": "folder", "root": "x"}, {"mode": "sample", "path": "x"},
                     {"mode": "unknown"}, {"mode": "sample", "limit": 10001},
                     {"mode": "sample", "limit": True}):
            self.request("/api/pilot/start", body, status=400)
        self.request("/api/pilot/start", {"mode": "sample"}, status=403, write_header=False)
        before = self.request("/demo/api/info")
        self.request("/demo/api/pilot/start", {"mode": "sample", "limit": 100}, status=202)
        state = self.wait_pilot("/demo/api")
        self.assertEqual(state["state"], "finished", state)
        report, = state["reports"]
        self.assertTrue(report["complete"])
        self.assertEqual(report["repeat"]["unchanged"], 100)
        self.assertEqual(report["repeat"]["created"], 0)
        self.assertEqual(self.request("/demo/api/info"), before)
        self.assertEqual(self.request("/api/pilot"), {"state": "idle", "reports": []})

    def test_concurrent_pilot_and_stale_cancellation_are_rejected(self):
        started, end = threading.Event(), threading.Event()

        def hold(*args, **kwargs):
            started.set()
            end.wait(8)
            raise InterruptedError()

        with patch("pilot.measure", side_effect=hold):
            try:
                job = self.request("/api/pilot/start", {"mode": "sample"}, status=202)
                self.assertTrue(started.wait(4))
                self.request("/api/pilot/start", {"mode": "sample"}, status=409)
                self.request("/api/pilot/cancel", {"id": "stale"}, status=409)
                self.assertEqual(self.request("/api/pilot/cancel", {"id": job["id"]})["state"], "stopping")
            finally:
                end.set()
            self.assertEqual(self.wait_pilot(), {"state": "cancelled", "reports": []})
            self.request("/api/pilot/cancel", {"id": job["id"]}, status=409)


    def test_organization_api_reports_and_demo_batch(self):
        self.request("/api/recognize", {"example": "x", "rules": {"layout": "invalid"}}, status=400)
        example = {"example": "Pine Ridge/3/14/CE-102 HL Rev B.dwg",
                   "rules": {"layout": "{subdivision}/{section}/{lot}", "aliases": "HL=House location",
                             "project_prefix": "CE"}}
        result = self.request("/api/recognize", example)
        self.assertEqual((result["category"], result["project_number"], result["revision"]),
                         ("House location", "CE-102", "B"))
        data = self.request("/demo/api/health")
        self.assertEqual(data["pending"], 2)
        self.assertEqual(data["unassigned"], self.request("/demo/api/documents?coverage=unassigned")["total"])
        self.assertEqual(self.request("/demo/api/relationships?kind=revision")["total"], 1)
        self.assertEqual(self.request("/demo/api/relationships?kind=duplicate")["total"], 1)
        items = self.request("/demo/api/matches")["items"]
        self.request("/api/matches/bulk", {"items": items, "action": "accept"}, status=409)
        self.request("/demo/api/matches/bulk", {"items": items, "action": "accept"})
        self.assertEqual(self.request("/demo/api/health")["assigned"], data["total"])
        self.assertEqual(self.request("/demo/api/properties/1/history")["stats"]["documents"], 7)
        self.request("/api/properties/1/history", status=404)
        self.assertEqual(self.request("/api/health")["total"], 0)

