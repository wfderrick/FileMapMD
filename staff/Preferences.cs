using Npgsql;

namespace Sitefile;

public record Preference(Guid Id, string Kind, string Name, string Text, bool Project);
public record Watch(string Text, bool Project, DateTime SeenAt, DateTime Now);

/// <summary>
/// All operations bind the Windows SID in a transaction. RLS defaults to no rows outside
/// that transaction, including after a pooled connection is handed to a different user.
/// Explicit predicates retain the ownership boundary even if a DB policy is misconfigured.
/// </summary>
public sealed class Preferences(NpgsqlConnection connection, string sid, bool canProject)
{
    public static async Task<T> Run<T>(NpgsqlDataSource db, string sid, Session visitor,
        Func<Preferences, Task<T>> work, CancellationToken stop)
    {
        await using var conn = await db.OpenConnectionAsync(stop);
        await using var tx = await conn.BeginTransactionAsync(stop);
        await using var command = conn.CreateCommand();
        command.CommandText = "SELECT set_config('sitefile_identity.sid',$1,true)";
        command.Parameters.AddWithValue(sid);
        await command.ExecuteNonQueryAsync(stop);
        var result = await work(new Preferences(conn, sid, visitor.CanProject));
        await tx.CommitAsync(stop);
        return result;
    }

    private NpgsqlCommand Query(string sql, params object[] args)
    {
        var command = connection.CreateCommand();
        command.CommandText = sql;
        command.Parameters.AddWithValue(sid);
        foreach (var arg in args) command.Parameters.AddWithValue(arg);
        return command;
    }

    public async Task<List<Preference>> List(CancellationToken stop)
    {
        await using var cmd = Query("""
            SELECT id,kind,name,search_text,exact_project FROM sitefile.portal_preferences
            WHERE owner_sid = $1 AND ($2 OR NOT exact_project) ORDER BY created_at DESC LIMIT 60
            """, canProject);
        await using var rows = await cmd.ExecuteReaderAsync(stop);
        var items = new List<Preference>();
        while (await rows.ReadAsync(stop))
            items.Add(new Preference(rows.GetGuid(0), rows.GetString(1), rows.GetString(2),
                                     rows.GetString(3), rows.GetBoolean(4)));
        return items;
    }

    public async Task<bool> Save(string kind, string name, string text, bool project, CancellationToken stop)
    {
        if (project && !canProject) return false;
        // Serialize a single user's short inserts to enforce the combined 60-item limit.
        await using var gate = Query("SELECT pg_advisory_xact_lock(hashtextextended($1, 12))");
        await gate.ExecuteNonQueryAsync(stop);
        await using var cmd = Query("""
            INSERT INTO sitefile.portal_preferences(kind,name,search_text,exact_project)
            SELECT $2,$3,$4,$5 WHERE
              (SELECT count(*) FROM sitefile.portal_preferences WHERE owner_sid=$1) < 60
            ON CONFLICT DO NOTHING
            """, kind, name, text, project);
        return await cmd.ExecuteNonQueryAsync(stop) == 1;
    }

    public async Task<bool> Delete(Guid id, CancellationToken stop)
    {
        await using var cmd = Query("""
            DELETE FROM sitefile.portal_preferences
            WHERE owner_sid=$1 AND id=$2 AND ($3 OR NOT exact_project)
            """, id, canProject);
        return await cmd.ExecuteNonQueryAsync(stop) == 1;
    }

    public async Task<Watch?> GetWatch(Guid id, CancellationToken stop)
    {
        await using var cmd = Query("""
            SELECT search_text, exact_project, seen_at, clock_timestamp()
            FROM sitefile.portal_preferences
            WHERE owner_sid=$1 AND id=$2 AND kind='watch' AND ($3 OR NOT exact_project)
            """, id, canProject);
        await using var rows = await cmd.ExecuteReaderAsync(stop);
        if (!await rows.ReadAsync(stop)) return null;
        return new Watch(rows.GetString(0), rows.GetBoolean(1), rows.GetDateTime(2), rows.GetDateTime(3));
    }

    public async Task<bool> Acknowledge(Guid id, DateTime through, CancellationToken stop)
    {
        await using var cmd = Query("""
            UPDATE sitefile.portal_preferences SET seen_at=greatest(seen_at,$3)
            WHERE owner_sid=$1 AND id=$2 AND kind='watch' AND $3 <= clock_timestamp()
              AND ($4 OR NOT exact_project)
            """, id, through, canProject);
        return await cmd.ExecuteNonQueryAsync(stop) == 1;
    }

    public async Task Audit(Session visitor, string action, string outcome, int returned, CancellationToken stop)
    {
        await using var cmd = connection.CreateCommand();
        cmd.CommandText = Session.AuditSql;
        visitor.BindAudit(cmd, action, outcome, returned);
        await cmd.ExecuteNonQueryAsync(stop);
    }
}
