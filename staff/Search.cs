using System.Globalization;
using System.Runtime.CompilerServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using Npgsql;

namespace Sitefile;

public record SearchRequest(string Text, int Batch, bool Project = false);
public record Hit(string Title, string Path, string Category, string Project, string Address, string Parcel);

public static class Search
{
    public static string Terms(string input)
    {
        var normalized = new string(input.ToLowerInvariant().Normalize(NormalizationForm.FormD)
            .Where(c => CharUnicodeInfo.GetUnicodeCategory(c) != UnicodeCategory.NonSpacingMark).ToArray());
        return string.Join(" & ", Regex.Matches(normalized, @"[\p{L}\p{Nd}]+")
            .Select(token => $"'{token.Value}':*"));
    }

    public static async IAsyncEnumerable<Hit> Find(NpgsqlDataSource db, string terms, int batch,
        [EnumeratorCancellation] CancellationToken ct, bool project = false)
    {
        // Each window has a fixed work budget, independent of the number of authorized hits.
        var sql = project ? """
          SELECT title, location, category, project_number, address, parcel_id
          FROM sitefile.staff_search
          WHERE lower(project_number) = lower($1)
          ORDER BY document_id DESC LIMIT 60 OFFSET $2
          """ : """
          SELECT title, location, category, project_number, address, parcel_id
          FROM sitefile.staff_search
          WHERE to_tsvector('simple', body) @@ to_tsquery('simple', $1)
          ORDER BY document_id DESC LIMIT 60 OFFSET $2
          """;
        // Long number prefixes are usually selective. A plain ORDER BY id LIMIT can favor
        // walking millions of IDs backwards over using the GIN index. Keep the same sort order.
        if (!project && Regex.IsMatch(terms, @"[0-9]{5}"))
            sql = sql.Replace("ORDER BY document_id DESC", "ORDER BY (document_id + 0) DESC");
        await using var command = db.CreateCommand(sql);
        command.Parameters.AddWithValue(terms);
        command.Parameters.AddWithValue(batch * 60);
        await using var rows = await command.ExecuteReaderAsync(ct);
        while (await rows.ReadAsync(ct))
            yield return new Hit(rows.GetString(0), rows.GetString(1), rows.GetString(2),
                                 rows.GetString(3), rows.GetString(4), rows.GetString(5));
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

