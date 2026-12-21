-- Apply as catalog owner after initializing the Phase 8 database.
CREATE INDEX IF NOT EXISTS documents_project_lookup ON sitefile.documents (lower(project_number), id DESC);

CREATE OR REPLACE VIEW sitefile.staff_search AS
SELECT d.id AS document_id, d.title, v.location, d.category, d.project_number,
       coalesce(p.address, '') AS address, coalesce(p.parcel_id, '') AS parcel_id, s.body
  FROM sitefile.source_files sf
  JOIN sitefile.sources src ON src.id = sf.source_id
  JOIN sitefile.versions v ON v.id = sf.version_id
  JOIN sitefile.documents d ON d.id = v.document_id
  JOIN sitefile.doc_search s ON s.rowid = d.id
  LEFT JOIN sitefile.properties p ON p.id = d.property_id
 WHERE v.storage = 'link' AND sf.missing = 0
   AND src.state NOT IN ('disabled', 'offline', 'error');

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
