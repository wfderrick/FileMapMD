# Prior work near this lot

## Try it in the sample library

1. Start FileMapMD and open [sample property 1](http://127.0.0.1:8765/demo/#property/1). Choose **Prior work near this lot**. The project groups span drives and folders. Each group belongs to one company property and project number. Unnumbered files are kept together for review.
2. Expand a project. Look for the survey or plat, house location, site plan, permit PDF and DWG or DXF. Choose **Edit checklist** to select what the job actually calls for. Removing an expectation has no effect on the source files. Restore defaults at any time.
3. Open a file and compare its revision, date and source with the issue record. Use **Confirm issue** only for a version known to have been issued. The checklist links directly to the document when one available issue matches. Multiple confirmations for the same deliverable prompt a review.
4. Expand **File relationships**. Compare a PDF and drawing, confirm a suggestion or choose a file manually. **Unlink** removes the association. For a drawing, open **Details** and use **Inspect drawing** to refresh reference information when the optional reader is installed.
5. Choose **Nearby**, then try 1 mile. Open a neighboring job and check its property and assignment evidence before following a drawing path. The sample map uses fictional points to demonstrate the workflow. Changes in the sample library disappear when FileMapMD stops.

## What the counts mean

- **This lot** includes assigned documents. The map uses county and tax account together. If multiple company records share an account, their projects remain separate. Opening from a property or document uses that company's property ID. Pending matches stay in Match review.
- **Nearby** uses approximate distances between parcel points, independent of property boundaries. From the map it respects the enabled counties. The property and document views consider the downloaded counties. Without a matched point, selected property history is still available. An empty radius does not prove that the company has never worked in that area.
- **Found** counts available documents under the latest catalog metadata. A DWG site plan can meet both the drawing and site plan expectations. A gap can reflect an offline source, incomplete classification or an unassigned document. Disabled sources are omitted. The job checks cover every page in the operator console.
- **Issued** is a record of a human decision. The application checks the original before confirming and associates the decision with the property, project, category, document date, revision and file version. For a linked file it also checks the size and modification time detected by indexing. A later change prompts a recheck after indexing. Changes preserving both size and modification time may escape detection. A file timestamp or filename alone cannot establish that a plan was issued.
- **Links** are between documents in the same project and property. A matching base filename can suggest a DWG/DXF and PDF pair or related revisions. Links persist across versions of the same document, so check the current revision separately. A change in project or property hides the old relationship. No operation here moves, renames or rewrites a project file.
- **Xrefs** use the saved inspection report and indexed paths. An unverified reference needs checking in the drawing environment. A matching catalog path is insufficient to establish that Civil 3D will resolve it.

## Upgrade the operator and staff site

Keep a backup of the catalog, managed files, county snapshots and the previous application. Stop the old console and worker before upgrading. The first launch creates the new tables and indexes. Allow time to index the properties. Use the same protected data folder and database settings as before. Check a known location under **Properties → County directory** and refresh the needed Maryland county snapshots if necessary. See [MARYLAND.md](MARYLAND.md).

For the separate Windows site, initialize the PostgreSQL catalog first. Apply [search-view.sql](staff/search-view.sql) and [grants.sql](staff/grants.sql) as owner for the restricted login. Publish only the staff web application to IIS. Restart the updated worker and recycle the site. Keep SQL, private configuration, operator files and data outside the public web directory. Review the [deployment runbook](DEPLOYMENT.md) and [staff guide](staff/README.md) before expanding access.

Personal saved searches and watches belong to the signed-in Windows account. They are separate from the operator's shared workflows. **Check updates** reports new or changed matching documents since the last acknowledgment. **Mark all seen** advances the watch through the displayed cutoff across all its batches. Updates are checked on demand.

The staff map, details, related files, alerts, CSV and nearby history use the caller's current file access. The portal checks up to 60 candidates per batch. Unreadable candidates do not appear. A different batch can contain more readable files. The staff checklist covers only the displayed batch. The staff point map uses local county coordinates and needs no external tile requests. Staff copy the original path to open it in Explorer or Civil 3D.

## Pilot with two employees

Choose one subdivision and a job with known deliverables split across two drives. Prepare a short list of the correct drawing and issued PDF for each task. Have two employees with different access try the same searches independently. Record elapsed time from entering a query until the right drawing is open. Record the project number, revision, result and any wrong lot or unexpected access. Keep the results inside the approved pilot folder.

| Exercise | Expected outcome |
| --- | --- |
| Search by address, subdivision alias and lot | Each route reaches the correct property and drawing |
| Select a matching account number in another county | The other county has its own documents and project groups |
| Compare nearby and selected work | A neighbor's deliverables never fill gaps on this lot |
| Reindex an old plan, then change a confirmed drawing | Import alone never confirms an issue. A changed version needs review |
| Rename a file and rescan | Verify the new path and review the old missing entry. Do not assume a revision relationship |
| Save the same named search as two employees | Each employee sees only their own saved items |
| Deny one employee access to a file | Verify search, map, related files, alerts, counts, preview and CSV omit it |
| Revoke access and repeat with a fresh Windows session | New requests respect the updated access. Check the identity on the file server |
| Acknowledge a watch while new changes arrive | Later updates remain unread |
| Repeat during indexing and after a server restart | Check query time, worker status and a test restore before rollout |

## Local checks

The regression suite includes [operator history and issue checks](tests/test_phase12.py). The three Node scripts under `tests/` use jsdom for the operator and staff workflows. [StaffChecks](tests/StaffChecks/Program.cs) and [the disposable server drill](tests/server_drill.py) cover the database grants, account isolation and restore checks. Live IIS delegation, real file permissions and Civil 3D resolution still require the pilot environment.
