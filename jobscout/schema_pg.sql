-- jobscout database schema (PostgreSQL 13+)
--
-- Same tables and views as schema_sqlite.sql, so queries carry over. Postgres
-- extras: real timestamps (timestamptz), arrays for tags/matched terms, jsonb
-- for the raw board record, and a full-text index over every listing.
--
-- Idea: keep the raw facts (jobs) separate from your opinion of them
-- (job_scores) and from what you did about them (job_tracking).
-- Then changing your keywords only means re-scoring rows that are already
-- stored, with no re-scraping, and your "applied/hidden" marks survive.
--
-- Safe to run repeatedly (run.py does it on every start), or by hand:
--     psql "$DATABASE_URL" -f jobscout/schema_pg.sql

SET client_min_messages = warning;   -- hide "already exists, skipping" notices

-- One row per source per cron run: lets you see when scraping broke.
CREATE TABLE IF NOT EXISTS scrape_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source       text        NOT NULL,                -- "cv.lv"
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text        NOT NULL DEFAULT 'running'
                 CHECK (status IN ('running', 'ok', 'failed')),
    fetched      integer     NOT NULL DEFAULT 0,      -- listings seen this run
    new          integer     NOT NULL DEFAULT 0,      -- never seen before
    error        text
);

-- Every listing ever seen, relevant or not. This is the cache you query
-- instead of the API.
CREATE TABLE IF NOT EXISTS jobs (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source          text NOT NULL,
    source_id       text NOT NULL,                    -- the board's own id
    url             text NOT NULL,
    title           text NOT NULL,
    company         text,
    location        text,
    remote_type     text,                             -- ON_SITE / HYBRID / FULLY_REMOTE
    salary_from     numeric(10, 2),                   -- EUR / month, gross
    salary_to       numeric(10, 2),
    published_at    timestamptz,
    expires_at      timestamptz,
    description     text,
    tags            text[] NOT NULL DEFAULT '{}',     -- board keywords
    raw             jsonb,                            -- original record, for re-parsing later
    content_hash    text NOT NULL,                    -- detects edits (salary changed, text updated)
    fingerprint     text NOT NULL,                    -- normalised company+title, catches the same ad on two boards
    first_seen_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    last_changed_at timestamptz NOT NULL DEFAULT now(),
    first_run_id    bigint REFERENCES scrape_runs(id),
    last_run_id     bigint REFERENCES scrape_runs(id),
    -- 'simple' = no stemming, so it treats Latvian and English text the same way
    search          tsvector GENERATED ALWAYS AS (
                        setweight(to_tsvector('simple'::regconfig, coalesce(title, '')),       'A') ||
                        setweight(to_tsvector('simple'::regconfig, coalesce(company, '')),     'B') ||
                        setweight(to_tsvector('simple'::regconfig, coalesce(description, '')), 'C')
                    ) STORED,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs (fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen   ON jobs (last_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_expires     ON jobs (expires_at);
CREATE INDEX IF NOT EXISTS idx_jobs_search      ON jobs USING gin (search);
CREATE INDEX IF NOT EXISTS idx_jobs_tags        ON jobs USING gin (tags);

-- The filter's verdict. filter_hash = hash of the [filter] config section;
-- when you edit your keywords, rows with an old hash get re-scored.
CREATE TABLE IF NOT EXISTS job_scores (
    job_id       bigint PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    score        real        NOT NULL,
    matched      text[]      NOT NULL DEFAULT '{}',
    is_relevant  boolean     NOT NULL,
    filter_hash  text        NOT NULL,
    scored_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_scores_relevant ON job_scores (score DESC) WHERE is_relevant;

-- Your own actions. A row only exists once you've touched a job.
CREATE TABLE IF NOT EXISTS job_tracking (
    job_id      bigint PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    status      text NOT NULL DEFAULT 'seen'
                CHECK (status IN ('seen', 'saved', 'applied', 'interview',
                                  'offer', 'rejected', 'hidden')),
    cv_file     text,                                 -- which tailored CV you sent
    applied_at  timestamptz,
    notes       text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Views hold no data, so they're rebuilt on every start: CREATE OR REPLACE
-- can only append columns, not insert or rename them.
DROP VIEW IF EXISTS v_inbox, v_applications;

-- Your daily list: relevant, still open, not hidden or already handled,
-- and the same ad posted on two boards shown once.
CREATE VIEW v_inbox AS
WITH ranked AS (
    SELECT j.id, j.title, j.company, j.location, j.remote_type,
           j.salary_from, j.salary_to, j.published_at, j.expires_at,
           j.url, j.source, j.first_seen_at,
           s.score, s.matched,
           COALESCE(t.status, 'new') AS status,
           ROW_NUMBER() OVER (PARTITION BY j.fingerprint
                              ORDER BY s.score DESC, j.first_seen_at) AS dup_rank
    FROM jobs j
    JOIN job_scores s        ON s.job_id = j.id AND s.is_relevant
    LEFT JOIN job_tracking t ON t.job_id = j.id
    WHERE (j.expires_at IS NULL OR j.expires_at >= now())
      AND j.last_seen_at >= now() - interval '7 days'  -- dropped off the board = gone
)
SELECT * FROM ranked
WHERE dup_rank = 1 AND status IN ('new', 'saved')
ORDER BY score DESC;

-- What you've applied to and where it stands.
CREATE VIEW v_applications AS
SELECT j.id, j.title, j.company, t.status, t.applied_at, t.cv_file, t.notes, j.url
FROM job_tracking t JOIN jobs j ON j.id = t.job_id
WHERE t.status IN ('applied', 'interview', 'offer', 'rejected')
ORDER BY t.applied_at DESC;
