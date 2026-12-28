# Phase 13 · Safer property links

## Operator checklist

1. Preview the Ajera column mapping. Use job site details. A billing address, incomplete account, missing Maryland county or contradictory property match goes to **Match review**. When a linked job changes property, inheritance pauses. Review both addresses and the affected count. Existing assigned files stay in place until corrected individually. Approving a folder applies to unassigned files and future scans.
2. Use **Scan county records** to process up to 500 files. Each click resumes the stored position. A successful source scan can also advance a page. New files join the next pass. A change to matching settings or county snapshots starts a fresh pass. Run another pass after extracting new PDF or CAD text.
3. Filter unmatched groups by text and source. Choose **Matching files** or **Entire folder** or **Entire project**. Verify the count before assigning. **Review High matches** previews up to 100 unambiguous county matches under the active filters. If the preview changes, refresh and check it again.
4. In the staff portal, open **Details → Report wrong property**. Include the job number or correct parcel. The operator opens the file under **Match review**, checks the document and edits the property if needed. **Mark resolved** closes the report only.
5. **Recent assignments** lists the last 15 active batches. **Undo batch** restores prior property links and project numbers if all documents remain unchanged. It does not remove properties, job records, or folder rules. Automatic matching leaves reversed files alone. No action changes original drawings.

## Upgrade and pilot

- Back up the catalog. Stop old workers. Start the updated operator once as the schema owner to create the additional tables. For the staff portal, reapply `staff/grants.sql` as owner for the restricted portal role, publish the updated staff project and restart IIS and the updated worker. Staff receive column-level insert access to reports only.
- Refresh local county boundaries once in online mode to recover holes absent from older downloads. A failed or incomplete refresh retains the last committed boundaries. Plain and Cache only use local map layers. County downloads are separate operator actions.
- Before wider rollout, use **Manage → More → Pilot** on two differently organized UNC shares with read-only access. Use a disposable catalog for matching. Keep automatic assignment off until staff check a representative set of Calvert jobs, neighboring counties, duplicate account numbers, revisions and changed sites. Record false matches, missed files, search time, import duration and peak memory. Check that no source file changed.
- Recheck the map at zoom 13 in Calvert and Garrett, including holes, copied links, Plain and Cache only. Compare staff and operator searches, then verify report submission with an authorized Windows account and denial after access is revoked.

## Verification

Use the existing commands in `AGENTS.md`, including a disposable PostgreSQL database. Also run `node tests/phase13-ui.cjs`. The staff jurisdiction lookup is embedded at build time. Keep `staff/jurisdictions.json` synchronized with `maryland._COUNTY_MATCHERS`. A regression test compares all 24 jurisdictions.
