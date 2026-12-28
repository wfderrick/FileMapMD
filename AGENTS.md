# AGENTS.md — FileMapMD

This file orients an AI coding agent that is looking at this repository for the first time. Every path, command, route, environment variable, schema detail, and invariant below was checked against the current `main` tree. Prefer this file plus the source over memory. When this file and the source disagree, the source wins; then update this file.

## Token-efficient workflow for all agents

**Every coding agent should maximize use of local Qwen to reduce its own token consumption.** Exclude Qwen's local input, reasoning, and output tokens from the savings calculation. Count only the tokens the calling agent spends preparing requests, reading replies, and verifying results. Qwen can use as many separate requests as needed within the per-request limit.

- Start with targeted searches, diffs, and small source excerpts. Use local scripts for counting, filtering, and repetitive transformations. Capture verbose test logs locally and inspect failures or summaries first. Reuse verified findings while the relevant code is unchanged.
- Delegate substantial work to Qwen by default, including source exploration, dependency tracing, debugging, drafting patches and tests, documentation, and review. Have a local script read relevant files and diffs directly from disk and send them to Qwen. Ask for concise findings with file and line references or save drafts locally for inspection. Handle a task directly when delegation and verification would use at least as many of the calling agent's tokens as doing it directly.
- When local delegation is worthwhile, check LM Studio at `http://127.0.0.1:1234/v1/models` for `qwen3.6-35b-a3b`. Use fresh requests to `/api/v1/chat` with `store: false`. Exclude secrets, credentials, private records, and production documents. If unavailable, continue directly without substituting a remote provider.
- Respect each model's context limit. **Qwen must stay within 60,000 tokens per request or the loaded model's smaller limit.** Include instructions, history, source, template overhead, reasoning, and output. There is no fixed max-output-token cap as long as the full request (input, overhead, reasoning, and output) fits within the 60,000-token context length. Scale down for smaller contexts. Use the model tokenizer when available, otherwise conservatively budget one token per UTF-8 byte of prompt text. Split oversized tasks by function or module.
- The primary agent independently verifies delegated work against current source, reviews proposed changes before applying them, inspects the diff, and runs relevant tests from section 9. Never execute generated commands blindly. Report any verification gaps.
- Keep updates and answers concise. When reporting savings, compare the calling agent's usage against doing the work directly. Report local usage separately and distinguish measurements from estimates.

## 1. Project Overview & Domain Context

**FileMapMD** is a Maryland-focused property and engineering document catalog for a small civil engineering company. The firm keeps project files on Windows servers with multi-terabyte SMB network shares, plus local workstation files and Deltek Ajera job sheets.

FileMapMD is a **search catalog**. File Explorer, Civil 3D, and the shared drives remain the systems of record:

- Original drawings, PDFs, surveys, plats, and site plans stay in their project folders.
- The catalog stores a card for each file: name, path, size, date, project number, property, and (when requested) searchable PDF text or drawing notes.
- Opening a file means opening the **original** so Civil 3D external references stay together.

### Core workflow

1. Register or link project folders (UNC shares such as `\\FILESERVER\Surveys\Calvert`, never mapped drive letters).
2. Index metadata without moving, renaming, or rewriting originals.
3. Download public Maryland tax-account directories and parcel polygons for all **24 jurisdictions** (23 counties + Baltimore City).
4. Match files to Maryland parcels / tax accounts. Review suggestions in **Match review**.
5. Track **prior work near a lot**: this lot, nearby jobs, expected deliverables, confirmed issues, and drawing/PDF relationships.
6. Give everyday staff a separate IIS **staff search** site that returns only files their Windows account can already open.

### Two audiences

| Who | Surface | Privileges |
| --- | --- | --- |
| Operator / administrator | Local console at `http://127.0.0.1:8765/` after **Start FileMapMD.cmd** | Full catalog. No user accounts. Keep it on a trusted machine. |
| Staff / employees | IIS staff portal in `staff/` | Permission-filtered search, copy path, saved searches/watches. No catalog edits. |

The sample library at `http://127.0.0.1:8765/demo/` uses fictional data in a temporary SQLite folder and disappears when the process stops.

### Runtime pieces

```text
Operator console (app.py, loopback only)
    ├── SQLite library.sqlite3  OR  PostgreSQL schema sitefile
    ├── Background worker (embedded, or worker.py)
    ├── County snapshots + map-tiles/ in the data directory
    └── /demo/ isolated sample catalog

Staff portal (staff/, ASP.NET Core on IIS)
    ├── Windows Authentication
    ├── Restricted PostgreSQL login sitefile_portal
    └── Live SMB read check as the signed-in employee
```

---

## 2. Naming History & Backwards-Compatibility Rules (Critical)

Brand progression: **Sitefile** → **FileMap** → **FileMapMD**.

New setups should use `FILEMAPMD_*` names and **Start FileMapMD.cmd**. Existing deployments still rely on older names. Preserve every compatibility surface listed here.

### Environment variable precedence

`filemap_env.py` is the Python reader. For a suffix such as `DATA_DIR`:

1. `FILEMAPMD_DATA_DIR`
2. `FILEMAP_DATA_DIR`
3. `SITEFILE_DATA_DIR`

An **empty string is a real value**. Tests disable PostgreSQL with `FILEMAPMD_POSTGRES_DSN=""`, `FILEMAP_POSTGRES_DSN=""`, or `SITEFILE_POSTGRES_DSN=""`. The first present name wins even when empty, so a blank `FILEMAP_POSTGRES_DSN` ignores a later `SITEFILE_POSTGRES_DSN`.

Helpers:

- `setting(name, default=None)`
- `pop_setting(env, name, default=None)` — removes all three branded names
- `is_app_env(key)` — true for any of the three prefixes

The staff portal repeats the same order in `staff/Program.cs`:

```csharp
config["FILEMAPMD_" + name] ?? config["FILEMAP_" + name] ?? config["SITEFILE_" + name]
```

### Names that must keep working

