# Optional PostgreSQL catalog

SQLite remains the default for the local pilot. Set `FILEMAPMD_POSTGRES_DSN` only on the host running the library and indexer to opt in to PostgreSQL. The sample library stays isolated in temporary SQLite storage. A database connection alone does not authenticate employees or check their Windows file permissions.

## Prepare a pilot

1. Use a dedicated empty UTF-8 PostgreSQL database. A database administrator should provision a service identity for the catalog. It must be able to create the `sitefile` schema and own its tables. Keep that identity separate from staff access. Use the organization's approved database authentication and connection settings.
2. Use the same protected local data directory for the app and worker. The database holds metadata, search indexes and links. Uploaded versions remain as files in the `files` subdirectory. Account for both when planning backups.
3. Install the optional driver in a virtual environment. The following commands use PowerShell in the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-postgres.txt
```

The examples below assume an administrator has configured a PostgreSQL client service named `sitefile_pilot` on this host. A libpq connection string also works. Keep passwords out of the command line, source tree and logs.

```powershell
$env:FILEMAPMD_POSTGRES_DSN = "service=sitefile_pilot"
$env:FILEMAPMD_DATA_DIR = "D:\FileMapMDData"
```

## Copy an existing SQLite library

Skip this section for a fresh, empty PostgreSQL catalog. For an existing library, stop the app and workers first. Back up the whole SQLite data directory including its managed files. Confirm that the example data directory above points to the library to copy.

```powershell
.\.venv\Scripts\python.exe sitefile_postgres.py migrate
```

The command takes a read-only SQLite snapshot, checks integrity, then streams catalog rows into empty PostgreSQL tables. It preserves IDs, file references, revision history, stored attributes and source/review metadata available in the snapshot. It converts search records to indexed PostgreSQL text, verifies counts and search coverage, and restarts generated IDs above imported values. A failure rolls back all imported rows. Empty tables created during initialization may remain. Migration refuses to merge into a populated destination.

Migration leaves source files, linked project folders and managed copies in place. If moving the library to another host, restore the entire managed data directory there first. Check linked paths from the new service identity. A mapped drive recorded on a workstation may be unavailable on the server.

## Start and verify

```powershell
.\.venv\Scripts\python.exe app.py --open
```

Compare record counts, a parcel search, a linked drawing and both current and prior stored versions with the original. Verify a small source scan and manual match review before attempting larger archives. Keep the same environment when launching any separate indexing or import command. Environment settings shown here affect only this PowerShell session and its child processes.

Back up the PostgreSQL catalog and managed `files` directory together while writers are stopped. Back up linked originals separately. The retained SQLite file is a pre-migration snapshot. Changes made in PostgreSQL do not sync back to it. To revert before any production writes, stop writers and clear the PostgreSQL setting with `Remove-Item Env:FILEMAPMD_POSTGRES_DSN`, then reopen the original SQLite library.

## Test the adapter

Use a separate disposable test database. Keep the production variable unset. Run `.\.venv\Scripts\python.exe -B -m unittest tests.test_postgres -v` after setting `FILEMAPMD_TEST_POSTGRES_DSN` in the test session. Each integration test creates a uniquely named test schema and removes that schema on completion. Without the test setting only offline checks run.

The adapter uses PostgreSQL GIN text indexes for word-prefix search. It serializes FileMapMD writes per schema with a transaction-scoped advisory lock to preserve duplicate checks and indexing consistency. The current adapter opens a connection per transaction. Benchmark your actual database latency, file-share latency and scan settings before sizing production throughput.
