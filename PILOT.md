# FileMapMD indexing pilot

Use this test to decide which project folders and file filters to try first. The pilot reads filenames, paths, file sizes and modification times. It builds a temporary SQLite catalog, scans the same folder again, times searches, then removes the temporary catalog. It leaves the project tree and the live catalog unchanged.

## Try the built-in simulation

1. Start **Start FileMapMD.cmd** on a trusted operator workstation. Open **Manage → More → Pilot**.
2. Keep **Simulated files** selected, enter **1000**, then click **Run pilot**. The sample library also offers this option.
3. Look for 400 CAD, 400 PDF and 200 other files. For an uninterrupted run, the rescan should show 1,000 unchanged files and zero new records. Expand **Document types inferred from filenames** to see the site plans and house locations.
4. Use **Save JSON** to keep a report, or **Print report** to print the comparison. The console keeps the five most recent reports per library in memory until the server stops. Reports contain dates, timings and totals, with no paths, filenames, filter text, project numbers or search terms.

Every complete set of 25 simulated files represents a fictional project. The files contain no drawing or document data. Different projects intentionally use some identical names. This checks that the index tracks full paths.

Starting the operator console also opens the configured library and normally starts its scheduled worker. A pilot never pauses other scans. For an isolated test without opening the live library or starting a worker, use the command line below.

## Test a real project

Choose one small, approved folder for each layout. For example, use a design project with Civil 3D drawings, a survey project with field data, then an issued plans folder with PDFs. Choose folders below the share root. Start with 100 to 1,000 eligible files. A capped walk takes the first eligible files encountered in directory order and may miss entire branches.

1. Run under the Windows account intended for indexing. It needs list and read access only. Use protected local temporary storage. On Windows the pilot rejects a network location for its temporary catalog. If needed, set `TMPDIR` to an existing private local folder outside the projects before launching.
2. In the local library, open **Manage → More → Pilot → Project folder → Choose folder**. Prefer the original UNC project path. Only the desktop picker can authorize a path for the browser. Selecting a folder for the pilot does not authorize registration.
3. Optionally set **File and folder filters**. Use `dwg,dxf,pdf` for a drawing and plan check. Leave extensions blank to use all supported types. Skip obsolete folder names such as `Temp,Superseded`. These are exact case-insensitive names. Try [recognition rules](ORGANIZATION.md) if the drive has a consistent folder layout or project code. Start the pilot.
4. Use **Cancel pilot** to stop early. Leaving the tab does not cancel a run. Return to **Pilot** to see progress. A blocked Windows network call may delay cancellation, the time limit or shutdown. Normal completion and cancellation remove temporary files. After a forced termination, ask the operator to check for abandoned `sitefile-pilot-` or `sitefile-fixture-` directories in the protected temporary location.
5. Save each result before the next test. Record which share and filters it represents separately. Each new folder run requires a fresh selection. Nothing is automatically registered or scheduled.

## Run on a server without the desktop picker

From PowerShell in this repository, use Python 3.11 or later with SQLite FTS5. Start with the simulation. Replace the second example's server, path and output filename with approved locations. The output file must be new and outside the scanned tree. Omit `--output` to print the JSON.

```powershell
python -B pilot.py --sample --limit 1000
python -B pilot.py --folder '\\fileserver\Surveys\PilotProject' --limit 1000 --extensions dwg,pdf --exclude Temp,Superseded --output "$env:USERPROFILE\Documents\pilot-survey-01.json"
```

The CLI ignores `FILEMAPMD_POSTGRES_DSN`. Set `FILEMAPMD_DATA_DIR` or supply `--data-dir` to identify the active catalog to skip if it differs from the default. Keep the live catalog outside the folders being indexed. The pilot will reject the catalog itself and any project containing the temporary storage root.

An exit code of 0 indicates two complete passes with files in the rescan. A partial or empty result returns 2 and still produces a report. The argument parser also uses 2 for malformed arguments, with an error instead of a report. A setup or storage failure returns 1. Ctrl+C interrupts the CLI.

## Read the report

| Field | Meaning and next action |
| --- | --- |
| Full or partial scan | Each pass is limited to 100–10,000 eligible files, 100,000 directory entries, 5,000 folders, 128 levels below the root and about 120 seconds. The timer is checked between operations. A partial result identifies the limit or counts read errors. Narrow the tree or fix access and retry. |
| Missing | Only reported on the second pass if both walks completed without errors or limits. A dash or JSON `null` means the test could not establish a count. A rename can appear as one new and one missing path. |
| Unchanged | Path, size and modification time matched. No contents or hashes are compared. Investigate unexpected edits, new files or missing paths during an otherwise quiet test. |
| Repeated filenames | Extra occurrences beyond the first, ignoring case. Project subfolders frequently reuse names. This count does not establish duplicate content. |
| Long paths | Paths at least 260 UTF-16 code units long. Check a representative drawing with its references using your own Windows and Civil 3D versions. |
| Skipped and errors | Filters, temporary files, shortcuts, junctions and unsupported formats contribute to skips. Access and invalid metadata failures count as errors. Test smaller branches to isolate the issue. |
| Formats and inferred types | File formats come from extensions. Site plans, house locations and other types are inferred from filenames, folder names and source rules. Many **Other** files can indicate naming conventions that need custom rules. |
| Source bytes and catalog size | Logical file sizes and temporary SQLite database size. Use server monitoring to measure network traffic and disk utilization during a real scan. |
| Speed and search | Pass times cover walking and indexing metadata. The search figure is the median of five local queries using one to three filename tokens when files are available. Sample generation and cleanup are outside the scan timings. The pilot omits production source tracking, property matching, employee permission checks and PostgreSQL. |

## Before expanding to another share

- [ ] Resolve unexpected errors, changes and incomplete scans. Compare several representative folders and record their filters and account.
- [ ] Follow [NETWORK.md](NETWORK.md) to register just one approved project in a test catalog. Compare first and repeat scan speed in **Sources**. Check network and disk load during both. Use [POSTGRES.md](POSTGRES.md) to test the intended server database.
- [ ] Check a known lot from a downloaded Maryland county in **Properties → County directory** and compare its address, parcel ID and project number. Check suggested matches from different drives before accepting them. See [MARYLAND.md](MARYLAND.md).
- [ ] In a disposable test tree, rename and restore a file and simulate an unavailable share. Check that a partial walk never marks unaffected files as missing. Never disconnect a production drive for this exercise.
- [ ] Use [staff search](staff/README.md) with two Windows identities and different permissions. Verify excluded files stay hidden and an authorized user can open the original drawing in Civil 3D with Xrefs and data shortcuts intact.
- [ ] Restore the catalog and uploaded files into a separate test environment. Verify a stored revision, a property assignment and an original linked path. Confirm separate backups for the originals.

These measurements apply to the tested folder and machine. Measure the actual worker and staff search on each share before planning a rollout across the full archive.
