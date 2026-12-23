# Sitefile Enterprise Deployment Guide
### Local On-Site Windows SMB Server · ~30 Employees · 10 Mapped Drives × 10 TB (100 TB Total)

> **Superseded.** Use the [User and Installation Guide](USER_AND_INSTALLATION_GUIDE.md) as the current user and installation guide. This beta document is kept for the older 100 TB capacity notes. Specialized deep-dive documents such as [DEPLOYMENT.md](DEPLOYMENT.md), [NETWORK.md](NETWORK.md), and [POSTGRES.md](POSTGRES.md) remain in force.

> [!NOTE]
> **Native compatibility confirmed:** Because your firm runs a local on-site Windows SMB file server with shared drives mapped under **This PC**, Sitefile's indexer (`worker.py`), incremental change monitor (`changes.py`), and Windows-authenticated staff portal (`staff/Search.cs`) all work natively out of the box.
> **One key rule:** Always register and configure **UNC paths** (`\\FILESERVER\ShareName`), never mapped drive letters (`S:\`, `P:\`). Drive letters only exist inside an interactive user session and are invisible to background services and IIS.

---

## 1. Architecture Overview (1 Server, 30 Employees)

All components can run on **one well-spec'd Windows Server** while keeping the original 100 TB of engineering drawings untouched on their existing shares. Employees only need a web browser (and Civil 3D on their workstations to open drawings).

```mermaid
flowchart LR
    subgraph Staff["30 Employee Workstations"]
        B["Web Browser\n(HTTPS)"]
        C3D["Civil 3D / Explorer\n(Copies UNC path)"]
    end

    subgraph Srv["Dedicated Windows Server (1 Host)"]
        IIS["IIS + ASP.NET Core 10\n(Sitefile Staff Portal)\nWindows Auth + Live SMB Check"]
        WK["Sitefile-Worker\n(Python 3.11+ + watchdog)\nRead-only gMSA account"]
        PDF["Optional PDF/OCR\n(1 file at a time, scheduled hours)"]
        PG[("PostgreSQL 16+\n(sitefile schema + GIN indexes)\n+ Local MD County SQLite DBs")]
        BK[("Sitefile Backups\n(Separate Volume / Off-host)")]
    end

    subgraph Shares["10 Network Shares (100 TB Total)"]
        S1["\\server\Drive01 ... Drive10\n(NTFS / AD ACLs enforced)"]
    end

    B -->|"HTTPS + Kerberos"| IIS
    IIS -->|"sitefile_portal (read-only views + RLS)"| PG
    IIS -->|"Impersonated live Read check\n(employee's Windows token)"| S1
    C3D -->|"Opens original directly"| S1
    WK -->|"Read-only metadata & optional PDF"| S1
    WK -->|"Catalog owner login"| PG
    PDF --> WK
    PG -->|"Daily 02:00 pg_dump"| BK
```

### Hardware Sizing for 100 TB + 30 Concurrent Employees
Assuming 100 TB of civil engineering/survey data (CAD, PDFs, imagery, field data, LiDAR/orthophotos). At a typical engineering mix (~1.5â€“4 MB average file size, though LiDAR/GIS drives can skew larger), **100 TB is roughly 15Mâ€“50M files** (or 5Mâ€“15M if heavily imagery/point clouds):

| Resource | Minimum (10Mâ€“20M files) | Recommended (25Mâ€“50M files) | Why |
|---|---|---|---|
| **CPU** | 8 cores | 12â€“16 cores | PostgreSQL parallel queries, IIS bursts, worker, optional OCR |
| **RAM** | 32 GB | **64â€“128 GB** | Keeps PostgreSQL GIN text indexes & shared buffers hot in RAM |
| **OS / App / Temp** | 250 GB NVMe | 500 GB NVMe | Windows, Python `.venv`, IIS, temp files |
| **PostgreSQL Data** | 250 GB NVMe | **500 GBâ€“1 TB NVMe RAID-1** | ~10â€“40 GB tables + GIN indexes + WAL (more with heavy OCR text) |
| **County Snapshots** | 1 GB | 2â€“5 GB | Calvert + AA + PG + Charles + St. Mary's + local lot polygons |
| **Tile Cache (`map-tiles/`)** | 500 MB | 2 GB | Disposable public imagery cache (excluded from backups) |
| **Backup Volume** | 2 TB | **4â€“8 TB** (separate physical disk / NAS) | Daily full `pg_dump` retention (30 days+) |
| **Network** | 1 Gbps | **10 Gbps NIC** | Prevents SMB scan traffic from slowing Civil 3D users |

---

## 2. Step-by-Step Installation on Windows Server

### Phase A â€” Accounts, Groups & Security Preparation (IT)
1. **Active Directory groups** (distinct domain-qualified names):
   - `COMPANY\SitefileReaders` â€” search permitted files, copy UNC paths, save searches, watch updates, CSV export.
   - `COMPANY\SitefileEngineers` â€” Reader rights + exact project lookups & nearby prior work history.
   - `COMPANY\SitefileAdmins` â€” Engineer rights + Server health & recent audit activity.
2. **Worker service account (gMSA):** Create `COMPANY\SitefileWorker$` with:
   - **Read & Traverse** NTFS/share permissions on the approved UNC folders (never Write/Delete).
   - **Log on as a batch job** on the Windows Server.
   - Full access **only** to `D:\SitefileData` and `E:\SitefileBackups`.
3. **PostgreSQL logins** (no superuser privileges on either):
   - Schema owner login (used only by `worker.py` / migrations / operator).
   - Separate restricted login `sitefile_portal` (`CONNECT` only, **no** `BYPASSRLS`, **no** ownership, **no** inherited writer roles) for IIS.
4. **TLS certificates & SMB authentication (KCD):**
   - Bind a valid internal CA / corporate HTTPS certificate to the IIS site.
   - If IIS runs on a **separate** host from the file server, configure **Kerberos Constrained Delegation (KCD)** so the IIS app pool can impersonate the signed-in employee when checking SMB read access against each of the 10 shares. *(Without KCD, double-hop authentication fails and staff searches return empty results.)*
   - If Sitefile and IIS run **directly on the same Windows file server**, local loopback SMB checks (`\\FILESERVER\ShareName\...`) still work cleanly with `Access.IsShare` and avoid cross-host double-hop issues (ensure loopback check / SPN configuration allows Windows Auth cleanly).

### Phase B â€” Install Runtimes & Database
Install on the Windows Server:
- **Python 3.11+**
- **PostgreSQL 16+** (with `pg_dump.exe` / `pg_restore.exe` matching server version)
- **.NET 10 Hosting Bundle** (for IIS staff portal) + **.NET 10 SDK** (only on build machine)
- *(Optional)* **.NET 8 Windows Desktop Runtime** (only if running the local ACadSharp CAD reader)
- *(Optional)* English Windows OCR language pack or Tesseract (only if OCRing scanned PDFs)

Create directories **outside** all indexed shares:
```text
D:\SitefileServer\       (repository / server package)
D:\SitefileData\         (local county SQLite DBs, map-tiles/, managed uploads)
D:\SitefilePrivate\      (pg_service.conf, restricted ACLs)
E:\SitefileBackups\      (backup destination, separate disk/host)
C:\inetpub\Sitefile\     (published ASP.NET Core 10 staff portal)
```

Create `D:\SitefilePrivate\pg_service.conf` (restrict NTFS ACL to Administrators + `SitefileWorker$`):
```ini
[sitefile]
host=localhost
port=5432
dbname=sitefile
user=sitefile_owner
sslmode=require
```

Install Python dependencies and initialize the PostgreSQL schema:
```powershell
cd D:\SitefileServer
python -m venv .venv
$py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $py -m pip install -r requirements-server.txt

$env:PGSERVICEFILE = 'D:\SitefilePrivate\pg_service.conf'
$env:SITEFILE_POSTGRES_DSN = 'service=sitefile'
$env:SITEFILE_DATA_DIR = 'D:\SitefileData'

# Initializes tables & indexes (do NOT start indexing yet)
& $py -B worker.py list
```

Apply the staff views and least-privilege grants as the **catalog owner**:
```powershell
psql "service=sitefile" -v ON_ERROR_STOP=1 -f .\staff\search-view.sql
psql "service=sitefile" -v ON_ERROR_STOP=1 -f .\staff\grants.sql
```

*(Optional)* Configure **PostgreSQL tuning** in `postgresql.conf` for 64 GB RAM before bulk loading 100 TB:
- `shared_buffers = 16GB`
- `effective_cache_size = 48GB`
- `work_mem = 64MB`
- `maintenance_work_mem = 2GB` (greatly speeds up initial GIN index builds!)
- `wal_level = replica`, `max_wal_size = 8GB`

### Phase C â€” Publish & Configure the Staff Portal (IIS)
Build from a machine with the **.NET 10 SDK**:
```powershell
dotnet publish .\staff\Sitefile.Staff.csproj --configuration Release --output .\publish\staff
```
Copy `.\publish\staff` to `C:\inetpub\Sitefile\` (read-only to the IIS App Pool). In IIS:
1. Create a dedicated **Application Pool** (No Managed Code, dedicated identity with KCD to SMB).
2. Create an **HTTPS-only** site pointing to `C:\inetpub\Sitefile\`.
3. Enable **Windows Authentication**; **disable** Anonymous Authentication and Directory Browsing.
4. Set protected environment variables for the App Pool:

| Variable | Example |
|---|---|
| `SITEFILE_STAFF_DB` | `Host=localhost;Database=sitefile;Username=sitefile_portal;Password=...;SslMode=Require` |
| `SITEFILE_STAFF_ROOTS` | `\\server\Drive01;\\server\Drive02;...;\\server\Drive10` (semicolon-separated UNC paths) |
| `SITEFILE_STAFF_GROUP` | `COMPANY\SitefileReaders` |
| `SITEFILE_ENGINEER_GROUP` | `COMPANY\SitefileEngineers` |
| `SITEFILE_ADMIN_GROUP` | `COMPANY\SitefileAdmins` |
| `SITEFILE_STAFF_KEYS` | `D:\SitefilePrivate\staff-keys` (optional DPAPI key ring folder) |

5. **Never** publish `D:\SitefileServer`, `D:\SitefileData`, `D:\SitefilePrivate`, or the Python operator console (port `8765`) through IIS.

### Phase D â€” Map "This PC" Drive Letters to UNC Paths & Register in Stages
First, run this on an employee workstation to get the **true UNC path** behind each drive shown under **This PC**:
```powershell
Get-SmbMapping | Select-Object LocalPath, RemotePath
```
Use one **canonical server name** everywhere (e.g., `\\FILESERVER\ShareName` â€” do not mix IP address, short name, and FQDN).

Do **not** scan all 100 TB at once on day one. Register **one pilot subfolder first**, verify recognition rules, then add drives one at a time with throttling:

```powershell
# Example drive registrations with per-drive rules, exclusions, and throttling
& $py -B worker.py add '\\fileserver\Drive01' --name 'Drive 01 - Surveys' `
    --extensions dwg,dxf,pdf,tif,tiff,jpg,png,csv,txt,xls,xlsx,doc,docx `
    --exclude 'Backups,Temp,Recycle,$RECYCLE.BIN,System Volume Information,Old AutoSaves' `
    --layout '{subdivision}/{section}/{lot}' --aliases 'SP=Site plan,HLP=House location,BS=Boundary survey' `
    --interval-minutes 1440 --throttle-ms 5

# Run a single controlled scan first and inspect output
& $py -B worker.py once
& $py -B worker.py list
```

> [!TIP]
> **Smart 100 TB scheduling:** Give active project drives `--interval-minutes 720` or `1440` (with `--watch` enabled for fast updates), and give deep cold archive drives `--interval-minutes 10080` (weekly) or `0` (manual rescan only) so the worker never wastes I/O re-walking frozen archives.

### Phase E â€” Install Scheduled Tasks (Worker, Backup, Health)
Preview first, then install as Administrator:
```powershell
$settings = @{
  Python      = $py
  Account     = 'COMPANY\SitefileWorker$'
  ServiceFile = 'D:\SitefilePrivate\pg_service.conf'
  DataDir     = 'D:\SitefileData'
  Destination = 'E:\SitefileBackups'
  PgBin       = 'C:\Program Files\PostgreSQL\16\bin'
}
.\deploy\Install-Tasks.ps1 @settings          # Dry-run preflight check
.\deploy\Install-Tasks.ps1 @settings -Install # Registers the 3 tasks
```

What gets registered:
- **`Sitefile-Worker`** â€” runs continuously from boot (+ 15-minute watchdog trigger, 5 restart attempts). Pass `--watch --require-postgres` if modifying the task definition for native file change monitoring.
- **`Sitefile-Backup`** â€” runs daily at **02:00** (note: `map-tiles/` is disposable and can be excluded from backups).
- **`Sitefile-Health`** â€” runs every **5 minutes** (exit `0` = healthy, `2` = review needed). Hook Task Scheduler exit codes into your IT monitoring tool (there is no built-in outbound email alert).

### Phase F â€” Optional Local Maryland County & Map Data
If staff use the operator map (Calvert, Anne Arundel, Prince George's, Charles, St. Mary's):
- Run `app.py --external-worker` locally on the admin host, download the needed counties + lot polygons via **Layers & Counties** (~155 MB total compressed for all 5 counties), and keep `map-tiles/` excluded from backups.

### Phase G â€” Release Gates (Before Inviting All 30 Employees)
1. Test **two employees with different NTFS permissions** against the same project search â€” verify denied filenames, paths, and metadata never appear anywhere (search, map, nearby work, relationships, alerts, CSV).
2. Confirm a user **outside all 3 AD groups** is rejected.
3. Revoke a test permission, open a fresh Windows session, and verify access disappears immediately.
4. Reboot the server mid-scan and verify lease recovery + heartbeat resume.
5. Perform **one full restore drill** into an empty test DB using `server_ops.py verify` + `pg_restore --single-transaction`.

---

## 3. How Sitefile Indexes & Retrieves Files

### A. Initial & Scheduled Full Scans (`indexer.py`)
1. **Metadata-only walk:** The worker walks each registered UNC root reading **only** directory entries and file `stat` metadata (`filename`, `relative path`, `size`, `mtime_ns`). **It does not copy, move, lock, rename, or open the bytes of drawings during indexing.**
2. **Safety filters:** Skips dot/temp/lock files (`~$*`, `.*`), `IGNORED_NAMES`, user-defined `--exclude` folders, alternate data streams, and **symlinks/reparse points** (prevents infinite loops or escaping approved shares).
3. **Batched commits (`BATCH_SIZE = 100`):** Every 100 files are committed together inside a short transaction guarded by a **120-second lease** (`lease_until` + `generation`). If the server reboots, committed batches survive and the scan resumes cleanly.
4. **Classification & matching (`organization.py`, `matching.py`):**
   - Extracts subdivision, lot, block, section, project number, document type, and revision using that drive's rules + subdivision aliases.
   - Generates **pending** property match suggestions (never silently overwrites manual corrections or confirmed property links).
5. **Deletion safety:** Files are marked `missing = 1` **only** after a **complete, error-free** full walk of that source. If a share drops offline or errors midway, nothing is marked missing.
6. **Search index update:** Writes a normalized token string into `sitefile.doc_search` (PostgreSQL `to_tsvector('simple', body)` backed by a **GIN index**).

### B. Incremental Change Monitoring (`changes.py` + `worker.py --watch`)
- Uses Windows `ReadDirectoryChangesW` (via `watchdog`) on **scheduled sources (`interval_minutes > 0`)**.
- Coalesces bursty saves (`created`, `modified`, `moved`) for **2 seconds**, checks parent folders for reparse points, reads `stat`, and commits via the same `Delta` / `BATCH_SIZE = 100` pipeline.
- If the OS event buffer overflows (`events_lost`) or an outage occurs, the worker automatically schedules a full reconciliation walk. Deletions and old paths after renames are always finalized by the next full scan.

### C. Optional Deep Content Extraction (Opt-In Only)
- **PDF text & OCR (`pdf_index.py`):** Runs **one PDF at a time** during configured local hours, max **128 MiB / 100 pages / 120,000 chars / 240s timeout**. Extracts embedded text first; uses Windows OCR or Tesseract only for image-only pages.
- **CAD inspection (`cad_tools.py`):** On-demand only via ACadSharp (.NET 8) â€” max **128 MiB / 75s**, extracting layers, title-block attributes, text, Xref paths, and preview linework. Does **not** follow Xref paths on disk.

### D. How an Employee Retrieves a File (`staff/Search.cs` + `staff/search-view.sql`)
1. Employee opens `https://sitefile.company.local` â†’ IIS authenticates via **Windows Auth (Kerberos)** and verifies membership in Readers / Engineers / Admins.
2. Employee enters a query (e.g. `Avondale lot 5`, `21-0482`, or `1842 Willow`).
3. The portal expands up to **10** subdivision alias variants (cached 60s), builds a parameterized `to_tsquery('simple', ...)`, and queries `sitefile.staff_search` in **batches of 60 candidates**. *(Exact project lookups use `documents_project_lookup` index directly; nearby searches use an indexed lat/lon bounding box before great-circle distance.)*
4. **Live permission trimming:** For **each** of the 60 candidates, the portal impersonates the employee's actual Windows token (`WindowsIdentity.RunImpersonated`) and performs `TryOpen` (verifies path is inside `SITEFILE_STAFF_ROOTS`, contains no reparse points, and opens read-only handle). Any unreadable, denied, or exclusively locked file is silently dropped.
5. **Audit-before-return:** Writes an entry to `sitefile.portal_audit` (`account`, `role`, `action`, `outcome`, `returned_count` â€” **no** search terms, paths, or denied counts). Results are only returned after the audit insert succeeds.
6. Employee inspects metadata / map / related revisions / deliverables and clicks **Copy path** to paste the UNC path directly into **Civil 3D** or **File Explorer**. The portal never proxies or downloads the original bytes.

---

## 4. Possible Problems & Challenge Points at 100 TB Scale

| # | Challenge / Risk | Why It Happens in Sitefile | Practical Mitigation |
|---|---|---|---|
| **1** | **HDD seek overhead on spinning drives** | If the 10 TB drives are physical HDDs rather than SSD/RAID-10, metadata walks across millions of files are **seek-bound**, not CPU-bound. | Stagger initial scans one drive at a time overnight, give cold archive drives weekly/manual schedules (`0`), and keep `throttle_ms` low (`0` off-hours). |
| **2** | **Single-server single point of failure** | 1 host runs PostgreSQL, IIS, Worker, and (if local) backups â€” a hardware failure or bad Windows update stops everything. | RAID-1 NVMe for Postgres, **off-host** backup copy (never same box only), documented restore drill, UPS power protection. |
| **3** | **Initial scan time on 100 TB** | Metadata-only `stat` over 10â€“50M files across SMB can take **days to 1â€“2+ weeks** depending on file count, SMB latency, and `throttle_ms`. | Note: `throttle_ms = 5` on 20M files = **27.7 hours** of pure sleep! Use `throttle_ms = 0` or `1` after hours, `5` only during peak workdays, and scan 1 drive at a time. |
| **4** | **PostgreSQL write serialization & bulk size** | `sitefile_postgres.py` opens a connection per transaction and serializes writes with an **advisory lock** per schema (`BATCH_SIZE = 100`). | At 20M+ files, connection-per-batch overhead and GIN index updates add up. Test 2M+ records on target NVMe first; consider connection pooling / larger batches (`500â€“1000`) if initial load lags. |
| **5** | **PostgreSQL `GIN` index & query slowness** | Common terms (e.g. `"plan"`, `"rev"`, `"lot"`) match millions of rows; `ORDER BY document_id DESC` can trigger slow scans. | Already mitigated for 5+ digit numeric parcel queries in `Search.cs`; at 20M+ rows, give Postgres **64â€“128 GB RAM**, run `ANALYZE` after each drive's initial load, and monitor `pg_stat_statements`. |
| **6** | **60-candidate batch filtering hides results** | If a user searches a broad term and lacks access to the newest 60 matches, batch 1 returns **empty** until they click Next. | Normal security behavior (never leaks denied counts). Train staff to narrow searches by project, lot, county, or address â€” and structure AD groups cleanly by department/drive. |
| **7** | **Live SMB `TryOpen` latency under 30 users** | Every search opens up to 60 UNC handles over SMB under impersonation. On busy or slow shares, 60 opens Ã— 30 users can add noticeable latency (and fail if files are exclusively locked in Civil 3D!). | Use **10 Gbps** link between Sitefile server and file server(s), keep antivirus exclusions cautious (don't scan read-only portal probes heavily), and avoid loading all 10 shares over WAN links. |
| **8** | **Kerberos double-hop (KCD) if split across 2 hosts** | When IIS is on a separate box from the file server, users log in fine but searches return **0 results** because IIS can't pass their token to the SMB shares. | Keep Sitefile on the file server if practical (loopback SMB), or enable KCD and confirm the employee's identity in the file server's Security event logs from a **second workstation**. |
| **9** | **Windows `watchdog` buffer overflows** | High-churn drives (field uploads, batch plot exports, Civil 3D autosaves) easily overflow `ReadDirectoryChangesW` buffers across 10 Ã— 10 TB roots. | Exclude autosave/temp folders (`*.bak`, `*.sv$`, `Temp`, `Backups`). `changes.py` catches `events_lost` and queues a full scan â€” schedule full reconciliation scans off-hours. |
| **10** | **100 TB OCR backlog is impractical** | `pdf_index.py` runs **1 PDF at a time** (max 100 pages/PDF, up to 240s timeout). Even 500,000 scanned PDFs at 5s each = **~29 continuous days** of OCR! | Keep PDF/OCR **strictly opt-in**. Prioritize **embedded text only** first (very fast), and run **Force OCR** only on legacy scanned plat/survey folders during nights/weekends. |
| **11** | **Inconsistent naming across 10 drives** | Decades of folders organized differently cause low-confidence matches or missed project numbers. | Use per-drive `--layout`, `--project-prefix`, and `--aliases` rules + **Match review** bulk approval. Plan periodic human review for ambiguous legacy folders. |
| **12** | **Duplicate paths / mapped letters** | Drive letters (`S:\`, `P:\`) differ per workstation or break under the service account; DFS aliases vs direct server names create duplicate catalog entries. | Use **canonical UNC paths only** (`\\server\share\...`). Audit for overlapping shares or alternate hostnames before registering drives. |
| **13** | **Metadata leakage via notes / OCR** | A user who can read a PDF linked to a restricted property can still see cataloged notes/property fields associated with that record. | Audit what sensitive info goes into shared property notes, and confirm `sitefile_portal` credentials are strictly protected (anyone holding that DB password can read the unfiltered views). |
| **14** | **Backup growth & 18-hour backup window** | `server_ops.py backup` makes a **full** `pg_dump` every day at 02:00 (no incremental WAL/PITR built in). At 30â€“100+ GB DB size, daily full dumps consume TBs fast. | Add an automated retention cleanup script (e.g., 14â€“30 daily dumps) and consider PostgreSQL WAL archiving / PITR once the database passes ~50 GB. Keep **separate backups** of the 100 TB originals and ACLs! |
| **15** | **Single-file locked CAD drawings** | Civil 3D or other tools holding an exclusive lock cause `TryOpen` to return `false`, temporarily hiding the file from search results. | Expected fail-closed behavior; document this for staff so they aren't alarmed when an actively edited file disappears briefly during an exclusive lock. |
| **16** | **Portal & C# code not yet compiled/tested on target** | The `.NET 10 SDK` and licensed Civil 3D 2025 are required to run `dotnet publish`, `tests/StaffChecks`, and verify the Civil 3D palette. | Complete `dotnet publish` + `dotnet run --project tests/StaffChecks` and the [PHASE12.md](PHASE12.md) two-account pilot before rolling out to all 30 employees. |

---

## 5. Recommended Rollout Timeline

1. **Week 1 â€” Pilot & KCD:** Stand up the server, PostgreSQL, IIS, and AD groups. Run `StaffChecks` and register **one** small project folder (~10kâ€“50k files). Validate Kerberos delegation and permissions with 2â€“3 employees.
2. **Week 2 â€” Rules & 2 Drives:** Tune `--layout`, `--project-prefix`, `--aliases`, and exclusions on 2 active drives. Watch SMB load, RAM, and query latency during normal business hours.
3. **Week 3â€“5 â€” Remaining 8 Drives (staged):** Add 1â€“2 drives every few days, running initial scans off-hours. Run `ANALYZE` on PostgreSQL after each major import and check `Sitefile-Health` + backup size/duration.
4. **Week 6 â€” Full 30-Employee Launch & Targeted PDF Indexing:** Onboard remaining staff after release gates pass. Turn on **embedded PDF text** for selected high-value folders first, followed by scheduled night/weekend OCR only for legacy scanned archives.
