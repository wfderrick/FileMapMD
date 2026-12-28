using System.Globalization;
using System.Runtime.CompilerServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using Npgsql;

namespace Sitefile;

public record FileLink(string Kind, Hit File);
public record Hit(string Title, string Path, string Category, string Project, string Address, string Parcel,
    string Id, string Revision, string Date, string Format, string County, string Subdivision, string Lot,
    string? PropertyId, double? Lat, double? Lon, string Refreshed, bool Issued, string Xref,
    string Evidence, string[]? Expected, bool Selected, int? DistanceFt, List<FileLink>? Links = null);

public static class Search
{
    private const string Columns = """
        title, location, category, project_number, address, parcel_id, document_id,
        revision, doc_date, format, county, subdivision, lot, property_id,
        lat, lon, refreshed, issued, xref_count, evidence, expected
        """;
    private const string Match = "to_tsvector('simple', body) @@ to_tsquery('simple', ";

    public static string Terms(string input)
    {
        var normalized = new string(input.ToLowerInvariant().Normalize(NormalizationForm.FormD)
            .Where(c => CharUnicodeInfo.GetUnicodeCategory(c) != UnicodeCategory.NonSpacingMark).ToArray());
        return string.Join(" & ", Regex.Matches(normalized, @"[\p{L}\p{Nd}]+")
            .Select(token => $"'{token.Value}':*"));
    }

    // A scoped rule applies to property metadata, never to a county name embedded in OCR text.
    private static readonly Dictionary<string,string[]> CountyNames = ReadCounties();

    private static Dictionary<string,string[]> ReadCounties()
    {
        using var stream = typeof(Search).Assembly.GetManifestResourceStream("Sitefile.jurisdictions.json")
            ?? throw new InvalidOperationException("Missing county metadata.");
        return System.Text.Json.JsonSerializer.Deserialize<Dictionary<string,string[]>>(stream)
            ?? throw new InvalidOperationException("Invalid county metadata.");
    }

    private static string[] Counties(string slug) => CountyNames.GetValueOrDefault(slug) ?? [];

    private const int MaxAliasVariants = 10;
    private static readonly TimeSpan AliasCacheTtl = TimeSpan.FromSeconds(60);
    private sealed record AliasEntry(string Alias, string Canonical, string CountySlug);
    private sealed class AliasCache(DateTime ExpiresAt, List<AliasEntry> Items)
    {
        public DateTime ExpiresAt { get; } = ExpiresAt;
        public List<AliasEntry> Items { get; } = Items;
    }
    private static readonly ConditionalWeakTable<NpgsqlDataSource, AliasCache> AliasCaches = new();

    private static async Task<List<AliasEntry>> GetAliases(NpgsqlDataSource db, CancellationToken stop)
    {
        if (AliasCaches.TryGetValue(db, out var cached) && cached.ExpiresAt > DateTime.UtcNow)
            return cached.Items;
        var loaded = new List<AliasEntry>();
        await using var aliases = db.CreateCommand("SELECT alias,canonical,county_slug FROM sitefile.staff_aliases");
        await using var rows = await aliases.ExecuteReaderAsync(stop);
        while (await rows.ReadAsync(stop))
            loaded.Add(new AliasEntry(rows.GetString(0), rows.GetString(1), rows.GetString(2)));
        AliasCaches.AddOrUpdate(db, new AliasCache(DateTime.UtcNow + AliasCacheTtl, loaded));
        return loaded;
    }

    private static string Bind(NpgsqlCommand command, object value)
    {
        command.Parameters.AddWithValue(value);
        return "$" + command.Parameters.Count.ToString(CultureInfo.InvariantCulture);
    }

