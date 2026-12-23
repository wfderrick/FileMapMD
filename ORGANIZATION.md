# Organizing an engineering archive

## Try the sample

1. Open **Explore sample library**, then **Manage → Sources**. Under **Survey archive → Settings → Recognition rules**, preview a relative path. Use the layout and example below to interpret the order of the folders.
2. Open **Health** to see coverage for both fictional drives and the directly stored files. Under **Duplicates**, find two copies of revision A. **Revisions** includes revision B from the other drive.
3. Under **Match review**, compare the evidence with the file paths and proposed properties. Select both sample rows, choose **Assign selected**, check the summary and confirm. The sample database is temporary.
4. Open **Properties** and search for `Pine Ridge lot 14`. Open the property, expand **Document history** and compare the revision labels and source names.

## Upgrade an existing library

Back up the catalog and its managed files, then stop older console and worker processes before starting this version. Use the same version and database settings on every operator and worker host. Starting this version adds fields and tables to the existing database. SQLite uses schema version 5. PostgreSQL needs schema update privileges.

**For existing records**, use the following command once with the same `FILEMAPMD_DATA_DIR` and, if applicable, `FILEMAPMD_POSTGRES_DSN` as the console. Run it during a quiet period for a large archive.

```powershell
python -B worker.py enrich
```

This command reads stored paths and filenames without opening original files. It updates the search index in batches of 100, skips records already processed and can be rerun after interruption. It preserves existing nonempty project numbers, revisions, and categories other than **Other** in legacy records. Older libraries do not distinguish original automatic labels from manual ones. New records track staff corrections. A fresh library needs no backfill.

Use **Scan now** on registered sources after enrichment to refresh match suggestions. Rescanning also analyzes old links. The **Health** overview shows a reminder while active entries still lack recognition data. This matters for revision and linked duplicate coverage.

## Set up each drive

Register each approved project root separately. The available settings are in **Manage → Sources → Settings → Recognition rules** and **Manage → More → Pilot → Project folder**. Preview reads example text only. Use a path relative to the source. A pilot tests the rules in a temporary catalog. Pilot settings are independent of saved source settings.

| Example below a selected source | Folder layout | Additional rule |
| --- | --- | --- |
| `Pine Ridge/3/14/CE-102 HL Rev B.dwg` | `{subdivision}/{section}/{lot}` | Prefix `CE` and code `HL=House location` |
| `Projects/2025/21-0482/Issued/SP Rev A.pdf` | `Projects/*/{project_number}` | `SP` is a built-in site plan code |
| `Chesapeake Ranch Estates/14-Section-3.dwg` | `{subdivision}` | A leading lot number in this format needs a subdivision layout |
| `Subdivision Pine Ridge/Blk B/Lot 14/Section 3/HLP.dwg` | Leave blank | Labeled fields and HLP are recognized directly |

- Each layout component matches one folder from the root. Use a literal folder, `*` to skip one, or a field from `{subdivision}`, `{lot}`, `{block}`, `{section}`, `{project_number}`. Use a field once. Additional subfolders are allowed. Slashes and backslashes both work. A matching layout takes precedence over labels.
- A custom project prefix starts with a letter and may contain up to 16 letters and digits. Common year and job codes such as `21-0482` and `Job 00172` work without a custom prefix. Use the project number filter for exact searches.
- Codes use comma-separated pairs, such as `SL=Site plan,HL=House location`. Codes match whole words. Use the document types listed in the form. Standard examples include HLP, SP, LGP, SWM, ASB and BND. Type detection checks the filename and then folder names. These are suggestions inferred from text. Open a document to compare **Detected from name and path** with its editable metadata.
- Saving changes queues another scan for active sources. Paused and disabled sources stay paused or disabled. Existing assignments and staff corrections to type, project number and revision are preserved on future scans. Rule changes leave source files in place.

On a server without a desktop, substitute the appropriate source ID and folders.

```powershell
python -B worker.py list
python -B worker.py settings 1 --layout '{subdivision}/{section}/{lot}' --project-prefix CE --aliases 'HL=House location'
python -B pilot.py --folder '\\fileserver\Survey\Sample' --layout '{subdivision}/{section}/{lot}' --limit 500
```

## Match files across drives

A new property can start with an address, parcel ID, or a subdivision and lot. Add block and section where available to distinguish repeated lot numbers. When property or known project details change, scan the affected sources again. For a new archive, assigning a known project first and rescanning other drives lets the same project number suggest additional files.

A lot number alone cannot produce a subdivision match. Conflicting qualifiers prevent that lot association. An address or project may still identify a candidate with a warning. Multiple candidates always require review. A unique parcel or agreeing clues can increase confidence. Review the original path and project before assigning.

Selections apply to the current page of 20. Only one candidate per document can be assigned. The server checks the current evidence and eligibility again before committing all decisions together. If a row is stale, refresh and review again. Dismissals persist for that file and property. To correct an assignment, use **Document details → Edit**.

## Interpret Health and history

- **Overview** counts current records from enabled sources, stored copies and one-time links. Missing files have their own count. **Classified** means the current type differs from **Other**. **Assigned** means a property has been saved. A file with several pending candidates counts once in the dashboard. Click a count to review the corresponding records.
- **Duplicates** compares current stored copies by SHA-256. Linked files with identical case-insensitive names and sizes are possible duplicates only. FileMapMD reads no linked contents for this report. Different names can hide duplicates. Neither report deletes or merges files.
- **Revisions** groups separate records by normalized filename without explicit revision labels, extension, and shared context. Context uses property and project if assigned, then project, then the linked parent folder. Examples include `Rev B`, `R02` and `v3`. One unlabeled base file can appear with a labeled revision. The report identifies candidates for review and makes no determination about which plan is approved or superseded. Reports display up to 25 members per group.
- **Document history** on a property shows all versions currently assigned to that property, in catalog addition order. Use each stored version’s download arrow to retrieve that version. A linked drawing points to a live file. FileMapMD does not archive its previous bytes or create an audit log of every assignment.

Before expanding, test the rules against each representative share using [PILOT.md](PILOT.md) and follow [NETWORK.md](NETWORK.md). For optional PDF text and OCR, see [PDF.md](PDF.md). Path recognition does not inspect file contents or CAD geometry.
