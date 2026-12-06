-- 0006_ingest_jobs_settings.sql
-- Tables for the data-update / ingestion worker (see ../../DESIGN_update.md §5–6).
--
--   * jobs     — run history AND the single-run lock in one table. A partial
--                unique index allows at most one 'InProgress' row ever, so the
--                lock is enforced structurally (no check-then-insert race, §5).
--   * settings — generic key/value config, incl. the single `last_sync`
--                watermark the worker advances after a successful run (§6).
--
-- The runner (migrate.py) wraps this file in one transaction; do NOT add
-- BEGIN/COMMIT. gen_random_uuid() is built into Postgres 13+ (the DB is 17).

CREATE TABLE jobs (
    job_id      uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text        NOT NULL,
    status      text        NOT NULL,          -- InProgress | Completed | Failed | TimedOut
    submit_time timestamptz NOT NULL DEFAULT now(),
    start_time  timestamptz,
    end_time    timestamptz
);

-- The real guard: at most one in-progress run at any time. A second acquire
-- INSERT fails on this index rather than on application logic.
CREATE UNIQUE INDEX jobs_one_inprogress ON jobs ((true)) WHERE status = 'InProgress';

-- Browsing run history newest-first.
CREATE INDEX jobs_submit_time_idx ON jobs (submit_time DESC);

CREATE TABLE settings (
    setting_name  text        PRIMARY KEY,
    value         text,
    modified_date timestamptz NOT NULL DEFAULT now()
);