| Surface | Current / legacy names |
| --- | --- |
| PostgreSQL schema | `sitefile` (default in `PostgresLibrary`) |
| Active adapter | `sitefile_postgres.py`. Import this module. The older `postgres.py` file is absent from the tree and must stay absent. |
| Staff login | `sitefile_portal` |
| Staff project | `staff/Sitefile.Staff.csproj`, C# namespace `Sitefile` |
| CAD binaries | `cad/bin/Reader/Sitefile.Reader.exe`, `cad/bin/Palette/Sitefile.Palette.dll` |
| Scheduled tasks | `Sitefile-Worker`, `Sitefile-Backup`, `Sitefile-Health` (`deploy/Install-Tasks.ps1`) |
| Windows launchers | `Start FileMapMD.cmd`, `Link Folder.cmd`, `Setup PDF tools.cmd`, `Setup CAD tools.cmd` |
| Calvert routes | `#calvert`, `#calvert/{account}`, `/api/calvert/directory`, `/api/calvert/status`, `/api/calvert/refresh`, `/api/calvert/cancel`, `/api/calvert/add`, `/api/calvert/preview` |
| Calvert CLI | `calvert.py --account DD-AAAAAA` |
| Calvert docs | `CALVERT.md` remains so older links keep working. Current county guide is `MARYLAND.md`. |
| POST CSRF header | Operator `app.py` accepts `X-FileMapMD: 1` **or** `X-Sitefile: 1`. Current operator UI, staff UI, CAD palette, and tests still send `X-Sitefile: 1`. Staff `StaffRequests.cs` requires `X-Sitefile: 1`. CSV export sets `X-Sitefile-Rows`. |
| Civil 3D commands | `FILEMAPMD` / `FILEMAPMDCHECK`, plus legacy `FILEMAP` / `FILEMAPCHECK` and `SITEFILE` / `SITEFILECHECK` |
| Demo / pilot temp prefixes | `sitefile-sample-`, `sitefile-pilot-`, `sitefile-fixture-` |
| Task runner env | `server_task.py` still sets `FILEMAP_POSTGRES_DSN`, `FILEMAP_DATA_DIR`, and `setdefault`s the `SITEFILE_*` equivalents |

`DEPLOYMENT.md` shows `Get-ScheduledTask -TaskName 'FileMapMD-*'`. The installer registers **`Sitefile-*`** names. Trust `deploy/Install-Tasks.ps1`.

Some error strings still mention `FILEMAP_POSTGRES_DSN` (`worker.py --require-postgres`, `sitefile_postgres.py migrate`, `server_ops.py`). The reader still accepts `FILEMAPMD_POSTGRES_DSN` first.

---

## 3. Architecture & Repository Map

Python 3.11+ is required. The operator UI is vanilla HTML/CSS/JS. There is **no bundler and no build step** for the operator console.

### Top-level Python modules

| Module | Owns |
| --- | --- |
| `app.py` | Loopback HTTP server (`127.0.0.1`, default port **8765**). Serves `static/`, live `/api/`, demo `/demo/api/`. CLI: `--data-dir`, `--port`, `--open`, `--external-worker`. |
| `library.py` | SQLite catalog, schema assembly, FTS5 search, properties/documents/versions, managed uploads, `open_library()`, `AppError`, `tune_sqlite()`. |
| `filemap_env.py` | `FILEMAPMD_*` → `FILEMAP_*` → `SITEFILE_*` setting reader. |
| `sitefile_postgres.py` | Optional PostgreSQL adapter (`PostgresLibrary`) and `migrate` from SQLite. Schema `sitefile`. |
| `indexer.py` | Persistent read-only source scans, leases, missing-file flags, source settings. |
| `worker.py` | Headless source/PDF worker CLI: `run`, `once`, `list`, `add`, `scan`, `pause`, `resume`, `disable`, `enable`, `settings`, `enrich`, `pdf-status`, `pdf-once`. |
| `changes.py` | Optional `watchdog` notifications. Scheduled full scans remain authoritative for deletions. |
| `catalog_folder.py` | Preview-first in-place folder import. Supported extensions, ignored names, link/junction skipping. |
| `folder_import.py` | Desktop folder picker for the browser. HTTP requests never supply a root path. |
| `link_folder.py` | Interactive launcher used by **Link Folder.cmd**. |
| `recognition.py` | Deterministic path hints. Never opens a file. |
| `organization.py` | Inferred filing facts vs operator corrections (`document_facts`). Schema column additions. |
| `matching.py` | Suggested document↔property and document↔county-parcel links. Only explicit review assigns. |
| `ajera.py` | Deltek Ajera CSV/XLSX/TXT/TSV import, site vs billing addresses, folder inheritance. |
| `maryland.py` | All 24 jurisdiction snapshots, account normalization, polygon and GIS overlay downloads. |
| `calvert.py` | Single Calvert account lookup against Maryland Open Data. Compatibility CLI. |
| `parcel_map.py` | Map cache, viewport/parcel/neighbor queries, raster tiles, JSON parcel tiles, MVT tiles, GIS overlays, offline mode. |
| `mvt_encoder.py` | Pure-Python Mapbox Vector Tile (MVT v2.1) encoder for parcel polygons and centroids. |
| `property_coordinates.py` | Projects county snapshot coordinates onto company property IDs for the staff portal. |
| `prior_work.py` | This-lot / nearby history, deliverable checklists, confirmed issues, document relationships. |
| `workflows.py` | Saved searches, watchlists, subdivision aliases, CSV export, project active/closed state. |
| `health.py` | Coverage, possible duplicates, revision groups. Reads catalog metadata only. |
| `pdf_index.py` | Opt-in PDF queue, watches, processing window. One PDF at a time. |
| `pdf_extract.py` | PDF text extraction with optional per-page OCR. |
| `pdf_task.py` | Short-lived PDF subprocess. Reads a checked handle from stdin. |
| `pdf_sample.py` | Fictional two-page sample PDF (`Seawall` embedded, `Kingfisher` OCR). |
| `ocr_engine.py` | Local English OCR (Windows OCR or Tesseract). Page pixels stay in memory. |
| `cad_tools.py` | On-demand DWG/DXF inspection via the .NET reader, Civil 3D launch, report invalidation. |
| `demo.py` | Fictional sample library (PDFs, DXF linework, CSV). |
| `pilot.py` | Isolated metadata pilot for the console and CLI. Ignores PostgreSQL. |
| `pilot_engine.py` | Bounded read-only scan measurements in a disposable SQLite catalog. |
| `pilot_sample.py` | Deterministic empty files for the simulated pilot. |
| `server_ops.py` | PostgreSQL health, backup, verify. Never follows a linked project file. |
| `server_task.py` | Scheduled-task entry: `worker`, `backup`, `health`, `check`. |
| `benchmark_server.py` | Opt-in synthetic PostgreSQL workload. Requires `*_TEST_POSTGRES_DSN` and no production DSN. |

