using Npgsql;

namespace Sitefile;

public enum PortalRole { Denied, Reader, Engineer, Administrator }

public record Groups(string Staff, string? Engineers, string? Administrators)
{
    public void Validate()
    {
        var groups = new[] { Staff, Engineers, Administrators }.Where(g => !string.IsNullOrEmpty(g)).ToList();
        if (string.IsNullOrWhiteSpace(Staff) ||
            groups.Any(g => g != g!.Trim()) ||
            groups.Distinct(StringComparer.OrdinalIgnoreCase).Count() != groups.Count)
            throw new InvalidOperationException("Use distinct Windows groups and specify the staff group.");
    }

    public PortalRole Resolve(Func<string, bool> member)
    {
        if (!string.IsNullOrEmpty(Administrators) && member(Administrators)) return PortalRole.Administrator;
        if (!string.IsNullOrEmpty(Engineers) && member(Engineers)) return PortalRole.Engineer;
        return member(Staff) ? PortalRole.Reader : PortalRole.Denied;
    }
}

public record Session(string Account, PortalRole Role)
{
    public bool CanProject => Role is PortalRole.Engineer or PortalRole.Administrator;
    public bool CanMonitor => Role == PortalRole.Administrator;

    internal const string AuditSql = """
        INSERT INTO sitefile.portal_audit (account,access_role,action,outcome,returned)
        VALUES ($1,$2,$3,$4,$5)
        """;

    internal void BindAudit(NpgsqlCommand command, string action, string outcome, int returned)
    {
        command.Parameters.AddWithValue(Account);
        command.Parameters.AddWithValue(Role.ToString());
        command.Parameters.AddWithValue(action);
        command.Parameters.AddWithValue(outcome);
        command.Parameters.AddWithValue(returned);
    }

    public async Task Audit(NpgsqlDataSource db, string action, string outcome, int returned, CancellationToken stop)
    {
        await using var command = db.CreateCommand(AuditSql);
        BindAudit(command, action, outcome, returned);
        await command.ExecuteNonQueryAsync(stop);
    }

    public static async Task<string> Monitor(NpgsqlDataSource db, CancellationToken stop)
    {
        await using var cmd = db.CreateCommand("""
            SELECT json_build_object('health', row_to_json(h),
                'activity', (SELECT coalesce(json_agg(a),'[]'::json) FROM sitefile.staff_activity a),
                'worker_ok', coalesce(h.heartbeat > now()-interval '2 minutes' AND
                    h.worker IN ('running','scheduled'),false),
                'backup_ok', coalesce(h.backup_at > now()-interval '26 hours' AND h.backup='verified',false))
                ::text FROM sitefile.staff_health h
            """);
        return (string)(await cmd.ExecuteScalarAsync(stop))!;
    }
}
