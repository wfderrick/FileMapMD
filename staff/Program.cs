// Staff search only. IIS authenticates Windows users. Nothing forwards to the operator app.
using System.Security.Principal;
using Microsoft.AspNetCore.Server.IISIntegration;
using Microsoft.AspNetCore.DataProtection;
using Npgsql;
using Sitefile;

static string? Setting(IConfiguration config, string name) =>
    config["FILEMAPMD_" + name] ?? config["FILEMAP_" + name] ?? config["SITEFILE_" + name];

var builder = WebApplication.CreateBuilder(args);
// App pool identities without a writable profile may use a protected key directory.
if (Setting(builder.Configuration, "STAFF_KEYS") is { Length: > 0 } keyDir)
    builder.Services.AddDataProtection().PersistKeysToFileSystem(new DirectoryInfo(keyDir))
        .ProtectKeysWithDpapi();
builder.Services.AddAuthentication(IISDefaults.AuthenticationScheme);
builder.Services.AddAuthorization();
var config = builder.Configuration;
var group = Setting(config, "STAFF_GROUP");
var groups = new Groups(group ?? "", Setting(config, "ENGINEER_GROUP"), Setting(config, "ADMIN_GROUP"));
groups.Validate();
var roots = (Setting(config, "STAFF_ROOTS") ?? "").Split(';',
    StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
if (string.IsNullOrWhiteSpace(group) || roots.Length == 0 || !roots.All(Access.IsShare))
    throw new InvalidOperationException("Configure a Windows staff group and explicit UNC roots first.");
var connection = Setting(config, "STAFF_DB");
if (string.IsNullOrWhiteSpace(connection))
    throw new InvalidOperationException("Configure the restricted portal PostgreSQL connection.");
builder.Services.AddSingleton(_ => NpgsqlDataSource.Create(connection));
var app = builder.Build();
app.UseAuthentication();
app.Use(async (ctx, next) =>
{
    ctx.Response.Headers.CacheControl = "no-store";
    ctx.Response.Headers.ContentSecurityPolicy =
        "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'";
    ctx.Response.Headers.XContentTypeOptions = "nosniff";
    if (!ctx.Request.IsHttps || ctx.User.Identity is not WindowsIdentity { IsAuthenticated: true } user)
    {
        ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
        return;
    }
    try
    {
        var visitor = new Session(user.Name, groups.Resolve(new WindowsPrincipal(user).IsInRole));
        if (visitor.Role == PortalRole.Denied)
        {
            await visitor.Audit(ctx.RequestServices.GetRequiredService<NpgsqlDataSource>(),
                "access", "denied", 0, ctx.RequestAborted);
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        ctx.Items[typeof(Session)] = visitor;
        await next(ctx);
    }
    catch (Exception ex) when (!ctx.Response.HasStarted &&
        ex is NpgsqlException or TimeoutException or System.Security.Principal.IdentityNotMappedException)
    {
        app.Logger.LogError("Staff request unavailable ({Type})", ex.GetType().Name);
        ctx.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
    }
});
app.UseDefaultFiles();
app.UseStaticFiles();
static Session Visitor(HttpContext ctx) => (Session)ctx.Items[typeof(Session)]!;
app.MapGet("/session", async (HttpContext ctx, NpgsqlDataSource db, CancellationToken stop) =>
{
    var session = Visitor(ctx);
    await session.Audit(db, "session", "ok", 0, stop);
    return Results.Json(new { role = session.Role.ToString(), session.CanProject, session.CanMonitor, phase12 = true });
});
app.MapGet("/operations", async (HttpContext ctx, NpgsqlDataSource db, CancellationToken stop) =>
{
    var session = Visitor(ctx);
    if (!session.CanMonitor)
    {
        await session.Audit(db, "health", "denied", 0, stop);
        return Results.StatusCode(403);
    }
    var report = await Session.Monitor(db, stop);
    await session.Audit(db, "health", "ok", 0, stop);
    return Results.Text(report, "application/json");
});
foreach (var route in new[] { "search", "preview", "report", "nearby", "export", "preferences",
                              "preferences/save", "preferences/delete", "alerts", "alerts/ack" })
{
    app.MapPost("/" + route, (HttpContext ctx, NpgsqlDataSource db, CancellationToken stop) =>
        new StaffRequests(Visitor(ctx), db, (WindowsIdentity)ctx.User.Identity!, roots, stop)
            .Handle(ctx.Request, route));
}
app.Run();
