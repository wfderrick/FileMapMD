-- Run as owner for a NEW non-owner portal login with no inherited privileges.
GRANT USAGE ON SCHEMA sitefile TO sitefile_portal;
GRANT SELECT ON sitefile.staff_search, sitefile.staff_health, sitefile.staff_activity TO sitefile_portal;
GRANT INSERT (account,access_role,action,outcome,returned) ON sitefile.portal_audit TO sitefile_portal;
