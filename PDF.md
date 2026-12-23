# Search inside PDFs

PDF text is optional. Start with the fictional sample, then try a few approved files before enabling automatic processing. FileMapMD reads the current PDF locally. It saves searchable text in the catalog and leaves the original file, metadata and property assignment unchanged.

## Set up the worker

1. Back up an existing library before upgrading. Use the same FileMapMD version on the console and worker. See [Upgrade an existing library](ORGANIZATION.md#upgrade-an-existing-library).
2. On the Windows computer that will process the files, run **Setup PDF tools.cmd** from the repository. It installs the PDF tools in a separate `.pdf-venv` folder. For a desktop installation, this is the computer running **Start FileMapMD.cmd**.
3. For scanned pages, enable English OCR in the Windows language options or install Tesseract with English language data. Make `tesseract.exe` available on the worker account's `PATH` or set `FILEMAPMD_TESSERACT` to its full executable path. Restart the worker after changing its environment. Embedded text works without an OCR engine.

## Verify both pages

Open [the sample library](http://127.0.0.1:8765/demo/#pdf) on the desktop. Under **Manage → More → PDF text**, select **Try sample PDF** and wait for processing to finish. Search the sample library for each word separately.

| Search | Expected result |
| --- | --- |
| `Seawall` | Page 1 of the Harbor Point transmittal has embedded text. |
| `Kingfisher` | Page 2 is a picture of a field report. Only OCR can read this word. |

Open the result and compare its text snippets with the original pages. If only the first search works, check the worker's OCR setup and process the sample again in automatic mode. The sample library is separate from your catalog and lasts until the server stops.

## Choose which PDFs to read

Return to the local library. Each of these choices is independent.

- **One document**. Open the document details and use the PDF text controls for the current version. Use this option to retry a file or switch modes.
- **Existing files**. Under **Manage → More → PDF text**, select a registered source or stored copies. Queue a batch of 1 to 500 previously unprocessed PDFs. Start with a small batch and inspect the results before repeating.
- **Future files**. Enable watching separately for the chosen source or stored copies. Later scans can queue new, changed or restored PDFs. New uploads and revisions can also enter the queue. Watching leaves the existing backlog alone.

| Mode | When to use it |
| --- | --- |
| Automatic | Start here for mixed reports. FileMapMD uses embedded text where available and tries OCR on pages with little usable text. |
| Embedded text only | Read the PDF text layer quickly. Image-only pages stay unsearchable. |
| Force OCR | Try this when selectable text is garbled. The worker attempts OCR on every page, which takes longer. |

In **Files → Filters → PDF text**, select **Unprocessed**, **Failed**, **Partial** or another state. Combine it with a source filter to review one drive. The counts above **Recent PDFs** also open filtered results. Counts can lag by up to 30 seconds during processing. Use **Refresh status** for current totals.

Check addresses, account numbers, engineering notes and dimensions against the original PDF. OCR can misread digits or combine columns. Use snippets to locate the relevant page. Correct catalog details separately in **Edit** if needed.

## Control the workload

The worker processes one PDF at a time. Set the processing window in the worker's local hours. Equal start and end hours allow processing all day. Increase the delay between files to reduce load. Pausing lets the current PDF finish before another starts.

The desktop console runs a worker by default. For a [separate worker](NETWORK.md#run-a-separate-worker), run `python worker.py run` from the repository and start the console in another session with `python app.py --external-worker --open`. Use the same `FILEMAPMD_DATA_DIR` and, for PostgreSQL, `FILEMAPMD_POSTGRES_DSN` in both sessions.

Use `python worker.py pdf-status` on the worker host to check the queue and local tools. If PDF support is missing, jobs wait until a worker with PDF tools starts. If only OCR is missing, automatic mode still indexes embedded text and flags pages requiring OCR. To test a single job without a continuous worker, run `python worker.py pdf-once`.

| What you see | What to check |
| --- | --- |
| Queued or processing | For a stalled queue, check that the worker is running, processing is enabled and the current hour is inside the window. |
| Searchable | Review page snippets and any warnings. A successful match can come from just one page. |
| Partial or no text | Check for skipped scans, unavailable OCR and processing limits. Review the PDF directly for anything missing. |
| Failed | Check file access under the worker account, size, password protection and file integrity. Resolve the problem before retrying. |

The input limit is 128 MiB per PDF. FileMapMD reads up to 100 pages and keeps up to 120,000 characters per document. Each extraction subprocess has a 240-second timeout. A search that returns no matches cannot rule out information elsewhere in the PDF.

## Protect and remove text

Only index files approved for catalog access. The worker needs read access to the originals. Extracted text may expose sensitive details even after someone loses access to a share. Restrict access to the operator console, database and backups. The [staff site](staff/README.md) can match indexed text for eligible linked PDFs. It checks Windows access before showing file results. The PostgreSQL search view includes normalized PDF text, so limit access to the portal service account. Page text and snippets are shown in the operator console.

Use **Forget** in the document details to remove that PDF's text from the live catalog. Disabling a source or turning off watching does not erase saved text. A new stored revision invalidates the prior text. For linked PDFs, a successful rescan invalidates text when it detects a changed or missing file. Changes that preserve both size and modification time can go undetected. Earlier backups may still contain the text. Follow your organization's retention policy for those copies.
