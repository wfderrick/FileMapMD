using System.Security.Principal;
using Sitefile;

static void Expect(bool result, string message)
{
    if (!result) throw new Exception(message);
}

Expect(Search.Terms("García_2024-11") == "'garcia':* & '2024':* & '11':*", "Prefix query");
Expect(Search.Terms("?: | ! &") == "", "Empty query");
var root = @"\\example.invalid\projects";
Expect(Access.IsShare(root), "UNC syntax");
foreach (var invalid in new[] { @"C:\projects", @"\\?\UNC\share", @"\\.\test", @"\\server",
    root + @"\..\other", root + @"\file:stream", root + @"\.", root + @"\unsafe " })
    Expect(!Access.IsShare(invalid), "Invalid path " + invalid);

using var identity = WindowsIdentity.GetCurrent();
Expect(!Access.CanRead(identity, root + @"2\one.dwg", [root]), "Neighbor must not match root");
string fixture = Path.GetTempFileName();
try
{
    Expect(!Access.CanRead(identity, fixture, [root]), "Local copies must not be shared");
    Expect(WindowsIdentity.RunImpersonated(identity.AccessToken, () => Access.TryOpen(fixture)),
           "Current identity should read its fixture");
    using var locked = File.Open(fixture, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
    Expect(!Access.TryOpen(fixture), "Locked file must be hidden");
}
finally { File.Delete(fixture); }
Expect(!Access.TryOpen(fixture), "Missing file must be hidden");
Console.WriteLine("Passed local identity, file-read, UNC boundary and query checks.");

var groups = new Groups(@"EX\staff", @"EX\engineering", @"EX\admins");
groups.Validate();
Expect(groups.Resolve(_ => false) == PortalRole.Denied, "Unknown identity rejected");
Expect(groups.Resolve(_ => true) == PortalRole.Administrator, "Role precedence");
Expect(groups.Resolve(g => g == @"EX\engineering") == PortalRole.Engineer, "Engineer group");
Expect(new Groups("staff", null, null).Resolve(g => g == "staff") == PortalRole.Reader, "Legacy staff group");
try { new Groups("staff","STAFF",null).Validate(); throw new Exception("Duplicate group allowed"); }
catch (InvalidOperationException) { }
var reader = new Session("reader", PortalRole.Reader);
var engineer = new Session("engineer", PortalRole.Engineer);
var admin = new Session("admin", PortalRole.Administrator);
Expect(!reader.CanProject && !reader.CanMonitor && engineer.CanProject && !engineer.CanMonitor &&
       admin.CanProject && admin.CanMonitor, "Role capabilities");
Console.WriteLine("Passed role and permission checks.");

if ((Environment.GetEnvironmentVariable("FILEMAP_DRILL_CONNECTION")
     ?? Environment.GetEnvironmentVariable("SITEFILE_DRILL_CONNECTION")) is { Length: > 0 } connection)
{
    await using var db = Npgsql.NpgsqlDataSource.Create(connection);
    await reader.Audit(db, "search", "ok", 1, default);
    await engineer.Audit(db, "health", "denied", 0, default);
    var report = await Session.Monitor(db, default);
    Expect(report.Contains("denied") && !report.Contains("example.invalid"), "Activity without paths");
    foreach (var project in new[] { false, true })
    {
        int count = 0;
        await foreach (var hit in Search.Find(db, project ? "ce-107" : Search.Terms("parcel10000001"),
                                             0, default, project))
        {
            Expect(hit.Project == "CE-107", "Portal project number");
            ++count;
        }
        Expect(count == 1, "Expected one visible candidate");
    }
    var anchor = await Search.ById(db, 10, default) ?? throw new Exception("Expected drill file");
    Expect(anchor.Project == "CE-107" && !anchor.Issued && anchor.Links == null, "Version metadata");
    Expect((await Search.Links(db, 10, default)).Count == 0, "Unexpected linked documents");
    // Verify both spatial query shapes even in a drill without county coordinates.
    var unlocated = anchor with { PropertyId = "99", Lat = null, Lon = null };
    Expect((await Search.Nearby(db, unlocated, 1000, 0, default)).Count == 0, "Unlocated property");
    var located = unlocated with { Lat = 38.5, Lon = -76.5 };
    Expect((await Search.Nearby(db, located, 1000, 0, default)).Count == 0, "Located property");
    var a = "test-owner-" + Guid.NewGuid();
    var b = "test-other-" + Guid.NewGuid();
    var watchId = await Preferences.Run(db, a, engineer, async store =>
    {
        Expect(await store.Save("watch", "Drawings", "CE-107", true, default), "Watch creation");
        Expect(!await store.Save("watch", "Drawings", "CE-107", true, default), "Watch duplicate");
        Expect(await store.Save("saved", "Lot", "parcel10000001", false, default), "Saved query");
        return (await store.List(default)).Single(p => p.Kind == "watch").Id;
    }, default);
    await Preferences.Run(db, b, engineer, async store =>
    {
        Expect((await store.List(default)).Count == 0, "Another SID cannot list preferences");
        Expect(await store.GetWatch(watchId, default) == null, "Another SID cannot read alerts");
        Expect(!await store.Acknowledge(watchId, DateTime.UtcNow, default), "Another SID cannot acknowledge");
        Expect(!await store.Delete(watchId, default), "Another SID cannot delete");
        return true;
    }, default);
    await Preferences.Run(db, a, reader, async store =>
    {
        Expect((await store.List(default)).Single().Kind == "saved", "Demotion hides project watch");
        Expect(await store.GetWatch(watchId, default) == null, "Project alert requires engineer role");
        Expect(!await store.Save("watch", "Project", "CE-107", true, default), "Project role enforced");
        return true;
    }, default);
    await using (var noIdentity = db.CreateCommand("SELECT count(*) FROM sitefile.portal_preferences"))
        Expect((long)(await noIdentity.ExecuteScalarAsync())! == 0, "No preferences without a bound SID");
    var watch = await Preferences.Run(db, a, engineer, store => store.GetWatch(watchId, default), default)
                ?? throw new Exception("Owner watch unavailable");
    await foreach (var _ in Search.Find(db, Search.Terms("parcel10000001"), 0, default, false,
                                        "parcel10000001", watch.SeenAt, watch.Now))
        throw new Exception("Pre-watch documents should not be unread");
    await Preferences.Run(db, a, engineer, async store =>
    {
        Expect(await store.Acknowledge(watchId, watch.Now, default), "Owner acknowledgment");
        Expect((await store.GetWatch(watchId, default))!.SeenAt == watch.Now, "Acknowledgment cutoff");
        foreach (var item in await store.List(default))
            Expect(await store.Delete(item.Id, default), "Owner deletion");
        return true;
    }, default);
    Console.WriteLine("Passed per-SID preferences, role changes and watch cutoff checks.");
    await using (var linkReport = db.CreateCommand("""
        INSERT INTO sitefile.link_reports(report_id,document_id,property_id,reporter,note,reported_at)
        VALUES ('staff-test',10,1,'tester','Check parcel','2026-12-01')
        """))
        Expect(await linkReport.ExecuteNonQueryAsync() == 1, "Report a wrong link");
    foreach (var sql in new[] {"SELECT * FROM sitefile.versions LIMIT 1",
                               "SELECT * FROM sitefile.link_reports LIMIT 1",
                               "UPDATE sitefile.link_reports SET resolved_at='x' WHERE false",
                               "UPDATE sitefile.documents SET title='blocked' WHERE false",
                               "UPDATE sitefile.portal_preferences SET owner_sid='other' WHERE false",
                               "DELETE FROM sitefile.portal_audit WHERE false"})
    {
        try
        {
            await using var cmd = db.CreateCommand(sql);
            await cmd.ExecuteNonQueryAsync();
            throw new Exception("Portal grants are too broad");
        }
        catch (Npgsql.PostgresException ex) when (ex.SqlState == "42501") { }
    }
    Console.WriteLine("Passed restricted PostgreSQL search, activity, health and grant checks.");
}
