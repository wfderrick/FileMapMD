# Pilot a shared engineering archive

This release is a pilot. Default scans index file metadata and links. [PDF text and OCR](PDF.md) can be enabled separately for approved files. FileMapMD leaves source files and Civil 3D references in place. Operators can [inspect selected DWG and DXF files](CAD.md) independently of folder scans. Each source can have its own settings. The operator console includes an interactive Maryland parcel map. See [MARYLAND.md](MARYLAND.md).

## Choose a small first project

Start FileMapMD and open **Explore sample library**, then **Manage → Sources**, before connecting a real folder. Verify the two fictional sources and review their suggested matches. Changes here are temporary.

For a company pilot, start with a representative project on a single share. Select one with site plans, house locations, survey data, and Civil 3D dependencies. Have the server administrator choose the source identity, a protected local data directory outside Git, and a recoverable backup location. The indexer needs read and directory-list access to the project. It does not need write access there.

The Python operator console binds to loopback. Use a trusted machine with restricted local logins. Its upload, download, source and review tools have full catalog privileges. Do not publish or proxy this interface for other staff. The optional [staff site](staff/README.md) is a separate read-only application.

Before registering a folder, use **Manage → More → Pilot** or the independent [pilot CLI](PILOT.md) to check the scan rules and timings without adding records to the catalog. Once registered, a source card shows the completed worker run’s elapsed time, average files per second, unchanged files and skips.

## Register sources

In **Manage → Sources → Add source**, select an approved folder using the desktop picker on the host running FileMapMD. Use canonical UNC paths such as `\\fileserver\Surveys\Calvert`. If the server lacks an interactive desktop use the CLI below. A saved source can have these settings.

| Setting | Effect |
| --- | --- |
| File extensions | Comma-separated list, such as `dwg,dxf,pdf`. Blank uses the supported engineering and office extensions in `catalog_folder.py`. |
| Skip folders | Exact case-insensitive directory names at any depth. Enter names such as `Temp,Superseded`. No globs. |
| Recognition rules | Set a folder layout, project prefix and custom document codes. Test a relative path in **Preview rules**. See [ORGANIZATION.md](ORGANIZATION.md). |
| Rescan every | Delay in minutes after completion, from 0 to 10,080. Zero is manual. Scheduled scans revisit folder entries to find additions and changes. |
| Delay per file | Milliseconds per eligible file, from 0 to 10,000. Use a small test before setting a delay for a large source. |

Rule changes trigger a fresh pass for active sources. Previously cataloged files remain searchable when filters narrow. These rules govern scanning only. To withdraw an entire source from staff search, use **Disable**. To protect individual files, use existing Windows permissions.

Avoid duplicate paths to the same share. The worker rejects overlapping canonical directories but cannot identify every server alias or DFS mapping. It skips links, junctions, dot-prefixed entries, common temporary/lock files, and the active data directory. The desktop picker never accepts a root path from an HTTP request.

## Run a separate worker

Use the same code version, local data directory, and database configuration for both processes. For PostgreSQL follow [POSTGRES.md](POSTGRES.md) first. The example commands use PowerShell from the repository root. Replace the server and share names.

```powershell
$env:FILEMAPMD_DATA_DIR = 'D:\FileMapMDData'
python worker.py add '\\fileserver\Surveys\Calvert' --name Surveys --extensions dwg,dxf,pdf --exclude Temp,Superseded --interval-minutes 720
python worker.py add '\\fileserver\Projects\Pilot' --name Design --interval-minutes 1440
python worker.py list
python worker.py once
```

Registration queues an initial scan. **once** processes one due source then exits. To run continuously, use the following in a server session or as the long-running program in a Windows Task Scheduler task at startup. Configure the task with an absolute Python executable and script path, a working directory, a permitted Windows identity, access to the same environment settings, and restart on failure. A virtual environment with the PostgreSQL driver is needed for that backend. No scheduled tasks or services are installed automatically.

```powershell
python worker.py run
```

In another session with the same settings, start the console without its embedded worker.

```powershell
python app.py --external-worker --open
```

Use the dashboard or the following examples with the source ID from **list**.

```powershell
python worker.py pause 1
python worker.py settings 1 --interval-minutes 360 --throttle-ms 2
python worker.py resume 1
python worker.py scan 1
python worker.py disable 1
python worker.py enable 1
```

Each worker processes one source at a time. An active scan has a renewable two-minute database lease. A fresh worker can reclaim an expired scan. Resume and crash recovery start another walk from the root, recognizing committed paths. They do not continue at an exact directory offset. A slow network operation may delay a pause. The dashboard reports scanned files, additions, changes, and errors without estimating a percentage before the full walk is complete.

## What happens when files change

- The index stores one reference per normalized path. The first pass links files in small transactions. Repeated scans compare file size and modification time. Files with identical size and modification time do not count as changes.
- A complete, error-free scan flags absent in-scope paths as missing. A missing row stays in the operator catalog and is excluded from staff search. Restoring the original path and scanning again clears the flag. A rename generates a new link. Review moves manually.
- Root outages are retried after a minute. A partial walk preserves older links and reports an error. Resolve access problems and scan again. No service can detect changes while its worker is stopped.
- Repeated scans look for normalized street addresses, tax account or parcel identifiers, subdivision and lot details, and known project numbers in each folder name and filename. Each suggestion needs a human decision. A single parcel or several agreeing clues can show high confidence. Multiple possible properties always require review. Dismissals persist for that pair. Accepted assignments remain in the catalog. Rescan after changing property data.

## Before expanding

Time a complete and repeat scan on each type of share. Record file count, error count, database growth, network load and search response times. Include a disconnected drive, a renamed project, a locked drawing, and two employees with different permissions. Check the original drawing from Civil 3D with its references. Validate a backup restore. The automated and local fixture checks cannot predict throughput or permission behavior across ten terabytes on the company network.
