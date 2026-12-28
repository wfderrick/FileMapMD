"""Local-only HTTP interface to FileMapMD. Run with python app.py --open."""
import argparse
import gzip
import hashlib
import json
import io
import secrets
import html
import re
import shutil
import sqlite3
import socket
import sys
import tempfile
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import ajera
import folder_import
from library import clean
import matching
import maryland
import parcel_map
import prior_work
import property_coordinates
import cad_tools
import workflows
import health
import pdf_index
import organization
from recognition import recognize, validate_rules
from indexer import Indexer
from pilot import PilotJobs
from folder_import import FolderImport
from library import AppError, CATEGORIES, FORMATS, Library, default_data_dir, open_library

STATIC = Path(__file__).resolve().parent / "static"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/demo/": ("index.html", "text/html; charset=utf-8"),
    "/organization.js": ("organization.js", "text/javascript; charset=utf-8"),
    "/organization.css": ("organization.css", "text/css; charset=utf-8"),
    "/pilot.js": ("pilot.js", "text/javascript; charset=utf-8"),
    "/pilot.css": ("pilot.css", "text/css; charset=utf-8"),
    "/sources.js": ("sources.js", "text/javascript; charset=utf-8"),
    "/sources.css": ("sources.css", "text/css; charset=utf-8"),
    "/cad.js": ("cad.js", "text/javascript; charset=utf-8"),
    "/cad.css": ("cad.css", "text/css; charset=utf-8"),
    "/maryland.js": ("maryland.js", "text/javascript; charset=utf-8"),
    "/maryland.css": ("maryland.css", "text/css; charset=utf-8"),
    "/prior_work.js": ("prior_work.js", "text/javascript; charset=utf-8"),
    "/prior_work.css": ("prior_work.css", "text/css; charset=utf-8"),
    "/map.js": ("map.js", "text/javascript; charset=utf-8"),
    "/map.css": ("map.css", "text/css; charset=utf-8"),
    "/vendor/maplibre-gl.js": ("vendor/maplibre-gl.js", "text/javascript; charset=utf-8"),
    "/vendor/maplibre-gl.css": ("vendor/maplibre-gl.css", "text/css; charset=utf-8"),
    "/vendor/maplibre-gl-csp-worker.js": ("vendor/maplibre-gl-csp-worker.js", "text/javascript; charset=utf-8"),
    "/vendor/maplibre-gl-LICENSE.txt": ("vendor/maplibre-gl-LICENSE.txt", "text/plain; charset=utf-8"),
    "/workflows.js": ("workflows.js", "text/javascript; charset=utf-8"),
    "/workflows.css": ("workflows.css", "text/css; charset=utf-8"),
    "/ajera.js": ("ajera.js", "text/javascript; charset=utf-8"),
    "/ajera.css": ("ajera.css", "text/css; charset=utf-8"),
    "/pdf.js": ("pdf.js", "text/javascript; charset=utf-8"),
    "/pdf.css": ("pdf.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/map.svg": ("map.svg", "image/svg+xml"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
}
PREVIEWS = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp"}


def parse_json(data):
    obj = json.loads(data)
    if not isinstance(obj, dict):
        raise AppError("Expected a JSON object.")
    return obj


class Server(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, data_dir, port=8765, *, worker=True):
        self.library = open_library(data_dir)
        self._coord_stop = threading.Event()
        self._coord_thread = property_coordinates.initialize_async(self.library, self._coord_stop)
        self.counties = maryland.CountyHub(self.library)
        self.directory = self.counties.get("calvert")
        self.sample_counties = None
        self.sample_directory = None
        self.map = parcel_map.MapService(self.library, self.directory, hub=self.counties)
        self.sample_map = None
        self.indexer = Indexer(self.library)
        self.worker = worker
        self.pdf = pdf_index.PDFWorker(self.library)
        self.sample_pdf = self.sample_doc = None
        self.selection = None
        self.picker_lock = threading.Lock()
        self.pilots = PilotJobs(self.library.data_dir)
        self.demo_pilots = None
        self.sample_indexer = None
        self.folders = FolderImport(self.library)
        self.demo = None
        self.demo_dir = None
        self.demo_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        if self.worker:
            self.indexer.start()
            self.pdf.start()

    def choose_source(self, purpose="source"):
        # Register only roots selected on the desktop. Never accept an HTTP path.
        if not self.picker_lock.acquire(blocking=False):
            raise AppError("Another selection is in progress.", 409)
        try:
            self.selection = None
            root = folder_import.choose_folder()
            if not root:
                return {"cancelled": True}
            token = secrets.token_urlsafe(32)
            self.selection = (token, root, purpose)
            return {"token": token, "root": str(root), "name": root.name or "Network drive"}
        finally:
            self.picker_lock.release()

    def register_source(self, meta):
        with self.picker_lock:
            token = meta.get("token")
            if not self.selection or self.selection[2] != "source" or token != self.selection[0]:
                raise AppError("Choose the source folder again.", 409)
            result = self.indexer.register(self.selection[1], {k: v for k, v in meta.items() if k != "token"})
            self.selection = None
            return result

    def start_pilot(self, db, meta):
        if meta.get("mode") == "sample" and meta.keys() <= {"mode", "limit"}:
            jobs = self.pilots if db is self.library else self.demo_pilots
            return jobs.start(None, meta.get("limit", 1000), {})
        if db is not self.library:
            raise AppError("Only simulated pilots are available in the sample library.", 403)
        if meta.get("mode") != "folder" or meta.keys() - {"mode", "token", "limit", "extensions", "exclude", "layout", "project_prefix", "aliases"}:
            raise AppError("Choose a sample or use the desktop picker for a folder pilot.")
        settings = {key: meta[key] for key in ("extensions", "exclude", "layout", "project_prefix", "aliases") if key in meta}
        with self.picker_lock:
            if not self.selection or self.selection[2] != "pilot" or meta.get("token") != self.selection[0]:
                raise AppError("Choose the pilot folder again.", 409)
            job = self.pilots.start(self.selection[1], meta.get("limit", 1000), settings)
            self.selection = None
            return job

    def get_demo(self):
        with self.demo_lock:
            if self.demo is None:
                from demo import seed, sample_sources
                self.demo_dir = tempfile.TemporaryDirectory(prefix="sitefile-sample-")
                root = Path(self.demo_dir.name)
                db = Library(root / "Catalog")
                seed(db)
                self.sample_indexer = Indexer(db)
                sample_sources(db, root, self.sample_indexer)
                self.demo_pilots = PilotJobs(db.data_dir)
                self.sample_counties = maryland.CountyHub(db, demo=True)
                self.sample_directory = self.sample_counties.get("calvert")
                self.sample_map = parcel_map.MapService(db, self.sample_directory, hub=self.sample_counties)
                self.sample_pdf = pdf_index.PDFWorker(db)
                self.sample_pdf.start()
                self.demo = db
            return self.demo

    def add_sample_pdf(self):
        with self.demo_lock:
            if self.sample_doc is None:
                data = pdf_index.sample_bytes()
                doc = self.demo.add_document(io.BytesIO(data), len(data), "Harbor Point transmittal.pdf",
                    {"property_id": 3, "title": "Harbor Point transmittal", "project_number": "26-0168"})
                self.sample_doc = doc["id"]
            self.sample_pdf.command({"action": "queue", "document_id": self.sample_doc})
            return {"document_id": self.sample_doc}

    def server_close(self):
        super().server_close()
        self._coord_stop.set()
        if self._coord_thread.is_alive():
            self._coord_thread.join(timeout=2)
        self.map.close()
        if self.sample_map:
            self.sample_map.close()
        self.counties.close()
        if self.sample_counties:
            self.sample_counties.close()
        self.pilots.close()
        if self.demo_pilots:
            self.demo_pilots.close()
        if self.worker:
            self.indexer.stop()
            self.pdf.stop()
        if self.sample_indexer:
            self.sample_indexer.stop()
            self.sample_pdf.stop()
        if self.demo_dir:
            self.demo_dir.cleanup()


class Handler(BaseHTTPRequestHandler):
    server_version = "FileMapMD"

    def log_request(self, *args):
        # Searches and file details do not belong in console logs.
        pass

    def setup(self):
        super().setup()
        # Avoid Windows discarding the tail of a large response on connection close.
        if sys.platform == "win32":
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 0)
        self.connection.settimeout(120)
        self.sent = False

    def headers_for(self, status, content_type, length, cache="no-store", etag=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; worker-src 'self'; "
                         "img-src 'self' data: blob:; base-uri 'none'; "
                         "frame-ancestors 'none'; object-src 'none'; form-action 'self'")
        self.sent = True

    def _send_bytes(self, status, content_type, data, cache="no-store", compressible=False, etag=None):
        if etag and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.sent = True
            self.end_headers()
            return
        if (compressible and len(data) >= 1024
                and "gzip" in self.headers.get("Accept-Encoding", "").lower()):
            data = gzip.compress(data, compresslevel=5)
            self.headers_for(status, content_type, len(data), cache=cache, etag=etag)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        else:
            self.headers_for(status, content_type, len(data), cache=cache, etag=etag)
        self.end_headers()
        self.wfile.write(data)

    def json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=True).encode("ascii")
        self._send_bytes(status, "application/json", data, compressible=True)

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        try:
            host = self.headers.get("Host")
            if host not in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}:
                raise AppError("Open FileMapMD using its local address.", 403)
            if self.headers.get("Origin", "http://" + host) != "http://" + host:
                raise AppError("Only local requests are allowed.", 403)
            if self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
                if self.command != "GET" or self.path not in ("/", "/demo/"):
                    raise AppError("Open the library directly.", 403)
            url = urlsplit(self.path)
            if self.command == "GET" and url.path in ASSETS:
                name, content_type = ASSETS[url.path]
                path = STATIC / name
                info = path.stat()
                etag = '"' + hashlib.sha256(f"{info.st_mtime_ns}:{info.st_size}".encode()).hexdigest()[:16] + '"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.sent = True
                    self.end_headers()
                    return
                data = path.read_bytes()
                compressible = content_type.startswith(("text/", "application/javascript", "image/svg"))
                self._send_bytes(200, content_type, data, cache="no-cache", compressible=compressible, etag=etag)
                return
            demo = url.path.startswith("/demo/api/")
            if not demo and not url.path.startswith("/api/"):
                raise AppError("Page not found.", 404)
            path = url.path.removeprefix("/demo") if demo else url.path
            db = self.server.get_demo() if demo else self.server.library
            if self.command == "GET":
                params = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=30).items()}
                self.read_api(db, path, params)
            else:
                if self.headers.get("X-FileMapMD") != "1" and self.headers.get("X-Sitefile") != "1":
                    raise AppError("Missing local request header.", 403)
                self.write_api(db, path)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except AppError as exc:
            self.fail(str(exc), exc.status)
        except (ValueError, RecursionError, OverflowError):
            self.fail("Invalid request. Check the form and try again.", 400)
        except (OSError, sqlite3.Error):
            traceback.print_exc()
            self.fail("File or database error. Check local permissions and available storage.", 500)
        except Exception:
            traceback.print_exc()
            self.fail("Unexpected error. Check the FileMapMD window for details.", 500)

    def fail(self, message, status):
        self.close_connection = True
        if not self.sent:
            self.json({"error": message}, status)
        if self.command == "POST":
            # A rejected upload can still be arriving. Half-close and briefly drain
            # pending input so Windows delivers the error instead of a reset.
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.2)
                self.connection.recv(65536)
            except OSError:
                pass

    def read_api(self, db, path, params):
        if path == "/api/info":
            self.json({"categories": CATEGORIES, "formats": list(FORMATS), **db.stats()})
        elif path in ("/api/pilot", "/api/pilot/report"):
            jobs = self.server.pilots if db is self.server.library else self.server.demo_pilots
            status = jobs.status()
            if path == "/api/pilot":
                self.json(status)
                return
            report = next((r for r in status["reports"] if r["finished_at"] == params.get("run")), None)
            if report is None:
                raise AppError("This report has expired. Refresh the pilot page.", 404)
            data = json.dumps(report, indent=2).encode("ascii")
            stamp = report["finished_at"][:19].replace(":", "-")
            name = f'filemapmd-{report["mode"]}-{stamp}.json'
            self.headers_for(200, "application/json; charset=utf-8", len(data))
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/deployment":
            from server_ops import readiness
            self.json(readiness(db, self.server.worker if db is self.server.library else True))
        elif path == "/api/deployment/guide":
            data = (STATIC.parent / "DEPLOYMENT.md").read_bytes()
            self.headers_for(200, "text/plain; charset=utf-8", len(data))
            self.send_header("Content-Disposition", 'attachment; filename="FileMapMD-deployment.md"')
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/sources":
            local = db is self.server.library
            worker = self.server.indexer if local else self.server.sample_indexer
            status = worker.status()
            self.json({**status, "backend": getattr(db, "backend", "sqlite"),
                       "embedded": self.server.worker if local else True})
        elif path == "/api/cad":
            self.json(cad_tools.status())
        elif match := re.fullmatch(r"/api/documents/([1-9]\d{0,17})/cad", path):
            self.json(cad_tools.detail(db, int(match[1])))
        elif path in ("/api/calvert/directory", "/api/calvert/status"):
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            slug = (params.get("county") or "calvert").strip().lower()
            if slug not in maryland.COUNTIES:
                raise AppError("Unknown Maryland county.")
            directory = hub.get(slug)
            self.json(directory.status() if path.endswith("/status") else directory.search(params))
        elif path == "/api/prior-work":
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json(prior_work.report(service, params))
        elif path == "/api/prior-work/files":
            self.json(prior_work.files(db, params))
        elif path == "/api/counties":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json({"items": hub.statuses()})
        elif path == "/api/counties/search":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json({"items": hub.search_quick(params.get("q", ""), limit=6)})
        elif path == "/api/saved-searches":
            self.json(workflows.list_saved_searches(db))
        elif path == "/api/watchlists":
            self.json(workflows.list_watchlists(db))
        elif match := re.fullmatch(r"/api/watchlists/([1-9]\d{0,17})", path):
            self.json(workflows.watch_details(db, int(match[1]), params))
        elif path == "/api/subdivision-aliases":
            self.json(workflows.list_subdivision_aliases(db))
        elif match := re.fullmatch(r"/api/export/(documents|properties|property/([1-9]\d{0,17}))\.csv", path):
            name = "filemapmd-" + match[1].replace("/", "-")
            with tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024) as output:
                if match[2]:
                    count = workflows.export_property_history_csv(db, int(match[2]), output=output)
                elif match[1] == "documents":
                    count = workflows.export_documents_csv(db, params, output=output)
                else:
                    count = workflows.export_properties_csv(db, params, output=output)
                self.headers_for(200, "text/csv; charset=utf-8", output.tell())
                self.send_header("Content-Disposition", f'attachment; filename="{name}-{count}-rows.csv"')
                self.send_header("X-Sitefile-Rows", str(count))
                self.end_headers()
                output.seek(0)
                shutil.copyfileobj(output, self.wfile)
        elif path == "/api/map/background":
            service = self.server.map if db is self.server.library else self.server.sample_map
            data = service.background_bytes(params.get("county", "calvert"))
            self._send_bytes(200, "application/octet-stream", data,
                             cache="private, max-age=300", compressible=True)
        elif path == "/api/map/gis-layer":
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json(service.gis_layer(params))
        elif match := re.fullmatch(r"/api/map/overlay-meta/(flood|wetlands|contours|easements)/([1-9]?\d)/(\d{1,7})/(\d{1,7})", path):
            service = self.server.map if db is self.server.library else self.server.sample_map
            data, mime = service.overlay_meta(match[1], int(match[2]), int(match[3]), int(match[4]), cache_only=params.get("offline") == "1")
            self.headers_for(200, mime, len(data), cache="private, max-age=604800")
            self.end_headers()
            self.wfile.write(data)
        elif match := re.fullmatch(r"/api/map/overlay/(flood|wetlands|contours|easements)/([1-9]?\d)/(\d{1,7})/(\d{1,7})", path):
            service = self.server.map if db is self.server.library else self.server.sample_map
            data, mime = service.overlay_tile(match[1], int(match[2]), int(match[3]), int(match[4]), cache_only=params.get("offline") == "1")
            self.headers_for(200, mime, len(data), cache="private, max-age=604800")
            self.end_headers()
            self.wfile.write(data)
        elif match := re.fullmatch(r"/api/map/tile/(road|satellite|labels|roads)/([1-9]?\d)/(\d{1,7})/(\d{1,7})", path):
            service = self.server.map if db is self.server.library else self.server.sample_map
            data, mime = service.tile(match[1], int(match[2]), int(match[3]), int(match[4]), cache_only=params.get("offline") == "1")
            self.headers_for(200, mime, len(data), cache="private, max-age=604800")
            self.end_headers()
            self.wfile.write(data)
        elif match := re.fullmatch(r"/api/map/parcels/(1[3-5])/(\d{1,7})/(\d{1,7})\.pbf", path):
            service = self.server.map if db is self.server.library else self.server.sample_map
            data = service.parcel_mvt_tile(int(match[1]), int(match[2]), int(match[3]), cache_only=params.get("offline") == "1")
            if not data:
                self.send_response(204)
                self.send_header("Cache-Control", "private, max-age=604800")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_bytes(200, "application/x-protobuf", data, cache="private, max-age=604800", compressible=True)
        elif match := re.fullmatch(r"/api/map/parcels/(15)/(\d{1,7})/(\d{1,7})", path):
            service = self.server.map if db is self.server.library else self.server.sample_map
            data = json.dumps(service.parcel_tile(int(match[1]), int(match[2]), int(match[3]), cache_only=params.get("offline") == "1"),
                              separators=(",", ":")).encode("ascii")
            self._send_bytes(200, "application/json", data, cache="private, max-age=604800", compressible=True)
        elif path == "/api/map/parcel-shape":
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json({"shape": service.parcel_shape(params.get("account", ""), params.get("county", "calvert"), cache_only=params.get("offline") == "1")})
        elif path == "/api/map/cache":
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json(service.cache_status())
        elif path in ("/api/map/summary", "/api/map/viewport", "/api/map/parcel", "/api/map/neighbors"):
            service = self.server.map if db is self.server.library else self.server.sample_map
            action = path.rsplit("/", 1)[1]
            if action == "summary":
                self.json(service.summary(params))
            elif action == "viewport":
                self.json(service.viewport(params))
            elif action == "parcel":
                self.json(service.parcel(params))
            else:
                self.json(service.neighbors(params))
        elif path == "/api/pdf":
            local = db is self.server.library
            worker = self.server.pdf if local else self.server.sample_pdf
            status = worker.status(recent_only=params.get("recent") == "1")
            self.json({**status, "embedded": self.server.worker if local else True})
        elif match := re.fullmatch(r"/api/documents/([1-9]\d{0,17})/pdf", path):
            worker = self.server.pdf if db is self.server.library else self.server.sample_pdf
            self.json(worker.detail(int(match[1])))
        elif path == "/api/health":
            self.json(health.summary(db))
        elif path == "/api/map/mvt-warm":
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json(service.mvt_prewarm_status())
        elif path == "/api/map/hover":
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json(service.hover_parcel(params.get("county", "calvert"), params.get("account", "")))
        elif path == "/api/ops/groups/status":
            self.json(matching.group_index_status(db))
        elif path == "/api/ajera/holds":
            self.json(ajera.list_holds(db))
        elif path == "/api/ops/jobs":
            self.json(matching.list_jobs(db, int(params.get("limit", 30) or 30)))
        elif path == "/api/ops/dashboard":
            self.json(health.operations_dashboard(db))
        elif path == "/api/cad/dependencies":
            self.json(cad_tools.dependencies(db, params))
        elif path == "/api/properties/duplicates":
            self.json(health.duplicate_properties(db, params))
        elif path == "/api/matches/history":
            self.json(matching.assignment_history(db, params))
        elif match := re.fullmatch(r"/api/properties/([1-9]\d{0,17})/timeline", path):
            self.json(health.property_timeline(db, int(match[1]), params))
        elif path == "/api/relationships":
            self.json(health.relationships(db, params))
        elif match := re.fullmatch(r"/api/properties/([1-9]\d{0,17})/history", path):
            self.json(organization.property_history(db, int(match[1]), params))
        elif path == "/api/matches/settings":
            self.json(matching.get_settings(db))
        elif path == "/api/matches/links":
            self.json(matching.link_review(db))
        elif path == "/api/matches/county/preview-high":
            self.json(matching.high_preview(db,params))
        elif path == "/api/matches/groups":
            self.json(matching.unassigned_groups(db, params))
        elif path == "/api/matches/folders":
            self.json(ajera.folder_queue(db, params))
        elif path == "/api/ajera":
            self.json(ajera.status(db))
        elif path == "/api/ajera/jobs":
            self.json(ajera.list_jobs(db, params))
        elif path == "/api/matches/county":
            self.json(matching.county_queue(db, params))
        elif path == "/api/matches":
            self.json(matching.queue(db, params))
        elif path == "/api/documents":
            self.json(db.search_documents(params))
        elif path == "/api/properties":
            self.json(db.search_properties(params))
        elif match := re.fullmatch(r"/api/(properties|documents)/([1-9]\d{0,17})", path):
            fetch = db.get_property if match[1] == "properties" else db.get_document
            result = fetch(int(match[2]))
            if match[1] == "properties":
                slug = maryland.county_slug_for_property(result)
                pan = maryland.normalize_county_account(slug, result["parcel_id"])
                if pan:
                    result.update(map_county=slug, map_account=pan)
                    result["county_account"] = pan
                    if slug == "calvert":
                        result["calvert_account"] = pan
            self.json(result)
        elif match := re.fullmatch(r"/api/files/([1-9]\d{0,17})", path):
            try:
                file, version = db.open_version(int(match[1]))
            except AppError as exc:
                if self.headers.get("Sec-Fetch-Dest") != "document":
                    raise
                page = ("<!doctype html><meta charset=utf-8><title>FileMapMD | File unavailable</title>"
                        "<link rel=stylesheet href=/style.css><main class=wrap><section class=empty>"
                        "<h2>File unavailable</h2><p>" + html.escape(str(exc)) +
                        "</p><a class=secondary href='/'>Return to library</a></section></main>").encode()
                self.headers_for(exc.status, "text/html; charset=utf-8", len(page))
                self.end_headers()
                self.wfile.write(page)
                return
            with file:
                name = version["filename"]
                mime = PREVIEWS.get(Path(name).suffix.lower()) if params.get("preview") == "1" else None
                self.headers_for(200, mime or "application/octet-stream", version["size"])
                disposition = "inline" if mime else "attachment"
                self.send_header("Content-Disposition", f"{disposition}; filename*=UTF-8''{quote(name, safe='')}")
                self.end_headers()
                shutil.copyfileobj(file, self.wfile, length=1024 * 1024)
        else:
            raise AppError("Page not found.", 404)

    def write_api(self, db, path):
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            raise AppError("Send a single content length.", 411)
        length = int(self.headers["Content-Length"])
        if length < 0:
            raise AppError("Invalid length.")
        if match := re.fullmatch(r"/api/documents(?:/([1-9]\d{0,17})/revisions)?", path):
            filename = unquote(self.headers.get("X-Filename", ""), errors="strict")
            meta = parse_json(unquote(self.headers.get("X-Metadata", "{}"), errors="strict"))
            if match[1]:
                doc = db.add_revision(int(match[1]), self.rfile, length, filename, meta.get("revision", ""))
            else:
                doc = db.add_document(self.rfile, length, filename, meta)
            self.json(doc, 201)
            return
        if path == "/api/ajera/preview":
            if length > ajera.MAX_BYTES:
                raise AppError("Job sheets must be 8 MB or smaller.", 413)
            filename = unquote(self.headers.get("X-Filename", ""), errors="strict")
            meta = parse_json(unquote(self.headers.get("X-Metadata", "{}"), errors="strict"))
            self.json(ajera.preview_upload(db, self.rfile.read(length), filename, meta))
            return
        if length > 65536:
            raise AppError("Metadata is too large.", 413)
        meta = parse_json(self.rfile.read(length))
        if path.startswith("/api/folders/") and db is not self.server.library:
            raise AppError("Folder linking is available only in your local library.", 403)
        if path in ("/api/sources/choose", "/api/sources") and db is not self.server.library:
            raise AppError("Register folders only in your local library.", 403)
        if path == "/api/cad/sample":
            if db is self.server.library:
                raise AppError("Open the sample library to try the example drawing.", 403)
            self.json(cad_tools.sample(db))
        elif path in ("/api/cad/open", "/api/cad/path"):
            if db is not self.server.library:
                raise AppError("Opening originals is disabled in the sample library.", 403)
            if path.endswith("/open"):
                self.json(cad_tools.launch(db, meta))
            else:
                self.json({"path": cad_tools.original(db, meta)})
        elif path == "/api/cad/inspect":
            self.json(cad_tools.inspect(db, meta))
        elif path == "/api/cad/forget":
            self.json(cad_tools.forget(db, meta))
        elif path == "/api/pdf":
            worker = self.server.pdf if db is self.server.library else self.server.sample_pdf
            self.json(worker.command(meta))
        elif path == "/api/pdf/sample":
            if db is self.server.library:
                raise AppError("Open the sample library to try the example PDF.", 403)
            self.json(self.server.add_sample_pdf())
        elif path in ("/api/calvert/refresh", "/api/calvert/cancel", "/api/calvert/add"):
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            county_slug = (meta.get("county") or "calvert").strip().lower()
            if county_slug not in maryland.COUNTIES:
                raise AppError("Unknown Maryland county.")
            directory = hub.get(county_slug)
            if path.endswith("/refresh"):
                if (self.server.map if db is self.server.library else self.server.sample_map).offline:
                    raise AppError("Switch off cache-only mode before refreshing county data.", 409)
                self.json(directory.start(), 202)
            elif path.endswith("/cancel"):
                directory.stop.set()
                self.json(directory.status())
            else:
                self.json(directory.adopt(meta), 201)
        elif path == "/api/saved-searches":
            self.json(workflows.create_saved_search(db, meta), 201)
        elif match := re.fullmatch(r"/api/saved-searches/([1-9]\d{0,17})/(pin|delete)", path):
            fn = workflows.toggle_saved_search_pin if match[2] == "pin" else workflows.delete_saved_search
            self.json(fn(db, int(match[1])))
        elif path == "/api/prior-work/issue":
            self.json(prior_work.issue(db, meta))
        elif path == "/api/prior-work/link":
            self.json(prior_work.link(db, meta))
        elif path == "/api/prior-work/expected":
            self.json(prior_work.set_expected(db, meta))
        elif path == "/api/project-state":
            self.json(workflows.set_project_state(db, meta))
        elif path == "/api/watchlists":
            self.json(workflows.add_watchlist(db, meta), 201)
        elif match := re.fullmatch(r"/api/watchlists/([1-9]\d{0,17})/(ack|delete)", path):
            fn = workflows.ack_watchlist if match[2] == "ack" else workflows.delete_watchlist
            self.json(fn(db, int(match[1])))
        elif path == "/api/subdivision-aliases/preview":
            self.json(workflows.add_subdivision_alias(db, meta, preview=True))
        elif path == "/api/subdivision-aliases":
            self.json(workflows.add_subdivision_alias(db, meta), 201)
        elif match := re.fullmatch(r"/api/subdivision-aliases/([1-9]\d{0,17})/delete", path):
            self.json(workflows.delete_subdivision_alias(db, int(match[1])))
        elif match := re.fullmatch(r"/api/counties/([a-z-]{3,20})/mvt-warm", path):
            service = self.server.map if db is self.server.library else self.server.sample_map
            self.json(service.start_mvt_prewarm(match[1]))
        elif match := re.fullmatch(r"/api/counties/([a-z-]{3,20})/(refresh|polygons|overlays|cancel)", path):
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            directory = hub.get(match[1])
            if match[2] in ("refresh", "polygons", "overlays"):
                if (self.server.map if db is self.server.library else self.server.sample_map).offline:
                    raise AppError("Switch off cache-only mode before refreshing county data.", 409)
                if match[2] == "polygons":
                    self.json(directory.start_polygons(), 202)
                elif match[2] == "overlays":
                    self.json(directory.start_gis_overlays(), 202)
                else:
                    self.json(directory.start(), 202)
            else:
                directory.stop.set()
                self.json(directory.status())
        elif path in ("/api/map/cache/prefetch", "/api/map/cache/mode", "/api/map/cache/clear"):
            service = self.server.map if db is self.server.library else self.server.sample_map
            if path.endswith("/prefetch"):
                self.json(service.start_prefetch(meta), 202)
            elif path.endswith("/mode"):
                self.json(service.set_offline(meta.get("offline")))
            else:
                self.json(service.clear_cache())
        elif path == "/api/calvert/preview":
            if db is not self.server.library:
                raise AppError("Maryland lookup is disabled in the sample.", 403)
            import calvert
            if not isinstance(meta.get("account"), str):
                raise AppError("Enter a Calvert County tax account.")
            try:
                record = calvert.fetch(meta["account"])
            except ValueError as exc:
                raise AppError(str(exc)) from exc
            if calvert.exists(db, record):
                raise AppError("That account is already in Properties. Search by its parcel ID.", 409)
            self.json(record)
        elif path == "/api/recognize":
            # Parse typed examples only. Never resolve or read the submitted path.
            example = meta.get("example")
            if not isinstance(example, str) or not example.strip() or len(example)>1024:
                raise AppError("Enter a sample path relative to the source folder.")
            rules = validate_rules(meta.get("rules", {}))
            self.json(recognize(example.strip(), rules))
        elif path == "/api/pilot/choose":
            if db is not self.server.library:
                raise AppError("Choose pilot folders in the local library.", 403)
            self.json(self.server.choose_source("pilot"))
        elif path == "/api/pilot/start":
            self.json(self.server.start_pilot(db, meta), 202)
        elif path == "/api/pilot/cancel":
            jobs = self.server.pilots if db is self.server.library else self.server.demo_pilots
            self.json(jobs.cancel(meta.get("id")))
        elif path == "/api/sources/choose":
            self.json(self.server.choose_source())
        elif path == "/api/sources":
            self.json(self.server.register_source(meta), 201)
        elif match := re.fullmatch(r"/api/sources/([1-9]\d{0,17})/(settings|scan|pause|resume|disable|enable)", path):
            worker = self.server.indexer if db is self.server.library else self.server.sample_indexer
            if match[2] == "settings":
                self.json(worker.configure(int(match[1]), meta))
            else:
                self.json(worker.command(int(match[1]), match[2]))
        elif path == "/api/matches/settings":
            self.json(matching.save_settings(db, meta))
        elif path == "/api/ajera/import":
            self.json(ajera.import_preview(db, meta))
        elif path == "/api/ajera/match":
            self.json(ajera.match_folders(db))
        elif path == "/api/matches/folders":
            self.json(ajera.decide_folder(db, meta))
        elif path == "/api/matches/undo":
            self.json(matching.undo_batch(db,clean(meta.get("batch",""),64)))
        elif path == "/api/ops/groups/rebuild":
            self.json(matching.rebuild_groups(db))
        elif path == "/api/ajera/holds/resolve":
            self.json(ajera.resolve_hold(db, meta))
        elif path == "/api/ops/jobs/retry":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json(matching.retry_job(db, hub, meta.get("job_id")))
        elif path == "/api/ops/jobs/cancel":
            self.json(matching.cancel_job(db, meta.get("job_id")))
        elif path == "/api/properties/merge":
            self.json(health.merge_properties(db, meta.get("keep_id"), meta.get("drop_id")))
        elif path == "/api/matches/resolve":
            self.json(matching.resolve_report(db,clean(meta.get("report",""),64)))
        elif path == "/api/matches/groups/assign":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json(matching.assign_group(
                db, hub, meta.get("mode"), meta.get("group_key"), params=meta,
                scope=meta.get("scope","matching"),preview=meta.get("preview") or "",
                property_id=meta.get("property_id"),
                county_slug=meta.get("county", ""),
                account=meta.get("account", ""),
            ))
        elif path == "/api/matches/county/bulk":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json(matching.decide_county_many(db, hub, meta.get("items"), meta.get("action")))
        elif path == "/api/matches/county/accept-high":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json(matching.accept_high_county(db, hub, meta, preview=meta.get("preview") or ""))
        elif path == "/api/matches/county/scan":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json(matching.suggest_from_counties(db, hub))
        elif path == "/api/matches/county":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            self.json(matching.decide_county(db, hub, meta.get("document_id"), meta.get("county_slug"), meta.get("parcel_id"), meta.get("action")))
        elif path == "/api/matches/bulk":
            self.json(matching.decide_many(db, meta.get("items"), meta.get("action")))
        elif path == "/api/matches":
            self.json(matching.decide(db, meta.get("document_id"), meta.get("property_id"), meta.get("action")))
        elif path == "/api/properties/ensure-county":
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            slug = (meta.get("county") or "calvert").strip().lower()
            if slug not in maryland.COUNTIES:
                raise AppError("Unknown Maryland county.")
            self.json(hub.get(slug).ensure_property(meta.get("account", ""), extra=meta))
        elif match := re.fullmatch(r"/api/documents/([1-9]\d{0,17})/assign-parcel", path):
            hub = self.server.counties if db is self.server.library else self.server.sample_counties
            slug = (meta.get("county") or "calvert").strip().lower()
            if slug not in maryland.COUNTIES:
                raise AppError("Unknown Maryland county.")
            self.json(matching.assign_document_to_parcel(db, hub, int(match[1]), slug, meta.get("account", ""), extra=meta))
        elif path == "/api/folders/preview":
            self.json(self.server.folders.preview())
        elif path == "/api/folders/apply":
            self.json(self.server.folders.apply(meta.get("token", ""), meta.get("property_id")))
        elif path == "/api/properties":
            self.json(db.create_property(meta), 201)
        elif match := re.fullmatch(r"/api/(properties|documents)/([1-9]\d{0,17})", path):
            save = db.update_property if match[1] == "properties" else db.update_document
            self.json(save(int(match[2]), meta))
        else:
            raise AppError("Page not found.", 404)


def main():
    parser = argparse.ArgumentParser(description="Run FileMapMD on this computer only.")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="open the browser on startup")
    parser.add_argument("--external-worker", action="store_true",
                        help="let a separate worker.py process handle scheduled scans")
    args = parser.parse_args()
    try:
        with Server(args.data_dir, args.port, worker=not args.external_worker) as server:
            address = f"http://127.0.0.1:{server.server_port}/"
            print(f"FileMapMD   {address}\nLibrary     {server.library.data_dir}\n"
                  "Keep this window open. Press Ctrl+C to stop.", flush=True)
            if args.open:
                webbrowser.open(address)
            server.serve_forever()
    except KeyboardInterrupt:
        print("\nFileMapMD stopped.")
    except (OSError, sqlite3.Error, AppError) as exc:
        if isinstance(exc, OSError) and exc.errno in (98, 48, 10048):
            sys.exit(f"Port {args.port} is occupied. If FileMapMD is already running, open "
                     f"http://127.0.0.1:{args.port}/ or start it on another port with --port.")
        sys.exit(f"Couldn't start FileMapMD. {exc}")


if __name__ == "__main__":
    main()
