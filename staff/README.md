# Windows staff search pilot

The staff site is a separate ASP.NET Core application for IIS on Windows. It provides permission-filtered search, personal saved searches and watches, property history, a map of accessible results and an administrator-only activity and health report. See the [deployment runbook](../DEPLOYMENT.md). Staff copy the UNC path to use the original file in Civil 3D or Explorer. The portal lets staff download search metadata as CSV. It cannot download original files, launch applications or edit company catalog records.

## Phase 12 staff workflows

- Enter an address, account, lot, project or subdivision alias. Select **Save search** to reopen the same search later or **Watch search** to track changes to matching documents. Watches begin at creation. Saved items follow the signed-in Windows account on other workstations. The combined limit is 60 named items per account.
- Open **My watches** and choose **Check updates**. **Mark all seen** acknowledges every batch of that watch through the time shown. Later document updates stay unread. A watch queries the current catalog when opened. Files removed, reassigned outside the query or no longer readable will disappear. There is no background email delivery.
- **Details** shows the document date, revision, confirmed issue status, assignment and any inspected drawing reference count. Each related original must independently pass the current read check. Reference counts come from the readable drawing itself. They do not verify the target of an Xref. A document's date alone never establishes issue approval.
- The result map uses coordinates from local county snapshots and shows only authorized hits from the current batch. **Prior work** is available to engineers and administrators on files assigned to properties. It groups work on the selected property separately from nearby lots. Without coordinates, only the selected property is searched. Treat distances and point locations as approximate.
- Deliverable checks describe files visible in that batch. Other batches or colleagues with different permissions can see different files. A gap does not prove that a deliverable is missing from the company's archive.
- The CSV export runs the current search window again and checks permissions before returning metadata. Its filename includes the actual number of data rows. Keep downloaded reports within the project's authorized audience. A permission change cannot recall downloaded copies.

## Prerequisites for an administrator

1. Configure an isolated [PostgreSQL catalog](../POSTGRES.md) and index a small permitted project via **Manage → Sources**. The staff site reads registered linked files only. Stored uploads, ad hoc links outside registered sources, missing records, and sources marked disabled, offline or error are excluded.
2. Upgrade the operator and worker first. Opening the upgraded operator creates the issue, relationship, deliverable and coordinate tables. Refresh the desired local county directories there. As database owner apply [search-view.sql](search-view.sql), then [grants.sql](grants.sql) for a dedicated non-owner portal login. Repeat both scripts when upgrading an existing staff site. Use the actual login name in the grants script. Never use the catalog writer's credentials or a role with inherited writer, owner, superuser or `BYPASSRLS` privileges.
3. Prepare IIS with the .NET 10 Hosting Bundle, HTTPS binding, and Windows Authentication. Disable anonymous authentication for this app. Use in-process hosting. See [Microsoft's Windows authentication guidance](https://learn.microsoft.com/en-us/aspnet/core/security/authentication/windowsauth?view=aspnetcore-10.0).
4. Publish the site using the .NET 10 SDK from the repository root. Deploy the published directory, separate from the Python console and all library data.

```powershell
dotnet publish .\staff\Sitefile.Staff.csproj --configuration Release --output .\publish\staff
```

Configure these environment variables in the IIS application’s protected service environment. Do not place credentials in Git, browser code or public web files.

| Variable | Value |
| --- | --- |
| `FILEMAPMD_STAFF_GROUP` | Reader group such as `EXAMPLE\Readers` |
| `FILEMAPMD_ENGINEER_GROUP` | Optional engineer group with exact project lookup |
| `FILEMAPMD_ADMIN_GROUP` | Optional administrator group with project lookup, health and recent activity |
| `FILEMAPMD_STAFF_ROOTS` | Semicolon-separated UNC folder roots. Example `\\fileserver\Surveys\Calvert;\\fileserver\Design\Pilot` |
| `FILEMAPMD_STAFF_KEYS` | Optional directory for ASP.NET data-protection keys if the service profile is unavailable. Use an access-controlled folder outside the published site. Keys there use Windows DPAPI under the app pool identity. |
| `FILEMAPMD_STAFF_DB` | An Npgsql connection string for the restricted portal login, using your approved authentication and certificate verification settings. This is separate from the Python DSN. |

The matching `FILEMAP_STAFF_*` and `SITEFILE_STAFF_*` names still work when the `FILEMAPMD_*` variable is unset. If more than one name is set, FileMapMD uses `FILEMAPMD_*`, then `FILEMAP_*`, then `SITEFILE_*`.

The app rejects non-HTTPS requests, missing Windows identities and users outside all configured groups. It checks candidates in groups of 60. It only returns results for allowed UNC paths it can open for reading while impersonating the signed-in user. Local paths, reparse points, inaccessible parents, disconnected paths, and unreadable or exclusively locked files are omitted. An empty batch may precede a batch of accessible results. Search may match catalog notes, project numbers and related property fields, so apply the same sensitivity rules to that metadata as to the linked files.

Accessing SMB from IIS under the employee's Windows identity can require domain-specific Kerberos delegation. Ask IT to validate the IIS-to-file-server identity path. If that path fails, the site can show empty results even when Explorer can read a file. Keep the credential and permission checks in place.

## Access and storage

The portal login can read five candidate and reporting views, insert audit events and manage personal preferences. The views contain unfiltered candidate metadata. Keep the credential private to the app pool. The server derives the SID from the authenticated Windows token on each personal request. The database checks a transaction-local SID with row-level security, and the application includes an explicit ownership predicate. The SID is never accepted from a browser. These checks assume the portal itself and its database login are trusted. Anyone holding the login can set session parameters directly.

Names, query text, exact project mode and acknowledgment times are stored in `sitefile.portal_preferences`. Include this table in protected catalog backups. The activity log records actions and counts, without paths, search text or watch names. Search, alerts, related files, prior work and exports open every candidate as the requesting user before returning its metadata. The map is built from those same records. There is no unrestricted employee map or proxy to the operator API.

## Verify before rollout

- Run `dotnet run --project tests/StaffChecks` on Windows. These local checks cover prefix queries, UNC boundaries and actual file-read behavior with the current Windows token. The disposable PostgreSQL drill also checks two distinct SID scopes, removal of project privileges, watch cutoffs and restricted grants.
- Test HTTPS and IIS sign-in from a second machine. Confirm an unauthorized group member cannot enter. Test two permitted employees with different SMB and NTFS rights against the same search. Confirm denied filenames, paths and associated metadata stay hidden.
- Revoke read access and repeat the search. Check a valid drawing, a locked file, an offline source, and a file under a neighboring folder whose name shares the allowed prefix. Confirm that access fails closed and that a permitted employee can paste the original path into Civil 3D.
- Save two searches with the same name under two Windows accounts. Verify that each sees only its own saved query. Check a watch from a second workstation, acknowledge it, and verify that a later change remains unread. Remove engineer privileges and confirm that project watches and nearby work are inaccessible in a new session.
- Use two projects sharing a numeric account in different counties. Check that coordinates match the correct county. Test a restricted drawing and a readable PDF linked to it. Check the drawing stays out of the map, relationships, alerts, prior work, CSV and previews after revoking access.
- Check that the portal account cannot change catalog rows. Review query latency, service logs and how your organization handles audit records. No production deployment, certificate binding, Active Directory changes, or share permissions are included in this repository.
