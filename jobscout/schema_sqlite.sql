-- jobscout database schema (SQLite)
--
-- Idea: keep the raw facts (jobs) separate from your opinion of them
-- (job_scores) and from what you did about them (job_tracking).
-- Then changing your keywords only means re-scoring rows that are already
-- stored, with no re-scraping, and your "applied/hidden" marks survive.
--
-- All timestamps are UTC text in the form 2026-10-28T15:04:05Z so they
-- sort and compare correctly as strings.

PRAGMA foreign_keys = ON;

-- One row per source per cron run: lets you see when scraping broke.
CREATE TABLE IF NOT EXISTS scrape_runs (
    id           INTEGER PRIMARY KEY,
    source       TEXT    NOT NULL,                    -- "cv.lv"
    started_at   TEXT    NOT NULL,
    finished_at  TEXT,
    status       TEXT    NOT NULL DEFAULT 'running'
                 CHECK (status IN ('running', 'ok', 'failed')),
    fetched      INTEGER NOT NULL DEFAULT 0,          -- listings seen this run
    new          INTEGER NOT NULL DEFAULT 0,          -- never seen before
    error        TEXT
);

-- Every listing ever seen, relevant or not. This is the cache you query
-- instead of the API.
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY,
    source          TEXT NOT NULL,
    source_id       TEXT NOT NULL,                    -- the board's own id
    url             TEXT NOT NULL,
    title           TEXT NOT NULL,
    company         TEXT,
    location        TEXT,
    remote_type     TEXT,                             -- ON_SITE / HYBRID / FULLY_REMOTE
    salary_from     REAL,                             -- EUR / month, gross
    salary_to       REAL,
    published_at    TEXT,
    expires_at      TEXT,
    description     TEXT,
    tags            TEXT,                             -- JSON array of board keywords
    raw             TEXT,                             -- original JSON from the board, for re-parsing later
    content_hash    TEXT NOT NULL,                    -- detects edits (salary changed, text updated)
    fingerprint     TEXT NOT NULL,                    -- normalised company+title, catches the same ad on two boards
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    last_changed_at TEXT NOT NULL,
    first_run_id    INTEGER REFERENCES scrape_runs(id),
    last_run_id     INTEGER REFERENCES scrape_runs(id),
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen   ON jobs(last_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_expires     ON jobs(expires_at);

-- The filter's verdict. filter_hash = hash of the [filter] config section;
-- when you edit your keywords, rows with an old hash get re-scored.
CREATE TABLE IF NOT EXISTS job_scores (
    job_id       INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    score        REAL    NOT NULL,
    matched      TEXT,                                -- JSON array of matched terms
    is_relevant  INTEGER NOT NULL CHECK (is_relevant IN (0, 1)),
    filter_hash  TEXT    NOT NULL,
    scored_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scores_relevant ON job_scores(is_relevant, score);

-- Your own actions. A row only exists once you've touched a job.
CREATE TABLE IF NOT EXISTS job_tracking (
    job_id      INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    status      TEXT NOT NULL DEFAULT 'seen'
                CHECK (status IN ('seen', 'saved', 'applied', 'interview',
                                  'offer', 'rejected', 'hidden')),
    cv_file     TEXT,                                 -- which tailored CV you sent
    applied_at  TEXT,
    notes       TEXT,
    updated_at  TEXT NOT NULL
);

-- Views hold no data, so they're rebuilt on every start: CREATE VIEW IF NOT
-- EXISTS would keep an outdated definition forever.
DROP VIEW IF EXISTS v_inbox;
DROP VIEW IF EXISTS v_applications;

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
    JOIN job_scores s        ON s.job_id = j.id AND s.is_relevant = 1
    LEFT JOIN job_tracking t ON t.job_id = j.id
    WHERE (j.expires_at IS NULL
           OR j.expires_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
      AND j.last_seen_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-7 days')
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
