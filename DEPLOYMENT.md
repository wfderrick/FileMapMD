# FileMapMD · Windows deployment pilot

Use one dedicated Windows server for the worker and a separate IIS application for staff. PostgreSQL can be local or on a managed database host. Start with one approved UNC subfolder and a small group of employees. The project files stay on their existing shares. Do not publish the Python console, its data directory or the repository through IIS.

From the distribution, run commands in the server directory. Publish only the sibling portal directory. From source, use the repository root and build the IIS output as described in staff/README.md. **Manage → More → Server** in the local console reports evidence from the connected catalog. It cannot confirm IIS, task registration, delegation or access from a workstation.

## 1. Prepare an isolated catalog

- Back up any existing database and the entire private data directory first. Stop earlier consoles and workers. Rehearse on a copy. Plan a maintenance window for building the project index.
- Prepare Python 3.11 or later, PostgreSQL with matching pg_dump and pg_restore, and the .NET 10 Hosting Bundle for IIS. Use approved package sources. The optional CAD reader still needs the separate .NET 8 Windows Desktop runtime. Only the browser and Civil 3D are needed at staff desks.
- Give the worker a domain service account with read and traverse rights on the approved UNC folders. Use a group managed service account (gMSA) authorized on the server for the task template. Grant it batch logon and access to its dedicated local data and backup destinations. Only IT should be able to modify application code, Python, PostgreSQL tools or task definitions.
- Create a dedicated UTF-8 database. The worker connects as the FileMapMD schema owner. Create a separate, non-owner PostgreSQL login named sitefile_portal with CONNECT and no inherited catalog rights. Neither login needs superuser privileges.
- Store a libpq service file containing a [sitefile] section outside both application folders. Set host, port, dbname, user, approved authentication and connection protection. For remote TLS use sslmode=verify-full and a trusted sslrootcert. Restrict the file and any password file to the relevant service and administrators. Never put secrets in scripts or machine-wide environment variables. The portal uses its own protected Npgsql configuration.
- Prepare separate directories for the library and backup sets. Keep both outside indexed shares. Use UNC paths instead of mapped letters and check for alternate paths to the same folder. The optional `map-tiles/` cache inside the data directory holds disposable public map imagery and parcel boundaries and can be excluded from backups.

~~~powershell
python -m venv .venv
$py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $py -m pip install -r requirements-server.txt
$env:PGSERVICEFILE = 'D:\FileMapMDPrivate\pg_service.conf'
$env:FILEMAPMD_POSTGRES_DSN = 'service=sitefile'
$env:FILEMAPMD_DATA_DIR = 'D:\FileMapMDData'
~~~

For an existing SQLite library, follow POSTGRES.md and run the migration once before initializing a new catalog. Preserve its files directory. For an empty or existing PostgreSQL database run the following to initialize or update the tables and inspect sources.

~~~powershell
& $py -B worker.py list
~~~

As catalog owner, run staff/search-view.sql followed by staff/grants.sql in the intended database. Use a fresh portal login if upgrading from a pilot with broader grants. The grants script adds privileges and does not remove old ones. Never share this credential with employees. The portal reads candidate metadata, file relationships, subdivision rules, health totals and the 50 newest audit records through five views. It can insert audit events and manage the signed-in user's saved searches and watches. It has no edit rights on the engineering records. Keep the portal login separate from the database owner and deny it any role that bypasses row-level security.

For a Phase 12 upgrade, stop the previous worker and console, back up the database and managed files, then initialize the new catalog as above. Start the operator with the same data directory that holds the county snapshots. The operator fills the coordinate index when it first sees each snapshot, on directory refresh and on property changes. Check **Manage → More → Server**, reapply both SQL scripts before publishing the staff site, then restart the updated worker. Confirm the staff views are detected and complete the [two-account pilot](PHASE12.md). Keep the old application package and its matching backup together for rollback. Refresh downloaded counties from **Properties → County directory** or [MARYLAND.md](MARYLAND.md).