    private static async Task<string> TextCondition(NpgsqlDataSource db, NpgsqlCommand command,
        string terms, string? original, CancellationToken stop)
    {
        var groups = new Dictionary<string, HashSet<string>> { [""] = [terms] };
        int variantCount = 1;
        if (original != null)
        {
            foreach (var entry in await GetAliases(db, stop))
            {
                if (variantCount >= MaxAliasVariants) break;
                string alias = entry.Alias, full = entry.Canonical, slug = entry.CountySlug;
                if (slug.Length > 0 && Counties(slug).Length == 0) continue;
                foreach (var (from, to) in new[] { (alias, full), (full, alias) })
                {
                    if (variantCount >= MaxAliasVariants) break;
                    if (from.Length == 0 || !original.Contains(from, StringComparison.OrdinalIgnoreCase)) continue;
                    string expanded = Regex.Replace(original, @"(?<!\w)" + Regex.Escape(from) + @"(?!\w)",
                        _ => to, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
                    if (expanded == original || expanded.Length > 300) continue;
                    var alternate = Terms(expanded);
                    if (alternate.Length == 0) continue;
                    if (!groups.ContainsKey(slug)) groups[slug] = [];
                    if (groups[slug].Add(alternate)) variantCount++;
                }
            }
        }
        var clauses = new List<string>();
        foreach (var (slug, variants) in groups)
        {
            var match = Match + Bind(command, string.Join(" | ", variants)) + ")";
            if (slug.Length > 0)
                match += " AND lower(trim(county)) = ANY(" + Bind(command, Counties(slug)) +
                         ") AND lower(trim(property_state)) IN ('','md','maryland')";
            clauses.Add("(" + match + ")");
        }
        return "(" + string.Join(" OR ", clauses) + ")";
    }

    public static async IAsyncEnumerable<Hit> Find(NpgsqlDataSource db, string terms, int batch,
        [EnumeratorCancellation] CancellationToken ct, bool project = false, string? original = null,
        DateTime? since = null, DateTime? through = null)
    {
        await using var command = db.CreateCommand();
        var condition = project ? "lower(project_number) = lower(" + Bind(command, terms) + ")"
            : await TextCondition(db, command, terms, original, ct);
        if (since.HasValue && through.HasValue)
        {
            condition += " AND nullif(updated_at, '')::timestamptz > " + Bind(command, since.Value.ToUniversalTime())
                       + " AND nullif(updated_at, '')::timestamptz <= " + Bind(command, through.Value.ToUniversalTime());
        }
        // A selective numeric prefix is usually faster with the GIN index than a backwards ID scan.
        var order = !project && Regex.IsMatch(terms, @"[0-9]{5}") ? "(document_id + 0)" : "document_id";
        command.CommandText = $"SELECT {Columns}, false, NULL::integer FROM sitefile.staff_search " +
            $"WHERE {condition} ORDER BY {order} DESC LIMIT 60 OFFSET {Bind(command, batch * 60)}";
        await using var rows = await command.ExecuteReaderAsync(ct);
        while (await rows.ReadAsync(ct)) yield return Read(rows);
    }

    public static async Task<Hit?> ById(NpgsqlDataSource db, long id, CancellationToken stop)
    {
        await using var command = db.CreateCommand($"SELECT {Columns}, false, NULL::integer " +
            "FROM sitefile.staff_search WHERE document_id=$1");
        command.Parameters.AddWithValue(id);
        await using var rows = await command.ExecuteReaderAsync(stop);
        return await rows.ReadAsync(stop) ? Read(rows) : null;
    }

    public static async Task<List<FileLink>> Links(NpgsqlDataSource db, long id, CancellationToken stop)
    {
        await using var command = db.CreateCommand($"""
            SELECT {Columns}, false, NULL::integer, rel.kind
            FROM sitefile.staff_search
            JOIN (
                SELECT right_id AS other,kind FROM sitefile.staff_links WHERE left_id=$1
                UNION ALL
                SELECT left_id,kind FROM sitefile.staff_links WHERE right_id=$1
            ) rel ON rel.other=document_id
            ORDER BY document_id DESC LIMIT 59
            """);
        command.Parameters.AddWithValue(id);
        await using var rows = await command.ExecuteReaderAsync(stop);
        var candidates = new List<FileLink>();
        while (await rows.ReadAsync(stop)) candidates.Add(new FileLink(rows.GetString(23), Read(rows)));
        return candidates;
    }

    public static async Task<List<Hit>> Nearby(NpgsqlDataSource db, Hit anchor, int radiusFt,
        int batch, CancellationToken stop)
    {
        // The caller has already opened the anchor as the visitor. Only this server-supplied
        // position and property id are accepted. Use an indexed bounding box before great-circle distance.
        await using var command = db.CreateCommand();
        command.Parameters.AddWithValue(long.Parse(anchor.PropertyId!, CultureInfo.InvariantCulture));
        command.Parameters.AddWithValue(batch * 60);
        if (anchor.Lat == null || anchor.Lon == null)
        {
            command.CommandText = $"SELECT {Columns}, true, 0 FROM sitefile.staff_search " +
                "WHERE property_id = $1 ORDER BY project_number, document_id DESC LIMIT 60 OFFSET $2";
        }
        else
        {
            command.Parameters.AddWithValue(anchor.Lat.Value);
            command.Parameters.AddWithValue(anchor.Lon.Value);
            command.Parameters.AddWithValue(radiusFt);
            command.CommandText = $"""
                WITH neighbors AS (
                    SELECT {Columns}, property_id = $1 AS selected_lot,
                        41804462.0 * asin(sqrt(least(1.0,
                            power(sin(radians(lat - $3)/2),2) +
                            cos(radians($3))*cos(radians(lat))*power(sin(radians(lon - $4)/2),2)
                        ))) AS distance
                    FROM sitefile.staff_search
                    WHERE lat BETWEEN $3 - $5 / 360000.0 AND $3 + $5 / 360000.0
                      AND lon BETWEEN $4 - $5 / 270000.0 AND $4 + $5 / 270000.0
                )
                SELECT {Columns}, selected_lot, round(distance)::integer FROM neighbors
                WHERE distance <= $5 ORDER BY selected_lot DESC, distance, project_number, document_id DESC
                LIMIT 60 OFFSET $2
                """;
        }
        var candidates = new List<Hit>(60);
        await using var rows = await command.ExecuteReaderAsync(stop);
        while (await rows.ReadAsync(stop)) candidates.Add(Read(rows));
        return candidates;
    }

    private static Hit Read(NpgsqlDataReader row)
    {
        string format = row.GetString(9);
        string xref = format != "CAD" ? "" : row.IsDBNull(18) ? "References not inspected"
            : row.GetInt32(18) switch
            {
                0 => "No references reported",
                1 => "1 reference · target unverified",
                var count => $"{count} references · targets unverified"
            };
        string[]? expected = null;
        if (!row.IsDBNull(20))
        {
            try
            {
                expected = System.Text.Json.JsonSerializer.Deserialize<string[]>(row.GetString(20))?
                    .Where(key => key is "survey" or "house" or "site" or "permit" or "drawing").ToArray();
            }
            catch (System.Text.Json.JsonException) { /* Unknown checklist. */ }
        }
        return new Hit(row.GetString(0), row.GetString(1), row.GetString(2), row.GetString(3),
            row.GetString(4), row.GetString(5), row.GetInt64(6).ToString(CultureInfo.InvariantCulture), row.GetString(7), row.GetString(8),
            format, row.GetString(10), row.GetString(11), row.GetString(12), row.IsDBNull(13) ? null : row.GetInt64(13).ToString(CultureInfo.InvariantCulture),
            row.IsDBNull(14) ? null : row.GetDouble(14), row.IsDBNull(15) ? null : row.GetDouble(15),
            row.GetString(16), row.GetBoolean(17), xref, row.GetString(19), expected, row.GetBoolean(21),
            row.IsDBNull(22) ? null : row.GetInt32(22));
    }
}

public static class Access
{
    public static bool IsShare(string path) =>
        path.StartsWith(@"\\", StringComparison.Ordinal) &&
        !path.StartsWith(@"\\?\", StringComparison.Ordinal) && !path.StartsWith(@"\\.\", StringComparison.Ordinal)
        && !path.Contains(':') && !path.Contains('/') &&
        path[2..].TrimEnd('\\').Split('\\') is { Length: >= 2 } parts &&
        parts.All(p => p.Length > 0 && p != "." && p != ".." && p.TrimEnd(' ', '.') == p);

    public static bool CanRead(WindowsIdentity user, string path, string[] allowed)
    {
        if (!IsShare(path) || !allowed.Any(root => path.StartsWith(root.TrimEnd('\\') + "\\",
            StringComparison.OrdinalIgnoreCase))) return false;
        try
        {
            return WindowsIdentity.RunImpersonated(user.AccessToken, () => TryOpen(path));
        }
        catch (Exception ex) when (ex is UnauthorizedAccessException or IOException
                                   or System.Security.SecurityException or System.ComponentModel.Win32Exception)
        { return false; }
    }

    public static bool TryOpen(string path)
    {
        try
        {
            if (!string.Equals(Path.GetFullPath(path), path, StringComparison.OrdinalIgnoreCase)) return false;
            for (var d = new FileInfo(path).Directory; d is not null; d = d.Parent)
                if ((d.Attributes & FileAttributes.ReparsePoint) != 0) return false;
            if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
                return false;
            using var handle = File.OpenHandle(path, FileMode.Open, FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete);
            return !handle.IsInvalid;
        }
        catch (Exception ex) when (ex is UnauthorizedAccessException or IOException or ArgumentException
                                   or NotSupportedException or System.Security.SecurityException)
        { return false; }
    }
}
