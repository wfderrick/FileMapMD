// Staff search only. IIS authenticates Windows users. Nothing forwards to the operator app.
using System.Security.Principal;
using Microsoft.AspNetCore.Server.IISIntegration;
using Microsoft.AspNetCore.DataProtection;
using Npgsql;
using Sitefile;

var builder = WebApplication.CreateBuilder(args);
// App pool identities without a writable profile may use a protected key directory.
if (builder.Configuration["SITEFILE_STAFF_KEYS"] is { Length: > 0 } keyDir)
    builder.Services.AddDataProtection().PersistKeysToFileSystem(new DirectoryInfo(keyDir))
        .ProtectKeysWithDpapi();
builder.Services.AddAuthentication(IISDefaults.AuthenticationScheme);
builder.Services.AddAuthorization();
var config = builder.Configuration;
var group = config["SITEFILE_STAFF_GROUP"];
var groups = new Groups(group ?? "", config["SITEFILE_ENGINEER_GROUP"], config["SITEFILE_ADMIN_GROUP"]);
groups.Validate();
var roots = (config["SITEFILE_STAFF_ROOTS"] ?? "").Split(';',
    StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
if (string.IsNullOrWhiteSpace(group) || roots.Length == 0 || !roots.All(Access.IsShare))
    throw new InvalidOperationException("Configure a Windows staff group and explicit UNC roots first.");
var connection = config["SITEFILE_STAFF_DB"];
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
    return Results.Json(new { role = session.Role.ToString(), session.CanProject, session.CanMonitor });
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
app.MapPost("/search", async (HttpContext ctx, NpgsqlDataSource db, CancellationToken stop) =>
{
    var session = Visitor(ctx);
    SearchRequest? query = null;
    if (ctx.Request.HasJsonContentType() && ctx.Request.ContentLength is >= 1 and <= 4096
        && ctx.Request.Headers["X-Sitefile"] == "1")
    {
        try { query = await ctx.Request.ReadFromJsonAsync<SearchRequest>(stop); }
        catch (System.Text.Json.JsonException) { }
    }
    if (query?.Text is not {Length: > 0 and <= 300} || query.Batch is < 0 or > 999
        || Search.Terms(query.Text).Length == 0)
    {
        await session.Audit(db, "search", "invalid", 0, stop);
        return Results.BadRequest();
    }
    if (query.Project && !session.CanProject)
    {
        await session.Audit(db, "project", "denied", 0, stop);
        return Results.StatusCode(403);
    }
    var user = (WindowsIdentity)ctx.User.Identity!;
    var results = new List<Hit>();
    var terms = query.Project ? query.Text.Trim() : Search.Terms(query.Text);
    // Release the database connection before waiting on network file handles.
    var candidates = new List<Hit>(60);
    await foreach (var row in Search.Find(db, terms, query.Batch, stop, query.Project))
        candidates.Add(row);
    foreach (var row in candidates)
    {
        stop.ThrowIfCancellationRequested();
        if (Access.CanRead(user, row.Path, roots)) results.Add(row);
    }
    // Never return results before the audit insert succeeds.
    await session.Audit(db, query.Project ? "project" : "search", "ok", results.Count, stop);
    return Results.Json(results);
});
app.Run();
