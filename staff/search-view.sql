-- Apply as catalog owner AFTER initializing the Phase 12 catalog. Safe to re-apply.
CREATE INDEX IF NOT EXISTS documents_project_lookup ON sitefile.documents (lower(project_number), id DESC);

-- Preserve the leading columns and types so CREATE OR REPLACE can upgrade a live view.
-- This view supplies candidates only. IIS still verifies each current UNC path as the caller.
-- updated_at values are written as UTC ISO-8601 strings by library.timestamp().
-- Staff alert queries cast updated_at to timestamptz for format-safe comparisons.
CREATE OR REPLACE VIEW sitefile.staff_search AS
SELECT d.id AS document_id, d.title, v.location, d.category, d.project_number,
       coalesce(p.address, '') AS address, coalesce(p.parcel_id, '') AS parcel_id, s.body,
       v.revision, d.doc_date, v.format, coalesce(p.county,'') AS county,
       coalesce(p.subdivision,'') AS subdivision, coalesce(p.lot,'') AS lot,
       d.property_id, pc.lat::double precision AS lat, pc.lon::double precision AS lon,
       coalesce(pc.refreshed,'') AS refreshed, d.updated_at,
       i.document_id IS NOT NULL AS issued,
       CASE WHEN cr.version_id IS NOT NULL
                 AND jsonb_typeof(cr.report::jsonb->'references') = 'array'
            THEN jsonb_array_length(cr.report::jsonb->'references') END AS xref_count,
       CASE WHEN m.document_id IS NOT NULL THEN 'Reviewed match'
            WHEN d.property_id IS NOT NULL THEN 'Assigned property'
            ELSE 'Unassigned' END AS evidence,
       pd.expected, coalesce(p.state,'') AS property_state
  FROM sitefile.source_files sf
  JOIN sitefile.sources src ON src.id = sf.source_id
  JOIN sitefile.versions v ON v.id = sf.version_id
  JOIN sitefile.documents d ON d.id = v.document_id
  JOIN sitefile.doc_search s ON s.rowid = d.id
  LEFT JOIN sitefile.properties p ON p.id = d.property_id
  LEFT JOIN sitefile.property_coordinates pc ON pc.property_id = d.property_id
  LEFT JOIN sitefile.document_issues i ON i.document_id = d.id AND i.version_id = v.id
       AND i.size = v.size AND i.mtime_ns = coalesce(v.mtime_ns,0)
       AND i.property_id = d.property_id AND i.project_key = lower(trim(d.project_number))
       AND i.revision = v.revision AND i.category = d.category AND i.doc_date = d.doc_date
  LEFT JOIN sitefile.match_candidates m ON m.document_id = d.id AND m.property_id = d.property_id
       AND m.decision = 'accepted'
  LEFT JOIN sitefile.cad_reports cr ON cr.version_id = v.id
  LEFT JOIN sitefile.project_deliverables pd ON pd.property_id = d.property_id
       AND pd.project_key = lower(trim(d.project_number))
 WHERE v.storage = 'link' AND sf.missing = 0
   AND src.state NOT IN ('disabled', 'offline', 'error')
   AND NOT EXISTS (SELECT 1 FROM sitefile.versions newer
                   WHERE newer.document_id = d.id AND newer.id > v.id);

-- Suppress relationships if a file was reassigned after the link was reviewed.
CREATE OR REPLACE VIEW sitefile.staff_links AS
SELECT l.left_id, l.right_id, l.kind
FROM sitefile.document_links l
JOIN sitefile.documents a ON a.id=l.left_id AND a.property_id=l.property_id
    AND lower(trim(a.project_number))=l.project_key
JOIN sitefile.documents b ON b.id=l.right_id AND b.property_id=l.property_id
    AND lower(trim(b.project_number))=l.project_key;

CREATE OR REPLACE VIEW sitefile.staff_aliases AS
SELECT alias, canonical, county_slug FROM sitefile.subdivision_aliases;

-- The non-owner portal login has no grants on catalog base tables. Preferences
-- live here independently of the operator's saved searches and workflow tables.
CREATE TABLE IF NOT EXISTS sitefile.portal_preferences (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_sid text NOT NULL DEFAULT current_setting('sitefile_identity.sid', true),
    kind text NOT NULL CHECK (kind IN ('saved','watch')),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    search_text text NOT NULL CHECK (length(search_text) BETWEEN 1 AND 300),
    exact_project boolean NOT NULL,
    seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (owner_sid <> ''),
    UNIQUE(owner_sid, kind, name)
);
ALTER TABLE sitefile.portal_preferences ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS personal_preferences ON sitefile.portal_preferences;
CREATE POLICY personal_preferences ON sitefile.portal_preferences
    USING (owner_sid = nullif(current_setting('sitefile_identity.sid', true), ''))
    WITH CHECK (owner_sid = nullif(current_setting('sitefile_identity.sid', true), ''));

CREATE TABLE IF NOT EXISTS sitefile.portal_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at_time timestamptz NOT NULL DEFAULT clock_timestamp(),
    account text NOT NULL, access_role text NOT NULL, action text NOT NULL,
    outcome text NOT NULL, returned integer NOT NULL CHECK (returned BETWEEN 0 AND 60)
);

CREATE OR REPLACE VIEW sitefile.staff_activity AS
SELECT at_time, account, access_role, action, outcome, returned FROM sitefile.portal_audit
ORDER BY id DESC LIMIT 50;

CREATE OR REPLACE VIEW sitefile.staff_health AS
SELECT
    count(*) FILTER (WHERE state <> 'disabled') AS active,
    count(*) FILTER (WHERE state = 'running') AS running,
    count(*) FILTER (WHERE state = 'paused') AS paused,
    count(*) FILTER (WHERE state IN ('offline','error') OR
        (state='running' AND nullif(lease_until,'')::timestamptz < now())) AS issues,
    coalesce(sum(total - missing) FILTER (WHERE state <> 'disabled'),0)::bigint AS indexed,
    (SELECT count(*) FROM sitefile.pdf_jobs WHERE state='failed') AS failed_pdf,
    (SELECT count(*) FROM sitefile.pdf_jobs WHERE state='queued') AS queued_pdf,
    (SELECT state FROM sitefile.service_health WHERE component='worker') AS worker,
    (SELECT observed_at::timestamptz FROM sitefile.service_health WHERE component='worker') AS heartbeat,
    (SELECT watched FROM sitefile.service_health WHERE component='worker') AS watched,
    (SELECT pending FROM sitefile.service_health WHERE component='worker') AS pending,
    (SELECT state FROM sitefile.service_health WHERE component='backup') AS backup,
    (SELECT observed_at::timestamptz FROM sitefile.service_health WHERE component='backup') AS backup_at
FROM sitefile.sources;
