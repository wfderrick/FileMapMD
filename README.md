# Sitefile

Sitefile catalogs engineering files across project folders and Windows network shares. Existing Civil 3D drawings and their external references stay together. Run the local operator console with SQLite and Python, or use PostgreSQL with a background worker and a separate Windows staff search site.

**Start here:** [User and Installation Guide](USER_AND_INSTALLATION_GUIDE.md). It covers everyday use for office staff and full installation for whoever maintains the app. It supersedes [Overview and Installation Guide Beta.md](Overview%20and%20Installation%20Guide%20Beta.md). Specialized deep-dive notes remain in the documents linked below.

**Start with a small test project.** The local console has full catalog access. Keep it on a trusted administration machine. See [Recognition and property organization](ORGANIZATION.md), [Read-only pilot](PILOT.md), [Network pilot](NETWORK.md), [PostgreSQL migration](POSTGRES.md), [Windows staff search](staff/README.md), and [Calvert property lookup](CALVERT.md).

**Upgrading a library?** Back up first and stop older workers. Starting this version upgrades the schema. For legacy records run `python -B worker.py enrich` with the library's settings, then rescan registered sources to refresh suggestions. See [the upgrade guide](ORGANIZATION.md#upgrade-an-existing-library).

## Phase 12 · Prior work near this lot

