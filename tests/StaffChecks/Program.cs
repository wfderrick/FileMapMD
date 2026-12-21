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

if (Environment.GetEnvironmentVariable("SITEFILE_DRILL_CONNECTION") is { Length: > 0 } connection)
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
    foreach (var sql in new[] {"SELECT * FROM sitefile.versions LIMIT 1",
                               "UPDATE sitefile.documents SET title='blocked' WHERE false",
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