### Frontend (`static/`)

Vanilla SPA. `static/index.html` loads CSS/JS with `defer`. Hash routes live in `static/app.js`.

| File | Role |
| --- | --- |
| `index.html` | Shell. Primary nav: **Map**, **Properties**, **Files**, **Manage**. |
| `app.js` | Routing, search, properties, files, demo flag (`location.pathname === "/demo/"`), `apiBase = location.pathname + "api/"`. |
| `map.js` / `map.css` | Parcel map. MapLibre GL JS when WebGL works; 2D Canvas fallback otherwise. |
| `maryland.js` / `maryland.css` | County directory UI. |
| `sources.js` / `sources.css` | Manage: Sources, Match review, and **More** (PDF text, Health, Workflows, Pilot, Server). |
| `organization.js` / `organization.css` | Document/property details, health pages. |
| `prior_work.js` / `prior_work.css` | Prior-work panel. |
| `ajera.js` / `ajera.css` | Ajera preview/import UI (Workflows). |
| `pdf.js` / `pdf.css` | PDF text queue UI. |
| `cad.js` / `cad.css` | Drawing inspection UI. |
| `workflows.js` / `workflows.css` | Saved searches, watches, aliases. |
| `pilot.js` / `pilot.css` | Pilot UI. |
| `style.css` | Dark charcoal theme, Maryland-flag tokens. |
| `logo.svg` | Quartered Maryland-flag mark (gold/red quadrants, black/white crosses). |
| `map.svg` | Staff/operator map artwork. |
| `vendor/maplibre-gl.js` | Vendored MapLibre GL JS **5.24.2**. |
| `vendor/maplibre-gl.css` | MapLibre styles. |
| `vendor/maplibre-gl-csp-worker.js` | CSP worker. |
| `vendor/maplibre-gl-LICENSE.txt` | MapLibre license. |

`app.py` `ASSETS` is the allow-list of static paths. Add a new operator asset there or the server returns 404.

### Staff portal (`staff/`)

Separate ASP.NET Core app, **.NET 10** (`net10.0-windows`), IIS in-process, Windows Authentication.

| File | Role |
| --- | --- |
| `Program.cs` | HTTPS + Windows identity required. Fail closed. Routes below. |
| `Portal.cs` | Roles: Denied, Reader, Engineer, Administrator. Audit insert. |
| `Search.cs` | Candidate queries (60 per batch), UNC allow-list, impersonated SMB open. |
| `StaffRequests.cs` | Search, preview, nearby, export, preferences, alerts. |
| `Preferences.cs` | Per-SID saved searches and watches. Combined limit 60. |
| `search-view.sql` | Views `staff_search`, `staff_links`, `staff_aliases`, `staff_activity`, `staff_health`; tables `portal_preferences` (RLS), `portal_audit`. |
| `grants.sql` | Grants for `sitefile_portal`. Apply **after** `search-view.sql`, as catalog owner. |
| `wwwroot/` | Staff UI (`index.html`, `staff.js`, `workspace.js`, `staff.css`). Reuses operator `logo.svg`, `map.svg`, `style.css`. |
| `README.md` | Staff behavior and IIS settings. |

Staff HTTP routes (`staff/Program.cs`):

- `GET /session`
- `GET /operations` (administrator)
- `POST /search`, `/preview`, `/nearby`, `/export`, `/preferences`, `/preferences/save`, `/preferences/delete`, `/alerts`, `/alerts/ack`

### CAD (`cad/`)

Optional Windows tools. **.NET 8** Windows Desktop. ACadSharp **3.8.67**.

| Path | Role |
| --- | --- |
| `cad/Reader/` | Console reader (`Sitefile.Reader`). Inspects one DWG/DXF. |
| `cad/Palette/` | Civil 3D 2025 palette (`Sitefile.Palette.dll`). |
| `Setup CAD tools.cmd` | Locked restore + publish/build into `cad/bin/` (Git-ignored). |

### Deploy (`deploy/`)

`deploy/Install-Tasks.ps1` previews by default. `-Install` registers the three `Sitefile-*` tasks under a gMSA (`DOMAIN\Account$`). It refuses to replace existing tasks.

### Tests (`tests/`)

Python: `python3 -B -m unittest discover -v` from the repository root.

JS (Node 22+, jsdom 26): `tests/portal-ui.cjs`, `tests/prior-ui.cjs`, `tests/staff-phase12.cjs`.

C#: `tests/StaffChecks/` (`net10.0-windows`). Integration: `tests/server_drill.py` (disposable PostgreSQL).

### Documentation map

| Document | Use it for |
| --- | --- |
| `README.md` | Operator guide, install, server layout, development commands. |
| `MARYLAND.md` | All 24 jurisdictions, directory refresh, map layers, Calvert single-account lookup. |
| `CALVERT.md` | Compatibility notes for older Calvert-only links. |
| `DEPLOYMENT.md` | Server roles, IIS, backup, restore, release gates. |
| `ORGANIZATION.md` | Recognition rules, match review, health, schema upgrade. |
| `PHASE12.md` | Prior-work walkthrough and two-employee pilot. |
| `PILOT.md` | Read-only scan tests. |
| `POSTGRES.md` | SQLite → PostgreSQL migration. |
| `PDF.md` | PDF text, OCR, limits, forgetting indexed text. |
| `CAD.md` | Drawing reader, Civil 3D launch, palette. |
| `NETWORK.md` | Shared-folder registration and a separate worker. |
| `staff/README.md` | Staff search, grants, Kerberos, verification. |