Open a property, an assigned document or a parcel on the map and choose **Prior work near this lot**. For a quick walkthrough, use [sample property 1](http://127.0.0.1:8765/demo/#property/1) after starting the operator app. Review the job on **This lot**, then switch to **Nearby** and adjust the radius. The project list keeps the two locations separate.

- **Expected files** shows what's on file for each job. Edit the checklist to fit the contract. A single confirmed issue opens directly from the checklist. When several issued files could apply, review the set.
- **Confirm issue** records a decision about the exact catalog revision. Check the original issue record first. A new revision, a detected change to a linked file or a change to its filing details requires another review.
- **File relationships** pairs a drawing with its PDF or links separate revisions. Open the originals to verify suggestions before confirming them. CAD reference checks use the existing drawing inspection report.
- **Staff** can save searches and watch for changes under their Windows account. The permission-filtered result map, metadata details and CSV export use the current batch. Engineers and administrators can also explore nearby work from a readable file. See the [staff guide](staff/README.md).

**Upgrade** the operator and worker together. First launch builds a property and project index and associates available county points with property records. For IIS, apply the updated staff SQL scripts in order before publishing the new portal. Use the [Phase 12 walkthrough and pilot checks](PHASE12.md) and [deployment instructions](DEPLOYMENT.md).

## Phase 11 · Map and search reliability

These Phase 11 controls are in the private operator console. Back up the catalog, stop the operator and worker, then start the updated operator before restarting the matching worker version. The first launch adds tables, an alias column and indexes. Allow time for index creation on a large library. Refresh any open browser tabs.

- **Find the right parcel.** Under **Properties → Property map → Layers & Counties**, select downloaded counties. Results, bookmarks, lot outlines, nearby work and company property links carry both county and account. Old links containing only a local account open Calvert. A file containing only a local tax number needs county verification in Match review. The map narrows the property list to the visible area before reading document history.
- **Check the date.** Blue indicates a confirmed active project or an issue date within 90 days (10 in the demo). Scanning, editing or extracting text from an undated file does not make it recent. Under **Sources → Workflows**, watch a project number and choose **Active project**, **Closed project** or **Use issue dates**. This applies across the catalog and survives removal of the watch. Choose **Use issue dates** to reset it. Review issues and pending matches take precedence over activity.
- **Save and export.** Properties, individual property document lists, Civil 3D and Starred retain their search scope. Re-save older searches if the original view was missing. **Export CSV** shows the current match count. The download includes all matching rows from one query, and its filename shows the actual row count. These counts can differ if indexing continues between viewing and exporting. Large exports use temporary disk space before downloading.
- **Review changes.** Choose a source by name, property or project to watch. **View files** lists affected documents. **Mark seen** clears unread updates. Missing files, failed PDF jobs and pending property matches remain visible until resolved. Watches and acknowledgments are shared in this operator library.
- **Use local names.** Preview a subdivision alias before saving. An optional county limits expanded search results and matching suggestions. Literal search results are retained. Each abbreviation has one rule, so review any replacement shown. Search updates immediately. Rescan the affected sources to recompute suggestions for existing files.

## Phase 10 · Advanced search & workflow automation

Pin common queries using **Save search** on Documents or Properties, export filtered tables with **Export CSV** (formula-injection safe), and manage **Watchlists & alerts**, **Saved searches**, and the **Subdivision alias dictionary** (e.g., `CRE` → `Chesapeake Ranch Estates`) under **Sources → Workflows**. **Match review** also filters by confidence, source, and text.

## Phase 9 · Interactive property map

Open **Properties → Property map** to explore Calvert, Anne Arundel, Prince George's, Charles and St. Mary's counties. Start with the Calvert directory or try [the sample map](http://127.0.0.1:8765/demo/#map). In online mode **Layers & Counties** shows each directory's refresh date and offers downloads and refreshes.

**Plain** uses local data only. For a persistent library setting, open **Offline & cache** and select **Cache only for this library**. Administrators can force this with `SITEFILE_MAP_OFFLINE=1` before startup. This prevents new external map fetches and county refreshes. Road requires online mode. Cached satellite images, labels, GIS overlays and lot shapes may be missing or out of date. A blank overlay does not establish that a feature is absent.

Online Road (OpenStreetMap), Satellite (Esri), FEMA flood zones, MD DNR wetlands, USGS contours, protected lands and Maryland iMAP lot lines are loaded on demand. Requests can disclose the viewed area and public tax accounts to providers. Public basemap bulk downloads are disabled. The local `map-tiles/` cache defaults to 250 MB (`SITEFILE_MAP_CACHE_MB`). Online requests renew entries older than seven days. County directories have a separate manual refresh.

Click a dot or boundary to inspect the record, documents and neighbors. Green marks prior work, blue indicates activity, yellow indicates potential matches, red indicates review issues and gray indicates no known work. Treat GIS boundaries as reference information. Check the linked survey or recorded plat for boundary work.

## Phase 8 · Windows server pilot

Open **Sources → Server** for the connected catalog's deployment checks and IT guide. The [deployment runbook](DEPLOYMENT.md) covers roles, auditing, PostgreSQL backup and restore, incremental monitoring and startup tasks. Employees use the separate IIS portal. Keep the local console private.

## Open the library

Double-click **Start Sitefile.cmd** in this folder. Keep its console open while using the library. To stop the server cleanly, press Ctrl+C there.

Alternatively, run the following from the repository with Python 3.11 or later and SQLite FTS5.

```powershell
python app.py --open
```

The default address is [http://127.0.0.1:8765/](http://127.0.0.1:8765/). If the port is occupied, use `python app.py --open --port 8770`. The desktop folder picker uses Python's Tk support. The command-line scanner works without Tk.

### Try the sample

Open [the sample library](http://127.0.0.1:8765/demo/) or select **Explore sample library** on the empty home screen. It includes eight fictional properties, 24 stored files and five additional linked drawings in separate sample folders. Open **Sources → Health** to compare duplicates and revisions. Then open **Sources → Match review**. Check a proposed address against the drawing path and select **Assign**. Return to **Sources** and select **Files** on that source to see the assignment. Rescan the source to verify that the assignment stays in place. Choose **Exit** to return to the local library.

The sample runs in a separate temporary directory. Use fictional data only. Sample changes last until the server stops. The sample drawings are illustrative only and must never be used for construction.

## Search Calvert County

Under **Properties → Calvert County directory**, search public accounts by address, tax account, lot, plat or legal description. Try **Avondale lot 5 section 8** or an eight-digit account. Search uses a local copy of Maryland Open Data. If it is empty, choose **Download directory**. Use **Refresh directory** to check for updates.

Open a row to review its acreage, coordinates and company history. Existing Calvert accounts link to the company property. Choose **Add to properties** for a new project, then rescan registered sources for suggested matches. The [sample directory](http://127.0.0.1:8765/demo/#calvert) uses fictional accounts. See [Calvert records and refresh instructions](CALVERT.md).

## Work with Civil 3D drawings

Open **Documents → Civil 3D drawings** to find DWGs and DXFs. Select **Inspect drawing** to save a preview and searchable drawing properties, layer names, attributes, text and references. Open the [sample drawing library](http://127.0.0.1:8765/demo/#cad) and choose **Try sample DWG**. See [Civil 3D setup and limitations](CAD.md) for the optional Windows reader, opening linked originals and the Civil 3D 2025 search palette.

## Search inside PDFs

Run **Setup PDF tools.cmd** on the worker computer and restart Sitefile. In [Sources → PDF text in the sample library](http://127.0.0.1:8765/demo/#pdf), select **Try sample PDF**. After indexing, search for **Seawall** on page 1 and **Kingfisher** on the scanned second page. Open a result to compare the extracted text with the original.

PDF processing is opt-in. Index one document from its details, queue a small batch or watch new and changed PDFs from one source. The worker reads files locally and stores extracted text in the catalog. See [PDF setup, scheduling and limits](PDF.md).

## Try a read-only pilot

Open **Sources → Pilot**. Run the 1,000-file simulation or choose an approved project folder in the local library. Compare initial and repeat scans, check repeated names and long paths, then save a report. The test uses a disposable SQLite catalog. To run independently of the operator console and scheduled worker, use `python -B pilot.py --sample`. See [PILOT.md](PILOT.md) for limits and the server workflow.

## Import an Ajera job sheet

Open **Sources → Workflows** and choose a Deltek Ajera project or billing export (`.csv` or `.xlsx`). Preview the detected columns, correct any mapping, then import. Re-importing the same job or project number updates the existing record.

Sitefile matches properties only from a site/project address, tax account or parcel, or subdivision and lot. A client billing address is stored as a labeled clue and is never used to auto-assign a property. After import, project folders whose names contain a confident job number inherit that property for the files inside. Ambiguous folders, partial matches, and billing-only jobs appear under **Match review** so staff can assign the whole folder in one step.

## Index shared project folders

1. Open **Sources → Add source** and select a project folder. Give the source a name. For a server pilot, use a UNC share path the worker can read.
2. Set a rescan interval and any exclusions or extensions. Zero minutes means you start each scan manually. Choose **Start indexing**. The worker scans while the console runs. See [NETWORK.md](NETWORK.md) for unattended operation.
3. Create a property from an address, parcel ID, or the optional **Look up a Calvert County account** button. Run another scan if you added a property after a scan began.
4. Open **Match review**. Only an operator can accept a suggestion. **Files** filters the document list to one source. Use **Copy path for Civil 3D** in the drawing details to open the original from its project tree.

## Start a project

1. Under **Properties**, choose **Add property**. Use an address, parcel ID, or a subdivision and lot. Add city, state, county, owner or client, and other details as available.
2. Open that property and select **Add files**. Choose one of the two storage methods below. You can also create a property during intake or leave files unassigned.
3. For new work, record the project number, document type, issue date, and revision. Search will pick up those details immediately. For scans, Sitefile suggests a type from each filename. Open a result and select **Edit** to correct or supplement it.

| Storage method | When to use it | What Sitefile keeps |
| --- | --- | --- |
| **Link a folder** | Existing folders, large archives, CAD projects with external references | A searchable path for each eligible file, its size and modification time, plus catalog details. Each original stays where it is. |
| **Add files** | Issued drawings, standalone files, reports, or packaged deliverables | A private copy of each uploaded file and any revisions you add. The original filename is restored on download. |

### Link a folder once

From **Add files → Link a folder**, choose a project folder in the Windows picker. Check the path, file count, and sample paths before selecting **Link files**. Start with a small, representative project. An optional property assignment applies to every new file in the scan, so leave it blank when scanning multiple properties together. Creating a property saves that record immediately.

The scan includes subfolders and common CAD, survey, GIS, office, image, and archive formats. It skips symlinks, junctions, the active library data directory, dot-prefixed names, temporary files, and common lock files. The current extension list is in `catalog_folder.py`. Review any errors in the console.

- Repeating a scan refreshes size and modification time. It preserves edited details and assignment. Paths are indexed in batches of 100 so an interrupted import can be rerun.
- One-time links have no schedule. Register the folder in **Sources** to enable recurring scans. A missing file keeps its record. A move or rename creates a new path on the next scan. Restore the old path to use an old link.
- A linked drawing is always a reference to the live file. A change in size or modification time blocks downloading until a rescan. These checks do not establish that the bytes are identical.
- Keep the source accessible. For CAD with Xrefs, use the original project tree in your CAD application. The details panel shows the source path. Downloading one drawing does not collect its references. To preserve a self-contained set, upload a ZIP with the full folder structure and dependencies.

**Link Folder.cmd** is an alternative Windows shortcut. For repeatable jobs, preview a folder first with the following command, replacing the example path.

```powershell
python catalog_folder.py "D:\Projects\Example"
```

To save links, add `--apply`. To assign new links to one existing property, use its **Library ID** from the property page. For example, if the ID is 12, run

```powershell
python catalog_folder.py "D:\Projects\Example" --property-id 12 --apply
```

Use `--verbose` for individual paths or `--all-files` for unusual extensions. Refresh the browser after a command-line import. Run the scanner only on folders you intend to catalog.

### Store copies and revisions

Drag files into **Add files** or pick them from disk. Multiple files share the form details and use their filenames as titles. The maximum per upload is 4 GiB. Empty files are rejected. File data streams to disk in chunks. The application checks SHA-256 as each file arrives and rejects identical uploads already stored for the same property, including earlier versions. Unassigned files share one duplicate check.

Open a stored copy and choose **Add revision** to retain earlier files. The latest version is the default download. Each earlier revision has its own download link. Metadata edits apply to the document. The revision label in the edit form belongs to the latest file.

## Find and retrieve documents

- Search by subdivision, lot, section and block. Property pages show project counts and document history, including earlier uploads. Use **Sources → Health** to find missing, unassigned, and unclassified files. Each drive can have its own [recognition rules](ORGANIZATION.md#set-up-each-drive).
- Press **/** to focus search. Combine word prefixes from the address, parcel, owner, project number, title, category, tags, notes, filenames, revision labels, linked path or indexed PDF text. Parcel IDs and project numbers are also indexed without punctuation. For example, **260182 grading** matches the sample project **26-0182**.
- Narrow results by document type, file format, storage method, exact project number, document date range, or unassigned status. Use the star to keep frequently used files together.
- Open a title to see details. Select **Preview** for PDF, JPEG, PNG, or WebP when supported by the browser. Download other formats and use their native programs. CAD bytes are preserved. For CAD previews, use **Inspect drawing**. Use the original application for editing.

## Storage, backup, and local access

The default `data/` folder is inside this repository and excluded from Git. The SQLite database contains property information, metadata, original paths, saved drawing reports and any indexed PDF text. The `files/` subfolder holds extensionless stored versions. Keep both together. Git operations that remove ignored folders can destroy this data. Do not commit, publish, or sync private library files with source code.

For a permanent library, choose a protected local directory outside the repository before loading real files. Set `SITEFILE_DATA_DIR` for both application and scanner, or pass the same `--data-dir` to each. Pointing to a different directory opens a separate library. To move an existing one, stop the server and copy the entire folder first. Keep the SQLite database on local disk. A linked project folder can be on an accessible drive.

1. Stop the server and any scans. Copy the entire active data directory, including all database sidecar files, to approved backup storage. Back up linked project folders separately.
2. To test a restore, copy the backup into a separate local folder. Run `python app.py --open --port 8770 --data-dir "D:\RestoreTest"`, adjusting the path.
3. Check a property, a stored revision, and a linked path before relying on that backup.

The Python operator console listens only on this machine. It has no user accounts, role-based permissions, file encryption, malware scanning, or audit trail. Anyone with local access to this service may read and change the catalog and download files. Use a trusted workstation and trusted files. Do not expose the server to a network or run it as a company-wide service. Use the separate staff portal for team access.

## Development

Run `python -B -m unittest discover -v` from the repository root. Tests create disposable folders and HTTP servers. Folder-picker tests simulate the Windows selection.

- `cad_tools.py` connects drawing inspection, reference status and workstation launching to the library. The optional .NET components live in `cad/Reader` and `cad/Palette`.
- `prior_work.py` groups assigned work, reviews file relationships and tracks confirmed issues. `property_coordinates.py` indexes matching county coordinates for the staff portal.
- `parcel_map.py` builds the cached offline spatial index, status classifications, and Haversine neighboring-property search for the interactive map (`static/map.js`, `static/map.css`).
- `maryland.py` maintains a separate searchable county snapshot and relates it to company records by tax account.
- `pdf_index.py` manages the content queue. `pdf_task.py` runs `pdf_extract.py` and `ocr_engine.py` in a separate process. Run `.pdf-venv\Scripts\python.exe -B -m unittest discover -v` to include the optional PDF tests.
- `library.py` owns the schema, search index, metadata, file storage, and revision history.
- `indexer.py` and `worker.py` handle repeat scans. `matching.py` manages proposed links. `sitefile_postgres.py` is the active optional database adapter.
- `recognition.py` interprets paths, `organization.py` tracks recognized values, corrections and version history, and `health.py` reports coverage, potential duplicates and revisions.
- `pilot.py`, `pilot_engine.py` and `pilot_sample.py` run bounded tests and generate disposable fixtures.
- `ajera.py` imports Ajera job sheets, resolves site/parcel matches, and links confident project folders.
- `app.py` serves the local browser UI and JSON endpoints. `static/` contains plain HTML, CSS, JavaScript, and original SVG artwork.
- `catalog_folder.py` handles scanning and CLI imports. `folder_import.py` handles native selection and confirmation from the browser.
- `demo.py` builds fictional PDFs, DXF linework, and CSV files in the separate sample library.
