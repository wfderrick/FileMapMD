using System.Globalization;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using Npgsql;

namespace Sitefile;

internal sealed record StaffRequest(string? Text = null, int Batch = 0, bool Project = false,
    string? Id = null, string? Kind = null, string? Name = null, int RadiusFt = 1000, string? AsOf = null, string? PropertyId = null);

internal sealed class StaffRequests(Session visitor, NpgsqlDataSource db, WindowsIdentity user,
    string[] roots, CancellationToken stop)
{
    public async Task<IResult> Handle(HttpRequest request, string route)
    {
        StaffRequest? input = null;
        if (request.HasJsonContentType() && request.ContentLength is >= 1 and <= 4096
            && request.Headers["X-Sitefile"] == "1")
        {
            try { input = await request.ReadFromJsonAsync<StaffRequest>(stop); }
            catch (JsonException) { }
        }

        if (input == null || input.Batch is < 0 or > 999)
            return await Reject(route, 400);
        if (input.Project && !visitor.CanProject || route == "nearby" && !visitor.CanProject)
            return await Reject(route, 403);
        if (route is "search" or "export" or "preferences/save")
        {
            if (input.Text is not { Length: > 0 and <= 300 } text || text.Contains('\0') ||
                Search.Terms(text).Length == 0)
                return await Reject(route, 400);
            input = input with { Text = text.Trim() };
        }

        if (route is "search" or "export")
        {
            var items = await SearchFiles(input.Text!, input.Project, input.Batch);
            await visitor.Audit(db, route == "search" && input.Project ? "project" : route,
                                "ok", items.Count, stop);
            if (route == "search") return Results.Json(items);
            return Results.File(Csv(items), "text/csv; charset=utf-8",
                $"filemapmd-window-{input.Batch + 1}-{items.Count}-rows.csv");
        }

        if (route is "nearby" or "preview" or "report")
        {
            if (!long.TryParse(input.Id, NumberStyles.None, CultureInfo.InvariantCulture, out var id)
                || id <= 0 || input.RadiusFt is < 50 or > 26400)
                return await Reject(route, 400);
            // Resolve again by ID. Never trust paths, coordinates or property IDs from the browser.
            var anchor = await Search.ById(db, id, stop);
            if (anchor == null || !Access.CanRead(user, anchor.Path, roots))
                return await Reject(route, 404);
            if (route == "report")
            {
                if (anchor.PropertyId != input.PropertyId ||
                    !long.TryParse(anchor.PropertyId, NumberStyles.None, CultureInfo.InvariantCulture, out var pid))
                    return await Reject(route, 404);
                if (input.Text is not { Length: > 0 and <= 400 } note || string.IsNullOrWhiteSpace(note)
                    || note.Contains('\0')) return await Reject(route, 400);
                await using var cmd = db.CreateCommand("""
                    INSERT INTO sitefile.link_reports(report_id,document_id,property_id,reporter,note,reported_at)
                    VALUES ($1,$2,$3,$4,$5,$6)
                    """);
                cmd.Parameters.AddWithValue(Guid.NewGuid().ToString("N"));
                cmd.Parameters.AddWithValue(id);
                cmd.Parameters.AddWithValue(pid);
                cmd.Parameters.AddWithValue(visitor.Account);
                cmd.Parameters.AddWithValue(note.Trim());
                cmd.Parameters.AddWithValue(DateTime.UtcNow.ToString("O",CultureInfo.InvariantCulture));
                await cmd.ExecuteNonQueryAsync(stop);
                await visitor.Audit(db,route,"ok",1,stop);
                return Results.NoContent();
            }
            if (route == "preview")
            {
                var links = new List<FileLink>();
                foreach (var link in await Search.Links(db, id, stop))
                {
                    stop.ThrowIfCancellationRequested();
                    if (Access.CanRead(user, link.File.Path, roots)) links.Add(link);
                }
                await visitor.Audit(db, route, "ok", 1 + links.Count, stop);
                return Results.Json(anchor with { Links = links });
            }
            if (anchor.PropertyId == null) return await Reject(route, 404);
            var candidates = await Search.Nearby(db, anchor, input.RadiusFt, input.Batch, stop);
            var items = Authorized(candidates);
            await visitor.Audit(db, route, "ok", items.Count, stop);
            return Results.Json(new { anchor, items });
        }

        if (user.User?.Value is not { Length: > 0 } sid)
            return await Reject(route, 403);
        return await Personal(sid, route, input);
    }

    private async Task<IResult> Personal(string sid, string route, StaffRequest input)
    {
        Guid id = default;
        DateTime asOf = default;
        if (route is "preferences/delete" or "alerts" or "alerts/ack" && !Guid.TryParse(input.Id, out id))
            return await Reject(route, 400);
        if (route == "alerts/ack" || input.AsOf != null)
        {
            if (!DateTime.TryParseExact(input.AsOf, "O", CultureInfo.InvariantCulture,
                DateTimeStyles.RoundtripKind, out asOf) || asOf.Kind != DateTimeKind.Utc)
                return await Reject(route, 400);
        }
        if (route == "alerts")
        {
            var watch = await Preferences.Run(db, sid, visitor, store => store.GetWatch(id, stop), stop);
            if (watch == null) return await Reject(route, 404);
            if (input.AsOf == null) asOf = watch.Now;
            if (asOf > watch.Now) return await Reject(route, 400);
            var items = await SearchFiles(watch.Text, watch.Project, input.Batch, watch.SeenAt, asOf);
            await visitor.Audit(db, route, "ok", items.Count, stop);
            return Results.Json(new { items, asOf = asOf.ToString("O", CultureInfo.InvariantCulture) });
        }
        var name = input.Name?.Trim();
        if (route == "preferences/save" &&
            (name is not { Length: > 0 and <= 100 } || name.Any(char.IsControl) || input.Kind is not ("watch" or "saved")))
            return await Reject(route, 400);

        return await Preferences.Run<IResult>(db, sid, visitor, async store =>
        {
            if (route == "preferences")
            {
                var items = await store.List(stop);
                await store.Audit(visitor, route, "ok", items.Count, stop);
                return Results.Json(items);
            }
            bool ok = route switch
            {
                "preferences/save" => await store.Save(input.Kind!, name!, input.Text!, input.Project, stop),
                "preferences/delete" => await store.Delete(id, stop),
                "alerts/ack" => await store.Acknowledge(id, asOf, stop),
                _ => false
            };
            await store.Audit(visitor, route, ok ? "ok" : "unavailable", 0, stop);
            if (ok) return Results.NoContent();
            return route == "preferences/save" ? Results.Conflict() : Results.NotFound();
        }, stop);
    }

    private async Task<IResult> Reject(string route, int status)
    {
        await visitor.Audit(db, route, status switch
        {
            400 => "invalid",
            403 => "denied",
            _ => "unavailable"
        }, 0, stop);
        return Results.StatusCode(status);
    }

    private async Task<List<Hit>> SearchFiles(string text, bool project, int batch,
        DateTime? since = null, DateTime? through = null)
    {
        var candidates = new List<Hit>(60);
        await foreach (var row in Search.Find(db, project ? text : Search.Terms(text), batch, stop,
                                              project, text, since, through))
            candidates.Add(row);
        // Release the database connection before waiting on UNC file handles.
        return Authorized(candidates);
    }

    private List<Hit> Authorized(List<Hit> candidates)
    {
        var items = new List<Hit>();
        foreach (var row in candidates)
        {
            stop.ThrowIfCancellationRequested();
            if (Access.CanRead(user, row.Path, roots)) items.Add(row);
        }
        return items;
    }

    internal static byte[] Csv(IEnumerable<Hit> items)
    {
        var output = new StringBuilder("\uFEFF");
        static string Cell(string value)
        {
            var significant = value.TrimStart();
            if (significant.Length > 0 && "=+-@".Contains(significant[0]) ||
                value.Length > 0 && "\r\n\t".Contains(value[0]))
                value = "'" + value;
            return "\"" + value.Replace("\"", "\"\"") + "\"";
        }
        void Row(params string[] values) =>
            output.Append(string.Join(",", values.Select(Cell))).Append("\r\n");
        Row("Title", "Project", "Category", "Format", "Revision", "Issue date", "Issue confirmed",
            "County", "Parcel", "Address", "Subdivision", "Lot", "Assignment", "References", "Path");
        foreach (var hit in items)
            Row(hit.Title, hit.Project, hit.Category, hit.Format, hit.Revision, hit.Date,
                hit.Issued ? "Yes" : "Unconfirmed", hit.County, hit.Parcel, hit.Address, hit.Subdivision,
                hit.Lot, hit.Evidence, hit.Xref, hit.Path);
        return Encoding.UTF8.GetBytes(output.ToString());
    }
}
