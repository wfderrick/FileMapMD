<p align="center">
  <img src="static/logo.svg" alt="FileMapMD" width="72" height="72">
</p>

# FileMapMD

FileMapMD catalogs engineering files across project folders and Windows network shares. Existing Civil 3D drawings and their external references stay together. Run the local operator console with SQLite and Python, or use PostgreSQL with a background worker and a separate Windows staff search site.

**Start with a small test project.** The local console has full catalog access. Keep it on a trusted administration machine. Everyday staff steps, pilot setup, and the full Windows Server installation are in this README. Specialized notes remain in [ORGANIZATION.md](ORGANIZATION.md), [PILOT.md](PILOT.md), [NETWORK.md](NETWORK.md), [POSTGRES.md](POSTGRES.md), [staff/README.md](staff/README.md), and [MARYLAND.md](MARYLAND.md).

This README is the main guide for **FileMapMD**, the company catalog for engineering project files. It is written for two groups at once:

- **Office staff** — engineers, project managers, surveyors, drafters, and office or admin staff — who need to find a property, open a drawing, or review a job.
- **Whoever installs and maintains FileMapMD** — a tech-savvy staff member or IT administrator — who needs exact commands, paths, and server settings.

Everyday steps use plain language. Technical details stay in the installation, server, and troubleshooting sections so they are easy to find.

This guide matches the current operator console: **Map**, **Properties**, **Files**, and **Manage**. Specialized deep-dive documents stay in place and are linked from the relevant sections.

---

## Contents