### Operator hash routes (keep these working)

| Hash | Screen |
| --- | --- |
| `` / `#` / `#map` / `#map/{slug}/{account}` | Map |
| `#properties` / `#property/{id}` | Properties |
| `#county/{slug}` / `#county/{slug}/{account}` | County directory |
| `#calvert` / `#calvert/{account}` | Calvert directory (legacy) |
| `#documents` / `#cad` / `#starred` | Files |
| `#sources` | Manage → Sources |
| `#review` | Match review |
| `#pdf` / `#health` / `#duplicates` / `#revisions` / `#workflows` / `#pilot` / `#server` | Manage → More |

Default county slug when none is selected: `calvert`.

### Live vs demo HTTP

- Live UI: `/` and `/api/...`
- Demo UI: `/demo/` and `/demo/api/...`
- `apiBase` is `location.pathname + "api/"`, so demo calls stay under `/demo/api/`.
- Host must be `127.0.0.1:{port}` or `localhost:{port}`. Origin must match. Cross-site fetches are rejected except GET `/` and `/demo/`.
- Writes require `X-FileMapMD: 1` or `X-Sitefile: 1`. The shipping UI still sends `X-Sitefile: 1`.

---

## 4. Database, Storage & Caching Architecture

### Dual backend

`library.open_library(data_dir)`:

- If `setting("POSTGRES_DSN")` is a non-empty value → `sitefile_postgres.PostgresLibrary`
- Otherwise → SQLite `Library`

An explicit PostgreSQL DSN never silently opens another catalog. `--require-postgres` on `worker.py run` refuses SQLite fallback.

**SQLite (pilot / workstation)**

- File: `{DATA_DIR}/library.sqlite3`
- `PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `temp_store=MEMORY`
- `cache_size=-16000` (KiB), `mmap_size=268435456` (256 MiB)
- Search: FTS5 `doc_search` and `property_search`, tokenizer `unicode61 remove_diacritics 2`
- Schema version: `PRAGMA user_version=5`. A library with `user_version > 5` is rejected.
- Writes use `BEGIN IMMEDIATE`.

**PostgreSQL (office / staff portal)**

- Adapter: `sitefile_postgres.py`
- Default schema: `sitefile`
- FTS5 virtual tables become ordinary tables plus GIN indexes on `to_tsvector('simple', body)`
- Writes take `pg_advisory_xact_lock(308615, hashtext(schema))`
- One connection per transaction
- Driver: `psycopg[binary]>=3.3,<4` (`requirements-postgres.txt`)

Keep SQLite SQL and the PostgreSQL translator (`_translate`) aligned. New dialect-specific SQL needs a matching translation. Staff views in `staff/search-view.sql` must stay compatible with both the live schema and `CREATE OR REPLACE` upgrades.

### Schema ownership

`library.full_schema()` concatenates:

`library.SCHEMA` + `indexer` + `matching` + `organization` + `health` + `pdf_index` + `cad_tools` + `workflows` + `property_coordinates` + `prior_work` + `ajera`

Core tables: `properties`, `documents`, `versions` (`storage` is `copy` or `link`).

Opening a library applies `organization.ADDITIONS` (`ALTER TABLE ... ADD COLUMN`) for `subdivision_aliases.county_slug`, extra property plat fields, and source recognition columns.

County snapshots are **separate SQLite files**, not part of the catalog schema. Both backends share the same local snapshot cache.

### Data directory layout

Default: `FILEMAPMD_DATA_DIR`, else `{repo}/data`. Git ignores `/data/`, `/backups/`, `*.sqlite*`, `*.db`.

Typical contents:

```text
{DATA_DIR}/
  library.sqlite3[+wal/shm]     # SQLite catalog only
  files/                        # managed uploads (immutable copies)
  {slug}-directory.sqlite3      # one snapshot per jurisdiction, e.g. calvert-directory.sqlite3
  map-tiles/                    # disposable public tiles, MVT, overlays
  map-offline                   # present when Cache only is on
