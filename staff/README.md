# Windows staff search pilot

The staff site is a separate ASP.NET Core application for IIS on Windows. It exposes permission-filtered search, project lookup and an administrator-only activity and health report. See the [deployment runbook](../DEPLOYMENT.md). Staff copy the UNC path to use the original file in Civil 3D or Explorer. The portal provides no file download, application launch or catalog editing.

## Prerequisites for an administrator

1. Configure an isolated [PostgreSQL catalog](../POSTGRES.md) and index a small permitted project via **Sources**. The staff site reads registered linked files only. Stored uploads, ad hoc links outside registered sources, missing records, and sources marked disabled, offline or error are excluded.
2. Have the database owner inspect and run `staff/search-view.sql`. Create a separate portal login and run `staff/grants.sql` for that login. This grants SELECT on three views and column-scoped INSERT for audit events. Never use the catalog writer's credentials for the portal. The database view contains unfiltered candidate paths and search text. Keep its login private to the app pool.
3. Prepare IIS with the .NET 10 Hosting Bundle, HTTPS binding, and Windows Authentication. Disable anonymous authentication for this app. Use in-process hosting. See [Microsoft's Windows authentication guidance](https://learn.microsoft.com/en-us/aspnet/core/security/authentication/windowsauth?view=aspnetcore-10.0).
4. Publish the site using the .NET 10 SDK from the repository root. Deploy the published directory, separate from the Python console and all library data.

```powershell
dotnet publish .\staff\Sitefile.Staff.csproj --configuration Release --output .\publish\staff
```

Configure these environment variables in the IIS application’s protected service environment. Do not place credentials in Git, browser code or public web files.

| Variable | Value |
| --- | --- |
| `SITEFILE_STAFF_GROUP` | Reader group such as `EXAMPLE\Readers` |
| `SITEFILE_ENGINEER_GROUP` | Optional engineer group with exact project lookup |
| `SITEFILE_ADMIN_GROUP` | Optional administrator group with project lookup, health and recent activity |
| `SITEFILE_STAFF_ROOTS` | Semicolon-separated UNC folder roots. Example `\\fileserver\Surveys\Calvert;\\fileserver\Design\Pilot` |
| `SITEFILE_STAFF_KEYS` | Optional directory for ASP.NET data-protection keys if the service profile is unavailable. Use an access-controlled folder outside the published site. Keys there use Windows DPAPI under the app pool identity. |
| `SITEFILE_STAFF_DB` | An Npgsql connection string for the restricted portal login, using your approved authentication and certificate verification settings. This is separate from the Python DSN. |

The app rejects non-HTTPS requests, missing Windows identities and users outside all configured groups. It checks candidates in groups of 60. It only returns results for allowed UNC paths it can open for reading while impersonating the signed-in user. Local paths, reparse points, inaccessible parents, disconnected paths, and unreadable or exclusively locked files are omitted. An empty batch may precede a batch of accessible results. Search may match catalog notes, project numbers and related property fields, so apply the same sensitivity rules to that metadata as to the linked files.

Accessing SMB from IIS under the employee's Windows identity can require domain-specific Kerberos delegation. Ask IT to validate the IIS-to-file-server identity path. If that path fails, the site can show empty results even when Explorer can read a file. Keep the credential and permission checks in place.

## Verify before rollout

- Run `dotnet run --project tests/StaffChecks` on Windows. These local checks cover prefix queries, UNC boundaries and actual file-read behavior with the current Windows token.
- Test HTTPS and IIS sign-in from a second machine. Confirm an unauthorized group member cannot enter. Test two permitted employees with different SMB and NTFS rights against the same search. Confirm denied filenames, paths and associated metadata stay hidden.
- Revoke read access and repeat the search. Check a valid drawing, a locked file, an offline source, and a file under a neighboring folder whose name shares the allowed prefix. Confirm that access fails closed and that a permitted employee can paste the original path into Civil 3D.
- Check that the portal account cannot change catalog rows. Review query latency, service logs and how your organization handles audit records. No production deployment, certificate binding, Active Directory changes, or share permissions are included in this repository.
