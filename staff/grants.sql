-- Run as owner for a NEW non-owner portal login with no inherited privileges.
GRANT USAGE ON SCHEMA sitefile TO sitefile_portal;
GRANT SELECT ON sitefile.staff_search, sitefile.staff_health, sitefile.staff_activity TO sitefile_portal;
GRANT INSERT (account,access_role,action,outcome,returned) ON sitefile.portal_audit TO sitefile_portal;
GRANT SELECT ON sitefile.staff_aliases, sitefile.staff_links TO sitefile_portal;
-- Do not grant owner_sid writes, BYPASSRLS or table ownership to the portal.
GRANT SELECT, INSERT (kind,name,search_text,exact_project), UPDATE (seen_at), DELETE
    ON sitefile.portal_preferences TO sitefile_portal;