1. [What FileMapMD is (in plain English)](#1-what-filemapmd-is-in-plain-english)
2. [Everyday user guide (for staff)](#2-everyday-user-guide-for-staff)
3. [Quick-start and pilot installation (single Windows PC)](#3-quick-start-and-pilot-installation-single-windows-pc)
4. [Full office / server installation](#4-full-office--server-installation-windows-server--multi-tb-smb-shares)
5. [Technical troubleshooting and maintenance](#5-technical-troubleshooting-and-maintenance)
6. [Plain-English glossary](#6-plain-english-glossary)
7. [Where to go next](#7-where-to-go-next)
8. [Large-library capacity notes](#8-large-library-capacity-notes)
9. [Development](#9-development)


**Upgrading from FileMap or Sitefile.** FileMapMD is the Maryland-focused name for this catalog. Existing `FILEMAP_*` and `SITEFILE_*` environment variables, scheduled task names such as `Sitefile-Worker`, the PostgreSQL `sitefile` schema, and internal modules such as `sitefile_postgres.py` continue to work. New setups should use `FILEMAPMD_*` variables and **Start FileMapMD.cmd**. If more than one name is set, `FILEMAPMD_*` wins, then `FILEMAP_*`, then `SITEFILE_*`.

The operator console uses a dark appearance by default, with Maryland flag gold and red accents. Property data can be downloaded for all 24 Maryland jurisdictions: the 23 counties plus Baltimore City.

---

## 1. What FileMapMD is (in plain English)

FileMapMD is a **search catalog** for the project files your firm already keeps on Windows shared drives. It does **not** replace File Explorer, Civil 3D, or the shared drives.

Think of it as a card catalog in a library:

- The **original drawings, PDFs, surveys, and reports stay in their folders**.
- FileMapMD writes a **card** for each file: name, folder path, size, date, project number, property, and (when you ask) searchable PDF text or drawing notes.
- When you find a file, you open the **original** from its project folder. For CAD work, that keeps external references together.

FileMapMD **does not move, rename, copy over, or edit** the original project files during indexing. Linked drawings stay live references. If a linked file later changes size or date, FileMapMD asks you to rescan before treating the old record as current.

### Two ways people use FileMapMD

| Who | What they open | What they can do |
| --- | --- | --- |
| **Operator / administrator** | The local console at [http://127.0.0.1:8765/](http://127.0.0.1:8765/) after **Start FileMapMD.cmd** | Full catalog: add sources, match files to properties, import Ajera job sheets, inspect drawings, run pilots |
| **Staff / employees** | The separate IIS **staff search** site | Search only files their Windows account can already open. Copy a path into Civil 3D or File Explorer. No catalog edits |

The local operator console has **no user accounts**. Anyone who can use that computer can read and change the catalog. Keep it on a trusted administration machine. Give employees the staff search site, not the operator console.

### How the pieces fit together

```mermaid
flowchart LR
    subgraph Staff["Staff workstations"]
        Browser["Web browser"]
        CAD["Civil 3D / File Explorer"]
    end

    subgraph Operator["Trusted operator PC or server"]
        Console["Operator console\nStart FileMapMD.cmd\nport 8765, this computer only"]
        Worker["Background worker\nworker.py"]
        Catalog[("Catalog\nSQLite for a pilot\nPostgreSQL for the office")]
    end

    subgraph IIS["Windows staff portal"]
        Portal["IIS + Windows sign-in\nstaff/"]
    end

    subgraph Shares["Existing Windows shares"]
        Files["\\\\server\\share\\Projects\nOriginal files stay here"]
    end

    Console --> Catalog
    Worker -->|"Read names, sizes, dates"| Files
    Worker --> Catalog
    Browser -->|"HTTPS + Windows sign-in"| Portal
    Portal -->|"Read catalog views"| Catalog
    Portal -->|"Live read check as the employee"| Files
    CAD -->|"Open the original"| Files
```

A simpler picture of the same idea:

```text
  Original project files          FileMapMD catalog              People
  (shared drives)                 (search index)                (browser)
  ------------------------        -------------------           --------
  \\FILESERVER\Surveys\...   -->  file name, path, size   -->  Map / Properties / Files
  \\FILESERVER\Design\...         property, project no.        Staff search (IIS)
                                  optional PDF / CAD text      Copy path → Civil 3D
```

### What FileMapMD keeps, and what it leaves alone

| Action | What happens to the original files |
| --- | --- |
| Register a folder under **Manage → Sources** | FileMapMD reads folder listings, file names, sizes, and dates. Originals stay put. |
| **Add files** (upload) | FileMapMD stores a **private copy** in its own data folder. Your original on disk is unchanged. |
| **Inspect drawing** or PDF text | FileMapMD reads that one file to extract notes. It does not rewrite the drawing or PDF. |
| Staff search | The portal never downloads the original. Staff copy the path and open the file themselves. |

---

## 2. Everyday user guide (for staff)

This section is for people who use FileMapMD to find work. You do not need to install anything if an administrator already started the program and sent you a link.

### 2.1 Open FileMapMD

**If you are the operator on the administration computer**

1. Double-click **Start FileMapMD.cmd** in the FileMapMD folder.
2. Leave the black console window open while you work.
3. The browser should open [http://127.0.0.1:8765/](http://127.0.0.1:8765/). If it does not, paste that address into the browser.
4. To stop FileMapMD cleanly, click the console window and press **Ctrl+C**.

**If you are staff using the company search site**

1. Open the HTTPS address IT gave you (for example `https://filemap.company.local`).
2. Windows signs you in with your normal work account.
3. Search, then choose **Copy path** and paste the path into Civil 3D or File Explorer.

Staff search is described in [Staff search site](#26-staff-search-site) and in [staff/README.md](staff/README.md).

### 2.2 The four main screens

The left-hand menu has four items:

| Menu item | What it is for |
| --- | --- |
| **Map** | Find a parcel on a Maryland county map, see whether the company has prior work there, and open nearby jobs. |
| **Properties** | Search company property records by address, subdivision, lot, parcel ID, or owner. Open a property to see its documents. |
| **Files** | Search every cataloged document. Tabs: **All files**, **Drawings**, **Starred**. |
| **Manage** | Operator tools. **Sources** and **Match review** sit up front. **PDF text**, **Health**, **Workflows**, **Pilot**, and **Server** are under **More**. |

The search box at the top is available on Map, Properties, and Files. Press **/** to jump to search. Combine words, for example `Willow site` or `260182 grading`. Parcel IDs and project numbers also match without punctuation, so `260182` can find project `26-0182`.

On an empty library, the home screen offers **Explore sample library**. The sample uses fictional properties and files. Changes there disappear when FileMapMD stops. Sample drawings are for practice only and must never be used for construction.

### 2.3 Find a property

You can reach the same job in several ways. Use whichever detail you already have.

#### Search by address, owner, parcel, or project number

1. Open **Properties**.
2. Type an address, owner or client name, parcel or tax ID, subdivision, or lot.
3. Open the property. The page shows **Library ID**, parcel details, document counts, and **Document history**.
4. Use **Prior work** to compare jobs on this lot with nearby work.

On **Files**, the same search box also looks at filenames, notes, revision labels, folder paths, and indexed PDF text.

#### Click the parcel map

1. Open **Map**.
2. If the map is empty, open **Layers & Counties**, find any Maryland jurisdiction, and choose **Download**. FileMapMD can cache all 24 jurisdictions locally: Allegany, Anne Arundel, Baltimore County, Baltimore City, Calvert, Caroline, Carroll, Cecil, Charles, Dorchester, Frederick, Garrett, Harford, Howard, Kent, Montgomery, Prince George's, Queen Anne's, St. Mary's, Somerset, Talbot, Washington, Wicomico, and Worcester. The county list shows download progress and which counties are already saved on this computer.
3. Search with **Find address, tax account, lot, or subdivision on map…**, or click a dot or lot outline.
4. The side panel shows the county record, company properties, and documents. Choose **Prior work near this lot** to review this lot and nearby jobs.

Map colors:

| Color / label | Meaning |
| --- | --- |
| **Previous work** (green) | The company has cataloged work on this parcel. |
| **Active or recently issued** (blue) | A confirmed active project, or an issue date within 90 days (10 days in the sample). Scanning a file does not make it “recent.” |
| **Potential matches** (yellow) | FileMapMD has a suggested property match waiting in **Match review**. |
| **Needs review** (red) | Something needs a person: a missing file, a conflict, or another review issue. |
| **No company records** (gray) | No known company work on this parcel yet. |

Treat county lot lines as **reference information**. For boundary work, check the survey or recorded plat.

The interactive map uses GPU-accelerated MapLibre GL JS, vendored under `static/vendor/` so Plain view and Cache only mode stay fully offline. Map backgrounds: **Plain** uses local data only. **Road** needs online mode. **Satellite** can show **Labels**. Turn on **Lots** to see parcel outlines when zoomed in. **Layers & Counties** can also show flood zones (FEMA), wetlands (MD DNR), contours (USGS), and easements (MD). Online map requests can disclose the viewed area and public tax accounts to those public map providers. For a library that should stay local, open **Offline** and select **Cache only for this library**.

#### Maryland county lookup

1. Open **Properties → County directory**.
2. Pick any of the 24 Maryland jurisdictions from the county menu.
3. If that directory is empty, choose **Download directory**. Later, use **Refresh directory**.
4. Search by address, tax account, lot, plat, or legal description. Examples: `Avondale lot 5 section 8`, or an eight-digit Calvert account.
5. Open a row to review acreage, coordinates, and company history.
6. If the company already has that tax account, the record links to the company property. Otherwise choose **Add to properties**, then rescan registered sources so FileMapMD can suggest matches.

When adding a property by hand, **Properties → Add property** also offers **Look up a Calvert County account**. Enter the two-digit district and six-digit account. FileMapMD sends only those numbers to Maryland Open Data. Review the returned address before saving.

The county directory and map can download, search, and plot property data for every Maryland county and Baltimore City. Directory refresh, map layers, and Calvert single-account lookup are in [MARYLAND.md](MARYLAND.md). Older Calvert-only links still open [CALVERT.md](CALVERT.md).

#### Prior work near this lot

Open a property, an assigned document, or a parcel on the map, then choose **Prior work near this lot** (on a property page the button is labeled **Prior work**).

- **This lot** shows jobs already tied to this property.
- **Nearby** shows jobs on neighboring parcels. Adjust the radius. Nearby work never fills a gap on this lot.
- **Expected files** is a checklist for the job. Edit it to match the contract.
- **Confirm issue** records that a specific catalog revision was issued. Check the original issue record first. A new revision needs another review.
- **File relationships** can pair a drawing with its PDF. Confirm suggestions after opening the originals.

A blank nearby search does **not** prove the company never worked in that area. Coordinates can be missing, and sources can be offline. Walkthrough: [PHASE12.md](PHASE12.md).

### 2.4 Browse and open documents

1. Open **Files**.
2. Search, or use the filters: document type, file format, **Filters** (source, storage, catalog health, PDF text, dates, exact project number, **Unassigned only**).
3. Click a title to open **Document details**.
4. Use **Preview** for PDF, JPEG, PNG, or WebP when the browser can show them. Download other formats and open them in their usual programs.
5. For a linked file, the details panel shows **Source path** and **Copy path for Civil 3D**. Paste that path into Civil 3D so the drawing opens from its project folder with references intact.

Useful details on a file:

| What you see | What it means |
| --- | --- |
| **Unassigned** | The file is in the catalog but not yet tied to a property. |
| **Linked file** | FileMapMD points at the live original on a drive or share. |
| **Stored copy** | FileMapMD kept its own copy when someone used **Add files**. |
| **File size** | Size recorded at the last scan or upload. |
| **Revision** | The revision label saved on the document, such as `A` or `02`. |
| **Missing** | A complete scan of that source no longer found the file at the old path. The catalog record remains. |
| **Detected from name and path** | Suggestions FileMapMD inferred from the filename and folders. Open **Edit** to correct them. |

**Add files** uploads copies (up to 4 GiB each). **Add files → Link a folder** indexes a folder in place. One-time links have no schedule. For recurring scans, register the folder under **Manage → Sources**.

Star a file to keep it on **Files → Starred**. **Save** stores the current search. **Export CSV** downloads the matching rows.

### 2.5 Import an Ajera job sheet and review folder matches

Use this when accounting exports a Deltek Ajera project or billing list and you want those jobs tied to the right site folders.

#### Why billing addresses stay separate from site addresses

Ajera often stores two addresses for one job:

- The **site / project address** is where the work happens (the lot, the building, the survey).
- The **billing address** is where invoices go (often the client’s office, sometimes in another town).

If FileMapMD treated the billing address as the job site, drawings could be filed under the wrong property. A client office in Annapolis is not the lot in Calvert County. FileMapMD therefore:

- Matches properties only from a **site/project address**, a **tax account or parcel**, or a **subdivision and lot**.
- Stores a billing address as a labeled **clue**.
- Never auto-assigns a property from a billing address alone.

Jobs that have only a billing address appear in **Match review** so a person can pick the real site.

#### Import the sheet

1. Open **Manage → More → Workflows**.
2. Under **Ajera job sheet**, choose a `.csv` or `.xlsx` file (`.txt` and `.tsv` are also accepted).
3. Choose **Preview sheet**.
4. Check the detected columns. Correct any mapping. The job number is required. Site fields are labeled **Site / project address**. Billing fields are labeled **Billing address (not used for matching)**.
5. Review the sample rows, then choose **Import jobs**.
6. Re-importing the same job or project number **updates** the existing record. It does not create a duplicate job.

After import, FileMapMD looks for project folders whose names contain a confident job number. When that job is already tied to a property, files inside the folder **inherit** that property and job number. Later files added to a linked folder inherit the same assignment.

Ambiguous folders, partial name matches, and billing-only jobs stay in review. Use **Match folders** on the Workflows page to run the folder check again after a scan.

#### Confirm a whole folder in Match review

1. Open **Manage → Match review**.
2. Find **Ajera folder suggestions**. The caption reads: *Assign a project folder once. Files inside inherit the property and job number. Billing-only rows stay in review until you pick a parcel.*
3. Check the folder path, sample filenames, job number, and proposed property.
4. Choose **Assign folder** to accept the suggested property for every unassigned file in that folder.
5. If the row says **Choose a property**, use **Assign folder…** and pick the real site. Do not pick a property just because it matches the billing address.
6. Choose **Dismiss** if the suggestion is wrong. Dismissals stay dismissed for that folder and job.

See the [Phase 13 operator and upgrade checklist](PHASE13.md) for assignment previews, undo, staff reports and county scan progress.

**Match review** also lists ordinary file suggestions, county parcel suggestions, and unmatched folders or projects you can assign in one step. Filter by confidence, source, or text. Optional auto-assign rules can assign exact Maryland tax accounts or files that share a confirmed project number. Leave those off until you trust the data.

### 2.6 Staff search site

Employees use the IIS staff site, not the operator console.

1. Sign in with your Windows account.
2. Search by address, parcel ID, project number, or filename. Engineers and administrators can also use **Exact project number**.
3. Open a result, then choose **Copy path**. Paste it into Civil 3D’s Open dialog or into File Explorer.
4. **Save search** or **Watch search** to keep a query. Saved items follow your Windows account. Open **My watches** and choose **Check updates**. **Mark all seen** acknowledges the current cutoff.
5. Engineers and administrators can open **Prior work** on an assigned file.

The staff site shows a file only if **your** Windows account can open that file on the share. A locked drawing, a missing permission, or an offline share can hide a file even when a colleague can see it. That is expected. The portal never downloads originals and never edits the catalog.

### 2.7 Other operator tools under Manage → More

| Page | Use it to |
| --- | --- |
| **PDF text** | Queue a batch of PDFs, watch new PDFs on a source, and set processing hours. Search inside PDFs only after they are indexed. |
| **Health** | See coverage (**Overview**), possible **Duplicates**, and **Revisions**. |
| **Workflows** | Import Ajera sheets, watch projects or sources, manage saved searches, and keep a subdivision alias dictionary (for example `CRE` → `Chesapeake Ranch Estates`). |
| **Pilot** | Time two trial scans in a temporary catalog without adding files to the live library. |
| **Server** | See deployment checks for the connected catalog and download the IT guide. |

### 2.8 Common questions and quick fixes for staff

| Question or symptom | What to try |
| --- | --- |
| I cannot open FileMapMD. | Ask the operator to start **Start FileMapMD.cmd** and leave the console open. Staff should use the IIS address, not `127.0.0.1`. |
| Search finds nothing. | Clear filters. Try a shorter address, a parcel ID, or a project number without dashes. Confirm the folder was scanned. |
| A file shows **Unassigned**. | Open **Manage → Match review**, or open the file and **Edit** to pick a property. |
| A drawing opens without its references. | Use **Copy path for Civil 3D** and open the original from the project folder. Do not download a single DWG and expect Xrefs to follow. |
| A PDF search misses a word. | The PDF may not be indexed yet, or the page is a scan and OCR is not set up. Open the original and check. OCR can misread numbers. |
| The map is blank. | Open **Layers & Counties** and download the county. If **Offline** / **Cache only** is on, road tiles will not load. |
| Staff search is empty but Explorer can open the file. | Tell IT. This is often a Windows sign-in hop between IIS and the file server, or a path that is not in the approved UNC list. |
| A file vanished from staff search while someone has it open. | Civil 3D can lock a drawing. Try again after the file is closed. |
| Sample library looks real. | It is fictional practice data. Choose **Exit** / **Return to local library**. |

---

## 3. Quick-start and pilot installation (single Windows PC)

Use this path to try FileMapMD on one trusted Windows computer before connecting company shares.

### 3.1 What you need

- Windows 10 or later (the folder picker and `.cmd` launchers are written for Windows).
- **Python 3.11 or later**, with SQLite FTS5 (the usual Windows Python installer includes this).
- Permission to read the test folder you will catalog.
- A browser.

Optional later:

- **Setup PDF tools.cmd** for PDF text and OCR.
- **Setup CAD tools.cmd** plus the .NET 8 SDK to build the drawing reader.

### 3.2 Start FileMapMD

1. Copy or clone this repository to a local folder, for example `C:\FileMapMD`.
2. Double-click **Start FileMapMD.cmd**.
3. Keep the console open. The default address is [http://127.0.0.1:8765/](http://127.0.0.1:8765/).
4. If the port is busy, start on another port:

```powershell
python app.py --open --port 8770
```

Equivalent start command:

```powershell
python app.py --open
```

The desktop folder picker needs Python’s Tk support. Command-line scanning works without Tk.

### 3.3 Try the sample library

1. Open [http://127.0.0.1:8765/demo/](http://127.0.0.1:8765/demo/) or choose **Explore sample library**.
2. Open **Map**, **Properties**, and **Files**. Try sample property 1 and **Prior work near this lot**.
3. Open **Manage → Match review**. Compare a suggested address with the drawing path and choose **Assign**.
4. Open **Manage → Sources**, then **Files** on that source, and confirm the assignment stays after a rescan.
5. Optional sample checks:
   - **Manage → More → PDF text → Try sample PDF**, then search `Seawall` (embedded text) and `Kingfisher` (scanned page, needs OCR).
   - **Files → Drawings → Try sample DWG**.
6. Choose **Exit** to return to the local library.

The sample uses a separate temporary folder. Use fictional data only.

### 3.4 Choose a permanent data folder before real files

By default FileMapMD stores the catalog in `data/` inside the repository. That folder is ignored by Git. Git operations that remove ignored folders can destroy the library.

For a lasting pilot:

1. Create a protected local folder outside the repository, for example `D:\FileMapMDData`.
2. Set the same data folder for the app and any scanner:

```powershell
$env:FILEMAPMD_DATA_DIR = 'D:\FileMapMDData'
python app.py --open
```

You can also pass `--data-dir "D:\FileMapMDData"` to `app.py`, `worker.py`, `catalog_folder.py`, and related tools. Pointing at a different folder opens a different library. Keep the SQLite database on **local disk**. Linked project folders may live on a share.

### 3.5 Link a first test folder

Start with a small, representative project: site plans, a house location, survey files, and a Civil 3D drawing with references.

**From the browser**

1. Open **Files** (or a property) and choose **Add files**.
2. Choose **Link a folder**.
3. Choose **Choose folder**, pick the test project, and review the path, file count, and sample paths.
4. Leave the property blank if the folder covers more than one property.
5. Choose **Link files**.

**From the shortcut**

1. Double-click **Link Folder.cmd**.
2. Pick the folder, review the preview, optionally enter a property **Library ID**, then type `YES`.

**From PowerShell** (preview first, then save):

```powershell
python catalog_folder.py "D:\Projects\Example"
python catalog_folder.py "D:\Projects\Example" --apply
python catalog_folder.py "D:\Projects\Example" --property-id 12 --apply
```

Use `--verbose` to list paths or `--all-files` for unusual extensions. Refresh the browser after a command-line import.

For a folder that should rescan on a schedule:

1. Open **Manage → Sources → Add source**.
2. Select the folder, give it a name, set **Rescan every (minutes)** (`0` means manual), and choose **Start indexing**.
3. Create properties as needed, then review **Match review**.

### 3.6 Run a read-only pilot

1. Open **Manage → More → Pilot**.
2. Keep **Simulated files**, enter `1000`, and choose **Run pilot**.
3. Or choose **Project folder → Choose folder** and test a real approved folder.
4. Save the report with **Save JSON** or **Print report**.

The pilot uses a disposable SQLite catalog and does not change the live library. Independent command:

```powershell
python -B pilot.py --sample
```

See [PILOT.md](PILOT.md).

### 3.7 Optional tools on the pilot PC

**PDF text**

```text
Setup PDF tools.cmd
```

Restart FileMapMD afterward. For scanned pages, enable English OCR in Windows language options, or install Tesseract and put `tesseract.exe` on `PATH` or set `FILEMAPMD_TESSERACT`. Details: [PDF.md](PDF.md).

**CAD inspection**

Install the .NET 8 SDK, then run:

```text
Setup CAD tools.cmd
```

The reader also needs the .NET 8 Windows Desktop Runtime to inspect drawings. Details: [CAD.md](CAD.md).

### 3.8 Back up the pilot

1. Stop FileMapMD and any scans.
2. Copy the **entire** data folder, including SQLite sidecar files and the `files` subfolder.
3. Back up linked project folders separately. FileMapMD does not replace those backups.
4. To test a restore, copy the backup to a spare folder and start:

```powershell
python app.py --open --port 8770 --data-dir "D:\RestoreTest"
```

Do not expose the operator console to the network.

---

## 4. Full office / server installation (Windows Server + multi-TB SMB shares)

This section is for IT or the staff member who will run FileMapMD for the office. Start with one approved UNC subfolder and a small group of employees. Expand in stages.

Keep the operator console private. Employees use the IIS staff portal.

### 4.1 Prerequisites

| Component | Purpose |
| --- | --- |
| Windows Server | Host for the worker, and usually PostgreSQL and IIS |
| Python 3.11 or later | Operator console, worker, backups |
| PostgreSQL 16+ with matching `pg_dump` / `pg_restore` | Production catalog |
| .NET 10 Hosting Bundle | IIS staff portal |
| .NET 10 SDK | Build machine only, to publish `staff/` |
| .NET 8 Windows Desktop Runtime | Optional CAD reader |
| .NET 8 SDK | Optional, to run **Setup CAD tools.cmd** |
| English Windows OCR or Tesseract | Optional, scanned PDFs |

Recommended layout **outside** every indexed share:

```text
D:\FileMapMDServer\       repository / server package
D:\FileMapMDData\         county SQLite snapshots, map-tiles/, managed uploads
D:\FileMapMDPrivate\      pg_service.conf and other restricted files
E:\FileMapMDBackups\      backup destination on a separate disk or host
C:\inetpub\FileMapMD\     published staff portal only
```

Hardware starting points for a large library (tens of millions of files):

| Resource | Minimum | Recommended | Why |
| --- | --- | --- | --- |
| CPU | 8 cores | 12–16 cores | PostgreSQL, IIS bursts, worker, optional OCR |
| RAM | 32 GB | 64–128 GB | Keep search indexes and cache in memory |
| OS / app / temp | 250 GB NVMe | 500 GB NVMe | Windows, Python, IIS, temp files |
| PostgreSQL data | 250 GB NVMe | 500 GB–1 TB NVMe RAID-1 | Tables, GIN indexes, WAL, OCR text |
| County snapshots | 2 GB | 8–20 GB | All 24 Maryland jurisdiction directories and lot polygons |
| Tile cache `map-tiles/` | 500 MB | 2 GB | Disposable public imagery; exclude from backups |
| Backup volume | 2 TB | 4–8 TB, separate disk | Daily full `pg_dump` retention |
| Network | 1 Gbps | 10 Gbps | Keep scans from slowing Civil 3D users |

These figures are planning aids. Measure a real pilot folder on your shares before buying hardware. See also the [large-library capacity notes](#8-large-library-capacity-notes) later in this README.

### 4.2 Canonical UNC paths (required)

Always register and allow-list **UNC paths**:

```text
\\FILESERVER\Surveys\Calvert
```

Do **not** register mapped drive letters such as `S:\` or `P:\`. Drive letters exist only inside an interactive user session. Background tasks and IIS cannot rely on them.

Rules:

1. Use **one canonical server name** everywhere. Do not mix `\\FILESERVER\Share`, `\\fileserver.company.local\Share`, and `\\10.0.0.12\Share` for the same folder.
2. On a workstation, discover the real UNC path behind a mapped letter:

```powershell
Get-SmbMapping | Select-Object LocalPath, RemotePath
```

3. Avoid overlapping shares and DFS aliases that point at the same tree. The worker rejects overlapping canonical directories but cannot detect every alias.
4. Put the same UNC roots in `FILEMAPMD_STAFF_ROOTS` that the worker indexes, using semicolons between roots.

### 4.3 SQLite for a pilot, PostgreSQL for production

| Database | When to use it |
| --- | --- |
| **SQLite** (default) | Single-PC pilot, sample library, small local catalogs. File lives in the data folder. |
| **PostgreSQL** via `sitefile_postgres.py` | Multi-user office, IIS staff search, multi-terabyte libraries. Required for `server_ops.py` and the staff portal. |

SQLite is fine while one operator is proving folder rules. Switch to PostgreSQL before staff search, scheduled server tasks, or a large archive.

PostgreSQL setup (PowerShell, repository root):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-postgres.txt
$env:FILEMAPMD_POSTGRES_DSN = "service=sitefile_pilot"
$env:FILEMAPMD_DATA_DIR = "D:\FileMapMDData"
```

Use a dedicated empty UTF-8 database. The catalog owner must be able to create the `sitefile` schema. Keep that login separate from the staff portal login. Keep passwords out of the command line, source tree, and logs. A libpq service file is preferred.

To copy an existing SQLite library, stop the app and workers, back up the SQLite data folder, then:

```powershell
.\.venv\Scripts\python.exe sitefile_postgres.py migrate
```

Migration refuses to merge into a populated destination. After migration, start the app with the same environment and compare counts, a parcel search, a linked drawing, and stored revisions. Full steps: [POSTGRES.md](POSTGRES.md).

The current adapter is **`sitefile_postgres.py`**.

Server packages:

```powershell
python -m venv .venv
$py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $py -m pip install -r requirements-server.txt
```

`requirements-server.txt` installs the PostgreSQL driver, PDF tools, and `watchdog` for folder watching.

Example service file `D:\FileMapMDPrivate\pg_service.conf` (restrict NTFS rights to Administrators and the worker account):

```ini
[sitefile]
host=localhost
port=5432
dbname=sitefile
user=sitefile_owner
sslmode=require
```

For remote TLS use `sslmode=verify-full` and a trusted `sslrootcert`.

Initialize or update tables:

```powershell
$env:PGSERVICEFILE = 'D:\FileMapMDPrivate\pg_service.conf'
$env:FILEMAPMD_POSTGRES_DSN = 'service=sitefile'
$env:FILEMAPMD_DATA_DIR = 'D:\FileMapMDData'
& $py -B worker.py list
```

Optional PostgreSQL tuning on a 64 GB host, before a large load: `shared_buffers = 16GB`, `effective_cache_size = 48GB`, `work_mem = 64MB`, `maintenance_work_mem = 2GB`. Run `ANALYZE` after each large initial scan.

### 4.4 Register shares in stages

Do not scan every terabyte on day one. Register one pilot folder, check recognition rules, then add roots one at a time.

```powershell
& $py -B worker.py add '\\fileserver\Surveys\Pilot' --name 'Pilot' --extensions dwg,dxf,pdf --interval-minutes 720
& $py -B worker.py once
& $py -B worker.py list
```

Useful source settings (browser **Settings** or `worker.py settings`):

| Setting | Effect |
| --- | --- |
| File extensions | Example `dwg,dxf,pdf`. Blank uses the supported list in `catalog_folder.py`. |
| Skip folders named | Exact names at any depth, such as `Temp,Superseded`. No wildcards. |
| Recognition rules | Folder layout, project prefix, document type codes. Preview with **Preview rules**. |
| Rescan every (minutes) | `0` to `10080`. Zero is manual and disables change watching for that source. |
| Delay per file (ms) | `0` to `10000`. Use a small test before throttling a large source. |

Active project drives can rescan every 720 or 1440 minutes. Cold archives can use weekly scans or manual scans. See [NETWORK.md](NETWORK.md) and [ORGANIZATION.md](ORGANIZATION.md).

Continuous worker and separate console:

```powershell
python worker.py run --watch --require-postgres
python app.py --external-worker --open
```

Use the same `FILEMAPMD_DATA_DIR` and `FILEMAPMD_POSTGRES_DSN` in both sessions. `--require-postgres` refuses an accidental SQLite fallback. `--watch` turns on folder change monitoring for scheduled sources.

### 4.5 PDF / OCR tools and CAD tools

**PDF and OCR** (on the worker computer):

1. Run **Setup PDF tools.cmd**. It creates `.pdf-venv` and installs `requirements-pdf.txt`.
2. Restart FileMapMD and any external worker.
3. For scans, enable English Windows OCR or install Tesseract. Set `FILEMAPMD_TESSERACT` if needed.
4. Confirm with `python worker.py pdf-status`.

PDF work is **opt-in**. The worker reads one PDF at a time. Limits: 128 MiB, 100 pages, 120,000 characters, 240-second timeout. Modes: **Automatic**, **Embedded text only**, **Force OCR**. Over SMB, prefer embedded text first. Run OCR on selected legacy scan folders during nights or weekends. Details: [PDF.md](PDF.md).

**CAD**:

1. Run **Setup CAD tools.cmd** with the .NET 8 SDK.
2. Inspection is on demand from a drawing’s details (**Inspect drawing**). Folder scans stay metadata-only.
3. Limits: 128 MiB and 75 seconds per inspection. The reader does not follow Xref paths on disk.
4. **Open in Civil 3D** is for the operator workstation. Set `FILEMAPMD_ACAD_EXE` if Autodesk is not in a standard folder.
5. Optional Civil 3D 2025 palette: `NETLOAD` `cad\bin\Palette\Sitefile.Palette.dll`, then **FILEMAP** and **FILEMAPCHECK** (legacy **SITEFILE** / **SITEFILECHECK** still work). Details: [CAD.md](CAD.md).

Indexing over SMB reads directory listings and file metadata. It does not open drawing bytes during a normal scan. Slow shares benefit from off-hours first scans, modest `--throttle-ms` during the workday, and exclusions for `Temp`, backups, and autosave folders.

### 4.6 IIS Windows-authenticated staff portal

The staff site is a separate ASP.NET Core app in `staff/`. Publish **only** that site. Never publish the Python console, `D:\FileMapMDData`, or `D:\FileMapMDPrivate` through IIS.

Build on a machine with the .NET 10 SDK:

```powershell
dotnet publish .\staff\Sitefile.Staff.csproj --configuration Release --output .\publish\staff
```

Copy the publish output to `C:\inetpub\FileMapMD\`. In IIS:

1. Create a dedicated application pool (No Managed Code).
2. Create an **HTTPS-only** site.
3. Enable **Windows Authentication**. Disable Anonymous Authentication and directory browsing.
4. Recycle the pool after changing settings.

Set these protected environment variables for the app pool:

| Variable | Purpose |
| --- | --- |
| `FILEMAPMD_STAFF_DB` | Npgsql connection for the restricted `sitefile_portal` login |
| `FILEMAPMD_STAFF_ROOTS` | Semicolon-separated UNC roots, for example `\\fileserver\Surveys\Calvert;\\fileserver\Design\Pilot` |
| `FILEMAPMD_STAFF_GROUP` | Reader group, for example `COMPANY\FileMapMDReaders` |
| `FILEMAPMD_ENGINEER_GROUP` | Optional engineer group |
| `FILEMAPMD_ADMIN_GROUP` | Optional administrator group |
| `FILEMAPMD_STAFF_KEYS` | Optional DPAPI key-ring folder outside the published site |

Apply staff SQL as the **catalog owner**, in this order:

```powershell
psql "service=sitefile" -v ON_ERROR_STOP=1 -f .\staff\search-view.sql
psql "service=sitefile" -v ON_ERROR_STOP=1 -f .\staff\grants.sql
```

Create `sitefile_portal` as a non-owner login with `CONNECT` only. It must not own tables, inherit writer roles, or have `BYPASSRLS`. Re-apply both scripts when upgrading the staff site. The grants script adds privileges; it does not remove old ones.

Roles:

| Role | Can do |
| --- | --- |
| Reader | Search permitted files, copy paths, save searches, watch updates, export the current batch |
| Engineer | Reader actions, exact project searches, nearby prior work |
| Administrator | Engineer actions, server health and recent activity |

Every result still needs a live read check under the employee’s Windows token. Roles never grant extra share rights.

#### Kerberos and the double-hop problem

Staff search works like this:

1. The employee opens the IIS site and Windows signs them in (Kerberos).
2. IIS looks up candidate files in PostgreSQL.
3. For each candidate, IIS tries to open the file **as that employee** on the SMB share.

If IIS and the file server are **different computers**, Windows may refuse to pass the employee’s identity onward. That second hop is the **Kerberos double-hop**. The usual symptom: the employee can open the file in Explorer, but staff search returns **no results**.

Fixes:

- Prefer running IIS on the **same** Windows file server when practical, so the share check is local loopback.
- If IIS is on a separate host, configure **Kerberos Constrained Delegation** so the IIS identity can impersonate the employee to the file server’s SMB service.
- Confirm the employee’s identity in the file server security log from a **second workstation**.
- Never substitute the worker account when a staff read check fails.

`FILEMAPMD_STAFF_ROOTS` must list the approved UNC folders. Local paths, reparse points, files outside those roots, missing files, and exclusively locked files are omitted.

### 4.7 Background worker, scheduled tasks, health, and backups

Preview, then install, the three scheduled tasks as Administrator:

```powershell
$settings = @{
  Python      = $py
  Account     = 'COMPANY\SitefileWorker$'
  ServiceFile = 'D:\FileMapMDPrivate\pg_service.conf'
  DataDir     = 'D:\FileMapMDData'
  Destination = 'E:\FileMapMDBackups'
  PgBin       = 'C:\Program Files\PostgreSQL\16\bin'
}
.\deploy\Install-Tasks.ps1 @settings
.\deploy\Install-Tasks.ps1 @settings -Install
```

The account must be a group managed service account in the form `DOMAIN\Account$`. The installer refuses to replace existing tasks.

| Task | Behavior |
| --- | --- |
| `Sitefile-Worker` | Starts at boot, plus a 15-minute fallback. Runs `server_task.py worker`, which starts `worker.py run --watch --require-postgres`. Five one-minute retries. |
| `Sitefile-Backup` | Daily at 02:00. Two retries, 30 minutes apart. |
| `Sitefile-Health` | Every five minutes. Exit `0` healthy, `2` review needed. |

Manual operations:

```powershell
& $py -B server_ops.py health
& $py -B server_ops.py backup --data-dir $env:FILEMAPMD_DATA_DIR --destination 'E:\FileMapMDBackups' --pg-bin 'C:\Program Files\PostgreSQL\16\bin'
& $py -B server_ops.py verify 'E:\FileMapMDBackups\REPLACE_WITH_COMPLETE_SET'
```

Each backup folder contains a custom `pg_dump` of the `sitefile` schema, managed uploads, checksums, and a manifest. Ignore `.partial` folders. Every run is a **full** copy. Apply your own retention. Keep separate backups of the original shares, ACLs, certificates, county snapshots, and configuration.

Restore rehearsal (isolated machine, empty test database, workers stopped):

```powershell
$set = 'E:\FileMapMDBackups\REPLACE_WITH_COMPLETE_SET'
& $py -B server_ops.py verify $set
& 'C:\Program Files\PostgreSQL\16\bin\pg_restore.exe' --single-transaction --no-owner --no-privileges --dbname='service=sitefile_restore' "$set\catalog.dump"
Copy-Item -LiteralPath "$set\files" -Destination 'D:\RestoreTest\files' -Recurse
```

Health signs to investigate: worker heartbeat older than two minutes, backup missing or older than 26 hours, source failures, expired leases, no enabled sources, or failed PDFs. There is no built-in email alert. Connect the health task exit code to your monitoring system.

The worker reports about every 20 seconds. Change notifications coalesce for two seconds. If the Windows watch buffer overflows, FileMapMD schedules a full scan of that source. Deletions and old paths after a rename are finalized only by a successful full scan. A share that drops offline must **not** mark the whole tree missing; a partial walk keeps older links and reports an error.

County snapshots and `map-tiles/` live in the operator data folder. Refresh counties on the operator host. `map-tiles/` is disposable and can be excluded from backups. Force local-only maps with `FILEMAPMD_MAP_OFFLINE=1`. Cache size defaults to 250 MB (`FILEMAPMD_MAP_CACHE_MB`).

Upgrade an existing library: back up, stop older workers, start this version (schema upgrade), then:

```powershell
python -B worker.py enrich
```

Rescan registered sources afterward. See [ORGANIZATION.md](ORGANIZATION.md#upgrade-an-existing-library) and [DEPLOYMENT.md](DEPLOYMENT.md).

### 4.8 Security and permissions checklist

- [ ] Operator console stays on loopback (`127.0.0.1`). It is not published through IIS or a reverse proxy.
- [ ] Worker account has **read and traverse** on approved UNC folders, never write or delete.
- [ ] Worker can write only its data folder and backup destination.
- [ ] PostgreSQL owner login is used only by the operator, worker, and migrations.
- [ ] `sitefile_portal` is a separate restricted login. Employees never receive it.
- [ ] `pg_service.conf`, portal connection strings, and certificates are outside the web root, with tight NTFS rights.
- [ ] IIS is HTTPS only, Windows Authentication on, anonymous access off.
- [ ] `FILEMAPMD_STAFF_ROOTS` matches the approved UNC list.
- [ ] Kerberos delegation is verified if IIS and the file server are different hosts.
- [ ] Two employees with different NTFS rights search the same project. Denied names, paths, and metadata stay hidden.
- [ ] A user outside the FileMapMD groups is rejected.
- [ ] Revoking a test permission hides the file after a fresh Windows session.
- [ ] Indexed PDF text, drawing notes, and property notes are treated as sensitive. A person who can read one linked file may see catalog notes tied to that record.
- [ ] Original shares, ACLs, and FileMapMD backups are stored separately.
- [ ] A restore drill has been completed before rollout.

Release checks: [DEPLOYMENT.md](DEPLOYMENT.md), [PHASE12.md](PHASE12.md), [staff/README.md](staff/README.md).

---

## 5. Technical troubleshooting and maintenance

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| Source state **Offline** or scan errors on a share | SMB path unreachable, worker account lacks read/list rights, or a mapped letter was registered | Confirm the UNC path from the worker host. Grant read and traverse. Re-register with `\\server\share\...`. Scan again after access is restored. A partial walk should not mark the tree missing. |
| Staff search returns no files, but Explorer can open them | Kerberos double-hop, wrong `FILEMAPMD_STAFF_ROOTS`, HTTP instead of HTTPS, or the user is outside the staff groups | Check Windows Authentication, group membership, UNC allow-list, and delegation. Confirm the employee identity on the file server. Do not fall back to the worker account. |
| Staff search is empty on the first page, then later pages have hits | Portal checks 60 candidates per batch and silently drops files the user cannot open | Ask the user to narrow the search by project, lot, or address. This is fail-closed behavior. |
| A drawing disappears from staff search while it is open | Civil 3D exclusive lock; the live read check fails closed | Retry after the file is closed. |
| PDF queue stays **Queued** | Worker stopped, PDF tools missing, queue paused, or current hour outside the processing window | Run **Setup PDF tools.cmd**, restart the worker, check **Manage → More → PDF text**, run `python worker.py pdf-status`. |
| Embedded PDF text works, scanned pages do not | OCR engine missing | Enable English Windows OCR or install Tesseract. Set `FILEMAPMD_TESSERACT`. Reprocess in **Automatic** or **Force OCR**. |
| OCR is slow or loads the file server | OCR opens PDF bytes, one file at a time, including over SMB | Keep OCR opt-in. Use **Embedded text only** for most folders. Schedule OCR at night. Increase delay between files. |
| Watcher misses changes or health reports lost events | Windows directory-change buffer overflow on busy shares | Exclude temp and autosave folders. Allow the automatic full reconciliation scan. Keep scheduled full scans for important roots. |
| Files marked **Missing** after a rename | FileMapMD indexes paths. A rename looks like a new path plus a missing old path | Rescan, review the new path, and do not assume a revision link. Restore the old path if old links must keep working. |
| County map empty or stale | Directory never downloaded, refresh failed, or **Cache only** / `FILEMAPMD_MAP_OFFLINE=1` | On **Map → Layers & Counties**, download or **Refresh**. On **Properties → County directory**, use **Download directory** or **Refresh directory**. Command line: `python -B maryland.py --refresh --county calvert`. |
| Match suggestions look wrong after adding properties | Scan ran before the property existed | Rescan the source, then open **Match review**. |
| Ajera import assigns the wrong town | Billing address was mapped as the site address | Preview the sheet again. Map **Site / project address** separately from **Billing address (not used for matching)**. Re-import to update the job. Review folder suggestions before assigning. |
| Re-import created confusion | Job numbers differ only by punctuation or a `Job` prefix | FileMapMD matches jobs by a normalized job key. Check the preview mapping for **Job / project number**. |
| Operator console will not start | Port 8765 in use, Python missing, or data folder unavailable | Open the existing window, or start with `--port 8770`. Confirm Python 3.11+ and `FILEMAPMD_DATA_DIR`. |
| PostgreSQL worker refuses to start | `FILEMAPMD_POSTGRES_DSN` unset while `--require-postgres` is set | Set the DSN and service file in the task environment. |
| Backup task fails | `pg_dump` path wrong, destination not writable, or another backup holds the lock | Check `PgBin`, destination rights, and `server_ops.py health`. Ignore `.partial` folders. |
| Health exit code `2` | Heartbeat stale, backup older than 26 hours, source issues, or failed PDFs | Run `python -B server_ops.py health` and read the JSON report. Check the worker task and last backup. |
| CAD inspect fails | Reader not built, .NET 8 Desktop Runtime missing, file over 128 MiB, or file changed since last scan | Run **Setup CAD tools.cmd**, install the runtime, rescan, then **Inspect again**. |
| Linked download blocked | Size or modification time changed since the last scan | Rescan the source or repeat the folder link. |
| Search misses a subdivision nickname | Folder uses `CRE` while the property uses the full name | Add a subdivision alias under **Manage → More → Workflows**, then rescan. |

Maintenance rhythm for a server library:

1. Watch `Sitefile-Health` and disk space on the PostgreSQL and backup volumes.
2. Confirm the daily backup folder is complete and not `.partial`.
3. Rehearse restore on a spare database after upgrades.
4. Refresh county directories when public data changes.
5. Review **Match review** and **Health** after large scans or Ajera imports.
6. Keep PDF/OCR limited to approved folders.
7. After a FileMapMD upgrade, start operator and worker together, re-apply staff SQL, and recycle IIS.

---

## 6. Plain-English glossary

| Term | Meaning |
| --- | --- |
| **Ajera** | Deltek Ajera, the accounting / project system. FileMapMD can import a job sheet exported from Ajera. |
| **CAD Xref** | An external reference: one drawing that points at another file. Open the original project folder so those links still resolve. |
| **Catalog / index** | FileMapMD’s searchable list of files and properties. It is not a second copy of the shared drives, except for files you explicitly upload. |
| **County directory** | A local copy of public Maryland tax-account records used for lookup and the map. |
| **IIS** | Microsoft’s Windows web server. FileMapMD’s staff search site runs here. |
| **Kerberos double-hop** | Windows signed the user in to IIS, but IIS could not pass that identity on to the file server. Staff search then looks empty. |
| **Library ID** | The number FileMapMD assigns to a property. Used when linking a folder from the command line. |
| **Linked file** | A catalog record that points at the live original. |
| **OCR** | Optical character recognition: reading words from a scanned page image. |
| **Operator console** | The local FileMapMD website started by **Start FileMapMD.cmd**. Full control, this computer only. |
| **Parcel ID / tax account** | The county’s identifier for a lot. In Maryland this is often shown as a district and account, sometimes with a county prefix. |
| **PostgreSQL** | The production database for a shared office catalog. Configured with `FILEMAPMD_POSTGRES_DSN` and `sitefile_postgres.py`. |
| **Property** | A company record for a site: address, parcel, owner, subdivision, and related documents. |
| **SDAT** | Maryland Department of Assessments and Taxation. Public assessment records come from Maryland Open Data; plats can be checked on Plats.net. |
| **SMB** | The Windows file-sharing protocol used by shared drives (`\\server\share`). |
| **Source** | A folder FileMapMD is registered to scan on a schedule. |
| **SQLite** | The simple file database used for a single-PC pilot. |
| **Staff portal** | The IIS search site for employees. Permission-filtered and read-only. |
| **Stored copy** | A file uploaded into FileMapMD’s own data folder, with revision history. |
| **UNC path** | A full network path such as `\\FILESERVER\Surveys\Project`. Use this instead of `S:\`. |
| **Windows Authentication** | IIS signs the user in with their Windows / domain account. No separate FileMapMD password. |
| **Worker** | The background program (`worker.py`) that scans sources, watches folders, and processes PDFs. |

---

## 7. Where to go next

| Document | Use it for |
| --- | --- |
| [PILOT.md](PILOT.md) | Read-only scan tests |
| [NETWORK.md](NETWORK.md) | Shared-folder registration and a separate worker |
| [ORGANIZATION.md](ORGANIZATION.md) | Recognition rules, match review, health reports, upgrades |
| [MARYLAND.md](MARYLAND.md) | All 24 Maryland jurisdictions, county directory refresh, map layers, and Calvert single-account lookup |
| [CALVERT.md](CALVERT.md) | Compatibility notes for older Calvert directory links |
| [PDF.md](PDF.md) | PDF text, OCR, limits, and forgetting indexed text |
| [CAD.md](CAD.md) | Drawing reader, Civil 3D launch, optional palette |
| [POSTGRES.md](POSTGRES.md) | SQLite to PostgreSQL migration |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Server roles, IIS, backup, restore, release gates |
| [PHASE12.md](PHASE12.md) | Prior-work walkthrough and two-employee pilot |
| [staff/README.md](staff/README.md) | Staff search behavior and IIS settings |

Development tests: `python -B -m unittest discover -v` from the repository root.

---

## 8. Large-library capacity notes

These notes help IT size a multi-drive office library. Measure a real pilot folder before buying hardware.

| Challenge | Why it happens | Practical mitigation |
| --- | --- | --- |
| HDD seek overhead | Metadata walks across millions of files on spinning disks are seek-bound. | Stagger initial scans one drive at a time overnight. Give cold archives weekly or manual schedules. |
| Single-server failure | One host may run PostgreSQL, IIS, the worker, and local backups. | Use RAID-1 NVMe for PostgreSQL, keep an off-host backup copy, rehearse restore, and protect power. |
| Initial scan time | A metadata `stat` over tens of millions of SMB files can take days. | Scan one drive at a time. Use `throttle_ms = 0` or `1` after hours. |
| PostgreSQL write serialization | `sitefile_postgres.py` opens a connection per transaction and serializes writes with an advisory lock. | Test a large load on the target NVMe first. Run `ANALYZE` after each major import. |
| Broad searches | Common terms can match huge result sets. | Ask staff to narrow by project, lot, county, or address. Give PostgreSQL enough RAM and run `ANALYZE`. |
| 60-candidate batches | Staff search checks 60 candidates and silently drops files the user cannot open. | This is fail-closed. Train staff to narrow searches. |
| Live SMB checks | Each candidate is opened as the employee. Busy shares add latency, and locked drawings disappear until closed. | Prefer a fast link between IIS and the file servers. Do not scan portal probes heavily. |
| Kerberos double-hop | IIS on a different host may not pass the employee identity to SMB. | Keep IIS on the file server when practical, or configure constrained delegation. |
| Watcher overflows | Busy shares can overflow Windows change buffers. | Exclude autosave and temp folders. Keep scheduled full scans. |
| OCR backlog | PDF processing is one file at a time. | Keep OCR opt-in. Index embedded text first. Run Force OCR on selected scan folders at night. |
| Mixed folder naming | Decades of layouts reduce match confidence. | Use per-drive recognition rules and review Match review after large scans. |
| Mapped letters and aliases | Drive letters and DFS aliases create duplicate or invisible paths. | Register canonical UNC paths only. |
| Metadata sensitivity | A person who can read one linked file may see catalog notes for that record. | Treat notes, OCR text, and `sitefile_portal` credentials as sensitive. |
| Backup growth | Daily backups are full `pg_dump` copies. | Add retention. Keep separate backups of the original shares and ACLs. |

Suggested staged rollout: stand up one pilot folder and confirm Kerberos plus two-employee permissions; tune recognition rules on two active drives; add remaining drives in small groups after hours; then onboard remaining staff and enable embedded PDF text before any night OCR.


---

## 9. Development

Run `python -B -m unittest discover -v` from the repository root. Tests create disposable folders and HTTP servers. Folder-picker tests simulate the Windows selection. Optional UI smoke tests: `node tests/portal-ui.cjs`, `node tests/prior-ui.cjs`, and `node tests/staff-phase12.cjs` (these need `jsdom`).

- `cad_tools.py` connects drawing inspection, reference status and workstation launching to the library. The optional .NET components live in `cad/Reader` and `cad/Palette`.
- `prior_work.py` groups assigned work, reviews file relationships and tracks confirmed issues. `property_coordinates.py` indexes matching county coordinates for the staff portal.
- `parcel_map.py` builds the cached offline spatial index, status classifications, and Haversine neighboring-property search for the interactive map (`static/map.js`, `static/map.css`, vendored MapLibre GL JS in `static/vendor/`).
- `maryland.py` maintains searchable snapshots for all 24 Maryland jurisdictions and relates them to company records by tax account.
- `pdf_index.py` manages the content queue. `pdf_task.py` runs `pdf_extract.py` and `ocr_engine.py` in a separate process. Run `.pdf-venv\Scripts\python.exe -B -m unittest discover -v` to include the optional PDF tests.
- `library.py` owns the schema, search index, metadata, file storage, and revision history. `filemap_env.py` reads `FILEMAPMD_*` settings and falls back to `FILEMAP_*`, then `SITEFILE_*`.
- `indexer.py` and `worker.py` handle repeat scans. `matching.py` manages proposed links. `sitefile_postgres.py` is the active optional database adapter.
- `recognition.py` interprets paths, `organization.py` tracks recognized values, corrections and version history, and `health.py` reports coverage, potential duplicates and revisions.
- `pilot.py`, `pilot_engine.py` and `pilot_sample.py` run bounded tests and generate disposable fixtures.
- `ajera.py` imports Ajera job sheets, resolves site/parcel matches, and links confident project folders.
- `app.py` serves the local browser UI and JSON endpoints. `static/` contains plain HTML, CSS, JavaScript, and original SVG artwork.
- `catalog_folder.py` handles scanning and CLI imports. `folder_import.py` handles native selection and confirmation from the browser.
- `demo.py` builds fictional PDFs, DXF linework, and CSV files in the separate sample library.