~~~powershell
& $py -B worker.py add '\\fileserver\Surveys\Pilot' --name 'Pilot' --extensions dwg,dxf,pdf --interval-minutes 720
& $py -B worker.py once
& $py -B worker.py list
~~~

Review the source and file counts. Choose interval and exclusions per root. A zero interval means manual scanning and disables change monitoring for that source. Watch the load on the file server during a normal workday. Increase coverage in stages. Keep PDF and OCR processing opt-in.

## 2. Configure staff access

Use an isolated IIS application pool, HTTPS binding and Windows Authentication. Disable anonymous access and directory browsing. Keep application files read-only to the pool. Set the following variables in protected app-specific configuration. Recycle the pool after configuration changes.

| Variable | Example or purpose |
| --- | --- |
| FILEMAPMD_STAFF_DB | Npgsql connection for sitefile_portal with verified database identity |
| FILEMAPMD_STAFF_ROOTS | \\fileserver\Surveys\Pilot or multiple explicit UNC folders separated by semicolons |
| FILEMAPMD_STAFF_GROUP | COMPANY\FileMapMDReaders |
| FILEMAPMD_ENGINEER_GROUP | COMPANY\FileMapMDEngineers |
| FILEMAPMD_ADMIN_GROUP | COMPANY\FileMapMDAdmins |

The reader group is required. Engineer and administrator groups are optional. Use distinct domain-qualified names. Membership in any configured group admits the employee. Administrator takes precedence over engineer, followed by reader. Review nested membership with IT.

| Role | Browser capabilities |
| --- | --- |
| Reader | Search permitted files, copy paths, save searches, watch updates, inspect results and export a CSV of the current batch |
| Engineer | Reader actions, exact project searches and nearby project history |
| Administrator | Engineer actions and Server health and activity |

Every role must pass a live read check for each candidate under the employee's Windows token. The portal excludes managed uploads and files outside approved roots. Roles do not grant write access, bypass share or NTFS permissions, or change rights when an employee opens a file in Civil 3D. Review the sensitivity of indexed notes and property data linked to readable files. The Civil 3D palette in this release is for the private workstation console. Staff can paste copied paths into Civil 3D.

IT must verify Kerberos delegation to SMB for this domain and IIS identity. Confirm the actual employee identity on the file server from a second machine. If authorized searches return empty results, check that identity and the UNC allowlist. Never substitute the worker's credentials for a failed access check. See [Microsoft Windows Authentication](https://learn.microsoft.com/en-us/aspnet/core/security/authentication/windowsauth?view=aspnetcore-10.0).

FileMapMD records authenticated sessions, searches, project requests, personal workflow actions, previews, nearby requests, exports, health views and rejected role checks in sitefile.portal_audit. Fields include time, account, role, action, outcome and count returned. Search terms, file paths and denied candidate counts are omitted. Audit insertion must succeed before results are returned. Use IIS logs for authentication failures and file-server auditing for actual file opens. Set access, archive and retention rules for all logs. Database owners can change the audit table.

## 3. Back up and monitor

~~~powershell
$settings = @{
  Python = $py
  Account = 'COMPANY\SitefileWorker$'
  ServiceFile = $env:PGSERVICEFILE
  DataDir = $env:FILEMAPMD_DATA_DIR
  Destination = 'E:\FileMapMDBackups'
  PgBin = 'C:\Program Files\PostgreSQL\16\bin'
}
.\deploy\Install-Tasks.ps1 @settings
& $py -B server_ops.py backup --data-dir $settings.DataDir --destination $settings.Destination --pg-bin $settings.PgBin
~~~

The preview checks the current caller's setup. Test with the task identity on the server as well. Confirm it can connect, read a permitted source, write backups and run Python. Rehearse the restore below. Once authorized on the target host, run the installer as an administrator with the Install switch.

~~~powershell
.\deploy\Install-Tasks.ps1 @settings -Install
Get-ScheduledTask -TaskName 'FileMapMD-*' | Get-ScheduledTaskInfo
& $py -B server_ops.py health
& $py -B app.py --external-worker --open
~~~