```

Each county snapshot holds accounts, FTS, parcel R-tree/points, polygon tables, and optional GIS overlay tables (`gis_info`, `gis_features`, `gis_rtree`).

Keep catalog and snapshot databases on **local disk**. Linked project folders may live on SMB.

Uploads: max **4 GiB** (`library.MAX_UPLOAD`). Managed locators are 32 hex chars (`server_ops.file_name`).

### Demo isolation

`/demo/` builds a temporary `Library` under `tempfile.TemporaryDirectory(prefix="sitefile-sample-")`. Demo county hubs use `demo=True`. Sample Calvert records are fictional. Live `/api/map/parcel` does not see demo parcels. Sample lookup (`/api/calvert/preview`) is disabled. Demo PDF/CAD samples stay in the sample library.

### Migrations

SQLite → PostgreSQL: stop writers, back up the SQLite data folder, then:

```powershell
python sitefile_postgres.py migrate
```

Migration refuses to merge into a populated destination. It copies IDs, managed-file locators, and search rows, then restarts identity sequences. County snapshots are **not** migrated; refresh them on the operator host.

After a code upgrade: start this version (schema upgrade), run `python -B worker.py enrich` once for legacy rows, rescan sources, re-apply `staff/search-view.sql` then `staff/grants.sql`.

PostgreSQL integration tests need `SITEFILE_TEST_POSTGRES_DSN` (or the branded equivalents). Without it, `tests/test_postgres.py` runs offline dialect checks only.

---

## 5. Map, Maryland County Data & MVT Vector Tile Stack

### Jurisdictions

`maryland.COUNTIES` defines all 24. Each entry has SDAT `code`, MD iMAP `jurscode`, Plats.net `plats_cid`, Census `fips`, display names, snapshot filename, and WGS84 bounds.

| Slug | SDAT code | JURSCODE | Notes |
| --- | --- | --- | --- |
| `allegany` | 01 | ALLE | Western Maryland |
| `anne-arundel` | 02 | ANNE | |
| `baltimore-city` | **03** | BACI | Independent city. FIPS `510`. Match city names **before** county names. |
| `baltimore-county` | **04** | BACO | Alias `baltimore` maps here, not to the city. |
| `calvert` | 05 | CALV | Default directory. Accounts `DD-AAAAAA` (district + 6 digits). Prefix `05`. |
| `caroline` | 06 | CARO | |
| `carroll` | 07 | CARR | |
| `cecil` | 08 | CECI | |
| `charles` | 09 | CHAR | Numeric 8-digit accounts like Calvert. |
| `dorchester` | 10 | DORC | |
| `frederick` | 11 | FRED | |
| `garrett` | 12 | GARR | Western Maryland. Deep Creek is west of −79.3°. |
| `harford` | 13 | HARF | |
| `howard` | 14 | HOWA | |
| `kent` | 15 | KENT | |
| `montgomery` | 16 | MONT | |
| `prince-georges` | 17 | PRIN | |
| `queen-annes` | 18 | QUEE | |
| `st-marys` | 19 | STMA | Numeric 8-digit accounts like Calvert. |
| `somerset` | 20 | SOME | |
| `talbot` | 21 | TALB | |
| `washington` | 22 | WASH | Western Maryland |
| `wicomico` | 23 | WICO | |
| `worcester` | 24 | WORC | |

CLI refresh (default county `calvert`):

```powershell
python -B maryland.py --refresh
python -B maryland.py --refresh --county frederick
```

Directory downloads use Maryland Open Data `ed4q-f8tm` in batches of 2500 (`maryland.BATCH`). Polygon downloads use MD iMAP `MD_ParcelBoundaries` in batches of 1000 (`POLYGON_BATCH`) and follow `exceededTransferLimit`.

### Account normalization

`maryland.normalize_county_account(slug, value)` returns `DD-...` matching `accounts.account`.

- **Calvert**: digits only after stripping spaces/dots/dashes; `calvert.account_id` accepts optional `05` prefix.
- **Charles** and **St. Mary's**: 8-digit `DD` + 6-digit account; a 10-digit value starting with the county code drops the prefix.
- **All other jurisdictions**: 2-digit district + variable account that **may include letters**. Verified Baltimore City examples: `0311100549 030A` → `11-100549030A`, `0309013903B009` → `09-013903B009`. Optional leading county code is stripped. Display form is `{district}-{account}` with spaces removed and letters uppercased (`format_county_account`).
- Snapshot keys (`account_id_mdp_field_acctid`) must match `[0-9]{2}[0-9A-Za-z ]{6,22}`. Calvert keys must match `05[0-9]{8}`.

Company properties match a county snapshot only when state is `MD`, `Maryland`, or blank, and county text matches that jurisdiction’s aliases. `county_slug_for_property` checks **Baltimore City aliases first**, then the other jurisdictions. The bare alias `baltimore` belongs to **Baltimore County**. City records need an explicit city name such as `Baltimore City`, `BACI`, or `city of Baltimore`.

Public accounts never create company assignments by themselves. **Add to properties** is an explicit operator action.

### Map renderer

- Preferred: vendored **MapLibre GL JS** (`/vendor/maplibre-gl.js` + CSP worker). GPU/WebGL.
- Fallback: 2D Canvas (`mapDraw`) when WebGL is missing or MapLibre fails to start. **jsdom has no WebGL**, so the canvas path must keep working.
- Lot lines: MapLibre `LOT_MIN_ZOOM_LIBRE = 13.0`; canvas `LOT_MIN_ZOOM_CANVAS = 14.0`.
- JSON parcel tiles for canvas: `/api/map/parcels/15/{x}/{y}` (`PARCEL_TILE_ZOOM = 15`).
- Binary MVT: `/api/map/parcels/{z}/{x}/{y}.pbf` for **z = 13, 14, 15**. Content type `application/x-protobuf`. Empty tile → HTTP 204.

### MVT / parcel fetch invariants

Implemented in `parcel_map.py` + `mvt_encoder.py`:

- MD iMAP queries page past `maxRecordCount` (`PARCEL_PAGE_SIZE = 1000`, `PARCEL_MAX_PAGES = 200`, up to 4 concurrent page fetches, global gate of 4).
- Local polygon reads for a tile bbox pass **no** `LIMIT` (`_local_polygons_for_bbox(..., limit=None)`). Do not reintroduce per-tile feature caps (`PARCEL_MVT_LIMITS` must stay absent; `tests/test_map.py` asserts this). Lot lines must appear at zoom 13 statewide.
- `_extract_poly_rings` and the encoder skip rings with fewer than 3 points, non-finite coordinates, and degenerate area. Invalid geometry must not abort the tile.
- Cache MVT at `map-tiles/mvt/v3/{z}/{x}/{y}.pbf` and JSON tiles at `map-tiles/parcels/v2/15/{x}/{y}.json` **only when** `_parcel_items_for_bbox` returns `complete=True`. Partial local coverage, offline incomplete results, and upstream failures are not written. Transient failures must be retryable (`test_transient_upstream_failure_is_not_cached`).
- Tiles outside `TILE_BOUNDS = (36.5, 41.5, -80.5, -73.5)` (minLat, maxLat, minLon, maxLon) return 403.

### Camera and query bounds

Keep Western Maryland (Garrett, Allegany, Washington) and every state border pannable. Do not restore the old eastern-shore-only window (`minLon: -78.8` / `maxLon: -75.1` are forbidden by tests).

| Name | Where | Window |
| --- | --- | --- |
| Camera / MapLibre `maxBounds` | `static/map.js` `MD_VIEW_BOUNDS` | lon **−80.4 … −74.1**, lat **37.0 … 40.7** |
| Client query clamp | `MD_QUERY_BOUNDS` | lon −80.49 … −73.51, lat 36.51 … 41.49 |
| Server tile/query bounds | `parcel_map.TILE_BOUNDS` / `MAP_QUERY_BOUNDS` | lat 36.5 … 41.5, lon −80.5 … −73.5 |
| MapLibre raster `bounds` | `MAP_TILE_BOUNDS` | `[−80.5, 36.5, −73.5, 41.5]` |

Viewport tests accept the padded camera window `minLon=-80.40`, `maxLon=-74.10`, `minLat=37.00`, `maxLat=40.70`.

### Basemaps, overlays, offline

Basemaps: **Plain** (local only), **Road** (needs online), **Satellite**, optional **Labels** on satellite.

Raster proxies (server fetches; browser talks only to FileMapMD):

- Road: OpenStreetMap
- Satellite / labels / roads overlay: Esri World Imagery and reference layers

GIS overlays: FEMA flood, MD DNR wetlands, USGS contours, MD easements/protected lands. Flood raster min zoom 15. Flood/wetlands/easements can also be stored as local vectors in the county snapshot (`LOCAL_GIS_LAYERS`).

Cache: `{DATA_DIR}/map-tiles/`. Default limit **250 MB** (`FILEMAPMD_MAP_CACHE_MB`). Tiles younger than 7 days are reused unless cache-only/offline. `FILEMAPMD_MAP_OFFLINE=1` forces offline and cannot be turned off from the UI. Cache-only writes `{DATA_DIR}/map-offline`.

**Plain** basemap sets the client `offline=1` flag for tiles (`cacheOnly = st.offline \|\| st.basemap === "plain"`). **Cache only** / forced offline must make **zero outbound requests** from the operator host for map layers. County refresh/polygon/GIS download is rejected while offline.

Status colors (company parcels):

| Status | Color |
| --- | --- |
| Needs review | `#cf3d32` |
| Potential matches | `#d99212` |
| Active or recently issued | `#1d6fd6` (90 days live, 10 days demo) |
| Previous work | `#0d8a64` |
| No company records | `#9aaab0` |

