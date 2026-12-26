# jobscout

Gathers job listings from several boards into one place, scores them against
your keywords, and shows only the relevant ones, and on repeat runs only the
ones you haven't seen yet.

```
pip install requests beautifulsoup4
python run.py fetch           # scrape everything into jobs.sqlite (run this daily)
python run.py list            # relevant open jobs, read from the DB, no network
python run.py list --new 1    # ...only ones first seen in the last day
python run.py mark 42 applied --cv my_CV_Indra.tex
python run.py mark 17 hidden  # never show this one again
python run.py rescore         # after editing the filter in config.toml
```

cv.lv is scraped in full (every open listing, about 8 requests), and the filter
decides what is relevant. After a change that brings in many old listings at
once, such as a new board, use `python run.py fetch --no-notify` so Telegram
isn't flooded. On GitHub: Actions → Daily fetch → Run workflow, and untick
"Send Telegram messages".

Requires Python 3.11+ (uses the built-in `tomllib`).

## How it fits together

```
config.toml ──► sources/  (one class per board)  ──► Job objects
                 ├─ cvlv.py       JSON API, no HTML parsing
                 └─ html_board.py generic CSS-selector scraper
                                  │
                 filtering.py  ◄──┘  keyword score, title excludes
                 storage.py         SQLite: dedupe + "is this new?"
                 storage_pg.py      same, for Postgres (used when DATABASE_URL is set)
                 run.py             CLI, prints table / writes CSV
```

## The database

Two interchangeable backends with the same tables and views:
`jobscout/schema_sqlite.sql` (default, zero setup, a `jobs.sqlite` file) and
`jobscout/schema_pg.sql` (Postgres).

| table / view     | what it holds |
|------------------|---------------|
| `jobs`           | every listing ever seen, relevant or not, plus the board's raw JSON (minus the description, which has its own column) |
| `job_scores`     | the filter's verdict per job, tagged with a hash of the filter config |
| `job_tracking`   | your actions: saved / applied / interview / hidden, CV sent, notes |
| `scrape_runs`    | one row per source per fetch: counts, ok/failed, error text |
| `v_inbox`        | relevant + still open + not handled, cross-board duplicates collapsed |
| `v_applications` | what you've applied to and its status |

Everything is stored, not only the matches. When you change your keywords,
`rescore` re-judges the stored rows without scraping again, and a job you
filtered out last week can show up now.

Open it with any SQLite tool (`sqlite3 jobs.sqlite`, DB Browser for SQLite,
or DBeaver) for your own queries, e.g. "which companies post DevOps roles
most often":

```sql
SELECT company, COUNT(*) FROM jobs j JOIN job_scores s ON s.job_id = j.id
WHERE s.is_relevant GROUP BY company ORDER BY 2 DESC LIMIT 10;
```

### Using Postgres

```
pip install "psycopg[binary]"
createuser jobscout && createdb -O jobscout jobscout
echo "localhost:5432:jobscout:jobscout:YOUR_PASSWORD" >> ~/.pgpass && chmod 600 ~/.pgpass
export DATABASE_URL=postgresql://jobscout@localhost:5432/jobscout
python run.py fetch           # creates the tables on first run
```

The same commands then work against Postgres. Instead of the environment
variable you can pass `--db-url` or set `[database] url` in `config.toml`.
Keep the password in `~/.pgpass` rather than the URL.

What Postgres adds over SQLite: real timestamps, `tags`/`matched` as arrays,
the board's raw record as queryable `jsonb`, and a full-text index over every
listing ever scraped:

```sql
-- search everything, ranked: DevOps roles that mention Terraform but not Azure
SELECT title, company, url FROM jobs
WHERE search @@ websearch_to_tsquery('simple', 'devops terraform -azure')
ORDER BY ts_rank(search, websearch_to_tsquery('simple', 'devops terraform -azure')) DESC;

-- pull a field the parser doesn't extract, straight from the raw record
SELECT title, raw->>'remoteWork' FROM jobs WHERE source = 'cv.lv';

-- most common employer tags among relevant jobs
SELECT tag, count(*) FROM jobs j JOIN job_scores s ON s.job_id = j.id,
       unnest(j.tags) AS tag
WHERE s.is_relevant GROUP BY tag ORDER BY 2 DESC LIMIT 15;
```


## Tests

```
pip install -r requirements-dev.txt
python -m pytest                                  # offline, SQLite only
```

The tests never touch the network, Supabase or Telegram: `tests/conftest.py`
blanks `DATABASE_URL` and the bot token before `.env` is loaded, and fails any
test that tries to open an outside connection.

Storage tests run against both SQLite and Postgres. The Postgres half is skipped
unless you point it at a **throwaway** database (it drops the tables):

```
createdb jobscout_test
JOBSCOUT_TEST_DSN=postgresql://localhost/jobscout_test python -m pytest
```

On GitHub, `.github/workflows/tests.yml` runs the whole suite, including
Postgres in a service container, on every pull request to `main`.

## Running it daily

Linux / macOS (`crontab -e`), every day at 08:15:

```
15 8 * * * cd /path/to/jobscout && /usr/bin/python3 run.py fetch >> fetch.log 2>&1
```

With Postgres, put the URL in the crontab itself, because cron doesn't
load your shell profile (the password still comes from `~/.pgpass`):

```
DATABASE_URL=postgresql://jobscout@localhost:5432/jobscout
15 8 * * * cd /path/to/jobscout && /usr/bin/python3 run.py fetch >> fetch.log 2>&1
```

On Windows, use Task Scheduler with action `python run.py fetch` and
"Start in" set to the jobscout folder.

To check the scraping still works: `SELECT * FROM scrape_runs ORDER BY id DESC LIMIT 5;`.
A `failed` row, or `fetched = 0` several days in a row, means a site changed.

## Adding a board

1. **Look for a JSON API first.** Open the board's search page,
   DevTools → Network → Fetch/XHR, run a search, and see whether a request
   returns JSON. If yes, copy `sources/cvlv.py`, change the URL and field names,
   and register the class in `sources/__init__.py`. That's what cv.lv does,
   and it's much sturdier than HTML scraping.
2. **Otherwise use the HTML template.** Fill in the selectors in the
   `type = "html"` block in `config.toml` and set `enabled = true`.
   Run with `-v` to see each request and item count.

## Being a good citizen

- `net.py` waits `min_delay` seconds between hits to the same site, retries
  politely on 429/5xx, and checks `robots.txt`. Keep those on.
- Check each site's terms of use before adding it. LinkedIn in particular
  forbids scraping and actively blocks it, so leave it out.
- Running once or twice a day is plenty; listings don't change faster than that.

## Tuning the filter

After a run, look at what got through and what didn't:
- An irrelevant job got in → add a word from its title to `exclude_in_title`.
- A good job was missed → lower `min_score` or add a term it uses.
- Matched terms are printed under each result, so you can see *why* it scored.