| Task | Schedule and behavior |
| --- | --- |
| Sitefile-Worker | Startup and a 15-minute fallback trigger starting one minute after registration. Overlapping runs are ignored. Five one-minute retries on failure. |
| Sitefile-Backup | Daily at 02:00 server time, with two retries at 30-minute intervals |
| Sitefile-Health | Every five minutes. Exit 0 means healthy, 2 means review needed, other failures indicate a probe or configuration error. |

The installer refuses to replace existing tasks. If registration fails midway, review the created tasks before retrying. See [Microsoft task settings](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset?view=windowsserver2025-ps). Connect the health task's result and missed runs to the company's monitoring system. There is no outbound alert delivery. The portal shows the most recent check when opened or refreshed. Investigate a heartbeat older than two minutes, a failed backup or one older than 26 hours, source failures, expired leases, no enabled sources or failed PDFs.

The worker reports every 20 seconds. New and modified files on scheduled roots are coalesced for two seconds, then processed in small batches. Notifications can be missed during outages. Deletions and old paths after a rename require a successful reconciliation scan. Queue overflow requests a full scan of that source. Paused, disabled and manual sources receive no incremental writes. A restart reclaims expired leases. Committed batches survive and a full scan resumes from the root.

## 4. Rehearse recovery

Each completed folder contains a custom PostgreSQL dump of the sitefile schema, inventoried immutable uploads, checksums and a manifest. pg_dump and the inventory use the same [exported snapshot](https://www.postgresql.org/docs/16/functions-admin.html#FUNCTIONS-SNAPSHOT-SYNCHRONIZATION). The job reads the archive with pg_restore and checks the copied bytes before publishing the folder. Ignore .partial sets. Verification detects damage and does not authenticate an untrusted archive. Use protected off-host storage and monitor capacity. Every run makes a full copy. Apply the company's retention policy separately.

Keep independent backups of the original shares, ACLs, application configuration, credentials, certificates, database roles, county snapshots and any other data outside the FileMapMD schema and managed files.

1. Use a trusted backup, an isolated machine without live share access, an empty test database and an empty test data directory. Keep all workers stopped. Configure a separate libpq service named sitefile_restore with the test owner and test database. Verify its host and database independently.
2. Run each command below separately and stop on any failure. Substitute the selected complete folder.

~~~powershell
$set = 'E:\FileMapMDBackups\REPLACE_WITH_COMPLETE_SET'
& $py -B server_ops.py verify $set
& "$($settings.PgBin)\pg_restore.exe" --single-transaction --no-owner --no-privileges --dbname='service=sitefile_restore' "$set\catalog.dump"
Copy-Item -LiteralPath "$set\files" -Destination 'D:\RestoreTest\files' -Recurse
~~~

3. Reapply portal grants to the test login. Check source totals, properties, document versions, issue confirmations, relationships, personal preferences, PDF search, a managed revision and the audit history. Treat restored health records as historical. Validate against isolated copies of linked files before permitting network access. Record elapsed recovery time and compare it to the firm's requirements.
4. For rollback, stop the IIS application, disable and stop the three tasks, preserve the failed state, then restore the previous application and matching pre-upgrade database and files. Verify before changing bindings or restarting tasks. Never restore over a running catalog.

See [pg_dump](https://www.postgresql.org/docs/16/app-pgdump.html) and [pg_restore](https://www.postgresql.org/docs/16/app-pgrestore.html).

## 5. Release gates

- Confirm an employee outside all three groups is denied. Verify each role, including direct requests to restricted operations.
- Search the same project from two authorized accounts with different access. Include one denied file, an adjacent folder, an offline root and a locked drawing. Revoke access and repeat with a refreshed Windows session. Confirm neither names nor metadata of inaccessible files are returned.
- Confirm staff can open a permitted drawing with its external references intact. Check audit outcomes and recovery when the audit insert is unavailable.
- Add, edit, rename and remove test files. Reboot the pilot server during a scan. Check heartbeat recovery, resulting file counts, automated backups and a full restore. Measure latency over SMB at expected concurrency before admitting more staff.
- Keep the operator console restricted to a trusted host. Anyone able to use that local service has catalog management privileges. Issue staff only the IIS URL.