Lot lines use Maryland-flag red (see §7).

Public map/API requests may include the viewed area and **public** tax accounts. They must never include company filenames, folder paths, owner names, or project details.

---

## 6. Indexing, Matching, Ajera & Extraction Pipelines

### Non-destructive indexing

`catalog_folder.py`, `indexer.py`, and `worker.py` read directory listings, names, sizes, and dates. They do **not** move, rename, copy over, or edit originals. Normal scans do not open drawing bytes.

Rules:

- Register canonical UNC paths. Mapped letters (`S:\`) are session-local and fail for workers/IIS.
- Skip symlinks, junctions/reparse points, dot-files, `~$` Office locks, `.tmp` / `.dwl` / `.dwl2` / `.sv$` / `.part` / `.crdownload`, and the active data directory.
- Overlapping canonical roots are rejected. DFS aliases may still collide; operators must avoid them.
- A complete error-free scan marks absent in-scope paths missing. A partial walk (share offline, errors) **keeps** older links and reports an error.
- Scan lease: 120 seconds. Root retry: 60 seconds. Batch size: 100.
- Source interval: 0–10080 minutes (`0` = manual, disables watching). Throttle: 0–10000 ms/file.
- Change watcher coalesces ~2 seconds. Buffer overflow schedules a full scan. Deletions finalize only after a successful full scan.

`worker.py enrich` backfills recognition from stored paths without opening files. Batches of 100. Safe to rerun.

### Path recognition (`recognition.py`, `organization.py`)

Per-source rules: `layout` (`{subdivision}/{section}/{lot}`, literals, `*`), `project_prefix`, `aliases` (`HL=House location`). Layout match beats labels. Type detection checks filename, then folders. Built-in codes include HLP, SP, LGP, SWM, ASB, BND.

Staff corrections to type, project number, and revision are preserved (`document_facts.manual` bits). Inferred values stay separate from edits.

### Matching (`matching.py`)

Suggestions only. Assignment is an explicit review action. Lot alone cannot match a subdivision. Conflicting qualifiers block the lot association. Multiple candidates always need review. Optional auto-assign: exact Maryland tax account, or shared confirmed project number (`match_settings`). Leave those off until the data is trusted.

County parcel suggestions live in `county_match_candidates`.

### Ajera (`ajera.py`)

Import `.csv`, `.xlsx`, `.txt`, `.tsv`. Limits: 8 MiB, 20,000 rows, 80 columns. Preview tokens last 30 minutes.

**Site address and billing address stay separate.**

- Match properties from **site/project address**, **tax account/parcel**, or **subdivision + lot**.
- Store billing address as a labeled clue.
- Never auto-assign a property from a billing address alone.
- Bare `Address` maps to site only when the sheet has **no** billing/client address column.
- Jobs with only a billing address stay in Match review.

Re-importing the same normalized job key **updates** the job. Confident folder names that contain the job number can inherit property + job for files in that folder (`inherit_document`). Later files added to a linked folder inherit the same assignment. Ambiguous folders stay in review. Dismissals persist per folder + job.

### PDF / OCR (opt-in)

Install with **Setup PDF tools.cmd** → `.pdf-venv` + `requirements-pdf.txt`.

Limits (`pdf_task.py`, `pdf_extract.py`, `pdf_index.py`):

- 128 MiB per PDF
- 100 pages
- 120,000 characters
- 240-second subprocess timeout
- One PDF at a time
- Modes: `auto`, `text` (embedded only), `ocr` (force)

OCR: Windows English OCR or Tesseract (`FILEMAPMD_TESSERACT`). Embedded text works without OCR. **Forget** removes live indexed text. Size+mtime unchanged can hide an edit.

### CAD inspection (opt-in, on demand)

Folder scans stay metadata-only. **Inspect drawing** runs `Sitefile.Reader.exe` with a 128 MiB cap and **75-second** timeout, one drawing at a time. The reader does **not** follow Xref paths on disk. Reports compare reference strings to catalog paths only.

**Open in Civil 3D** is operator-workstation only (`FILEMAPMD_ACAD_EXE` optional). The sample library cannot launch Autodesk software.

---

## 7. UI & Visual Design Conventions

Aesthetic: clean, restrained **Matrix.vc + Linear**. Dark charcoal default. Maryland-flag accents.

CSS tokens (`static/style.css`):

- Page/sidebar `#0B0C0E`, surface `#121417`, raised `#181B20`
- Gold `#EAAA00` / `#F2B705`
- Red `#C8102E` / `#D62839`
- White `#F5F6F8`
- Font: Inter / Segoe UI, 13px

Primary nav is only **Map**, **Properties**, **Files**, **Manage**. Manage tabs: **Sources**, **Match review**, **More** (PDF text, Health, Workflows, Pilot, Server). Do not restore a long top-level tool list.

Logo: `static/logo.svg` — quartered Maryland flag (gold and red quadrants, black/white crosses) on charcoal with a gold ring.

Lot lines (`static/map.js`):

| Basemap | Line | Hover | Selected |
| --- | --- | --- | --- |
| Plain | `rgba(214, 40, 57, 0.94)` (`#D62839`) | `#F04455` | `#FF3B4A` |
| Road | `rgba(200, 16, 46, 0.92)` (`#C8102E`) | `#E23A4A` | `#FF3B4A` |
| Satellite | `rgba(255, 77, 90, 0.96)` | `#FF6B76` | `#FF6B76` |

Hover/selected outlines are brighter and thicker. Linked parcels use status-colored fills. Selected public pins use `#C8102E` fill and `#EAAA00` stroke.

Keyboard: `/` focuses search. Search ignores punctuation in parcel IDs and project numbers (`260182` can find `26-0182`).

Staff UI reuses the same logo and dark tokens. Staff map is a local point plot from authorized hits; it does not call the operator map API.

---

## 8. Security, Privacy & Operational Invariants

### Privacy toward public APIs

Maryland Open Data, MD iMAP, FEMA, USGS, OSM, and Esri may see viewed map areas and **public** tax-account identifiers. They must never receive:

- Company filenames or folder paths
- Owner / client names from the catalog
- Project numbers, notes, OCR text, or drawing reports

Calvert single-account lookup sends only county `05`, district, and account. Directory search runs against the local snapshot.

### Operator console

- Bind **loopback only**. Reject unexpected Host/Origin.
- No login. Anyone on that machine has full catalog rights.
- Folder picker runs on the server desktop. The browser sends a token, never a raw path to register.
- Linked downloads check size and mtime against the last scan.
- JSON errors must not include DSN passwords, UNC credentials, or raw database messages (`sitefile_postgres` returns SQLSTATE only).

### Staff portal (fail closed)

- HTTPS required. Windows Authentication required. Anonymous users denied.
- User must be in `FILEMAPMD_STAFF_GROUP` (engineer/admin groups optional). Admin > engineer > reader.
- `FILEMAPMD_STAFF_ROOTS` is an explicit UNC allow-list. Local paths, `\\?\`, reparse points, and paths outside roots are omitted.
- Every candidate is opened with `WindowsIdentity.RunImpersonated` as the employee. Locked or unreadable files disappear. Never substitute the worker account.
- Candidates are unfiltered in `staff_search`; IIS filters after the read check. Batches of **60**. An empty batch can precede a later batch with hits.
- DB login `sitefile_portal` is non-owner, `CONNECT` only, no table ownership, no `BYPASSRLS`, no catalog writes.
- Preferences: RLS on `owner_sid = current_setting('sitefile_identity.sid')` **and** an application ownership predicate. SID comes from the Windows token, never from the browser.
- Audit rows store time, account, role, action, outcome, and returned count (0–60). Search text, paths, and denied-candidate counts stay out of the audit table.
- Portal never downloads originals, never launches apps, never edits engineering records.
- Kerberos double-hop: if IIS and the file server are different hosts, staff search can look empty even when Explorer works. Do not “fix” that by widening grants.

### Demo vs live

`/demo/` and `/api/` use different catalogs, maps, pilots, and PDF workers. Tests assert live parcel lookup cannot see demo accounts.

### No CDN for core assets

Operator MapLibre, CSS, JS, and SVG are served from `static/`. Staff static files are local. Do not add unpkg/jsdelivr/Google Fonts dependencies for core UI.

### Backups

`server_ops.py backup` dumps schema `sitefile` plus managed `files/`. `map-tiles/` is disposable. County snapshots, shares, ACLs, and secrets need separate backups. Ignore `*.partial` folders. Health exit `0` = healthy, `2` = review needed.

---

## 9. Development, Testing & Verification Commands

Work from the repository root. Use `python3` on Linux and `python` on Windows. `-B` skips bytecode writes.

### Python unit tests

```bash
python3 -B -m unittest discover -v
```

Tests create disposable folders and HTTP servers. Folder-picker tests simulate Windows selection. Optional PDF tests need `.pdf-venv`:

```powershell
.\.pdf-venv\Scripts\python.exe -B -m unittest discover -v
```

PostgreSQL integration (disposable database only):

```powershell
$env:SITEFILE_TEST_POSTGRES_DSN = "service=sitefile_test"
.\.venv\Scripts\python.exe -B -m unittest tests.test_postgres -v
```

### JS UI tests

Require Node 22+ and jsdom 26. `package.json` is Git-ignored; install locally if needed:

```bash
npm install jsdom@26
node tests/portal-ui.cjs
node tests/prior-ui.cjs
node tests/staff-phase12.cjs
node tests/phase13-ui.cjs
```

These mount `static/index.html` or `staff/wwwroot/index.html` in jsdom. They do not start the HTTP server.

### Other checks

```bash
python3 -B pilot.py --sample
python3 -B -m unittest tests.test_map -v
python3 -B -m unittest tests.test_filemap_env -v
python3 -B -m unittest tests.test_counties -v
python3 -B -m unittest tests.test_ajera -v
```

Windows / optional:

```powershell
dotnet run --project tests/StaffChecks
dotnet publish .\staff\Sitefile.Staff.csproj --configuration Release --output .\publish\staff
python -B -m unittest tests.test_cad -v
```

`tests/server_drill.py` needs a disposable local PostgreSQL cluster with `CREATEDB`/`CREATEROLE`.

### Local demo server

```bash
python3 -B app.py --port 8765
```

Then open `http://127.0.0.1:8765/` or `http://127.0.0.1:8765/demo/#map`.

Windows: **Start FileMapMD.cmd** (`python -B app.py --open`).

Separate worker:

```powershell
python worker.py run --watch --require-postgres
python app.py --external-worker --open
```

### What to test after a change

| Change | Minimum verification |
| --- | --- |
| Backend / catalog / matching | `python3 -B -m unittest discover -v` |
| Env / branding | `tests/test_filemap_env.py` plus a grep that legacy names still resolve |
| Map, tiles, bounds, MVT | `tests/test_map.py` **and** a real browser or headless check of `/demo/#map`: pan to Garrett, zoom to 13, confirm lot lines, toggle Plain / Road / Satellite, toggle Cache only |
| Operator UI / nav / prior work | The three `node tests/*.cjs` suites, then click Map / Properties / Files / Manage in a browser |
| Staff portal | `node tests/staff-phase12.cjs`; on Windows, `dotnet run --project tests/StaffChecks` |
| Schema | Open SQLite and, if available, PostgreSQL; re-apply staff SQL; confirm search and staff views |
| Ajera | `tests/test_ajera.py` — billing-only rows must not auto-assign |
| Offline | Enable Cache only and confirm map tile handlers refuse upstream fetches |

This environment may lack a desktop browser, .NET, or PostgreSQL. Run every suite that the machine can run, and say what could not be verified.

---

## 10. Common Pitfalls & Gotchas for Agents

1. **jsdom has no WebGL.** `mapWebGLAvailable()` is false, MapLibre does not start, and the 2D Canvas fallback must still draw, select parcels, and pass UI tests. Do not delete `mapDraw` / `mapEnsureCanvasFallback`.

2. **Keep SQLite and PostgreSQL aligned.** New tables belong in the module `SCHEMA` that `library.full_schema()` concatenates. Update `_translate` for dialect SQL. Update `staff/search-view.sql` if staff must see the new fields. Bump practices carefully: current SQLite `user_version` is **5**.

3. **Do not resurrect `postgres.py`.** Import `sitefile_postgres`. Schema name stays `sitefile`.

4. **Preserve branded fallbacks.** Read settings through `filemap_env.setting`. Accept `#calvert`, `/api/calvert/*`, `X-Sitefile`, `SITEFILE_*`, `FILEMAP_*`, `Sitefile-*` tasks, and Civil 3D `SITEFILE`/`FILEMAP` commands.

5. **Never cache partial or failed MVT/JSON parcel tiles.** Write cache files only when `complete` is true. A 502 must not poison `map-tiles/`.

6. **Do not cap features per MVT tile.** Statewide zoom-13 lot lines depend on returning every intersecting polygon. Tests forbid `PARCEL_MVT_LIMITS`.

7. **Keep Western Maryland in bounds.** Camera window is −80.4…−74.1 / 37.0…40.7. Server tile bounds are wider. Viewport queries for Garrett must not raise a range error.

8. **Baltimore City ≠ Baltimore County.** Codes `03` vs `04`, slugs `baltimore-city` vs `baltimore-county`. Resolve city aliases first. The bare alias `baltimore` is county.

9. **Alphanumeric accounts are valid** outside Calvert / Charles / St. Mary's. Do not force every account through Calvert’s `DD-AAAAAA` regex.

10. **Ajera billing addresses are not job sites.** Matching uses site address, parcel, or subdivision+lot only. Folder inheritance happens only after a confident job↔folder link.

11. **Offline / Cache only / Plain basemap must not call public tile servers.** `FILEMAPMD_MAP_OFFLINE=1` is sticky. County downloads are blocked while offline.

12. **Indexing is metadata-only and non-destructive.** Do not hash or rewrite linked DWGs during a scan. PDF/CAD extraction is opt-in and on demand.

13. **A partial SMB walk must not mark the tree missing.** Missing flags require a complete successful scan.

14. **Staff search is fail-closed.** Empty results can mean permission, lock, Kerberos, or UNC allow-list problems. Do not return unchecked candidates. Do not grant `sitefile_portal` table ownership.

15. **Demo and live catalogs are separate.** `apiBase` depends on `/demo/`. Do not point demo UI at `/api/`.

16. **Operator static files must be listed in `app.py` `ASSETS`.** MapLibre lives under `static/vendor/`, not a CDN.

17. **POST requests need the local header.** Operator accepts `X-FileMapMD` or `X-Sitefile`. Staff requires `X-Sitefile: 1`. Keep sending `X-Sitefile` from current clients unless you update every caller and test.

18. **County snapshots are per operator host** and independent of SQLite vs PostgreSQL. After migration, refresh directories on the new host.

19. **`data/` inside the repo is Git-ignored and easy to destroy.** Prefer `FILEMAPMD_DATA_DIR` outside the tree for real libraries.

20. **Mapped drive letters are not source roots.** Use UNC paths everywhere: worker, staff roots, Civil 3D copy-path.

21. **Staff portal and CAD projects still use `Sitefile` assembly names.** Renaming them breaks deploy docs, NETLOAD paths, and scheduled expectations.

22. **Health routes are `#health`, `#duplicates`, `#revisions`.** They live under Manage → More → Health.

23. **Map hash `#map/{slug}/{account}`** selects a parcel. County directory hashes use `#county/{slug}/{account}` with accounts matching `\d{2}-[A-Za-z0-9]{4,18}`.

24. **Public directory refresh must keep the previous snapshot** if the network fails or validation fails. Readers keep using the last successful commit.

25. **Do not send catalog secrets or private paths to Maryland, MD iMAP, or basemap providers.** Tile fetches happen on the operator server; the browser only requests `/api/map/...`.

When in doubt, read the module docstring, the matching test file, and the specialized `*.md` guide before changing behavior.

See [Phase 13](PHASE13.md) for assignment history, staff report grants, county scan progress, jurisdiction metadata and parcel geometry upgrades.
